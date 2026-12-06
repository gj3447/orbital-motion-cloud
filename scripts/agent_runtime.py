"""Bounded A2A agents and a resumable LangGraph workflow for OMC observations."""
import argparse
import asyncio
import hashlib
import hmac
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import time
from typing import TypedDict
from urllib.parse import urlsplit
import uuid

import httpx
from google.protobuf.json_format import MessageToDict, ParseDict
from a2a.types import (AgentCard, AgentCapabilities, AgentInterface, AgentSkill,
    Artifact, Message, Part, Role, Task, TaskState, TaskStatus, GetTaskRequest,
    CancelTaskRequest, SendMessageRequest, SendMessageConfiguration,
    ListTasksResponse, SecurityScheme, HTTPAuthSecurityScheme, SecurityRequirement, StringList,
    TaskStatusUpdateEvent, TaskArtifactUpdateEvent)
from a2a.server.agent_execution import AgentExecutor
from a2a.server.tasks import TaskStore
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes.rest_routes import create_rest_routes
from a2a.server.routes.agent_card_routes import create_agent_card_routes
from a2a.client.transports.rest import RestTransport
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, VERSION_HEADER
from langgraph.graph import StateGraph, START, END
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from .agent_store import (admission, canonical, digest, identifier, locked, read,
                          receipt, require, verify_receipt, write)
from .resource_judgment import verdict
from .agent_checkpoint import FileSaver

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = ROOT / '.local/agents/config.json'
IMPLEMENTATION = {name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in
    ['scripts/agent_runtime.py','scripts/agent_store.py','scripts/agent_checkpoint.py',
     'scripts/resource_judgment.py','programs/resource-verdicts.json',
     'scripts/ops.py','scripts/ops_catalog.py','cli.py','deploy/agent-requirements.lock']}
OPS = {'inspect': ['inspect'], 'catalog': ['catalog'],
       'memory-status': ['memory', 'status'], 'query-up': ['query']}


def local_url(url):
    p = urlsplit(url)
    require(p.scheme == 'http' and p.hostname == '127.0.0.1' and p.port is not None
            and p.path in ('', '/') and not p.query and not p.fragment and not p.username,
            'Only explicit gateway loopback HTTP endpoints are supported')
    return url.rstrip('/')


def config(path=DEFAULT_CONFIG):
    c = read(path)
    require(c['schema'] == 'omc-agent-config/1', 'Agent config schema')
    for role in ['observer', 'reviewer']: local_url(c['agents'][role])
    require(c['agents']['observer'] != c['agents']['reviewer'], 'Agent endpoints must differ')
    require(Path(c['state_dir']).is_absolute() and Path(c['ops_config']).is_absolute(), 'Absolute state/config paths required')
    p = Path(c['token_file'])
    require(p.is_file() and not p.is_symlink() and p.stat().st_mode & 0o077 == 0, 'Private token file required')
    require(len(p.read_text().strip()) >= 32, 'Token too short')
    if c.get('model'):
        local_url(c['model']['url'])
        require(isinstance(c['model']['root'], str) and c['model']['root'], 'Registered model root required')
    return c


def headers(c):
    return {'Authorization': 'Bearer ' + Path(c['token_file']).read_text().strip(),
            VERSION_HEADER: PROTOCOL_VERSION_CURRENT}


def card(c, role):
    return AgentCard(name='omca:agent:' + role, description='OMC bounded ' + role + '; read-only gateway operations',
        supported_interfaces=[AgentInterface(url=c['agents'][role], protocol_binding='HTTP+JSON', protocol_version=PROTOCOL_VERSION_CURRENT)],
        version='1.0.0', capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=['text/plain'], default_output_modes=['text/plain'],
        skills=[AgentSkill(id='omc-' + role, name=role, description='Structured OMC ' + role, tags=['omc','read-only'])],
        security_schemes={'gateway': SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(scheme='bearer'))},
        security_requirements=[SecurityRequirement(schemes={'gateway': StringList()})])


class FileTaskStore(TaskStore):
    def __init__(self, root): self.root = Path(root)
    async def save(self, task, context):
        write(self.root / (identifier(task.id) + '.json'), MessageToDict(task))
    async def get(self, task_id, context):
        p = self.root / (identifier(task_id) + '.json')
        return ParseDict(read(p), Task()) if p.exists() else None
    async def delete(self, task_id, context):
        (self.root / (identifier(task_id) + '.json')).unlink(missing_ok=True)
    async def list(self, params, context):
        # Explicitly bounded, no pretending to implement an unsupported pagination contract.
        from a2a.types import UnsupportedOperationError
        raise UnsupportedOperationError('Use GetTask with the task ID returned by the CLI')


