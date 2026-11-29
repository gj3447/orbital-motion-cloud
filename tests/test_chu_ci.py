import io
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import chu_ci, cluster_job as job

CHU_OS=Path(chu_ci.ROOT).parent/'CHU_OS'


def scope():
    return {'host_uid':'host:dgx','source_scope':{'projects':list(job.DGX_CI_PROJECTS),'purpose':'FIXED_COMMIT_CI_ONLY','decision_ref':'urn:x'}}


@unittest.skipUnless((CHU_OS/'.git').exists(),'CHU_OS checkout not hydrated')
class ChuArchiveTests(unittest.TestCase):
    def test_commit_archive_passes_the_dgx_input_check(self):
        revision=subprocess.run(['git','-C',str(CHU_OS),'rev-parse','a1b0cdb'],capture_output=True,text=True,check=True).stdout.strip()
        data,dropped=chu_ci.package(CHU_OS,revision,'gj3447/CHU_OS')
        self.assertEqual(dropped,['repo/CLAUDE.md'])
        with tempfile.TemporaryDirectory() as tmp:
            archive=Path(tmp)/'input.tar';archive.write_bytes(data)
            metadata=job.source_metadata(archive,scope(),{'revision':revision})
        self.assertEqual(metadata,{'schema':'hoh-cluster-input/1','repository':'gj3447/CHU_OS','revision':revision,'links':{'CLAUDE.md':'AGENTS.md'}})
        with tarfile.open(fileobj=io.BytesIO(data)) as bundle:
            names=bundle.getnames()
        self.assertIn('repo/chu',names);self.assertIn('repo/scripts/bootstrap.py',names)
        self.assertFalse(any(n.startswith('pax_global_header') for n in names))


class ExclusionTests(unittest.TestCase):
    def test_links_and_credential_paths_are_left_out(self):
        def member(name,kind=tarfile.REGTYPE):
            m=tarfile.TarInfo(name);m.type=kind;return m
        self.assertTrue(chu_ci.excluded(member('repo/CLAUDE.md',tarfile.SYMTYPE)))
        for name in ('repo/.env','repo/a/.env.local','repo/.netrc','repo/keys/id_ed25519'):
            self.assertTrue(chu_ci.excluded(member(name)),name)
        self.assertFalse(chu_ci.excluded(member('repo/environment.md')))


class CollectionTests(unittest.TestCase):
    def test_native_failure_can_retrieve_a_partial_report_and_repair_cached_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder)
            target = local / 'chu-report.json'
            target.write_bytes(b'damaged')
            body = b'{}'
            row = {'name': target.name, 'bytes': len(body), 'sha256': chu_ci.launch.sha(body)}
            values = {target.name: body, 'bootstrap.log': b'failure detail'}
            with patch.object(chu_ci, 'owner_read', side_effect=lambda node, path: values.get(Path(path).name)):
                rows, collected = chu_ci._collect(scope(), Path('/remote/run'), {'state': 'failure', 'artifacts': [row]}, local)
            self.assertEqual(rows, [row])
            self.assertEqual(collected, {target.name: len(body)})
            self.assertEqual(target.read_bytes(), body)
            self.assertEqual((local / 'bootstrap.log').read_bytes(), b'failure detail')

    def test_replay_preserves_original_stage_cache_and_phase_reference(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder)
            digest = chu_ci.launch.sha(b'archive')
            record = {'schema': 'omc-chu-ci-run/1', 'runId': 'fixed', 'repository': 'gj3447/CHU',
                      'revision': 'a' * 40, 'archiveSha256': digest, 'status': 'SUCCEEDED',
                      'taskState': 'success', 'stageReused': False, 'phaseEvidence': {'attempt_id': 'original'}}
            raw = json.dumps(record).encode()
            (local / 'record.json').write_bytes(raw)
            stage = {'sha256': digest, 'bytes': 7, 'reused': True}
            replay = {'replayed': True, 'status': 'SUCCEEDED', 'owner_receipt': {'task_result': {'state': 'success'}}}
            with patch.object(chu_ci.cluster_owner, 'stage', return_value=stage), \
                 patch.object(chu_ci.launch, 'run', return_value=replay), \
                 patch.object(chu_ci, '_collect', return_value=([], {})):
                result = chu_ci._run_locked({}, {'state_root': '/owner'}, 'fixed', 'gj3447/CHU',
                                            record['revision'], b'archive', [], local)
            self.assertEqual(result, record)
            self.assertEqual((local / 'record.json').read_bytes(), raw)

    def test_owner_read_never_receives_unallowlisted_artifact_name(self):
        with tempfile.TemporaryDirectory() as folder:
            local = Path(folder) / 'local'; local.mkdir()
            task = {'artifacts': [{'name': '../outside', 'bytes': 0, 'sha256': 'a' * 64}]}
            with patch.object(chu_ci, 'owner_read') as read:
                with self.assertRaisesRegex(ValueError, 'name'):
                    chu_ci._collect(scope(), Path('/remote/run'), task, local)
            read.assert_not_called()


if __name__=='__main__':
    unittest.main()
