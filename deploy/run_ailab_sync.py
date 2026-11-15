#!/usr/bin/env python3
"""Check freshness, then admit one bounded import cycle through the native runner."""
import argparse
import json
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ailab_import import DEFAULT_CONFIG, GIB, Importer, atomic, init, lock, now, read
from scripts.ailab_runtime import control_state, failure_count, process_identity, supervise


def readiness(config, last, resume=False):
    admission=control_state(config)
    if not resume and failure_count(admission)>=3:
        return {'ready':False,'status':'PAUSED_AFTER_THREE_ADMISSION_FAILURES','reason':admission.get('reason')}
    identity=admission.get('process')
    if admission.get('status') in ('WAITING','RUNNING') and identity and process_identity(identity['pid'])==identity:
        return {'ready':False,'status':'COLLECTION_ALREADY_RUNNING','reason':admission.get('reason')}
    if not resume and last.get('consecutive_failures', 0) >= 3:
        return {'ready': False, 'status': 'PAUSED_AFTER_THREE_FAILURES'}
    if not resume and time.time() < last.get('next_due_epoch', 0):
        return {'ready': False, 'status': 'FRESH', 'next_due_epoch': last['next_due_epoch']}
    return {'ready': True, 'status': 'DUE'}


def phase_budgets(total):
    """Partition one admitted growth budget; stages cannot each claim its whole size."""
    if total<4*GIB:raise ValueError('AUTOMATION_GROWTH_BUDGET_TOO_SMALL')
    if total<8*GIB:
        # A retained-corpus refresh needs room for the registered ~0.75 GiB
        # database exports and changed worktrees. Initial acquisition still
        # uses the larger plan; no phase receives the full cycle allowance.
        result={'git_metadata_dependencies':GIB//2,'extras':GIB//4,
                'lfs':GIB//4,'assets':GIB//4,'current':GIB//8,'databases':GIB}
        result['worktrees']=total-sum(result.values())
        return result
    result={'git_metadata_dependencies':2*GIB,'extras':min(4*GIB,total//12),
            'lfs':min(8*GIB,total//12),'assets':min(32*GIB,total//12),
            'current':min(256*1024**2,total//48),'databases':min(4*GIB,total//6)}
    result['worktrees']=min(8*GIB,total-sum(result.values()))
    return result


def fit_refresh_budget(wanted,allocated,cap):
    """Plan less growth when retained versions leave less room; never raise a cap."""
    if not (type(wanted) is int and 8*GIB<=wanted<=64*GIB and type(allocated) is int and allocated>=0 and type(cap) is int and cap>0):
        raise ValueError('INVALID_PROJECT_BUDGET_OBSERVATION')
    usable=max(0,cap-allocated-512*1024**2)//GIB*GIB
    # The existing phase partition supports a 4 GiB incremental cycle. Do not
    # reserve an 8 GiB minimum when retained data leaves room for that cycle.
    # Native admission still charges every retained byte and the entire request.
    chosen=min(wanted,max(4*GIB,usable))
    return {'wanted_bytes':wanted,'planned_bytes':chosen,'allocated_bytes':allocated,'project_cap_bytes':cap,
            'fits_observed_headroom':allocated+chosen<=cap,'authority':'ADVISORY_ONLY_NATIVE_ADMISSION_REQUIRED'}


def observed_project_cap(policy,project,observation,*,at=None):
    """Use the native owner's effective cap; this observation grants no lease."""
    at=time.time() if at is None else at
    if (observation.get('schema')!='storage-jobs/v1' or observation.get('owner')!=policy['owner'] or
            type(observation.get('observed_epoch')) not in (int,float) or
            not 0<=at-observation['observed_epoch']<=30):
        raise ValueError('UNTRUSTED_OR_STALE_NATIVE_STORAGE_POLICY')
    caps=observation.get('project_storage_caps',{})
    if not isinstance(caps,dict):raise ValueError('INVALID_NATIVE_PROJECT_CAPS')
    cap=caps.get(project,observation.get('default_project_cap_bytes',policy['project_cap_bytes']))
    if type(cap) is not int or cap<=0:raise ValueError('INVALID_NATIVE_PROJECT_CAP')
    return cap


def refresh_budget_observation(config,wanted):
    try:
        policy=read('/etc/storage-guard/dev.json',{})
        root=Path(policy['managed_root']);project=Path(config['store']).relative_to(root).parts[0]
        if not re.fullmatch('[0-9a-f]{20}',project):raise ValueError('UNKNOWN_MANAGED_PROJECT')
        native=subprocess.run([str(Path.home()/'.local/bin/storage-guard'),'jobs'],
                              capture_output=True,text=True,check=True,timeout=15)
        if len(native.stdout)>2*1024**2:raise ValueError('NATIVE_STORAGE_OBSERVATION_BOUND')
        owner_observation=json.loads(native.stdout)
        cap=observed_project_cap(policy,project,owner_observation)
        bases=[root/project,*root.glob(project+'.lane-*')]
        if len(bases)>16 or any(p.is_symlink() for p in bases):raise ValueError('UNBOUNDED_OR_LINKED_PROJECT_LANES')
        total=0;started=time.monotonic()
        for path in bases:
            if not path.exists():continue
            if path.name!=project and not re.fullmatch(re.escape(project)+r'\.lane-[0-9a-f]{16}',path.name):raise ValueError('INVALID_PROJECT_LANE')
            remaining=90-(time.monotonic()-started)
            if remaining<=0:raise ValueError('PROJECT_OBSERVATION_DEADLINE')
            output=subprocess.run(['du','-sx','-B1',str(path)],capture_output=True,text=True,check=True,timeout=remaining).stdout
            total+=int(output.split()[0])
        return {**fit_refresh_budget(wanted,total,cap),'observed_at':now(),'project':project,
                'native_policy_config_sha256':owner_observation.get('config_sha256')}
    except (OSError,ValueError,KeyError,IndexError,TypeError,subprocess.SubprocessError) as error:
        from scripts.ailab_import import safe_error
        # Unknown accounting is never turned into free space or admission.
        return {'planned_bytes':wanted,'authority':'UNAVAILABLE_NATIVE_ADMISSION_REQUIRED','error':safe_error(error)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--resume', action='store_true', help='Clear the three-failure latch for this cycle')
    parser.add_argument('--sources-only', action='store_true')
    parser.add_argument('--ready', action='store_true', help='Read-only systemd condition; return 1 when no cycle should start')
    parser.add_argument('--runner', default=shutil.which('proxmox-scratch'), help='Exact installed native runner path')
    parser.add_argument('--cycle-bytes', type=int, default=64 * GIB, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if 'STORAGE_ARTIFACT_DIR' not in os.environ or args.ready:
        existing = read(DEFAULT_CONFIG, {})
        control_added=not existing.get('automation_control')
        if control_added:existing['automation_control']=str(DEFAULT_CONFIG.parent/'admission.json')
        last = read(Path(existing['store']) / 'automation.json', {}) if existing else {}
        decision = readiness(existing, last, args.resume)
        if args.ready or not decision['ready']:
            print(json.dumps(decision))
            return int(not decision['ready']) if args.ready else int(decision['status'] == 'PAUSED_AFTER_THREE_FAILURES')
        if not args.runner:
            raise SystemExit('Managed runner is required')
        # The native runner may refuse before the bulk child starts. Keep its
        # small control receipt beside the config, under a separate writer lock.
        if control_added and existing.get('store'):atomic(DEFAULT_CONFIG,existing)
        inventory = read(Path(existing['store']) / 'inventory.json', {'repos': []}) if existing else {'repos': []}
        missing_history = not inventory['repos'] or any(read(Path(existing['store']) / 'state' / f'{r["id"]}.json', {}).get('components', {}).get('history', {}).get('status') not in ('VERIFIED', 'EMPTY') for r in inventory['repos'])
        # Reserve for expected growth, rather than a permanent 64 GiB request
        # that would eventually prevent small refreshes under the project cap.
        if missing_history:
            budget = 64 * GIB
        else:
            from scripts.ailab_assets import asset_plan
            preview = Importer(existing)
            rows = asset_plan(preview)
            remaining_data = sum(max(0, x['bytes'] - x['acquired_bytes']) for x in rows
                                 if x['state'] in ('PENDING', 'PARTIAL') and x['pending_files'] > 0)
            remaining_lfs = sum(x['bytes'] for x in read(preview.root / 'lfs/index.json', {}).get('objects', {}).values() if x['status'] == 'PENDING')
            missing_metadata = any(preview.state(r)['components'].get(p, {}).get('status', 'NOT_COLLECTED') == 'NOT_COLLECTED'
                                   for r in inventory['repos'] for p in ('metadata', 'extras'))
            budget = 40 * GIB if missing_metadata else min(40 * GIB, max(12 * GIB, remaining_data + remaining_lfs + 8 * GIB))
            if not missing_metadata and remaining_data+remaining_lfs<2*GIB:
                advice=refresh_budget_observation(existing,budget)
                print(json.dumps({'growth_budget_observation':advice}),flush=True)
                existing['admission_plan']=advice;budget=advice['planned_bytes']
        command = [args.runner, 'run', 'omc-ailab-import', '--wait-seconds', '3600', '--timeout', '7200',
                   '--max-bytes', str(budget), '--ram-bytes', str(2 * GIB), '--', sys.executable, __file__, *sys.argv[1:], '--cycle-bytes', str(budget)]
        os.chdir(ROOT)
        return supervise(command,existing,resume=args.resume)
    init_args = argparse.Namespace(gateway='delltower', gh='/data/kjra/.local/bin/gh')
    config = init(DEFAULT_CONFIG, init_args)
    if not config.get('automation_control'):
        config['automation_control']=str(DEFAULT_CONFIG.parent/'admission.json')
        atomic(DEFAULT_CONFIG,config)
    cycle_path = Path(config['store']) / 'automation.json'
    cycle = read(cycle_path, {'consecutive_failures': 0})
    if args.resume:
        cycle['consecutive_failures'] = 0
    if cycle['consecutive_failures'] >= 3:
        print(json.dumps({'status': 'PAUSED_AFTER_THREE_FAILURES', 'state': str(cycle_path)}))
        return 1
    start = time.monotonic()
    if cycle.get('status') in ('COLLECTION_READY','COMPLETED_WITH_VISIBLE_GAPS'):
        cycle['last_success_at']=cycle.get('finished_at')
    cycle.pop('error', None)
    cycle.pop('error_detail', None)
    cycle.update(started_at=now(), status='RUNNING')
    atomic(cycle_path, cycle)
    try:
        if not config.get('graph_python'):
            subprocess.run([sys.executable, str(ROOT / 'deploy/install_ailab_tools.py')], check=True)
            config = read(DEFAULT_CONFIG)
        importer = Importer(config)
        budgets=phase_budgets(args.cycle_bytes)
        importer.extras_remaining = budgets['extras']
        with lock(DEFAULT_CONFIG):
            print(json.dumps(importer.catalog()), flush=True)
            result = {}
            # Native Git packs acquire ALL branches/history before slow NFS
            # per-file materialization. Search can read the verified packs.
            phases = ['source'] if args.sources_only else ['history', 'metadata', 'extras']
            for phase in phases:
                remaining = int(6000 - (time.monotonic() - start))
                if remaining < 60:
                    break
                result[phase] = importer.sync([phase], deadline=remaining, fresh_for=6 * 3600)
                if result[phase]['status'] == 'STOPPED_AFTER_THREE_CONSECUTIVE_FAILURES':
                    raise RuntimeError(phase + ' acquisition stopped after three consecutive failures')
                if phase in ('source', 'history'):
                    importer.assets()
                if phase == 'history':
                    from scripts.ailab_lfs import collect
                    result['lfs'] = collect(importer, budget=budgets['lfs'], retry_failed=False)
                    from scripts.ailab_dependencies import collect as collect_dependencies
                    result['dependencies'] = collect_dependencies(importer)
                if result[phase]['status'] == 'TIME_BUDGET':
                    break
            if not args.sources_only and time.monotonic() - start < 6300:
                from scripts.ailab_assets import fetch_assets
                data_budget = budgets['assets']
                result['assets'] = fetch_assets(importer, budget=data_budget, deadline=max(60, int(6600 - (time.monotonic() - start))))
                if time.monotonic()-start<6800:
                    from scripts.ailab_current import capture_current
                    result['current_captures'] = capture_current(importer,budget=budgets['current'])
                if config.get('collect_worktrees') and time.monotonic()-start<3600:
                    from scripts.ailab_worktrees import census, collect
                    result['worktree_census']=census(importer)
                    result['worktrees']=collect(importer,budget=budgets['worktrees'])
                if config.get('collect_databases') and time.monotonic()-start<4800:
                    from scripts.ailab_databases import census, collect
                    result['database_census']=census(importer)
                    result['databases']=collect(importer,budget=budgets['databases'])
                if (config.get('collect_worktrees') or config.get('collect_databases')) and time.monotonic()-start<5400:
                    from scripts.ailab_verify import verify_local_captures
                    result['local_verification']=verify_local_captures(importer)
                from scripts.ailab_verify import snapshot_signature, verify_store
                previous=read(importer.root/'verification.json',{})
                if previous.get('signature')!=snapshot_signature(importer) or previous.get('status')!='VERIFIED':
                    remaining=int(6800-(time.monotonic()-start))
                    if remaining>60:
                        result['verification']=verify_store(importer,deadline=remaining)
        subprocess.run([config['graph_python'], str(ROOT / 'cli.py'), 'import', 'graph', 'export'], check=True)
        subprocess.run([config['graph_python'], str(ROOT / 'cli.py'), 'import', 'graph', 'check'], check=True)
        summary = importer.status()
        summary.pop('gaps')
        pending = any(summary['components'][phase].get('NOT_COLLECTED', 0) for phase in phases)
        from scripts.ailab_assets import asset_plan
        pending = pending or any(x['state'] in ('PENDING', 'PARTIAL') and x['pending_files'] > 0 and any(v['bytes'] <= 32 * GIB for v in x['files'].values()) for x in asset_plan(importer))
        pending = pending or any(x['status'] == 'PENDING' for x in read(importer.root / 'lfs/index.json', {}).get('objects', {}).values())
        from scripts.ailab_coverage import coverage
        acceptance=coverage(importer)
        cycle.update(status='COLLECTION_READY' if acceptance['snapshot_ready'] else 'COMPLETED_WITH_VISIBLE_GAPS',
                     coverage=acceptance, finished_at=now(), result=result, consecutive_failures=0,
                     needs_backfill=pending, next_due_epoch=time.time() + (15 * 60 if pending else 6 * 3600))
        cycle['last_success_at']=cycle['finished_at']
        atomic(cycle_path, cycle)
        cycle['coverage']=coverage(importer)
        atomic(cycle_path,cycle)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        from scripts.ailab_import import safe_error
        cycle.update(status='FAILED', finished_at=now(), error=type(exc).__name__, error_detail=safe_error(exc),
                     consecutive_failures=cycle['consecutive_failures'] + 1)
        atomic(cycle_path, cycle)
        raise


if __name__ == '__main__':
    raise SystemExit(main())
