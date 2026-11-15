import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.ailab_import import atomic, digest, read
from scripts.ailab_verify import restore_asset, verify_store, verify_retained_archive


class StreamingArchiveTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/'archive.tar'

    def archive(self, entries):
        with tarfile.open(self.path,'w') as tar:
            for name,data in entries:
                member=tarfile.TarInfo(name);member.size=len(data)
                tar.addfile(member,io.BytesIO(data))
        return digest(self.path),self.path.stat().st_size

    def test_entire_archive_is_read_once_in_bounded_chunks(self):
        data=b'content\x00'*(300*1024)
        sha,size=self.archive([('one.bin',data),('two.txt',b'second')])
        original_open=Path.open;reads=[];opened=[]
        class Counted:
            def __init__(self,raw):self.raw=raw
            def read(self,n):
                value=self.raw.read(n);reads.append((n,len(value)));return value
            def fileno(self):return self.raw.fileno()
            def __enter__(self):return self
            def __exit__(self,*args):self.raw.close()
        def tracked(path,*args,**kwargs):
            raw=original_open(path,*args,**kwargs)
            if path==self.path:
                opened.append(path);return Counted(raw)
            return raw
        with patch.object(Path,'open',tracked):
            members=verify_retained_archive(self.path,sha,size)
        self.assertEqual(members['one.bin'],{'sha256':hashlib.sha256(data).hexdigest(),'bytes':len(data)})
        self.assertEqual(members['two.txt']['sha256'],hashlib.sha256(b'second').hexdigest())
        self.assertEqual(len(opened),1)
        self.assertEqual(sum(n for _,n in reads),size)
        self.assertTrue(all(0<n<=1024*1024 for n,_ in reads))

    def test_padding_corruption_cannot_hide_behind_valid_members(self):
        sha,size=self.archive([('data.txt',b'original')])
        with self.path.open('r+b') as f:f.seek(-1,2);f.write(b'x')
        with self.assertRaisesRegex(ValueError,'HASH_OR_SIZE_MISMATCH'):
            verify_retained_archive(self.path,sha,size)

    def test_duplicate_unsafe_and_link_members_fail(self):
        for names in (['same','same'],['../outside'],['/absolute']):
            sha,size=self.archive([(n,b'data') for n in names])
            with self.subTest(names=names),self.assertRaisesRegex(ValueError,'UNSAFE_OR_DUPLICATE'):
                verify_retained_archive(self.path,sha,size)
        with tarfile.open(self.path,'w') as tar:
            m=tarfile.TarInfo('link');m.type=tarfile.SYMTYPE;m.linkname='target';tar.addfile(m)
        with self.assertRaisesRegex(ValueError,'UNSAFE_OR_DUPLICATE'):
            verify_retained_archive(self.path,digest(self.path),self.path.stat().st_size)

    def test_truncated_member_is_rejected_even_with_matching_outer_digest(self):
        self.archive([('big',b'x'*2048)])
        self.path.write_bytes(self.path.read_bytes()[:1024])
        with self.assertRaises(tarfile.ReadError):
            verify_retained_archive(self.path,digest(self.path),1024)

    def test_deadline_is_checked_inside_a_large_member(self):
        sha,size=self.archive([('big',b'x'*(3*1024*1024))])
        with self.assertRaisesRegex(TimeoutError,'deadline'):
            verify_retained_archive(self.path,sha,size,tick=Mock(side_effect=[None]*4+[TimeoutError('deadline')]))

    def test_file_replacement_during_read_is_rejected(self):
        sha,size=self.archive([('data',b'content')]);replacement=self.root/'other.tar'
        replacement.write_bytes(self.path.read_bytes())
        replaced=False
        def tick():
            nonlocal replaced
            if not replaced:replacement.replace(self.path);replaced=True
        with self.assertRaisesRegex(ValueError,'ARCHIVE_CHANGED'):
            verify_retained_archive(self.path,sha,size,tick=tick)


