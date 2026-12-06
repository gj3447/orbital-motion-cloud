"""Join existing owner inventories, live observations and executable profiles.

Discovery reads known owner routes; it never enrolls a worker or invents access.
The one latest snapshot is consumed by `omc nodes status` and `graph`.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import time

from . import program_launch as launch
from . import metahumo_native
from . import windows_owner

DEFAULT_STATE = Path.home()/'.local/state/omc/nodes.json'
# Explicit source bindings, independently preserved as owner-qualified IDs.
# ontable's own inventory calls it table Jetson, matching the native host record.
COMPANY_BINDINGS = {'delltower':'host:delltower-precision-7960', 'dtd':'host:dtd',
                    'airo':'host:airo', 'ontable':'host:jetson-table'}


def owner_module():
    root=metahumo_native.OWNER
    if str(root/'scripts') not in sys.path: sys.path.insert(0,str(root/'scripts'))
    spec=importlib.util.spec_from_file_location('omc_existing_fleet_owner',root/'scripts/fleet.py')
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def company_read():
    result=subprocess.run([*launch.SSH,'delltower','~/.local/bin/ailab-compute pc --json list'],
                          input=b'',capture_output=True,timeout=20)
    launch.require(result.returncode==0 and len(result.stdout)<=1024**2,'AILAB observation unavailable')
    data=json.loads(result.stdout)
    launch.require(data.get('schema')=='ailab/compute-resources@1' and len(data['hosts'])<=64,'AILAB schema/size')
    launch.require(len({h['id'] for h in data['hosts']})==len(data['hosts']),'Duplicate AILAB IDs')
    return data


def broker_tasks():
    """Existing template registration, explicitly separate from live admission."""
    p=launch.load(metahumo_native.OWNER/'graph/resource-policy.json')
    names=list(p['templates'])
    launch.require(len(names)<=256 and len(names)==len(set(names)) and
                   all(isinstance(name,str) and name for name in names),'Invalid owner template registrations')
    bindings={}
    # Compatibility adapter for the existing owner's v1 remote sections.
    # New registrations use template_bindings or a remote section's templates.
    mapping={'remote_gpu':['gpu-buffer-audit/v1'],'remote_omc_proposal':['omc-placement-proposal/v1'],
             'remote_corpus_audit':['dgx-research-corpus-audit/v1'],'remote_dell_gpu':['dell-gpu-buffer-audit/v1'],
             'remote_kv_audit':['omc-kv-cache-audit/v1','omc-kv-document-review/v1']}
    def bind(name,host):
        launch.require(name in names and isinstance(host,str) and host.startswith(('host:','ailab:host:')),
                       'Invalid declared template/host binding')
        launch.require(name not in bindings or bindings[name]==host,'Conflicting template host binding')
        bindings[name]=host
    for key,legacy_names in mapping.items():
        if key in p:
            for name in legacy_names:
                if name in names:bind(name,p[key]['host_uid'])
    explicit=p.get('template_bindings',{})
    launch.require(isinstance(explicit,dict),'Template bindings must be an object')
    for name,host in explicit.items():bind(name,host)
    for key,entry in p.items():
        if key.startswith('remote_') and isinstance(entry,dict) and 'host_uid' in entry:
            declared=entry.get('templates')
            if declared is not None:
                launch.require(isinstance(declared,list),'Remote templates must be a list')
                for name in declared:bind(name,entry['host_uid'])
            elif key not in mapping:
                launch.require(any(host==entry['host_uid'] for host in explicit.values()),
                               'Remote capability needs explicit template bindings: '+key)
    tasks={p['host_uid']:[]}
    for name in names:tasks.setdefault(bindings.get(name,p['host_uid']),[]).append(name)
    return tasks


def discover(c, hosts, company, *, conflicts=None):
    """Only additive bindings. A UID/alias disagreement is an error, not a merge."""
    derived=copy.deepcopy(c); by_uid={n['uid']:name for name,n in c['nodes'].items()}; added=[]; pending={}
    def add(uid,name,authority,source,route=None):
        if uid in by_uid:
            existing=derived['nodes'][by_uid[uid]]
            if existing['authority']!=authority:
                launch.require(conflicts is not None,'Discovery authority conflict: '+uid)
                conflicts.append({'source':'DISCOVERY','host_uid':uid,'error':'AUTHORITY_CONFLICT',
                    'catalog_authority':existing['authority'],'observed_authority':authority,'source_ref':source})
                return
            if route and existing['adapter']=='connect-only' and not existing.get('ssh') and existing['source_ref']==source:
                pending[by_uid[uid]]=route
            return
        launch.token(name); launch.require(name not in derived['nodes'],'Discovery alias collision: '+name)
        node={'uid':uid,'authority':authority,'adapter':'connect-only','source_ref':source}
        if route:pending[name]=route
        derived['nodes'][name]=node; by_uid[uid]=name; added.append(name)
    seen=set()
    for h in hosts:
        uid=h['uid']; launch.require(uid not in seen,'Duplicate source UID'); seen.add(uid)
        if not uid.startswith('host:'): continue
        route=h.get('cli_probe') or ({'kind':'ssh','alias':h['probe']} if h.get('probe') not in (None,'local') else None)
        add(uid,uid.split(':',1)[1],'METAHUMO' if h['scope']=='company' else 'Dimension Walker',
            str(metahumo_native.OWNER/'graph/hosts.json')+'#'+uid,route)
    for h in company.get('hosts',[]):
        launch.token(h['id']); uid=COMPANY_BINDINGS.get(h['id'],'ailab:host:'+h['id'])
        add(uid,'ailab-'+h['id'],'METAHUMO','ailab-compute:pc/'+h['id'])
    # Resolve routes only after every declared node has been collected.
    for name,route in pending.items():
        if route['kind'] not in ('ssh','ssh-hop'):continue
        hops=[route['alias']] if route['kind']=='ssh' else [route['alias'],route['target_alias']]
        for hop in hops:launch.token(hop)
        missing=[hop for hop in hops[:-1] if hop not in derived['nodes']]
        node=derived['nodes'][name]
        if missing:
            node.update(discovery_route_status='UNRESOLVED_GATEWAY',pending_ssh=hops)
        else:
            node['ssh']=hops;node.pop('pending_ssh',None);node.pop('discovery_route_status',None)
    launch.validate(derived)
    return derived,added


def timestamp(value):
    try: return datetime.fromisoformat(value.replace('Z','+00:00')).timestamp()
    except (TypeError,ValueError,AttributeError): return None


def summary(row, now=None):
    value=copy.deepcopy(row); now=time.time() if now is None else now
    at=value.get('observed_at_epoch')
    age=now-at if type(at) in (int,float) and math.isfinite(at) else None
    value['age_seconds']=round(age,1) if age is not None else None
    fresh=age is not None and 0<=age<=value.get('ttl_seconds',300)
    value['freshness']='FRESH' if fresh else 'STALE_OR_UNOBSERVED'
    if value.get('source_conflicts'): value['dispatch_state']='SOURCE_CONFLICT'
    elif not fresh or value['observation_status']!='OBSERVED': value['dispatch_state']='OBSERVATION_UNAVAILABLE'
    elif value.get('busy'): value['dispatch_state']='OWNER_BUSY'
    elif value.get('execution_errors'): value['dispatch_state']='OWNER_ADMISSION_UNAVAILABLE'
    elif value['adapter']=='connect-only':
        value['dispatch_state']='NATIVE_TEMPLATES_REQUIRE_LIVE_ADMISSION' if value.get('native_tasks') else 'OWNER_EXECUTOR_NOT_CONNECTED'
    elif not value['programs']: value['dispatch_state']='NO_REGISTERED_PROGRAM'
    else: value['dispatch_state']='PROFILE_CONNECTED_REQUIRES_LIVE_ADMISSION'
    if value.get('owner_policy',{}).get('max_jobs')==0:
        value['owner_compute_dispatch']='DISABLED_BY_OWNER_POLICY'
    return value


def status_summary(state=DEFAULT_STATE, catalog=launch.DEFAULT):
    """Small, read-only view consumed by the existing ops/agent inspector."""
    try:
        value=launch.load(state); c=launch.validate(launch.load(catalog))
        matches=value['catalog_sha256']==launch.digest(c)
        rows=[summary(r) for r in value['nodes']]
        return {'status':'OBSERVED' if matches else 'CATALOG_CHANGED',
                'collected_at_epoch':value['collected_at_epoch'],'source_errors':value['source_errors'],
                'nodes':[{k:r.get(k) for k in ('node','host_uid','authority','observation_status','freshness',
                           'age_seconds','adapter','programs','native_tasks','dispatch_state','owner_compute_dispatch',
                           'gpu_execution','execution_owner','execution_observation','execution_errors','source_conflicts','system_disk')} for r in rows],
                'details_command':'omc nodes status','refresh_command':'omc nodes refresh --apply'}
    except (OSError,ValueError,KeyError,TypeError) as error:
        return {'status':'UNAVAILABLE','reason':str(error)[:300],'refresh_command':'omc nodes refresh --apply'}


def refresh(catalog, state, apply=False):
    original=launch.validate(launch.load(catalog)); fleet=owner_module(); hosts=fleet.read_hosts()
    errors=[]
    try: company=company_read()
    except (ValueError,OSError,subprocess.SubprocessError) as error:
        company={'hosts':[]}; errors.append({'source':'AILAB','error':str(error)[:300]})
    conflicts=[]
    c,added=discover(original,hosts,company,conflicts=conflicts)
    errors.extend(conflicts)
    try: native_tasks=broker_tasks()
    except (OSError,ValueError,KeyError) as error:
        native_tasks={}; errors.append({'source':'DW_RESOURCE_BROKER','error':str(error)[:300]})
    by_uid={h['uid']:h for h in hosts}
    company_hosts={COMPANY_BINDINGS.get(h['id'],'ailab:host:'+h['id']):h for h in company['hosts']}
    def collect(item):
        name,n=item; uid=n['uid']
        row={'node':name,'host_uid':uid,'authority':n['authority'],'adapter':n['adapter'],
             'source_ref':n['source_ref'],'observation_status':'UNOBSERVED','observed_at_epoch':None,
             'programs':[key for key,p in c['programs'].items() if p['kind']=='batch' and name in p['profiles']],
             'native_tasks':native_tasks.get(uid,[]),
             'native_tasks_source':str(metahumo_native.OWNER/'graph/resource-policy.json'),
             'ttl_seconds':300,'resources':None,'gpu':None,'errors':[],
             'discovery_route_status':n.get('discovery_route_status','RESOLVED_OR_NOT_REQUIRED'),
             'source_conflicts':[error for error in conflicts if error['host_uid']==uid],
             'pending_ssh':n.get('pending_ssh',[])}
        try:
            if n['adapter']=='cluster-job':
                from . import cluster_owner
                raw=cluster_owner.query(n)
                row.update(observation_status='OBSERVED',observed_at_epoch=raw['observed_at_epoch'],
                    resources={'memory':{'available_bytes':raw['available_bytes'],'total_bytes':None}},
                    busy=raw['active']>=raw['limits']['max_parallel'],observation_source='PERSONAL_CLUSTER_OWNER',
                    owner_limits=raw['limits'],execution_owner='OMC_CLUSTER_OWNER',
                    memory_enforcement=raw['enforcement'],physical_host_uid=n.get('physical_host_uid',n['uid']))
                if uid=='host:dgx' and uid in by_uid:
                    hardware=fleet.observe_one(by_uid[uid]);observed=hardware.get('observation') or {}
                    row['execution_observation']=raw
                    row['hardware_observation_status']=hardware['status']
                    row['hardware_observed_at']=observed.get('observed_at')
                    row['gpu']={'status':observed.get('gpus_status','UNKNOWN'),'devices':observed.get('gpus',[])}
                    if hardware['status']=='OK':row['resources']=observed.get('machine')
                    row['hardware_errors']=hardware.get('errors',[])
                    row['observation_source']='DW_FLEET_OWNER_AND_SCOPED_CI_OWNER'
            elif n['adapter']=='windows-job':
                raw=windows_owner.query(n); row.update(observation_status='OBSERVED',
                    observed_at_epoch=raw['observed_at_epoch'],resources=raw['resources'],gpu=raw['gpu'],
                    busy=raw['busy'],observation_source='PERSONAL_WINDOWS_OWNER',owner_limits=raw['limits'],
                    system_disk=raw.get('system_disk'))
                if raw.get('system_disk',{}).get('eligible') is False:
                    row.setdefault('execution_errors',[]).append('SYSTEM_DISK_RESERVE')
                row['gpu_execution']={k:v for k,v in (raw.get('gpu_execution') or {}).items()
                                      if k in {'enabled','torch_version','cuda_version','allocator_bytes','reserve_bytes','uuid'}}
            elif uid in company_hosts:
                h=company_hosts[uid]
                row.update(observation_status='OBSERVED' if h['status']=='observed' else 'UNREACHABLE',
                    observed_at_epoch=timestamp(h.get('observed_at')),ttl_seconds=company.get('stale_after_seconds',90),
                    resources={'cpu':h['cpu'],'memory':h['memory']},gpu=h['gpu'],owner_policy=h['policy'],
                    observation_source='ailab-compute:pc/'+h['id'],source_host_uid='ailab:host:'+h['id'])
                if h.get('error'): row['errors'].append(h['error'])
            elif uid in by_uid:
                raw=fleet.observe_one(by_uid[uid]); o=raw.get('observation') or {}
                row.update(observation_status='OBSERVED' if raw['status']=='OK' else raw['status'],
                    observed_at_epoch=timestamp(o.get('observed_at')),resources=o.get('machine'),
                    gpu={'status':o.get('gpus_status','UNKNOWN'),'devices':o.get('gpus',[])},
                    route=raw.get('transport'),observation_source='DW_FLEET_OWNER',errors=raw.get('errors',[]))
            else:
                services=[key for key,p in c['programs'].items() if p['kind']!='batch' and p['node']==name]
                row['services']={key:launch.connect(c,key) for key in services}
                row['errors'].append('No hardware probe in current source inventory; service checks are separate')
            if n['adapter']=='systemd-edge':
                from . import edge_owner
                try:
                    row['execution_observation']=edge_owner.observation(n)
                    row['execution_owner']='OMC_SYSTEMD_EDGE'
                except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
                    row['execution_errors']=[str(error)[:300]]
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            row.update(observation_status='UNAVAILABLE',errors=[str(error)[:300]])
        return summary(row)
    with ThreadPoolExecutor(max_workers=3) as pool: rows=list(pool.map(collect,c['nodes'].items()))
    if apply and c!=original:
        with catalog.with_suffix('.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            launch.require(launch.load(catalog)==original,'Catalog changed during discovery')
            launch.atomic(catalog,c)
    value={'schema':'omc-fleet-nodes/1','collected_at_epoch':time.time(),'catalog_sha256':launch.digest(c),
           'authority':'OBSERVATION_AND_SECONDARY_AI_DERIVATION','coverage':'REGISTERED_OWNER_INVENTORIES',
           'discovered_nodes':added,'bindings_applied':bool(apply),'nodes':rows,'source_errors':errors,
           'source_inventory_sha256':hashlib.sha256((metahumo_native.OWNER/'graph/hosts.json').read_bytes()).hexdigest(),
           'execution_started':False,'capacity_is_not_pooled':True}
    state.parent.mkdir(parents=True,exist_ok=True); launch.atomic(state,value); state.chmod(0o600)
    return value


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ['probe-storage']:
        from . import node_storage_probe
        return node_storage_probe.main(argv[1:])
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--catalog',type=Path,default=launch.DEFAULT)
    ap.add_argument('--state',type=Path,default=DEFAULT_STATE)
    sub=ap.add_subparsers(dest='action',required=True)
    sub.add_parser('probe-storage', add_help=False, help='Observe a local writer mount or test SQLite/WAL there')
    refresh_parser=sub.add_parser('refresh',help='Observe known owner inventories; optional additive connect-only bindings')
    refresh_parser.add_argument('--apply',action='store_true')
    sub.add_parser('status',help='Read latest node resources, capabilities and blockers; no network')
    sub.add_parser('graph',help='Project current bindings with separate timestamped observations')
    stage = sub.add_parser('stage', help='Write one owner-approved candidate to a separate catalog')
    accept = sub.add_parser('accept', help='Qualify one staged native profile against its targeted canary')
    for action in (stage, accept):
        action.add_argument('--candidate', type=Path, required=True)
        action.add_argument('--node', required=True)
        action.add_argument('--program', required=True)
        action.add_argument('--authority', choices=['Dimension Walker','METAHUMO'], required=True)
    stage.add_argument('--node-file', type=Path, required=True)
    stage.add_argument('--profile-file', type=Path, required=True)
    for field in ('run-id', 'input-sha256', 'expected-stdout-sha256'):
        accept.add_argument('--'+field, required=True)
    accept.add_argument('--apply', action='store_true')
    args=ap.parse_args(argv)
    try:
        if args.action=='stage':
            from .node_acceptance import stage
            value = stage(args.catalog, args.candidate, args.node, args.program, args.authority,
                          args.node_file, args.profile_file)
        elif args.action=='accept':
            from .node_acceptance import accept
            value = accept(args.catalog, args.candidate, args.node, args.program, args.authority,
                           args.run_id, args.input_sha256, args.expected_stdout_sha256, args.apply)
        elif args.action=='refresh':
            args.state.parent.mkdir(parents=True,exist_ok=True)
            with args.state.with_suffix('.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                value=refresh(args.catalog,args.state,args.apply)
        else:
            value=launch.load(args.state); value['nodes']=[summary(r) for r in value['nodes']]
            current=launch.validate(launch.load(args.catalog))
            value['catalog_matches']=value['catalog_sha256']==launch.digest(current)
            if not value['catalog_matches']:
                for row in value['nodes']: row['dispatch_state']='CATALOG_CHANGED_REFRESH_REQUIRED'
            if args.action=='graph':
                graph=launch.graph(current,args.catalog); observations={r['host_uid']:r for r in value['nodes']}
                for node in graph['nodes']:
                    if node['uid'] in observations: node['properties']['latest_observation']=observations[node['uid']]
                graph['observation_collected_at_epoch']=value['collected_at_epoch']; value=graph
        print(json.dumps(value,ensure_ascii=False,indent=2)); return 0
    except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
        print(json.dumps({'status':'UNAVAILABLE','reason':str(error)})); return 2


if __name__=='__main__': raise SystemExit(main())
