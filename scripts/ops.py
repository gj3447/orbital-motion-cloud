#!/usr/bin/env python3
"""AI-facing operations CLI: discover tools, inspect resources, query metrics and apply bounded routing.

Memory placement delegates to the existing OMC planner/owner runtime. Telemetry
does not create reservations. The operations loop only changes registered
HAProxy weights or explicitly enrolled cgroups through bounded feedback.
"""
import argparse
import contextlib
import contextvars
import csv
import fcntl
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from .ops_catalog import TOOLS, catalog
from . import rebalance_observation, pool_recovery

from .resource_state import location as resource_state

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INSTALL = resource_state(ROOT)/'ops/install.json'
LIMIT = 2 * 1024**2
MEMORY_COORDINATOR_HELD=contextvars.ContextVar('omc_memory_coordinator_held',default=False)


def require(ok, reason):
    if not ok: raise ValueError(reason)


def read(path):
    path = Path(path)
    require(path.is_file() and path.stat().st_size <= LIMIT, 'Expected bounded JSON file')
    return json.loads(path.read_text())


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def write(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    from .memory_tier import atomic
    raw = (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False)+'\n').encode()
    atomic(path, raw)


@contextlib.contextmanager
def memory_coordinator(active=True):
    """One mutating memory coordinator per owner checkout, across state paths."""
    if not active or MEMORY_COORDINATOR_HELD.get():
        yield;return
    path=resource_state(ROOT)/'ops/memory-coordinator.lock';path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        token=MEMORY_COORDINATOR_HELD.set(True)
        try:yield
        finally:MEMORY_COORDINATOR_HELD.reset(token)


def installation(path=DEFAULT_INSTALL):
    if not Path(path).exists(): return {'schema': 'omc-ops-install/1', 'tools': {}}
    value = read(path); require(value.get('schema') == 'omc-ops-install/1', 'Tool installation schema')
    return value


def tool_entry(tool, install=DEFAULT_INSTALL):
    require(tool in TOOLS, 'Unknown tool')
    entry = installation(install)['tools'].get(tool, {})
    require(entry.get('status') == 'BINARIES_READY', f'{tool}: executable unavailable; inspect catalog status/source/prerequisites')
    return entry


def native_command(tool, argv, install=DEFAULT_INSTALL, executable=None):
    entry = tool_entry(tool, install)
    executable = executable or TOOLS[tool][1][0]
    require(executable in TOOLS[tool][1] and executable in entry['executables'], 'Unregistered executable')
    path = Path(entry['executables'][executable])
    require(path.is_file() and os.access(path, os.X_OK), 'Installed executable missing')
    with path.open('rb') as handle:
        require(hashlib.file_digest(handle, 'sha256').hexdigest() == entry['binary_sha256'][executable], 'Installed executable changed')
    env = os.environ.copy()
    if entry.get('library_path'): env['LD_LIBRARY_PATH'] = entry['library_path']
    return [str(path), *argv], env


def native(tool, argv, install, executable=None):
    command, env = native_command(tool, argv, install, executable)
    # Inherit streams so arbitrarily large native output is not buffered in RAM.
    result = subprocess.run(command, env=env, timeout=120, check=False)
    return result.returncode


def discover(install=DEFAULT_INSTALL):
    installed = installation(install)['tools']; rows = []
    for item in catalog():
        entry = installed.get(item['id'], {})
        present = entry.get('status', 'NOT_ACQUIRED')
        paths = entry.get('executables', {})
        if paths and not all(Path(p).is_file() for p in paths.values()): present = 'BINARY_MISSING'
        rows.append({**item, 'acquisition': present, 'version': entry.get('version'),
                     'executables': paths, 'source': entry.get('source'), 'error': entry.get('error'),
                     'runtime_profile': entry.get('runtime_profile'),
                     'source_kind': entry.get('source_kind', 'CHECKOUT' if entry.get('source') else None),
                     'service_readiness': 'NOT_PROBED',
                     'help_argv': ['omc', 'ops', 'native', item['id'], '--', '-h' if item['id'] in ('haproxy', 'netdata') else '--help'] if paths else None})
    return {'schema': 'omc-ops-catalog/1', 'tools': rows,
            'actions': {'catalog': 'Discover installed and source-ready tools',
                        'inspect': 'Read endpoint health, import progress, persisted memory feedback and local scoped memory',
                        'query': 'Read Prometheus instant query as JSON',
                        'native': 'Explicit native CLI call; no shell interpolation, 120s bound',
                        'route-plan': 'Read replica queues, model KV or registered service resource pressures and HAProxy weights',
                        'route-apply': 'Apply one registered plan after fresh checks; read back weights',
                        'cycle': 'Bounded observe/plan/apply loop for enabled routing only',
                        'loop': 'Observe registered services/imports; apply eligible routing or memory feedback; bounded failure stops',
                        'memory': 'status | plan | execute | reclaim | feedback-step | tier-audit | artifact-index | work-init | work-submit | work-status | kv-init | kv-submit | kv-status; registered native owners retain admission'},
            'memory_semantics': 'RAM/VRAM capacity is not pooled across machines; UMA is counted once; live process migration requires an owner adapter'}


def url_read(url, *, as_json=True):
    parts = urllib.parse.urlsplit(url)
    require(parts.scheme in ('http', 'https') and parts.hostname and not parts.username and not parts.password,
            'Registered HTTP(S) URL required; credentials must not be in URLs')
    with urllib.request.urlopen(url, timeout=5) as response:
        raw = response.read(LIMIT+1)
    require(len(raw) <= LIMIT, 'HTTP response too large')
    return json.loads(raw) if as_json else raw.decode()


