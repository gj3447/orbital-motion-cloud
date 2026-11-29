import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import cluster_job as job, cluster_owner, program_launch as launch


class RetainedNativeAdmissionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "owner"
        (self.root / "runs").mkdir(parents=True)
        (self.root / "packages").mkdir()
        self.config = self.root / "owner.json"
        self.config.write_text(json.dumps({"fixture": "retained-native-admission"}))
        self.policy = {
            "root": str(self.root),
            "work_root": str(self.root / "runs"),
            "host_uid": "host:inspect-eval-01",
            "policy_sha256": job.sha(self.config),
            "_path": str(self.config),
            "python_sha256": "c" * 64,
            "max_memory_bytes": 128 * job.MIB,
            "aggregate_memory_bytes": 128 * job.MIB,
            "reserve_bytes": 0,
            "max_seconds": 30,
            "max_parallel": 1,
            "cpu_cores": 1,
            "max_run_bytes": 16 * job.MIB,
            "max_retained_bytes": 64 * job.MIB,
            "max_archive_bytes": 16 * job.MIB,
            "max_package_bytes": 32 * job.MIB,
            "disk_reserve_bytes": 0,
            "tasks": {"check": "fixture"},
        }

    def request(self, key="blocked"):
        archive = "a" * 64
        (self.root / "packages" / (archive + ".tar")).write_bytes(b"fixture")
        return {
            "key": key,
            "task": "check",
            "archive_sha256": archive,
            "revision": "b" * 40,
            "memory_bytes": 128 * job.MIB,
            "timeout_seconds": 30,
            "input_sha256": "c" * 64,
            "policy_sha256": self.policy["policy_sha256"],
            "runner_sha256": job.sha(job.__file__),
            "disk_bytes": 16 * job.MIB,
        }

    def make_external_cache_missing(self):
        missing_parent = self.root.parent / "unavailable-workspace"
        self.policy.update(
            work_root=str(missing_parent / "runs"),
            cache_root=str(missing_parent / "cache"),
        )

    def test_complete_native_measurement_matches_existing_tree_rules(self):
        (self.root / "payload").write_bytes(b"payload")
        linked_directory = self.root / "linked-directory"
        target = self.root / "target"
        target.mkdir()
        (target / "hidden").write_bytes(b"not-counted-through-link")
        linked_directory.symlink_to(target, target_is_directory=True)
        self.assertEqual(job.complete_tree_bytes(self.root), job.tree_bytes(self.root))
        self.assertEqual(job.retained_bytes(self.policy), job.tree_bytes(self.root))

    def test_native_measurement_rejects_missing_root_and_read_failure(self):
        self.make_external_cache_missing()
        with self.assertRaisesRegex(job.RetainedAdmissionUnavailable, "measurement unavailable"):
            job.retained_bytes(self.policy)
        with patch.object(job.os, "scandir", side_effect=PermissionError("fixture denied")):
            with self.assertRaisesRegex(job.RetainedAdmissionUnavailable, "fixture denied"):
                job.complete_tree_bytes(self.root)
        with patch.object(job, "descriptor_tree_bytes", side_effect=RecursionError("fixture recursion")):
            with self.assertRaisesRegex(job.RetainedAdmissionUnavailable, "fixture recursion"):
                job.complete_tree_bytes(self.root)

    def test_admission_does_not_count_a_different_opened_root(self):
        other = self.root.parent.stat()
        with patch.object(job.os, "fstat", return_value=other):
            with self.assertRaisesRegex(job.RetainedAdmissionUnavailable, "changed before traversal"):
                job.complete_tree_bytes(self.root)

    def test_stage_preserves_its_independent_package_contract_when_external_retained_root_is_missing(self):
        self.make_external_cache_missing()
        cache = self.root / "storage-accounting.json"
        cache.write_text(json.dumps({
            "bytes": 123,
            "observed_at_epoch": 1,
            "policy_sha256": self.policy["policy_sha256"],
        }))
        expected = hashlib.sha256(b"stage").hexdigest()
        staged = job.stage(self.policy, expected, io.BytesIO(b"stage"), len(b"stage"))
        self.assertEqual((staged["status"], staged["reused"]), ("READY", False))
        self.assertEqual(json.loads(cache.read_text())["bytes"], 123)
        self.assertFalse((self.root / "packages" / (expected + ".incoming")).exists())
        self.assertTrue((self.root / "packages" / (expected + ".tar")).is_file())

    def test_run_refuses_incomplete_retained_measurement_without_intent_or_cache_update(self):
        cache = self.root / "storage-accounting.json"
        cache.write_text(json.dumps({
            "bytes": 456,
            "observed_at_epoch": 2,
            "policy_sha256": self.policy["policy_sha256"],
        }))
        request = self.request()
        unavailable = job.RetainedAdmissionUnavailable("Retained storage measurement unavailable: fixture")
        with patch.object(job, "memory_available", return_value=128 * job.MIB), \
                patch.object(job, "retained_bytes", side_effect=unavailable) as measured, \
                patch.object(job.subprocess, "Popen") as process:
            result = job.run(self.policy, request)
        self.assertEqual(result, job.retained_measurement_refusal(self.policy, request))
        measured.assert_called_once_with(self.policy)
        process.assert_not_called()
        self.assertEqual(json.loads(cache.read_text())["bytes"], 456)
        self.assertFalse((self.root / "runs" / request["key"]).exists())

    def test_normal_stage_and_run_measurement_remain_available(self):
        expected = hashlib.sha256(b"stage").hexdigest()
        staged = job.stage(self.policy, expected, io.BytesIO(b"stage"), len(b"stage"))
        self.assertEqual((staged["status"], staged["reused"]), ("READY", False))
        self.assertTrue((self.root / "packages" / (expected + ".tar")).is_file())
        self.assertGreater(job.retained_bytes(self.policy), 0)

    def test_cluster_adapter_maps_native_measurement_refusal_to_waiting(self):
        node = {
            "uid": "host:fixture",
            "adapter": "cluster-job",
            "authority": "Dimension Walker",
            "runner": str(Path(job.__file__).resolve()),
            "python": sys.executable,
            "config": str(self.config),
            "state_root": str(self.root),
            "ssh": ["fixture"],
            "reserve_bytes": 1024 ** 3,
            "max_job_bytes": 128 * job.MIB,
            "max_run_bytes": 128 * job.MIB,
            "disk_request_version": 1,
            "source_ref": "test:retained-native-admission",
            "policy_sha256": self.policy["policy_sha256"],
            "runner_sha256": job.sha(job.__file__),
            "python_sha256": self.policy["python_sha256"],
        }
        profile = {
            "argv": [sys.executable, str(Path(job.__file__).resolve()), "--task", "check"],
            "cwd": str(self.root),
            "executable_sha256": job.sha(sys.executable),
        }
        catalog = {
            "schema": "omc-program-catalog/1",
            "authority": "OWNER_LOCAL_CONFIGURATION",
            "nodes": {"fixture": node},
            "programs": {"check": {
                "kind": "batch",
                "memory_bytes": 128 * job.MIB,
                "timeout_seconds": 30,
                "max_output_bytes": job.MIB,
                "max_disk_bytes": 128 * job.MIB,
                "stdin": "workload-data",
                "source_ref": "test:retained-native-admission",
                "profiles": {"fixture": profile},
            }},
            "source_refs": ["test:retained-native-admission"],
        }
        source = self.root / "input.json"
        source.write_text(json.dumps({"archive_sha256": "a" * 64, "revision": "b" * 40}))
        observation = {
            "at": 1,
            "ttl": 30,
            "available_bytes": 2 * 1024 ** 3,
            "owner_room_bytes": 2 * 1024 ** 3,
            "reservation": False,
            "owner_state": "FIXTURE",
            "owner_identity": job.identity(self.policy),
        }
        def planner(*_):
            return {
                "schema": "omc-program-plan/1",
                "status": "READY",
                "selected": "fixture",
                "memory_bytes": 128 * job.MIB,
                "program": "check",
                "candidates": [{"node": "fixture", "host_uid": node["uid"], "eligible": True,
                                "observation": observation}],
                "reservation_created": False,
            }
        def transport(_, __, source, wire, *args):
            request = json.loads(source.read_text())
            refusal = {
                "schema": job.ADMISSION_REFUSAL_SCHEMA,
                "status": "REJECTED",
                "reason": job.RETAINED_MEASUREMENT_UNAVAILABLE,
                "execution_started": False,
                **{key: node[key] for key in ("uid", "policy_sha256", "runner_sha256", "python_sha256")},
                "key": request["key"],
                "input_sha256": request["input_sha256"],
                "request_sha256": job.digest(request),
            }
            refusal["host_uid"] = refusal.pop("uid")
            (wire / "stdout").write_text(json.dumps(refusal))
            return {"returncode": 0, "transport_error": None}
        with patch.object(cluster_owner, "command", return_value=["fixture"]), \
                patch.object(launch, "execute", side_effect=transport):
            result = launch.run(catalog, "check", self.root / "adapter-runs", "wait-for-measurement",
                                source, on="fixture", planner=planner)
        self.assertEqual((result["status"], result["reason"], result["execution_started"]),
                         ("WAITING", job.RETAINED_MEASUREMENT_UNAVAILABLE, False))

    def test_cluster_transport_recognizes_the_native_measurement_refusal(self):
        node = {
            "uid": "host:fixture",
            "policy_sha256": "a" * 64,
            "runner_sha256": "b" * 64,
            "python_sha256": "c" * 64,
        }
        data = json.dumps({"archive_sha256": "d" * 64, "revision": "e" * 40}).encode()
        (self.root / "wire").mkdir()

        def refusal(request):
            return {
                "schema": job.ADMISSION_REFUSAL_SCHEMA,
                "status": "REJECTED",
                "reason": job.RETAINED_MEASUREMENT_UNAVAILABLE,
                "execution_started": False,
                "host_uid": node["uid"],
                "policy_sha256": node["policy_sha256"],
                "runner_sha256": node["runner_sha256"],
                "python_sha256": node["python_sha256"],
                "key": request["key"],
                "input_sha256": request["input_sha256"],
                "request_sha256": job.digest(request),
            }

        def transport(_, __, source, wire, *args):
            (wire / "stdout").write_text(json.dumps(refusal(json.loads(source.read_text()))))
            return {"returncode": 0, "transport_error": None}

        with patch.object(cluster_owner, "command", return_value=["fixture"]), \
                patch.object(launch, "execute", side_effect=transport):
            result = cluster_owner.execute(
                node,
                {"timeout_seconds": 1},
                {"argv": [sys.executable, str(Path(job.__file__).resolve()), "--task", "check"]},
                "wait-for-measurement",
                128 * job.MIB,
                data,
                self.root / "wire",
            )
        self.assertEqual(result["admission_refused"], job.RETAINED_MEASUREMENT_UNAVAILABLE)

        for field, replacement in (
                ("request_sha256", "0" * 64),
                ("key", "other-request"),
                ("execution_started", True),
                ("schema", "omc-cluster-admission-refusal/0"),
        ):
            directory = self.root / ("wire-" + field)
            directory.mkdir()
            def malformed(_, __, source, wire, *args, field=field, replacement=replacement):
                raw = refusal(json.loads(source.read_text()))
                raw[field] = replacement
                (wire / "stdout").write_text(json.dumps(raw))
                return {"returncode": 0, "transport_error": None}
            with self.subTest(field=field), patch.object(cluster_owner, "command", return_value=["fixture"]), \
                    patch.object(launch, "execute", side_effect=malformed):
                with self.assertRaisesRegex(ValueError, "does not bind"):
                    cluster_owner.execute(
                        node, {"timeout_seconds": 1},
                        {"argv": [sys.executable, str(Path(job.__file__).resolve()), "--task", "check"]},
                        "wait-for-measurement", 128 * job.MIB, data, directory,
                    )

        transport_directory = self.root / "wire-transport"
        transport_directory.mkdir()
        with patch.object(cluster_owner, "command", return_value=["fixture"]), \
                patch.object(launch, "execute", return_value={"returncode": 255, "transport_error": "reply lost"}):
            with self.assertRaisesRegex(ValueError, "transport uncertain"):
                cluster_owner.execute(
                    node, {"timeout_seconds": 1},
                    {"argv": [sys.executable, str(Path(job.__file__).resolve()), "--task", "check"]},
                    "wait-for-measurement", 128 * job.MIB, data, transport_directory,
                )


if __name__ == "__main__":
    unittest.main()
