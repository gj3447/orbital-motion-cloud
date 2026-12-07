import contextlib
import json
from pathlib import Path
import tempfile
import time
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

    def test_pending_owner_route_blocks_new_batches_even_with_an_old_empty_inventory(self):
        route={'pool_uuid':'pool','owner':'primary_archive','decision':'RECONCILE_SAME_OPERATION','operation':'a'*32}
        self.health['archive_route']=route
        result=cycle.cycle(self.p,{},self.path,True)
        self.assertEqual(result['archive_route'],route)
        self.assertEqual(result['status'],'WAITING_PRIMARY_OWNER')
        self.assertEqual(self.actions,[])
        route['pool_uuid']='other'
        with self.assertRaises(ValueError):cycle.cycle(self.p,{},self.path,True)

    def test_best_bounded_guest_batch_is_independent_of_enrollment_order(self):
        # Both batches fit. The smaller source has fewer allocated blocks
        # even though its logical transfer is the same size.
        self.health['archive_route']={'pool_uuid':'pool','owner':'secondary_archive','decision':'EVALUATE_OWNER_STEP'}
        second={**self.guest,'id':400,'volume_uuid':'second'}
        first={**self.row,'allocated':cycle.MIB}
        second_row={**self.row,'allocated':40*cycle.MIB}
        self.p['guests'].append(second)
        def rpc(argv,timeout=30):
            if argv[0]=='omc':return json.dumps({'pools':{'pool':self.health}}).encode()
            self.assertEqual(argv[0],'inventory')
            return json.dumps([first if argv[1]==307 else second_row]).encode()
        with patch.object(cycle,'call',side_effect=rpc), patch.object(cycle,'native',side_effect=lambda p,g,a,q:[a,g['id']]), \
             patch.object(cycle,'physical',return_value={'size':1024*cycle.MIB,'percent':95,'at':100,'uuid':'pool'}):
            for _ in range(2):
                result=cycle.cycle(self.p,{},self.path,False)
                self.assertEqual(result['selection']['volume_uuid'],'second')
                self.assertEqual(result['source_bytes'],40*cycle.MIB)
                self.p['guests'].reverse()
        self.assertFalse(self.path.exists())

    def test_batch_skips_file_outside_remaining_budget_and_stops_at_gap(self):
        rows=[{'id':[1,2,n,4,5],'allocated':n} for n in [60,50,30,10]]
        batch,allocated,transfer=cycle.candidate_batch(rows,100,85)
        self.assertEqual(([r['allocated'] for r in batch],allocated,transfer),([60,30],90,90))

    def test_deferred_revalidation_excludes_both_servers_and_rechecks_before_unlink(self):
        import os
        policy=self.root/'watch.json';config=self.root/'owner.json';ledger=self.root/'watch-state.json'
        def private(path,data):
            path.write_text(json.dumps(data));os.chmod(path,0o600)
        app={**self.guest,'kind':'vm','id':100,'volume_uuid':'app','ssh':'app'}
        nas={**app,'id':200,'volume_uuid':'store','ssh':'store'}
        alias={**self.guest,'id':301,'volume_uuid':'app'}
        self.p.update(nas='store',guests=[app,nas,alias,self.guest],stores=[{'uuid':'a'},{'uuid':'b'}])
        route={'pool_uuid':'pool','owner':'primary_archive','decision':'RECONCILE_SAME_OPERATION','operation':'f'*32,
               'owner_status':'WAITING_DEPLOYMENT_REVALIDATION','retry_at':time.time()+3600,
               'independent_review':{'watch_policy':str(policy),'secondary_policy_sha256':cycle.fingerprint(self.p)}}
        self.health['archive_route']=route
        record={'effective_pool_thresholds':{'pool_uuid':'pool'},'operation_id':route['operation'],
                'status':route['owner_status'],'next_retry_at_epoch':route['retry_at'],'observed_at_epoch':time.time()}
        private(policy,{'schema':'hoh/storage-watch@1','pool_uuid':'pool','owner_config':str(config)})
        private(config,{'schema':'hoh/object-archive-owner@1','app_host':'app','storage_host':'store',
                        'primary_uuid':'a','backup_uuid':'b'})
        route['independent_review'].update(watch_sha256=cycle.fingerprint(json.loads(policy.read_bytes())),
                                           source_sha256=cycle.fingerprint(json.loads(config.read_bytes())))
        private(ledger,record)
        self.assertEqual(cycle.independent_guests(self.p,route),{307})
        state={}
        def switch(p,g,row):
            self.assertEqual(g['id'],307)
            private(ledger,{**record,'operation_id':'c'*32})
            return self.receipt
        with patch.object(cycle,'archive_one',side_effect=switch):
            r=cycle.cycle(self.p,state,self.path,True)
        self.assertEqual(r['status'],'WAITING_PRIMARY_OWNER')
        self.assertEqual(state['intent']['verified'],self.receipt)
        self.assertNotIn('retire',self.actions)
        self.assertEqual(self.actions.count('inventory'),1)
        self.assertFalse(cycle.independent_guests(self.p,route))
        private(ledger,record)
        with patch.object(cycle,'archive_one') as recopy:
            result=cycle.cycle(self.p,state,self.path,True)
        recopy.assert_not_called()
        self.assertEqual(result['files'],1)
        self.assertIn('readback',self.actions)
        self.assertEqual(self.actions.count('retire'),1)
        private(ledger,{**record,'observed_at_epoch':time.time()-1801})
        self.assertFalse(cycle.independent_guests(self.p,route))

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
