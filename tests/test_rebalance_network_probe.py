import tempfile
import unittest
from pathlib import Path

from scripts import rebalance_network_probe as p
from scripts import rebalance_link_probe as p_link


def registration():
    return {"schema": p.REGISTRATION_SCHEMA, "domain_uid": "domain:dev-dgx-endpoints",
            "scope": "IDENTIFIED_ENDPOINT_DOMAIN_NOT_FABRIC", "topology_authority": "OWNER_REGISTERED",
            "member_links": [{"link_uid": "link:dev-dgx", "from_host_uid": "host:dev", "to_host_uid": "host:dgx",
                              "from_interface": "eth0", "to_interface": "enP7s7"}]}


def snapshots(t=100):
    pins={"fleet_sha256":"a", "route_sha256":"b"}
    def point(host, iface, rx, tx, at):
        return {"schema": p.SNAPSHOT_SCHEMA, "host_uid":host, "interface":iface, "boot_id":"boot-"+host,
                "observed_at_epoch":at, "ttl_seconds":300, "rx_bytes":rx, "tx_bytes":tx, "owner_pins":pins}
    return ({"host:dev":point("host:dev","eth0",10,20,t), "host:dgx":point("host:dgx","enP7s7",30,40,t)},
            {"host:dev":point("host:dev","eth0",110,120,t+1), "host:dgx":point("host:dgx","enP7s7",130,140,t+1)},
            {"host:dev":point("host:dev","eth0",210,220,t+2), "host:dgx":point("host:dgx","enP7s7",230,240,t+2)})


