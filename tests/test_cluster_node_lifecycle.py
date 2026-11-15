"""Native owner contracts: storage fallback and interrupted execution evidence."""
import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from scripts import cluster_job as job
from scripts import cluster_owner,program_launch as launch,owner_receipt

OLD_BOOT='11111111-1111-4111-8111-111111111111'
NEW_BOOT='22222222-2222-4222-8222-222222222222'


class NativeNodeLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        for name in ('runs','packages','cache'):(self.root/name).mkdir()
        self.policy={'root':str(self.root),'host_uid':'host:inspect-eval-01','policy_sha256':'a'*64,
                     'python_sha256':'b'*64,'max_archive_bytes':1024**2}
        self.observed={'identity':{'target':'/','fstype':'ext4','fsroot':'/',
                        'kind':'FILESYSTEM_UUID','value':'expected-volume'},
                       'free_inodes':50000,'inode_observation':'AVAILABLE','free_bytes':100*1024**3}
        self.policy['storage_binding']={'schema':'omc-storage-binding/1','volumes':{
            role:{'path':path,'identity':copy.deepcopy(self.observed['identity']),'min_free_inodes':32768}
            for role,path in job.storage_paths(self.policy).items()}}

    def test_mount_replacement_blocks_staging_before_creating_any_file(self):
        changed=copy.deepcopy(self.observed);changed['identity']['value']='other-volume'
        before=set(self.root.rglob('*'))
        with patch.object(job,'volume_observation',return_value=changed):
            with self.assertRaisesRegex(ValueError,'VOLUME_IDENTITY'):job.stage(self.policy,'c'*64,io.BytesIO(b'payload'),7)
        self.assertEqual(before,set(self.root.rglob('*')))

    def test_worker_rechecks_volume_before_extracting_or_executing(self):
        with patch.object(job,'volume_observation',side_effect=ValueError('missing mount')),patch.object(job.os,'execve') as execute:
            with self.assertRaisesRegex(ValueError,'STORAGE_BINDING'):job.worker(self.policy,self.root/'runs/unused')
            execute.assert_not_called()

    def test_inode_shortage_and_unknown_are_distinct_from_bytes(self):
        with patch.object(job,'volume_observation',return_value=self.observed):
            self.assertEqual(job.require_storage(self.policy)['state'],'VERIFIED')
            self.observed['free_inodes']=100
            self.assertIn('INODE_RESERVE:work_root',job.storage_status(self.policy)['blockers'])
            self.observed['free_inodes']=None
            self.assertIn('INODE_OBSERVATION:work_root',job.storage_status(self.policy)['blockers'])

    def test_binding_must_cover_every_effective_path(self):
        self.policy['backing_path']='/different-drive'
        with patch.object(job,'volume_observation',return_value=self.observed):
            self.assertEqual(job.storage_status(self.policy)['state'],'BLOCKED')

    def test_bound_storage_maintenance_cannot_delete_from_a_replacement_volume(self):
        with patch.object(job,'volume_observation',side_effect=ValueError('wrong mount')):
            for action in [lambda:job.maintenance(self.policy),lambda:job.compact_archive(self.policy,'c'*64),
                           lambda:job.repair_empty_stage(self.policy,'c'*64)]:
                with self.assertRaisesRegex(ValueError,'STORAGE_BINDING'):action()

    def row(self,status='RUNNING'):
        self.policy.pop('storage_binding',None)
        directory=self.root/'runs/orphan';directory.mkdir()
        value={**job.identity(self.policy),'key':'orphan','status':status,'memory_bytes':128*1024**2,
               'boot_id':OLD_BOOT,'supervisor_pid':123,'supervisor_start_ticks':'999',
               'enforcement':'SYSTEMD_CGROUP','unit':'omc-ci-'+'a'*24,'request_sha256':'c'*64,
               'unit_identity':{'invocation_id':'d'*32,'control_group':'/omc.slice/omc-ci.slice/omc-ci-'+'a'*24+'.service',
                                'description':'OMC request '+'c'*64}}
        (directory/'run.json').write_text(json.dumps(value));return directory,value

    def test_reboot_releases_old_reservation_but_does_not_claim_effect_or_success(self):
        directory,value=self.row()
        with patch.object(job,'boot_id',return_value=NEW_BOOT),patch.object(job,'systemd_state',return_value={'LoadState':'not-found'}),\
             patch.object(job,'systemd_cgroup_empty',return_value=True),patch.object(job.os,'killpg') as signal:
            result=job.recover_termination(self.policy,directory)
            self.assertEqual(result['status'],'FAILED');self.assertEqual(result['effect_status'],'UNKNOWN')
            self.assertEqual(result['reason'],'HOST_REBOOT');self.assertEqual(job.active(self.policy),[])
            self.assertEqual(job.result(self.policy,result,directory)['missing_output_files'],['stdout','stderr'])
            signal.assert_not_called()

    def test_reboot_cannot_release_with_new_unit_at_same_name(self):
        directory,value=self.row()
        with patch.object(job,'boot_id',return_value=NEW_BOOT),patch.object(job,'systemd_state',return_value={'LoadState':'loaded','InvocationID':'e'*32}):
            with self.assertRaisesRegex(ValueError,'native unit exists'):job.recover_termination(self.policy,directory)
        self.assertEqual(json.loads((directory/'run.json').read_text()),value)

    def test_live_original_supervisor_keeps_reservation(self):
        directory,value=self.row()
        with patch.object(job,'boot_id',return_value=OLD_BOOT),patch.object(job,'process_start',return_value='999'),\
             patch.object(job,'termination_observation') as observe:
            self.assertEqual(job.recover_termination(self.policy,directory),value);observe.assert_not_called()

    def test_reused_pid_is_not_original_supervisor_and_only_confirmed_stop_releases(self):
        directory,value=self.row()
        with patch.object(job,'boot_id',return_value=OLD_BOOT),patch.object(job,'process_start',return_value='different'),\
             patch.object(job,'termination_observation',return_value={'confirmed':False}):
            self.assertEqual(job.recover_termination(self.policy,directory)['status'],'RUNNING')
        with patch.object(job,'boot_id',return_value=OLD_BOOT),patch.object(job,'process_start',return_value=None),\
             patch.object(job,'termination_observation',return_value={'confirmed':True}):
            fixed=job.recover_termination(self.policy,directory)
            self.assertEqual(fixed['status'],'FAILED');self.assertEqual(fixed['reason'],'SUPERVISOR_LOST')

    def test_unbound_legacy_run_is_not_released_just_because_old(self):
        directory,value=self.row();value.pop('boot_id');(directory/'run.json').write_text(json.dumps(value))
        with patch.object(job,'termination_observation') as observe:
            self.assertEqual(job.recover_termination(self.policy,directory),value);observe.assert_not_called()

    def test_proc_start_parser_handles_parentheses_in_process_name(self):
        with patch.object(Path,'read_text',return_value='123 (name with ) parenthesis) '+ ' '.join(['S']+['0']*18+['456'])):
            self.assertEqual(job.process_start(123),'456')

    def test_small_work_uses_its_disk_bound_and_accounts_for_other_commitments(self):
        p={**self.policy,'disk_reserve_bytes':8*1024**3,'max_run_bytes':2*1024**3,'max_retained_bytes':24*1024**3}
        p.pop('storage_binding')
        sample={'bytes':23*1024**3,'observed_at_epoch':job.time.time(),'policy_sha256':p['policy_sha256']}
        (self.root/'storage-accounting.json').write_text(json.dumps(sample))
        with patch.object(job.shutil,'disk_usage',return_value=SimpleNamespace(free=100*1024**3)):
            self.assertIn('Retained owner storage budget',job.disk_admission(p)['admission_blockers'])
            small=job.disk_admission(p,64*1024**2,256*1024**2)
            self.assertEqual(small['admission_blockers'],[])
            self.assertEqual(small['disk_capacity_bytes'],768*1024**2)
            self.assertIn('Retained owner storage budget',job.disk_admission(p,64*1024**2,1024**3)['admission_blockers'])

    def test_launch_and_native_request_agree_on_effective_disk_ceiling(self):
        n={'uid':'host:inspect-eval-01','policy_sha256':'a'*64,'runner_sha256':'b'*64,'python_sha256':'c'*64,
           'disk_request_version':1,'max_run_bytes':2*1024**3,'max_job_bytes':1024**3,'reserve_bytes':2*1024**3}
        o={'at':100,'ttl':30,'available_bytes':4*1024**3,'owner_room_bytes':1024**3,
           'owner_disk_room_bytes':1024**3,'owner_max_disk_bytes':2*1024**3}
        for declared,reason in [(64*1024**2,None),(4*1024**3,'OWNER_DISK_HEADROOM')]:
            p={'max_disk_bytes':declared,'timeout_seconds':30}
            self.assertEqual(launch.eligibility(n,p,o,128*1024**2,100),reason)
            request,binding=cluster_owner.prepare_request(n,p,{'argv':['python','runner','--task','check']},
                'budget',128*1024**2,json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}).encode(),self.root)
            self.assertEqual(request['disk_bytes'],min(declared,n['max_run_bytes']))
            raw={**binding['expected'],'disk_bytes':request['disk_bytes']+1}
            with self.assertRaisesRegex(ValueError,'disk_bytes'):owner_receipt.verify(raw,binding)

    def test_new_disk_protocol_does_not_ignore_volume_identity_blockers(self):
        n={'disk_request_version':1,'max_run_bytes':2*1024**3}
        value={'observed_at_epoch':job.time.time(),'active':0,'limits':{'max_parallel':1},
            'disk_request_version':1,'max_run_bytes':2*1024**3,'disk_capacity_bytes':1024**3,
            'admission_blockers':['Retained owner storage budget','VOLUME_IDENTITY:root']}
        with patch.object(cluster_owner,'query',return_value=value):
            with self.assertRaisesRegex(ValueError,'VOLUME_IDENTITY'):cluster_owner.observation(n)


if __name__=='__main__':unittest.main()