def query(base, expression, *, at=None):
    require(isinstance(expression, str) and 0 < len(expression) <= 8192, 'Bounded PromQL required')
    parameters = {'query': expression}
    if at is not None: parameters['time'] = at
    value = url_read(base.rstrip('/')+'/api/v1/query?'+urllib.parse.urlencode(parameters))
    require(value.get('status') == 'success', 'Prometheus query failed')
    return value


def scalar(value, now, ttl):
    data = value['data']; require(data['resultType'] == 'vector' and len(data['result']) == 1,
                                   'Expected exactly one metric series; missing is not zero')
    stamp, raw = data['result'][0]['value']; result = float(raw)
    require(math.isfinite(result) and result >= 0 and 0 <= now-float(stamp) <= ttl, 'Nonfinite/negative/stale metric')
    return result


def config(path):
    value = read(path); require(value.get('schema') == 'omc-ops-config/1', 'Operations config schema')
    return value


def controller_ready(value):
    """A bounded mutating controller is unnecessary without configured replicas."""
    policy = value.get('routing', {})
    require(type(policy.get('enabled')) is bool, 'Explicit routing enabled policy required')
    require(isinstance(policy.get('servers'), list), 'Routing servers must be a list')
    require(not policy['enabled'] or policy['servers'],'Enabled routing requires registered replicas')
    recovery_enabled = bool(pool_recovery.policies(value))
    browser_enabled=value.get('browser_memory',{}).get('enabled') is True
    if browser_enabled:
        from .ops_browser_memory import policy as browser_policy
        browser_policy(value)
    if value.get('memory_work',{}).get('enabled') is True:
        from .ops_memory_work import policy as work_policy
        work_policy(value)
        if value.get('kv_work',{}).get('enabled') is True:
            from .ops_kv_work import policy as kv_policy
            kv_policy(value)
        return {'status':'CONFIGURED','memory_work':True,'routing_replicas':len(policy['servers'])}
    if value.get('memory_loop',{}).get('enabled') is True:
        from .ops_memory_loop import validate
        validate(value['memory_loop'])
        return {'status':'CONFIGURED','memory_feedback':True,'routing_replicas':len(policy['servers'])}
    if not policy['enabled']:
        if recovery_enabled:return {'status':'CONFIGURED','pool_recovery':True}
        if browser_enabled:return {'status':'CONFIGURED','browser_memory':True}
        return {'status': 'NOT_CONFIGURED', 'reason': 'Model routing is disabled; passive health monitoring remains active'}
    require(policy['servers'], 'Enabled routing requires registered replicas')
    return {'status': 'CONFIGURED', 'replicas': len(policy['servers'])}


def memory_status(host_uid='host:dev-01'):
    observation = rebalance_observation.observe_local(host_uid)
    return {'schema': 'omc-ops-memory/1', 'observation': observation,
            'capabilities': {'placement_planning': True, 'registered_owner_execution': True,
                             'registered_cgroup_reclaim': True, 'arbitrary_live_process_migration': False,
                             'remote_ram_as_local_ram': False},
            'allocation_authority': 'Observation only; owner reservation still required'}


def inspect(value):
    from .ops_memory_loop import inspect_state
    from .fleet_nodes import status_summary
    from .owner_rebalance import observe, observe_storage
    from .ops_browser_memory import inspect as inspect_browser
    endpoints = {}
    require(isinstance(value.get('health', {}), dict) and len(value.get('health', {})) <= 24, 'Health endpoint bound')
    for name, url in value.get('health', {}).items():
        try: url_read(url, as_json=False); endpoints[name] = {'status': 'HEALTHY'}
        except (OSError, ValueError) as error: endpoints[name] = {'status': 'UNAVAILABLE', 'error': str(error)[:240]}
    imports={}
    registered=value.get('imports',{})
    require(isinstance(registered,dict) and len(registered)<=4,'Registered import observation bound')
    for name,path in registered.items():
        try:
            from .ailab_runtime import automation_health
            source=read(path);require(source.get('schema')=='omc-ailab-import/1','Unknown import owner configuration')
            imports[name]=automation_health(source)
        except (OSError,ValueError,KeyError,TypeError) as error:
            imports[name]={'healthy':False,'status':'UNAVAILABLE','reason':str(error)[:240]}
    work=None
    if value.get('memory_work',{}).get('enabled') is True:
        try:
            from .ops_memory_work import inspect as inspect_work
            work=inspect_work(value,detail=False)
        except (OSError,ValueError,KeyError,TypeError) as error:work={'configured':True,'status':'UNAVAILABLE','reason':str(error)[:240]}
    kv_work=None
    if value.get('kv_work',{}).get('enabled') is True:
        try:
            from .ops_kv_work import inspect as inspect_kv
            kv_work=inspect_kv(value,detail=False)
        except (OSError,ValueError,KeyError,TypeError) as error:kv_work={'configured':True,'status':'UNAVAILABLE','reason':str(error)[:240]}
    from . import launch_pool, program_launch
    catalog_path = Path(value.get('launch_catalog', program_launch.DEFAULT))
    try:
        if 'launch_catalog' not in value and not catalog_path.exists():
            pool_health = {'status':'UNREGISTERED', 'pools':{}}
        else:
            pool_health = launch_pool.status(program_launch.validate(program_launch.load(catalog_path)))
    except (OSError, ValueError, TypeError, KeyError) as error:
        pool_health = {'status':'UNAVAILABLE', 'reason':str(error)[:240], 'pools':{}}
    return {'schema': 'omc-ops-inspect/1', 'physical_pools':pool_health, 'observed_at_epoch': time.time(), 'endpoints': endpoints,'imports':imports,
            'import_progress': import_progress(imports), 'memory_feedback': inspect_state(value),
            'memory_work':work,
            'kv_work':kv_work,
            'browser_memory':inspect_browser(value),
            'fleet_nodes': status_summary(),
            'owner_memory': observe(value),
            'owner_storage': observe_storage(value),
            'memory': memory_status(value.get('host_uid', 'host:dev-01'))}


