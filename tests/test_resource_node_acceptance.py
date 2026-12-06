import base64
import copy
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import cluster_job, node_acceptance, node_storage_probe, program_launch as launch
from tests.test_program_launch import catalog


class NodeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.active = self.root/'active.json'
        self.candidate = self.root/'candidate'/'catalog.json'
        self.baseline = catalog()
        self.active.write_text(json.dumps(self.baseline))
        self.node = dict(uid='host:pc', authority='Dimension Walker', adapter='windows-job',
                         ssh=['pc'], python='C:/OMC/python.exe', runner='C:/OMC/worker.py',
                         config='C:/OMC/config.json', state_root='C:/OMC/state',
                         python_sha256='a'*64, runner_sha256='b'*64, policy_sha256='c'*64,
                         reserve_bytes=2*launch.GIB, max_job_bytes=launch.GIB, source_ref='test:owner')
        self.profile = dict(argv=[self.node['python'], self.node['runner'], '--worker', 'sha256-stdin'],
                            cwd=self.node['state_root'], executable_sha256='a'*64)
        self.stage()

    def stage(self):
        for key in ('node', 'profile'):
            (self.root/key).write_text(json.dumps(getattr(self,key)))
        return node_acceptance.stage(self.active,self.candidate,'pc','hash','Dimension Walker',
                                     self.root/'node',self.root/'profile')

    def record(self):
        directory=self.candidate.parent/'runs'/'trial'
        directory.mkdir(parents=True)
        (directory/'stdout').write_bytes(b'answer')
        expected = {'key':'trial','input_sha256':'d'*64,'task':'sha256-stdin','request_sha256':'f'*64,
                    'host_uid':self.node['uid'], **{k:self.node[k] for k in ('policy_sha256','python_sha256','runner_sha256')}}
        result = {'run_id':'trial','node':'pc','execution_host_uid':self.node['uid'],
                  'status':'SUCCEEDED','execution_owner':'windows-job',
                  'owner_receipt':{**expected,'status':'SUCCEEDED','returncode':0,'active_processes_after':0,'at':time.time()},
                  'native_request_binding':{'schema':'omc-native-request-binding/1','adapter':'windows-job',
                                            'expected':expected,'output_limit':1024},
                  'stdout_sha256':launch.sha(b'answer'), 'verified_timing':{'observed_at':time.time()},
                  'lifecycle':{'phases':{'verification':{'status':'VERIFIED'}}},
                  'request':{'on':'pc','program':'hash','input_sha256':'d'*64,'memory':128*1024**2,
                             'expected_stdout_sha256':launch.sha(b'answer'),
                             'catalog_sha256':launch.digest(launch.load(self.candidate))}}
        (directory/'run.json').write_text(json.dumps(result))
        return directory, result

    def accept(self):
        return node_acceptance.accept(self.active,self.candidate,'pc','hash','Dimension Walker','trial',
                                      'd'*64,launch.sha(b'answer'),True)

    def test_staging_is_isolated_idempotent_and_requires_one_delta(self):
        self.assertEqual(self.stage()['status'],'STAGED')
        self.assertEqual(launch.load(self.active),self.baseline)
        candidate = launch.load(self.candidate)
        with self.assertRaisesRegex(ValueError,'authority'):
            node_acceptance.proposed_catalog(self.baseline,candidate,'pc','hash','METAHUMO')
        candidate['nodes']['dev-01']['max_job_bytes'] += 1
        with self.assertRaisesRegex(ValueError,'exactly'):
            node_acceptance.proposed_catalog(self.baseline,candidate,'pc','hash','Dimension Walker')

    def test_bad_receipts_and_tampered_output_never_publish(self):
        directory, good = self.record()
        for key,value in [('status','UNKNOWN'),('active_processes_after',1),('policy_sha256','f'*64)]:
            run = copy.deepcopy(good)
            run['owner_receipt'][key] = value
            (directory/'run.json').write_text(json.dumps(run))
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.accept()
        good['verified_timing']['observed_at'] -= 4000
        (directory/'run.json').write_text(json.dumps(good))
        with self.assertRaisesRegex(ValueError,'expired'):
            self.accept()
        (directory/'stdout').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError,'stdout'):
            self.accept()
        self.assertEqual(launch.load(self.active),self.baseline)

    def test_concurrent_owner_edit_survives_publication(self):
        _, good = self.record()
        live = {**good['owner_receipt'],'stdout_base64':base64.b64encode(b'answer').decode()}
        def concurrent(*args,**kwargs):
            self.baseline['source_refs'].append('new-owner-decision')
            launch.atomic(self.active,self.baseline)
            return {'status':'READY','selected':'pc'}
        with patch.object(node_acceptance.windows_owner,'query',return_value=live), \
                patch.object(launch,'plan',side_effect=concurrent), self.assertRaisesRegex(ValueError,'changed during'):
            self.accept()
        self.assertEqual(launch.load(self.active),self.baseline)

    def test_successful_local_receipt_cannot_hide_a_changed_live_result(self):
        _, good = self.record()
        live = {**good['owner_receipt'],'stdout_base64':base64.b64encode(b'other').decode()}
        with patch.object(node_acceptance.windows_owner,'query',return_value=live), self.assertRaisesRegex(ValueError,'Live canary'):
            self.accept()
        self.assertNotIn('pc',launch.load(self.active)['nodes'])

    def test_registered_explicit_temp_root_is_part_of_volume_coverage(self):
        policy={'root':'/workspace','tmp_root':'/scratch'}
        self.assertEqual(cluster_job.storage_paths(policy)['tmp_root'],'/scratch')
        policy['storage_binding']={'schema':'omc-storage-binding/1','volumes':{}}
        self.assertEqual(cluster_job.storage_status(policy)['state'],'BLOCKED')

    @unittest.skipUnless(sys.platform=='linux' and Path('/proc/self/fdinfo').is_dir(), 'Linux mount namespace')
    def test_probe_mismatch_and_actual_open_wal_files(self):
        path=Path(self.enterContext(tempfile.TemporaryDirectory(dir='/dev/shm'))).resolve()
        sample=node_storage_probe.inspect_directory(path)
        for boot, mount in [('other',sample['mount_id']), (sample['boot_id'],sample['mount_id']+1)]:
            with self.assertRaisesRegex(ValueError,'before first write'):
                node_storage_probe.inspect_directory(path,boot,mount)
        with self.assertRaisesRegex(ValueError,'Insufficient'):
            node_storage_probe.inspect_directory(path,sample['boot_id'],sample['mount_id'],2**62)
        result=node_storage_probe.inspect_directory(path,sample['boot_id'],sample['mount_id'])
        self.assertEqual(result['opened_mount_ids'], dict.fromkeys(['db','wal','shm'],sample['mount_id']))
        self.assertEqual(result['reopened_rows'],1)
        self.assertEqual(list(path.iterdir()),[])
