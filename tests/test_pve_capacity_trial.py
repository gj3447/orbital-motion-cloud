import copy
import unittest
from deploy import pve_capacity_trial as drill
from deploy import pool_placement_evidence as evidence


class RestoreTrialTests(unittest.TestCase):
    def test_native_vg_extents_and_reclaim_gap_use_different_denominators(self):
        view=evidence.capacity(100_000,90,80,100,400,3)
        self.assertEqual(view['configured_percent_step_bytes'],3000)
        self.assertEqual(view['vg_free_bytes'],400)
        self.assertEqual(view['reclaim_bytes_to_target'],10010)
        self.assertEqual(view['added_bytes_to_target'],12600)
        with self.assertRaises(ValueError):evidence.capacity(0,90,80,100,400,3)

    def setUp(self):
        self.p={'source':100,'trial':99100,'trial_name':'isolated','slot':'scsi0','tag':'owner-trial',
                'description':'owner isolated trial','target':'hdd','source_name':'source','source_volume':'fast:vm-100-disk-0',
                'latency_ratio':1.25,'latency_slack_ms':1}
        self.config={'name':'isolated','description':'owner isolated trial','tags':'owner-trial','onboot':0,'protection':1,
                     'scsi0':'hdd:99100/vm-99100-disk-1.raw,size=240G','net0':'virtio,link_down=1'}
        self.sample={'machine':'same','boot_id':'live','release_sha256':'release','units':{'worker':{'ActiveState':'active','MainPID':'8'}},
                    'http':{'ready':{'errors':0,'n':20,'status_codes':[200],'p95_ms':3}},'sqlite_full_sync':{'p95_ms':2}}

    def test_unowned_connected_or_self_referencing_images_cannot_boot(self):
        drill.check_hardware(self.p,self.config,trial=True)
        for field,value in [('net0','virtio,bridge=vmbr0'),('onboot',1),('scsi0','hdd:100/vm-100-disk-0.raw'),
                            ('hookscript','outside'),('hostpci0','00:01'),('name','source'),('net1','virtio,link_down=1')]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                drill.check_hardware(self.p,{**self.config,field:value},trial=True)

    def test_readiness_cannot_hide_slow_durable_writes_or_a_different_release(self):
        trial=copy.deepcopy(self.sample);trial['boot_id']='replica'
        self.assertEqual(drill.compare(self.p,self.sample,trial),[])
        trial['sqlite_full_sync']['p95_ms']=40
        self.assertEqual(drill.compare(self.p,self.sample,trial),['DURABLE_WRITE_LATENCY'])
        trial['release_sha256']='different';trial['http']['ready']['errors']=1
        self.assertEqual(drill.compare(self.p,self.sample,trial),['APPLICATION_REVISION','HTTP:ready','DURABLE_WRITE_LATENCY'])

    def test_native_task_absence_or_running_never_submits_a_second_restore(self):
        from unittest.mock import patch
        from pathlib import Path
        self.p['node']='host'
        intent={'created_at':10}
        with patch.object(drill,'stage',return_value=intent),patch.object(drill,'api',return_value=[]) as api,patch.object(drill,'run') as run:
            self.assertEqual(drill.cycle(self.p,Path('/unused'),{},True)['phase'],'RESTORE_INTENT_AWAITING_NATIVE_TASK')
            api.return_value=[{'node':'host','id':'99100','starttime':12,'status':'RUNNING','upid':'task-id'}]
            self.assertEqual(drill.cycle(self.p,Path('/unused'),{},True)['phase'],'RESTORING')
            run.assert_not_called()

    def test_trial_cleanup_cannot_touch_the_source_or_inflight_guest(self):
        from pathlib import Path
        from unittest.mock import patch
        state={'phase':'RESTORING','boot_intent':10,'finished':20}
        with patch.object(drill,'run') as run:
            with self.assertRaises(ValueError):drill.dispose(self.p,Path('/unused'),state,True)
            state['phase']='NOT_QUALIFIED'
            with self.assertRaises(ValueError):
                drill.dispose({**self.p,'trial':100,'storage_guest':200},Path('/unused'),state,True)
            run.assert_not_called()