class GitVerificationDeadlineTests(unittest.TestCase):
    def test_one_failure_does_not_rewrite_the_receipt_for_every_later_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);data=root/'data';data.write_bytes(b'fixture')
            endpoints={str(n):{'path':str(data),'sha256':'0'*64 if n==0 else digest(data)} for n in range(101)}
            importer=SimpleNamespace(root=root,inventory={'repos':[{'id':1,'full_name':'fixture/repo'}]},
                                     state=lambda r:{'components':{'metadata':{'endpoints':endpoints}}})
            with patch('scripts.ailab_verify.asset_plan',return_value=[]), \
                 patch('scripts.ailab_verify.atomic',wraps=atomic) as writes:
                report=verify_store(importer)
            self.assertEqual(report['status'],'FAILED');self.assertEqual(len(report['errors']),1)
            self.assertEqual(report['checks']['metadata'],100)
            self.assertEqual(writes.call_count,4) # initial, new failure, 100 successes, final

    def test_full_fsck_has_large_pack_budget_but_respects_the_remaining_run_deadline(self):
        import subprocess
        for deadline,expected in ((6600,1800),(300,300)):
            with self.subTest(deadline=deadline),tempfile.TemporaryDirectory() as directory:
                root=Path(directory)
                importer=SimpleNamespace(root=root,inventory={'repos':[{'id':1,'full_name':'fixture/repo'}]},
                    state=lambda r:{'components':{'history':{'status':'VERIFIED','version':'v','git_directory':str(root/'repo.git')}}})
                with patch('scripts.ailab_verify.asset_plan',return_value=[]), \
                     patch('scripts.ailab_verify.time.monotonic',return_value=1000), \
                     patch('scripts.ailab_verify.subprocess.run',return_value=subprocess.CompletedProcess([],0,b'',b'')) as run:
                    report=verify_store(importer,deadline=deadline)
                self.assertEqual(report['status'],'VERIFIED')
                self.assertIn('--full',run.call_args.args[0])
                self.assertTrue(run.call_args.kwargs['check'])
                self.assertEqual(run.call_args.kwargs['timeout'],expected)


class VerifyRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.importer = SimpleNamespace(root=self.root, inventory={'repos': []})
        self.original = b'original bytes'; self.current = b'current observation'
        self.spec = {'sha256': hashlib.sha256(self.original).hexdigest(), 'bytes': len(self.original)}
        self.asset = {'repository': 'airobotics-ailab/demo', 'asset_id': 'dataset', 'key': 'k', 'version': 'v',
                      'source': '/source', 'files': {'data.txt': self.spec}}
        self.state = {'path': str(self.root/'payload'), 'verified_files': ['data.txt']}
        (self.root/'payload').mkdir(); (self.root/'payload/data.txt').write_bytes(self.original)
        self.plan = patch('scripts.ailab_verify.asset_plan', return_value=[self.asset]); self.plan.start()
        self.env = patch.dict(os.environ, {'STORAGE_ARTIFACT_DIR': str(self.root/'artifacts')}); self.env.start()
        self.save()

    def tearDown(self):
        self.env.stop(); self.plan.stop(); self.tmp.cleanup()

    def save(self): atomic(self.root/'asset-state/k.json', self.state)

    def archive(self, content):
        p = self.root/'data.tar'
        with tarfile.open(p, 'w') as tar:
            member = tarfile.TarInfo('data.txt'); member.size = len(content)
            tar.addfile(member, io.BytesIO(content))
        (self.root/'payload/data.txt').unlink()
        self.state['archives'] = [{'path': str(p), 'sha256': digest(p), 'archive_bytes': p.stat().st_size, 'files': ['data.txt']}]
        self.save()

    def test_archive_restores_and_rechecks_original_bytes(self):
        self.archive(self.original)
        report = verify_store(self.importer)
        self.assertEqual(report['status'], 'VERIFIED')
        result = restore_asset(self.importer, 'demo', 'dataset')
        self.assertEqual((Path(result['path'])/'data.txt').read_bytes(), self.original)
        self.assertEqual(result['files'][0]['origin'], 'DECLARED_ARCHIVE_MEMBER')

    def test_archive_manifest_cannot_hide_corrupt_member(self):
        self.archive(b'wrong bytes')
        self.assertEqual(verify_store(self.importer)['status'], 'FAILED')
        with self.assertRaisesRegex(ValueError, 'RESTORE_HASH_OR_SIZE_MISMATCH'):
            restore_asset(self.importer, 'demo', 'dataset')
        self.assertFalse(list((self.root/'artifacts/restored').iterdir()))

    def test_outer_digest_failure_still_reports_bytes_actually_hashed(self):
        self.archive(self.original)
        p=self.root/'data.tar'
        with p.open('r+b') as f:f.seek(-1,2);f.write(b'x')
        result=verify_store(self.importer)
        self.assertEqual(result['status'],'FAILED')
        self.assertEqual(result['bytes_hashed'],p.stat().st_size)

    def test_current_copy_and_historical_copy_remain_distinct(self):
        p = self.root/'current.txt'; p.write_bytes(self.current)
        self.state['current_captures'] = {'data.txt': {'path': str(p), 'sha256': digest(p), 'bytes': p.stat().st_size}}
        self.save()
        current = restore_asset(self.importer, 'demo', 'dataset')
        old = restore_asset(self.importer, 'demo', 'dataset', version='declared')
        self.assertEqual((Path(current['path'])/'data.txt').read_bytes(), self.current)
        self.assertEqual((Path(old['path'])/'data.txt').read_bytes(), self.original)
        self.assertEqual(current['files'][0]['declared_sha256'], self.spec['sha256'])

    def test_corrupt_loose_file_is_detected(self):
        (self.root/'payload/data.txt').write_bytes(b'corruption')
        self.assertEqual(verify_store(self.importer)['status'], 'FAILED')

    def test_file_checks_do_not_resolve_all_nfs_path_components(self):
        with patch.object(Path,'resolve',side_effect=AssertionError('unnecessary path walk')):
            self.assertEqual(verify_store(self.importer)['status'],'VERIFIED')

    def test_same_inode_aliases_are_hashed_once(self):
        os.link(self.root/'payload/data.txt',self.root/'payload/alias.txt')
        self.asset['files']['alias.txt']=dict(self.spec)
        self.state['verified_files'].append('alias.txt');self.save()
        with patch('scripts.ailab_verify.digest',wraps=digest) as hashing:
            report=verify_store(self.importer)
        calls=[x for x in hashing.call_args_list if Path(x.args[0]).name in ('data.txt','alias.txt')]
        self.assertEqual(report['status'],'VERIFIED');self.assertEqual(len(calls),1)
        self.assertEqual(report['bytes_hashed'],len(self.original))

    def test_source_changed_during_hash_is_not_published_as_verified(self):
        def changing(path):
            value=digest(path)
            if Path(path)==self.root/'payload/data.txt':Path(path).write_bytes(b'changed after hashing')
            return value
        with patch('scripts.ailab_verify.digest',side_effect=changing):report=verify_store(self.importer)
        self.assertEqual(report['status'],'FAILED')
        self.assertIn('STORED_FILE_CHANGED',report['errors'][0]['error'])

    def test_budget_and_path_rejected_before_writing(self):
        with self.assertRaisesRegex(ValueError, 'RESTORE_BYTE_BUDGET'):
            restore_asset(self.importer, 'demo', 'dataset', budget=1)
        with self.assertRaisesRegex(ValueError, 'ASSET_FILE_NOT_FOUND_OR_UNSAFE'):
            restore_asset(self.importer, 'demo', 'dataset', filename='../outside')
        self.assertFalse((self.root/'artifacts').exists())

    def test_missing_declared_file_does_not_silently_use_current(self):
        p = self.root/'current.txt'; p.write_bytes(self.current)
        self.state['current_captures'] = {'data.txt': {'path': str(p), 'sha256': digest(p), 'bytes': p.stat().st_size}}
        (self.root/'payload/data.txt').unlink(); self.save()
        with self.assertRaisesRegex(ValueError, 'DECLARED_BYTES_UNAVAILABLE'):
            restore_asset(self.importer, 'demo', 'dataset', version='declared')

    def test_single_file_route_rename_uses_retained_name(self):
        self.asset['files']={'':self.spec};self.asset['source']='/new/route-name.txt'
        self.assertEqual(verify_store(self.importer)['status'],'VERIFIED')
        restored=restore_asset(self.importer,'demo','dataset')
        self.assertEqual((Path(restored['path'])/'data.txt').read_bytes(),self.original)

    def test_failed_unit_retry_requires_same_capture_signature(self):
        (self.root/'payload/data.txt').write_bytes(b'bad')
        self.assertEqual(verify_store(self.importer)['status'],'FAILED')
        self.asset['version']='different'
        with self.assertRaisesRegex(ValueError,'NO_MATCHING_COMPLETED_VERIFICATION_TO_RETRY'):
            verify_store(self.importer,retry_failures=True)
        self.asset['version']='v';(self.root/'payload/data.txt').write_bytes(self.original)
        report=verify_store(self.importer,retry_failures=True)
        self.assertEqual(report['status'],'VERIFIED')
        self.assertEqual(report['checks']['assets'],1)
        self.assertTrue(report['previous_receipt_sha256'])


    def test_uncaptured_asset_is_a_finished_gap_not_an_exception(self):
        self.state={};self.asset['state']='SOURCE_ROUTE_UNRESOLVED';self.save()
        result=verify_store(self.importer)
        self.assertEqual(result['status'],'FAILED')
        self.assertIn('finished_at',result)
        self.assertEqual(result['errors'][0]['error'],'ASSET_NOT_CAPTURED: SOURCE_ROUTE_UNRESOLVED')


