import unittest
from unittest import mock
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import os
import time
import sqlite3
import tempfile
from pathlib import Path
import json
import struct
import subprocess
import sys

from scripts import rebalance_link_probe as probe


def registration():
    return {"schema":"omc-link-probe-registration/1","link_uid":"link:a-b","source_host_uid":"host:a","target_host_uid":"host:b",
            "listener":{"host_uid":"host:b","bind_address":"127.0.0.1","expected_peer_address":"127.0.0.1"},
            "route_identity":{"scope":"REGISTERED_LAN_PATH","source_interface":"lo","target_interface":"lo"},
            "payload_bytes":50_000,"ttl_seconds":60}


class LinkProbeTests(unittest.TestCase):
    def test_registration_requires_exact_endpoint_addresses_and_bounds(self):
        bad=registration(); bad["listener"]["bind_address"]="0.0.0.0"
        with self.assertRaisesRegex(probe.Refused, "unicast"):
            probe.validate_registration(bad)
        bad=registration(); bad["payload_bytes"]=probe.MAX_PAYLOAD+1
        with self.assertRaisesRegex(probe.Refused, "payload"):
            probe.validate_registration(bad)

    def test_loopback_stream_is_finite_hash_verified_and_not_physical_capacity(self):
        prepared=probe.prepare(registration(), {"host:a":"boot-a","host:b":"boot-b"}, owner_pins={
            "fleet_sha256":"a","hosts_sha256":"b","route_uid":"access:test","route_digest":"sha256:test","route":{"kind":"ssh"}})
        stream=probe.local_controlled_stream("127.0.0.1","127.0.0.1",50_000,timeout=2)
        measured=probe.observation(prepared,stream,observed_at_epoch=1)
        self.assertGreater(measured["effective_path_throughput_bytes_per_second"],0)
        self.assertEqual(measured["physical_link_capacity_bytes_per_second"],"UNKNOWN")
        self.assertEqual(measured["shared_topology"],"UNKNOWN")
        self.assertEqual(measured["background_bytes_per_second"],"UNKNOWN")
        self.assertEqual(probe.validate_observation(measured,host_uid="host:a",now=1)["link_uid"],"link:a-b")

    def test_observation_rejects_wrong_payload_or_worker_pin(self):
        prepared=probe.prepare(registration(), {"host:a":"boot-a","host:b":"boot-b"}, owner_pins={
            "fleet_sha256":"a","hosts_sha256":"b","route_uid":"access:test","route_digest":"sha256:test","route":{"kind":"ssh"}})
        with self.assertRaisesRegex(probe.Refused, "Invalid controlled"):
            probe.observation(prepared,{"bytes":1,"effective_path_throughput_bytes_per_second":1},observed_at_epoch=1)
        prepared["worker_sha256"]="changed"
        with self.assertRaisesRegex(probe.Refused, "Prepared"):
            probe.observation(prepared,{"bytes":50_000,"effective_path_throughput_bytes_per_second":1},observed_at_epoch=1)

    def test_icmp_is_bounded_separate_diagnostic(self):
        called=[]
        def runner(argv, **kwargs):
            called.append(argv)
            return SimpleNamespace(returncode=0, stdout="64 bytes time=0.10 ms\n64 bytes time=0.20 ms\n64 bytes time=0.30 ms\n", stderr="")
        value=probe.icmp_echo_rtt("127.0.0.1", runner=runner)
        self.assertEqual(value["median_rtt_us"],200.0)
        self.assertEqual(called[0][:3],["ping","-n","-c"])

    def test_partial_worker_line_cannot_extend_deadline(self):
        read_fd, write_fd=os.pipe()
        try:
            os.write(write_fd,b'{"partial"')
            with os.fdopen(read_fd,"rb",closefd=True) as stream:
                with self.assertRaisesRegex(probe.Refused,"timed out"):
                    probe._readline(stream,{},deadline=time.monotonic()-0.001)
        finally:
            os.close(write_fd)

    def test_tcp_info_decodes_fixed_linux_offsets_and_fails_closed(self):
        raw=bytearray(104); struct.pack_into("=II",raw,68,1234,56); struct.pack_into("=I",raw,100,7)
        class Socket:
            def getsockopt(self,*_): return bytes(raw)
        self.assertEqual(probe.tcp_info_rtt(Socket()), {"status":"VERIFIED","scope":probe.TCP_INFO_SCOPE,
                         "smoothed_rtt_us":1234,"rttvar_us":56,"total_retrans":7})
        # The ABI's mandatory prefix reaches tcpi_rttvar at byte 75; the
        # later retransmission counter is deliberately optional evidence.
        partial = probe.tcp_info_rtt(type("Partial", (), {"getsockopt": lambda *_: bytes(raw[:76])})())
        self.assertEqual(partial["total_retrans"], probe.UNKNOWN)
        class Truncated:
            def getsockopt(self,*_): return b"x"*75
        self.assertEqual(probe.tcp_info_rtt(Truncated())["status"],"UNKNOWN")
        struct.pack_into("=I",raw,68,0)
        self.assertEqual(probe.tcp_info_rtt(Socket())["status"],"UNKNOWN")
        class Unavailable:
            def getsockopt(self,*_): raise OSError("unsupported")
        self.assertEqual(probe.tcp_info_rtt(Unavailable())["reason"],"TCP_INFO_UNAVAILABLE")
        with mock.patch.object(probe.sys, "platform", "darwin"):
            self.assertEqual(probe.tcp_info_rtt(Socket())["reason"], "TCP_INFO_UNAVAILABLE")

    def test_reverse_sender_completes_local_registered_listener_and_cleans_up(self):
        process, port, state=probe._local_listener("127.0.0.1","127.0.0.1",50_000,2)
        try:
            args=json.dumps(["127.0.0.1","127.0.0.1",port,50_000,"test-nonce"],separators=(",",":"))
            sender=subprocess.run([sys.executable,"-c",probe.REMOTE_SENDER,args],text=True,capture_output=True,timeout=2)
            self.assertEqual(sender.returncode,0,sender.stderr)
            ack=json.loads(sender.stdout)
            self.assertGreater(ack["confirmed_completion_elapsed_ms"],0)
            receipt=probe._readline(process.stdout,state,deadline=time.monotonic()+2)
            probe._finish(process,deadline=time.monotonic()+2)
            self.assertEqual((ack["bytes"],receipt["bytes"]),(50_000,50_000))
        finally:
            if process.poll() is None: process.kill(); process.wait()
            process.stdout.close(); process.stderr.close()

    def test_two_direct_receipts_can_share_one_random_challenge_on_loopback(self):
        first=probe._local_listener("127.0.0.1","127.0.0.1",50_000,2)
        second=probe._local_listener("127.0.0.1","127.0.0.1",50_000,2)
        challenge="pair-random-challenge"
        try:
            def forward():
                return probe._send_once("127.0.0.1",first[1],"127.0.0.1",50_000,time.monotonic()+2,payload_seed=challenge.encode())
            def reverse():
                args=json.dumps(["127.0.0.1","127.0.0.1",second[1],50_000,challenge],separators=(",",":"))
                return subprocess.run([sys.executable,"-c",probe.REMOTE_SENDER,args],text=True,capture_output=True,timeout=2)
            with ThreadPoolExecutor(max_workers=2) as pool:
                pending_sent=pool.submit(forward); pending_remote=pool.submit(reverse)
                sent=pending_sent.result(timeout=2); remote=pending_remote.result(timeout=2)
            self.assertEqual(remote.returncode,0,remote.stderr)
            receipt1=probe._readline(first[0].stdout,first[2],deadline=time.monotonic()+2)
            receipt2=probe._readline(second[0].stdout,second[2],deadline=time.monotonic()+2)
            probe._finish(first[0],deadline=time.monotonic()+2); probe._finish(second[0],deadline=time.monotonic()+2)
            self.assertEqual(receipt1["sha256"],sent[2]["sha256"])
            self.assertEqual(json.loads(remote.stdout)["challenge"],challenge)
            self.assertEqual(receipt2["bytes"],50_000)
        finally:
            for process, _, _ in (first,second):
                if process.poll() is None: process.kill(); process.wait()
                process.stdout.close(); process.stderr.close()

    def _ledger_owner(self, payloads):
        temp=tempfile.TemporaryDirectory(); root=Path(temp.name)
        (root/"scripts").mkdir(); (root/".cache/resource-broker").mkdir(parents=True)
        (root/"scripts/resource_broker.py").write_text("# pinned broker\n")
        db=root/".cache/resource-broker/ledger.sqlite3"
        con=sqlite3.connect(db); con.execute("CREATE TABLE jobs (job_id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        for index,payload in enumerate(payloads):
            con.execute("INSERT INTO jobs(job_id,payload) VALUES(?,?)",("job-"+str(index),json.dumps(payload)))
        con.commit(); con.close(); return temp,root,db

    def test_bounded_ledger_projection_ignores_oversized_terminal_payload(self):
        huge="x"*(3*1024*1024)
        temp,root,_=self._ledger_owner([{"job_id":"job-0","state":"SUCCEEDED","reservation_active":False,"large":huge}])
        try:
            view=probe.no_active_bounded(root)
            self.assertEqual(view["status"],"NO_ACTIVE_RESERVATION")
            self.assertEqual(view["jobs_checked"],1)
        finally: temp.cleanup()

    def test_bounded_ledger_rejects_active_unknown_and_missing_without_creating_db(self):
        for payload in ({"job_id":"job-0","state":"START_INTENT","reservation_active":True},{"job_id":"job-0","state":"MYSTERY","reservation_active":False},
                        {"job_id":"job-0","state":"SUCCEEDED","reservation_active":"false"},{"job_id":"other","state":"SUCCEEDED","reservation_active":False}):
            temp,root,_=self._ledger_owner([payload])
            try:
                with self.assertRaises(probe.Refused): probe.no_active_bounded(root)
            finally: temp.cleanup()
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); (root/"scripts").mkdir(); (root/"scripts/resource_broker.py").write_text("# pinned\n")
            state=root/".cache/resource-broker"; state.mkdir(parents=True); db=state/"ledger.sqlite3"
            with self.assertRaises(probe.Refused): probe.no_active_bounded(root)
            self.assertFalse(db.exists())


if __name__ == "__main__":
    unittest.main()
