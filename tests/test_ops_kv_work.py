import copy
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import ops_kv_work as flow


class FakeBackend:
    def __init__(self):
        self.units={};self.live=[];self.starts=[];self.lose_ack=False;self.owner_calls=[]
    def show(self,unit):return self.units.get(unit,{'LoadState':'not-found'})
    def launch(self,row,path):
        self.starts.append(row['id'])
        self.units[row['unit']]={'LoadState':'loaded','ActiveState':'active','InvocationID':'invocation',
            'Description':'omc-kv-work:'+row['id']+':'+row['spec_sha256']}
        self.live=[{'id':'b'*32,'label':flow.label(row),'supervisor_state':'LIVE'}]
        if self.lose_ack:raise TimeoutError('lost acknowledgement')
    def jobs(self):return {'leases':[],'waiting':self.live}
    def receipt(self,rid):return None
    def preparation_receipt_id(self,row):return None
    def owner(self,*args):self.owner_calls.append(args);raise AssertionError('unexpected owner effect')


class KVWorkTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.state_root=self.root/'.local/ops/kv-work'
        self.state_root.mkdir(parents=True,mode=0o700);s=self.state_root.stat()
        self.owner=self.root/'owner';self.owner.mkdir()
        self.config={'kv_work':{'enabled':True,'state_root':str(self.state_root),
            'state_identity':[s.st_dev,s.st_ino],'max_requests':16,'wait_seconds':3600,'timeout_seconds':600}}
        self.pins={'implementation':'1'*64}
        for p in (patch.object(flow,'ROOT',self.root),patch.object(flow,'OWNER',self.owner),
                  patch.object(flow,'pins',return_value=self.pins),patch.object(flow,'LOADED',self.pins),
                  patch.object(flow.work,'native_registry',return_value={'identity':'native'}),
                  patch.object(flow.native,'artifact_pin',return_value='f'*64)):
            p.start();self.addCleanup(p.stop)
        flow.work.save(self.state_root,flow.state(self.state_root,initial=True))
        self.corpus={'schema':'test-public-corpus','documents':[],'origins':[]}
        for i in range(4):
            text=f'Paper {i} has a disk memory mechanism. '+('This public example describes memory storage. '*60)
            self.corpus['documents'].append({'uid':f'paper:{i}','source_uri':f'https://example.org/paper-{i}',
                'text':text,'sha256':hashlib.sha256(text.encode()).hexdigest()})

    def request(self,key='review'):
        return flow.submit(self.config,key,corpus=self.corpus)

    def prepared(self,row):
        path=flow.inputs.OWNER/'tests/test_resource_kv.py'
        spec=importlib.util.spec_from_file_location('owner_kv_fixture',path)
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        services={m:json.loads(json.dumps(fixture.profile(m)).replace('a'*32,row['id'])) for m in ('baseline','disk')}
        row.update(state='READY',launch_intent=True,registration={'schema':'omc-kv-registration/1',
            'operation_id':row['id'],'artifact_sha256':'f'*64,'services':services})
        value=flow.state(self.state_root);value['requests'][row['id']]=row;flow.work.save(self.state_root,value)
        (self.owner/'.cache/resource-broker').mkdir(parents=True)
        return fixture

    def owner_job(self,row,mode,fixture,job_id):
        source={'schema':flow.review.INPUT_SCHEMA,'mode':mode,'operation_id':row['id'],'documents':self.corpus['documents']}
        raw=flow.review.encoded(source).decode()
        spec={'template':flow.review.TEMPLATE,'code_sha256':'f'*64,'limits':flow.kv.LIMITS,
              'service':row['registration']['services'][mode],
              'input':{'path':str(self.owner/'.cache/resource-broker/kv-inputs'/(row['id']+'-'+mode+'.json')),
                       'input_inline':raw,'size_bytes':len(raw.encode()),'sha256':hashlib.sha256(raw.encode()).hexdigest()}}
        result=fixture.result(spec);requests=[]
        for question in range(2):
            for case,doc in enumerate(source['documents']):
                response=json.dumps({'summary':'The paper describes disk memory.','quote_id':0})
                requests.append({'case':case,'question':question,'source_uid':doc['uid'],'source_uri':doc['source_uri'],
                    'source_sha256':doc['sha256'],'response':response,'answer':flow.review.answer(response,doc),
                    'prompt_sha256':hashlib.sha256(flow.review.prompt(doc,question).encode()).hexdigest(),
                    'response_sha256':hashlib.sha256(response.encode()).hexdigest(),'prompt_tokens':1600,
                    'completion_tokens':30,'ttft_ms':100 if mode=='baseline' else 50,'duration_ms':500})
        result['receipt']['workload'].update(schema=flow.review.RESULT_SCHEMA,requests=requests,
            review_evidence=flow.review.requests(source,requests))
        return {'job_id':job_id,'idempotency_key':'omc:kv:'+row['id']+':'+mode,'state':'SUCCEEDED',
                'reservation_active':False,'spec':spec,'spec_sha256':flow.ops.digest(spec),'runner':result}

    def test_owner_submission_ack_loss_reuses_key_and_feedback_reaches_next_request(self):
        row=self.request();fixture=self.prepared(row);backend=FakeBackend();jobs={};calls=[]
        def owner(*args):
            self.assertEqual(args[0],'submit');key=args[args.index('--key')+1];mode=key.rsplit(':',1)[1];calls.append(key)
            first=key not in jobs
            jobs.setdefault(key,self.owner_job(row,mode,fixture,'job-'+('b' if mode=='baseline' else 'c')*32))
            if first and mode=='baseline':raise TimeoutError('owner acknowledgement lost')
            return jobs[key]
        backend.owner=owner
        with self.assertRaises(TimeoutError):flow.step(self.config,apply=True,backend=backend)
        self.assertEqual(flow.state(self.state_root)['requests'][row['id']]['state'],'SUBMIT_INTENT')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'NEXT_MODE')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'SUCCEEDED')
        self.assertEqual(len(jobs),2);self.assertEqual(calls[0],calls[1]);self.assertFalse(backend.starts)
        following=self.request('consume-feedback')
        self.assertEqual(following['spec']['selection']['modes'],['disk'])

    def test_model_result_with_live_reservation_never_becomes_completed_work(self):
        row=self.request();fixture=self.prepared(row);backend=FakeBackend()
        job=self.owner_job(row,'baseline',fixture,'job-'+'b'*32);job['reservation_active']=True
        backend.owner=lambda *args:job
        with self.assertRaises(ValueError):flow.step(self.config,apply=True,backend=backend)
        saved=flow.state(self.state_root)['requests'][row['id']]
        self.assertNotEqual(saved['state'],'SUCCEEDED');self.assertNotIn('measurements',saved)

    def test_terminal_work_cleanup_has_its_own_fenced_native_attempt(self):
        row=self.request();self.prepared(row);value=flow.state(self.state_root)
        value['requests'][row['id']]['state']='FAILED';flow.work.save(self.state_root,value)
        backend=FakeBackend();backend.lose_ack=True
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'RETIREMENT_UNKNOWN')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'RETIREMENT_PREPARING')
        current=flow.state(self.state_root)['requests'][row['id']]
        self.assertEqual(current['state'],'FAILED');self.assertEqual(current['retirement']['phase'],'retire')
        self.assertNotEqual(current['unit'],current['retirement']['unit'])
        self.assertEqual(backend.starts,[row['id']])

    def test_failed_cleanup_stays_visible_without_repeated_launch(self):
        row=self.request();self.prepared(row);value=flow.state(self.state_root)
        value['requests'][row['id']].update(state='SUCCEEDED',retirement={'state':'FAILED'})
        flow.work.save(self.state_root,value);backend=FakeBackend()
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'RETIREMENT_FAILED')
        self.assertFalse(backend.starts)

    def test_stable_key_reuses_request_but_never_accepts_changed_source(self):
        a=self.request();b=self.request();self.assertEqual(a['id'],b['id'])
        self.corpus['origins'].append({'different':'source provenance'})
        with self.assertRaises(ValueError):self.request()

    def test_lost_preparation_ack_and_controller_restart_keep_one_native_attempt(self):
        row=self.request();backend=FakeBackend();backend.lose_ack=True
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'UNKNOWN')
        for _ in range(3):
            self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'PREPARING')
        saved=flow.state(self.state_root)['requests'][row['id']]
        self.assertEqual(saved['native_id'],'b'*32);self.assertEqual(saved['invocation_id'],'invocation')
        self.assertEqual(backend.starts,[row['id']]);self.assertFalse(backend.owner_calls)

    def test_disappeared_unit_does_not_authorize_duplicate_or_success(self):
        row=self.request();backend=FakeBackend();flow.step(self.config,apply=True,backend=backend)
        backend.units.clear();backend.live=[]
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'UNKNOWN')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'UNKNOWN')
        self.assertEqual(backend.starts,[row['id']])

    def test_definitive_preallocation_refusal_is_failed_without_resetting_state(self):
        row=self.request();backend=FakeBackend();flow.step(self.config,apply=True,backend=backend)
        backend.live=[];backend.units[row['unit']].update(ActiveState='failed',ExecMainCode='1',ExecMainStatus='125')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'FAILED')
        state=flow.state(self.state_root);saved=state['requests'][row['id']]
        self.assertEqual(saved['failure'],'NATIVE_ADMISSION_REFUSAL')
        self.assertEqual(state['feedback']['families'][row['spec']['family']]['mode'],'baseline')
        self.assertEqual(flow.step(self.config,apply=True,backend=backend)['status'],'IDLE')

    def test_new_source_or_release_requires_new_comparison(self):
        row=self.request();value=flow.state(self.state_root)
        row.update(state='SUCCEEDED',measurements={'baseline':{'repeat_ttft_ms':100,'quote_verified_answers':8},
                                                  'disk':{'repeat_ttft_ms':50,'quote_verified_answers':8}})
        flow.feedback(value,row,100);value['requests'][row['id']]=row;flow.work.save(self.state_root,value)
        next_row=self.request('followup')
        self.assertEqual(next_row['spec']['selection']['modes'],['disk'])
        self.assertEqual(next_row['spec']['selection']['revision'],2)
        changed=dict(self.pins,new_source='2'*64)
        with patch.object(flow,'pins',return_value=changed):
            another=self.request('new-release')
        self.assertEqual(another['spec']['selection']['modes'],['baseline','disk'])

    def test_no_gain_or_reduced_source_evidence_keeps_baseline(self):
        row=self.request()
        for elapsed,quotes in ((99,8),(50,7)):
            v=flow.state(self.state_root);r=copy.deepcopy(row)
            r.update(state='SUCCEEDED',measurements={'baseline':{'repeat_ttft_ms':100,'quote_verified_answers':8},
                                                    'disk':{'repeat_ttft_ms':elapsed,'quote_verified_answers':quotes}})
            flow.feedback(v,r,100)
            self.assertEqual(v['feedback']['families'][row['spec']['family']]['mode'],'baseline')

    def test_regression_cooldown_and_two_observations_are_required(self):
        row=self.request();v=flow.state(self.state_root)
        row.update(state='SUCCEEDED',measurements={'baseline':{'repeat_ttft_ms':100,'quote_verified_answers':8},
                                                  'disk':{'repeat_ttft_ms':50,'quote_verified_answers':8}})
        flow.feedback(v,row,100);row['measurements']={'disk':{'repeat_ttft_ms':120,'quote_verified_answers':8}}
        flow.feedback(v,row,200);f=v['feedback']['families'][row['spec']['family']]
        self.assertEqual(f['strikes'],0)
        flow.feedback(v,row,800);self.assertEqual(v['feedback']['families'][row['spec']['family']]['mode'],'disk')
        flow.feedback(v,row,900);self.assertEqual(v['feedback']['families'][row['spec']['family']]['mode'],'baseline')

    def test_missing_state_and_changed_native_registry_are_not_reinitialized(self):
        self.request();backend=FakeBackend()
        with patch.object(flow.work,'native_registry',return_value={'identity':'replacement'}):
            with self.assertRaises(ValueError):flow.step(self.config,apply=True,backend=backend)
        self.assertFalse(backend.starts)
        (self.state_root/'state.json').unlink()
        with self.assertRaises(ValueError):flow.inspect(self.config)

    def test_observe_only_performs_no_effect(self):
        self.request();backend=FakeBackend()
        self.assertEqual(flow.step(self.config,backend=backend)['status'],'OBSERVE_ONLY')
        self.assertFalse(backend.starts);self.assertFalse(backend.owner_calls)


if __name__=='__main__':unittest.main()
