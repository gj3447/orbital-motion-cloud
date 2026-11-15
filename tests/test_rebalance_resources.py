"""Focused planner tests for learned memory requirements, not owner execution."""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from scripts import rebalance as rebalance
from scripts import rebalance_memory as memory
from tests.test_rebalance import NOW, cluster, slot


def configured(registry, workload_uid, profile_uid):
    work = next(item for item in registry["workloads"] if item["uid"] == workload_uid)
    profile = next(item for item in work["profiles"] if item["profile_uid"] == profile_uid)
    profile["runtime_identity"] = "worker-v1"
    profile["memory_source_pins"] = {"worker": "sha256:" + "a" * 64}
    host = next(item for item in registry["hosts"] if item["uid"] == profile["host_uid"])
    prediction, _ = rebalance.memory_requirement(registry, work, profile)
    return work, profile, host, prediction["domains"][0]["identity"]


def learned_history(identity, domain, peaks):
    history = memory.empty_history()
    source = {"RAM": "OWNER_CGROUP_MEMORY_PEAK", "VRAM": "OWNER_GPU_MEMORY_PEAK", "UMA_SHARED": "OWNER_UMA_MEMORY_PEAK"}[domain["kind"]]
    for index, peak in enumerate(peaks):
        history = memory.record(history, {"schema": memory.OUTCOME_SCHEMA, "outcome_id": domain["uid"] + ":" + str(index),
                                          "verified": True, "evidence_digest": "sha256:" + "b" * 64,
                                          "identity": identity, "domain": domain, "completion": "COMPLETE",
                                          "peak": {"kind": "PEAK", "bytes": peak, "source": source}})
    return history


def contention(registry, observations, shared):
    links = []
    for source in ("host:a", "host:b"):
        row = copy.deepcopy(observations[source]["topology"]["links"][0])
        row.update({"uid": "link:" + source[-1] + "-" + row["to_host_uid"][-1],
                    "effective_bandwidth_bytes_per_second": 100, "bandwidth_bytes_per_second": 100,
                    "capacity_semantics": "TOTAL_EFFECTIVE_CAPACITY", "background_bytes_per_second": 20})
        observations[source]["topology"]["links"][0]["bandwidth_bytes_per_second"] = 100
        links.append(row)
    value = {"schema": "omc-network-contention-model/1", "links": links, "bottleneck_domains": [],
             "independent_link_uids": [] if shared else [row["uid"] for row in links]}
    if shared:
        domain = copy.deepcopy(links[0])
        domain.update({"uid": "domain:half-duplex", "member_link_uids": [row["uid"] for row in links],
                       "observed_by_host_uid": "host:a", "observer_boot_id": observations["host:a"]["boot_id"],
                       "ttl_seconds": 10})
        value["bottleneck_domains"] = [domain]
    registry["network_contention"] = value
    registry["policy"]["require_network_contention"] = True
    return value


