import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import os
import subprocess
import sys
import importlib.util
from types import SimpleNamespace

from scripts import feedback_scratch_adapter as adapter


def sha(raw): return hashlib.sha256(raw).hexdigest()


class ScratchFeedbackAdapterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"; self.state.mkdir(mode=0o700)
        self.worker = self.root / "worker.py"
        self.worker.write_text('''import json,os,pathlib,hashlib\nsource=pathlib.Path(os.environ["OMC_CLUSTER_SOURCE"]);workspace=source.parent;out=workspace/"artifacts";out.mkdir(exist_ok=True)\nrequest=json.loads(pathlib.Path(os.environ["OMC_CLUSTER_REQUEST"]).read_text()); data=b"fixture"; (out/"feedback-browser.json").write_bytes(data)\nrow={"name":"feedback-browser.json","bytes":len(data),"sha256":hashlib.sha256(data).hexdigest()}\nresult={"schema":"hoh-feedback-cluster-result/1","state":"PASS","archiveSha256":request["archive_sha256"],"baseCommit":request["revision"],"node":os.environ["OMC_CLUSTER_NODE"],"settlementBinding":request.get("settlement_binding"),"artifacts":[row]}\npathlib.Path(os.environ["OMC_CLUSTER_RESULT"]).write_text(json.dumps(result))\n''')
        self.worker.chmod(0o700)
        self.run_id = "scratch-feedback-fixture-01"
        self.metadata = {"baseCommit": "a" * 40, "candidateDigest": "b" * 64,
                         "transport": {"format": "gzip-tar", "sha256": "c" * 64, "members": 2}}

    def tearDown(self): self.temp.cleanup()

    def emit(self, output):
        import io, tarfile
        with tarfile.open(fileobj=output, mode="w|") as archive:
            for name, raw in {"candidate.tar.gz": b"candidate", "feedback-input.json": b"metadata"}.items():
                item = tarfile.TarInfo(name); item.size = len(raw); archive.addfile(item, io.BytesIO(raw))

    def request(self, stage):
        raw = {"archive_sha256": stage["archive_sha256"], "revision": "a" * 40, "key": self.run_id,
               "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
               "input_sha256": "", "policy_sha256": "d" * 64, "runner_sha256": "e" * 64, "disk_bytes": 2 * 1024**3}
        raw["input_sha256"] = sha(adapter.encoded({"archive_sha256": raw["archive_sha256"], "revision": raw["revision"]}))
        path = self.root / "request.json"; path.write_text(json.dumps(raw)); return path

    def test_sealed_stage_runs_worker_and_collects_declared_artifact(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        sealed = adapter.seal_request(self.state, self.run_id, self.request(stage))
        self.assertFalse(sealed["settlement_bound"])
        result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)
        self.assertEqual(result["status"], "SUCCEEDED")
        self.assertEqual(result["artifacts"][0]["name"], "feedback-browser.json")
        evidence = result["async_phase_evidence"]
        self.assertEqual([row["name"] for row in evidence["phases"]], ["archive_stage", "verifier", "collector"])
        self.assertEqual(evidence["phases"][0]["input_artifact"]["sha256"], sha((self.state / self.run_id / "input.json").read_bytes()))
        self.assertEqual(evidence["phases"][0]["output_artifact"]["name"], "stage.tar")
        self.assertEqual(evidence["phases"][1]["output_artifact"]["name"], "result.json")
        self.assertEqual(evidence["phases"][2]["output_artifact"]["name"], "collected-artifacts.json")
        self.assertNotEqual(evidence["attempt_id"], self.run_id)
        self.assertTrue(result["async_phase_audit"]["eligible_for_next_selection"])
        self.assertEqual(result["async_phase_audit"]["eligibility_scope"], "STRUCTURAL_COORDINATOR_EVIDENCE_ONLY")

    def test_failed_worker_keeps_the_attempt_held_with_no_invented_collector(self):
        self.worker.write_text(self.worker.read_text().replace('"PASS"', '"FAIL"') +
                               'print("chat suite failed: expected assistant reply", flush=True)\n'
                               'print("AssertionError: fixture chat error", file=__import__("sys").stderr, flush=True)\n')
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)
        self.assertEqual(result["status"], "FAILED")
        self.assertEqual([row["name"] for row in result["async_phase_evidence"]["phases"]], ["archive_stage", "verifier"])
        self.assertIsNone(result["async_phase_evidence"]["phases"][1]["output_artifact"])
        self.assertIn("PHASE_VERIFIER_FAILED", result["async_phase_audit"]["hold_reasons"])
        self.assertIn("MISSING_PHASE_COLLECTOR", result["async_phase_audit"]["hold_reasons"])
        failure = result["failure_evidence"]
        self.assertEqual(failure["scope"], "PRIVATE_MANAGED_EXCERPT_NOT_DECLARED_OR_SELECTED")
        self.assertFalse(failure["selected_for_timing"])
        self.assertEqual([row["name"] for row in failure["files"]],
                         [".worker-failure-stdout.log", ".worker-failure-stderr.log"])
        self.assertEqual(result["artifacts"], [])
        self.assertNotIn("failure_evidence", result["async_phase_evidence"])
        stored = self.state / self.run_id / "artifacts"
        self.assertIn(b"chat suite failed", (stored / ".worker-failure-stdout.log").read_bytes())
        self.assertIn(b"fixture chat error", (stored / ".worker-failure-stderr.log").read_bytes())

    def test_owner_tmpfs_placement_requires_the_current_managed_lease_and_sets_only_worker_temp_variables(self):
        reservation = "a" * 32
        project = "b" * 20
        work = self.root / "bulk" / project / "runs" / ("omc-fixture-" + reservation)
        artifacts = work / "artifacts"; state = artifacts / "feedback-scratch"
        state.mkdir(parents=True, mode=0o700)
        runtime = self.root / "runtime" / str(os.getuid())
        tmpdir = runtime / "proxmox-scratch-memory" / project / reservation
        for directory in (runtime, runtime / "proxmox-scratch-memory", runtime / "proxmox-scratch-memory" / project, tmpdir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(directory, 0o700)
        home = self.root / "home"; lease = home / ".local/state/storage-guard/leases" / (reservation + ".json")
        lease.parent.mkdir(parents=True)
        lease.write_text(json.dumps({"id": reservation, "project": project,
                                     "disk_budget_bytes": 2 * 1024**3 - adapter.MAX_OWNER_TMPFS_BYTES,
                                     "memory_budget_bytes": adapter.MAX_OWNER_TMPFS_BYTES,
                                     "budget_bytes": 2 * 1024**3,
                                     "ram_limit_bytes": 3 * 1024**3, "swap_limit_bytes": 0,
                                     "scope_unit": "omc-managed-" + reservation + ".scope"}))
        findmnt = lambda _: subprocess.CompletedProcess([], 0, stdout=b'{"filesystems":[{"fstype":"tmpfs","options":"rw,nosuid"}]}')
        with patch.dict(os.environ, {"STORAGE_ARTIFACT_DIR": str(artifacts), "STORAGE_MEMORY_TMPDIR": str(tmpdir)}, clear=False), \
                patch.object(adapter, "managed_scratch_state", return_value=state), \
                patch.object(adapter.Path, "home", return_value=home):
            placement = adapter.owner_tmpfs_placement(state, runtime_root=self.root / "runtime", findmnt=findmnt)
            workspace = self.root / "workspace"; workspace.mkdir()
            env = adapter.private_worker_environment(workspace, {}, owner_tmpfs=placement)
        self.assertEqual({env[key] for key in ("TMPDIR", "TMP", "TEMP")}, {str(tmpdir)})
        self.assertEqual(placement["scope"], "OWNER_MANAGED_PRIVATE_TMPFS/1")
        self.assertEqual((placement["issued_memory_bytes"], placement["issued_disk_bytes"]),
                         (adapter.MAX_OWNER_TMPFS_BYTES, 2 * 1024**3 - adapter.MAX_OWNER_TMPFS_BYTES))
        self.assertFalse(placement["selected_for_timing"])
        self.assertNotIn(str(tmpdir), str(placement))

    def test_owner_tmpfs_placement_rejects_a_path_outside_the_reservation(self):
        with patch.dict(os.environ, {"STORAGE_MEMORY_TMPDIR": str(self.root / "wrong")}, clear=False), \
                patch.object(adapter, "managed_scratch_state", return_value=self.state):
            with self.assertRaisesRegex(ValueError, "Managed artifacts binding changed"):
                adapter.owner_tmpfs_placement(self.state, runtime_root=self.root)

    def test_owner_tmpfs_placement_rejects_a_lease_with_the_wrong_memory_or_aggregate_budget(self):
        reservation = "c" * 32
        project = "d" * 20
        work = self.root / "bulk" / project / "runs" / ("omc-fixture-" + reservation)
        artifacts = work / "artifacts"; state = artifacts / "feedback-scratch"
        state.mkdir(parents=True, mode=0o700)
        runtime = self.root / "runtime" / str(os.getuid())
        tmpdir = runtime / "proxmox-scratch-memory" / project / reservation
        for directory in (runtime, runtime / "proxmox-scratch-memory", runtime / "proxmox-scratch-memory" / project, tmpdir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True); os.chmod(directory, 0o700)
        home = self.root / "home-2"; lease = home / ".local/state/storage-guard/leases" / (reservation + ".json")
        lease.parent.mkdir(parents=True)
        lease.write_text(json.dumps({"id": reservation, "project": project, "disk_budget_bytes": 2 * 1024**3,
                                     "memory_budget_bytes": 1, "budget_bytes": 2 * 1024**3 + 1,
                                     "ram_limit_bytes": 3 * 1024**3, "swap_limit_bytes": 0,
                                     "scope_unit": "omc-managed-" + reservation + ".scope"}))
        findmnt = lambda _: subprocess.CompletedProcess([], 0, stdout=b'{"filesystems":[{"fstype":"tmpfs","options":"rw"}]}')
        with patch.dict(os.environ, {"STORAGE_ARTIFACT_DIR": str(artifacts), "STORAGE_MEMORY_TMPDIR": str(tmpdir)}, clear=False), \
                patch.object(adapter, "managed_scratch_state", return_value=state), \
                patch.object(adapter.Path, "home", return_value=home):
            with self.assertRaisesRegex(ValueError, "lease project differs"):
                adapter.owner_tmpfs_placement(state, runtime_root=self.root / "runtime", findmnt=findmnt)

    def test_owner_tmpfs_result_is_private_and_the_existing_campaign_is_rejected(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        placement = {"schema": "omc-feedback-owner-tmpfs-placement/1", "scope": "OWNER_MANAGED_PRIVATE_TMPFS/1",
                     "selected_for_timing": False, "environment": ["TMPDIR", "TMP", "TEMP"]}
        with patch.dict(os.environ, {"STORAGE_MEMORY_TMPDIR": str(self.root)}, clear=False):
            result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False,
                                       owner_tmpfs=placement, placement=placement)
        self.assertEqual(result["temporary_placement"], placement)
        self.assertNotIn("temporary_placement", result["async_phase_evidence"])
        self.assertTrue(result["async_phase_audit"]["eligible_for_next_selection"])

        archive = "4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5"
        old = {"file": "old.json", "attempts": 2, "seconds": 2400, "perNode": 2, "node": "dev-01",
               "archive": archive, "runIds": ["old-a", "old-b"]}
        deadline = {"file": "deadline.json", "attempts": 2, "seconds": 2400, "perNode": 2, "node": "dev-01",
                    "archive": archive, "runIds": ["deadline-a", "deadline-b"]}
        tmpfs = {"file": "tmpfs.json", "attempts": 2, "seconds": 2400, "perNode": 2, "node": "dev-01",
                 "archive": archive, "runIds": ["tmpfs-a", "tmpfs-b"], "memoryBytes": 3 * 1024**3,
                 "workerRevision": adapter.DEV01_OFFLINE_DEADLINE_WORKER_REVISION,
                 "workerSha256": adapter.DEV01_OFFLINE_DEADLINE_WORKER_SHA256}
        class Controller:
            AREA = self.root
            BUDGETS = {"d01-scratch-memory-20261126": old, adapter.DEV01_OFFLINE_DEADLINE_BUDGET: deadline,
                       "d01-offline-stage-owner-tmpfs-20261130": tmpfs}
        remote = self.root / "remote"; remote.mkdir()
        ledger = {"schema": "hoh-feedback-execution/1", "maxVerifyAttempts": 2, "maxVerifySeconds": 2400,
                  "maxAttemptsPerNode": 2, "archiveSha256": archive, "fixedNode": "dev-01", "fixedRunIds": tmpfs["runIds"],
                  "parent": "hoh-feedback-mobility-d01-offline-stage-owner-tmpfs-20261130", "fixedMemoryBytes": 3 * 1024**3,
                  "fixedWorkerRevision": tmpfs["workerRevision"], "fixedWorkerSha256": tmpfs["workerSha256"],
                  "verifyAttempts": [{"runId": "tmpfs-a", "archiveSha256": archive, "node": "dev-01", "timeoutSeconds": 1200}]}
        (remote / "tmpfs.json").write_text(json.dumps(ledger))
        campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": "d01-offline-stage-owner-tmpfs-20261130",
                    "run_id": "tmpfs-a", "archive_sha256": archive, "node": "host:dev-01",
                    "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
        with patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")):
            self.assertEqual(adapter.owner_tmpfs_campaign_binding(
                self.root, campaign, variant="OWNER_BULK_CONTROL", fixture=True)[1], tmpfs)
            campaign["run_id"] = "deadline-a"
            with self.assertRaisesRegex(ValueError, "fixed HOH budget"):
                adapter.owner_tmpfs_campaign_binding(self.root, campaign, variant="OWNER_BULK_CONTROL", fixture=True)
            campaign["run_id"] = "tmpfs-a"
            tmpfs["file"] = "../tmpfs.json"
            with self.assertRaisesRegex(ValueError, "ledger path"):
                adapter.owner_tmpfs_campaign_binding(self.root, campaign, variant="OWNER_TMPFS", fixture=True)

    def test_owner_placement_modes_are_fixed_to_the_new_campaign_order(self):
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": "bulk-run", "campaign": {}})
        with patch.object(adapter, "deadline_parent_monotonic", return_value=(123.0, False)), \
                patch.object(adapter, "_run_live_campaign", return_value={"status": "FAILED"}) as live:
            adapter.run_live_dev01_offline_deadline(self.root, "bulk-run", raw, fixture=True, owner_bulk_control=True)
        self.assertEqual(live.call_args.kwargs["campaign_validator"], adapter.owner_tmpfs_campaign_binding)
        self.assertTrue(live.call_args.kwargs["owner_bulk_control"])
        self.assertFalse(live.call_args.kwargs["owner_tmpfs"])
        with patch.object(adapter, "deadline_parent_monotonic", return_value=(123.0, False)), \
                patch.object(adapter, "_run_live_campaign") as live:
            adapter.run_live_dev01_offline_deadline(self.root, "tmpfs-run", raw, fixture=True, owner_tmpfs=True)
        self.assertTrue(live.call_args.kwargs["owner_tmpfs"])
        self.assertFalse(live.call_args.kwargs["owner_bulk_control"])
        with self.assertRaisesRegex(ValueError, "Choose owner tmpfs"):
            adapter.run_live_dev01_offline_deadline(self.root, "bad-run", raw, fixture=True,
                                                    owner_tmpfs=True, owner_bulk_control=True)

    def test_owner_release_root_requires_the_private_origin_and_exact_head(self):
        release = self.root / "release"; release.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(release)], check=True)
        subprocess.run(["git", "-C", str(release), "config", "user.name", "fixture"], check=True)
        subprocess.run(["git", "-C", str(release), "config", "user.email", "fixture@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(release), "remote", "add", "origin", adapter.HOH_ORIGIN], check=True)
        (release / "controller").write_text("fixture")
        subprocess.run(["git", "-C", str(release), "add", "controller"], check=True)
        subprocess.run(["git", "-C", str(release), "commit", "-qm", "release"], check=True)
        revision = subprocess.check_output(["git", "-C", str(release), "rev-parse", "HEAD"], text=True).strip()
        with patch.object(adapter, "DEFAULT_HOH_ROOT", release):
            self.assertEqual(adapter._release_root(release, revision, "a" * 64), release)
            with self.assertRaisesRegex(ValueError, "identity differs"):
                adapter._release_root(release, "b" * 40, "a" * 64)
            subprocess.run(["git", "-C", str(release), "remote", "set-url", "origin", "https://example.invalid/HOH.git"], check=True)
            with self.assertRaisesRegex(ValueError, "identity differs"):
                adapter._release_root(release, revision, "a" * 64)

    def test_owner_release_arguments_reach_the_placement_validator(self):
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": "bulk-run", "campaign": {}})
        with patch.object(adapter, "deadline_parent_monotonic", return_value=(123.0, False)), \
                patch.object(adapter, "_run_live_campaign", return_value={"status": "FAILED"}) as live:
            adapter.run_live_dev01_offline_deadline(
                self.root, "bulk-run", raw, fixture=True, owner_bulk_control=True,
                release_revision="a" * 40, release_controller_sha256="b" * 64)
        self.assertEqual(live.call_args.kwargs["owner_release"], {
            "release_revision": "a" * 40, "release_controller_sha256": "b" * 64})

    def test_large_failure_excerpts_keep_full_digests_but_never_expand_the_public_artifact_set(self):
        self.worker.write_text(self.worker.read_text().replace('"PASS"', '"FAIL"') +
                               'print("x" * (70 * 1024), end="")\n'
                               'print("error-tail", file=__import__("sys").stderr)\n')
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)
        stdout, stderr = result["failure_evidence"]["files"]
        self.assertTrue(stdout["truncated"])
        self.assertEqual(stdout["bytes"], adapter.MAX_FAILURE_EXCERPT_BYTES)
        self.assertEqual(stderr["original_sha256"], result["stderr_sha256"])
        self.assertEqual(result["artifacts"], [])
        self.assertFalse(result["async_phase_audit"]["eligible_for_next_selection"])

    def test_fixture_attempt_ids_can_be_supplied_and_native_script_import_falls_back_to_package(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        first = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False, attempt_id="fixture-a")
        self.assertEqual(first["async_phase_evidence"]["attempt_id"], "fixture-a")
        source = Path(adapter.__file__)
        spec = importlib.util.spec_from_file_location("feedback_scratch_native", source)
        native = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(native)
        evidence, audit = native.async_phase_result("run-one", "attempt-one", {"worker_sha256": "a" * 64},
            {"name": "input", "sha256": "b" * 64, "bytes": 1}, [
                {"name": "archive_stage", "status": "SUCCEEDED", "run_id": "run-one", "attempt_id": "attempt-one", "started_at_epoch": 1, "finished_at_epoch": 2,
                 "input_artifact": {"name": "input", "sha256": "b" * 64, "bytes": 1}, "output_artifact": {"name": "stage", "sha256": "c" * 64, "bytes": 1}},
                {"name": "verifier", "status": "SUCCEEDED", "run_id": "run-one", "attempt_id": "attempt-one", "started_at_epoch": 2, "finished_at_epoch": 3,
                 "input_artifact": {"name": "stage", "sha256": "c" * 64, "bytes": 1}, "output_artifact": {"name": "result", "sha256": "d" * 64, "bytes": 1}},
                {"name": "collector", "status": "SUCCEEDED", "run_id": "run-one", "attempt_id": "attempt-one", "started_at_epoch": 3, "finished_at_epoch": 4,
                 "input_artifact": {"name": "result", "sha256": "d" * 64, "bytes": 1}, "output_artifact": {"name": "bundle", "sha256": "e" * 64, "bytes": 1}},
            ])
        self.assertEqual(evidence["attempt_id"], "attempt-one")
        self.assertTrue(audit["eligible_for_next_selection"])

    def test_audit_cli_reads_async_evidence_from_native_result(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        result = adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)
        path = self.root / "native-result.json"; path.write_text(json.dumps(result))
        audit = subprocess.run([sys.executable, "-B", "cli.py", "async-evidence", "audit", "--evidence", str(path),
                                "--require-complete"], cwd=Path(__file__).parents[1], capture_output=True, text=True)
        self.assertEqual(audit.returncode, 0, audit.stderr)
        self.assertEqual(len(json.loads(audit.stdout)["eligible_attempts"]), 1)

    def test_request_or_worker_mutation_is_rejected_before_execution(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        request = json.loads(self.request(stage).read_text()); request["revision"] = "0" * 40
        bad = self.root / "bad.json"; bad.write_text(json.dumps(request))
        with self.assertRaisesRegex(ValueError, "does not bind"):
            adapter.seal_request(self.state, self.run_id, bad)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        self.worker.write_text("changed")
        with self.assertRaisesRegex(ValueError, "worker changed"):
            adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)

    def test_settlement_binding_is_preserved_through_the_worker_result(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        path = self.request(stage); request = json.loads(path.read_text())
        binding = {"schema": "mhc-hoh-test-credit-binding/1", "job_id": self.run_id, "terms_digest": "f" * 64}
        request["settlement_binding"] = binding
        request["input_sha256"] = sha(adapter.encoded({"archive_sha256": request["archive_sha256"],
                                                       "revision": request["revision"], "settlement_binding": binding}))
        path.write_text(json.dumps(request))
        adapter.seal_request(self.state, self.run_id, path)
        self.assertEqual(adapter.run_stage(self.state, self.run_id, node="host:fixture", managed=False)["status"], "SUCCEEDED")

    def test_managed_execution_requires_the_scratch_owner_lease(self):
        stage = adapter.package_stage(self.state, self.run_id, self.metadata, self.emit, self.worker)
        adapter.seal_request(self.state, self.run_id, self.request(stage))
        with self.assertRaisesRegex(ValueError, "managed scratch reservation"):
            adapter.run_stage(self.state, self.run_id, node="host:fixture")

    def test_live_entry_refuses_execution_without_a_hoh_campaign_binding(self):
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id})
        with patch.object(adapter, "managed_scratch_state", return_value=self.state):
            with self.assertRaisesRegex(ValueError, "Scratch input"):
                adapter.run_live(self.root, self.run_id, "host:fixture", raw, 1200)

    def test_live_cli_can_bind_both_fixed_campaign_ids_from_the_input(self):
        for run_id in ("d01-feedback-scratch-20261126-01", "d01-feedback-scratch-20261126-02"):
            with self.subTest(run_id=run_id):
                raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": run_id, "campaign": {}})
                stdin = SimpleNamespace(buffer=io.BytesIO(raw))
                with patch.object(adapter.sys, "stdin", stdin), \
                        patch.object(adapter, "run_live", return_value={"status": "SUCCEEDED"}) as live:
                    self.assertEqual(adapter.main(["run-live", "--id-from-input", "--node", "host:dev-01"]), 0)
                self.assertEqual(live.call_args.args[1:3], (run_id, "host:dev-01"))
                self.assertEqual(live.call_args.args[3], raw)
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id, "campaign": {}})
        with patch.object(adapter.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))):
            with self.assertRaisesRegex(ValueError, "Choose --id"):
                adapter.main(["run-live", "--id", self.run_id, "--id-from-input", "--node", "host:dev-01"])

    def test_two_id_deadline_campaign_uses_the_same_issued_ledger_contract_and_rejects_crossing(self):
        old_ids = ["d01-feedback-scratch-20261126-01", "d01-feedback-scratch-20261126-02"]
        new_ids = ["d01-feedback-deadline-20261129-01", "d01-feedback-deadline-20261129-02"]
        archive = "a" * 64
        old = {"file": "old.json", "attempts": 2, "seconds": 2400, "perNode": 2, "node": "dev-01",
               "archive": archive, "runIds": old_ids}
        new = {"file": "new.json", "attempts": 2, "seconds": 2400, "perNode": 2, "node": "dev-01",
               "archive": archive, "runIds": new_ids, "memoryBytes": 3 * 1024**3,
               "workerRevision": adapter.DEV01_OFFLINE_DEADLINE_WORKER_REVISION,
               "workerSha256": adapter.DEV01_OFFLINE_DEADLINE_WORKER_SHA256}
        class Controller:
            AREA = self.root
            BUDGETS = {"d01-scratch-memory-20261126": old, adapter.DEV01_OFFLINE_DEADLINE_BUDGET: new}
        remote = self.root / "remote"; remote.mkdir()
        def ledger(rule, ids, rows):
            value = {"schema": "hoh-feedback-execution/1", "maxVerifyAttempts": 2, "maxVerifySeconds": 2400,
                    "maxAttemptsPerNode": 2, "archiveSha256": rule["archive"], "fixedNode": "dev-01",
                    "fixedRunIds": ids, "verifyAttempts": rows}
            if rule is new:
                value.update(parent="hoh-feedback-mobility-" + adapter.DEV01_OFFLINE_DEADLINE_BUDGET,
                             fixedMemoryBytes=rule["memoryBytes"], fixedWorkerRevision=rule["workerRevision"],
                             fixedWorkerSha256=rule["workerSha256"])
            return value
        rows = [{"runId": value, "archiveSha256": archive, "node": "dev-01", "timeoutSeconds": 1200} for value in new_ids]
        (remote / new["file"]).write_text(json.dumps(ledger(new, new_ids, rows)))
        (remote / old["file"]).write_text(json.dumps(ledger(old, old_ids, [])))
        def campaign(run_id, budget=adapter.DEV01_OFFLINE_DEADLINE_BUDGET):
            return {"schema": "hoh-feedback-scratch-campaign/1", "budget": budget, "run_id": run_id,
                    "archive_sha256": archive, "node": "host:dev-01", "memory_bytes": 3 * 1024**3,
                    "timeout_seconds": 1200}
        with patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")):
            for run_id in new_ids:
                self.assertEqual(adapter.deadline_campaign_binding(self.root, campaign(run_id), fixture=True)[1], new)
            for field in ("parent", "fixedMemoryBytes", "fixedWorkerRevision", "fixedWorkerSha256"):
                with self.subTest(ledger_field=field):
                    changed = ledger(new, new_ids, rows)
                    changed.pop(field)
                    (remote / new["file"]).write_text(json.dumps(changed))
                    with self.assertRaisesRegex(ValueError, "Issued deadline ledger"):
                        adapter.deadline_campaign_binding(self.root, campaign(new_ids[0]), fixture=True)
                    changed[field] = "other"
                    (remote / new["file"]).write_text(json.dumps(changed))
                    with self.assertRaisesRegex(ValueError, "Issued deadline ledger"):
                        adapter.deadline_campaign_binding(self.root, campaign(new_ids[0]), fixture=True)
            (remote / new["file"]).write_text(json.dumps(ledger(new, new_ids, rows)))
            with self.assertRaises(ValueError):
                adapter.deadline_campaign_binding(self.root, campaign(old_ids[0]), fixture=True)
            (remote / new["file"]).write_text(json.dumps(ledger(new, new_ids, rows[:1])))
            with self.assertRaisesRegex(ValueError, "not issued"):
                adapter.deadline_campaign_binding(self.root, campaign(new_ids[1]), fixture=True)
            (remote / new["file"]).write_text(json.dumps(ledger(new, new_ids, [rows[0], rows[0]])))
            with self.assertRaisesRegex(ValueError, "duplicate"):
                adapter.deadline_campaign_binding(self.root, campaign(new_ids[0]), fixture=True)
            with self.assertRaises(ValueError):
                adapter.deadline_campaign_binding(self.root, campaign(old_ids[0], "d01-scratch-memory-20261126"), fixture=True)

    def test_live_request_and_owner_campaign_must_identify_the_same_attempt(self):
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id,
                               "campaign": {"run_id": "other-fixture", "node": "host:dev-01"}})
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller") as owner:
            with self.assertRaisesRegex(ValueError, "run ID"):
                adapter.run_live_dev01_offline_deadline(self.root, self.run_id, raw, fixture=True)
            with self.assertRaisesRegex(ValueError, "run ID"):
                adapter.run_live(self.root, self.run_id, "host:dev-01", raw, 1200, fixture=True)
            owner.assert_not_called()

    def test_deadline_parent_never_extends_the_adapter_entry_cap(self):
        with patch.dict(os.environ, {"OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC": "1301"}, clear=False):
            with self.assertRaisesRegex(ValueError, "cannot extend"):
                adapter.deadline_parent_monotonic(100.0, 1200)
        with patch.dict(os.environ, {"OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC": "850"}, clear=False):
            self.assertEqual(adapter.deadline_parent_monotonic(100.0, 1200), (850.0, True))
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(adapter.deadline_parent_monotonic(100.0, 1200), (1300.0, False))

    def test_deadline_live_executes_fixture_with_fixed_bindings_and_default_run_live_is_unchanged(self):
        self.worker.write_text(self.worker.read_text().replace(
            'result={"schema":"hoh-feedback-cluster-result/1",',
            'result={"deadline_env":{k:os.environ.get(k) for k in ("OMC_FEEDBACK_DEV01_OFFLINE_STAGE_DEADLINE","OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC")},"schema":"hoh-feedback-cluster-result/1",'))
        probe = self.root / "deadline-probe"; probe.mkdir()
        first = adapter.package_stage(probe, self.run_id, self.metadata, self.emit, self.worker)
        rule = {"archive": first["archive_sha256"], "seconds": 1200, "attempts": 1, "perNode": 1, "node": "dev-01"}
        campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": adapter.DEV01_OFFLINE_DEADLINE_BUDGET,
                    "run_id": self.run_id, "archive_sha256": first["archive_sha256"], "node": "host:dev-01",
                    "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id, "campaign": campaign})
        class Controller:
            def package(controller_self, mode):
                self.assertEqual(mode, "verify")
                return self.metadata, {}, self.emit
        hoh_root = self.root / "deadline-hoh"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_bytes(self.worker.read_bytes())
        cache = self.root / "deadline-cache"; cache.mkdir()
        artifacts = self.root / ("reservation-" + "4" * 32) / "artifacts"; artifacts.mkdir(parents=True)
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "deadline_campaign_binding", return_value=(Controller(), rule)), \
                patch.object(adapter, "deadline_worker_from_revision", return_value=worker), \
                patch.object(adapter, "runtime_preflight", return_value={"status": "READY"}), \
                patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_SHA256", sha(worker.read_bytes())), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache), "STORAGE_ARTIFACT_DIR": str(artifacts)}, clear=False):
            value = adapter.run_live_dev01_offline_deadline(hoh_root, self.run_id, raw, fixture=True)
        self.assertEqual(value["status"], "SUCCEEDED")
        task = json.loads((self.state / self.run_id / "result.json").read_text())
        self.assertEqual(task["deadline_env"]["OMC_FEEDBACK_DEV01_OFFLINE_STAGE_DEADLINE"], "1")
        self.assertIsNotNone(task["deadline_env"]["OMC_FEEDBACK_PARENT_DEADLINE_MONOTONIC"])
        with patch.object(adapter.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))), \
                patch.object(adapter, "run_live_dev01_offline_deadline", return_value={"status": "SUCCEEDED"}) as deadline_live:
            self.assertEqual(adapter.main(["run-live-dev01-offline-deadline", "--id-from-input"]), 0)
        self.assertEqual(deadline_live.call_args.args[1:], (self.run_id, raw))
        with patch.object(adapter.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))):
            with self.assertRaisesRegex(ValueError, "Choose --id"):
                adapter.main(["run-live-dev01-offline-deadline", "--id", self.run_id, "--id-from-input"])
        with patch.object(adapter.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))), \
                patch.object(adapter, "run_live", return_value={"status": "SUCCEEDED"}) as normal_live:
            self.assertEqual(adapter.main(["run-live", "--id", self.run_id, "--node", "host:dev-01"]), 0)
        self.assertNotIn("parent_deadline_monotonic", normal_live.call_args.kwargs)

    def test_deadline_private_worker_uses_adopted_git_object_without_replacing_shared_worker(self):
        hoh_root = self.root / "deadline-owner"; scripts = hoh_root / "scripts"; scripts.mkdir(parents=True)
        worker = scripts / "feedback-cluster-worker.py"
        old_bytes = b'raise SystemExit("shared worker must not run")\n'
        new_bytes = b'print("adopted deadline worker")\n'
        worker.write_bytes(old_bytes)
        for argv in (["git", "init", str(hoh_root)], ["git", "-C", str(hoh_root), "config", "user.email", "fixture@example.test"],
                     ["git", "-C", str(hoh_root), "config", "user.name", "fixture"], ["git", "-C", str(hoh_root), "add", "scripts/feedback-cluster-worker.py"],
                     ["git", "-C", str(hoh_root), "commit", "-m", "shared worker"]):
            subprocess.run(argv, check=True, capture_output=True)
        old_revision = subprocess.check_output(["git", "-C", str(hoh_root), "rev-parse", "HEAD"], text=True).strip()
        worker.write_bytes(new_bytes)
        for argv in (["git", "-C", str(hoh_root), "add", "scripts/feedback-cluster-worker.py"],
                     ["git", "-C", str(hoh_root), "commit", "-m", "adopted deadline worker"]):
            subprocess.run(argv, check=True, capture_output=True)
        adopted_revision = subprocess.check_output(["git", "-C", str(hoh_root), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(hoh_root), "checkout", "--detach", old_revision], check=True, capture_output=True)
        rule = {"workerRevision": adopted_revision, "workerSha256": sha(new_bytes)}
        with patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_REVISION", adopted_revision), \
                patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_SHA256", sha(new_bytes)):
            private = adapter.deadline_worker_from_revision(self.state, self.run_id, hoh_root, rule, fixture=True)
            replay = adapter.deadline_worker_from_revision(self.state, self.run_id, hoh_root, rule, fixture=True)
            self.assertEqual((private, replay, private.read_bytes(), worker.read_bytes()), (private, private, new_bytes, old_bytes))
            with patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_SHA256", "0" * 64):
                with self.assertRaisesRegex(ValueError, "bytes differ"):
                    adapter.deadline_worker_from_revision(self.state, "deadline-other", hoh_root,
                                                          {**rule, "workerSha256": "0" * 64}, fixture=True)
            with patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_REVISION", "0" * 40):
                with self.assertRaisesRegex(ValueError, "unavailable"):
                    adapter.deadline_worker_from_revision(self.state, "deadline-other", hoh_root,
                                                          {**rule, "workerRevision": "0" * 40}, fixture=True)

    def test_deadline_live_runs_private_adopted_worker_then_replays_without_touching_shared_worker(self):
        self.worker.write_text(self.worker.read_text().replace(
            'result={"schema":"hoh-feedback-cluster-result/1",',
            'result={"adoptedWorker":"yes","schema":"hoh-feedback-cluster-result/1",'))
        adopted_bytes = self.worker.read_bytes()
        hoh_root = self.root / "deadline-live-owner"; scripts = hoh_root / "scripts"; scripts.mkdir(parents=True)
        shared_worker = scripts / "feedback-cluster-worker.py"
        shared_worker.write_text('raise SystemExit("shared worker must not run")\n')
        for argv in (["git", "init", str(hoh_root)], ["git", "-C", str(hoh_root), "config", "user.email", "fixture@example.test"],
                     ["git", "-C", str(hoh_root), "config", "user.name", "fixture"], ["git", "-C", str(hoh_root), "add", "scripts/feedback-cluster-worker.py"],
                     ["git", "-C", str(hoh_root), "commit", "-m", "shared worker"]):
            subprocess.run(argv, check=True, capture_output=True)
        shared_revision = subprocess.check_output(["git", "-C", str(hoh_root), "rev-parse", "HEAD"], text=True).strip()
        shared_worker.write_bytes(adopted_bytes)
        for argv in (["git", "-C", str(hoh_root), "add", "scripts/feedback-cluster-worker.py"],
                     ["git", "-C", str(hoh_root), "commit", "-m", "adopted worker"]):
            subprocess.run(argv, check=True, capture_output=True)
        adopted_revision = subprocess.check_output(["git", "-C", str(hoh_root), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(hoh_root), "checkout", "--detach", shared_revision], check=True, capture_output=True)
        probe = self.root / "deadline-live-probe"; probe.mkdir()
        stage = adapter.package_stage(probe, self.run_id, self.metadata, self.emit, self.worker)
        rule = {"archive": stage["archive_sha256"], "seconds": 2400, "attempts": 2, "perNode": 2, "node": "dev-01",
                "runIds": [self.run_id, "deadline-live-fixture-02"], "workerRevision": adopted_revision,
                "workerSha256": sha(adopted_bytes)}
        campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": adapter.DEV01_OFFLINE_DEADLINE_BUDGET,
                    "run_id": self.run_id, "archive_sha256": stage["archive_sha256"], "node": "host:dev-01",
                    "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id, "campaign": campaign})
        class Controller:
            def package(controller_self, mode):
                self.assertEqual(mode, "verify")
                return self.metadata, {}, self.emit
        cache = self.root / "deadline-live-cache"; cache.mkdir()
        artifacts = self.root / ("reservation-" + "5" * 32) / "artifacts"; artifacts.mkdir(parents=True)
        replay_state = self.root / "deadline-live-replay"; replay_state.mkdir()
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "deadline_campaign_binding", return_value=(Controller(), rule)), \
                patch.object(adapter, "runtime_preflight", return_value={"status": "READY"}), \
                patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_REVISION", adopted_revision), \
                patch.object(adapter, "DEV01_OFFLINE_DEADLINE_WORKER_SHA256", sha(adopted_bytes)), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache), "STORAGE_ARTIFACT_DIR": str(artifacts)}, clear=False):
            value = adapter.run_live_dev01_offline_deadline(hoh_root, self.run_id, raw, fixture=True)
            with patch.object(adapter, "managed_scratch_state", return_value=replay_state):
                replay = adapter.run_live_dev01_offline_deadline(hoh_root, self.run_id, raw, fixture=True)
        self.assertEqual((value["status"], replay["status"], replay["replayed"]), ("SUCCEEDED", "SUCCEEDED", True))
        self.assertEqual(shared_worker.read_text(), 'raise SystemExit("shared worker must not run")\n')
        task = json.loads((self.state / self.run_id / "result.json").read_text())
        manifest = json.loads((self.state / self.run_id / "stage.json").read_text())
        self.assertEqual((task["adoptedWorker"], manifest["worker_sha256"], Path(manifest["worker"]).read_bytes()),
                         ("yes", sha(adopted_bytes), adopted_bytes))

    @unittest.skipUnless((adapter.DEFAULT_HOH_ROOT / "scripts/feedback-cluster.py").is_file(),
                         "HOH campaign owner checkout is unavailable")
    def test_review_two_owner_issued_campaign_ids_and_reject_malformed_sibling(self):
        controller, _ = adapter.load_controller(adapter.DEFAULT_HOH_ROOT)
        budget = "d01-scratch-memory-20261126"
        rule = controller.BUDGETS[budget]
        a, b = rule["runIds"]
        remote = self.root / "remote"
        remote.mkdir()
        ledger = remote / rule["file"]
        catalog = {"programs": {"hoh-feedback-browser": {"timeout_seconds": 1200}}}
        campaign = controller.reserve_scratch_campaign(catalog, a, ledger, self.root / "runs", self.root / "receipts")
        state = json.loads(ledger.read_text())
        first, = state["verifyAttempts"]
        sibling = {**first, "runId": b}
        with patch.object(controller, "AREA", self.root), patch.object(adapter, "load_controller", return_value=(controller, "fixture")):
            for key in (a, b):
                ledger.write_text(json.dumps({**state, "verifyAttempts": [first, sibling]}))
                self.assertEqual(adapter.campaign_binding(self.root, {**campaign, "run_id": key}, fixture=True)[1], rule)
            for wrong in ([first, first], [first, sibling, sibling], [first, {**sibling, "timeoutSeconds": 1201}],
                          [first, {**sibling, "archiveSha256": "0" * 64}], [first, {**sibling, "runId": "unissued"}]):
                with self.subTest(wrong=wrong):
                    ledger.write_text(json.dumps({**state, "verifyAttempts": wrong}))
                    with self.assertRaises(ValueError):
                        adapter.campaign_binding(self.root, campaign, fixture=True)

    def test_live_entry_runs_only_after_a_bound_campaign_issues_the_exact_attempt(self):
        class Controller:
            def package(controller_self, mode):
                self.assertEqual(mode, "verify")
                return self.metadata, {}, self.emit
        first_state = self.root / "first-stage"; first_state.mkdir()
        first = adapter.package_stage(first_state, self.run_id, self.metadata, self.emit, self.worker)
        rule = {"archive": first["archive_sha256"], "seconds": 2400, "attempts": 2}
        campaign = {"schema": "hoh-feedback-scratch-campaign/1", "budget": "d01-scratch-memory-20261126",
                    "run_id": self.run_id, "archive_sha256": first["archive_sha256"], "node": "host:fixture",
                    "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200}
        raw = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id, "campaign": campaign})
        cache = self.root / "managed-cache"; cache.mkdir()
        artifacts = self.root / ("reservation-" + "1" * 32) / "artifacts"; artifacts.mkdir(parents=True)
        hoh_root = self.root / "hoh"; (hoh_root / "scripts").mkdir(parents=True)
        (hoh_root / "scripts" / "feedback-cluster-worker.py").write_bytes(self.worker.read_bytes())
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "campaign_binding", return_value=(Controller(), rule)), \
                patch.object(adapter, "runtime_preflight", return_value={"status": "READY"}), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache), "STORAGE_ARTIFACT_DIR": str(artifacts)}, clear=False):
            value = adapter.run_live(hoh_root, self.run_id, "host:fixture", raw, 1200, fixture=True)
        self.assertEqual(value["status"], "SUCCEEDED")
        second = self.root / "second-reservation"; second.mkdir()
        with patch.object(adapter, "managed_scratch_state", return_value=second), \
                patch.object(adapter, "campaign_binding", return_value=(Controller(), rule)), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            replay = adapter.run_live(hoh_root, self.run_id, "host:fixture", raw, 1200, fixture=True)
            self.assertTrue(replay["replayed"])
            altered = adapter.encoded({"schema": "omc-feedback-scratch-input/1", "run_id": self.run_id,
                "campaign": campaign, "settlement_binding": {"schema": "mhc-hoh-test-credit-binding/1",
                "job_id": self.run_id, "terms_digest": "f" * 64}})
            with self.assertRaisesRegex(ValueError, "another input"):
                adapter.run_live(hoh_root, self.run_id, "host:fixture", altered, 1200, fixture=True)

    def test_prepare_runtime_uses_prepare_package_and_never_issues_a_verify_campaign(self):
        prepare_id = "feedback-runtime-prepare-fixture-01"
        cache = self.root / "managed-cache"; cache.mkdir()
        artifacts = self.root / ("reservation-" + "2" * 32) / "artifacts"; artifacts.mkdir(parents=True)
        hoh_root = self.root / "hoh"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"
        worker.write_text('''import json,os,pathlib
source=pathlib.Path(os.environ["OMC_CLUSTER_SOURCE"])
request=json.loads(pathlib.Path(os.environ["OMC_CLUSTER_REQUEST"]).read_text())
metadata=json.loads((source/"feedback-input.json").read_text())
result={"schema":"hoh-feedback-cluster-result/1","mode":metadata["mode"],"state":"PASS",
"archiveSha256":request["archive_sha256"],"baseCommit":request["revision"],
"node":os.environ["OMC_CLUSTER_NODE"],"settlementBinding":None,"artifacts":[]}
pathlib.Path(os.environ["OMC_CLUSTER_RESULT"]).write_text(json.dumps(result))
''')
        worker.chmod(0o700)
        metadata = {"schema": "hoh-feedback-cluster-input/1", "mode": "prepare", "baseCommit": "a" * 40,
                    "sourceScope": "PINNED_PUBLIC_TOOLCHAIN", "candidateDigest": "b" * 64,
                    "ownedPatchSha256": "c" * 64, "files": {"browser-runtime/package.json": sha(b"package"),
                    "browser-runtime/package-lock.json": sha(b"lock")}}
        def emit(output):
            import io, tarfile
            with tarfile.open(fileobj=output, mode="w|") as archive:
                for name, raw in {**{"browser-runtime/package.json": b"package",
                                    "browser-runtime/package-lock.json": b"lock"},
                                  "feedback-input.json": adapter.encoded(metadata)}.items():
                    item = tarfile.TarInfo(name); item.size = len(raw); archive.addfile(item, io.BytesIO(raw))
        class Controller:
            def package(controller_self, mode):
                self.assertEqual(mode, "prepare")
                return metadata, {}, emit
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache), "STORAGE_ARTIFACT_DIR": str(artifacts)}, clear=False):
            result = adapter.prepare_runtime_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
            self.assertEqual((result["schema"], result["status"], result["archive_sha256"]),
                             (adapter.PREPARE_RESULT_SCHEMA, "SUCCEEDED", sha((self.state / prepare_id / "prepare-stage.tar").read_bytes())))
            self.assertIn("node", result["runtime"]["missing"])
            self.assertEqual(result["verify_dependencies"]["status"], "NOT_PREPARED")
            replay = adapter.prepare_runtime_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
            self.assertTrue(replay["replayed"])
        self.assertFalse((self.state / prepare_id / "input.json").exists())

    def verify_package(self, *, corrupt_vendor=False, registry="https://registry.npmjs.org/fixture/-/fixture-1.0.0.tgz",
                       include_private=False):
        import base64
        import io
        import tarfile
        vendor = b"vendor-package" if not corrupt_vendor else b"corrupted-vendor"
        expected_vendor = b"vendor-package"
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(expected_vendor).digest()).decode()
        package = b'{"name":"fixture-backend","private":true}'
        lock = adapter.encoded({"name": "fixture-backend", "lockfileVersion": 3, "requires": True,
                                "packages": {"": {"name": "fixture-backend"},
                                "node_modules/fixture": {"resolved": "file:vendor/fixture.tgz", "integrity": integrity},
                                "node_modules/remote": {"resolved": registry, "integrity": integrity}}})
        candidate_files = {"repo/backend/ts/package.json": package, "repo/backend/ts/package-lock.json": lock,
                           "repo/backend/ts/vendor/fixture.tgz": vendor}
        if include_private:
            candidate_files["repo/private-source.txt"] = b"private source must not enter npm workspace"
        candidate = io.BytesIO()
        with tarfile.open(fileobj=candidate, mode="w:gz") as archive:
            for name, raw in candidate_files.items():
                item = tarfile.TarInfo(name); item.size = len(raw); archive.addfile(item, io.BytesIO(raw))
        packed = candidate.getvalue()
        metadata = {"schema": "hoh-feedback-cluster-input/1", "mode": "verify", "baseCommit": "a" * 40,
                    "sourceScope": "BASE_COMMIT_PLUS_ISOLATED_OWNED_PATCH_NOT_CLEAN_COMMIT",
                    "candidateDigest": "b" * 64, "ownedPatchSha256": "c" * 64,
                    "files": {name: sha(raw) for name, raw in candidate_files.items()},
                    "transport": {"format": "gzip-tar", "sha256": sha(packed), "members": len(candidate_files),
                                  "expandedBytes": sum(len(raw) for raw in candidate_files.values())}}
        def emit(output):
            with tarfile.open(fileobj=output, mode="w|") as archive:
                for name, raw in {"candidate.tar.gz": packed, "feedback-input.json": adapter.encoded(metadata)}.items():
                    item = tarfile.TarInfo(name); item.size = len(raw); archive.addfile(item, io.BytesIO(raw))
        outer = io.BytesIO(); emit(outer)
        return metadata, emit, sha(outer.getvalue())

    def test_prepare_dependencies_uses_exact_verify_lock_then_offline_rechecks(self):
        prepare_id = "feedback-verify-deps-fixture-01"
        cache = self.root / "managed-cache"; cache.mkdir()
        hoh_root = self.root / "hoh-verify"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_text("pass\n")
        metadata, emit, fixed_archive = self.verify_package(include_private=True)
        class Controller:
            BUDGETS = {"d01-scratch-memory-20261126": {"archive": fixed_archive}}
            def package(controller_self, mode):
                self.assertEqual(mode, "verify")
                return metadata, {}, emit
        calls = []
        def npm(command, **kwargs):
            calls.append((command, kwargs))
            return SimpleNamespace(returncode=0, stdout=b"npm-ok", stderr=b"")
        runtime = {"status": "READY", "node": "/fixture/node", "npm_cli": "/fixture/npm-cli.js",
                   "node_sha256": "a" * 64, "npm_cli_sha256": "b" * 64, "node_version": "v24.21.0",
                   "node_source": "project"}
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")), \
                patch.object(adapter, "node_npm_runtime", return_value=runtime), \
                patch.object(adapter.subprocess, "run", side_effect=npm), \
                patch.object(adapter.time, "monotonic", side_effect=[0, 0, 10]), \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache), "SENSITIVE_NPM_TOKEN": "must-not-leak"}, clear=False):
            result = adapter.prepare_verify_dependencies_live(hoh_root, prepare_id, "host:dev-01", timeout=20, fixture=True)
            self.assertEqual((result["schema"], result["status"], result["offline_recheck"]),
                             (adapter.DEPENDENCY_RESULT_SCHEMA, "SUCCEEDED", "PASSED"))
            self.assertEqual(len(calls), 2)
            self.assertNotIn("--offline", calls[0][0])
            self.assertIn("--offline", calls[1][0])
            self.assertNotIn("SENSITIVE_NPM_TOKEN", calls[0][1]["env"])
            self.assertEqual(calls[0][1]["env"]["npm_config_registry"], adapter.NPM_REGISTRY)
            self.assertNotEqual(calls[0][1]["env"]["npm_config_userconfig"], calls[0][1]["env"]["npm_config_globalconfig"])
            self.assertTrue(Path(calls[0][1]["env"]["npm_config_userconfig"]).is_file())
            self.assertTrue(Path(calls[0][1]["env"]["npm_config_globalconfig"]).is_file())
            self.assertEqual((calls[0][1]["timeout"], calls[1][1]["timeout"]), (20, 10))
            self.assertFalse((self.state / prepare_id / "dependency-prepared" / "private-source.txt").exists())
            replay = adapter.prepare_verify_dependencies_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
            self.assertTrue(replay["replayed"])
            self.assertEqual(len(calls), 2)

    def test_prepare_dependencies_rejects_vendor_lock_mismatch_before_npm(self):
        prepare_id = "feedback-verify-deps-bad-lock"
        cache = self.root / "managed-cache"; cache.mkdir()
        hoh_root = self.root / "hoh-verify"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_text("pass\n")
        metadata, emit, fixed_archive = self.verify_package(corrupt_vendor=True)
        class Controller:
            BUDGETS = {"d01-scratch-memory-20261126": {"archive": fixed_archive}}
            def package(controller_self, mode): return metadata, {}, emit
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")), \
                patch.object(adapter.subprocess, "run") as npm, \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            with self.assertRaisesRegex(ValueError, "vendor integrity"):
                adapter.prepare_verify_dependencies_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
            npm.assert_not_called()

    def test_prepare_dependencies_rejects_non_npm_registry_before_npm(self):
        prepare_id = "feedback-verify-deps-bad-registry"
        cache = self.root / "managed-cache"; cache.mkdir()
        hoh_root = self.root / "hoh-verify"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_text("pass\n")
        metadata, emit, fixed_archive = self.verify_package(registry="https://example.invalid/fixture.tgz")
        class Controller:
            BUDGETS = {"d01-scratch-memory-20261126": {"archive": fixed_archive}}
            def package(controller_self, mode): return metadata, {}, emit
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")), \
                patch.object(adapter.subprocess, "run") as npm, \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            with self.assertRaisesRegex(ValueError, "public npm registry"):
                adapter.prepare_verify_dependencies_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
            npm.assert_not_called()

    def test_prepare_dependencies_reports_online_npm_failure_without_offline_retry(self):
        prepare_id = "feedback-verify-deps-npm-failure"
        cache = self.root / "managed-cache"; cache.mkdir()
        hoh_root = self.root / "hoh-verify"; (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_text("pass\n")
        metadata, emit, fixed_archive = self.verify_package()
        class Controller:
            BUDGETS = {"d01-scratch-memory-20261126": {"archive": fixed_archive}}
            def package(controller_self, mode): return metadata, {}, emit
        runtime = {"status": "READY", "node": "/fixture/node", "npm_cli": "/fixture/npm-cli.js",
                   "node_sha256": "a" * 64, "npm_cli_sha256": "b" * 64, "node_version": "v24.21.0",
                   "node_source": "project"}
        failure = SimpleNamespace(returncode=17, stdout=b"", stderr=b"registry failure")
        with patch.object(adapter, "managed_scratch_state", return_value=self.state), \
                patch.object(adapter, "load_controller", return_value=(Controller(), "fixture")), \
                patch.object(adapter, "node_npm_runtime", return_value=runtime), \
                patch.object(adapter.subprocess, "run", return_value=failure) as npm, \
                patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(cache)}, clear=False):
            result = adapter.prepare_verify_dependencies_live(hoh_root, prepare_id, "host:dev-01", fixture=True)
        self.assertEqual((result["status"], result["failure_stage"], result["returncode"]), ("FAILED", "ONLINE_NPM_CI", 17))
        npm.assert_called_once()

    def resume_dependency_fixture(self, suffix="one"):
        run_id, receipt_id = "feedback-verify-deps-resume-" + suffix, ({"one": "a", "two": "b", "three": "c"}[suffix] * 32)
        project = self.root / ("project-resume-" + suffix)
        cache = project / "cache"; cache.mkdir(parents=True)
        hoh_root = self.root / ("hoh-resume-" + suffix); (hoh_root / "scripts").mkdir(parents=True)
        worker = hoh_root / "scripts" / "feedback-cluster-worker.py"; worker.write_text("pass\n")
        metadata, emit, _ = self.verify_package()
        old_work = project / "runs" / ("omc-feedback-verify-dependencies-" + receipt_id)
        old_state = old_work / "artifacts/feedback-scratch"; old_state.mkdir(parents=True)
        manifest = adapter.package_stage(old_state, run_id, metadata, emit, worker)
        backend, _, digests = adapter.sealed_verify_backend(old_state / run_id, manifest)
        prepared = adapter.dependency_workspace(old_state / run_id / "dependency-prepared", backend, digests["lock_sha256"])
        lock = json.loads(backend["package-lock.json"])
        installed = {"lockfileVersion": 3, "packages": {name: value for name, value in lock["packages"].items() if name}}
        target = prepared / "node_modules"; target.mkdir()
        (target / ".package-lock.json").write_text(json.dumps(installed))
        hold, record, replay = adapter.begin_dependency_prepare(cache, run_id, manifest, digests["lock_sha256"])
        self.assertIsNone(replay); hold.close()
        receipts = self.root / ("receipts-" + suffix); receipts.mkdir()
        receipt = {"schema": "storage-job-receipt/v1", "id": receipt_id,
                   "label": "omc-feedback-verify-dependencies", "project": project.name, "exit_code": -15,
                   "reason": "command completed", "work_dir": str(old_work)}
        (receipts / (receipt_id + ".json")).write_text(json.dumps(receipt))
        marker = self.root / ("resume-" + suffix + ".argv")
        node = self.root / ("resume-" + suffix + "-node")
        node.write_text("#!/bin/sh\nprintf '%s\n' \"$@\" > '" + str(marker) + "'\nprintf offline-ok\n")
        node.chmod(0o700)
        npm = self.root / ("resume-" + suffix + "-npm.js"); npm.write_text("fixture npm\n")
        runtime = {"status": "READY", "node": str(node), "npm_cli": str(npm),
                   "node_sha256": "a" * 64, "npm_cli_sha256": "b" * 64,
                   "node_version": "v24.21.0", "node_source": "project"}
        return {"run_id": run_id, "receipt_id": receipt_id, "cache": cache, "hoh_root": hoh_root,
                "old_state": old_state, "receipts": receipts, "record": record, "runtime": runtime, "marker": marker}

    def test_resume_dependencies_runs_only_one_offline_check_after_released_receipt(self):
        setup = self.resume_dependency_fixture("one")
        with (
            patch.object(adapter, "managed_scratch_state", return_value=self.state),
            patch.object(adapter, "node_npm_runtime", return_value=setup["runtime"]),
            patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(setup["cache"])}, clear=False),
        ):
            result = adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                                setup["receipt_id"], fixture=True, receipt_root=setup["receipts"])
            self.assertEqual((result["status"], result["offline_recheck"], result["resume_receipt_id"]),
                             ("SUCCEEDED", "PASSED", setup["receipt_id"]))
            self.assertIn("--offline", setup["marker"].read_text())
            with self.assertRaisesRegex(ValueError, "not resumable"):
                adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                           setup["receipt_id"], fixture=True, receipt_root=setup["receipts"])
        self.assertEqual(setup["marker"].read_text().count("--offline"), 1)

    def test_resume_dependencies_rejects_changed_stage_live_lease_and_wrong_receipt(self):
        setup = self.resume_dependency_fixture("two")
        (setup["old_state"] / setup["run_id"] / "stage.json").write_text(json.dumps({
            **json.loads((setup["old_state"] / setup["run_id"] / "stage.json").read_text()), "worker_sha256": "0" * 64}))
        with (
            patch.object(adapter, "managed_scratch_state", return_value=self.state),
            patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(setup["cache"])}, clear=False),
        ):
            with self.assertRaisesRegex(ValueError, "worker differs"):
                adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                           setup["receipt_id"], fixture=True, receipt_root=setup["receipts"])
        setup = self.resume_dependency_fixture()
        leases = setup["receipts"].parent / "leases"; leases.mkdir()
        (leases / (setup["receipt_id"] + ".json")).write_text("{}")
        with (
            patch.object(adapter, "managed_scratch_state", return_value=self.state),
            patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(setup["cache"])}, clear=False),
        ):
            with self.assertRaisesRegex(ValueError, "lease is still active"):
                adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                           setup["receipt_id"], fixture=True, receipt_root=setup["receipts"])
            with self.assertRaisesRegex(ValueError, "receipt"):
                adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                           "b" * 32, fixture=True, receipt_root=setup["receipts"])
        setup = self.resume_dependency_fixture("three")
        stage = setup["old_state"] / setup["run_id"] / "stage.tar"
        stage.write_bytes(stage.read_bytes() + b"changed")
        with (
            patch.object(adapter, "managed_scratch_state", return_value=self.state),
            patch.dict(os.environ, {"STORAGE_PROJECT_CACHE": str(setup["cache"])}, clear=False),
        ):
            with self.assertRaisesRegex(ValueError, "source archive changed"):
                adapter.resume_verify_dependencies_offline(setup["hoh_root"], setup["run_id"], "host:dev-01", 90,
                                                           setup["receipt_id"], fixture=True, receipt_root=setup["receipts"])

    def test_offline_resume_cli_requires_receipt_and_dispatches_only_the_resume_path(self):
        receipt = "a" * 32
        with patch.object(adapter, "resume_verify_dependencies_offline",
                          return_value={"status": "SUCCEEDED"}) as resume:
            self.assertEqual(adapter.main(["prepare-dependencies", "--id", "feedback-verify-deps-cli",
                                           "--offline-only", "--resume-receipt", receipt]), 0)
        resume.assert_called_once_with(adapter.DEFAULT_HOH_ROOT, "feedback-verify-deps-cli", "host:dev-01", 1200, receipt)
        with self.assertRaisesRegex(ValueError, "requires the original"):
            adapter.main(["prepare-dependencies", "--id", "feedback-verify-deps-cli", "--offline-only"])

    def test_real_hoh_worker_offline_mode_stops_before_runtime_download(self):
        worker = Path(__file__).resolve().parents[2] / "HOH" / "scripts" / "feedback-cluster-worker.py"
        if not worker.is_file():
            self.skipTest("HOH worker checkout is unavailable")
        source, cache = self.root / "source", self.root / "cache"
        source.mkdir(); cache.mkdir()
        metadata = {"schema": "hoh-feedback-cluster-input/1", "mode": "prepare", "baseCommit": "c" * 40,
                    "sourceScope": "FIXTURE", "candidateDigest": "d" * 64, "files": {}}
        (source / "feedback-input.json").write_text(json.dumps(metadata))
        request = {"archive_sha256": "e" * 64, "revision": "c" * 40, "key": self.run_id,
                   "task": "feedback-browser", "memory_bytes": 3 * 1024**3, "timeout_seconds": 1200,
                   "input_sha256": "f" * 64, "policy_sha256": "1" * 64, "runner_sha256": "2" * 64}
        request_path, result_path = self.root / "request.json", self.root / "result.json"
        request_path.write_text(json.dumps(request))
        env = {**os.environ, "OMC_CLUSTER_SOURCE": str(source), "OMC_CLUSTER_CACHE": str(cache),
               "OMC_CLUSTER_RESULT": str(result_path), "OMC_CLUSTER_REQUEST": str(request_path),
               "OMC_CLUSTER_NODE": "host:fixture", "OMC_FEEDBACK_OFFLINE": "1"}
        value = subprocess.run([sys.executable, str(worker)], cwd=self.root, env=env, capture_output=True, text=True)
        self.assertNotEqual(value.returncode, 0)
        self.assertIn("Offline runtime requires pinned Node", value.stderr)
        self.assertEqual(json.loads(result_path.read_text())["state"], "FAIL")
        self.assertFalse((self.root / "node.tar.xz").exists())
        self.assertFalse((self.root / "deb").exists())

    def test_runtime_inventory_and_preflight_use_the_worker_cache_and_sealed_locks(self):
        cache = self.root / "cache"
        cache.mkdir()
        initial = adapter.runtime_inventory(cache)
        self.assertEqual(set(initial["missing"]), set(initial["components"]))
        self.assertIsNone(initial["node_source"])
        self.assertEqual(list(cache.iterdir()), [])
        shared = self.root / "tools/node-v24.21.0-linux-x64/bin/node"
        shared.parent.mkdir(parents=True)
        shared.write_bytes(b"fixture-node")
        runtime = cache / "feedback-runtime"
        pw = runtime / "playwright-1.63.0"
        pw.mkdir(parents=True)
        (pw / "package.json").write_bytes(b"package")
        (pw / "package-lock.json").write_bytes(b"lock")
        (runtime / "browsers").mkdir()
        (cache / "npm").mkdir()
        with patch.object(adapter, "SHARED_NODE_SHA256", sha(b"fixture-node")):
            inventory = adapter.runtime_inventory(cache)
            self.assertEqual(inventory["node_source"], "shared")
            self.assertEqual(set(inventory["missing"]), {"private_libraries", "font_match", "font_cache"})
            self.assertEqual(adapter.runtime_preflight(cache)["status"], "WAITING_RUNTIME")
            (runtime / "font-cache").mkdir()
            (runtime / "libraries/usr/bin").mkdir(parents=True)
            (runtime / "libraries/READY").touch()
            (runtime / "libraries/usr/bin/fc-match").touch()
            files = {"browser-runtime/package.json": b"package", "browser-runtime/package-lock.json": b"lock",
                     "repo/backend/ts/package-lock.json": b"backend"}
            with patch.object(adapter, "candidate_members", return_value=files), \
                    patch.object(adapter.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout="v24.21.0")):
                self.assertEqual(adapter.runtime_preflight(cache, self.state)["status"], "READY")
                (pw / "package-lock.json").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "lock differs"):
                    adapter.runtime_preflight(cache, self.state)

    def test_dependency_node_probe_does_not_require_browser_or_font_runtime(self):
        cache = self.root / "cache"; cache.mkdir()
        node = cache / "feedback-runtime/node-v24.21.0-linux-x64/bin/node"
        node.parent.mkdir(parents=True)
        node.write_text("#!/bin/sh\nprintf 'v24.21.0\\n'\n")
        node.chmod(0o700)
        npm = cache / "feedback-runtime/node-v24.21.0-linux-x64/lib/node_modules/npm/bin/npm-cli.js"
        npm.parent.mkdir(parents=True); npm.write_text("fixture npm\n")
        with patch.object(adapter, "SHARED_NODE_SHA256", sha(node.read_bytes())):
            value = adapter.node_npm_runtime(cache)
        self.assertEqual((value["status"], value["node_version"], value["node_source"]),
                         ("READY", "v24.21.0", "project"))
        self.assertIn("chromium_cache", adapter.runtime_inventory(cache)["missing"])


if __name__ == "__main__": unittest.main()
