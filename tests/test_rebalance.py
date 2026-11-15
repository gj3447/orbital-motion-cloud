import copy
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout

from scripts import rebalance as r
from scripts import rebalance_learning as learning


NOW = 1_000.0


def slot(host, gpu, profile):
    return {"host_uid": host, "gpu_uuid": gpu, "profile_uid": profile}


def cluster():
    """A small registered canary cluster; graph and HSWM bytes stay opaque."""
    hosts = []
    observations = {}
    for uid, gpu, topology in (("host:a", "GPU-A", "DISCRETE"), ("host:b", "GPU-B", "UMA")):
        hosts.append({"uid": uid, "boot_id": "boot-" + uid[-1], "cpu_reserve_millicores": 100,
                      "memory_reserve_bytes": 10, "gpu_reserve_bytes": 10,
                      "memory_topology": topology,
                      "gpus": [{"uuid": gpu, "features": ["cuda", "fp16"], "numa_node": 0}]})
        observations[uid] = {
            "schema": "omc-rebalance-observation/1", "status": "OBSERVED", "host_uid": uid, "boot_id": "boot-" + uid[-1],
            "observed_at_epoch": NOW, "ttl_seconds": 60,
            "cpu": {"status": "OBSERVED", "capacity_millicores": 2_000, "available_millicores": 2_000},
            "memory": {"status": "OBSERVED", "available_bytes": 1_000},
            "admission": {"cpu": "OWNER_SCHEDULABLE", "memory": "OWNER_SCHEDULABLE"},
            "gpus": [{"uuid": gpu, "capacity_bytes": 1_000, "available_bytes": 1_000,
                      "allocation_state": "OWNER_ALLOCATABLE"}],
            "numa": [{"node": 0, "available_bytes": 1_000, "available_millicores": 2_000}],
            "topology": {"coverage": "REGISTERED_DIRECTED_LINKS_ONLY", "links": []},
        }
    for source, target, sgpu, tgpu in (("host:a", "host:b", "GPU-A", "GPU-B"),
                                       ("host:b", "host:a", "GPU-B", "GPU-A")):
        observations[source]["topology"]["links"].append({
            "from_host_uid": source, "to_host_uid": target, "from_device_uuid": sgpu,
            "to_device_uuid": tgpu, "source": "REGISTERED_MEASUREMENT",
            "source_boot_id": observations[source]["boot_id"], "target_boot_id": observations[target]["boot_id"],
            "observed_at_epoch": NOW, "ttl_seconds": 60, "bandwidth_bytes_per_second": 1_000,
            "latency_us": 100,
        })
    workloads = []
    for uid, resource in (("work:a", "res:a"), ("work:b", "res:b")):
        workloads.append({
            "uid": uid, "revision": "rev-1", "resource_ids": [resource],
            "cpu_millicores": 200, "memory_bytes": 100, "gpu_memory_bytes": 100,
            "transfer_bytes": 100, "calls_per_window": 1, "migration_mode": "REPLICABLE",
            "required_features": ["linux"], "gpu_features": ["cuda"],
            "profiles": [
                {"profile_uid": uid + ":a", "host_uid": "host:a", "gpu_uuid": "GPU-A",
                 "service_time_ms": 20.0, "queue_ms": 0.0, "warmup_ms": 1.0,
                 "features": ["linux"], "numa_node": 0},
                {"profile_uid": uid + ":b", "host_uid": "host:b", "gpu_uuid": "GPU-B",
                 "service_time_ms": 2.0, "queue_ms": 0.0, "warmup_ms": 1.0,
                 "features": ["linux"], "numa_node": 0},
            ],
        })
    context = {"usl_graph": {"schema": "usl-resource-graph/v1", "resources": [
        {"id": "res:a", "roles": ["input", "ordered:0"], "locator": "owner://a"},
        {"id": "res:b", "roles": ["input", "ordered:1"], "locator": "owner://b"},
    ]}, "hswm_read_set": {"owner_export": "opaque-original-read-set", "atom_revisions": ["atom:a@7", "atom:b@4"]}}
    registry = {"schema": "omc-rebalance-registry/1", "hosts": hosts, "workloads": workloads,
                "semantic_context_digest": r.digest(context),
                "policy": {"window_seconds": 10.0, "min_gain_ms": 0.0, "min_gain_fraction": 0.0,
                           "cooldown_seconds": 0.0, "max_network_fraction": 1.0, "max_moves": 2,
                           "max_transfer_bytes": 10_000},
                "communications": []}
    state = {"schema": "omc-rebalance-state/1", "generation": 3, "semantic_context": context,
             "placements": {"work:a": slot("host:a", "GPU-A", "work:a:a"),
                            "work:b": slot("host:a", "GPU-A", "work:b:a")},
             "last_moved_at": {"work:a": 0.0, "work:b": 0.0}}
    return registry, state, observations


