import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from scripts import network_chu_collect as collector
from tests.test_network_transfer import profile_fixture, seal

FIXTURE_PERSONAL_HOSTS = ("host:dev-01", "host:pve", "host:data-01", "host:dgx", "host:mac-operator",
                          "host:macbook", "host:windows-metahumo", "host:codekg-01")
FIXTURE_PERSONAL_ROUTERS = ("router:lgu-gapd7500r", "router:tplink-inner")

def observation(uid, *, gpu=False):
    value = {"schema": "fleet-probe-unix/2", "boot_id": "boot-" + uid.split(":", 1)[1],
             "observed_at": "2026-10-16T08:46:12.615+00:00", "machine": {
                 "scope": "OS_VISIBLE_NOT_VERIFIED_MACHINE",
                 "cpu": {"logical_count": 20, "utilization_percent": 3.5},
                 "memory": {"total_bytes": 1000, "available_bytes": 400}},
             "cgroup": {"scope": "DETECTED", "effective_limit_state": "UNKNOWN"},
             "pressure": {"memory": {"some": {"avg10": 0.0}}}, "gpus": [], "gpus_status": "UNSUPPORTED"}
    if gpu:
        value["machine"]["cpu"]["logical_count"] = 20
        value["gpus_status"] = "OBSERVED"
        value["gpus"] = [{"uuid": "GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5", "name": "NVIDIA GB10",
                          "memory_kind": "UMA_SHARED", "status": "OBSERVED_NVIDIA",
                          "utilization_percent": 7, "memory_total_bytes": None, "memory_used_bytes": None}]
    return value


def status():
    resources = []
    for uid in collector.OBSERVED_HOSTS:
        resources.append({"host_uid": uid, "vantage_host_uid": "host:dev-01",
                          "transport": {"kind": "local" if uid == "host:dev-01" else "ssh"},
                          "observation": observation(uid, gpu=uid == "host:dgx")})
    return {"schema": "resource-status/1", "ledger_state": "READY", "observation_at": "2026-10-16T08:46:13.554+00:00",
            "observation_fresh": False, "execution_authority": False,
            "policy": {"observation_ttl_seconds": 90,
                       "remote_gpu": {"uuid": "GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5"}},
            "resources": resources,
            "parent_constraints": [{"schema": "fleet-parent-constraint/1", "owner_host_uid": "host:pve",
                                    "target_host_uid": "host:dev-01", "target_kind": "proxmox-lxc", "target_id": "307",
                                    "observed_at": "2026-10-16T08:46:13.554+00:00", "memory": {"max_bytes": 500},
                                    "cpu": {"cpuset_cpus": "0-15"}, "source": {"cgroup_path": "/lxc/307"}}]}