class RebalanceResourceTests(unittest.TestCase):
    def test_learned_destination_peak_blocks_an_otherwise_legal_move(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state["placements"])
        target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        _, _, _, identity = configured(registry, "work:a", "work:a:b")
        domain = {"uid": "host:b:shared-memory", "kind": "UMA_SHARED"}
        registry["memory_history"] = learned_history(identity, domain, (600, 650, 630, 640))
        observations["host:b"]["memory"]["available_bytes"] = 500
        observations["host:b"]["gpus"][0]["available_bytes"] = 1_000
        with self.assertRaisesRegex(rebalance.Refused, "Memory capacity exhausted"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)

    def test_discrete_domains_do_not_mix_and_uma_is_debited_once(self):
        registry, state, observations = cluster()
        work, profile, _, identity = configured(registry, "work:a", "work:a:a")
        ram = {"uid": "host:a:ram", "kind": "RAM"}
        vram = {"uid": "host:a:GPU-A:vram", "kind": "VRAM"}
        registry["memory_history"] = learned_history(identity, ram, (120, 150, 130, 140))
        registry["memory_history"] = memory.record(registry["memory_history"], {
            "schema": memory.OUTCOME_SCHEMA, "outcome_id": "vram-0", "verified": True, "evidence_digest": "sha256:" + "c" * 64,
            "identity": identity, "domain": vram, "completion": "COMPLETE",
            "peak": {"kind": "PEAK", "bytes": 800, "source": "OWNER_GPU_MEMORY_PEAK"}})
        result, estimates = rebalance.memory_requirement(registry, work, profile)
        self.assertEqual(result["host_memory_bytes"], 150)
        self.assertEqual(result["gpu_memory_bytes"], 100)  # one VRAM sample cannot learn
        self.assertEqual(len(estimates), 2)
        # The UMA target's same peak is one host debit and a separate GPU limit.
        target = copy.deepcopy(state["placements"]); target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        _, _, _, identity = configured(registry, "work:a", "work:a:b")
        registry['memory_history'] = learned_history(identity, {"uid": "host:b:shared-memory", "kind": "UMA_SHARED"}, (600,) * 4)
        metrics = rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertEqual(metrics['debits']['host:b']['memory_bytes'], 600)
        self.assertEqual(metrics['debits']['host:b']['gpus']['GPU-B'], 600)
        observations["host:b"]["memory"]["available_bytes"] = 609
        with self.assertRaisesRegex(rebalance.Refused, "Memory capacity exhausted"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        observations["host:b"]["memory"]["available_bytes"] = 1_000
        observations["host:b"]["gpus"][0]["available_bytes"] = 609
        with self.assertRaisesRegex(rebalance.Refused, "GPU capacity exhausted"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)

    def test_identity_isolation_and_required_learning_hold_without_verified_support(self):
        registry, state, observations = cluster()
        _, _, _, identity = configured(registry, "work:a", "work:a:b")
        domain = {"uid": "host:b:shared-memory", "kind": "UMA_SHARED"}
        registry["memory_history"] = learned_history(identity, domain, (900, 900, 900, 900))
        changed = copy.deepcopy(identity); changed["source_pins"] = {"worker": "sha256:" + "d" * 64}
        self.assertEqual(memory.estimate(registry["memory_history"], changed, domain, 200)["method"], "OWNER_MINIMUM_ONLY")
        registry["policy"]["require_memory_learning"] = True
        plan = rebalance.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "BLOCKED")
        self.assertTrue(plan["baseline_policy_violations"])

    def test_planner_shared_half_duplex_rejects_opposite_traffic_but_independent_allows(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state["placements"]); target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        registry["communications"] = [
            {"source": "work:a", "target": "work:b", "bytes_per_call": 400, "messages_per_call": 0, "calls_per_window": 1, "max_latency_us": 200},
            {"source": "work:b", "target": "work:a", "bytes_per_call": 400, "messages_per_call": 0, "calls_per_window": 1, "max_latency_us": 200},
        ]
        contention(registry, observations, shared=True)
        with self.assertRaisesRegex(rebalance.Refused, "Network bottleneck capacity exhausted"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        contention(registry, observations, shared=False)
        metrics = rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertEqual(metrics["network_admission"]["status"], "ADMITTED")
        self.assertTrue(all(row["background_bytes_per_second"] == 20 for row in metrics["network_admission"]["domains"]))

    def test_network_domain_expiry_and_missing_or_contradictory_evidence_are_hard_gates(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state["placements"]); target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        model = contention(registry, observations, shared=True)
        metrics = rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertEqual(metrics["link_expires_at_epoch"], NOW + 10)
        model["links"][0]["latency_us"] = 999
        with self.assertRaisesRegex(rebalance.Refused, "contradictory"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        registry, state, observations = cluster(); registry["policy"]["require_network_contention"] = True
        target = copy.deepcopy(state["placements"]); target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        with self.assertRaisesRegex(rebalance.Refused, "Network contention registration required"):
            rebalance.validate_assignment(registry, state, observations, target, now=NOW)

    def test_narrow_shared_residual_capacity_changes_cost_and_plan_expiry(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state['placements']); target['work:a'] = slot('host:b', 'GPU-B', 'work:a:b')
        model = contention(registry, observations, shared=True)
        shared = model['bottleneck_domains'][0]
        shared['effective_bandwidth_bytes_per_second'] = shared['bandwidth_bytes_per_second'] = 70
        # 70 total - 20 background = 50 residual, narrower than the NIC's 80.
        metrics = rebalance.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertAlmostEqual(metrics['components']['migration_ms'], 100 / 50 * 1000 + 0.1)
        for work in registry['workloads']:
            work['calls_per_window'] = 1_000
        plan = rebalance.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan['status'], 'READY')
        self.assertEqual(plan['expires_at_epoch'], NOW + 10)

    def test_oom_source_baseline_repairs_only_to_supported_target_and_identity_variants_do_not_reuse(self):
        registry, state, observations = cluster()
        work, source_profile, _, source_identity = configured(registry, "work:a", "work:a:a")
        _, target_profile, _, target_identity = configured(registry, "work:a", "work:a:b")
        source_domain = {"uid": "host:a:GPU-A:vram", "kind": "VRAM"}
        target_domain = {"uid": "host:b:shared-memory", "kind": "UMA_SHARED"}
        registry["memory_history"] = memory.record(memory.empty_history(), {
            "schema": memory.OUTCOME_SCHEMA, "outcome_id": "source-oom", "verified": True, "evidence_digest": "sha256:" + "e" * 64,
            "identity": source_identity, "domain": source_domain, "completion": "OOM", "peak": None})
        for row in learned_history(target_identity, target_domain, (200, 210, 205, 208))["rows"]:
            registry["memory_history"] = memory.record(registry["memory_history"], row)
        registry["policy"]["allow_slo_repair"] = True
        plan = rebalance.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "READY")
        self.assertEqual(plan["moves"][0]["workload_uid"], "work:a")
        self.assertEqual(plan["moves"][0]["target"]["profile_uid"], target_profile["profile_uid"])
        for change in ("runtime", "profile", "workload", "hardware"):
            altered = copy.deepcopy(registry)
            altered_work, altered_profile, altered_host, _ = configured(altered, "work:a", "work:a:b")
            if change == "runtime": altered_profile["runtime_identity"] = "worker-v2"
            elif change == "profile": altered_profile["profile_uid"] = "different-profile"
            elif change == "workload": altered_work["memory_bytes"] += 1
            else: altered_host["boot_id"] = "different-boot"
            requirement, estimates = rebalance.memory_requirement(altered, altered_work, altered_profile)
            self.assertEqual(requirement["status"], "CONFIGURED")
            self.assertTrue(all(row["method"] == "OWNER_MINIMUM_ONLY" for row in estimates), change)


if __name__ == "__main__":
    unittest.main()
