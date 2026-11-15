import importlib.util
from pathlib import Path
import unittest
import hashlib
import sys
import io
import json
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))

SPEC = importlib.util.spec_from_file_location("rebalance_observation", Path(__file__).parents[1] / "scripts/rebalance_observation.py")
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)


def runtime(epoch=100, ttl=90, gpu=None):
    return {"schema": "omc-runtime-observation/1", "host_uid": "host:dgx", "boot_id": "boot-a",
            "observed_at_epoch": epoch, "ttl_seconds": ttl, "status": "OK",
            "hardware": {"cpu_percent": 25, "memory_available_bytes": 4000},
            "gpus": [] if gpu is None else [gpu], "registration_sha256": "pin"}


def visible():
    return {"cpu": {"capacity_millicores": 4000, "available_millicores": r.UNKNOWN, "pressure": "some", "basis": "VISIBLE"},
            "memory": {"available_bytes": 1000, "pressure": "none", "basis": "VISIBLE"},
            "visibility": "CONTAINER_OR_HOST_NAMESPACE_UNVERIFIED"}


class RebalanceObservationTests(unittest.TestCase):
    def test_runtime_preserves_observation_and_conservative_cpu(self):
        result = r.normalize_runtime(runtime(), now=110, local=visible())
        self.assertEqual(result["schema"], "omc-rebalance-observation/1")
        self.assertEqual(result["cpu"]["capacity_millicores"], 4000)
        self.assertEqual(result["cpu"]["available_millicores"], 3000)
        self.assertEqual(result["memory"]["available_bytes"], 4000)
        self.assertEqual(result["topology"]["coverage"], "UNKNOWN_UNREGISTERED")

    def test_stale_and_future_are_status_not_fresh_capacity(self):
        for epoch in (9, 111):
            with self.subTest(epoch=epoch):
                self.assertEqual(r.normalize_runtime(runtime(epoch), now=100, local=visible())["status"], "STALE_OR_FUTURE")

    def test_uma_and_missing_driver_memory_do_not_become_free_gpu(self):
        gpu = {"uuid": "GPU-a", "name": "GB10", "memory_total_mib": None, "memory_used_mib": None,
               "utilization_percent": None, "memory_note": "UNAVAILABLE_AS_DEDICATED_VRAM"}
        item = r.normalize_runtime(runtime(gpu=gpu), now=100, local=visible())["gpus"][0]
        self.assertEqual(item["capacity_bytes"], r.UNKNOWN)
        self.assertEqual(item["available_bytes"], r.UNKNOWN)
        self.assertTrue(item["shared_memory"])
        self.assertEqual(item["allocation_state"], "UMA_OR_DRIVER_UNKNOWN")

    def test_driver_memory_usage_is_not_allocatable_capacity(self):
        gpu = {"uuid": "GPU-a", "name": "A100", "memory_total_mib": 40960, "memory_used_mib": 10,
               "utilization_percent": 7, "memory_note": "DRIVER_REPORTED"}
        item = r.normalize_runtime(runtime(gpu=gpu), now=100, local=visible())["gpus"][0]
        self.assertEqual(item["capacity_bytes"], 40960 * r.MIB)
        self.assertEqual(item["available_bytes"], r.UNKNOWN)
        self.assertEqual(item["utilization_percent"], 7)

    def test_topology_accepts_only_registered_directed_measurement(self):
        topology = {"schema": "omc-rebalance-topology/1", "links": [{"from_host_uid": "host:a", "to_host_uid": "host:b",
                     "source_boot_id": "boot-a", "target_boot_id": "boot-b", "bandwidth_bytes_per_second": 100,
                     "latency_us": 20, "observed_at_epoch": 99, "ttl_seconds": 30, "source": "REGISTERED_MEASUREMENT"}]}
        result = r.normalize_runtime(runtime(), topology, now=100, local=visible())
        self.assertEqual(result["topology"]["links"][0]["latency_us"], 20)
        topology["links"][0]["source"] = "ASSUMED"
        with self.assertRaisesRegex(ValueError, "registered"):
            r.normalize_runtime(runtime(), topology, now=100, local=visible())

    def test_missing_runtime_capacities_stay_unknown(self):
        data = runtime(); data["hardware"] = {}
        result = r.normalize_runtime(data, now=100, local={**visible(), "cpu": {**visible()["cpu"], "capacity_millicores": r.UNKNOWN},
                                                           "memory": {**visible()["memory"], "available_bytes": r.UNKNOWN}})
        self.assertEqual(result["cpu"]["capacity_millicores"], r.UNKNOWN)
        self.assertEqual(result["memory"]["available_bytes"], r.UNKNOWN)

    def test_remote_runtime_never_falls_back_to_gateway_cgroup(self):
        data = runtime(); data["hardware"] = {}
        result = r.normalize_runtime(data, now=100)
        self.assertEqual(result["visibility"], "REMOTE_NAMESPACE_NOT_LOCAL_GATEWAY")
        self.assertEqual(result["cpu"]["capacity_millicores"], r.UNKNOWN)
        self.assertEqual(result["memory"]["available_bytes"], r.UNKNOWN)

    def test_remote_cpu_topology_is_telemetry_not_an_owner_budget(self):
        data = runtime()
        data["hardware"]["cpu_topology"] = {
            "host_logical_cpu_count": 20, "collector_affinity_cpu_count": 1,
            "collector_cgroup_quota_millicores": 250,
            "scope": "HOST_PROC_AND_COLLECTOR_CGROUP_TELEMETRY_NOT_OWNER_ALLOCATION"}
        result = r.normalize_runtime(data, now=100)
        self.assertEqual(result["cpu"]["topology"]["host_logical_cpu_count"], 20)
        self.assertEqual(result["cpu"]["capacity_millicores"], r.UNKNOWN)
        self.assertEqual(result["admission"]["cpu"], "UNKNOWN")
        self.assertEqual(result["admission"]["memory"], "UNKNOWN")

    def test_uma_memory_accounting_is_preserved_separately_from_gpu_budget(self):
        data = runtime(gpu={"uuid": "GPU-a", "name": "GB10", "memory_total_mib": None,
                            "memory_used_mib": None, "memory_note": "UNAVAILABLE_AS_DEDICATED_VRAM"})
        data["hardware"]["memory_accounting"] = "Host MemAvailable; GPU memory is not added."
        result = r.normalize_runtime(data, now=100, local=visible())
        self.assertEqual(result["memory"]["accounting"], "Host MemAvailable; GPU memory is not added.")
        self.assertEqual(result["gpus"][0]["available_bytes"], r.UNKNOWN)
        self.assertEqual(result["admission"]["gpu"], "UNKNOWN")

    def test_local_proc_stat_estimate_is_explicitly_instantaneous(self):
        original = r._cpu_idle_fraction
        try:
            r._cpu_idle_fraction = lambda: 0.75
            # Make the test independent from this machine's real cgroup by
            # replacing the local capacity reader only at the boundary.
            original_capacity = r.local_capacity
            r.local_capacity = lambda: visible()
            result = r.observe_local("host:local", now=100)
        finally:
            r._cpu_idle_fraction = original
            r.local_capacity = original_capacity
        self.assertEqual(result["cpu"]["available_millicores"], 3000)
        self.assertEqual(result["cpu"]["status"], "OBSERVED_INSTANTANEOUS_NOT_RESERVED")

    def test_controlled_link_profiles_are_fresh_diagnostics_only(self):
        profile={"schema":"omc-controlled-link-observation/1","status":"VERIFIED","link_uid":"link:dgx-dev",
                 "from_host_uid":"host:dgx","to_host_uid":"host:dev","listener_host_uid":"host:dev",
                 "listener":{"host_uid":"host:dev","bind_address":"127.0.0.1","expected_peer_address":"127.0.0.1"},
                 "route_identity":{"scope":"REGISTERED_LAN_PATH","source_interface":"lo","target_interface":"lo"},
                 "source_boot_id":"boot-a","target_boot_id":"boot-b","observed_at_epoch":100,"ttl_seconds":60,
                 "method":"CONTROLLED_TCP_STREAM/1","payload_bytes":50_000,"payload_sha256":"a"*64,
                 "worker_sha256":hashlib.sha256(r.__file__.encode()).hexdigest(),
                 "receiver_stream_elapsed_ms":500,"confirmed_completion_elapsed_ms":500,"effective_path_throughput_bytes_per_second":100000,"throughput_scope":"ENDPOINT_CONFIRMED_TCP_COMPLETION","capacity_semantics":"AVAILABLE_AFTER_BACKGROUND",
                 "background_bytes_per_second":"UNKNOWN","background_counter_deltas":"DIAGNOSTIC_ONLY_UNKNOWN",
                 "shared_topology":"UNKNOWN","physical_link_capacity_bytes_per_second":"UNKNOWN","latency_us":"UNKNOWN",
                 "owner_pins":{"fleet_sha256":"a","hosts_sha256":"b","route_uid":"route","route_digest":"digest","route":{"kind":"ssh"}},"execution_authority":False}
        # Use the source-pinned worker hash instead of accepting an arbitrary profile hash.
        from scripts import rebalance_link_probe
        profile["worker_sha256"]=rebalance_link_probe.worker_sha256()
        result=r.normalize_runtime(runtime(),now=110,local=visible(),controlled_profiles=[profile])
        self.assertEqual(result["topology"]["coverage"],"UNKNOWN_UNREGISTERED")
        self.assertEqual(result["controlled_link_profiles"][0]["link_uid"],"link:dgx-dev")
        stale=dict(profile); stale["observed_at_epoch"]=1
        with self.assertRaisesRegex(ValueError,"stale"):
            r.normalize_runtime(runtime(),now=110,local=visible(),controlled_profiles=[stale])
        wrong_boot=dict(profile); wrong_boot["source_boot_id"]="previous-boot"
        with self.assertRaisesRegex(ValueError,"boot changed"):
            r.normalize_runtime(runtime(),now=110,local=visible(),controlled_profiles=[wrong_boot])
        with patch.object(r, "local_capacity", return_value=visible()), \
             patch.object(r, "_cpu_idle_fraction", return_value=0.75), \
             patch.object(r, "local_gpus", return_value=[]), \
             patch.object(r.Path, "read_text", return_value="boot-b"):
            local=r.observe_local("host:dev", now=110, controlled_profiles=[profile])
        self.assertEqual(local["controlled_link_profiles"], [profile])
        self.assertEqual(local["admission"]["memory"], "UNKNOWN")

    def test_observe_cli_forwards_controlled_profiles(self):
        # Catch silently ignored flags in the local CLI branch.
        import placement
        profiles=[{"fixture":"profiles are validated by observe_local"}]
        with patch.object(sys, "argv", ["observe", "observe", "--host-uid", "host:dev", "--controlled-link-profiles", "profiles.json"]), \
             patch.object(placement, "load", return_value=profiles), \
             patch.object(r, "observe_local", return_value={"ok":True}) as observe, \
             patch.object(sys, "stdout", new_callable=io.StringIO):
            r.main()
        observe.assert_called_once_with("host:dev", None, controlled_profiles=profiles)

    def test_network_counter_domain_preserves_unknown_capacity_and_boot_binding(self):
        from tests.test_rebalance_network_probe import registration, snapshots
        from scripts import rebalance_network_probe as probe
        profile = probe.observe(registration(), *snapshots(), observed_at_epoch=102)
        data = runtime(epoch=102)
        data["boot_id"] = "boot-host:dgx"
        result = r.normalize_runtime(data, now=103, network_counter_domains=[profile])
        self.assertEqual(result["network_counter_domains"], [profile])
        self.assertEqual(result["topology"]["links"], [])
        self.assertEqual(result["admission"]["memory"], "UNKNOWN")
        with self.assertRaisesRegex(ValueError, "stale"):
            r.normalize_runtime(data, now=403, network_counter_domains=[profile])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            r.normalize_runtime(data, now=103, network_counter_domains=[profile, profile])
        data["boot_id"] = "new-boot"
        with self.assertRaisesRegex(ValueError, "boot changed"):
            r.normalize_runtime(data, now=103, network_counter_domains=[profile])

    def test_observe_cli_forwards_network_counter_domains(self):
        import placement
        profiles = [{"fixture": "validated by collector"}]
        with patch.object(sys, "argv", ["observe", "observe", "--host-uid", "host:dev", "--network-counter-domains", "domains.json"]), \
             patch.object(placement, "load", return_value=profiles), \
             patch.object(r, "observe_local", return_value={"ok": True}) as observe, \
             patch.object(sys, "stdout", new_callable=io.StringIO):
            r.main()
        observe.assert_called_once_with("host:dev", None, controlled_profiles=None, network_counter_domains=profiles)


if __name__ == "__main__":
    unittest.main()