class NetworkChuCollectTests(unittest.TestCase):
    def test_import_only_complete_matching_fresh_transfer_profiles(self):
        owner_status = status()
        stamp = collector.epoch(owner_status['observation_at'])
        profiles = [profile_fixture('host:dev-01', 'host:dgx', stamp),
                    profile_fixture('host:dgx', 'host:dev-01', stamp)]
        for profile in profiles:
            profile['observer_host_uid'] = 'host:dev-01'
            dgx_registration = next(row for row in json.loads((self.root / 'graph/hosts.json').read_text())['hosts']
                                    if row['uid'] == 'host:dgx')
            profile['definition']['route_digest'] = 'sha256:' + collector.sha(dgx_registration)
            for key, host in (('source_boot_id', profile['from_host_uid']), ('target_boot_id', profile['to_host_uid'])):
                profile[key] = 'boot-' + host.split(':', 1)[1]
                for sample in profile['samples'] + profile['warmups']:
                    sample[key] = profile[key]
            seal(profile)
        boot_proof = {'host:dev-01': 'boot-dev-01', 'host:dgx': 'boot-dgx'}
        measurements = {'schema': 'omc-ssh-transfer-measurements/1', 'status': 'VERIFIED', 'profiles': profiles, 'provenance': {
            'operation_scope': 'DIAGNOSTIC_NOT_RESOURCE_LEASE', 'total_payload_bytes': 8*1048576,
            'fleet_sha256': collector.pin(self.root / 'scripts/fleet.py'),
            'hosts_sha256': collector.pin(self.root / 'graph/hosts.json'),
            'source_boots_before': boot_proof, 'source_boots_after': boot_proof,
            'route_uid': profiles[0]['definition']['route_uid'], 'route_digest': profiles[0]['definition']['route_digest']}}
        result = collector.build(self.root, owner_status, measurements, now=stamp+1)
        self.assertEqual(result['transport_profiles'], profiles)
        self.assertEqual(result['links'][0]['bandwidth_bytes_per_second'], 'UNKNOWN')
        self.assertEqual(result['owner_runtime']['transfer_measurements_digest_kind'], 'CANONICAL_JSON')
        for change in (lambda m: m['profiles'].pop(),
                       lambda m: m['profiles'][0].update(status='FAILED', reason='timeout'),
                       lambda m: m['provenance'].update(fleet_sha256='e'*64)):
            changed = copy.deepcopy(measurements)
            change(changed)
            with self.subTest(change=change), self.assertRaises(ValueError):
                collector.build(self.root, owner_status, changed, now=stamp+1)
        with self.assertRaisesRegex(ValueError, 'boot proof mismatch'):
            collector.build(self.root, owner_status, measurements, now=stamp+100)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "owner"
        (self.root / "graph").mkdir(parents=True)
        (self.root / "scripts").mkdir()
        hosts = {"schema_version": 1, "hosts": [
            {"uid": uid, "label": uid, "role": "role", "scope": "personal",
             "parent": "host:pve" if uid in {"host:data-01", "host:codekg-01"} else None}
            for uid in FIXTURE_PERSONAL_HOSTS] +
            [{"uid": uid, "label": uid, "role": "router", "scope": "personal"}
             for uid in FIXTURE_PERSONAL_ROUTERS] +
            [{"uid": "host:company", "label": "company", "role": "excluded", "scope": "company"}]}
        (self.root / "graph/hosts.json").write_text(json.dumps(hosts))
        (self.root / "graph/resource-policy.json").write_text(json.dumps({
            "schema": "resource-policy/1", "observation_ttl_seconds": 90,
            "remote_gpu": {"uuid": "GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5"}}))
        (self.root / "graph/fleet.graph.json").write_text(json.dumps({"nodes": [
            {"uid": "access:personal", "type": "AccessRoute", "authority": "SOURCE_DOCUMENT",
             "state": "DOCUMENTED", "sources": ["source:fixture"]},
            {"uid": "access:company", "type": "AccessRoute", "authority": "SOURCE_DOCUMENT",
             "state": "DOCUMENTED", "sources": ["source:fixture"]}], "edges": [
            {"uid": "edge:kept", "type": "DOCUMENTED_PATH", "source": "host:dev-01", "target": "host:dgx",
             "authority": "SOURCE_DOCUMENT", "state": "DOCUMENTED", "sources": ["source:fixture"]},
            {"uid": "edge:drop", "type": "DOCUMENTED_PATH", "source": "host:dev-01", "target": "host:company",
             "authority": "SOURCE_DOCUMENT", "state": "DOCUMENTED", "sources": ["source:fixture"]},
            {"uid": "edge:target", "type": "TARGETS", "source": "access:personal", "target": "host:dev-01",
             "authority": "SOURCE_DOCUMENT", "state": "DOCUMENTED", "sources": ["source:fixture"]},
            {"uid": "edge:via", "type": "VIA", "source": "access:personal", "target": "host:dgx",
             "authority": "SOURCE_DOCUMENT", "state": "DOCUMENTED", "sources": ["source:fixture"]},
            {"uid": "edge:company-target", "type": "TARGETS", "source": "access:company", "target": "host:company",
             "authority": "SOURCE_DOCUMENT", "state": "DOCUMENTED", "sources": ["source:fixture"]}]}))
        for name in ("graph/fleet.usl.json", "scripts/fleet.py", "scripts/resource_broker.py"):
            (self.root / name).write_text(name)

    def tearDown(self):
        self.temp.cleanup()

    def test_build_preserves_timed_raw_metrics_but_keeps_admission_unknown(self):
        result = collector.build(self.root, status())
        dgx = next(row for row in result["observations"] if row.get("host_uid") == "host:dgx")
        self.assertFalse(result["owner_runtime"]["observation_fresh_at_collection"])
        self.assertEqual(dgx["machine"]["scope"], "OS_VISIBLE_NOT_VERIFIED_MACHINE")
        self.assertEqual(dgx["memory"]["available_bytes"], 400)
        self.assertEqual(dgx["gpu"]["raw"]["utilization_percent"], 7)
        self.assertEqual(dgx["ttl_seconds"], 90)
        self.assertEqual(dgx["admission"]["gpu"], "UNKNOWN")
        self.assertTrue(all(item["cpu"] == "UNKNOWN" for item in result["admission"].values()))
        self.assertEqual(set(result["admission"]), set(FIXTURE_PERSONAL_HOSTS))
        self.assertEqual(len(result["entities"]), 12)
        self.assertNotIn("host:company", {row["uid"] for row in result["entities"]})
        self.assertIn("access:personal", {row["uid"] for row in result["entities"]})
        self.assertNotIn("access:company", {row["uid"] for row in result["entities"]})
        self.assertEqual({row["uid"] for row in result["registered_relations"]}, {"edge:kept", "edge:target", "edge:via"})
        unobserved = next(row for row in result["entities"] if row["uid"] == "host:data-01")
        self.assertEqual(unobserved["observation_status"], "UNOBSERVED_IN_CURRENT_OWNER_LEDGER")
        self.assertEqual(len(result["non_additivity"]), 3)
        self.assertEqual(result["links"][0]["bandwidth_bytes_per_second"], "UNKNOWN")
        parent = result["observations"][-1]
        self.assertEqual(parent["ttl_seconds"], 90)
        self.assertEqual(parent["target_host_uid"], "host:dev-01")

    def test_user_declared_context_is_attributed_without_inventory_identity_or_throughput_change(self):
        result = collector.build(self.root, status())
        context = result["semantic_context"]
        self.assertEqual(context[0]["authority"], "SECONDARY_AI")
        source = context[0]["user_source"]
        self.assertEqual(source["authority"], "USER_PRIMARY")
        self.assertRegex(source["sha256"], r"^[a-f0-9]{64}$")
        role, network = context[0]["claims"]
        self.assertEqual(role["candidate_subject_uids"], ["host:delltower-precision-7960"])
        self.assertEqual(role["identity_resolution"], "LEGACY_ALIAS_MATCH_NOT_HARDWARE_IDENTITY_CONFIRMED")
        self.assertEqual(role["measurement_status"], "NOT_MEASURED")
        self.assertEqual(network["asserted_value"], "DIMENSION_WALKER")
        self.assertNotIn("host:delltower-precision-7960", {row["uid"] for row in result["entities"]})
        self.assertTrue(all(link["bandwidth_bytes_per_second"] == "UNKNOWN" for link in result["links"]))
        with mock.patch.object(collector, "USER_CANON_TEXT", "changed\n"):
            with self.assertRaisesRegex(ValueError, "source bytes changed"):
                collector.semantic_context()
        with mock.patch.object(collector, "USER_CANON_RELATIVE_PATH", "../AGENTS.md"):
            with self.assertRaisesRegex(ValueError, "unsafe"):
                collector.semantic_context()

    def test_refuses_missing_host_bad_parent_and_wrong_gpu(self):
        missing = status(); missing["resources"] = missing["resources"][:-1]
        with self.assertRaisesRegex(ValueError, "missing required host"):
            collector.build(self.root, missing)
        parent = status(); parent["parent_constraints"][0]["target_id"] = "999"
        with self.assertRaisesRegex(ValueError, "parent constraint"):
            collector.build(self.root, parent)
        gpu = status(); gpu["resources"][-1]["observation"]["gpus"][0]["name"] = "NVIDIA A100"
        with self.assertRaisesRegex(ValueError, "GPU identity"):
            collector.build(self.root, gpu)
        empty = status(); empty["resources"][-1]["observation"]["gpus"] = []
        with self.assertRaisesRegex(ValueError, "GPU identity"):
            collector.build(self.root, empty)

    def test_scope_is_discovered_and_unobserved_personal_hosts_stay_unknown(self):
        path = self.root / "graph/hosts.json"
        registry = json.loads(path.read_text())
        registry["hosts"].append({"uid": "host:new-personal", "label": "new", "role": "future", "scope": "personal"})
        path.write_text(json.dumps(registry))
        result = collector.build(self.root, status())
        self.assertIn("host:new-personal", result["admission"])
        entity = next(row for row in result["entities"] if row["uid"] == "host:new-personal")
        self.assertEqual(entity["observation_status"], "UNOBSERVED_IN_CURRENT_OWNER_LEDGER")
        registry = json.loads(path.read_text())
        next(row for row in registry["hosts"] if row["uid"] == "host:data-01")["scope"] = "company"
        path.write_text(json.dumps(registry))
        scoped = collector.build(self.root, status())
        self.assertNotIn("host:data-01", {row["uid"] for row in scoped["entities"]})
        self.assertNotIn("host:data-01", scoped["admission"])

    def test_epoch_requires_timezone_and_normalizes_offset(self):
        self.assertEqual(collector.epoch("2026-10-16T17:00:00+09:00"), collector.epoch("2026-10-16T08:00:00Z"))
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            collector.epoch("2026-10-16T08:00:00")

    def test_bounded_owner_view_needs_no_ledger_and_never_claims_readiness(self):
        state = self.root / ".cache/resource-broker"
        state.mkdir(parents=True)
        snapshot = {"hosts": status()["resources"], "parent_constraints": status()["parent_constraints"],
                    "collected_at": status()["observation_at"]}
        (state / "observations.json").write_text(json.dumps(snapshot))
        bounded = collector.bounded_owner_status(self.root)
        self.assertEqual(bounded["schema"], "omc-owner-observation-view/1")
        self.assertEqual(bounded["ledger_state"], "NOT_READ")
        self.assertEqual(bounded["dispatch_readiness"], "UNKNOWN")
        self.assertEqual(bounded["resources"], snapshot["hosts"])
        self.assertEqual(bounded["consumed_source_pins"].keys(), {"graph/resource-policy.json", ".cache/resource-broker/observations.json"})
        self.assertEqual(bounded["status_scope"], "BOUNDED_OWNER_POLICY_AND_OBSERVATION; LEDGER_AND_JOB_PAYLOADS_NOT_READ")


if __name__ == "__main__":
    unittest.main()
