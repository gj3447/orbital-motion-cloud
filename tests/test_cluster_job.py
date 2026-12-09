import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from scripts import cluster_job as job
from scripts import cluster_owner,program_launch


class ClusterArchiveTests(unittest.TestCase):
    def archive(self,root,members):
        path=root/'input.tar'
        with tarfile.open(path,'w') as tar:
            for name,kind,data in members:
                entry=tarfile.TarInfo(name);entry.type=kind
                if kind==tarfile.REGTYPE:entry.size=len(data);tar.addfile(entry,io.BytesIO(data))
                else:entry.linkname=data;tar.addfile(entry)
        return path

    def test_rejects_traversal_links_and_duplicates(self):
        for members in [[('../escape',tarfile.REGTYPE,b'x')],[('link',tarfile.SYMTYPE,'/etc/passwd')],
                        [('same',tarfile.REGTYPE,b'x'),('same',tarfile.REGTYPE,b'y')]]:
            with self.subTest(members=members),tempfile.TemporaryDirectory() as folder:
                root=Path(folder);target=root/'source';target.mkdir()
                with self.assertRaises(ValueError):job.extract(self.archive(root,members),target,100)
                self.assertFalse((root/'escape').exists())

    def test_enforces_expansion_budget_and_preserves_exact_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);target=root/'source';target.mkdir()
            archive=self.archive(root,[('test.py',tarfile.REGTYPE,b'print(123)')])
            with self.assertRaises(ValueError):job.extract(archive,target,2)
            job.extract(archive,target,100)
            self.assertEqual((target/'test.py').read_bytes(),b'print(123)')

    def test_rejects_foreign_and_floating_input_before_execution(self):
        with self.assertRaises(ValueError):job.archive_path({'root':'/unused'},'../../outside')
        with self.assertRaises(ValueError):job.key('../run')
        with self.assertRaises(ValueError):job.run({}, {'key':'test'})

    def test_active_old_native_record_blocks_new_runner_before_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'runs').mkdir(); (root / 'packages').mkdir()
            config = root / 'owner.json'
            config.write_text(json.dumps({'fixture': 'parallel-rollout'}))
            policy = {'root': str(root), 'host_uid': 'host:inspect-eval-01',
                      'policy_sha256': job.sha(config), '_path': str(config),
                      'python_sha256': 'c'*64,
                      'max_memory_bytes': 128*1024**2, 'aggregate_memory_bytes': 128*1024**2,
                      'reserve_bytes': 0, 'max_seconds': 30, 'max_parallel': 1, 'cpu_cores': 1,
                      'max_run_bytes': 16*1024**2, 'max_retained_bytes': 64*1024**2,
                      'disk_reserve_bytes': 0, 'tasks': {'check': 'fixture'}}
            old = root / 'runs' / 'old'
            old.mkdir()
            (old / 'run.json').write_text(json.dumps({'status': 'START_INTENT', 'memory_bytes': 128*1024**2,
                                                       'disk_bytes': 16*1024**2}))
            archive = 'd'*64
            (root / 'packages' / (archive + '.tar')).write_bytes(b'fixture')
            request = {'key': 'new', 'task': 'check', 'archive_sha256': archive, 'revision': 'a'*40,
                       'memory_bytes': 128*1024**2, 'timeout_seconds': 30, 'input_sha256': 'b'*64,
                       'policy_sha256': policy['policy_sha256'], 'runner_sha256': job.sha(job.__file__),
                       'disk_bytes': 16*1024**2}
            with patch.object(job, 'memory_available', return_value=128*1024**2), \
                    patch.object(job.subprocess, 'Popen') as process:
                with self.assertRaisesRegex(ValueError, 'OWNER_BUSY'):
                    job.run(policy, request)
            process.assert_not_called()

    def test_same_id_replays_native_terminal_effect_without_second_execution(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / 'runs').mkdir(); (root / 'packages').mkdir()
            config = root / 'owner.json'
            config.write_text(json.dumps({'fixture': 'same-id-replay'}))
            policy = {'root': str(root), 'host_uid': 'host:inspect-eval-01',
                      'policy_sha256': job.sha(config), '_path': str(config),
                      'python_sha256': 'c'*64,
                      'max_memory_bytes': 128*1024**2, 'aggregate_memory_bytes': 128*1024**2,
                      'reserve_bytes': 0, 'max_seconds': 30, 'max_parallel': 1, 'cpu_cores': 1,
                      'max_run_bytes': 16*1024**2, 'max_retained_bytes': 64*1024**2,
                      'disk_reserve_bytes': 0, 'tasks': {'check': 'fixture'}}
            request = {'key': 'same', 'task': 'check', 'archive_sha256': 'd'*64, 'revision': 'a'*40,
                       'memory_bytes': 128*1024**2, 'timeout_seconds': 30, 'input_sha256': 'b'*64,
                       'policy_sha256': policy['policy_sha256'], 'runner_sha256': job.sha(job.__file__),
                       'disk_bytes': 16*1024**2}
            directory = root / 'runs' / request['key']
            directory.mkdir()
            (directory / 'stdout').write_text('one-effect')
            (directory / 'stderr').write_text('')
            (directory / 'run.json').write_text(json.dumps({
                **job.identity(policy), **request, 'request_sha256': job.digest(request),
                'status': 'SUCCEEDED', 'returncode': 0,
            }))
            with patch.object(job.subprocess, 'Popen') as process:
                replayed = job.run(policy, request)
            self.assertEqual(replayed['status'], 'SUCCEEDED')
            self.assertEqual(replayed['stdout'], 'one-effect')
            process.assert_not_called()

    def test_pre_admission_refusal_can_retry_same_id_without_wire_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder);(directory/'wire').mkdir()
            node={'uid':'host:macbook','policy_sha256':'a'*64,'runner_sha256':'b'*64,'python_sha256':'c'*64}
            data=json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}).encode()
            replies=[{'status':'REJECTED','reason':'OWNER_BUSY'},
                     {'status':'SUCCEEDED','host_uid':node['uid'],**{k:v for k,v in node.items() if k!='uid'},
                      'key':'same','input_sha256':__import__('hashlib').sha256(data).hexdigest(),
                      'archive_sha256':'d'*64,'returncode':0,'reason':None,'stdout':'passed','stderr':''}]
            def transport(argv,cwd,source,wire,*args):
                reply=replies.pop(0)
                if reply.get('status')=='SUCCEEDED':
                    request=json.loads(source.read_text())
                    reply.update(request,request_sha256=job.digest(request))
                (wire/'stdout').write_text(json.dumps(reply))
                return {'transport_error':None,'returncode':0}
            with patch.object(cluster_owner,'command',return_value=['fixture']),patch.object(program_launch,'execute',side_effect=transport):
                args=(node,{'timeout_seconds':1},{'argv':['python','runner','--task','test']},'same',128*1024**2,data,directory)
                self.assertEqual(cluster_owner.execute(*args)['admission_refused'],'OWNER_BUSY')
                self.assertEqual(cluster_owner.execute(*args)['returncode'],0)
            self.assertEqual((directory/'stdout').read_text(),'passed')
            self.assertFalse(list(directory.glob('wire-*')))


if __name__=='__main__':unittest.main()
