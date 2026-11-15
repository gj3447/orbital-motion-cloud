"""Characterization of onboarding gaps, not passing acceptance of onboarding.

All effects are restricted to disposable local fixtures. No SSH, live cgroup,
mount, or production policy is changed. Passing means the stated limitation is
reproduced on the current source; replace these oracles when that gap is fixed.
"""
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from deploy.configure_cluster_owner import INSTALL
from scripts import cluster_job as job, cluster_owner, program_launch as launch

GIB = 1024**3
ROOT = Path(__file__).resolve().parents[1]


def fixture_policy(root):
    for name in ('runs', 'packages', 'cache'):
        (root / name).mkdir()
    python = str(Path(sys.executable).resolve())
    return dict(schema='omc-cluster-owner/1', enabled=True,
                authority='Dimension Walker', host_uid='host:macbook',
                root=str(root), python=python, user=pwd.getpwuid(os.getuid()).pw_name, home=str(root),
                python_sha256=hashlib.sha256(Path(python).read_bytes()).hexdigest(),
                policy_sha256='a'*64, tools={'node':'/usr/bin/true','uv':'/usr/bin/true'},
                tasks={'backend':'backend'}, max_memory_bytes=4*GIB,
                aggregate_memory_bytes=4*GIB, reserve_bytes=2*GIB,
                max_parallel=1, cpu_cores=1, max_seconds=60,
                disk_reserve_bytes=8*GIB, max_run_bytes=2*GIB,
                max_retained_bytes=16*GIB)


def node_from_policy(p):
    return dict(uid=p['host_uid'], adapter='cluster-job', authority=p['authority'],
                python=p['python'], runner='/fixture/cluster_job.py',
                config='/fixture/owner.json', state_root=p['root'], ssh=['fixture'],
                python_sha256=p['python_sha256'], policy_sha256=p['policy_sha256'],
                runner_sha256=job.sha(job.__file__), reserve_bytes=2*GIB,
                max_job_bytes=4*GIB, source_ref='isolated:test')


def catalog(nodes):
    return dict(schema='omc-program-catalog/1', authority='OWNER_LOCAL_CONFIGURATION',
                source_refs=['isolated:test'], nodes=nodes, programs={'test':dict(
                    kind='batch', memory_bytes=GIB, timeout_seconds=30,
                    max_disk_bytes=GIB, max_output_bytes=1024, stdin='none',
                    source_ref='isolated:test', profiles={name:dict(
                        argv=[n['python'],n['runner'],'--task','backend'],
                        cwd=n['state_root'], executable_sha256=n['python_sha256'])
                        for name,n in nodes.items()})})