async def observation(c, operation):
    require(operation in OPS, 'Unregistered OMC operation')
    args = [str(ROOT/'cli.py'), 'ops', *OPS[operation]]
    if operation in ('inspect', 'query-up'): args += ['--config', c['ops_config']]
    if operation == 'query-up': args += ['up']
    proc = await asyncio.create_subprocess_exec('/usr/bin/python3', *args,
        cwd=ROOT, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        limit=128 * 1024)
    async def collect():
        async def bounded(stream):
            raw = await stream.read(128 * 1024 + 1)
            require(len(raw) <= 128 * 1024, 'CLI output bound exceeded')
            return raw
        out, err = await asyncio.gather(bounded(proc.stdout), bounded(proc.stderr))
        await proc.wait()
        require(proc.returncode == 0, 'OMC read-only CLI failed: ' + err.decode(errors='replace')[:400])
        return out
    try: out = await asyncio.wait_for(collect(), 25)
    finally:
        if proc.returncode is None:
            proc.kill(); await proc.wait()
    return {'operation': operation, 'argv': ['python3', *args], 'exit_code': proc.returncode,
            'observed_at_epoch': time.time(), 'stdout_sha256': hashlib.sha256(out).hexdigest(),
            'output': json.loads(out)}


def review_input(observed):
    verify_receipt(observed)
    observer = observed['agent'] == 'omca:agent:observer'
    decision = verdict('agents', {'observer': observer,
                                  'fresh': observer and 0 <= time.time() - observed['result']['observed_at_epoch'] <= 90})
    require(decision != 'WRONG_SOURCE', 'Review needs observer evidence')
    require(decision == 'REVIEW', 'Observation is stale or from the future; start a new run')
    data = observed['result']['output']
    if isinstance(data,list): data={'prometheus_results':data}
    require(isinstance(data,dict),'Expected structured CLI output')
    # Keep source code, file paths, credentials and full catalogs out of model requests.
    return {'operation': observed['result']['operation'], 'observation_sha256': observed['sha256'],
            'observed_at_epoch': observed['result']['observed_at_epoch'],
            'endpoint_health': data.get('endpoints', {}),
            'memory': data.get('memory', data).get('observation', {}).get('memory', {}),
            'prometheus_results':data.get('prometheus_results',[])[:32],
            'tool_count': len(data.get('tools', [])), 'effect_scope': 'READ_ONLY_PROPOSAL',
            'limits':['Only registered endpoints and the collector namespace were observed.',
                      'Owner allocation authority, whole-fleet health and long-term stability are unknown.']}


async def review(c, request):
    evidence = review_input(request['observation'])
    if not request.get('use_model'):
        unhealthy = [k for k,v in evidence['endpoint_health'].items() if v.get('status') != 'HEALTHY']
        return {'mode': 'DETERMINISTIC_REVIEW', 'based_on': evidence['observation_sha256'],
                'summary': 'Unhealthy endpoints: ' + ', '.join(unhealthy) if unhealthy else 'No unhealthy endpoint reported in this observation.',
                'effect_scope': 'PROPOSAL_ONLY', 'model': None}
    require(c.get('model'), 'No model registered; configure an existing serving endpoint')
    m = c['model']
    async with httpx.AsyncClient(timeout=45, trust_env=False, follow_redirects=False) as client:
        identity = await client.get(m['url'] + '/v1/models'); identity.raise_for_status()
        require(any(v.get('root') == m['root'] and v.get('id') == m['id'] for v in identity.json()['data']), 'Model identity drift')
        prompt = {'question': request['question'], 'evidence': evidence}
        response = await client.post(m['url'] + '/v1/chat/completions', json={
            'model': m['id'], 'temperature': 0, 'max_tokens': 384,
            'chat_template_kwargs': {'enable_thinking': False},
            'messages': [{'role':'system','content':'You review OMC observations. Give a concise Korean assessment using only supplied evidence. Explicitly state its limits. Healthy endpoints do not prove memory safety, whole-fleet health or that further checks are unnecessary. Owner allocation and long-term stability remain unknown. Suggest checks, but never claim actions were executed. You cannot execute tools or grant resources.'},
                         {'role':'user','content':canonical(prompt).decode()}]})
        response.raise_for_status()
        require(len(response.content) <= 65536, 'Model response too large')
        result = response.json()
        content = result['choices'][0]['message'].get('content')
        require(isinstance(content, str) and content.strip(), 'Model returned no visible assessment')
        return {'mode':'MODEL_REVIEW','based_on':evidence['observation_sha256'], 'summary':content,
                'model_output_status':'UNVERIFIED_PROPOSAL','evidence_limits':evidence['limits'],
                'effect_scope':'PROPOSAL_ONLY','model':{'id':m['id'],'root':m['root'],
                'usage':result.get('usage'), 'finish_reason':result['choices'][0].get('finish_reason')}}


