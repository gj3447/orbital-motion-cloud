import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploy import journal_archive_cycle as cycle
from deploy import journal_archive_owner as owner


class JournalTierTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path=self.root/'state.json'
        self.guest={'volume_uuid':'lv','slot':'rootfs','volume':'local-lvm:vm-307-disk-0','id':307,'machine':'1'*32,'kind':'ct','ssh':'pve','root_source':'test','root_fsid':9}
        self.p={'pool_uuid':'pool','omc':'omc','guests':[self.guest],'target_percent':80,'pve':'pve',
                'batch':256*cycle.MIB,'age':7*86400,'reserve':1024**3,'archive_cap':8*1024**3,'rate':cycle.MIB,'stores':[]}
        self.row={'name':'system@'+'1'*32+'-'+'2'*16+'-'+'3'*16+'.journal',
                  'id':[1,2,64*cycle.MIB,4,5],'allocated':64*cycle.MIB}
        self.receipt={'status':'TWO_COPIES_VERIFIED','sha256':'e'*64}
        self.health={'capacity_bytes':1000,'reason':'POOL_DISK_HEADROOM','reclaim_to_ceiling_bytes':50,
                     'archive_owners':{'native':{'status':'NO_ELIGIBLE_DATA'}}}
        self.enterContext(patch.object(cycle.guest_backup,'mutation_guard',side_effect=lambda *args:contextlib.nullcontext()))
        self.actions=[]
        def rpc(args,timeout=30):
            if args[0]=='omc':return json.dumps({'pools':{'pool':self.health}}).encode()
            action=args[0];self.actions.append(action)
            return json.dumps({'inventory':[self.row],'stat':{'status':'MATCH'},'trim':{},
                               'readback':{'status':'VERIFIED','sha256':'e'*64},
                               'retire':{'status':'RETIRED','allocated':self.row['allocated']}}[action]).encode()
        self.enterContext(patch.object(cycle,'call',side_effect=rpc))
        self.enterContext(patch.object(cycle,'native',side_effect=lambda p,g,a,q:[a]))
        self.enterContext(patch.object(cycle,'cmd',return_value=['trim']))
        self.enterContext(patch.object(cycle,'physical',return_value={'size':1000,'percent':94,'uuid':'pool','at':101}))

    def test_verified_receipt_is_durable_before_retirement_and_no_progress_backs_off(self):
        state={}
        def finish(p,g,intent,replaying):
            self.assertEqual(json.loads(self.path.read_bytes())['intent']['verified'],self.receipt)
            return {'status':'RETIRED','allocated':self.row['allocated']}
        with patch.object(cycle,'archive_one',return_value=self.receipt),patch.object(cycle,'finish',side_effect=finish):
            result=cycle.cycle(self.p,state,self.path,True)
        self.assertEqual(result['status'],'NO_NET_DECREASE')
        self.assertEqual(result['source_allocated_bytes_retired'],self.row['allocated'])
        self.assertIsNone(state['intent'])

    def test_bad_segment_never_reaches_retirement_or_reappears_in_the_next_inventory(self):
        state={}
        with patch.object(cycle,'archive_one',return_value={'status':'JOURNAL_INTEGRITY_FAILED'}),patch.object(cycle,'finish') as finish:
            cycle.cycle(self.p,state,self.path,True)
            self.assertEqual(cycle.cycle(self.p,state,self.path,True)['status'],'NO_ARCHIVED_SEGMENTS')
            finish.assert_not_called()
        self.assertEqual(len(state['held_files']),1)
        self.assertNotIn('trim',self.actions)

    def test_interrupted_retirement_requires_a_new_read_of_both_archives(self):
        state={'policy':cycle.fingerprint(self.p),'intent':{'file':self.row,'guest':307,'verified':self.receipt}}
        with patch.object(cycle,'archive_one') as copy:
            cycle.cycle(self.p,state,self.path,True)
            copy.assert_not_called()
        self.assertLess(self.actions.index('readback'),self.actions.index('retire'))

    def test_backup_keeps_verified_intent_and_next_unlocked_tick_reconciles_same_file(self):
        state={'policy':cycle.fingerprint(self.p),'intent':{'file':self.row,'guest':307,'verified':self.receipt}}
        held=cycle.guest_backup.GuestHeld({'status':'WAIT_FOR_BACKUP','guest':307,'upid':'job','volume':'local-lvm:vm-307-disk-0'})
        with patch.object(cycle,'physical',side_effect=lambda p,g=None: (_ for _ in ()).throw(held) if g else {'size':1000,'percent':94}):
            waiting=cycle.cycle(self.p,state,self.path,True)
        self.assertEqual(waiting['status'],'WAIT_FOR_BACKUP')
        self.assertEqual(waiting['confirmed_retirements_this_tick'],0)
        self.assertEqual(state['intent']['file'],self.row)
        self.assertEqual(self.actions,[])
        with patch.object(cycle,'archive_one') as copy:
            result=cycle.cycle(self.p,state,self.path,True)
        copy.assert_not_called()
        self.assertIn(result['status'],('MEASURED','NO_NET_DECREASE'))
        self.assertEqual(result['reassessed_after_backup']['307']['upid'],'job')
        self.assertEqual(self.actions.count('retire'),1)
        self.assertIsNone(state['intent'])

    def test_timer_keeps_backup_visible_during_host_pressure_and_rechecks_after_unlock(self):
        saved={'status':'WAIT_FOR_BACKUP','guest':307,'upid':'original','volume':self.guest['volume'],
               'volume_uuid':'lv','pool_uuid':'pool'}
        state={'backup_waits':{'307':saved}}
        hold=cycle.guest_backup.GuestHeld(saved)
        def observe(p,g=None):
            if g:raise hold
            return {'size':1000,'percent':94,'uuid':'pool','at':100}
        with patch.object(cycle,'physical',side_effect=observe),patch.object(cycle,'stalled',return_value={'io':18}):
            result=cycle.cycle(self.p,state,self.path,True)
        self.assertEqual(result['status'],'WAITING_HOST_HEADROOM')
        self.assertEqual(result['backup_waits']['307']['upid'],'original')
        self.assertEqual(result['confirmed_retirements_this_tick'],0)
        self.health['reclaim_to_ceiling_bytes']=0
        result=cycle.cycle(self.p,state,self.path,True)
        self.assertEqual(result['reassessed_after_backup']['307']['volume_uuid'],'lv')
        self.assertFalse(state['backup_waits'])
        self.assertEqual(self.actions,[])

    def test_primary_recovery_or_cleared_pressure_does_not_start_copy(self):
        self.health['archive_owners']['native']['status']='RUNNING'
        self.assertEqual(cycle.cycle(self.p,{},self.path,True)['status'],'WAITING_PRIMARY_OWNER')
        self.health['reclaim_to_ceiling_bytes']=0
        self.assertEqual(cycle.cycle(self.p,{},self.path,True)['status'],'TARGET_REACHED_OR_PRESSURE_CLEARED')
        self.assertFalse(self.actions)

    def test_only_well_formed_rotated_names_can_enter_an_archive(self):
        self.assertTrue(owner.NAME.fullmatch(self.row['name']))
        for name in ('system.journal','../'+self.row['name'],self.row['name']+'~','user-1000.journal'):
            self.assertIsNone(owner.NAME.fullmatch(name))

    def test_rotated_but_still_online_segment_is_preserved(self):
        state={}
        with patch.object(cycle,'archive_one',return_value={'status':'SOURCE_NOT_SEALED'}),patch.object(cycle,'finish') as finish:
            result=cycle.cycle(self.p,state,self.path,True)
            self.assertEqual(result['status'],'PRESERVED_INELIGIBLE_JOURNAL')
            finish.assert_not_called()
            self.assertIn('SOURCE_NOT_SEALED',state['held_files'].values())
            self.assertEqual(cycle.cycle(self.p,state,self.path,True)['status'],'NO_ARCHIVED_SEGMENTS')