def import_progress(imports):
    if not imports:return 'NOT_CONFIGURED'
    # A retained partial collection is not evidence that its next refresh works.
    # A different import's live worker must not hide this owner's failure either.
    if any(not x.get('healthy') and not (x.get('admission_live') and
           x.get('admission_status') in ('RUNNING','WAITING')) for x in imports.values()):return 'BLOCKED'
    if any(x.get('admission_live') and x.get('admission_status')=='RUNNING' for x in imports.values()):return 'IN_PROGRESS'
    if any(x.get('admission_live') and x.get('admission_status')=='WAITING' for x in imports.values()):return 'WAITING'
    if all(x.get('healthy') and x.get('cycle_status')!='COMPLETED_WITH_VISIBLE_GAPS' for x in imports.values()):return 'FRESH'
    if any(x.get('cycle_status')=='COMPLETED_WITH_VISIBLE_GAPS' for x in imports.values()):return 'GAPS'
    return 'BLOCKED'


def loop_step(value, state, routing_state, *, apply=False, deadline=None):
    """One inspect/decide/act/verify iteration. Missing registration means hold."""
    require(isinstance(value.get('health',{}),dict) and len(value.get('health',{}))<=24,'Health endpoint bound')
    decision = {'action': 'OBSERVE_ONLY', 'reason': 'No eligible enabled model replicas registered'}
    memory = None
    memory_unavailable = False
    browser_enabled=value.get('browser_memory',{}).get('enabled') is True
    browser=None
    work_enabled=value.get('memory_work',{}).get('enabled') is True
    work=None
    kv_work=None
    kv_enabled=value.get('kv_work',{}).get('enabled') is True
    require(not kv_enabled or work_enabled,'KV work requires the existing memory-work supervisor')
    supervision=None
    if work_enabled:
        from . import ops_memory_observation
        candidate=ops_memory_observation.current(value)
        if not candidate['loaded']:apply=False
    # Preserve dry-run and implementation-drift holds for every component.
    # A damaged reclaim ledger is local to the RAM actuator. Disk recovery
    # has its own durable operation and rechecks live RAM on the native owner.
    pool_apply = apply
    if value.get('memory_loop',{}).get('enabled') is True:
        # Kernel recovery must not depend on the availability of a UI or
        # monitoring endpoint that resource pressure itself may have disrupted.
        from .ops_memory_loop import step
        memory_path=value['memory_loop'].get('state_path') or Path(routing_state).with_suffix('.memory.json')
        memory=step(value,memory_path,apply=apply,deadline=deadline)
        memory_unavailable = memory['status'] == 'UNAVAILABLE'
        if memory_unavailable:
            apply = False
        decision={'action':'MEMORY_'+memory['decision']['action'],'reason':memory['decision'].get('reason')}
    if browser_enabled:
        from .ops_browser_memory import step as browser_step
        try:
            browser=browser_step(value,apply=apply,deadline=deadline)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError):
            browser={'status':'BLOCKED','decision':'OWNER_OR_STATE_UNAVAILABLE'}
        decision={'action':'BROWSER_'+browser.get('decision','HOLD'),'memory_reclaim':decision}
    if work_enabled:
        from .ops_memory_work import step as work_step
        try:
            require(deadline is None or time.monotonic()<deadline,'Controller deadline before native work pass')
            work=work_step(value,apply=apply)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            work={'status':'BLOCKED','reason':str(error)[:600],'execution_performed':False}
        decision={'action':'WORK_'+work['status'],'memory_reclaim':decision}
    if kv_enabled:
        from .ops_kv_work import step as kv_step
        try:
            require(deadline is None or time.monotonic()<deadline,'Controller deadline before KV work pass')
            kv_work=kv_step(value,apply=apply)
        except (OSError,ValueError,KeyError,TypeError,subprocess.SubprocessError) as error:
            kv_work={'status':'BLOCKED','reason':str(error)[:600],'execution_performed':False}
        decision={'action':'KV_'+kv_work['status'],'artifact_work':decision}
    recovery = pool_recovery.tick(value, state.get('pool_recovery'), apply=pool_apply, deadline=deadline,
                                  memory_feedback_unavailable=memory_unavailable)
    snapshot = inspect(value)
    if work_enabled:
        supervision=ops_memory_observation.observe(value,state.get('memory_supervision'),identity=candidate)
    unhealthy = [name for name, row in snapshot['endpoints'].items() if row['status'] != 'HEALTHY']
    failed=(memory['status'].startswith('STOPPED') if memory else bool(unhealthy))
    pool_pressure = snapshot.get('physical_pools', {}).get('status') in {'DEGRADED','UNAVAILABLE'}
    recovery_blocked = bool(recovery and recovery['status'] not in {'NORMAL','TARGET_REACHED'})
    degraded=pool_pressure or recovery_blocked or memory_unavailable or failed or bool(unhealthy) or (browser and browser['status'] in ('BLOCKED','DEGRADED','HOLD')) or (work and work['status'] in ('UNKNOWN','BLOCKED','FAILED')) or (kv_work and kv_work['status'] in ('UNKNOWN','BLOCKED','FAILED','RETIREMENT_UNKNOWN','RETIREMENT_FAILED'))
    if unhealthy:
        if memory:decision['monitoring_unhealthy']=unhealthy
        else:decision = {'action': 'HOLD', 'reason': 'Unhealthy dependencies', 'endpoints': unhealthy}
    elif not memory_unavailable and not failed and value.get('routing', {}).get('servers'):
        try:
            plan = route_plan(value)
            decision = {'action': 'PLAN', 'plan': plan}
            if plan['status'] == 'HOLD_SATURATED':
                decision['action'] = 'HOLD_SATURATED'
                degraded = True
            if apply and plan['status'] == 'READY':
                require(deadline is None or time.monotonic()<deadline,'Operations loop deadline reached before routing effect')
                previous = read(routing_state) if Path(routing_state).exists() else {}
                if previous.get('status') == 'APPLYING':
                    raise ValueError('Interrupted routing update requires reconciliation')
                cooldown = value['routing'].get('cooldown_seconds', 30)
                if time.time()-previous.get('completed_at_epoch', 0) < cooldown:
                    decision = {'action': 'HOLD_COOLDOWN'}
                elif all(row['before'] == row['weight'] for row in plan['servers']):
                    decision = {'action': 'NO_CHANGE', 'plan': plan}
                else:
                    decision = {'action': 'ROUTE_APPLIED', 'verification': route_apply(value, plan, routing_state)}
        except (OSError, ValueError, KeyError, TypeError) as error:
            failed = True; decision = {'action': 'HOLD', 'reason': str(error)[:600]}
    failures = state.get('consecutive_failures', 0)+1 if failed else 0
    summary = {'observed_at_epoch': snapshot['observed_at_epoch'], 'action': decision['action'],
               'unhealthy_endpoints': unhealthy, 'consecutive_failures': failures,
               'import_progress':import_progress(snapshot.get('imports',{}))}
    if recovery:
        summary['pool_recovery'] = recovery
    # A stopped kernel actuator stays stopped. The separately registered work
    # supervisor can keep observing/reconciling under each native owner; it
    # does not reset reclaim budgets or turn stale UI health into admission.
    return {'schema': 'omc-ops-loop/1', 'status': 'STOPPED_CONSECUTIVE_FAILURES' if failures >= 3 and not (work_enabled or browser_enabled or recovery) else ('DEGRADED' if degraded or failed or unhealthy else 'OBSERVED'),
            'config_digest': digest(value), 'consecutive_failures': failures,
            'latest': snapshot, 'decision': decision, 'memory_feedback':memory,
            'memory_work':work,
            'kv_work':kv_work,
            'browser_memory':browser,
            'memory_supervision':supervision, 'pool_recovery':recovery,
            'import_progress':summary['import_progress'],
            'history': (state.get('history', [])+[summary])[-64:]}