class Executor(AgentExecutor):
    def __init__(self, c, role):
        self.c, self.role = c, role
        self.root = Path(c['state_dir']) / role

    async def execute(self, context, event_queue):
        request = json.loads(context.get_user_input())
        require(request.get('schema') == 'omc-agent-request/1', 'Request schema')
        require(request.get('implementation_digest') == digest(IMPLEMENTATION), 'Agent implementation drift; restart/replan')
        identifier(request['run_id']); identifier(request['request_id'])
        require(isinstance(request.get('question'), str) and len(request['question']) <= 4096, 'Question bound')
        require(request.get('role') == self.role, 'Wrong agent role')
        require(request.get('use_model') in (False, True), 'Explicit model mode required')
        require(context.message.message_id == request['request_id'], 'Message identity mismatch')
        root = self.root / 'effects'
        path = root / (request['request_id'] + '.json')
        with locked(root / (request['request_id'] + '.lock')):
            admission(Path(self.c['state_dir']))
            prior = read(path) if path.exists() else None
            if prior:
                require(prior['request_digest'] == digest(request), 'Message ID reused for different input')
                require(prior['state'] not in ('CANCELED',), 'Canceled request needs a new run ID')
            task = Task(id=context.task_id, context_id=context.context_id,
                        status=TaskStatus(state=TaskState.TASK_STATE_WORKING), history=[context.message])
            await event_queue.enqueue_event(task)
            started = time.time()
            cached = prior is not None and prior['state'] == 'COMPLETE'
            try:
                if cached:
                    result = prior['result']
                else:
                    write(path, {'state':'STARTED','request_digest':digest(request),'started_at_epoch':started})
                    result = await asyncio.wait_for(observation(self.c, request['operation']) if self.role == 'observer'
                                                    else review(self.c, request), 55)
                    write(path, {'state':'COMPLETE','request_digest':digest(request),'result':result,
                                 'started_at_epoch':started,'completed_at_epoch':time.time()})
                record = receipt(request, result, 'omca:agent:' + self.role, context.task_id, context.context_id, started)
                record['cache_hit'] = cached
                record['response_message_id'] = str(uuid.uuid4())
                record['sha256'] = digest({k:v for k,v in record.items() if k != 'sha256'})
                write(self.root/'receipts'/(identifier(context.task_id)+'.json'), record)
                response = Message(message_id=record['response_message_id'], context_id=context.context_id,
                    task_id=context.task_id, role=Role.ROLE_AGENT, parts=[Part(text=canonical(record).decode())])
                await event_queue.enqueue_event(TaskArtifactUpdateEvent(task_id=context.task_id, context_id=context.context_id,
                    artifact=Artifact(artifact_id='receipt', name='OMC observation receipt', parts=response.parts),last_chunk=True))
                await event_queue.enqueue_event(TaskStatusUpdateEvent(task_id=context.task_id, context_id=context.context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_COMPLETED,message=response)))
            except asyncio.CancelledError:
                write(path, {'state':'CANCELED','request_digest':digest(request)})
                raise

    async def cancel(self, context, event_queue):
        await event_queue.enqueue_event(TaskStatusUpdateEvent(task_id=context.task_id, context_id=context.context_id,
            status=TaskStatus(state=TaskState.TASK_STATE_CANCELED)))


