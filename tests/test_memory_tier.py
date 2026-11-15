import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.memory_tier import DiskBlocks, audit, managed_store, managed_storage_identity, read_regular


class MemoryTierTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.temp).resolve()
        self.source = self.root / 'source'
        self.raw = b''.join(hashlib.shake_256(str(i).encode()).digest(65536) for i in range(12))
        self.source.write_bytes(self.raw)
        self.sha = hashlib.sha256(self.raw).hexdigest()
        self.store = self.root / 'memory-tier'

    def run_audit(self, **kw):
        return audit(self.source, self.sha, self.store, source_uid='artifact:test',
                     block_bytes=65536, cache_bytes=131072, **kw)

    def test_disk_readback_and_bound_and_release(self):
        result = self.run_audit()
        self.assertEqual(result['restored_sha256'], self.sha)
        self.assertEqual(result['disk_readback_bytes'], len(self.raw))
        self.assertEqual(result['released_payload_bytes'], len(self.raw))
        self.assertLessEqual(result['peak_cached_payload_bytes'], 131072)
        self.assertFalse(list(self.store.glob('*.block')))
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(json.loads((self.store/'manifest.json').read_text())['status'], 'RELEASED')

    def test_interrupted_stage_resumes_verified_blocks(self):
        def interrupt(n):
            if n == 3:
                raise InterruptedError('test interruption')
        with self.assertRaises(InterruptedError):
            self.run_audit(checkpoint=interrupt)
        self.assertEqual(json.loads((self.store/'manifest.json').read_text())['status'], 'INCOMPLETE')
        result = self.run_audit()
        self.assertEqual(result['reused_verified_bytes'], 3*65536)
        self.assertEqual(result['disk_written_bytes'], 9*65536)
        self.assertEqual(result['restored_sha256'], self.sha)

    def test_corrupt_retained_block_is_not_silently_repaired(self):
        self.run_audit(release=False)
        p = next(self.store.glob('*.block'))
        p.write_bytes(b'bad')
        with self.assertRaisesRegex(ValueError, 'Existing disk block differs'):
            self.run_audit()

    def test_disk_restore_checks_digest(self):
        self.store.mkdir()
        cache = DiskBlocks(self.store, 131072, 65536)
        key = cache.put(self.raw[:65536])
        cache.clear_memory()
        cache.path(key).write_bytes(b'x'*65536)
        with self.assertRaisesRegex(ValueError, 'digest mismatch'):
            cache.get(key)

    def test_source_change_during_copy_fails(self):
        def mutate(n):
            if n == 2:
                with self.source.open('ab') as f:
                    f.write(b'extra')
        with self.assertRaisesRegex(ValueError, 'grew beyond pinned size'):
            self.run_audit(checkpoint=mutate)
        self.assertNotEqual(json.loads((self.store/'manifest.json').read_text())['status'], 'VERIFIED')

    def test_wrong_pin_fails_before_restore(self):
        with self.assertRaisesRegex(ValueError, 'Source digest mismatch'):
            audit(self.source, '0'*64, self.store, source_uid='bad-pin', block_bytes=65536, cache_bytes=131072)

    def test_resume_changed_source_binding_refused(self):
        self.run_audit(release=False)
        self.source.write_bytes(self.raw[::-1])
        with self.assertRaisesRegex(ValueError, 'identity differs'):
            self.run_audit()

    def test_unregistered_directory_and_symlink_refused(self):
        self.store.mkdir()
        (self.store/'keep').write_text('belongs to someone else')
        with self.assertRaisesRegex(ValueError, 'Unregistered nonempty'):
            self.run_audit()
        self.assertEqual((self.store/'keep').read_text(), 'belongs to someone else')
        alias = self.root/'alias'
        alias.symlink_to(self.source)
        with self.assertRaisesRegex(ValueError, 'Direct path'):
            audit(alias, self.sha, self.root/'other', source_uid='test')

    def test_storage_failure_never_reports_success(self):
        with patch('scripts.memory_tier.DiskBlocks.put', side_effect=OSError('disk full')):
            with self.assertRaisesRegex(OSError, 'disk full'):
                self.run_audit()
        self.assertEqual(json.loads((self.store/'manifest.json').read_text())['status'], 'INCOMPLETE')

    def test_directory_replacement_refused(self):
        self.store.mkdir()
        cache = DiskBlocks(self.store, 131072, 65536)
        self.store.rename(self.root/'old-cache')
        self.store.mkdir()
        with self.assertRaisesRegex(ValueError, 'identity changed'):
            cache.put(b'content')

    def test_retained_payload_is_read_back_again(self):
        first = self.run_audit(release=False)
        second = self.run_audit()
        self.assertEqual(first['disk_written_bytes'], len(self.raw))
        self.assertEqual(second['disk_written_bytes'], 0)
        self.assertEqual(second['disk_readback_bytes'], len(self.raw))

    def test_linked_payload_not_released(self):
        self.run_audit(release=False)
        p = next(self.store.glob('*.block'))
        outside = self.root/'preserve-link'
        os.link(p, outside)
        with self.assertRaisesRegex(ValueError, 'Unsafe payload release'):
            self.run_audit()
        self.assertTrue(outside.exists())

    def test_worker_refuses_without_native_run(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, 'proxmox-scratch run'):
                managed_store()

    def test_admitted_storage_uid_view_is_separate_from_process_uid(self):
        project=self.root/'aabbccddeeff00112233';lease={'id':'b'*32,'project':project.name}
        run=project/'runs'/('fixture-'+lease['id'])
        for p in [run/'tmp',run/'artifacts']:p.mkdir(parents=True,exist_ok=True)
        view=managed_storage_identity(run/'artifacts',lease)
        store=run/'tmp/memory-tier'
        def interrupt(n):
            if n==3:raise InterruptedError()
        with self.assertRaises(InterruptedError):
            audit(self.source,self.sha,store,source_uid='mapped',block_bytes=65536,cache_bytes=131072,
                  storage_identity=view,checkpoint=interrupt)
        (store/('pending-'+'e'*32)).write_bytes(b'partial')
        with patch('scripts.memory_tier.os.getuid',return_value=view['uid_view']+1):
            result=audit(self.source,self.sha,store,source_uid='mapped',block_bytes=65536,cache_bytes=131072,
                         storage_identity=view)
        self.assertEqual(result['storage_identity_view'],view)
        self.assertEqual(result['recovered_pending_bytes'],7)
        self.assertEqual(result['restored_sha256'],self.sha)

    def test_wrong_storage_identity_is_not_accepted(self):
        self.store.mkdir();st=self.store.stat()
        with self.assertRaisesRegex(ValueError,'storage identity'):
            DiskBlocks(self.store,131072,65536,{'uid_view':st.st_uid+1,'gid_view':st.st_gid,'device':st.st_dev})

    def test_legacy_manifest_is_preserved_instead_of_silently_rebound(self):
        self.run_audit(release=False)
        p=self.store/'manifest.json';state=json.loads(p.read_text());state['schema']='omc-memory-tier-artifact/1'
        state['binding'].pop('storage_identity');p.write_text(json.dumps(state));raw=p.read_bytes()
        with self.assertRaisesRegex(ValueError,'identity differs'):self.run_audit()
        self.assertEqual(p.read_bytes(),raw)

    def managed_fixture(self):
        project = self.root/'aabbccddeeff00112233'
        run_id = 'a'*32
        run = project/'runs'/('test-'+run_id)
        for p in [run/'tmp', run/'artifacts', project/'cache']:
            p.mkdir(parents=True, exist_ok=True)
        self.enterContext(patch.dict(os.environ, {'TMPDIR': str(run/'tmp'),
            'STORAGE_ARTIFACT_DIR': str(run/'artifacts'), 'STORAGE_PROJECT_CACHE': str(project/'cache')}))
        self.enterContext(patch.object(Path, 'read_text', side_effect=[
            '0::/user.slice/omc-managed-'+run_id+'.scope\n', 'test-boot\n']))
        self.enterContext(patch('scripts.memory_tier.time.time',return_value=1000))
        lease = {'id': run_id, 'project': project.name, 'child_pid': 123,
                 'boot_id': 'test-boot', 'supervisor_state': 'LIVE', 'budget_bytes': 1024**3}
        return run, lease

    def test_worker_checks_current_owner_lease(self):
        run, lease = self.managed_fixture()
        with patch('scripts.memory_tier.subprocess.run', return_value=SimpleNamespace(stdout=json.dumps({'schema':'storage-jobs/v1','owner':'gj3447/ORCA_SETTING/storage','observed_epoch':1000,'leases':[lease]}))):
            store, artifacts, actual = managed_store()
        self.assertEqual(store, run/'tmp/memory-tier')
        self.assertEqual(actual['id'], lease['id'])

    def test_process_death_during_unpublished_block_resumes(self):
        code = '''import json,os,pathlib,sys
from scripts import memory_tier as m
source,sha,store=json.loads(sys.argv[1])
original=m.atomic
count=0
def interrupted(path,raw):
 global count
 if path.suffix=='.block':
  count+=1
  if count==3:
   pending=path.parent/('pending-'+'e'*32)
   with pending.open('xb') as stream:
    stream.write(raw[:32768]);stream.flush();os.fsync(stream.fileno())
   os._exit(77)
 original(path,raw)
m.atomic=interrupted
m.audit(source,sha,store,source_uid='artifact:test',block_bytes=65536,cache_bytes=131072)
'''
        child = subprocess.run([sys.executable,'-B','-c',code,
            json.dumps([str(self.source),self.sha,str(self.store)])], timeout=15, capture_output=True)
        self.assertEqual(child.returncode,77,child.stderr)
        self.assertTrue(list(self.store.glob('pending-*')))
        result=self.run_audit()
        self.assertEqual(result['recovered_pending_bytes'],32768)
        self.assertEqual(result['reused_verified_bytes'],2*65536)
        self.assertEqual(result['restored_sha256'],self.sha)
        self.assertFalse(list(self.store.glob('pending-*')))

    def test_pending_hardlink_is_not_removed(self):
        self.store.mkdir()
        pending=self.store/('pending-'+'e'*32)
        os.link(self.source,pending)
        with self.assertRaisesRegex(ValueError,'Unsafe pending'):
            self.run_audit()
        self.assertEqual(self.source.read_bytes(),self.raw)
        self.assertTrue(pending.exists())

    def test_worker_refuses_foreign_project_lease(self):
        _, lease = self.managed_fixture()
        lease['project'] = 'foreign'
        with patch('scripts.memory_tier.subprocess.run', return_value=SimpleNamespace(stdout=json.dumps({'schema':'storage-jobs/v1','owner':'gj3447/ORCA_SETTING/storage','observed_epoch':1000,'leases':[lease]}))):
            with self.assertRaisesRegex(ValueError, 'project differs'):
                managed_store()


if __name__ == '__main__':
    unittest.main()
