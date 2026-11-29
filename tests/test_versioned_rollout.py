import hashlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from scripts import cluster_owner
from scripts import program_launch as launch
from scripts import versioned_rollout as rollout


MIB = 1024 ** 2


def load_runner(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class VersionedRolloutTests(unittest.TestCase):
    def test_waiting_old_recovers_after_lost_reply_before_current_runner_executes_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            native_root = root / "native"
            (native_root / "runs").mkdir(parents=True)
            (native_root / "packages").mkdir()
            source = root / "input.json"
            wrapper = root / "fixture-python"
            wrapper.write_text(
                "#!/usr/bin/env python3\n"
                "import json, pathlib, sys\n"
                "config=pathlib.Path(sys.argv[sys.argv.index('--config')+1])\n"
                "key=sys.argv[sys.argv.index('--key')+1]\n"
                "policy=json.loads(config.read_text())\n"
                "directory=pathlib.Path(policy['root'])/'runs'/key\n"
                "if key == 'old-id':\n"
                " import time\n"
                " while not (pathlib.Path(policy['root'])/'release-old').exists(): time.sleep(.01)\n"
                "with (pathlib.Path(policy['root'])/'effects.log').open('a') as out: out.write(key+'\\n')\n"
                "(directory/'task-result.json').write_text(json.dumps({'schema':'fixture-effect/1','key':key}))\n"
                "print('fixture-effect:'+key)\n"
            )
            wrapper.chmod(0o700)
            runners = {}
            for revision in ("previous", "current"):
                path = root / (revision + "-runner.py")
                path.write_bytes(Path("scripts/cluster_job.py").read_bytes() + ("\n# " + revision + "\n").encode())
                runners[revision] = load_runner("versioned_" + revision, path)

            def policy(revision):
                runner = runners[revision]
                config = root / (revision + "-owner.json")
                config.write_text(json.dumps({"revision": revision, "root": str(native_root)}))
                return {
                    "root": str(native_root), "work_root": str(native_root / "runs"),
                    "host_uid": "host:rollout-fixture", "policy_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
                    "_path": str(config), "python": str(wrapper),
                    "python_sha256": hashlib.sha256(wrapper.read_bytes()).hexdigest(),
                    "runner_sha256": runner.sha(runner.__file__), "max_memory_bytes": 128 * MIB,
                    "aggregate_memory_bytes": 128 * MIB, "reserve_bytes": 0, "max_seconds": 30,
                    "max_parallel": 1, "cpu_cores": 1, "max_run_bytes": 16 * MIB,
                    "max_retained_bytes": 64 * MIB, "disk_reserve_bytes": 0, "tasks": {"check": "fixture"},
                }

            policies = {revision: policy(revision) for revision in runners}
            archive = native_root / "fixture.tar"
            with tarfile.open(archive, "w") as stream:
                entry = tarfile.TarInfo("fixture.txt")
                entry.size = len(b"fixture")
                stream.addfile(entry, io.BytesIO(b"fixture"))
            archive_sha256 = hashlib.sha256(archive.read_bytes()).hexdigest()
            archive.rename(native_root / "packages" / (archive_sha256 + ".tar"))
            source.write_text(json.dumps({"archive_sha256": archive_sha256, "revision": "d" * 40}))

            def catalog(revision):
                runner, owner = runners[revision], policies[revision]
                node = {
                    "uid": owner["host_uid"], "physical_host_uid": "physical:rollout-fixture",
                    "adapter": "cluster-job", "authority": "Dimension Walker", "runner": runner.__file__,
                    "python": str(wrapper), "config": owner["_path"], "state_root": owner["root"],
                    "ssh": ["fixture"], "reserve_bytes": 1024 * MIB, "max_job_bytes": 128 * MIB,
                    "source_ref": "test:versioned-rollout", "policy_sha256": owner["policy_sha256"],
                    "runner_sha256": owner["runner_sha256"], "python_sha256": owner["python_sha256"],
                }
                return launch.validate({
                    "schema": "omc-program-catalog/1", "authority": "OWNER_LOCAL_CONFIGURATION",
                    "nodes": {"fixture": node}, "source_refs": ["test:versioned-rollout"],
                    "programs": {"rollout-check": {
                        "kind": "batch", "memory_bytes": 128 * MIB, "timeout_seconds": 30,
                        "max_output_bytes": 1024 * 1024, "max_disk_bytes": 16 * MIB,
                        "stdin": "workload-data", "source_ref": "test:versioned-rollout",
                        "profiles": {"fixture": {
                            "argv": [node["python"], node["runner"], "--task", "check"],
                            "cwd": node["state_root"], "executable_sha256": node["python_sha256"],
                        }},
                    }},
                })

            previous, current = catalog("previous"), catalog("current")
            launch_root = root / "launch" / "runs"
            effects, execute_calls, first_start, blocked_new = [], [], {"pending": True}, []

            def revision_for(node):
                return next(revision for revision, owner in policies.items()
                            if owner["runner_sha256"] == node["runner_sha256"])

            def query(node, action="status", key=None, **kwargs):
                revision = revision_for(node)
                runner, owner = runners[revision], policies[revision]
                with patch.object(runner.sys, "platform", "darwin"), patch.object(runner, "memory_available", return_value=2 * 1024 * MIB):
                    if action == "status":
                        return {**runner.status(owner), "rollout_guard_version": 1}
                    self.assertEqual(action, "show")
                    directory = native_root / "runs" / key
                    return runner.result(owner, json.loads((directory / "run.json").read_text()), directory)

            def execute(node, program, profile, key, memory, data, directory, **kwargs):
                execute_calls.append(key)
                revision = revision_for(node)
                runner, owner = runners[revision], policies[revision]
                request, _ = cluster_owner.prepare_request(node, program, profile, key, memory, data, directory, **kwargs)
                if key == "old-id":
                    result = {}
                    with patch.object(runner.sys, "platform", "darwin"), patch.object(runner, "memory_available", return_value=2 * 1024 * MIB):
                        thread = threading.Thread(target=lambda: result.setdefault("raw", runner.run(owner, request)))
                        thread.start()
                        try:
                            deadline = time.monotonic() + 5
                            while time.monotonic() < deadline:
                                path = native_root / "runs" / key / "run.json"
                                if path.exists() and json.loads(path.read_text()).get("status") == "RUNNING":
                                    break
                                time.sleep(.01)
                            else:
                                self.fail("Old native run did not reach RUNNING")
                            blocked_new.append(rollout.dispatch(previous, current, launch_root, "rollout-check", "new-id",
                                                                "fixture", source, new_request=True))
                        finally:
                            (native_root / "release-old").touch()
                            thread.join(5)
                        self.assertFalse(thread.is_alive())
                    raw = result["raw"]
                else:
                    with patch.object(runner.sys, "platform", "darwin"), patch.object(runner, "memory_available", return_value=2 * 1024 * MIB):
                        raw = runner.run(owner, request)
                self.assertEqual(raw["status"], "SUCCEEDED", raw)
                self.assertEqual(raw["runner_sha256"], node["runner_sha256"])
                self.assertEqual(raw["stdout"], "fixture-effect:" + key + "\n")
                effects.append((key, revision, raw["request_sha256"], raw["stdout"]))
                if key == "old-id" and first_start["pending"]:
                    first_start["pending"] = False
                    raise OSError("lost reply after native owner commit")
                return {"returncode": 0, "transport_error": None, "owner_receipt": raw}

            def refuse(*args, **kwargs):
                return {"returncode": 125, "transport_error": None, "admission_refused": "OWNER_BUSY"}

            with patch.object(cluster_owner, "query", side_effect=query), patch.object(cluster_owner, "execute", side_effect=refuse):
                waiting = launch.run(previous, "rollout-check", launch_root, "old-id", source, on="fixture")
            self.assertEqual(waiting["status"], "WAITING")
            self.assertFalse((native_root / "runs" / "old-id").exists())

            with patch.object(cluster_owner, "query", side_effect=query), patch.object(cluster_owner, "execute", side_effect=execute):
                started = rollout.dispatch(previous, current, launch_root, "rollout-check", "old-id", "fixture", source)
                self.assertEqual((started["revision"], started["action"], started["record"]["status"]),
                                 ("previous", "RUN", "UNKNOWN"), started["record"])
                self.assertEqual((blocked_new[0]["revision"], blocked_new[0]["action"], blocked_new[0]["record"]["status"]),
                                 ("current", "RUN", "WAITING"))
                self.assertFalse((native_root / "runs" / "new-id").exists())
                before_bad = list(execute_calls)
                with self.assertRaisesRegex(ValueError, "new-request"):
                    rollout.dispatch(previous, current, launch_root, "rollout-check", "wrong-retry-id", "fixture", source)
                self.assertEqual(execute_calls, before_bad)
                self.assertEqual(len(effects), 1)
                reconciled = rollout.dispatch(previous, current, launch_root, "rollout-check", "old-id", "fixture", source)
                self.assertEqual((reconciled["revision"], reconciled["action"], reconciled["record"]["status"]), ("previous", "RECONCILE", "SUCCEEDED"))
                replayed = rollout.dispatch(previous, current, launch_root, "rollout-check", "old-id", "fixture", source)
                self.assertEqual((replayed["revision"], replayed["action"], replayed["record"]["status"]), ("previous", "REPLAY", "SUCCEEDED"))
                fresh = rollout.dispatch(previous, current, launch_root, "rollout-check", "new-id", "fixture", source)
                self.assertEqual((fresh["revision"], fresh["action"], fresh["record"]["status"]), ("current", "RUN", "SUCCEEDED"))

            self.assertEqual([row[:2] for row in effects], [("old-id", "previous"), ("new-id", "current")])
            self.assertEqual(len({row[2] for row in effects}), 2)
            self.assertEqual({row[3] for row in effects}, {"fixture-effect:old-id\n", "fixture-effect:new-id\n"})
            previous_path, current_path = root / "previous.json", launch_root.parent / "current.json"
            previous_path.write_text(json.dumps(previous))
            current_path.write_text(json.dumps(current))
            cli = [sys.executable, "-B", str(Path(__file__).resolve().parents[1] / "cli.py"), "rollout"]
            args = ["rollout-check", "--on", "fixture", "--previous-catalog", str(previous_path), "--catalog", str(current_path)]
            result = subprocess.run(cli + ["run", *args, "--id", "old-id"], capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(result.stdout)["action"], "REPLAY")
            result = subprocess.run(cli + ["run", *args, "--id", "typo"], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertFalse((launch_root / "typo").exists())
            with self.assertRaisesRegex(ValueError, "input"):
                rollout.dispatch(previous, current, launch_root, "rollout-check", "old-id", "fixture", previous_path)
            def changed_scope(node):
                status = query(node)
                if revision_for(node) == "current":
                    status["rollout_scope_sha256"] = "0" * 64
                return status

            with patch.object(cluster_owner, "query", side_effect=changed_scope):
                with self.assertRaisesRegex(ValueError, "different owner ledgers"):
                    rollout.dispatch(previous, current, launch_root, "rollout-check", "different-store",
                                     "fixture", source, new_request=True)
            self.assertFalse((launch_root / "different-store").exists())
            self.assertEqual((native_root / "effects.log").read_text().splitlines(), ["old-id", "new-id"])


if __name__ == "__main__":
    unittest.main()
