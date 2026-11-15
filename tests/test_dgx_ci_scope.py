import copy
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from scripts import cluster_job,cluster_owner
from deploy import configure_dgx_ci


class DgxScopeTests(unittest.TestCase):
    def proposal(self):
        return {'schema':'omc-dgx-ci-proposal/1','status':'AWAITING_SOURCE_SCOPE_DECISION','host_uid':'host:dgx',
                'projects':['gj3447/HOH','gj3447/HOH-Engine'],'memory_bytes':4*1024**3,'reserve_bytes':16*1024**3,
                'cpu_cores':4,'parallel_jobs':1,'timeout_seconds':3600,'max_archive_bytes':256*1024**2,
                'max_run_bytes':4*1024**3,'max_retained_bytes':16*1024**3,'disk_reserve_bytes':20*1024**3}

    def test_unapproved_plan_cannot_be_applied(self):
        p=self.proposal();configure_dgx_ci.plan(p)
        with self.assertRaises(ValueError):configure_dgx_ci.require_decision(p)
        p['status']='APPROVED'
        with self.assertRaises(ValueError):configure_dgx_ci.require_decision(p)

    def test_authority_and_scope_do_not_spread_to_other_company_nodes(self):
        p=configure_dgx_ci.plan(self.proposal())
        cluster_job.validate_dgx_policy(p)
        for owner,host,grant in [('METAHUMO','host:dgx',None),('METAHUMO','host:delltower',p['source_scope'])]:
            with self.subTest(host=host),self.assertRaises(ValueError):cluster_job.validate_source_scope(owner,host,grant)
        changed=copy.deepcopy(p);changed['source_scope']['projects'].append('any/repo')
        with self.assertRaises(ValueError):cluster_job.validate_dgx_policy(changed)
        self.assertEqual(p['authority'],'METAHUMO')
        node={'authority':'METAHUMO','uid':'host:dgx','source_scope':p['source_scope']}
        self.assertTrue(cluster_owner.source_allowed(node,'gj3447/HOH'))
        self.assertFalse(cluster_owner.source_allowed(node,'foreign/private'))
        self.assertFalse(cluster_owner.source_allowed({**node,'source_scope':None},'gj3447/HOH'))

    def test_scope_cannot_remove_inference_reserve_or_add_acceptance(self):
        p=configure_dgx_ci.plan(self.proposal())
        for field,value in [('reserve_bytes',1024**3),('cpu_cores',8),('max_memory_bytes',8*1024**3),('max_parallel',2)]:
            with self.subTest(field=field),self.assertRaises(ValueError):cluster_job.validate_dgx_policy({**p,field:value})
        with self.assertRaises(ValueError):cluster_job.validate_dgx_policy({**p,'tasks':{'acceptance':'acceptance'}})

    def test_archive_project_and_secret_paths_are_checked_without_extraction(self):
        p=configure_dgx_ci.plan(self.proposal())
        for repository,extra in [('gj3447/HOH',None),('foreign/private',None),('gj3447/HOH','repo/.env')]:
            with self.subTest(repository=repository,extra=extra),tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'input.tar'
                with tarfile.open(path,'w') as tar:
                    data=json.dumps({'schema':'hoh-cluster-input/1','repository':repository,'revision':'a'*40}).encode()
                    info=tarfile.TarInfo('cluster-input.json');info.size=len(data);tar.addfile(info,io.BytesIO(data))
                    if extra:
                        info=tarfile.TarInfo(extra);info.size=1;tar.addfile(info,io.BytesIO(b'x'))
                if repository=='gj3447/HOH' and extra is None:
                    self.assertEqual(cluster_job.source_metadata(path,p)['revision'],'a'*40)
                else:
                    with self.assertRaises(ValueError):cluster_job.source_metadata(path,p)


if __name__=='__main__':unittest.main()
