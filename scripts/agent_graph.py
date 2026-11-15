"""Build an immutable operational graph snapshot; SDKs and live writes are unnecessary."""
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from .agent_store import canonical,digest,identifier,read,require,verify_receipt
from .ops import discover

ROOT=Path(__file__).resolve().parents[1]


def build(run_id=None,config_path=None):
    contract=read(ROOT/'graph/agent-runtime-contract.json')
    now=datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
    nodes=[];relations=[]
    def node(uid,kind,label,data,authority='SECONDARY_AI',sources=None):
        n={'uid':uid,'type':kind,'label':label,'authority':authority,'data':data,'sources':sources or []}
        nodes.append(n);return uid
    def source(path,uid):
        raw=Path(path).read_bytes()
        return node(uid,'SOURCE',Path(path).name,{'path':str(Path(path).relative_to(ROOT)),
            'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),'content_base64':base64.b64encode(raw).decode()},'LOCAL_SOURCE_BYTES')
    catalog_source=source(ROOT/'scripts/ops_catalog.py','omca:source:ops-catalog') if not run_id else None
    contract_source=source(ROOT/'graph/agent-runtime-contract.json','omca:source:contract')
    lock_source=source(ROOT/'deploy/agent-requirements.lock','omca:source:dependency-lock')
    installs={uid:source(ROOT/p,uid) for p,uid in [('.local/ops/install.json','omca:source:ops-install'),('.local/agents/install.json','omca:source:agent-install')] if (ROOT/p).exists() and (not run_id or uid=='omca:source:agent-install')}
    ops_sources=[installs['omca:source:ops-install']] if 'omca:source:ops-install' in installs else [catalog_source]
    for item in ([] if run_id else discover()['tools']):
        data={k:item[k] for k in ['id','repository','purpose','docs']}
        node('omca:tool:'+item['id'],'TOOL',item['id'],data,sources=[catalog_source])
        obs=node('omca:acquisition:'+item['id'],'OBSERVATION',item['id']+' acquisition',
            {**{k:item[k] for k in ['acquisition','version','source_kind','runtime_profile']},
             'observed_at':now,'service_readiness':'NOT_PROBED'},'LOCAL_OBSERVATION',ops_sources)
        relations.append({'uid':'omca:edge:acquisition:'+item['id'],'type':'OBSERVES_TOOL','from_uid':obs,
                          'to_uid':'omca:tool:'+item['id'],'authority':'LOCAL_OBSERVATION','sources':ops_sources})
    for name in ['a2a','langgraph','omc-cli','model-review']:
        evidence=[installs['omca:source:agent-install']] if name in ('a2a','langgraph') and 'omca:source:agent-install' in installs else [lock_source]
        node('omca:tool:'+name,'TOOL',name,{'effect_scope':'READ_ONLY','adapter':name},sources=[lock_source])
        obs=node('omca:acquisition:'+name,'OBSERVATION',name+' acquisition',{
             'observed_at':now,'service_readiness':'NOT_PROBED',
             'acquisition':('SDK_READY' if (ROOT/'.local/agents/install.json').exists() else 'NOT_INSTALLED') if name in ('a2a','langgraph') else 'LOCAL_ADAPTER',
             'version':read(ROOT/'.local/agents/install.json').get('versions',{}).get('a2a-sdk' if name=='a2a' else name) if (ROOT/'.local/agents/install.json').exists() else None},
             'LOCAL_OBSERVATION',evidence)
        relations.append({'uid':'omca:edge:acquisition:'+name,'type':'OBSERVES_TOOL','from_uid':obs,
                          'to_uid':'omca:tool:'+name,'authority':'LOCAL_OBSERVATION','sources':evidence})
    for role in ['coordinator','observer','reviewer']:
        node('omca:agent:'+role,'AGENT',role,{'role':role,'scope':'GATEWAY_APPLICATION_ROLE_NOT_PERSONA','effect_scope':'READ_ONLY'},sources=[contract_source])
    def edge(kind,src,dst):
        relations.append({'uid':'omca:edge:'+digest([kind,src,dst])[:24],'type':kind,'from_uid':src,'to_uid':dst,
                          'authority':'LOCAL_OBSERVATION','sources':[run_source]})
    if run_id:
        identifier(run_id)
        c=read(config_path or ROOT/'.local/agents/config.json')
        path=Path(c['state_dir'])/'runs'/(run_id+'.json')
        run=read(path)
        require(run['schema']=='omc-agent-run/1' and run['state']=='COMPLETE','Export requires a completed run')
        # Code pins refer to the actual implementation consumed by this run, not today's replacement.
        for name,expected in run['implementation'].items():
            require(hashlib.sha256((ROOT/name).read_bytes()).hexdigest()==expected,'Run implementation bytes unavailable: '+name)
        raw=canonical(run)
        run_source=node('omca:source:run:'+run_id,'SOURCE','Immutable run snapshot',{
            'path':'run:'+run_id,'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw),
            'content_base64':base64.b64encode(raw).decode()},'LOCAL_SOURCE_BYTES')
        run_uid=node('omca:run:'+run_id,'RUN',run_id,{'state':'COMPLETE','effect_scope':'READ_ONLY',
            'created_at_epoch':run['created_at_epoch'],'updated_at_epoch':run['updated_at_epoch'],
            'implementation':run['implementation'],'config_digest':run['config_digest']},'LOCAL_OBSERVATION',[run_source])
        result_uids=[]
        for role,field in [('observer','observation'),('reviewer','review')]:
            rec=verify_receipt(run['result'][field])
            require(rec['request']['run_id']==run_id and rec['agent']=='omca:agent:'+role,'Receipt/run mismatch')
            require(rec['request']['implementation_digest']==digest(run['implementation']),'Receipt implementation mismatch')
            inv=node('omca:invoke:'+rec['request']['request_id'],'INVOCATION',role+' invocation',{
                'task_id':rec['task_id'],'request_digest':rec['request_digest'],'cache_hit':rec.get('cache_hit',False),
                'started_at_epoch':rec['started_at_epoch'],'finished_at_epoch':rec['finished_at_epoch']},'LOCAL_OBSERVATION',[run_source])
            result=node('omca:result:'+rec['request']['request_id'],'RESULT',role+' result',{
                'sha256':digest(rec['result']),'payload':rec['result'], 'receipt_sha256':rec['sha256'],
                'semantic_correctness':'NOT_INDEPENDENTLY_EVALUATED'},'LOCAL_OBSERVATION',[run_source])
            result_uids.append(result)
            agent='omca:agent:'+role
            outgoing=node('omca:message:'+rec['request']['request_id'],'MESSAGE',role+' request',{
                'direction':'REQUEST','task_id':rec['task_id'],'context_id':rec['context_id'],
                'message_id':rec['request']['request_id'],'sha256':rec['request_digest'],
                'transport':'A2A_HTTP_JSON'},'LOCAL_OBSERVATION',[run_source])
            incoming=node('omca:message:'+rec['response_message_id'],'MESSAGE',role+' receipt',{
                'direction':'RESPONSE','task_id':rec['task_id'],'context_id':rec['context_id'],
                'message_id':rec['response_message_id'],'sha256':rec['sha256'],'transport':'A2A_HTTP_JSON'},'LOCAL_OBSERVATION',[run_source])
            edge('USES_TOOL',inv,'omca:tool:omc-cli' if role=='observer' else 'omca:tool:model-review')
            edge('PERFORMED_BY',inv,agent);edge('PRODUCED',inv,result);edge('RESULT_IN_RUN',result,run_uid)
            for message,sender,recipient in [(outgoing,'omca:agent:coordinator',agent),(incoming,agent,'omca:agent:coordinator')]:
                edge('SENT_BY',message,sender);edge('SENT_TO',message,recipient);edge('IN_RUN',message,run_uid)
            edge('REPLIES_TO',incoming,outgoing);edge('CARRIES',incoming,result)
        require(run['result']['review']['result']['based_on']==run['result']['observation']['sha256'],'Review provenance mismatch')
        edge('BASED_ON',result_uids[1],result_uids[0])
    return {'schema':'omc-agent-graph/1','scope':'LOCAL_OPERATIONAL_EVIDENCE','authority':'SECONDARY_AI',
            'recordedAt':now,'contract':contract,'nodes':nodes,'relations':relations}


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--run');p.add_argument('--config')
    a=p.parse_args();print(json.dumps(build(a.run,a.config),ensure_ascii=False))
