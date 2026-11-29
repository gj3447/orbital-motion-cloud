import gzip
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch

from scripts import cluster_job as job
from deploy.upgrade_cluster_archive import patch_runner


class CompactionTests(unittest.TestCase):
    def test_archive_only_upgrade_remains_usable_without_new_storage_helpers(self):
        source=Path(job.__file__).read_text();lines=source.splitlines(True)
        names={'require_storage','storage_status','storage_snapshot','storage_paths','volume_observation'}
        sections=[(n.lineno-1,n.end_lineno) for n in ast.parse(source).body if isinstance(n,ast.FunctionDef) and n.name in names]
        for start,end in sorted(sections,reverse=True):lines[start:end]=[]
        legacy=patch_runner(''.join(lines));ns={'__name__':'archive_compatibility','__file__':job.__file__}
        exec(legacy,ns)
        self.assertEqual(ns['stage'](self.policy,self.digest,io.BytesIO(self.raw),len(self.raw))['status'],'READY')

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve()
        for part in ('packages','runs'):(self.root/part).mkdir()
        self.policy={'root':str(self.root),'max_archive_bytes':1024**2,'max_package_bytes':1024**2,
                     'disk_reserve_bytes':0,'max_retained_bytes':10*1024**2,'maintain_successful_ci':False}
        data=io.BytesIO()
        with tarfile.open(fileobj=data,mode='w') as archive:
            member=tarfile.TarInfo('repo/source.txt');payload=b'original failed source\n'*4000
            member.size=len(payload);archive.addfile(member,io.BytesIO(payload))
        self.raw=data.getvalue();self.digest=hashlib.sha256(self.raw).hexdigest()
        self.path=self.root/'packages'/(self.digest+'.tar');self.path.write_bytes(self.raw)
        os.utime(self.path,(time.time()-1200,)*2)
        self.directory=self.root/'runs/failed';self.directory.mkdir()
        self.row={'key':'failed','status':'FAILED','task':'backend','archive_sha256':self.digest}
        self.record=self.directory/'run.json';self.record.write_text(json.dumps(self.row))
        for part in ('request.json','stdout','stderr'):(self.directory/part).write_text('failure evidence')

    def test_failed_evidence_and_exact_input_survive_roundtrip_and_restage(self):
        before={p.name:p.read_bytes() for p in self.directory.iterdir()}
        result=job.compact_archive(self.policy,self.digest)
        archive=job.archive_path(self.policy,self.digest)
        self.assertGreater(result['saved_bytes'],0);self.assertFalse(self.path.exists())
        self.assertEqual(gzip.decompress(archive.read_bytes()),self.raw)
        self.assertEqual(before,{p.name:p.read_bytes() for p in self.directory.iterdir()})
        target=self.root/'extract';target.mkdir();job.extract(archive,target,self.policy['max_archive_bytes'])
        self.assertTrue((target/'repo/source.txt').read_text().startswith('original failed source'))
        ready=job.stage(self.policy,self.digest,io.BytesIO(b''),len(self.raw))
        self.assertEqual(ready['bytes'],len(self.raw));self.assertTrue(ready['reused'])
        self.assertTrue(job.compact_archive(self.policy,self.digest)['reused'])

    def test_preserves_active_unsubmitted_acceptance_and_staging_lease(self):
        for status,task,message in [('RUNNING','backend','busy'),('FAILED','acceptance','Non-CI')]:
            self.record.write_text(json.dumps({**self.row,'status':status,'task':task}))
            with self.assertRaisesRegex(ValueError,message):job.compact_archive(self.policy,self.digest)
            self.assertTrue(self.path.exists())
        self.record.unlink()
        with self.assertRaisesRegex(ValueError,'Unsubmitted'):job.compact_archive(self.policy,self.digest)
        self.record.write_text(json.dumps(self.row));os.utime(self.path,None)
        with self.assertRaisesRegex(ValueError,'lease'):job.compact_archive(self.policy,self.digest)

    def test_preserves_native_build_base(self):
        with tarfile.open(self.root/'packages/base-user.tar','w') as archive:
            data=json.dumps({'base':{'sha256':self.digest}}).encode()
            m=tarfile.TarInfo('hoh-acceptance.json');m.size=len(data);archive.addfile(m,io.BytesIO(data))
        with self.assertRaisesRegex(ValueError,'base'):job.compact_archive(self.policy,self.digest)
        self.assertTrue(self.path.exists())

    def test_refuses_corruption_budget_and_symlink(self):
        self.policy['max_retained_bytes']=1
        with self.assertRaisesRegex(ValueError,'budget'):job.compact_archive(self.policy,self.digest)
        self.policy['max_retained_bytes']=10*1024**2
        self.path.write_bytes(b'corrupted')
        with self.assertRaisesRegex(ValueError,'identity'):job.compact_archive(self.policy,self.digest)
        self.path.unlink();outside=self.root/'outside';outside.write_bytes(self.raw);self.path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError,'binding'):job.compact_archive(self.policy,self.digest)
        self.assertEqual(outside.read_bytes(),self.raw)

    def test_incomplete_retained_measurement_preserves_original_archive(self):
        external = self.root.parent / "missing-retained-owner"
        self.policy.update(
            work_root=str(external / "runs"),
            cache_root=str(external / "cache"),
        )
        with self.assertRaisesRegex(job.RetainedAdmissionUnavailable, "measurement unavailable"):
            job.compact_archive(self.policy, self.digest)
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertFalse(list(self.root.glob("*.compact.gz")))

    def test_failed_roundtrip_never_retires_original(self):
        real=job.archive_identity
        def check(path,limit):
            if path.name.endswith('.compact.gz'):return '0'*64,len(self.raw)
            return real(path,limit)
        with patch.object(job,'archive_identity',side_effect=check):
            with self.assertRaisesRegex(ValueError,'roundtrip'):job.compact_archive(self.policy,self.digest)
        self.assertEqual(self.path.read_bytes(),self.raw)
        self.assertFalse(list(self.root.glob('*.compact.gz')))

    def test_empty_transfer_repair_preserves_nonempty_or_referenced_inputs(self):
        digest='b'*64;path=self.root/'packages'/(digest+'.incoming');path.write_bytes(b'partial evidence')
        os.utime(path,(time.time()-1200,)*2)
        with self.assertRaisesRegex(ValueError,'empty'):job.repair_empty_stage(self.policy,digest)
        self.assertEqual(path.read_bytes(),b'partial evidence')
        path.write_bytes(b'');os.utime(path,(time.time()-1200,)*2)
        self.record.write_text(json.dumps({**self.row,'archive_sha256':digest}))
        with self.assertRaisesRegex(ValueError,'reference'):job.repair_empty_stage(self.policy,digest)
        self.record.write_text(json.dumps(self.row))
        result=job.repair_empty_stage(self.policy,digest)
        self.assertEqual(result['partial_sha256'],hashlib.sha256(b'').hexdigest())
        self.assertFalse(path.exists());self.assertEqual(job.repair_empty_stage(self.policy,digest),result)


if __name__=='__main__':unittest.main()