class Guard:
    def __init__(self, app, token): self.app, self.token = app, token
    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http': return await self.app(scope, receive, send)
        public = scope['path'] in ('/health', '/.well-known/agent-card.json')
        hs = dict(scope['headers'])
        if not public and not hmac.compare_digest(hs.get(b'authorization', b''), ('Bearer '+self.token).encode()):
            return await JSONResponse({'error':'unauthorized'},status_code=401)(scope,receive,send)
        if ':stream' in scope['path'] or ':subscribe' in scope['path'] or 'pushNotification' in scope['path']:
            return await JSONResponse({'error':'unsupported capability'},status_code=405)(scope,receive,send)
        body = bytearray()
        while True:
            msg = await receive()
            if msg['type'] == 'http.disconnect': return
            body.extend(msg.get('body',b''))
            if len(body) > 65536:
                return await JSONResponse({'error':'request too large'},status_code=413)(scope,receive,send)
            if not msg.get('more_body'): break
        delivered = False
        async def again():
            nonlocal delivered
            if not delivered:
                delivered = True; return {'type':'http.request','body':bytes(body),'more_body':False}
            return await receive()
        await self.app(scope, again, send)


def application(c, role):
    agent_card = card(c, role)
    handler = DefaultRequestHandler(Executor(c,role), FileTaskStore(Path(c['state_dir'])/role/'tasks'), agent_card)
    async def health(request): return JSONResponse({'status':'ok','agent':agent_card.name,'effect_scope':'READ_ONLY'})
    app = Starlette(routes=[Route('/health', health), *create_agent_card_routes(agent_card), *create_rest_routes(handler)])
    return Guard(app, Path(c['token_file']).read_text().strip())


async def transport(c, role, action, request):
    async with httpx.AsyncClient(headers=headers(c), timeout=65, trust_env=False, follow_redirects=False) as client:
        url = c['agents'][role]
        response = await client.get(url+'/.well-known/agent-card.json'); response.raise_for_status()
        agent_card = ParseDict(response.json(), AgentCard())
        require(agent_card.name == 'omca:agent:'+role and any(i.url == url and i.protocol_binding == 'HTTP+JSON' for i in agent_card.supported_interfaces), 'Agent Card identity drift')
        t = RestTransport(client,agent_card,url)
        if action == 'get': return MessageToDict(await t.get_task(GetTaskRequest(id=identifier(request))))
        if action == 'cancel': return MessageToDict(await t.cancel_task(CancelTaskRequest(id=identifier(request))))
        message = Message(message_id=request['request_id'], context_id=request['run_id'], role=Role.ROLE_USER,
                          parts=[Part(text=canonical(request).decode())])
        response = await t.send_message(SendMessageRequest(message=message,
            configuration=SendMessageConfiguration(return_immediately=False, history_length=2)))
        task = response.task
        require(task.status.state == TaskState.TASK_STATE_COMPLETED, 'Agent task did not complete: '+TaskState.Name(task.status.state))
        require(task.artifacts and task.artifacts[0].parts, 'Agent returned no receipt')
        record = verify_receipt(json.loads(task.artifacts[0].parts[0].text))
        require(record['request_digest'] == digest(request) and record['task_id'] == task.id and record['context_id'] == request['run_id'], 'Agent response identity mismatch')
        require(task.status.message.message_id == record['response_message_id'] and
                task.status.message.task_id == task.id and task.status.message.context_id == task.context_id,
                'A2A response message identity mismatch')
        return record


class FlowState(TypedDict, total=False):
    run_id: str
    question: str
    operation: str
    use_model: bool
    observation: dict
    review: dict


def workflow(c, saver, interrupt_after=None):
    def request(state, role):
        r = {'schema':'omc-agent-request/1','run_id':state['run_id'],'role':role,
             'implementation_digest':digest(IMPLEMENTATION),
             'request_id':str(uuid.uuid5(uuid.NAMESPACE_URL, 'omca:'+state['run_id']+':'+role)),
             'question':state['question'],'operation':state['operation'],'use_model':state['use_model']}
        if role == 'reviewer': r['observation'] = state['observation']
        return asyncio.run(transport(c,role,'send',r))
    graph = StateGraph(FlowState)
    graph.add_node('observe', lambda state: {'observation': request(state,'observer')})
    graph.add_node('review', lambda state: {'review': request(state,'reviewer')})
    graph.add_edge(START,'observe'); graph.add_edge('observe','review'); graph.add_edge('review',END)
    return graph.compile(checkpointer=saver, interrupt_after=interrupt_after or [])


