import json
import subprocess
import unittest
from unittest.mock import patch

from scripts import development_probe as probe


METADATA = {
    "catalog_sha256": "a" * 64,
    "program_sha256": "b" * 64,
    "route_bindings": {
        "inspect-eval-01": "c" * 64,
        "windows-metahumo-wsl": "d" * 64,
    },
    "route_identities": {
        "inspect-eval-01": {"host_uid": "host:inspect-eval-01", "physical_host_uid": "host:proxmox"},
        "windows-metahumo-wsl": {"host_uid": "host:windows-metahumo-wsl", "physical_host_uid": "host:windows-metahumo"},
    },
    "evaluation_reserve_bytes": 4 * probe.program_launch.GIB,
}


def comparison(*, eval_eligible=True, wsl_eligible=True, eval_parent="host:proxmox",
               wsl_parent="host:windows-metahumo", reservation=False):
    rows = []
    for name, eligible, parent in (
        ("inspect-eval-01", eval_eligible, eval_parent),
        ("windows-metahumo-wsl", wsl_eligible, wsl_parent),
    ):
        rows.append({
            "node": name,
            "host_uid": METADATA["route_identities"][name]["host_uid"],
            "physical_host_uid": parent,
            "eligible": eligible,
            "reason": None if eligible else "MEMORY_RESERVE",
            "observed_at_epoch": 100.0,
            "ttl_seconds": 30,
        })
    return {
        "schema": "omc-comparison-routes/1",
        "program": probe.PROGRAM,
        "memory_bytes": probe.MEMORY_BYTES,
        "catalog_sha256": METADATA["catalog_sha256"],
        "reservation_created": reservation,
        "checked_at_epoch": 101.0,
        "status": "TWO_PHYSICAL_ROUTES" if eval_eligible and wsl_eligible else "INSUFFICIENT_PHYSICAL_ROUTES",
        "routes": rows,
    }


class DevelopmentProbeTests(unittest.TestCase):
    def evaluate(self, value):
        with patch.object(probe, "_catalog_metadata", return_value=METADATA), \
                patch.object(probe, "_read_compare_plan", return_value=value):
            return probe.evaluate("eval-wsl-3g")

    def test_matching_fixed_routes_are_readiness_only(self):
        result = self.evaluate(comparison())
        self.assertEqual((result["status"], result["reason"]),
                         ("MATCH", "TWO_DISTINCT_ELIGIBLE_PHYSICAL_PARENTS"))
        self.assertFalse(result["evidence"]["runtime_effects"])
        self.assertEqual([row["execution_binding_sha256"] for row in result["evidence"]["routes"]],
                         ["c" * 64, "d" * 64])
        self.assertEqual(result["evidence"]["evaluation_reserve_bytes"], 4 * probe.program_launch.GIB)

    def test_native_exit_two_keeps_the_resource_reason_and_rejects_unrelated_errors(self):
        value = comparison(eval_eligible=False)
        response = subprocess.CompletedProcess([], 2, stdout=json.dumps(value).encode())
        with patch.object(probe, "_catalog_metadata", return_value=METADATA), patch.object(
                probe.subprocess, "run", return_value=response):
            self.assertEqual(probe.evaluate(probe.CHECK_ID)["reason"], "MEMORY_RESERVE")
            response.stdout = b'{"status":"REJECTED"}'
            self.assertEqual(probe.evaluate(probe.CHECK_ID)["status"], "UNKNOWN")

    def test_old_memory_sample_cannot_wake_or_hold_a_resource_action(self):
        for eligible in (True, False):
            value = comparison(eval_eligible=eligible)
            value["checked_at_epoch"] = 200
            self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")

    def test_ineligible_or_same_physical_parent_waits(self):
        self.assertEqual(self.evaluate(comparison(eval_eligible=False))["status"], "WAITING")
        metadata = {**METADATA, "route_identities": {**METADATA["route_identities"],
            "windows-metahumo-wsl": {"host_uid": "host:windows-metahumo-wsl", "physical_host_uid": "host:proxmox"}}}
        value = comparison(wsl_parent="host:proxmox")
        with patch.object(probe, "_catalog_metadata", return_value=metadata), \
                patch.object(probe, "_read_compare_plan", return_value=value):
            result = probe.evaluate("eval-wsl-3g")
        self.assertEqual((result["status"], result["reason"]),
                         ("WAITING", "PHYSICAL_ROUTE_COMPARISON_INCOMPLETE"))

    def test_unknown_observation_does_not_become_a_resource_wait(self):
        value = comparison(eval_eligible=False)
        value["routes"][0]["reason"] = "STALE_OBSERVATION"
        self.assertEqual((self.evaluate(value)["status"], self.evaluate(value)["reason"]),
                         ("UNKNOWN", "STALE_OBSERVATION"))
        value = comparison(eval_eligible=False)
        value["routes"][0]["reason"] = None
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")
        value = comparison()
        value["routes"][0]["host_uid"] = "host:unverified"
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")

    def test_only_native_identity_refusal_is_a_known_wait(self):
        from scripts import cluster_owner
        value = comparison(eval_eligible=False, wsl_eligible=False)
        eval_row, wsl = value["routes"]
        del wsl["observed_at_epoch"], wsl["ttl_seconds"]
        wsl.update(adapter="cluster-job", reason=cluster_owner.INTERPRETER_ERROR)
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")
        wsl["owner_admission"] = dict(cluster_owner.INTERPRETER_REFUSAL)
        known = self.evaluate(value)
        self.assertEqual((known["status"], known["reason"]), ("WAITING", "WAITING_INTERPRETER_REVISION"))
        self.assertFalse(known["evidence"]["reservation_created"])
        self.assertEqual(known["evidence"]["routes"][0]["reason"], "MEMORY_RESERVE")
        self.assertEqual(known["evidence"]["routes"][1]["owner_refusal_code"], "INTERPRETER_CHANGED")
        eval_row["reason"] = "connection timed out"
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")
        eval_row["reason"] = "MEMORY_RESERVE"
        wsl["owner_admission"]["observation_verified"] = True
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")
        wsl["owner_admission"]["observation_verified"] = False
        wsl["eligible"] = True
        self.assertEqual(self.evaluate(value)["status"], "UNKNOWN")

    def test_extra_route_cannot_make_the_fixed_pair_match(self):
        value = comparison(eval_eligible=False)
        value["routes"].append({
            "node": "other", "host_uid": "host:other", "physical_host_uid": "host:third",
            "eligible": True, "reason": None, "observed_at_epoch": 100.0, "ttl_seconds": 30,
        })
        value["status"] = "TWO_PHYSICAL_ROUTES"
        self.assertEqual((self.evaluate(value)["status"], self.evaluate(value)["reason"]),
                         ("WAITING", "MEMORY_RESERVE"))

    def test_contract_mismatch_and_timeout_are_unknown(self):
        invalid = comparison(reservation=True)
        self.assertEqual(self.evaluate(invalid)["status"], "UNKNOWN")
        with patch.object(probe, "_catalog_metadata", return_value=METADATA), \
                patch.object(probe, "_read_compare_plan", side_effect=subprocess.TimeoutExpired("compare", 45)):
            self.assertEqual(probe.evaluate("eval-wsl-3g")["reason"], "COMPARE_PLAN_TIMEOUT")

    def test_unknown_check_does_not_probe(self):
        with patch.object(probe, "_read_compare_plan") as read:
            result = probe.evaluate("other")
        self.assertEqual((result["status"], result["reason"]), ("UNKNOWN", "UNKNOWN_CHECK_ID"))
        read.assert_not_called()
