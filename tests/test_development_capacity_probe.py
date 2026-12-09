import copy
import unittest
from unittest.mock import patch


class DevelopmentCapacityProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from scripts import development_capacity_probe as probe
        from scripts import program_launch as launch

        cls.probe = probe
        cls.launch = launch

    def catalog(self):
        node = {
            "uid": "host:windows-metahumo-wsl",
            "authority": "Dimension Walker",
            "adapter": "cluster-job",
            "source_ref": "fixture",
            "ssh": ["fixture-wsl"],
            "python": "/usr/bin/python3",
            "runner": "/opt/omc/cluster_job.py",
            "config": "/opt/omc/owner.json",
            "state_root": "/opt/omc/state",
            "policy_sha256": "a" * 64,
            "runner_sha256": "b" * 64,
            "python_sha256": "c" * 64,
            "reserve_bytes": 4 * self.launch.GIB,
            "max_job_bytes": 6 * self.launch.GIB,
            "max_run_bytes": self.probe.DISK_BYTES,
            "disk_request_version": 1,
            "physical_host_uid": "host:windows-metahumo",
        }
        program = {
            "kind": "batch",
            "source_ref": "fixture",
            "memory_bytes": self.probe.MEMORY_BYTES,
            "timeout_seconds": 1200,
            "max_output_bytes": 1024,
            "max_disk_bytes": self.probe.DISK_BYTES,
            "stdin": "workload-data",
            "data_class": "DW_PRIVATE",
            "profiles": {
                self.probe.NODE: {
                    "argv": ["/usr/bin/python3", "-B", "worker.py"],
                    "cwd": "/opt/omc",
                    "executable_sha256": "d" * 64,
                },
            },
        }
        return {
            "schema": "omc-program-catalog/1",
            "authority": "OWNER_LOCAL_CONFIGURATION",
            "source_refs": ["fixture"],
            "nodes": {self.probe.NODE: node},
            "programs": {self.probe.PROGRAM: program},
        }

    def plan(self, catalog, *, status="READY", eligible=True, retained="FITS",
             at=100.0, age=1.0, delay=0.0, reservation=False):
        node = catalog["nodes"][self.probe.NODE]
        identity = {
            "host_uid": node["uid"],
            **{
                key: node[key]
                for key in ("policy_sha256", "runner_sha256", "python_sha256")
            },
        }
        ticket = self.launch.run_ticket(
            catalog, self.probe.PROGRAM, self.probe.NODE, self.probe.MEMORY_BYTES,
            self.probe.FIXED_INPUT_SHA256, True, None,
        )
        storage = {
            "schema": "omc-retained-storage-preflight/1",
            "status": retained,
            "requested_disk_bytes": self.probe.DISK_BYTES,
            "retained_bytes": 10,
            "retained_limit_bytes": self.probe.DISK_BYTES + 20,
            "reserved_disk_bytes": 10,
            "observation_age_seconds": age,
            "status_observation_elapsed_seconds": delay,
            "available_bytes": self.probe.DISK_BYTES,
        }
        if retained == "BLOCKED":
            storage.update(retained_bytes=self.probe.DISK_BYTES + 1,
                           retained_limit_bytes=self.probe.DISK_BYTES + 1,
                           reserved_disk_bytes=0,
                           available_bytes=0)
        row = {
            "node": self.probe.NODE,
            "host_uid": node["uid"],
            "eligible": eligible,
            "reason": None if eligible else "Retained owner storage budget",
            "observation": {
                "at": at,
                "ttl": 30,
                "reservation": False,
                "owner_identity": identity,
                "retained_storage": storage,
            },
        }
        plan = {
            "schema": "omc-program-plan/1",
            "program": self.probe.PROGRAM,
            "catalog_sha256": self.launch.digest(catalog),
            "memory_bytes": self.probe.MEMORY_BYTES,
            "status": status,
            "selected": self.probe.NODE if eligible else None,
            "candidates": [row],
            "reservation_created": reservation,
            "admission_preview": {"status": "PREVIEW_FITS"},
        }
        if status == "READY":
            plan["run_ticket"] = ticket
            if retained == "NEEDS_OWNER_MEASUREMENT":
                plan["admission_preview"] = {"status": "RECHECK_REQUIRED"}
        else:
            plan["admission_preview"] = {"status": "NO_SELECTED_ROUTE"}
            row.pop("observation")
            row["owner_admission"] = {"retained_storage": storage}
        return plan

    def classify(self, plan, catalog, *, now=101.0, elapsed=0.0):
        return self.probe.classify(plan, catalog, self.probe.FIXED_INPUT_SHA256,
                                   now=now, elapsed=elapsed)

    def test_interpreter_refusal_holds_without_a_capacity_measurement(self):
        catalog = self.catalog()
        plan = self.plan(catalog, status="WAITING", eligible=False)
        row, = plan["candidates"]
        row["reason"] = "Cluster query failed: Interpreter changed"
        refusal = {"resource": "EXECUTOR_IDENTITY", "code": "INTERPRETER_CHANGED",
                   "next_action": "VERIFY_PACKAGE_AND_REENROLL_OWNER", "observation_verified": False}
        row["owner_admission"] = refusal
        result = self.classify(plan, catalog)
        self.assertEqual((result["status"], result["reason"]), ("WAITING", "WAITING_INTERPRETER_REVISION"))
        self.assertFalse(result["evidence"]["capacity_observed"])
        self.assertNotIn("retained_storage", result["evidence"])
        for fields in ({"observation_verified": True}, {"retained_storage": {}}, {"code": "OTHER"}):
            with self.subTest(fields=fields):
                row["owner_admission"] = {**refusal, **fields}
                self.assertEqual(self.classify(plan, catalog)["status"], "UNKNOWN")

    def test_exact_fresh_fit_is_the_only_match(self):
        catalog = self.catalog()
        result = self.classify(self.plan(catalog), catalog)
        self.assertEqual((result["status"], result["reason"]), ("MATCH", "FITS"))
        self.assertFalse(result["evidence"]["reservation_created"])
        self.assertEqual(result["evidence"]["execution_binding_sha256"],
                         self.launch.execution_binding(catalog, self.probe.PROGRAM, self.probe.NODE))

    def test_owner_measurement_and_native_waiting_are_not_fits(self):
        catalog = self.catalog()
        measurement = self.classify(self.plan(catalog, retained="NEEDS_OWNER_MEASUREMENT"), catalog)
        self.assertEqual(measurement["status"], "WAITING")
        native = self.plan(catalog, status="WAITING", eligible=False)
        native["candidates"][0]["reason"] = "MEMORY_RESERVE"
        self.assertEqual(self.classify(native, catalog)["status"], "UNKNOWN")
        contradictory = self.classify(self.plan(catalog, retained="BLOCKED"), catalog)
        self.assertEqual(contradictory["status"], "UNKNOWN")

    def test_owner_admission_retained_storage_block_is_waiting(self):
        catalog = self.catalog()
        value = self.plan(catalog, status="WAITING", eligible=False, retained="BLOCKED")
        result = self.classify(value, catalog)
        self.assertEqual(result["status"], "WAITING")

    def test_binding_and_reservation_tampering_are_unknown(self):
        catalog = self.catalog()
        for mutate in (
            lambda value: value.update(catalog_sha256="e" * 64),
            lambda value: value.update(reservation_created=True),
            lambda value: value["run_ticket"].update(input_sha256="f" * 64),
            lambda value: value["candidates"][0]["observation"]["owner_identity"].update(policy_sha256="f" * 64),
        ):
            with self.subTest(mutate=mutate):
                value = self.plan(catalog)
                mutate(value)
                self.assertEqual(self.classify(value, catalog)["status"], "UNKNOWN")

    def test_expired_future_and_inconsistent_storage_are_unknown(self):
        catalog = self.catalog()
        cases = (
            self.plan(catalog, at=60.0),
            self.plan(catalog, at=102.0),
            self.plan(catalog, age=301.0),
        )
        for value in cases:
            self.assertEqual(self.classify(value, catalog)["status"], "UNKNOWN")
        invalid = self.plan(catalog)
        storage = invalid["candidates"][0]["observation"]["retained_storage"]
        storage.update(retained_bytes=self.probe.DISK_BYTES + 1,
                       retained_limit_bytes=self.probe.DISK_BYTES,
                       reserved_disk_bytes=0)
        self.assertEqual(self.classify(invalid, catalog)["status"], "UNKNOWN")

    def test_ready_sample_age_uses_owner_observation_and_preflight_delay(self):
        catalog = self.catalog()
        self.assertEqual(self.classify(self.plan(catalog, age=299.0), catalog, now=101.0, elapsed=2.0)["status"],
                         "MATCH")
        self.assertEqual(self.classify(self.plan(catalog, age=299.0), catalog, now=102.0, elapsed=0.0)["status"],
                         "UNKNOWN")

    def test_classify_is_total_for_malformed_values(self):
        catalog = self.catalog()
        for value in (None, {}, {"candidates": []}, copy.deepcopy(self.plan(catalog))):
            if isinstance(value, dict) and "candidates" in value:
                value["program"] = "other"
            result = self.classify(value, catalog)
            self.assertEqual(result["status"], "UNKNOWN")
            self.assertIn("reason", result)

    def test_w08_uses_only_original_preflight_and_exact_input(self):
        catalog = self.catalog()
        ready = self.plan(catalog)
        waiting = self.plan(catalog, status="WAITING", eligible=False, retained="BLOCKED")
        waiting["candidates"][0]["reason"] = "Cluster owner changed: policy_sha256"
        review = {
            "status": "REVIEWED", "runtimeEffects": False, "nextAction": "PRESERVE_ORIGINAL_ROUTE_OR_OBTAIN_OWNER_REPLAN",
            "input": {"status": "MATCH", "sha256": self.probe.FIXED_INPUT_SHA256},
            "originalCatalog": {"binding": {"requestMatches": True, "executionBindingSha256": "original"}},
            "currentCatalog": {"binding": {"requestMatches": False, "executionBindingSha256": "current"}},
            "record": {"status": "WAITING"},
            "preflight": {"original": {"status": "READ", "plan": waiting},
                          "current": {"status": "READ", "plan": ready}},
        }
        with patch.object(self.launch, "load", return_value=catalog), \
                patch.object(self.probe.versioned_rollout, "review", return_value=review) as read, \
                patch.object(self.probe.time, "time", return_value=101.0) as clock:
            result = self.probe.observe_original()
            self.assertTrue(read.call_args.kwargs["probe_owner"])
            self.assertEqual(result["status"], "WAITING")
            self.assertEqual(result["evidence"]["route_reason"], waiting["candidates"][0]["reason"])
            review["preflight"]["original"]["plan"] = ready
            result = self.probe.observe_original()
            self.assertEqual(result["status"], "MATCH")
            self.assertEqual(result["evidence"]["valid_until_epoch"], 130.0)
            clock.return_value = 131.0
            self.assertEqual(self.probe.observe_original()["reason"], "W08_ORIGINAL_PREVIEW_EXPIRED")
            review["input"]["sha256"] = "changed"
            self.assertEqual(self.probe.observe_original()["status"], "UNKNOWN")


if __name__ == "__main__":
    unittest.main()
