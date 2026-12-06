"""Offline fault injection for the 2026-11-11 lifecycle/admission review.

Expected failures are OPEN findings, not successful safety checks. Once fixed,
an unexpected success requires removing the marker and retaining the regression.
No network, real systemd unit, browser, production lease, or large RAM allocation
is used. Native owner policy is exercised against temporary fixture state.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from unittest.mock import patch

from scripts import cluster_job as cj, cluster_owner as co, program_launch as launch, windows_owner as wo

GUARD_PATH = Path(os.environ.get('OMC_NATIVE_GUARD_TEST_SOURCE',Path(__file__).resolve().parents[2] / 'ORCA_SETTING/scripts/storage_guard.py'))
spec = importlib.util.spec_from_file_location('audit_storage_guard', GUARD_PATH)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
G = 1024**3
M = 1024**2


def identity():
    return {'host_uid':'host:mac-operator','policy_sha256':'a'*64,
            'runner_sha256':'b'*64,'python_sha256':'c'*64}


def record():
    return {'run_id':'wanted','status':'UNKNOWN','node':'mac-operator','execution_owner':'cluster-job',
            'request':{'input_sha256':'d'*64,'memory':128*M,'program':'python-unittest-bundle'},
            'plan':{'candidates':[{'node':'mac-operator','host_uid':'host:mac-operator',
                                 'observation':{'owner_identity':identity()}}]}}


def node():
    return {'uid':'host:mac-operator',**{k:v for k,v in identity().items() if k!='host_uid'}}


class NativeAdmissionAudit(unittest.TestCase):
    def test_ram_commitments_cannot_exceed_available_bytes_before_workers_charge(self):
        # Two legal 8-GiB caps, two independent projects, one unchanged 13-GiB
        # observation: no real memory is allocated by this witness.
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder); state=root/'state'
            cfg={'state_dir':str(state),'owner':'fixture/audit','max_parallel':4}
            stack.enter_context(patch.object(guard,'snapshot',return_value={'pool':{},'root':{},'bulk':{}}))
            stack.enter_context(patch.object(guard,'decide'))
            stack.enter_context(patch.object(guard,'process_identity',return_value={'boot_id':'0'*8+'-0000-0000-0000-000000000000','start_ticks':'fixture'}))
            headroom=guard.resource_result(13*G,0,{'min_available_memory_bytes':12*G,'max_load1':12})
            stack.enter_context(patch.object(guard,'resource_headroom',return_value=headroom))
            with self.assertRaises(guard.SlotBusy):
                guard.allocate(cfg,state,'a'*20,1,'bulk','a'*32,label='audit',ram_bytes=8*G)
            self.assertEqual(list((state/'leases').glob('*.json')),[])
            headroom['available_memory_bytes']=24*G
            first=guard.allocate(cfg,state,'a'*20,1,'bulk','a'*32,label='audit',ram_bytes=8*G)
            self.assertEqual(first['ram_limit_bytes'],8*G);self.assertNotIn('child_pid',first)
            with self.assertRaises(guard.SlotBusy):
                guard.allocate(cfg,state,'b'*20,1,'bulk','b'*32,label='audit',ram_bytes=8*G)
            self.assertEqual(sum(json.loads(p.read_text())['ram_limit_bytes'] for p in (state/'leases').glob('*.json')),8*G)

    def test_native_and_omc_agree_at_the_same_headroom(self):
        available=12*G+G//2
        native=guard.resource_result(available,0,{'min_available_memory_bytes':12*G,'max_load1':12})
        n={'reserve_bytes':8*G,'max_job_bytes':8*G}
        accounting=guard.ram_accounting(native,[])
        observation={'at':100.,'ttl':30,'available_bytes':available,'owner_room_bytes':accounting['maximum_request_bytes'],'owner_reserve_bytes':12*G}
        reason=launch.eligibility(n,{},observation,G,100.)
        self.assertEqual(not native['blockers'] and not guard.ram_request_blockers(accounting,G),reason is None)
        native=guard.resource_result(24*G,0,{'min_available_memory_bytes':12*G,'max_load1':12})
        accounting=guard.ram_accounting(native,[{'id':'a'*32,'ram_limit_bytes':8*G}])
        observation.update(available_bytes=24*G,owner_room_bytes=accounting['maximum_request_bytes'])
        for requested in (G,4*G,5*G,8*G):
            self.assertEqual(not guard.ram_request_blockers(accounting,requested),launch.eligibility(n,{},observation,requested,100.) is None)

    def test_kernel_cap_is_still_explicit_and_oversized_job_is_rejected(self):
        args=guard.job_scope_command('a'*32,['/usr/bin/true'],128*M,60)
        self.assertIn('--property=MemoryMax='+str(128*M),args)
        self.assertIn('--property=MemorySwapMax=0',args)
        with self.assertRaises(ValueError):guard.job_scope_command('b'*32,['/usr/bin/true'],9*G,60)


class ReceiptAndTerminationAudit(unittest.TestCase):
    def test_cluster_reconcile_rejects_another_job_with_the_same_input(self):
        raw={**identity(),'key':'another-job','input_sha256':'d'*64,'status':'SUCCEEDED',
             'task':'another-shard','returncode':0,'stdout':'WRONG_JOB_RESULT','stderr':''}
        with tempfile.TemporaryDirectory() as folder, patch.object(co,'query',return_value=raw):
            with self.assertRaisesRegex(ValueError,'key|job|request|mismatch'):
                co.reconcile(node(),record(),Path(folder))

    def test_windows_reconcile_rejects_changed_task_and_request_limits(self):
        raw={**identity(),'key':'wanted','input_sha256':'d'*64,'status':'SUCCEEDED',
             'task':'unrelated-task','request_sha256':'f'*64,'memory_limit_bytes':8*G,
             'returncode':0,'active_processes_after':0,'stdout_base64':'','stderr_base64':''}
        with tempfile.TemporaryDirectory() as folder, patch.object(wo,'query',return_value=raw):
            with self.assertRaisesRegex(ValueError,'task|request|limit|mismatch'):
                wo.reconcile(node(),record(),Path(folder))

    def test_changed_input_and_original_owner_still_fail_closed(self):
        for change in ({'input_sha256':'e'*64},{'policy_sha256':'e'*64}):
            raw={**identity(),'key':'wanted','input_sha256':'d'*64,'status':'SUCCEEDED',
                 'stdout':'','stderr':'',**change}
            with tempfile.TemporaryDirectory() as folder, patch.object(co,'query',return_value=raw):
                with self.assertRaises(ValueError):co.reconcile(node(),record(),Path(folder))

    def test_uncertain_native_result_does_not_become_success(self):
        raw={**identity(),'key':'wanted','input_sha256':'d'*64,'status':'RUNNING'}
        with tempfile.TemporaryDirectory() as folder, patch.object(co,'query',return_value=raw):
            self.assertEqual(co.reconcile(node(),record(),Path(folder))['status'],'UNKNOWN')

    def test_failed_systemd_stop_cannot_release_a_possibly_live_worker(self):
        class Client:
            pid=987654321
            returncode=None
            waits=0
            def poll(self):return None
            def wait(self,timeout):
                self.waits+=1
                if self.waits==1:raise subprocess.TimeoutExpired('systemd-run client',timeout)
                self.returncode=-9;return self.returncode
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root=Path(folder);(root/'runs').mkdir();(root/'packages').mkdir()
            archive=root/'fixture.tar';archive.write_bytes(b'synthetic archive; extraction is not executed')
            policy_file=root/'owner.json';policy_file.write_text('{}')
            p={'root':str(root),'_path':str(policy_file),'host_uid':'host:inspect-eval-01',
               'policy_sha256':cj.sha(policy_file),'python_sha256':'c'*64,'python':'/usr/bin/python3',
               'user':'fixture','tasks':{'python':'python'},'max_memory_bytes':G,'max_seconds':60,
               'max_parallel':1,'reserve_bytes':2*G,'max_run_bytes':M,'max_retained_bytes':16*M,'cpu_cores':1}
            request={'key':'stop-failure','task':'python','archive_sha256':'d'*64,'revision':'e'*40,
                     'memory_bytes':128*M,'timeout_seconds':1,'input_sha256':'f'*64,
                     'policy_sha256':p['policy_sha256'],'runner_sha256':cj.sha(cj.__file__)}
            client=Client()
            stack.enter_context(patch.object(cj.sys,'platform','linux'))
            stack.enter_context(patch.object(cj.os,'getuid',return_value=1000))
            stack.enter_context(patch.object(cj,'archive_path',return_value=archive))
            stack.enter_context(patch.object(cj,'source_metadata'))
            stack.enter_context(patch.object(cj,'status',return_value={'active':0,'room_bytes':G,
                'available_bytes':8*G,'reserved_bytes':0,'admission_blockers':[],'enforcement':'SYSTEMD_CGROUP'}))
            stack.enter_context(patch.object(cj,'retained_bytes',return_value=0))
            stack.enter_context(patch.object(cj,'kernel_memory_peak',return_value=None))
            stack.enter_context(patch.object(cj,'boot_id',return_value='0'*8+'-0000-0000-0000-000000000000'))
            stack.enter_context(patch.object(cj,'process_start',return_value='fixture'))
            unit='omc-ci-'+__import__('hashlib').sha256(request['key'].encode()).hexdigest()[:24]
            stack.enter_context(patch.object(cj,'systemd_state',return_value={
                'LoadState':'loaded','ActiveState':'active','MainPID':'123',
                'ControlGroup':'/omc.slice/omc-ci.slice/'+unit+'.service','InvocationID':'1'*32,
                'Description':'OMC request '+cj.digest(request)}))
            stack.enter_context(patch.object(cj,'systemd_cgroup_empty',return_value=False))
            stack.enter_context(patch.object(cj.time,'monotonic',side_effect=[0,100,101,102]))
            stack.enter_context(patch.object(cj,'captured_process',return_value=nullcontext((client, []))))
            stop=stack.enter_context(patch.object(cj.subprocess,'run',return_value=subprocess.CompletedProcess([],1,b'',b'stop refused')))
            kill=stack.enter_context(patch.object(cj.os,'killpg'))
            result=cj.run(p,request)
            self.assertEqual(stop.call_count,1)
            self.assertEqual(kill.call_args.args[0],client.pid,'Only the systemd-run client was killed in this fixture')
            self.assertTrue(cj.active(p),
                            'Stop returned 1 and only the client exited, yet record is '+result['status']+' and reservation is released')


def routing_catalog():
    c={'schema':'omc-program-catalog/1','authority':'OWNER_LOCAL_CONFIGURATION',
       'nodes':{},'programs':{},'source_refs':['audit:fixture']}
    profiles={}
    for alias in ('mac-operator','macbook'):
        c['nodes'][alias]={'uid':'host:'+alias,'authority':'Dimension Walker','adapter':'cluster-job',
            'ssh':[alias],'python':'/usr/bin/python3','runner':'/runner','config':'/config','state_root':'/state',
            'python_sha256':'a'*64,'runner_sha256':'b'*64,'policy_sha256':'c'*64,
            'reserve_bytes':2*G,'max_job_bytes':2*G,'source_ref':'audit:owner'}
        profiles[alias]={'argv':['/usr/bin/python3','/runner','--task','python'],'cwd':'/state','executable_sha256':'a'*64}
    c['programs']['audit']={'kind':'batch','memory_bytes':128*M,'timeout_seconds':5,'max_output_bytes':1024,
                          'max_disk_bytes':M,'stdin':'workload-data','source_ref':'audit:program','profiles':profiles}
    return launch.validate(c)


def ready(n):
    return {'at':launch.time.time(),'ttl':30,'available_bytes':32*G if n['uid']=='host:mac-operator' else 24*G,
            'owner_room_bytes':2*G,'owner_state':'TEST','reservation':False}


def planner(c,name,memory=None,on=None,prefer='auto'):
    return launch.plan(c,name,memory,on,prefer,probe=ready,pinner=lambda *a:'a'*64)


class RoutingAudit(unittest.TestCase):
    def test_confirmed_prestart_refusal_uses_other_ready_owner(self):
        seen=[]
        def execute(n,*args):
            seen.append(n['uid'])
            if n['uid']=='host:mac-operator':return {'returncode':125,'transport_error':None,'admission_refused':'OWNER_BUSY'}
            return {'returncode':0,'transport_error':None}
        with tempfile.TemporaryDirectory() as folder, patch.object(co,'execute',side_effect=execute):
            c=routing_catalog()
            source=Path(folder)/'input.json';source.write_text(json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}))
            first=launch.run(c,'audit',folder,'same',source,planner=planner)
            self.assertEqual(first['status'],'WAITING')
            self.assertFalse(first['execution_started'])
            second=launch.run(c,'audit',folder,'same',source,planner=planner)
            self.assertEqual(second['status'],'SUCCEEDED','Repeated selections were '+repr(seen))

    def test_explicit_owner_does_not_silently_fallback_after_refusal(self):
        seen=[]
        def execute(n,*args):
            seen.append(n['uid']);return {'returncode':125,'transport_error':None,'admission_refused':'OWNER_BUSY'}
        with tempfile.TemporaryDirectory() as folder,patch.object(co,'execute',side_effect=execute):
            source=Path(folder)/'input.json';source.write_text(json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}))
            for _ in range(2):
                r=launch.run(routing_catalog(),'audit',folder,'fixed',source,on='mac-operator',planner=planner)
                self.assertEqual(r['status'],'WAITING')
            self.assertEqual(seen,['host:mac-operator','host:mac-operator'])

    def test_all_recent_refusals_wait_then_fresh_admission_can_resume(self):
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/'input.json';source.write_text(json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}))
            c=routing_catalog()
            with patch.object(co,'execute',return_value={'returncode':125,'transport_error':None,'admission_refused':'OWNER_BUSY'}) as execute:
                for _ in range(3):self.assertEqual(launch.run(c,'audit',folder,'busy',source,planner=planner)['status'],'WAITING')
                self.assertEqual(execute.call_count,2)
            later=launch.time.time()+31
            with patch.object(launch.time,'time',return_value=later),patch.object(co,'execute',return_value={'returncode':0,'transport_error':None}) as execute:
                self.assertEqual(launch.run(c,'audit',folder,'busy',source,planner=planner)['status'],'SUCCEEDED')
                self.assertEqual(execute.call_count,1)

    def test_preflight_busy_owner_is_skipped(self):
        def probe(n):
            if n['uid']=='host:mac-operator':raise ValueError('OWNER_BUSY')
            return ready(n)
        p=launch.plan(routing_catalog(),'audit',probe=probe,pinner=lambda *a:'a'*64)
        self.assertEqual(p['selected'],'macbook')

    def test_unknown_start_is_not_replayed_on_another_owner(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(co,'execute',side_effect=subprocess.TimeoutExpired('synthetic transport',1)) as execute:
            c=routing_catalog();source=Path(folder)/'input.json';source.write_text(json.dumps({'archive_sha256':'d'*64,'revision':'e'*40}))
            first=launch.run(c,'audit',folder,'unknown',source,planner=planner)
            again=launch.run(c,'audit',folder,'unknown',source,planner=planner)
            self.assertEqual(first['status'],'UNKNOWN');self.assertTrue(again['replayed']);self.assertEqual(execute.call_count,1)

    def test_nan_and_boolean_capacity_are_not_eligible(self):
        for change in ({'at':float('nan')},{'available_bytes':True},{'owner_room_bytes':-1}):
            with self.subTest(change=change):
                p=launch.plan(routing_catalog(),'audit',probe=lambda n:{**ready(n),**change},pinner=lambda *a:'a'*64)
                self.assertEqual(p['status'],'WAITING')


if __name__=='__main__':
    import sys
    if sys.argv[1:]==['--audit-json']:
        result=unittest.TestResult()
        unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__]).run(result)
        report={'status':'OPEN_FINDINGS' if result.expectedFailures else ('PASS' if result.wasSuccessful() else 'FAIL'),
                'checks':result.testsRun,'protected_cases':result.testsRun-len(result.expectedFailures)-len(result.failures)-len(result.errors)-len(result.unexpectedSuccesses),
                'contract_failures':[{'test':test.id(),'trace':trace} for test,trace in result.expectedFailures],
                'unexpected_errors':[{'test':test.id(),'trace':trace} for test,trace in result.errors],
                'unexpected_failures':[{'test':test.id(),'trace':trace} for test,trace in result.failures],
                'needs_marker_review':[test.id() for test in result.unexpectedSuccesses],
                'scope':'OFFLINE_FAULT_INJECTION; no live owner command or large RAM allocation'}
        print(json.dumps(report,indent=2))
        raise SystemExit(1 if result.expectedFailures or not result.wasSuccessful() else 0)
    unittest.main()
