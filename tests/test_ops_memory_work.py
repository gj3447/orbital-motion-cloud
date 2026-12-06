import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ops,ops_memory_work as work,memory_tier as tier
from scripts import ops_memory_observation as monitor


class FakeNative:
    def __init__(self):
        self.properties={'LoadState':'not-found'};self.launches=0;self.lose_ack=False
        self.live=[];self.completed={}
    def show(self,unit):return dict(self.properties)
    def launch(self,row,path):
        self.launches+=1
        self.properties={'LoadState':'loaded','ActiveState':'active','SubState':'running','InvocationID':'invocation',
                         'Description':'omc-memory-work:'+row['id']+':'+row['spec_sha256'],'ExecMainPID':'77'}
        if self.lose_ack:raise TimeoutError('lost acknowledgement')
    def jobs(self):return {'leases':copy.deepcopy(self.live),'waiting':[]}
    def receipt(self,rid):return copy.deepcopy(self.completed.get(rid))
    def receipt_from_journal(self,row):return None


class WorkTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.source={'tool':'netdata','artifact_index':0,'path':str(self.root/'source'),
                     'sha256':'a'*64,'uri':'urn:source','source_uid':'artifact:stable','source_identity':[1,2,16*work.MIB,3,4],
                     'size_bytes':16*work.MIB,'binary_sha256':{'netdata':'b'*64,'netdatacli':'c'*64}}
        for p in (patch.object(work,'ROOT',self.root),patch.object(work,'source_pins',return_value={'fixture':'d'*64}),
                  patch.object(work,'LOADED_SOURCE_PINS',{'fixture':'d'*64}),
                  patch.object(work,'native_registry',return_value={'path':str(self.root/'native-state'),'device':1,'inode':2,'uid':1000}),
                  patch.object(work,'source_registration',side_effect=lambda *a:copy.deepcopy(self.source))):
            p.start();self.addCleanup(p.stop)
        self.config=work.initialize({'schema':'omc-ops-config/1'},['netdata'])
        self.directory=Path(self.config['memory_work']['state_root']);self.native=FakeNative()

    def submit(self,key='one'):return work.submit(self.config,'netdata',key)
    def step(self):return work.step(self.config,apply=True,backend=self.native)

    def finish(self,row,rid='1'*32,elapsed=10):
        directory=self.directory/row['id'];artifacts=self.root/('native-'+rid)/'artifacts';artifacts.mkdir(parents=True)
        handoff={'request_id':row['id'],'spec_sha256':row['spec_sha256'],'native_id':rid,
                 'native_project':'fixture-project','artifacts':str(artifacts),'boot_id':'boot','unit_invocation':'invocation'}
        tier.atomic(directory/'handoff.json',json.dumps(handoff).encode())
        s=row['spec'];result={'schema':'omc-artifact-consumption/1','status':'VERIFIED','managed_lease_id':rid,
            'source_uid':self.source['source_uid'],'source_sha256':self.source['sha256'],'source_uri':self.source['uri'],
            'source_bytes':self.source['size_bytes'],'role':'TOOL_RELEASE_ARTIFACT','work_request_id':row['id'],
            'work_spec_sha256':row['spec_sha256'],'selection_policy_revision':s['policy_revision'],
            'decision':{'mode':'NAS_BLOCKS','block_bytes':s['block_bytes']},'elapsed_seconds':elapsed,
            'process_peak_rss_bytes':32*work.MIB,'consumer_disk_read_bytes':16*work.MIB,
            'consumer_recovery':{'same_native_allocation':True,'max_attempts':2,'elapsed_seconds':elapsed,
                                 'attempts':[{'number':1,'pid':123,'exit_code':0}]},
            'staging':{'restored_sha256':self.source['sha256'],'restored_bytes':self.source['size_bytes'],
                       'released_payload_bytes':self.source['size_bytes']},
            'inventory':{'inventory_sha256':'e'*64,'members':3,'regular_files':2,
                         'selected_members':{'bin/srv/netdata':'b'*64,'bin/netdatacli':'c'*64}},
            'kernel':{'memory.max':str(128*work.MIB),'memory.swap.max':'0','memory.events':'oom 0\noom_kill 0'}}
        tier.atomic(artifacts/'memory-artifact-result.json',json.dumps(result).encode())
        self.native.completed[rid]={'schema':'storage-job-receipt/v1','id':rid,'label':work.label(row),
            'budget_bytes':s['growth_bytes'],
            'ram_limit_bytes':128*work.MIB,'swap_limit_bytes':0,'exit_code':0,'project':'fixture-project',
            'boot_id':'boot','work_dir':str(artifacts.parent)}
        self.native.live=[];self.native.properties.update(ActiveState='active',SubState='exited',MainPID='0')

    def test_lost_ack_and_controller_restart_keep_same_attempt(self):
        row=self.submit();self.native.lose_ack=True
        self.assertEqual(self.step()['status'],'UNKNOWN')
        self.native.live=[{'id':'1'*32,'label':work.label(row),'supervisor_state':'LIVE'}]
        self.assertEqual(self.step()['status'],'ADMITTED')
        self.assertEqual(self.native.launches,1)
        self.finish(row)
        self.assertEqual(self.step()['status'],'SUCCEEDED')
        self.assertEqual(self.native.launches,1)
        self.assertEqual(self.submit()['id'],row['id'])

    def test_feedback_changes_next_real_spec_and_validates_same_inventory(self):
        row=self.submit();self.step();self.finish(row);self.step()
        second=self.submit('two')
        self.assertEqual(second['spec']['block_bytes'],4*work.MIB)
        self.assertEqual(second['spec']['policy_revision'],2)
        self.assertEqual(second['spec']['source'],row['spec']['source'])
        self.native=FakeNative();self.step();self.finish(second,'2'*32,elapsed=8);self.step()
        f=work.inspect(self.config)['state']['feedback']
        self.assertEqual(f['revision'],3);self.assertEqual(f['decision'],'KEEP_LARGER_BLOCKS')

    def test_cooldown_and_repeated_regression_prevent_single_sample_ping_pong(self):
        v={'feedback':{'revision':3,'block_bytes':4*work.MIB,'candidate':None,'cooldown_until':1000,
                      'history':[{'source_uid':'s','block_bytes':work.MIB,'elapsed_seconds':10}]}}
        row={'id':'r','spec':{'block_bytes':4*work.MIB,'worker_ram_bytes':128*work.MIB}}
        result={'source_uid':'s','elapsed_seconds':12,'process_peak_rss_bytes':32*work.MIB,
                'inventory':{'inventory_sha256':'a'*64},'decision':{'mode':'NAS_BLOCKS'}}
        work._feedback(v,row,result,1001)
        self.assertEqual(v['feedback']['block_bytes'],4*work.MIB)
        work._feedback(v,row,result,1002)
        self.assertEqual(v['feedback']['block_bytes'],work.MIB)
        self.assertEqual(v['feedback']['cooldown_until'],1602)
        row['spec']['block_bytes']=work.MIB
        work._feedback(v,row,result,1003)
        self.assertIsNone(v['feedback']['candidate'])

    def test_missing_receipt_or_replaced_unit_never_relaunches(self):
        row=self.submit();self.step();self.native.properties={'LoadState':'not-found'}
        self.assertEqual(self.step()['status'],'UNKNOWN');self.assertEqual(self.native.launches,1)
        self.native.properties={'LoadState':'loaded','Description':'another request','InvocationID':'other'}
        with self.assertRaisesRegex(ValueError,'another request'):self.step()
        self.assertEqual(self.native.launches,1)

    def test_live_native_lease_prevents_terminal_success(self):
        row=self.submit();self.step();self.finish(row)
        self.native.live=[{'id':'1'*32,'label':work.label(row),'supervisor_state':'LIVE'}]
        self.assertEqual(self.step()['status'],'RUNNING')
        self.assertEqual(work.inspect(self.config)['state']['feedback']['revision'],1)

    def test_explicit_unallocated_native_refusal_is_terminal_without_fake_success(self):
        row=self.submit();self.step()
        self.native.properties.update(ActiveState='failed',SubState='failed',ExecMainCode='1',ExecMainStatus='125')
        self.assertEqual(self.step()['status'],'FAILED')
        stored=work.inspect(self.config)['state']['requests'][row['id']]
        self.assertEqual(stored['failure_phase'],'NATIVE_ADMISSION_REFUSAL')
        self.assertNotIn('result',stored);self.assertEqual(self.native.launches,1)

    def test_object_budget_is_selected_without_raising_native_ram_limit(self):
        small=self.submit()
        self.assertEqual(small['spec']['ram_cache_bytes'],16*work.MIB)
        self.assertEqual(small['spec']['growth_bytes'],64*work.MIB)
        self.source['size_bytes']=300*work.MIB
        large=self.submit('large')
        self.assertEqual(large['spec']['ram_cache_bytes'],4*work.MIB)
        self.assertEqual(large['spec']['growth_bytes'],304*work.MIB)
        self.assertEqual(large['spec']['worker_ram_bytes'],small['spec']['worker_ram_bytes'])

    def test_state_loss_and_source_change_do_not_create_new_authority(self):
        row=self.submit();self.source['source_identity'][3]+=1
        with self.assertRaisesRegex(ValueError,'registration changed'):self.step()
        self.assertEqual(self.native.launches,0)
        (self.directory/'state.json').rename(self.directory/'lost-state.json')
        with self.assertRaisesRegex(ValueError,'missing'):work.submit(self.config,'netdata','two')
        with self.assertRaisesRegex(ValueError,'missing'):work.initialize(self.config,['netdata'])

    def test_stopped_reclaim_does_not_stop_independent_work_observation(self):
        value={**self.config,'health':{},'memory_loop':{'enabled':True}}
        stopped={'status':'STOPPED_NO_PROGRESS','decision':{'action':'HOLD','reason':'NO_ELIGIBLE_CACHE'}}
        snapshot={'observed_at_epoch':1,'endpoints':{},'imports':{}}
        with patch('scripts.ops_memory_loop.step',return_value=stopped),patch.object(ops,'inspect',return_value=snapshot),\
             patch.object(work,'step',return_value={'status':'IDLE','execution_performed':False}),\
             patch.object(monitor,'current',return_value={'digest':'test','loaded':True}),\
             patch.object(monitor,'observe',return_value={'status':'OBSERVING'}):
            r=ops.loop_step(value,{'consecutive_failures':3},self.root/'routing.json',apply=True)
        self.assertEqual(r['status'],'DEGRADED');self.assertEqual(r['memory_feedback'],stopped)
        self.assertEqual(r['memory_work']['status'],'IDLE')

    def test_legacy_loss_never_rearms_reclaim_and_only_fenced_owners_receive_apply(self):
        value={**self.config,'health':{},'memory_loop':{'enabled':True}}
        missing={'status':'UNAVAILABLE','decision':{'action':'HOLD','reason':'MEMORY_FEEDBACK_STATE_UNAVAILABLE'}}
        snapshot={'observed_at_epoch':1,'endpoints':{},'imports':{}}
        for allowed in (False,True):
            gate={'status':'INDEPENDENT_OWNERS_READY' if allowed else 'HOLD'}
            with patch('scripts.ops_memory_loop.step',return_value=missing) as kernel,\
                 patch('scripts.ops_memory_loop.separate_owner_admission',return_value=gate),\
                 patch.object(ops,'inspect',return_value=snapshot),\
                 patch.object(work,'step',return_value={'status':'IDLE'}) as native,\
                 patch.object(monitor,'current',return_value={'digest':'test','loaded':True}),\
                 patch.object(monitor,'observe',return_value={'status':'OBSERVING'}):
                r=ops.loop_step(value,{},self.root/'routing.json',apply=True)
                self.assertEqual(r['memory_feedback'],missing)
                self.assertEqual(kernel.call_count,1)
                self.assertEqual(r['independent_memory_owners'],gate)
                self.assertEqual(native.call_args.kwargs['apply'],allowed)

if __name__=='__main__':unittest.main()
