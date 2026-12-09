import copy
import hashlib
import io
import time
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import cluster_owner, launch_phases, program_launch as launch


EXECUTABLE = "a" * 64


def catalog():
    nodes = {}
    profiles = {}
    for name in ("worker-a", "worker-b"):
        nodes[name] = {
            "uid": "host:" + name,
            "adapter": "scratch",
            "authority": "Dimension Walker",
            "runner": "/bin/scratch",
            "reserve_bytes": launch.GIB,
            "max_job_bytes": 8 * launch.GIB,
            "source_ref": "test:owner",
        }
        profiles[name] = {"argv": ["/bin/true"], "cwd": "/", "executable_sha256": EXECUTABLE}
    return {
        "schema": "omc-program-catalog/1",
        "authority": "OWNER_LOCAL_CONFIGURATION",
        "nodes": nodes,
        "programs": {
            "unit": {
                "kind": "batch", "memory_bytes": launch.GIB, "timeout_seconds": 10,
                "max_output_bytes": 1024, "max_disk_bytes": 1024 * 1024,
                "stdin": "workload-data", "source_ref": "test:contract", "profiles": profiles,
            }
        },
        "source_refs": ["test:owner"],
    }


def probe(_node):
    return {"at": time.time(), "ttl": 30, "available_bytes": 8 * launch.GIB,
            "owner_room_bytes": 8 * launch.GIB, "reservation": False, "owner_state": "TEST"}


def base_plan(catalog_value):
    return launch.plan(catalog_value, "unit", probe=probe, pinner=lambda *_: EXECUTABLE)


def record(catalog_value, node, elapsed, *, input_data=b"fixed", at=None, status="SUCCEEDED",
           returncode=0, binding=None):
    program = catalog_value["programs"]["unit"]
    input_sha = hashlib.sha256(input_data).hexdigest()
    return {
        "schema": "omc-program-run/1", "run_id": node + str(elapsed), "status": status,
        "returncode": returncode, "transport_error": None, "node": node, "execution_host_uid": catalog_value["nodes"][node]["uid"],
        "execution_owner": "scratch", "request": {
            "program": "unit", "program_sha256": launch.digest(program), "input_sha256": input_sha,
            "input_present": True, "memory": program["memory_bytes"],
            # A normal auto run binds its request to the whole eligible route set.
            "execution_binding_sha256": launch.execution_binding(catalog_value, "unit"),
        },
        "plan": {"program": "unit", "selected": node, "memory_bytes": program["memory_bytes"]},
        "dispatch_timing": {
            "schema": "omc-launch-dispatch-timing/1", "elapsed_seconds": elapsed,
            "observed_at": time.time() if at is None else at,
            "route_binding_sha256": launch.execution_binding(catalog_value, "unit", node) if binding is None else binding,
        },
    }


def verified_record(catalog_value, node, elapsed, *, output=b"answer", input_data=b"fixed", at=None):
    value = record(catalog_value, node, elapsed, input_data=input_data, at=at)
    expected = hashlib.sha256(output).hexdigest()
    value["request"]["expected_stdout_sha256"] = expected
    value["lifecycle"] = {
        "schema": "omc-launch-lifecycle/1",
        "phases": {
            "input_snapshot": {"status": "SNAPSHOTTED", "elapsed_seconds": 1.0,
                               "input_sha256": value["request"]["input_sha256"]},
            "owner_dispatch": {"status": "SUCCEEDED", "elapsed_seconds": elapsed},
            "result_collection": {"status": "COLLECTED", "elapsed_seconds": 2.0,
                                  "artifacts": [{"name": "stdout", "bytes": len(output), "sha256": expected}]},
            "verification": {"status": "VERIFIED", "elapsed_seconds": 0.5,
                             "expected_stdout_sha256": expected, "actual_stdout_sha256": expected},
        },
    }
    value["verified_timing"] = {
        "schema": "omc-launch-verified-timing/1", "elapsed_seconds": elapsed + 3.5,
        "observed_at": time.time() if at is None else at,
        "route_binding_sha256": value["dispatch_timing"]["route_binding_sha256"],
        "expected_stdout_sha256": expected,
        "scope": "SEQUENTIAL_INPUT_SNAPSHOT_OWNER_DISPATCH_LOCAL_COLLECTION_STDOUT_VERIFICATION",
    }
    return value