class WorktreeSnapshotTests(unittest.TestCase):
    def test_staged_unstaged_untracked_and_links_are_preserved_without_source_writes(self):
        import subprocess
        from scripts.ailab_worktrees import SNAPSHOT, verify_snapshot
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory); source=root/'source';source.mkdir()
            def git(*args):
                return subprocess.run(['git','-C',str(source),*args],check=True,capture_output=True).stdout
            git('init','-q');git('config','user.email','fixture@example.invalid');git('config','user.name','Fixture')
            (source/'a.txt').write_text('base');git('add','a.txt');git('commit','-qm','base')
            (source/'a.txt').write_text('staged');git('add','a.txt');(source/'a.txt').write_text('unstaged')
            (source/'new.txt').write_text('new');(source/'.env').write_text('fixture secret')
            (source/'link').symlink_to('/outside')
            head=git('rev-parse','HEAD');index=(source/'.git/index').read_bytes()
            request=root/'request.json';atomic(request,{'path':str(source),'budget':1024*1024})
            archive=root/'snapshot.tar'
            with archive.open('wb') as out:
                subprocess.run([os.sys.executable,'-c',SNAPSHOT,str(request)],stdout=out,check=True)
            m=verify_snapshot(archive)
            self.assertEqual(git('rev-parse','HEAD'),head)
            self.assertEqual((source/'.git/index').read_bytes(),index)
            self.assertEqual(m['excluded'],[{'file':'.env','reason':'CREDENTIAL_OR_GENERATED_PATH_POLICY'}])
            self.assertEqual(m['links'],[{'file':'link','target':'/outside'}])
            with tarfile.open(archive) as tar:
                self.assertEqual(tar.extractfile('tree/a.txt').read(),b'unstaged')
                self.assertEqual(tar.extractfile('index/'+m['index'][0]['object']).read(),b'staged')
                self.assertEqual(tar.extractfile('tree/new.txt').read(),b'new')

class ObjectStoreVerificationTests(unittest.TestCase):
    def test_native_archive_matches_object_etag_and_rejects_missing_object(self):
        from scripts.ailab_databases import verify_minio_archive
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'objects.tar';data=b'object bytes'
            with tarfile.open(path,'w') as tar:
                m=tarfile.TarInfo('payload/bucket/object');m.size=len(data);tar.addfile(m,io.BytesIO(data))
            expected=[{'key':'bucket/object','type':'file','size':len(data),'etag':hashlib.md5(data).hexdigest()}]
            self.assertEqual(verify_minio_archive(path,expected)['bucket/object']['sha256'],hashlib.sha256(data).hexdigest())
            expected[0]['etag']='0'*32
            with self.assertRaisesRegex(ValueError,'OBJECT_ETAG_MISMATCH'):verify_minio_archive(path,expected)
            expected[0]['etag']=hashlib.md5(data).hexdigest();expected.append({'key':'missing','type':'file','size':1,'etag':'0'*32})
            with self.assertRaisesRegex(ValueError,'MISSING_OBJECT_ARCHIVE_MEMBERS'):verify_minio_archive(path,expected)

class NativeBatchArgumentTests(unittest.TestCase):
    def test_container_variables_survive_owner_systemd_argument_expansion(self):
        import subprocess
        from scripts.ailab_databases import native_batch
        command=native_batch([],['sh','-c','printf "%s" "$OMC_TEST_VALUE"'])
        self.assertFalse(any('$' in value for value in command))
        result=subprocess.run(command,env={**os.environ,'OMC_TEST_VALUE':'literal $HOME'},capture_output=True,check=True)
        self.assertEqual(result.stdout,b'literal $HOME')