def haproxy(socket_path, command):
    require('\n' not in command and '\r' not in command and ';' not in command, 'Single HAProxy command required')
    output = bytearray()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(5); connection.connect(socket_path)
        connection.sendall((command+'\n').encode()); connection.shutdown(socket.SHUT_WR)
        while chunk := connection.recv(65536):
            output.extend(chunk); require(len(output) <= LIMIT, 'HAProxy output bound')
    return output.decode()


def weights(socket_path):
    text = haproxy(socket_path, 'show stat')
    reader = csv.DictReader(io.StringIO(text.removeprefix('# ')))
    result = {}
    for row in reader:
        if row.get('svname') not in ('BACKEND', 'FRONTEND') and row.get('pxname'):
            result[(row['pxname'], row['svname'])] = {'weight': int(row['weight']), 'status': row['status']}
    return result


def valid_identifier(text):
    return isinstance(text, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', text)


def route_plan(value, *, now=None):
    now = time.time() if now is None else now
    started = time.monotonic()
    policy = value['routing']; require(type(policy.get('enabled')) is bool, 'Explicit routing enabled policy required')
    ttl = policy.get('ttl_seconds', 30); delta = policy.get('max_weight_delta', 10)
    require(type(ttl) is int and 1 <= ttl <= 60, 'Routing TTL 1..60 seconds')
    require(type(delta) is int and 1 <= delta <= 50, 'Weight delta 1..50')
    backend = policy['backend']; rows = policy['servers']
    require(valid_identifier(backend) and isinstance(rows, list) and 1 <= len(rows) <= 16, 'Registered backend/server bound')
    require(len({r['id'] for r in rows}) == len(rows), 'Duplicate servers')
    mode = policy.get('mode', 'model')
    require(mode in ('model', 'resource'), 'Unknown routing mode')
    if mode == 'resource':
        resources = policy.get('resources')
        require(isinstance(resources, list) and 1 <= len(resources) <= 8 and
                all(valid_identifier(key) for key in resources) and len(set(resources)) == len(resources),
                'Register one to eight distinct resource gauges')
        for field in ('service_uid', 'service_revision'):
            require(isinstance(policy.get(field), str) and 0 < len(policy[field]) <= 256,
                    'Service identity and revision required')
    else:
        require(isinstance(policy.get('model_revision'), str) and policy['model_revision'], 'Model/service revision required')
        require(isinstance(policy.get('model_root'), str) and policy['model_root'], 'Registered model root required')
    current = weights(policy['socket']); candidates = []
    expiry = now + min(ttl, 15)
    for row in rows:
        require(time.monotonic()-started < expiry-now, 'Routing observation window expired')
        name = row['id']; require(valid_identifier(name), 'Registered server ID')
        if mode == 'resource':
            identity = url_read(row['identity_url'])
            require(isinstance(identity, dict) and all(identity.get(key) == policy[key]
                    for key in ('service_uid', 'service_revision')), 'Live service identity/revision changed')
            gauges = row.get('pressure_queries')
            require(isinstance(gauges, dict) and set(gauges) == set(resources),
                    'All registered resource pressure gauges required')
        else:
            require(row['model_revision'] == policy['model_revision'], 'Do not mix model revisions')
            identities = url_read(row['identity_url']).get('data', [])
            require(isinstance(identities, list) and 1 <= len(identities) <= 32, 'Bounded live model identity required')
            roots = {model.get('root') or model.get('id') for model in identities}
            require(roots == {policy['model_root']}, 'Live model root changed or ambiguous')
            gauges = {'kv': row['kv_query']}
        before = current[(backend, name)]
        require(before['status'].startswith('UP'), 'Backend down/draining; require operator health reconciliation')
        require(1 <= before['weight'] <= 100, 'Current weight outside registered 1..100 range')
        # Prometheus instant query timestamps reflect evaluation time; require a
        # separate source timestamp query, not only the value's vector timestamp.
        def sample(metric, selector):
            nonlocal expiry
            require(time.monotonic()-started < expiry-now, 'Routing observation window expired')
            require(isinstance(selector, str) and re.fullmatch(r'[A-Za-z_:][A-Za-z0-9_:]*(?:\{[^{}]*\})?', selector),
                    'Routing requires raw metric selectors so source timestamps remain meaningful')
            observed = scalar(query(value['prometheus'], f'timestamp({selector})', at=now), now, ttl)
            require(0 <= now-observed < ttl, f'{metric} source observation expired')
            expiry = min(expiry, observed + ttl)
            return scalar(query(value['prometheus'], selector, at=now), now, ttl)

        queue = sample('queue', row['queue_query'])
        pressure = {key: sample(key, selector) for key, selector in gauges.items()}
        require(all(fraction <= 1 for fraction in pressure.values()), 'Resource pressure fraction must be 0..1')
        capacity = row.get('capacity_weight', 1.0)
        require(type(capacity) in (int, float) and math.isfinite(capacity) and 0 < capacity <= 1000, 'Capacity weight bound')
        room = 1 - max(pressure.values())
        score = capacity * (room if mode == 'resource' else max(0.01, room)) / (1 + queue)
        evidence = {'pressure': pressure} if mode == 'resource' else {'kv': pressure['kv']}
        candidates.append({'id': name, 'before': before['weight'], 'queue': queue, **evidence, 'score': score})
    require(time.monotonic()-started < expiry-now, 'Routing observation window expired')
    peak = max(r['score'] for r in candidates)
    for row in candidates:
        target = max(1, min(100, round(100*row['score']/peak))) if peak else row['before']
        row['weight'] = max(1, min(100, max(row['before']-delta, min(row['before']+delta, target))))
    status = 'READY' if policy['enabled'] else 'OBSERVE_ONLY'
    return {'schema': 'omc-route-plan/1', 'config_digest': digest(value), 'created_at_epoch': now,
            'expires_at_epoch': expiry, 'backend': backend, 'servers': candidates,
            'status': 'HOLD_SATURATED' if not peak else status}



def route_apply(value, plan, state_path):
    require(value['routing']['enabled'] is True, 'Automatic routing disabled')
    require(plan.get('schema') == 'omc-route-plan/1' and plan['config_digest'] == digest(value), 'Plan/config mismatch')
    require(0 < plan['expires_at_epoch']-plan['created_at_epoch'] <= 15, 'Plan lifetime exceeds bound')
    require(plan['created_at_epoch'] <= time.time() <= plan['expires_at_epoch'], 'Routing plan expired/future')
    state_path = Path(state_path); state_path.parent.mkdir(parents=True, exist_ok=True)
    with state_path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = read(state_path) if state_path.exists() else {}
        require(state.get('status') != 'APPLYING', 'Interrupted weight update; inspect before another apply')
        cooldown = value['routing'].get('cooldown_seconds', 30)
        require(type(cooldown) is int and 5 <= cooldown <= 3600, 'Cooldown 5..3600 seconds')
        require(time.time()-state.get('completed_at_epoch', 0) >= cooldown, 'Routing cooldown')
        fresh = route_plan(value)
        require(plan.get('status') == fresh['status'] == 'READY', 'Routing not ready')
        require(time.time() <= min(plan['expires_at_epoch'], fresh['expires_at_epoch']), 'Routing samples expired during recheck')
        expected = [(r['id'], r['before'], r['weight']) for r in plan['servers']]
        actual = [(r['id'], r['before'], r['weight']) for r in fresh['servers']]
        require(expected == actual, 'Backend/telemetry changed; prepare another plan')
        state = {'schema': 'omc-route-state/1', 'status': 'APPLYING', 'plan': fresh}
        write(state_path, state)
        for row in fresh['servers']:
            reply = haproxy(value['routing']['socket'], f"set server {fresh['backend']}/{row['id']} weight {row['weight']}")
            require(not reply.strip(), 'HAProxy refused update: '+reply[:200])
        after = weights(value['routing']['socket'])
        require(all(after[(fresh['backend'], r['id'])]['weight'] == r['weight'] for r in fresh['servers']), 'Weight readback mismatch')
        state.update(status='COMPLETE', completed_at_epoch=time.time()); write(state_path, state)
        return state


def _reclaim(value, workload, amount):
    targets = value.get('memory_targets', {})
    require(workload in targets, 'Unregistered memory target')
    target = targets[workload]
    require(target.get('allow_reclaim') is True, 'Memory reclaim not enabled for this workload')
    if target.get('expires_at_epoch') is not None:
        require(type(target['expires_at_epoch']) in (int,float) and math.isfinite(target['expires_at_epoch']) and time.time()<target['expires_at_epoch'],'Memory target authorization expired')
    require(type(amount) is int and 0 < amount <= target['max_reclaim_bytes'] <= 256*1024**2, 'Reclaim request exceeds policy')
    require(target['boot_id'] == Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'Memory target boot changed')
    path = Path(target['cgroup'])
    require(path.is_absolute() and path.resolve() == path and path.is_relative_to('/sys/fs/cgroup') and path != Path('/sys/fs/cgroup'), 'Exact non-root cgroup required')
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        require(os.fstat(directory).st_ino == target['inode'], 'Cgroup was recreated')
        def current():
            with os.fdopen(os.open('memory.current', os.O_RDONLY | os.O_NOFOLLOW, dir_fd=directory)) as stream:
                return int(stream.read(128))
        before = current()
        floor = target['protected_bytes']; require(type(floor) is int and floor >= 0 and before-amount >= floor, 'Protected memory floor')
        status = 'REQUESTED'
        try:
            with os.fdopen(os.open('memory.reclaim', os.O_WRONLY | os.O_NOFOLLOW, dir_fd=directory), 'w') as stream:
                stream.write(f'{amount} swappiness=0\n')
        except BlockingIOError:
            status = 'PARTIAL_EAGAIN'
        after = current()
    finally:
        os.close(directory)
    return {'schema': 'omc-memory-reclaim/1', 'status': status, 'requested_bytes': amount,
            'before_bytes': before, 'after_bytes': after, 'observed_decrease_bytes': max(0, before-after),
            'measurement': 'Concurrent workload accounting; decrease is not causal proof', 'workload': workload}


def reclaim(value, workload, amount):
    targets=value.get('memory_targets',{})
    require(workload in targets,'Unregistered memory target')
    target=targets[workload]
    require(target.get('allow_reclaim') is True,'Memory reclaim not enabled for this workload')
    if target.get('expires_at_epoch') is not None:
        require(type(target['expires_at_epoch']) in (int,float) and math.isfinite(target['expires_at_epoch']) and time.time()<target['expires_at_epoch'],'Memory target authorization expired')
    require(target.get('boot_id')==Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'Memory target boot changed')
    cg=Path(target['cgroup']);require(cg.is_absolute() and cg.resolve()==cg and cg.is_relative_to('/sys/fs/cgroup') and cg!=Path('/sys/fs/cgroup'),'Exact non-root cgroup required')
    # One actuator writer per target, including manual CLI calls and loops
    # with different state paths. Native identity/floor checks still run inside.
    key=digest({k:target.get(k) for k in ('cgroup','boot_id','inode')})
    directory=resource_state(ROOT)/'ops/reclaim-locks';directory.mkdir(parents=True,exist_ok=True)
    with memory_coordinator(),(directory/(key+'.lock')).open('a') as mutex:
        fcntl.flock(mutex,fcntl.LOCK_EX|fcntl.LOCK_NB)
        return _reclaim(value,workload,amount)


def exposition(host_uid):
    observation = rebalance_observation.observe_local(host_uid)
    available = observation['memory']['available_bytes']; cpu = observation['cpu']['available_millicores']
    label = '"'+host_uid.replace('\\', '\\\\').replace('"', '\\"').replace('\n', '\\n')+'"'
    labels = f'host={label},scope="collector_namespace_and_cgroup"'
    lines = [f'omc_observed_at_seconds{{{labels}}} {observation["observed_at_epoch"]}',
             f'omc_owner_admission_known{{{labels}}} 0']
    for name, value in [('omc_memory_available_bytes', available), ('omc_cpu_available_millicores', cpu)]:
        if type(value) in (int, float) and math.isfinite(value): lines.append(f'{name}{{{labels}}} {value}')
    return '\n'.join(lines)+'\n'


def serve_metrics(port, host_uid):
    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup(); self.connection.settimeout(5)
        def do_GET(self):
            if self.path not in ('/metrics', '/health'):
                self.send_error(404); return
            try: raw = (exposition(host_uid) if self.path == '/metrics' else 'ok\n').encode()
            except Exception:
                self.send_error(503); return
            self.send_response(200); self.send_header('Content-Type', 'text/plain; version=0.0.4')
            self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def log_message(self, *_): pass
    require(1024 <= port <= 65535, 'Unprivileged port required')
    HTTPServer(('127.0.0.1', port), Handler).serve_forever()


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # Forward full help and arguments to existing owner-aware implementations.
    if argv[:2] == ['memory', 'plan']:
        from . import rebalance
        return rebalance.main(argv[2:])
    if argv[:2] == ['memory', 'execute']:
        from . import rebalance_runtime
        return rebalance_runtime.main(argv[2:])
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--install-state', default=str(DEFAULT_INSTALL))
    sub = p.add_subparsers(dest='action', required=True)
    sub.add_parser('catalog', help='Machine-readable tools, acquisition state and actions')
    n = sub.add_parser('native', help='Explicit native CLI invocation; read --help before operating')
    n.add_argument('tool', choices=TOOLS); n.add_argument('--executable'); n.add_argument('args', nargs=argparse.REMAINDER)
    for name in ('inspect', 'controller-ready', 'route-plan', 'route-apply', 'cycle', 'loop', 'query'):
        s = sub.add_parser(name); s.add_argument('--config', required=True)
        if name == 'query': s.add_argument('expression')
        if name == 'route-plan': s.add_argument('--out')
        if name == 'route-apply': s.add_argument('--plan', required=True)
        if name in ('route-apply', 'cycle', 'loop'): s.add_argument('--state', required=True)
        if name in ('cycle', 'loop'):
            s.add_argument('--steps', type=int, default=1); s.add_argument('--interval', type=int, default=30)
            s.add_argument('--apply', action='store_true')
    m = sub.add_parser('memory'); ms = m.add_subparsers(dest='memory_action', required=True)
    status = ms.add_parser('status'); status.add_argument('--host-uid', default='host:dev-01')
    for action in ('plan', 'execute'): ms.add_parser(action, add_help=False, help='Delegate to existing owner-aware OMC '+action)
    r = ms.add_parser('reclaim'); r.add_argument('--config', required=True); r.add_argument('--workload', required=True); r.add_argument('--bytes', type=int, required=True)
    r=ms.add_parser('feedback-step',help='One bounded observe/plan/reclaim/readback step; dry-run unless --apply')
    r.add_argument('--config',required=True);r.add_argument('--state',required=True);r.add_argument('--apply',action='store_true')
    r=ms.add_parser('feedback-review-completed',help='Review only an acknowledged IO-only stop with an exact native completed-job receipt; no reclaim')
    r.add_argument('--config',required=True);r.add_argument('--state',required=True);r.add_argument('--expected-sha256',required=True);r.add_argument('--apply',action='store_true')
    for name in ('browser-init','browser-status','browser-step'):
        r=ms.add_parser(name,help='Registered image-output cleanup through the browser owner; Codex is never a target')
        r.add_argument('--config',required=True)
        if name=='browser-step':r.add_argument('--apply',action='store_true')
    r=ms.add_parser('tier-audit',help='Stage and restore one upstream-verified installed artifact within an existing managed job')
    r.add_argument('--tool',required=True,choices=TOOLS);r.add_argument('--artifact-index',type=int,default=0)
    r.add_argument('--cache-bytes',type=int,default=4*1024**2);r.add_argument('--resume-store')
    r=ms.add_parser('artifact-index',help='Consume a registered archive through automatically selected bounded RAM or NAS blocks')
    r.add_argument('--tool',required=True,choices=TOOLS);r.add_argument('--artifact-index',type=int,default=0)
    r.add_argument('--ram-bytes',type=int,default=4*1024**2);r.add_argument('--resume-store')
    r=ms.add_parser('work-init',help='Register bounded archive requests in the existing operations loop')
    r.add_argument('--config',required=True);r.add_argument('--tool',action='append',required=True,choices=TOOLS)
    r=ms.add_parser('work-submit',help='Submit an idempotent registered archive request; no resource allocation here')
    r.add_argument('--config',required=True);r.add_argument('--tool',required=True,choices=TOOLS)
    r.add_argument('--key',required=True);r.add_argument('--artifact-index',type=int,default=0)
    r=ms.add_parser('work-step',help='Observe or advance one request through its native owner')
    r.add_argument('--config',required=True);r.add_argument('--apply',action='store_true')
    r=ms.add_parser('work-status',help='Read the registered request and feedback state')
    r.add_argument('--config',required=True)
    r=ms.add_parser('work-ready',help='Read-only ExecCondition for the registered work supervisor')
    r.add_argument('--config',required=True)
    r=ms.add_parser('work-child',help=argparse.SUPPRESS);r.add_argument('--request',required=True)
    for name,help_text in (('kv-init','Register the document consumer under the existing native owners'),
                           ('kv-submit','Queue a pinned public document review with measured mode selection'),
                           ('kv-status','Read KV work and source-bound feedback'),
                           ('kv-step','Observe or advance one KV workflow request')):
        r=ms.add_parser(name,help=help_text);r.add_argument('--config',required=True)
        if name=='kv-submit':r.add_argument('--key',required=True)
        if name=='kv-step':r.add_argument('--apply',action='store_true')
    s = sub.add_parser('serve-metrics'); s.add_argument('--port', type=int, default=19108); s.add_argument('--host-uid', default='host:dev-01')
    args = p.parse_args(argv)
    try:
        if args.action == 'catalog': result = discover(args.install_state)
        elif args.action == 'native': return native(args.tool, args.args[1:] if args.args[:1] == ['--'] else args.args, args.install_state, args.executable)
        elif args.action == 'memory':
            if args.memory_action=='feedback-review-completed':
                from .ops_memory_loop import review_completed_target
                result=review_completed_target(config(args.config),args.state,args.expected_sha256,apply=args.apply)
                emit(result);return 0
            if args.memory_action.startswith('browser-'):
                from . import ops_browser_memory as browser
                value=config(args.config)
                if args.memory_action=='browser-init':result=browser.initialize(value)
                elif args.memory_action=='browser-step':result=browser.step(value,apply=args.apply)
                else:result=browser.inspect(value)
                emit(result);return 0
            if args.memory_action.startswith('kv-'):
                from . import ops_kv_work as kv_work
                if args.memory_action=='kv-init':
                    before=Path(args.config).read_bytes();value=kv_work.initialize(config(args.config))
                    require(Path(args.config).read_bytes()==before,'Operations config changed during KV registration')
                    write(args.config,value);result={'status':'CONFIGURED','kv_work':value['kv_work']}
                elif args.memory_action=='kv-submit':result=kv_work.submit(config(args.config),args.key)
                elif args.memory_action=='kv-step':result=kv_work.step(config(args.config),apply=args.apply)
                else:result=kv_work.inspect(config(args.config))
                emit(result);return 0
            if args.memory_action.startswith('work-'):
                from . import ops_memory_work as work
                if args.memory_action=='work-child':result=work.child(args.request)
                elif args.memory_action=='work-init':
                    before=Path(args.config).read_bytes()
                    value=work.initialize(config(args.config),args.tool)
                    require(Path(args.config).read_bytes()==before,'Operations config changed during registration')
                    write(args.config,value)
                    result={'status':'CONFIGURED','memory_work':value['memory_work']}
                elif args.memory_action=='work-submit':result=work.submit(config(args.config),args.tool,args.key,args.artifact_index)
                elif args.memory_action=='work-step':result=work.step(config(args.config),apply=args.apply)
                elif args.memory_action=='work-ready':result=work.inspect(config(args.config),detail=False)
                else:result=work.inspect(config(args.config))
                emit(result);return 0
            if args.memory_action=='artifact-index':
                from .memory_artifact import consume_installed
                result=consume_installed(installation(args.install_state),args.tool,args.artifact_index,
                                         ram_bytes=args.ram_bytes,store=args.resume_store)
                emit(result);return 0
            if args.memory_action=='tier-audit':
                from .memory_tier import audit_installed
                result=audit_installed(installation(args.install_state),args.tool,args.artifact_index,
                                      store=args.resume_store,cache_bytes=args.cache_bytes)
                emit(result);return 0
            if args.memory_action=='feedback-step':
                from .ops_memory_loop import step
                result=step(config(args.config),args.state,apply=args.apply)
                emit(result);return 2 if result['status'].startswith('STOPPED') else 0
            result = memory_status(args.host_uid) if args.memory_action == 'status' else reclaim(config(args.config), args.workload, args.bytes)
        elif args.action == 'serve-metrics': return serve_metrics(args.port, args.host_uid)
        else:
            value = config(args.config)
            if args.action == 'inspect': result = inspect(value)
            elif args.action == 'controller-ready':
                result = controller_ready(value)
                emit(result)
                # ExecCondition exit 1 skips an inapplicable unit without a failure.
                return 0 if result['status'] == 'CONFIGURED' else 1
            elif args.action == 'query': result = query(value['prometheus'], args.expression)
            elif args.action == 'route-plan':
                result = route_plan(value)
                if args.out: write(args.out, result)
            elif args.action == 'route-apply': result = route_apply(value, read(args.plan), args.state)
            elif args.action == 'loop':
                require(1 <= args.steps <= 120 and 30 <= args.interval <= 300 and args.steps*args.interval <= 3600,
                        'Loop bound: 1..120 steps, interval 30..300 seconds, at most one hour')
                path = Path(args.state); path.parent.mkdir(parents=True, exist_ok=True)
                memory_enabled=value.get('memory_loop',{}).get('enabled') is True
                work_enabled=value.get('memory_work',{}).get('enabled') is True
                kv_enabled=value.get('kv_work',{}).get('enabled') is True
                browser_enabled=value.get('browser_memory',{}).get('enabled') is True
                with memory_coordinator(args.apply and (memory_enabled or browser_enabled)),path.with_suffix('.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    result = read(path) if path.exists() else {}
                    require(not result or result.get('schema') == 'omc-ops-loop/1', 'Loop state schema')
                    deadline=time.monotonic()+min(3600,args.steps*args.interval)
                    for index in range(args.steps):
                        if time.monotonic()>=deadline:break
                        current=config(args.config)
                        require((current.get('memory_loop',{}).get('enabled') is True)==memory_enabled,'Memory activation changed; restart the existing controller')
                        require((current.get('memory_work',{}).get('enabled') is True)==work_enabled,'Work activation changed; restart the existing controller')
                        require((current.get('kv_work',{}).get('enabled') is True)==kv_enabled,'KV activation changed; restart the existing controller')
                        require((current.get('browser_memory',{}).get('enabled') is True)==browser_enabled,'Browser activation changed; restart the existing controller')
                        result = loop_step(current, result, path.with_suffix('.routing.json'), apply=args.apply,deadline=deadline)
                        write(path, result)
                        emit({'schema': 'omc-ops-loop-tick/1', 'status': result['status'], 'summary': result['history'][-1],
                              'decision': result['decision']['action'], 'state': str(path)})
                        if result['status'] == 'STOPPED_CONSECUTIVE_FAILURES' or (not (work_enabled or browser_enabled or result.get('pool_recovery')) and (result.get('memory_feedback') or {}).get('status','').startswith('STOPPED')): return 2
                        if index+1 < args.steps: time.sleep(max(0,min(args.interval,deadline-time.monotonic())))
                return 0
            else:
                require(1 <= args.steps <= 120 and 30 <= args.interval <= 300, 'Cycle bound: 1..120 steps, 30..300 seconds')
                require(args.steps*args.interval <= 3600, 'Cycle wall budget at most one hour')
                for index in range(args.steps):
                    result = route_plan(value)
                    if args.apply and result['status'] != 'HOLD_SATURATED': result = route_apply(value, result, args.state)
                    emit(result)
                    if index+1 < args.steps: time.sleep(args.interval)
                return 0
        emit(result); return 0
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        emit({'status': 'BLOCKED', 'reason': str(error)[:1000]}); return 2


if __name__ == '__main__':
    raise SystemExit(main())
