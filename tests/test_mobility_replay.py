import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import mobility_compare as mobility


class MobilityReplayTests(unittest.TestCase):
    key = 'replay-sample'
    node = 'windows-metahumo-wsl'
    candidate = 'a' * 64

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.area = self.root / 'd05'
        self.runs = self.root / 'runs'
        self.catalog_path = self.root / 'catalog.json'
        self.catalog = {
            'nodes': {self.node: {'uid': 'host:windows', 'authority': 'Dimension Walker', 'physical_host_uid': 'host:windows'}},
            'programs': {mobility.PROGRAM: {'profiles': {self.node: {}}}},
        }
        self.ledger = {'budget': dict(mobility.BUDGET), 'attempts': [
            {'runId': self.key, 'node': self.node, 'archiveSha256': mobility.PINNED_ARCHIVE},
        ]}
        self.area.mkdir()
        (self.area / 'ledger.json').write_text(json.dumps(self.ledger))
        run_directory = self.runs / self.key
        run_directory.mkdir(parents=True)
        self.run_path = run_directory / 'run.json'
        self.sample_path = self.area / (self.key + '.json')

        self.catalog_path.write_text(json.dumps(self.catalog))
        self.enterContext(patch.multiple(mobility, AREA=self.area, hoh_package=Mock(), pressure=Mock(return_value=None)))
        self.enterContext(patch.object(mobility.launch, 'DEFAULT', self.catalog_path))
        self.enterContext(patch.object(mobility.launch, 'validate', side_effect=lambda value: value))

    def launch_record(self, status):
        request = {
            'program': mobility.PROGRAM,
            'on': self.node,
            'memory': mobility.MEMORY_BYTES,
            'input_present': True,
            'input_sha256': 'b' * 64,
        }
        receipt = {
            'status': 'SUCCEEDED',
            'elapsed_seconds': 11.5,
            'key': self.key,
            'archive_sha256': mobility.PINNED_ARCHIVE,
            'host_uid': 'host:windows',
            'task': 'feedback-browser',
            'input_sha256': request['input_sha256'],
            'task_result': {
                'archiveSha256': mobility.PINNED_ARCHIVE,
                'candidateDigest': self.candidate,
                'state': 'PASS',
            },
        }
        self.run_path.write_text(json.dumps({
            'run_id': self.key,
            'node': self.node,
            'status': status,
            'execution_host_uid': 'host:windows',
            'execution_owner': 'cluster-job',
            'execution_started': False if status == 'WAITING' else True,
            'request': request,
            'owner_receipt': None if status == 'WAITING' else receipt,
        }, sort_keys=True))

    def sample(self, status):
        self.sample_path.write_text(json.dumps({
            'schema': 'omc-d05-attempt/1',
            'runId': self.key,
            'node': self.node,
            'physicalHost': 'host:windows',
            'status': status,
            'archiveSha256': mobility.PINNED_ARCHIVE,
            'candidateDigest': self.candidate,
            'taskState': 'PASS',
            'coordinatorSeconds': {'stage': 1.0, 'execute': 10.0, 'collect': 1.0, 'total': 12.0},
        }, sort_keys=True))

    def test_terminal_replay_preserves_bytes_and_never_calls_owner(self):
        self.launch_record('SUCCEEDED')
        self.sample('SUCCEEDED')
        before_sample = self.sample_path.read_bytes()
        before_launch = self.run_path.read_bytes()
        with patch.object(mobility.cluster_owner, 'stage') as stage, \
                patch.object(mobility.launch, 'run') as launch_run:
            value = mobility.run(self.key, self.node)
        self.assertTrue(value['replayed'])
        self.assertTrue(value['performance_sample_reused'])
        self.assertEqual(value['owner_effect'], 'NONE_REPLAYED_TERMINAL_RUN')
        self.assertEqual(self.sample_path.read_bytes(), before_sample)
        self.assertEqual(self.run_path.read_bytes(), before_launch)
        stage.assert_not_called()
        launch_run.assert_not_called()

    def test_unknown_launch_requires_reconcile_without_staging_or_new_sample(self):
        self.launch_record('UNKNOWN')
        with patch.object(mobility.cluster_owner, 'stage') as stage, \
                patch.object(mobility.launch, 'run') as launch_run:
            value = mobility.run(self.key, self.node)
        self.assertEqual(value['status'], 'RECONCILE_REQUIRED')
        self.assertTrue(value['replayed'])
        self.assertFalse(self.sample_path.exists())
        stage.assert_not_called()
        launch_run.assert_not_called()

    def test_waiting_prestart_is_retried_and_replaces_only_waiting_observation(self):
        self.launch_record('WAITING')
        waiting = json.loads(self.run_path.read_text())
        for field in ('node', 'execution_host_uid', 'execution_owner', 'execution_started'):
            waiting.pop(field)
        waiting['plan'] = {'status':'WAITING', 'selected':None}
        self.run_path.write_text(json.dumps(waiting, sort_keys=True))
        self.sample('WAITING')
        staged = Mock(return_value={'sha256': mobility.PINNED_ARCHIVE})
        launcher = Mock(return_value={'status': 'WAITING', 'reason': 'OWNER_BUSY'})
        with patch.object(mobility, 'hoh_package', return_value=({'baseCommit': 'b' * 40, 'candidateDigest': self.candidate}, Mock())), \
                patch.object(mobility.cluster_owner, 'stage', staged), \
                patch.object(mobility.launch, 'run', launcher):
            value = mobility.run(self.key, self.node)
        self.assertEqual(value['status'], 'WAITING')
        self.assertEqual(json.loads(self.sample_path.read_text())['status'], 'WAITING')
        staged.assert_called_once()
        launcher.assert_called_once()

    def test_terminal_run_without_sample_requires_reconcile(self):
        self.launch_record('SUCCEEDED')
        value = mobility.run(self.key, self.node)
        self.assertEqual(value['status'], 'RECONCILE_REQUIRED')
        self.assertIn('incomplete local evidence', value['reason'])

    def test_other_round_cannot_reuse_the_same_launch_key(self):
        self.launch_record('SUCCEEDED')
        self.sample('SUCCEEDED')
        (self.area / mobility.ROUNDS['2']['ledger']).write_text(json.dumps({
            'budget': mobility.BUDGET2,
            'attempts': [{'runId': self.key, 'node': self.node, 'archiveSha256': mobility.PINNED_ARCHIVE}],
        }))
        with self.assertRaisesRegex(ValueError, 'another comparison round'):
            mobility.run(self.key, self.node)

    def test_existing_ledger_lock_covers_staging_for_the_same_attempt(self):
        key = 'serialized-attempt'
        self.ledger['attempts'] = []
        (self.area / 'ledger.json').write_text(json.dumps(self.ledger))

        def stage(node, emit):
            probe = (
                "import fcntl, sys\n"
                "with open(sys.argv[1], 'a') as lock:\n"
                "    try:\n"
                "        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
                "    except BlockingIOError:\n"
                "        raise SystemExit(1)\n"
                "    raise SystemExit(0)\n"
            )
            result = subprocess.run([sys.executable, '-c', probe, str(self.area / 'ledger.lock')])
            self.assertEqual(result.returncode, 1)
            return {'sha256': mobility.PINNED_ARCHIVE}

        with patch.object(mobility, 'hoh_package', return_value=({'baseCommit': 'b' * 40, 'candidateDigest': self.candidate}, Mock())), \
                patch.object(mobility.cluster_owner, 'stage', side_effect=stage), \
                patch.object(mobility.launch, 'run', return_value={'status': 'WAITING', 'reason': 'OWNER_BUSY'}):
            value = mobility.run(key, self.node)
        self.assertEqual(value['status'], 'WAITING')


if __name__ == '__main__':
    unittest.main()