def ssh_transfer_profile(now=NOW):
    """A bounded, exact SSH operation record; never a generic link reading."""
    definition = {
        "protocol": "SSH_NEW_CONNECTION_GENERATED_BYTES_V1",
        "diagnostic_scope": "DIAGNOSTIC_NOT_RESOURCE_LEASE",
        "route_uid": "route:host-a-to-host-b", "access_host_uid": "host:a",
        "route_digest": "sha256:" + "a" * 64,
        "worker_sha256": "b" * 64, "client_sha256": "c" * 64,
        "payload_bytes": 1_048_576, "connection_mode": "NEW_NO_MULTIPLEX",
        "compression": "DISABLED", "limits": {"samples": 3},
    }
    profile = {
        "schema": "omc-ssh-transfer-profile/1", "status": "VERIFIED", "uid": "transfer:a-b:1m",
        "from_host_uid": "host:a", "to_host_uid": "host:b", "observer_host_uid": "host:a",
        "source_boot_id": "boot-a", "target_boot_id": "boot-b", "definition": definition,
        "definition_digest": r.digest(definition), "payload_bytes": 1_048_576,
        "warmups": [{"verified": True, "payload_bytes": 1_048_576, "elapsed_ms": 9.0,
                     "payload_sha256": "d" * 64,
                     "source_boot_id": "boot-a", "target_boot_id": "boot-b"}], "samples": [
            {"verified": True, "payload_bytes": 1_048_576, "elapsed_ms": 12.0,
             "payload_sha256": "d" * 64, "source_boot_id": "boot-a", "target_boot_id": "boot-b"},
            {"verified": True, "payload_bytes": 1_048_576, "elapsed_ms": 10.0,
             "payload_sha256": "d" * 64, "source_boot_id": "boot-a", "target_boot_id": "boot-b"},
            {"verified": True, "payload_bytes": 1_048_576, "elapsed_ms": 11.0,
             "payload_sha256": "d" * 64, "source_boot_id": "boot-a", "target_boot_id": "boot-b"},
        ], "physical_link_bandwidth": "UNKNOWN", "network_rtt_us": "UNKNOWN",
        "observed_at_epoch": now, "ttl_seconds": 90,
    }
    profile["profile_digest"] = r.digest(profile)
    return profile


