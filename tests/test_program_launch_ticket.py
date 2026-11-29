import copy
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from scripts import program_launch as launch
from test_program_launch import HASH_EXECUTABLE, catalog, planning, probe


class RunTicketTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.catalog = catalog()
        self.catalog_file = self.root / "catalog.json"
        self.catalog_file.write_text(json.dumps(self.catalog))
        self.input = self.root / "input.bin"
        self.input.write_bytes(b"fixed workload")
        self.plan_file = self.root / "plan.json"
        self.runs = self.root / "runs"

    def invoke(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(io.StringIO()):
            status = launch.main(["--catalog", str(self.catalog_file), *args])
        return status, json.loads(output.getvalue())

    def make_plan(self, expected_stdout_sha256=None):
        options = ["--expected-stdout-sha256", expected_stdout_sha256] if expected_stdout_sha256 else []
        native_plan = launch.plan

        def observed_plan(*args):
            return native_plan(*args, probe=probe, pinner=lambda *a: "a" * 64)

        with patch.object(launch, "plan", side_effect=observed_plan):
            status, plan = self.invoke("plan", "hash", "--input", str(self.input), *options)
        self.assertEqual(status, 0, plan)
        self.plan_file.write_text(json.dumps(plan))
        return plan["run_ticket"]

    def test_cli_consumes_plan_ticket_and_replays_verified_result(self):
        expected = subprocess.check_output([HASH_EXECUTABLE], input=self.input.read_bytes())
        ticket = self.make_plan(launch.sha(expected))
        native_run = launch.run

        def run_local(argv, cwd, source, directory, timeout, limit):
            self.assertEqual(argv[0], "/bin/scratch")
            program = argv[argv.index("--") + 1:]
            with source.open("rb") as stream:
                process = subprocess.run(program, cwd=cwd, stdin=stream, capture_output=True, timeout=timeout)
            (directory / "stdout").write_bytes(process.stdout)
            (directory / "stderr").write_bytes(process.stderr)
            return {"returncode": process.returncode, "transport_error": False}

        owner = Mock(side_effect=run_local)
        arguments = ["run", "hash", "--id", "ticket-run", "--input", str(self.input),
                     "--from-plan", str(self.plan_file)]
        with patch.object(launch, "run", side_effect=lambda *a, **k: native_run(*a, **k, planner=planning, executor=owner)):
            status, record = self.invoke(*arguments)
            replay_status, replay = self.invoke(*arguments)
        self.assertEqual((status, replay_status), (0, 0))
        self.assertEqual(record["status"], "SUCCEEDED")
        self.assertEqual(record["request"]["plan_ticket_sha256"], ticket["sha256"])
        self.assertEqual(record["consumed_plan_ticket"], ticket)
        self.assertEqual(record["node"], ticket["node"])
        self.assertEqual(record["lifecycle"]["phases"]["verification"]["status"], "VERIFIED")
        self.assertTrue(replay["replayed"])
        owner.assert_called_once()

    def test_changed_input_route_or_ticket_refuses_before_planning(self):
        ticket = self.make_plan()
        planner = Mock(side_effect=planning)
        owner = Mock()
        self.input.write_bytes(b"changed workload")
        with self.assertRaisesRegex(ValueError, "Approved input changed"):
            launch.run(self.catalog, "hash", self.runs, "wrong-input", self.input, planner=planner,
                       executor=owner, plan_ticket=ticket)
        with self.assertRaisesRegex(ValueError, "input presence differs"):
            launch.run(self.catalog, "hash", self.runs, "missing-input", planner=planner,
                       executor=owner, plan_ticket=ticket)
        shifted = copy.deepcopy(self.catalog)
        shifted["nodes"]["dev-01"]["runner"] = "/bin/replacement"
        with self.assertRaisesRegex(ValueError, "current program or execution binding"):
            launch.run(shifted, "hash", self.runs, "wrong-route", self.input, planner=planner,
                       executor=owner, plan_ticket=ticket)
        corrupted = {**ticket, "sha256": "0" * 64}
        with self.assertRaisesRegex(ValueError, "current program or execution binding"):
            launch.run(self.catalog, "hash", self.runs, "wrong-digest", self.input, planner=planner,
                       executor=owner, plan_ticket=corrupted)
        planner.assert_not_called()
        owner.assert_not_called()

    def test_ticket_cannot_supply_explicit_authority_and_fresh_admission_still_runs(self):
        external = launch.run_ticket(self.catalog, "hash", "delltower", launch.GIB,
                                     launch.sha(self.input.read_bytes()), True, None)
        owner = Mock()
        planner = Mock()
        with self.assertRaisesRegex(ValueError, "requires explicit --on"):
            launch.run(self.catalog, "hash", self.runs, "wrong-authority", self.input,
                       planner=planner, executor=owner, plan_ticket=external)
        planner.assert_not_called()
        ticket = self.make_plan()
        planner.return_value = {"status": "WAITING", "selected": None}
        result = launch.run(self.catalog, "hash", self.runs, "waiting", self.input,
                            planner=planner, executor=owner, plan_ticket=ticket)
        planner.assert_called_once_with(self.catalog, "hash", ticket["memory_bytes"], "dev-01", "auto")
        self.assertEqual(result["status"], "WAITING")
        self.assertEqual(result["consumed_plan_ticket"], ticket)
        owner.assert_not_called()
        planner.return_value = {"status": "READY", "selected": "delltower"}
        with self.assertRaisesRegex(ValueError, "route was not preserved"):
            launch.run(self.catalog, "hash", self.runs, "wrong-target", self.input,
                       planner=planner, executor=owner, plan_ticket=ticket)
        owner.assert_not_called()

    def test_plan_file_requires_a_ready_envelope(self):
        ticket = self.make_plan()
        envelope = json.loads(self.plan_file.read_text())
        envelope["selected"] = "dtd"
        self.plan_file.write_text(json.dumps(envelope))
        with self.assertRaisesRegex(ValueError, "Saved plan header differs"):
            launch.load_plan_ticket(self.plan_file)
        self.plan_file.write_text(json.dumps(ticket))
        with self.assertRaisesRegex(ValueError, "Saved launch plan required"):
            launch.load_plan_ticket(self.plan_file)
        self.plan_file.write_text(json.dumps({"schema": "omc-program-plan/1", "status": "WAITING"}))
        with self.assertRaisesRegex(ValueError, "Ready plan run ticket required"):
            launch.load_plan_ticket(self.plan_file)