class NetworkCounterProbeTests(unittest.TestCase):
    def test_explicit_registered_endpoint_domain_is_diagnostic_only(self):
        before, during, after=snapshots()
        reg=registration(); reg["member_links"].append({"link_uid":"link:dgx-dev","from_host_uid":"host:dgx","to_host_uid":"host:dev",
                                                          "from_interface":"enP7s7","to_interface":"eth0"})
        value=p.observe(reg,before,during,after,observed_at_epoch=102)
        self.assertEqual(value["shared_bottleneck_inference"],"NOT_ESTABLISHED")
        self.assertEqual(value["background_bytes_per_second"],p.UNKNOWN)
        self.assertEqual(value["capacity_semantics"],p.UNKNOWN)
        self.assertEqual(value["endpoints"][0]["total"],{"rx_bytes":200,"tx_bytes":200})
        self.assertEqual(p.validate_observation(value,now=102)["domain_uid"],"domain:dev-dgx-endpoints")
        value.update({"stream_schedule":{"kind":"SERIAL_REGISTERED_DIRECT_TCP_DIRECTIONS","aggregate_payload_bytes":2,
                                         "on_wire_overlap":p.UNKNOWN,"sample_phase":"BETWEEN_SERIAL_FLOWS"},
                      "stream_receipts":[{"bytes":1,"link_uid":"link:dev-dgx","from_host_uid":"host:dev","to_host_uid":"host:dgx",
                                          "source_boot_id":"boot-host:dev","target_boot_id":"boot-host:dgx","owner_pins":{"fleet_sha256":"a","route_sha256":"b"},"worker_sha256":p_link.worker_sha256()},
                                         {"bytes":1,"link_uid":"link:dgx-dev","from_host_uid":"host:dgx","to_host_uid":"host:dev",
                                          "source_boot_id":"boot-host:dgx","target_boot_id":"boot-host:dev","owner_pins":{"fleet_sha256":"a","route_sha256":"b"},"worker_sha256":p_link.worker_sha256()}],
                      "stream_elapsed_interpretation":"BYTE_RECEIPT_ONLY_NOT_LINK_BANDWIDTH"})
        self.assertEqual(p.validate_observation(value,now=102)["stream_schedule"]["aggregate_payload_bytes"],2)

    def test_counter_reset_boot_or_interval_change_refuses(self):
        before,during,after=snapshots()
        after["host:dev"]["rx_bytes"]=1
        with self.assertRaisesRegex(p.Refused,"reset"):
            p.observe(registration(),before,during,after,observed_at_epoch=102)
        before,during,after=snapshots(); after["host:dgx"]["boot_id"]="new"
        with self.assertRaisesRegex(p.Refused,"boot"):
            p.observe(registration(),before,during,after,observed_at_epoch=102)
        before,during,after=snapshots(); after["host:dgx"]["observed_at_epoch"]=111
        with self.assertRaisesRegex(p.Refused,"interval"):
            p.observe(registration(),before,during,after,observed_at_epoch=111)

    def test_snapshot_counters_are_exact_and_cannot_be_retimestamped_fresh(self):
        before, during, after=snapshots()
        before["host:dev"]["rx_bytes"]=10.5
        with self.assertRaisesRegex(p.Refused,"counter"):
            p.observe(registration(),before,during,after,observed_at_epoch=102)
        before, during, after=snapshots(t=1)
        with self.assertRaisesRegex(p.Refused,"stale"):
            p.observe(registration(),before,during,after,observed_at_epoch=400)

    def test_registration_never_claims_fabric_or_infers_topology(self):
        bad=registration(); bad["scope"]="WHOLE_FABRIC"
        with self.assertRaises(p.Refused): p.validate_registration(bad)
        before,during,after=snapshots(); value=p.observe(registration(),before,during,after,observed_at_epoch=102)
        value["capacity_semantics"]="AVAILABLE_AFTER_BACKGROUND"
        with self.assertRaisesRegex(p.Refused,"diagnostic"):
            p.validate_observation(value)

    def test_direct_bindings_must_be_same_registered_interfaces_and_invert_addresses(self):
        value=registration(); value["member_links"].append({"link_uid":"link:dgx-dev","from_host_uid":"host:dgx","to_host_uid":"host:dev",
                                                               "from_interface":"enP7s7","to_interface":"eth0"})
        value["direct_tcp_bindings"]=[
            {"schema":"omc-link-probe-registration/1","link_uid":"link:dev-dgx","source_host_uid":"host:dev-01","target_host_uid":"host:dgx",
             "listener":{"host_uid":"host:dgx","bind_address":"127.0.0.2","expected_peer_address":"127.0.0.1"},
             "route_identity":{"scope":"REGISTERED_LAN_PATH","source_interface":"eth0","target_interface":"enP7s7"},"payload_bytes":100,"ttl_seconds":60},
            {"schema":"omc-link-probe-registration/1","link_uid":"link:dgx-dev","source_host_uid":"host:dgx","target_host_uid":"host:dev-01",
             "listener":{"host_uid":"host:dev-01","bind_address":"127.0.0.1","expected_peer_address":"127.0.0.2"},
             "route_identity":{"scope":"REGISTERED_LAN_PATH","source_interface":"enP7s7","target_interface":"eth0"},"payload_bytes":100,"ttl_seconds":60}]
        # This deliberately uses different test host UIDs, so it proves no
        # accidental acceptance of an unrelated direct binding.
        with self.assertRaisesRegex(p.Refused,"endpoint/interface"):
            p.validate_registration(value)

    def test_local_snapshot_is_bounded_and_rejects_invalid_counter(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); stats=root/"lo"/"statistics"; stats.mkdir(parents=True)
            (stats/"rx_bytes").write_text("12\n"); (stats/"tx_bytes").write_text("34\n")
            boot=root/"boot"; boot.write_text("boot\n")
            value=p.local_snapshot("host:a","lo",{"pin":"x"},now=1,boot_path=boot,sys_root=root)
            self.assertEqual((value["rx_bytes"],value["tx_bytes"]),(12,34))
            (stats/"rx_bytes").write_text("NaN\n")
            with self.assertRaises(p.Refused): p.local_snapshot("host:a","lo",{"pin":"x"},now=1,boot_path=boot,sys_root=root)


if __name__ == "__main__":
    unittest.main()