class RebalanceTests(unittest.TestCase):
    def test_cli_rejects_non_object_primary_inputs_cleanly(self):
        registry, state, observations = cluster()
        for malformed, expected in (("registry", "Registry must be an object"),
                                    ("state", "State must be an object"),
                                    ("observations", "Observations must be an object")):
            with self.subTest(malformed=malformed), tempfile.TemporaryDirectory() as directory:
                paths = {"registry": registry, "state": state, "observations": observations}
                paths[malformed] = []
                arguments = []
                for name, value in paths.items():
                    path = f"{directory}/{name}.json"
                    with open(path, "w", encoding="utf-8") as stream:
                        json.dump(value, stream)
                    arguments.extend(("--" + name, path))
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(r.main(arguments), 2)
                result = json.loads(output.getvalue())
                self.assertEqual(result["status"], "BLOCKED")
                self.assertEqual(result["reason"], expected)

    def test_resource_pressure_repairs_require_owner_confirmed_release(self):
        for resource in ('memory', 'cpu', 'gpu'):
            with self.subTest(resource=resource):
                registry, state, observations = cluster()
                registry['policy']['allow_slo_repair'] = True
                source = observations['host:a']
                if resource == 'memory':
                    source['memory']['available_bytes'] = 5
                elif resource == 'cpu':
                    source['cpu']['available_millicores'] = 50
                else:
                    source['gpus'][0]['available_bytes'] = 5
                without_release = r.make_plan(registry, state, observations, now=NOW)
                self.assertEqual(without_release['status'], 'BLOCKED')
                source['allocations'] = {work['uid']: {
                    'revision': work['revision'], 'placement': copy.deepcopy(state['placements'][work['uid']]),
                    'cpu_millicores': work['cpu_millicores'], 'memory_bytes': work['memory_bytes'],
                    'gpu_memory_bytes': work['gpu_memory_bytes']} for work in registry['workloads']}
                repaired = r.make_plan(registry, state, observations, now=NOW)
                self.assertEqual(repaired['status'], 'READY')
                self.assertTrue(repaired['slo_repair'])
                self.assertFalse(repaired['metrics']['policy_violations'])
                self.assertTrue(repaired['baseline_policy_violations'])

    def test_pressure_repair_does_not_credit_stale_or_invented_allocations(self):
        registry, state, observations = cluster()
        registry['policy']['allow_slo_repair'] = True
        observations['host:a']['memory']['available_bytes'] = 5
        for revision, amount in (('wrong-revision', 100), ('rev-1', 101)):
            observations['host:a']['allocations'] = {uid: {
                'revision': revision, 'placement': copy.deepcopy(placement),
                'cpu_millicores': 200, 'memory_bytes': amount, 'gpu_memory_bytes': 100}
                for uid, placement in state['placements'].items()}
            result = r.make_plan(registry, state, observations, now=NOW)
            self.assertEqual(result['status'], 'BLOCKED')
            self.assertEqual(result['moves'], [])

    def test_source_release_never_funds_destination_staging_or_uma_double_count(self):
        registry, state, observations = cluster()
        observations['host:a']['allocations'] = {uid: {
            'revision': 'rev-1', 'placement': copy.deepcopy(placement), 'cpu_millicores': 200,
            'memory_bytes': 100, 'gpu_memory_bytes': 100} for uid, placement in state['placements'].items()}
        # Destination UMA needs 200 bytes plus reserve for one staged workload.
        observations['host:b']['memory']['available_bytes'] = 205
        candidate = copy.deepcopy(state['placements'])
        candidate['work:a'] = slot('host:b', 'GPU-B', 'work:a:b')
        self.assert_refused(registry, state, observations, candidate, 'Memory capacity exhausted')

    def assert_refused(self, registry, state, observations, placements, message):
        with self.assertRaisesRegex(r.Refused, message):
            r.validate_assignment(registry, state, observations, placements, now=NOW)

    def test_cpu_memory_gpu_and_uma_capacity_are_shared_across_combined_moves(self):
        registry, state, observations = cluster()
        target = {uid: slot("host:b", "GPU-B", uid + ":b") for uid in state["placements"]}
        observations["host:b"]["cpu"]["available_millicores"] = 450
        self.assert_refused(registry, state, observations, target, "CPU capacity exhausted")
        observations["host:b"]["cpu"]["available_millicores"] = 1_000
        observations["host:b"]["memory"]["available_bytes"] = 300
        self.assert_refused(registry, state, observations, target, "Memory capacity exhausted")
        observations["host:b"]["memory"]["available_bytes"] = 1_000
        observations["host:b"]["gpus"][0]["available_bytes"] = 150
        self.assert_refused(registry, state, observations, target, "GPU capacity exhausted")

    def test_directed_network_staleness_transfer_and_communication_costs(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state["placements"])
        target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        metrics = r.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertAlmostEqual(metrics["components"]["migration_ms"], 100.1)
        registry["communications"] = [{"source": "work:b", "target": "work:a", "bytes_per_call": 100,
                                       "messages_per_call": 2, "calls_per_window": 3, "max_latency_us": 200}]
        metrics = r.validate_assignment(registry, state, observations, target, now=NOW)
        self.assertAlmostEqual(metrics["components"]["communication_ms"], 300.6)
        observations["host:a"]["topology"]["links"][0]["observed_at_epoch"] = NOW - 61
        self.assert_refused(registry, state, observations, target, "Stale/future network measurement")

    def test_feature_numa_and_cooldown_are_hard_gates(self):
        registry, state, observations = cluster()
        target = copy.deepcopy(state["placements"])
        target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        registry["workloads"][0]["required_features"] = ["avx512"]
        self.assert_refused(registry, state, observations, target, "Incompatible CPU/GPU/runtime features")
        registry["workloads"][0]["required_features"] = ["linux"]
        registry["workloads"][0]["numa_node"] = 0
        observations["host:b"]["numa"][0]["available_bytes"] = 10
        self.assert_refused(registry, state, observations, target, "NUMA capacity exhausted")
        observations["host:b"]["numa"][0]["available_bytes"] = 1_000
        registry["policy"]["cooldown_seconds"] = 100
        state["last_moved_at"]["work:a"] = NOW - 1
        self.assert_refused(registry, state, observations, target, "Workload cooldown")

    def test_ai_tampering_and_semantic_context_pin_are_refused(self):
        registry, state, observations = cluster()
        proposal = {"schema": "omc-rebalance-proposal/1", "state_digest": r.digest(state),
                    "registry_digest": r.digest(registry), "semantic_context_digest": r.digest(state["semantic_context"]),
                    "placements": copy.deepcopy(state["placements"])}
        proposal["placements"]["work:a"]["host_uid"] = "host:evil"
        plan = r.make_plan(registry, state, observations, proposal=proposal, now=NOW)
        self.assertEqual(plan["status"], "HOLD")
        self.assertIn("Unregistered workload placement", plan["rejected_candidates"])
        changed = copy.deepcopy(state)
        changed["semantic_context"]["usl_graph"]["resources"][0]["roles"].append("mutated")
        with self.assertRaisesRegex(r.Refused, "USL/HSWM binding context changed"):
            r.make_plan(registry, changed, observations, now=NOW)
        stale = copy.deepcopy(proposal)
        stale["state_digest"] = "sha256:stale"
        with self.assertRaisesRegex(r.Refused, "Stale AI proposal pins"):
            r.make_plan(registry, state, observations, proposal=stale, now=NOW)

    def test_enumeration_selects_dependency_colocation_and_reports_sum_cost_basis(self):
        registry, state, observations = cluster()
        state["placements"]["work:b"] = slot("host:b", "GPU-B", "work:b:b")
        registry["communications"] = [{"source": "work:a", "target": "work:b", "bytes_per_call": 500,
                                       "messages_per_call": 1, "calls_per_window": 10, "max_latency_us": 200,
                                       "local_cost_in_profile": True}]
        plan = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "READY")
        self.assertEqual(plan["placements"]["work:a"]["host_uid"], "host:b")
        self.assertEqual(plan["placements"]["work:b"]["host_uid"], "host:b")
        self.assertEqual(plan["metrics"]["objective_basis"],
                         "SUM_OF_REGISTERED_CALL_COSTS_OVER_FIXED_WINDOW; NOT_MAKESPAN_OR_GLOBAL_OPTIMUM")
        self.assertLessEqual(plan["evaluated_assignments"], r.MAX_ASSIGNMENTS)

    def test_verified_learning_changes_the_next_plan(self):
        registry, state, observations = cluster()
        # Only work:a can move; its owner prior makes B attractive until its own
        # completed, verified history shows the profile is much slower.
        registry["workloads"] = [registry["workloads"][0]]
        registry["workloads"][0]["transfer_bytes"] = 0
        state["placements"] = {"work:a": state["placements"]["work:a"]}
        state["last_moved_at"] = {"work:a": 0.0}
        before = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(before["status"], "READY")
        work, profile = registry["workloads"][0], registry["workloads"][0]["profiles"][1]
        prediction = r.prediction(registry, work, profile, observations["host:b"], learning.empty_history())
        history = learning.empty_history()
        for index in range(6):
            history = learning.record(history, prediction["profile_key"], prediction["base_ms"],
                                      prediction["features"], prediction["base_ms"] * 30.0, "verified-" + str(index))
        learned = r.prediction(registry, work, profile, observations["host:b"], history)
        self.assertEqual(learned["method"], "RIDGE_RESIDUAL_MULTIPLIER")
        self.assertGreater(learned["conservative_ms"], 20.0)
        after = r.make_plan(registry, state, observations, history=history, now=NOW)
        self.assertEqual(after["status"], "HOLD")

    def test_completed_runtime_result_is_the_only_feedback_path_to_next_plan(self):
        registry, state, observations = cluster()
        registry["workloads"] = [registry["workloads"][0]]
        registry["workloads"][0]["transfer_bytes"] = 0
        state["placements"] = {"work:a": state["placements"]["work:a"]}
        state["last_moved_at"] = {"work:a": 0.0}
        history = learning.empty_history()
        plan = r.make_plan(registry, state, observations, history=history, now=NOW)
        self.assertEqual(plan["status"], "READY")
        for index in range(6):
            result = {"schema": "omc-rebalance-runtime-result/1", "status": "COMPLETE",
                      "operation": "op-" + str(index), "plan_digest": plan["plan_digest"],
                      "registry_digest": plan["registry_digest"], "previous_state_digest": plan["state_digest"],
                      "semantic_context_digest": plan["semantic_context_digest"],
                      "history_digest": r.digest(history), "predictions": plan["metrics"]["predictions"],
                      "measurements": [{"workload_uid": "work:a", "duration_ms": 60.0, "verified": True}]}
            history = learning.record_result(history, plan, result)
        next_plan = r.make_plan(registry, state, observations, history=history, now=NOW)
        self.assertEqual(next_plan["status"], "HOLD")
        broken = copy.deepcopy(result)
        broken["predictions"] = {}
        broken["history_digest"] = r.digest(history)
        with self.assertRaisesRegex(learning.Refused, "runtime prediction pin mismatch"):
            learning.record_result(history, plan, broken)
        tampered_plan = copy.deepcopy(plan)
        tampered_plan["created_at_epoch"] += 1
        with self.assertRaisesRegex(learning.Refused, "plan digest mismatch"):
            learning.record_result(learning.empty_history(), tampered_plan, result)

    def test_partial_or_unknown_observations_fail_closed(self):
        registry, state, observations = cluster()
        del observations["host:b"]
        with self.assertRaisesRegex(r.Refused, "Missing host observation"):
            r.make_plan(registry, state, observations, now=NOW)
        registry, state, observations = cluster()
        del observations["host:b"]["gpus"][0]["allocation_state"]
        target = copy.deepcopy(state["placements"])
        target["work:a"] = slot("host:b", "GPU-B", "work:a:b")
        self.assert_refused(registry, state, observations, target, "GPU telemetry does not grant allocation")

    def test_instantaneous_idle_is_not_an_owner_admission_budget(self):
        registry, state, observations = cluster()
        observations["host:b"]["admission"]["cpu"] = "UNKNOWN"
        observations["host:b"]["cpu"]["available_millicores"] = 2_000
        plan = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "HOLD")
        self.assertIn("Owner schedulable resource budget unavailable; instantaneous usage is ranking only",
                      plan["rejected_candidates"])

    def test_baseline_slo_violation_can_be_repaired_when_cost_improves(self):
        registry, state, observations = cluster()
        state["placements"]["work:b"] = slot("host:b", "GPU-B", "work:b:b")
        registry["communications"] = [{"source": "work:a", "target": "work:b", "bytes_per_call": 1_000,
                                       "messages_per_call": 1, "calls_per_window": 1, "max_latency_us": 50,
                                       "local_cost_in_profile": True}]
        plan = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], "READY")
        self.assertFalse(plan["slo_repair"])
        self.assertTrue(plan["baseline_policy_violations"])
        self.assertEqual(plan["placements"]["work:a"]["host_uid"], "host:b")

    def test_authorized_costlier_slo_repair_is_ready_but_denied_repair_blocks(self):
        registry, state, observations = cluster()
        state["placements"]["work:b"] = slot("host:b", "GPU-B", "work:b:b")
        registry["communications"] = [{"source": "work:a", "target": "work:b", "bytes_per_call": 0,
                                       "messages_per_call": 1, "calls_per_window": 1, "max_latency_us": 50,
                                       "local_cost_in_profile": True}]
        registry["policy"]["allow_slo_repair"] = True
        repaired = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(repaired["status"], "READY")
        self.assertTrue(repaired["slo_repair"])
        registry["policy"]["allow_slo_repair"] = False
        denied = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(denied["status"], "BLOCKED")
        self.assertFalse(denied["moves"])

    def test_baseline_slo_repair_still_refuses_unknown_network_path(self):
        registry, state, observations = cluster()
        state["placements"]["work:b"] = slot("host:b", "GPU-B", "work:b:b")
        registry["communications"] = [{"source": "work:a", "target": "work:b", "bytes_per_call": 0,
                                       "messages_per_call": 1, "calls_per_window": 1, "max_latency_us": 50}]
        observations["host:a"]["topology"]["links"] = []
        with self.assertRaisesRegex(r.Refused, "Unknown/ambiguous directed network/device path"):
            r.make_plan(registry, state, observations, now=NOW)

    def test_exact_ssh_profile_is_diagnostic_only_and_does_not_change_plan_cost_or_gates(self):
        registry, state, observations = cluster()
        work = registry["workloads"][0]
        work["transfer_bytes"] = 1_048_576
        without_evidence = r.make_plan(registry, state, observations, now=NOW)
        profile = ssh_transfer_profile()
        work["transfer_profile_refs"] = [{"from_host_uid": "host:a", "to_host_uid": "host:b",
                                          "uid": profile["uid"],
                                          "definition_digest": profile["definition_digest"]}]
        observations["host:a"]["transfer_profiles"] = [profile]
        with_evidence = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(with_evidence["status"], without_evidence["status"])
        self.assertEqual(with_evidence["placements"], without_evidence["placements"])
        self.assertEqual(with_evidence["metrics"], without_evidence["metrics"])
        self.assertNotIn("transport_evidence", with_evidence["metrics"])
        evidence = with_evidence["transport_evidence"]
        self.assertEqual(evidence["scope"], "DIAGNOSTIC_NOT_PLACEMENT_COST")
        self.assertFalse(evidence["execution_authority"])
        self.assertEqual(evidence["rows"], [{
            "workload_uid": "work:a", "profile_uid": "work:a:b", "from_host_uid": "host:a",
            "to_host_uid": "host:b", "payload_bytes": 1_048_576,
            "transfer_profile_ref": work["transfer_profile_refs"][0], "status": "VERIFIED",
            "max_observed_operation_ms": 12.0, "profile_digest": profile["profile_digest"],
            "scope": "EXACT_SSH_OPERATION_ONLY; NOT_GENERIC_LINK_OR_APPLICATION_NETWORK_PERFORMANCE",
        }])

    def test_unmatched_ssh_profile_stays_unknown_and_never_masquerades_as_other_transport(self):
        registry, state, observations = cluster()
        work = registry["workloads"][0]
        profile = ssh_transfer_profile()
        work["transfer_profile_refs"] = [{"from_host_uid": "host:a", "to_host_uid": "host:b",
                                          "uid": profile["uid"],
                                          "definition_digest": profile["definition_digest"]}]
        observations["host:a"]["transfer_profiles"] = [profile]
        without_evidence = r.make_plan(*cluster(), now=NOW)
        plan = r.make_plan(registry, state, observations, now=NOW)
        self.assertEqual(plan["status"], without_evidence["status"])
        row = plan["transport_evidence"]["rows"][0]
        self.assertEqual(row["status"], "UNKNOWN")
        self.assertEqual(row["reason"], "no extrapolation")
        self.assertNotIn("max_observed_operation_ms", row)

    def test_transport_evidence_rejects_stale_endpoint_and_duplicate_source_profiles_without_throwing(self):
        registry, state, observations = cluster()
        work = registry["workloads"][0]
        profile = ssh_transfer_profile()
        work["transfer_profile_refs"] = [{"from_host_uid": "host:a", "to_host_uid": "host:b",
                                          "uid": profile["uid"],
                                          "definition_digest": profile["definition_digest"]}]
        observations["host:a"]["transfer_profiles"] = [profile]
        observations["host:b"]["observed_at_epoch"] = NOW - 61
        stale = r.transport_evidence(registry, state, observations, now=NOW)
        self.assertEqual(stale["rows"][0]["status"], "UNKNOWN")
        self.assertEqual(stale["rows"][0]["reason"], "Missing or stale endpoint observation")
        observations["host:b"]["observed_at_epoch"] = NOW
        observations["host:a"]["transfer_profiles"] = [profile, copy.deepcopy(profile)]
        duplicate = r.transport_evidence(registry, state, observations, now=NOW)
        self.assertEqual(duplicate["rows"][0]["status"], "UNKNOWN")
        self.assertEqual(duplicate["rows"][0]["reason"], "Missing or ambiguous source transfer profile")


if __name__ == "__main__":
    unittest.main()