class OnboardingGapCharacterization(unittest.TestCase):
    def test_new_host_name_is_rejected_before_any_installation(self):
        result=subprocess.run([sys.executable,str(ROOT/'deploy/configure_cluster_owner.py'),
            '--node','new-approved-linux-host','--ssh','fixture','--remote-root','/fixture',
            '--user','fixture','--home','/fixture','--worker','/unused'],
            capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,2)
        self.assertIn('invalid choice',result.stderr)

    def test_status_and_plan_can_be_ready_with_placeholder_toolchain(self):
        with tempfile.TemporaryDirectory() as folder:
            p=fixture_policy(Path(folder));n=node_from_policy(p)
            with patch.object(job,'memory_available',return_value=32*GIB), \
                 patch.object(job.shutil,'disk_usage',return_value=SimpleNamespace(free=100*GIB)):
                observed=job.status(p)
            self.assertEqual(observed['admission_blockers'],[])
            with patch.object(cluster_owner,'query',return_value=observed):
                decision=launch.plan(launch.validate(catalog({'fixture':n})),'test',
                                     probe=cluster_owner.observation,pinner=cluster_owner.pin)
            self.assertEqual(decision['status'],'READY')
            actual=subprocess.check_output([p['tools']['node'],'--version'],text=True)
            self.assertFalse(actual.strip().startswith('v24.'),actual)

    def test_missing_mount_identity_is_not_detected_by_free_space_admission(self):
        with tempfile.TemporaryDirectory() as folder:
            p=fixture_policy(Path(folder));p['work_root']=str(Path(folder)/'workspace')
            Path(p['work_root']).mkdir()  # ordinary root-FS directory, not intended bulk mount
            with patch.object(job.shutil,'disk_usage',return_value=SimpleNamespace(free=100*GIB)):
                observed=job.disk_admission(p)
            self.assertEqual(observed['admission_blockers'],[])
            self.assertNotIn('volume_identity_verified',observed)

    def test_orphan_running_record_has_no_age_based_reconciliation(self):
        with tempfile.TemporaryDirectory() as folder:
            p=fixture_policy(Path(folder));n=node_from_policy(p)
            directory=Path(folder)/'runs/lost';directory.mkdir()
            row={**job.identity(p),'key':'lost','status':'RUNNING','memory_bytes':GIB,
                 'started_at_epoch':1,'supervisor_pid':999999999,'child_pid':999999998,
                 'unit':'nonexistent-fixture.service','input_sha256':'b'*64}
            (directory/'run.json').write_text(json.dumps(row))
            with patch.object(job.time,'time',return_value=10**10):
                self.assertEqual(len(job.active(p)),1)
                raw=job.result(p,row,directory)
            previous={'run_id':'lost','node':'fixture','request':{'input_sha256':'b'*64},
                      'plan':{'candidates':[{'node':'fixture','observation':{'owner_identity':job.identity(p)}}]}}
            with patch.object(cluster_owner,'query',return_value=raw):
                self.assertEqual(cluster_owner.reconcile(n,previous,directory)['status'],'UNKNOWN')
            self.assertEqual(json.loads((directory/'run.json').read_text())['status'],'RUNNING')

    def test_remote_upgrade_then_lost_catalog_publication_needs_manual_repair(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);p=fixture_policy(root)
            config=root/'owner.json';config.write_text(json.dumps(p));old=config.read_bytes()
            data=b'# inert fixture, never executed\n'
            entry={'data':base64.b64encode(data).decode(),'sha256':hashlib.sha256(data).hexdigest()}
            request={'policy':p,'release':'fixture-version','files':{
                'cluster_job.py':entry,'cluster-ci-worker.py':entry},
                'expected_policy_sha256':hashlib.sha256(old).hexdigest(),
                'preserve_existing':True,'overrides':[],'tool_overrides':[]}
            first=subprocess.run([sys.executable,'-c',INSTALL],input=json.dumps(request),
                                 capture_output=True,text=True,timeout=10)
            self.assertEqual(first.returncode,0,first.stderr)
            installed=config.read_bytes();self.assertNotEqual(installed,old)
            # Crash boundary: local catalog still has the original expected digest.
            second=subprocess.run([sys.executable,'-c',INSTALL],input=json.dumps(request),
                                  capture_output=True,text=True,timeout=10)
            self.assertNotEqual(second.returncode,0)
            self.assertIn('Owner policy changed before upgrade',second.stderr)
            self.assertEqual(config.read_bytes(),installed)
            self.assertTrue(list(root.glob('owner.before-*.json')))

    def test_physical_parent_tag_does_not_deduplicate_owner_capacity(self):
        with tempfile.TemporaryDirectory() as folder:
            p=fixture_policy(Path(folder));one=node_from_policy(p);two=copy.deepcopy(one)
            one['uid']='host:wrapper-one';two['uid']='host:wrapper-two'
            one['physical_host_uid']=two['physical_host_uid']='host:one-machine'
            c=launch.validate(catalog({'one':one,'two':two}))
            observed=dict(at=time.time(),ttl=30,available_bytes=32*GIB,
                          owner_room_bytes=4*GIB,owner_state='FIXTURE')
            decision=launch.plan(c,'test',probe=lambda _:observed,
                                 pinner=lambda *args:one['python_sha256'])
            self.assertEqual(sum(x['eligible'] for x in decision['candidates']),2)
            self.assertFalse(decision['reservation_created'])
            # This proves no parent-budget check here, not an actual OOM or
            # absence of independently configured host/VM enforcement elsewhere.


if __name__=='__main__':unittest.main()