def run(c, run_id, question, operation, use_model, resume=False, pause_after_observe=False):
    identifier(run_id)
    root = Path(c['state_dir'])
    with locked(root/'runs'/(run_id+'.lock')):
        admission(root)
        path = root/'runs'/(run_id+'.json')
        settings = {'run_id':run_id,'question':question,'operation':operation,'use_model':use_model}
        old = read(path) if path.exists() else None
        require(old is None or resume, 'Run already exists; use --resume or a new ID')
        require(not resume or old is not None, 'Cannot resume an unknown run')
        if old:
            require(old['config_digest'] == digest(c) and old['input'] == settings, 'Run input or registered config changed')
            require(old['implementation'] == IMPLEMENTATION, 'Implementation changed; use a new run')
            if old['state'] == 'COMPLETE': return old
        else:
            require(len(list((root/'runs').glob('*.json'))) < 128, 'Run capacity reached')
        saver = FileSaver(root/'checkpoints')
        flow = workflow(c,saver,['observe'] if pause_after_observe else None)
        run_config = {'configurable':{'thread_id':run_id},'recursion_limit':8}
        value = {'schema':'omc-agent-run/1','input':settings,'config_digest':digest(c),
                 'implementation':IMPLEMENTATION,
                 'created_at_epoch':old['created_at_epoch'] if old else time.time(),
                 'state':'RUNNING','effect_scope':'READ_ONLY','authority':'LOCAL_OBSERVATION'}
        write(path,value)
        try:
            result = flow.invoke(None if saver.get_tuple(run_config) else settings,run_config)
            value.update({'state':'PAUSED' if flow.get_state(run_config).next else 'COMPLETE',
                          'result':result,'updated_at_epoch':time.time()})
        except Exception as e:
            value.update({'state':'FAILED','error':type(e).__name__+': '+str(e)[:500],
                          'updated_at_epoch':time.time()})
            write(path,value); raise
        write(path,value)
        return value


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',default=str(DEFAULT_CONFIG))
    sub=p.add_subparsers(dest='command',required=True)
    sub.add_parser('inspect')
    server=sub.add_parser('serve');server.add_argument('--role',choices=['observer','reviewer'],required=True)
    r=sub.add_parser('run');r.add_argument('--run-id',default=None);r.add_argument('--question',required=True)
    r.add_argument('--operation',choices=list(OPS),default='inspect');r.add_argument('--use-model',action='store_true')
    r.add_argument('--resume',action='store_true');r.add_argument('--pause-after-observe',action='store_true')
    show=sub.add_parser('show');show.add_argument('id')
    for name in ['task','cancel']:
        s=sub.add_parser(name);s.add_argument('role',choices=['observer','reviewer']);s.add_argument('id')
    a=p.parse_args(argv)
    try:
        c=config(a.config)
        if a.command=='serve':
            import uvicorn
            uvicorn.run(application(c,a.role),host='127.0.0.1',port=urlsplit(c['agents'][a.role]).port,
                        log_level='warning',access_log=False,limit_concurrency=8,timeout_graceful_shutdown=5)
            return 0
        if a.command=='run':
            require(0<len(a.question)<=4096,'Question must be 1..4096 characters')
            value=run(c,a.run_id or str(uuid.uuid4()),a.question,a.operation,a.use_model,a.resume,a.pause_after_observe)
        elif a.command=='show': value=read(Path(c['state_dir'])/'runs'/(identifier(a.id)+'.json'))
        elif a.command in ('task','cancel'): value=asyncio.run(transport(c,a.role,'get' if a.command=='task' else 'cancel',a.id))
        else:
            value={'schema':'omc-agent-health/1','agents':{}}
            for role,url in c['agents'].items():
                try:
                    response=httpx.get(url+'/health',timeout=5,trust_env=False);response.raise_for_status()
                    value['agents'][role]=response.json()
                except Exception as e:value['agents'][role]={'status':'UNAVAILABLE','reason':type(e).__name__}
            value['versions']={n:importlib.metadata.version(n) for n in ['a2a-sdk','langgraph']}
        print(json.dumps(value,ensure_ascii=False,indent=2))
        return 0
    except Exception as e:
        print(json.dumps({'status':'REJECTED','reason':type(e).__name__+': '+str(e)[:1000]},ensure_ascii=False))
        return 2


if __name__=='__main__': raise SystemExit(main())
