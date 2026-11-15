import asyncio
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid
from typing import TypedDict

import httpx
from a2a.types import Message, Part, Role, SendMessageRequest, SendMessageConfiguration, GetTaskRequest, CancelTaskRequest, TaskState
from a2a.client.transports.rest import RestTransport
from langgraph.graph import StateGraph,START,END
from scripts import agent_runtime as runtime
from scripts.agent_checkpoint import FileSaver
from scripts.agent_store import read,write,receipt,verify_receipt,digest,locked,admission


class StoreTests(unittest.TestCase):
    def test_receipt_tamper(self):
        x=receipt({'a':1},{'b':2},'omca:agent:observer','task','ctx',time.time())
        verify_receipt(x);x['result']['b']=3
        with self.assertRaises(ValueError):verify_receipt(x)

    def test_lock_excludes_duplicate_writer(self):
        with tempfile.TemporaryDirectory() as d:
            with locked(Path(d)/'lock'):
                with self.assertRaises(ValueError):
                    with locked(Path(d)/'lock'):pass

    def test_remote_urls_rejected(self):
        for url in ['http://example.com:8000','http://user@127.0.0.1:8000','http://127.0.0.1:8000/x','http://127.0.0.1:8000?key=x']:
            with self.assertRaises(ValueError):runtime.local_url(url)

    def test_stale_review_rejected(self):
        x=receipt({}, {'observed_at_epoch':time.time()-100,'output':{},'operation':'inspect'},'omca:agent:observer','a','b',time.time())
        with self.assertRaisesRegex(ValueError,'stale'):runtime.review_input(x)

    def test_unknown_cli_operation_rejected(self):
        with self.assertRaises(ValueError):asyncio.run(runtime.observation({},'memory-reclaim'))

    def test_checkpoint_resume_after_failure(self):
        class State(TypedDict,total=False):a:int;b:int
        calls=[]
        def first(s):calls.append('first');return {'a':1}
        fail=[True]
        def second(s):
            if fail[0]:raise ValueError('simulated downstream outage')
            return {'b':s['a']+1}
        def build(root):
            g=StateGraph(State);g.add_node('first',first);g.add_node('second',second)
            g.add_edge(START,'first');g.add_edge('first','second');g.add_edge('second',END)
            return g.compile(checkpointer=FileSaver(root))
        with tempfile.TemporaryDirectory() as d:
            cfg={'configurable':{'thread_id':'resume-test'}}
            with self.assertRaisesRegex(ValueError,'outage'):build(d).invoke({},cfg)
            fail[0]=False
            self.assertEqual(build(d).invoke(None,cfg),{'a':1,'b':2})
            self.assertEqual(calls,['first'])

    def test_pickle_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError):FileSaver(d).unpack(['pickle','AA=='])

    def test_capacity_refuses_new_work(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'full';p.touch()
            with p.open('r+b') as f:f.truncate(64*1024**2)
            with self.assertRaises(ValueError):admission(d)


class RpcTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        token=self.root/'token';token.write_text('x'*48);token.chmod(0o600)
        self.c={'schema':'omc-agent-config/1','state_dir':str(self.root/'state'),
                'token_file':str(token),'agents':{'observer':'http://127.0.0.1:19210','reviewer':'http://127.0.0.1:19211'},'ops_config':'/unused','model':None}
        self.http=httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.application(self.c,'observer')),
            base_url=self.c['agents']['observer'],headers=runtime.headers(self.c))
        self.rpc=RestTransport(self.http,runtime.card(self.c,'observer'),self.c['agents']['observer'])
        self.input={'schema':'omc-agent-request/1','implementation_digest':digest(runtime.IMPLEMENTATION),
                    'run_id':'rpc-test','request_id':str(uuid.uuid4()),'question':'status',
                    'operation':'inspect','use_model':False,'role':'observer'}

    async def asyncTearDown(self):
        await self.http.aclose();self.temp.cleanup()

    async def send(self,request):return await asyncio.wait_for(self.rpc.send_message(request),10)

    def request(self,immediate=False):
        return SendMessageRequest(message=Message(message_id=self.input['request_id'],context_id='rpc-test',role=Role.ROLE_USER,
            parts=[Part(text=json.dumps(self.input))]),configuration=SendMessageConfiguration(return_immediately=immediate))

    async def test_auth_and_size_bounds(self):
        r=await self.http.post('/message:send',headers={'Authorization':'wrong'},json={});self.assertEqual(r.status_code,401)
        r=await self.http.post('/message:send',content=b'x'*65537);self.assertEqual(r.status_code,413)

    async def test_duplicate_is_cached_and_task_survives_restart(self):
        calls=[]
        async def observed(*args):calls.append(1);return {'observed_at_epoch':time.time(),'output':{},'operation':'inspect'}
        with patch.object(runtime,'observation',observed):
            a=await self.send(self.request());b=await self.send(self.request())
        self.assertEqual(a.task.status.state,TaskState.TASK_STATE_COMPLETED)
        self.assertEqual(calls,[1])
        rec=json.loads(b.task.artifacts[0].parts[0].text);verify_receipt(rec);self.assertTrue(rec['cache_hit'])
        self.assertEqual(rec['response_message_id'],b.task.status.message.message_id)
        self.http._transport=httpx.ASGITransport(app=runtime.application(self.c,'observer'))
        persisted=await self.rpc.get_task(GetTaskRequest(id=a.task.id))
        self.assertEqual(persisted.id,a.task.id);self.assertEqual(persisted.status.state,TaskState.TASK_STATE_COMPLETED)
        self.input['question']='different'
        with self.assertRaises(Exception):await self.send(self.request())

    async def test_cancel_active_task(self):
        entered=asyncio.Event()
        async def slow(*args):entered.set();await asyncio.Event().wait()
        with patch.object(runtime,'observation',slow):
            a=await self.send(self.request(True))
            await asyncio.wait_for(entered.wait(),3)
            canceled=await self.rpc.cancel_task(CancelTaskRequest(id=a.task.id))
        self.assertEqual(canceled.status.state,TaskState.TASK_STATE_CANCELED)
        self.assertEqual(read(self.root/'state/observer/effects'/(self.input['request_id']+'.json'))['state'],'CANCELED')

    async def test_implementation_drift_refused(self):
        self.input['implementation_digest']='0'*64
        with self.assertRaises(Exception):await self.send(self.request())


if __name__=='__main__':unittest.main()
