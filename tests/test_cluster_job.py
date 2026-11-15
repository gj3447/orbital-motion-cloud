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

    def test_pre_admission_refusal_can_retry_same_id_without_wire_collision(self):
        with tempfile.TemporaryDirectory() as folder:
            directory=Path(folder);(directory/'wire').mkdir()
            node={'uid':'host:macbook','policy_sha256':'a'*64,'runner_sha256':'b'*64,'python_sha256':'c'*64}
            data=json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}).encode()
            replies=[{'status':'REJECTED','reason':'OWNER_BUSY'},
                     {'status':'SUCCEEDED','host_uid':node['uid'],**{k:v for k,v in node.items() if k!='uid'},
                      'key':'same','input_sha256':__import__('hashlib').sha256(data).hexdigest(),
                      'archive_sha256':'d'*64,'reason':None,'stdout':'passed','stderr':''}]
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