class LaunchTimingTests(unittest.TestCase):
    def test_wrong_archive_bytes_are_recorded_before_any_transfer(self):
        c = catalog()
        c["nodes"]["worker-a"]["adapter"] = "cluster-job"
        body = json.dumps({"archive_sha256": launch.sha(b"approved")}).encode()
        with tempfile.TemporaryDirectory() as tmp, patch.object(cluster_owner, "_transfer_stage") as transfer:
            with self.assertRaisesRegex(ValueError, "Archive bytes differ"):
                launch_phases.stage_for_run(c, "unit", "worker-a", "bound", body, lambda out: out.write(b"changed"), tmp)
            transfer.assert_not_called()
            receipt, = Path(tmp).glob("bound.archive-stage-*.json")
            row = json.loads(receipt.read_bytes())
            self.assertEqual((row["status"], row["input_sha256"]), ("UNCONFIRMED", launch.sha(body)))
            self.assertTrue(launch_phases.measured_window(row))

    def test_staged_runs_feed_the_normal_plan_and_replay_preserves_first_observation(self):
        from scripts.launch_timing import choose
        c = catalog()
        for host, node in c["nodes"].items():
            node.update(adapter="cluster-job", ssh=[host], python="/usr/bin/python3",
                        runner="/opt/runner", config="/opt/config", state_root="/state",
                        python_sha256=EXECUTABLE, runner_sha256=EXECUTABLE, policy_sha256=EXECUTABLE)
            c["programs"]["unit"]["profiles"][host]["argv"] = [node["python"], node["runner"], "--task", "check"]
        raw = b"fixed archive contents"
        archive = launch.sha(raw)
        body = json.dumps({"archive_sha256": archive, "revision": "1" * 40}).encode()
        stdout = b"verified output"
        expected = launch.sha(stdout)
        def planner(catalog_value, name, memory=None, on=None, prefer="auto"):
            return launch.plan(catalog_value, name, memory, on, prefer, probe=probe, pinner=lambda *_: EXECUTABLE)
        def owner(node, program, profile, key, memory, data, directory):
            start = time.time()
            (directory/"stdout").write_bytes(stdout)
            (directory/"stderr").write_bytes(b"")
            (directory/"report").write_bytes(stdout)
            return {"returncode": 0, "transport_error": None, "owner_receipt": {
                "key": key, "status": "SUCCEEDED", "host_uid": node["uid"], "elapsed_seconds": 0,
                "started_at_epoch": start, "finished_at_epoch": time.time(),
                "input_sha256": launch.sha(data), "archive_sha256": archive,
                "task_result": {"artifacts": [{"name": "report", "sha256": expected, "bytes": len(stdout)}]}}}
        def stage(node, emit, *, expected_sha256):
            sink = io.BytesIO()
            emit(sink)
            self.assertEqual(launch.sha(sink.getvalue()), expected_sha256)
            return {"status": "READY", "sha256": launch.sha(sink.getvalue()), "bytes": sink.tell(), "reused": False}

        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            source = directory/"input"
            source.write_bytes(body)
            runs = directory/"runs"
            ids = []
            with patch.object(cluster_owner, "execute", side_effect=owner) as execute, patch.object(cluster_owner, "stage", side_effect=stage):
                for host, seconds in (("worker-a", 5), ("worker-b", 1)):
                    for index in range(2):
                        key = host + str(index)
                        end = time.time()
                        window = {"started_at_epoch": end-seconds, "finished_at_epoch": end, "elapsed_seconds": seconds}
                        with patch.object(launch_phases, "clock_end", return_value=window):
                            _, observed = launch_phases.stage_for_run(c, "unit", host, key, body,
                                lambda dst: dst.write(raw), directory, external_artifacts=True)
                        saved = launch.run(c, "unit", runs, key, source, on=host, planner=planner,
                                           archive_stage=observed, expected_stdout_sha256=expected)
                        self.assertEqual(saved["status"], "SUCCEEDED", saved.get("reason"))
                        self.assertEqual(saved["lifecycle"]["phases"]["archive_stage"], observed)
                        self.assertFalse(launch_phases.collected(saved))
                        with launch_phases.external_collection(runs, saved):
                            self.assertEqual(launch.sha((runs/key/"report").read_bytes()), expected)
                        ids.append(key)
                replay = launch.run(c, "unit", runs, key, source, on=host, planner=planner,
                                    expected_stdout_sha256=expected)
                self.assertTrue(replay["replayed"])
                self.assertEqual(replay["lifecycle"], saved["lifecycle"])
                self.assertEqual(execute.call_count, 4)
            decision = planner(c, "unit")
            with patch.object(launch, "plan", return_value=decision):
                result = launch.plan_with_timing(c, "unit", runs, ids, source, expected_stdout_sha256=expected)
            self.assertEqual(result["selection_policy"], "MEASURED_STAGED_VERIFIED_TOTAL_MEDIAN")
            self.assertEqual(result["selected"], "worker-b")
            route = result["timing_selection"]["routes"]["worker-b"]
            self.assertEqual(set(route["coordinator_phases"]), {"archive_stage","owner_dispatch","verification","result_collection","external_collection"})
            self.assertEqual(route["coordinator_phases"]["archive_stage"], {"median_seconds": 1, "sample_run_ids": ids[2:]})
            for defect in ("different_input","different_archive","late_stage","missing_window","withdrawn_collection","empty_manifest"):
                records = launch.timing_records(runs, ids)
                stage_row = records[0]["lifecycle"]["phases"]["archive_stage"]
                if defect == "different_input":
                    stage_row["input_sha256"] = "a"*64
                elif defect == "different_archive":
                    records[0]["owner_receipt"]["archive_sha256"] = "b"*64
                elif defect == "late_stage":
                    stage_row["started_at_epoch"] += 20
                    stage_row["finished_at_epoch"] += 20
                elif defect == "missing_window":
                    del records[0]["lifecycle"]["phases"]["archive_stage"]
                elif defect == "empty_manifest":
                    records[0]["owner_receipt"]["task_result"]["artifacts"] = []
                else:
                    records[0]["external_collection"]["status"] = "UNCONFIRMED"
                result = choose(c, "unit", decision, records, input_sha256=launch.sha(body), input_present=True,
                                now=time.time(), expected_stdout_sha256=expected)
                first = result["timing_selection"]["routes"]["worker-a"]
                self.assertFalse(result["timing_selection"]["applied"], defect)
                reason = "ARCHIVE_STAGE_UNCONFIRMED" if defect == "missing_window" else "EXTERNAL_COLLECTION_UNCONFIRMED"
                self.assertEqual(first["rejected"][0]["reason"], reason)

            original = (runs/key/"external-collection.json").read_bytes()
            with launch_phases.external_collection(runs, replay):
                pass
            self.assertEqual(original, (runs/key/"external-collection.json").read_bytes())
            with self.assertRaisesRegex(ValueError, "artifact mismatch"):
                with launch_phases.external_collection(runs, saved):
                    raise ValueError("artifact mismatch")
            failed, = launch.timing_records(runs, [key])
            self.assertEqual(failed["external_collection"]["status"], "UNCONFIRMED")
            self.assertFalse(launch_phases.collected(failed))

    def test_reconciliation_cannot_promote_a_failed_output_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'stdout').write_bytes(b'wrong'); (root / 'stderr').write_bytes(b'')
            row = {'request': {'expected_stdout_sha256': launch.sha(b'expected')},
                   'status': 'SUCCEEDED', 'verified_timing': {}}
            launch.save_reconciled(root / 'run.json', row)
            saved = json.loads((root / 'run.json').read_bytes())
            self.assertEqual(saved['status'], 'FAILED')
            self.assertEqual(saved['output_recheck']['status'], 'FAILED')
            self.assertNotIn('verified_timing', saved)

    def test_native_cached_result_or_clock_skew_cannot_calibrate_a_new_dispatch(self):
        for adapter, receipt in (
                ("cluster-job", {"started_at_epoch": 101, "finished_at_epoch": 103, "elapsed_seconds": 1.5}),
                ("windows-job", {"at": 103, "elapsed_seconds": 1.5})):
            with self.subTest(adapter=adapter):
                result = {"owner_receipt": receipt}
                self.assertTrue(launch.fresh_dispatch_result(adapter, result, 100, 104, 4))
                self.assertFalse(launch.fresh_dispatch_result(adapter, result, 110, 114, 4))
                self.assertFalse(launch.fresh_dispatch_result(adapter, result, 100, 102, 2))
                self.assertFalse(launch.fresh_dispatch_result(adapter, {}, 100, 104, 4))

    def choose(self, records):
        from scripts.launch_timing import choose
        c = catalog()
        return choose(c, "unit", base_plan(c), records,
                      input_sha256=hashlib.sha256(b"fixed").hexdigest(), input_present=True, now=time.time())

    def test_measured_route_switch_uses_the_selected_owners_storage_preview(self):
        from scripts.launch_timing import choose

        c = catalog()
        initial = base_plan(c)
        self.assertEqual(initial["selected"], "worker-a")
        for row in initial["candidates"]:
            row["observation"]["retained_storage"] = {"status": (
                "FITS" if row["node"] == "worker-a" else "NEEDS_OWNER_MEASUREMENT")}
        initial["admission_preview"] = {"status": "PREVIEW_FITS"}
        records = [record(c, "worker-a", 8), record(c, "worker-a", 10),
                   record(c, "worker-b", 1), record(c, "worker-b", 2)]
        result = choose(c, "unit", initial, records, input_sha256=launch.sha(b"fixed"),
                        input_present=True, now=time.time())
        self.assertEqual(result["selected"], "worker-b")
        self.assertEqual(result["admission_preview"]["status"], "RECHECK_REQUIRED")
        self.assertFalse(result["reservation_created"])

    def test_complete_matching_measurements_select_lower_median(self):
        c = catalog()
        records = [record(c, "worker-a", 8), record(c, "worker-a", 10),
                   record(c, "worker-b", 3), record(c, "worker-b", 5)]
        result = self.choose(records)
        self.assertEqual(result["selected"], "worker-b")
        self.assertEqual(result["selection_policy"], "MEASURED_DISPATCH_MEDIAN")
        self.assertTrue(result["timing_selection"]["applied"])
        self.assertEqual(result["timing_selection"]["schema"], "omc-launch-timing-selection/1")

    def test_missing_or_non_matching_evidence_preserves_admission_selection(self):
        c = catalog()
        incomplete = [record(c, "worker-a", 3), record(c, "worker-a", 4), record(c, "worker-b", 100)]
        result = self.choose(incomplete)
        self.assertEqual(result["selected"], "worker-a")
        self.assertFalse(result["timing_selection"]["applied"])

        wrong_input = [record(c, "worker-a", 3), record(c, "worker-a", 4),
                       record(c, "worker-b", 100), record(c, "worker-b", 101)]
        wrong_input[0]["request"]["input_sha256"] = "0" * 64
        result = self.choose(wrong_input)
        self.assertEqual(result["selected"], "worker-a")
        self.assertFalse(result["timing_selection"]["applied"])

    def test_failed_stale_and_changed_route_records_are_not_measurements(self):
        c = catalog()
        now = time.time()
        records = [record(c, "worker-a", 2), record(c, "worker-a", 3, status="FAILED", returncode=1),
                   record(c, "worker-b", 50), record(c, "worker-b", 51, at=now - 8 * 24 * 3600)]
        result = self.choose(records)
        self.assertFalse(result["timing_selection"]["applied"])

        records = [record(c, "worker-a", 2), record(c, "worker-a", 3),
                   record(c, "worker-b", 50), record(c, "worker-b", 51, binding="changed")]
        result = self.choose(records)
        self.assertFalse(result["timing_selection"]["applied"])

    def test_equal_medians_keep_original_eligible_order(self):
        c = catalog()
        records = [record(c, "worker-a", 4), record(c, "worker-a", 6),
                   record(c, "worker-b", 4), record(c, "worker-b", 6)]
        result = self.choose(records)
        self.assertEqual(result["selected"], "worker-a")
        self.assertTrue(result["timing_selection"]["applied"])

    def test_verified_output_contract_uses_full_lifecycle_cost_only(self):
        from scripts.launch_timing import choose
        c = catalog()
        records = [verified_record(c, "worker-a", 3), verified_record(c, "worker-a", 5),
                   verified_record(c, "worker-b", 1), verified_record(c, "worker-b", 2)]
        expected = hashlib.sha256(b"answer").hexdigest()
        result = choose(c, "unit", base_plan(c), records,
                        input_sha256=hashlib.sha256(b"fixed").hexdigest(), input_present=True,
                        expected_stdout_sha256=expected, now=time.time())
        self.assertTrue(result["timing_selection"]["applied"])
        self.assertEqual(result["selected"], "worker-b")
        self.assertEqual(result["timing_selection"]["timing_scope"], "VERIFIED_TOTAL_SECONDS")
        self.assertEqual(result["timing_selection"]["routes"]["worker-b"]["median_verified_total_seconds"], 5.0)
        self.assertEqual(result["selection_policy"], "MEASURED_VERIFIED_TOTAL_MEDIAN")
        changed = copy.deepcopy(records)
        changed[0]["verified_timing"]["elapsed_seconds"] = 0.001
        decision = choose(c, "unit", base_plan(c), changed, input_sha256=hashlib.sha256(b"fixed").hexdigest(),
                          input_present=True, expected_stdout_sha256=expected, now=time.time())
        self.assertFalse(decision["timing_selection"]["applied"])
        self.assertEqual(decision["timing_selection"]["routes"]["worker-a"]["rejected"][0]["reason"],
                         "VERIFIED_PHASES_CHANGED")

        records[0]["lifecycle"]["phases"]["verification"]["status"] = "FAILED"
        result = choose(c, "unit", base_plan(c), records,
                        input_sha256=hashlib.sha256(b"fixed").hexdigest(), input_present=True,
                        expected_stdout_sha256=expected, now=time.time())
        self.assertFalse(result["timing_selection"]["applied"])
        self.assertIn("OUTPUT_VERIFICATION_UNCONFIRMED",
                      [row["reason"] for row in result["timing_selection"]["routes"]["worker-a"]["rejected"]])

    def test_run_uses_saved_evidence_records_then_replays_without_reopening_them(self):
        c = catalog()

        def planner(catalog_value, name, memory=None, on=None, prefer='auto'):
            return launch.plan(catalog_value, name, memory, on, prefer, probe=probe, pinner=lambda *_: EXECUTABLE)

        def executor(_argv, _cwd, _source, directory, _timeout, _limit):
            (directory / "stdout").write_bytes(b"ok")
            (directory / "stderr").write_bytes(b"")
            return {"returncode": 0, "transport_error": None}

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "runs"
            identifiers = []
            source = Path(tmp) / "input"
            source.write_bytes(b"fixed")
            samples = [("worker-a", 8), ("worker-a", 10), ("worker-b", 2), ("worker-b", 4)]
            for number, (host, elapsed) in enumerate(samples):
                key = "sample-" + str(number)
                with patch.object(launch.time, "monotonic", side_effect=[20, 20 + elapsed]):
                    sample = launch.run(c, "unit", root, key, source, on=host, planner=planner, executor=executor)
                self.assertEqual(sample["dispatch_timing"]["elapsed_seconds"], elapsed)
                identifiers.append(key)
            with patch.object(launch, "plan", return_value=base_plan(c)):
                preview = launch.plan_with_timing(c, "unit", root, identifiers, source)
            self.assertEqual(preview["selected"], "worker-b")
            self.assertEqual(preview["timing_selection"]["routes"]["worker-b"]["median_dispatch_seconds"], 3)
            result = launch.run(c, "unit", root, "measured", source, planner=planner,
                                executor=executor, timing_runs=tuple(reversed(identifiers)))
            self.assertEqual(result["status"], "SUCCEEDED")
            self.assertEqual(result["node"], "worker-b")
            self.assertEqual(result["request"]["timing_run_ids"], sorted(identifiers))
            self.assertTrue(result["plan"]["timing_selection"]["applied"])
            self.assertEqual(result["dispatch_timing"]["route_binding_sha256"],
                             launch.execution_binding(c, "unit", "worker-b"))

            for key in identifiers:
                (root / key / "run.json").unlink()
            replayed = launch.run(c, "unit", root, "measured", source, planner=planner,
                                  executor=executor, timing_runs=tuple(identifiers))
            self.assertTrue(replayed["replayed"])
            with self.assertRaisesRegex(ValueError, "different request"):
                launch.run(c, "unit", root, "measured", source, planner=planner,
                           executor=executor, timing_runs=())

    def test_timing_id_validation_precedes_execution(self):
        c = catalog()
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "input"; source.write_bytes(b"fixed")
            with self.assertRaisesRegex(ValueError, "Duplicate timing run ID"):
                launch.run(c, "unit", Path(tmp) / "runs", "new", source,
                           timing_runs=("same", "same"))
            with self.assertRaisesRegex(ValueError, "automatic placement"):
                launch.run(c, "unit", Path(tmp) / "runs", "new", source,
                           on="worker-a", timing_runs=("sample",))

    def test_plan_cli_passes_input_and_repeated_timing_ids_to_wrapper(self):
        c = catalog()
        with tempfile.TemporaryDirectory() as tmp:
            catalog_path = Path(tmp) / "catalog.json"
            catalog_path.write_text(json.dumps(c))
            source = Path(tmp) / "input"; source.write_bytes(b"fixed")
            expected = {"status": "READY", "selected": "worker-a"}
            output_sha = hashlib.sha256(b"answer").hexdigest()
            with patch.object(launch, "plan_with_timing", return_value=expected) as wrapper:
                self.assertEqual(launch.main(["--catalog", str(catalog_path), "plan", "unit", "--input", str(source),
                                               "--timing-run", "second", "--timing-run", "first",
                                               "--expected-stdout-sha256", output_sha]), 0)
            self.assertEqual(wrapper.call_args.args[1], "unit")
            self.assertEqual(wrapper.call_args.args[3], ["second", "first"])
            self.assertEqual(wrapper.call_args.args[4], source)
            self.assertEqual(wrapper.call_args.kwargs["expected_stdout_sha256"], output_sha)
