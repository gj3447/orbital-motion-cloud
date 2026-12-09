"""D05: run one fixed HOH workload on a chosen physical route and time it end to end.

HOH owns the package (its candidate, verifier and check IDs); this module imports
HOH's package() read-only and refuses any archive other than the pinned one. OMC
owns staging, placement, execution and collection, so those happen here. One
budget ledger bounds every attempt across routes; an uncertain run is reconciled,
never retried.
"""
import argparse
import base64
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner,launch_phases

PROGRAM='hoh-feedback-browser'
MEMORY_BYTES=3 * 1024**3
PHASES=('stage','execute','collect','total')
PINNED_ARCHIVE='4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5'
AREA=ROOT/'.local/d05'
# Pre-registered on 2026-11-22 before any result was read: A-B-B-A plus one excluded
# warm-up on the candidate, inside the research rule's 8 runs / 1,800 seconds.
BUDGET={'maxAttempts':5,'maxSecondsEach':1200,'maxTotalSeconds':1800}
# The first ledger was opened with this budget; it may only be narrowed into BUDGET.
FIRST_BUDGET={'maxAttempts':3,'maxSecondsEach':1200,'maxTotalSeconds':3600}
THRESHOLD={'design':'A-B-B-A','baseline':'windows-metahumo-wsl','candidate':'inspect-eval-01',
           'warmup':'d05-eval-20261122-01','metric':'coordinator total seconds of a PASS run (stage to verified collection)',
           'minGainSeconds':0.005,'minGainFraction':0.10,'requeryGapSeconds':0.0,
           'adopt':'both pairs pass','otherwise':'HOLD baseline; negative gains are kept',
           'source':'THE_GREAT_FLOW research omc-rebalancing-evaluation-20261121 HOW_TO step 4'}
SETTLED={'SUCCEEDED','FAILED','CANCELLED'}
# Round 2, pre-registered on 2026-11-22 before any of its runs: after the VM's TMPDIR moved
# to NVMe, the same rule on A-B-B-A with warm caches and no excluded warm-up.
BUDGET2={'maxAttempts':4,'maxSecondsEach':1200,'maxTotalSeconds':1800}
THRESHOLD2={**THRESHOLD,'warmup':None,'order':['d05-r2-wsl-01','d05-r2-eval-01','d05-r2-eval-02','d05-r2-wsl-02']}
WSL_ROUTE = THRESHOLD['baseline']
WSL_CALIBRATION = {'design':'FIXED_ROUTE_CALIBRATION', 'baseline':WSL_ROUTE,
                   'order':['wsl-cal-20261123-01','wsl-cal-20261123-02']}
WSL_BUDGET = {'maxAttempts':2, 'maxSecondsEach':1200, 'maxTotalSeconds':2400}
ROUNDS={'1':{'ledger':'ledger.json','budget':BUDGET,'threshold':THRESHOLD},
        '2':{'ledger':'round-2-ledger.json','budget':BUDGET2,'threshold':THRESHOLD2},
        '3':{'ledger':'wsl-calibration-20261123.json','budget':WSL_BUDGET,'threshold':WSL_CALIBRATION}}


def digest(data):return hashlib.sha256(data).hexdigest()


def timing_residual(predicted, actual):
    """Signed coordinator error in seconds. Positive values mean the job took longer."""
    for timing in (predicted, actual):
        launch.require(isinstance(timing, dict) and set(timing) == set(PHASES) and
                       all(type(v) in (int,float) and math.isfinite(v) and v >= 0 for v in timing.values()),
                       'Expected stage, execute, collect and total seconds')
    return {phase: round(actual[phase] - predicted[phase], 3) for phase in PHASES}


def timing_profile_digest(profile, physical_host_uid):
    """Bind audited execution parameters to the registered physical route."""
    launch.require(isinstance(profile, dict) and profile and isinstance(physical_host_uid, str)
                   and physical_host_uid.startswith('host:'), 'Missing execution profile or physical host')
    return launch.digest({'execution':profile, 'physical_host_uid':physical_host_uid})


def phase_attestation(record, observed, profile):
    """Bind coordinator phase durations to the audited HOH evidence they require.

    The feedback verifier runs within the owner execution phase.  It has no
    separately measured duration, so this record never invents one.  Collection
    finishes only after feedback_evidence has checked the recovered artifacts.
    """
    timing = record.get('coordinatorSeconds')
    launch.require(profile is not None, 'Phase attestation needs an execution profile')
    timing_residual(timing, timing)
    launch.require(observed.get('status') == 'HISTORICAL_VERIFIED' and
                   observed.get('run_id') == record.get('runId') and
                   observed.get('execution_profile') == profile,
                   'Phase attestation audit differs from execution profile')
    return {
        'schema': 'omc-d05-phase-attestation/1',
        'profile_sha256': timing_profile_digest(profile, record['physicalHost']),
        'physical_host_uid': record['physicalHost'],
        'coordinator_seconds': dict(timing),
        'verification': {
            'status': 'ATTESTED_IN_OWNER_EXECUTION',
            'auditor_status': observed['status'],
            'artifact_count': observed.get('artifact_count'),
            'artifact_bytes': observed.get('artifact_bytes'),
        },
        'audit_sha256': launch.digest({
            'run_id': observed['run_id'],
            'host_uid': observed['host_uid'],
            'archive_sha256': observed['archive_sha256'],
            'candidate_digest': observed['candidate_digest'],
            'native_elapsed_seconds': observed['native_elapsed_seconds'],
            'execution_profile': profile,
        }),
        'scope': ('Stage and collection are coordinator durations. The HOH verifier executes inside owner '
                  'execution and collection is accepted only after its artifact audit.'),
    }


def reserve(ledger, key, node, archive, *, settled, budget=BUDGET):
    """Admit one attempt under the shared budget. settled maps runId -> elapsed seconds or None."""
    if budget==BUDGET and ledger['budget']==FIRST_BUDGET and len(ledger['attempts'])<=BUDGET['maxAttempts']:ledger['budget']=dict(BUDGET)
    launch.require(ledger['budget']==budget,'Comparison budget changed')
    for row in ledger['attempts']:
        if row['runId']==key:
            launch.require(row['node']==node and row['archiveSha256']==archive,'Existing attempt input changed')
            return ledger
    # A run still in flight or uncertain must be reconciled before another starts.
    launch.require(all(settled.get(r['runId']) is not None for r in ledger['attempts']),'Reconcile the previous attempt first')
    spent=sum(settled[r['runId']] for r in ledger['attempts'])
    launch.require(len(ledger['attempts'])<budget['maxAttempts'],'Comparison attempts exhausted')
    launch.require(spent+budget['maxSecondsEach']<=budget['maxTotalSeconds'],'Comparison seconds exhausted')
    ledger['attempts'].append({'runId':key,'node':node,'archiveSha256':archive})
    return ledger


def decide(runs, threshold=THRESHOLD):
    """Apply the pre-registered rule to attempt records keyed by runId; never sees a threshold it chose."""
    THRESHOLD=threshold
    order=[r for r in runs if r['runId']!=THRESHOLD['warmup']]
    launch.require([r['node'] for r in order]==['windows-metahumo-wsl','inspect-eval-01','inspect-eval-01','windows-metahumo-wsl'],'A-B-B-A order required')
    if THRESHOLD.get('order'):launch.require([r['runId'] for r in order]==THRESHOLD['order'],'Pre-registered run order differs')
    launch.require(all(r['status']=='SUCCEEDED' and r['taskState']=='PASS' for r in order),'Every counted run must pass its output check')
    pairs=[]
    for a,b in ((order[0],order[1]),(order[3],order[2])):
        base=a['coordinatorSeconds']['total'];cand=b['coordinatorSeconds']['total']
        raw=base-cand;conservative=raw-THRESHOLD['requeryGapSeconds']
        ok=conservative>=THRESHOLD['minGainSeconds'] and conservative>=THRESHOLD['minGainFraction']*base
        pairs.append({'baseline':a['runId'],'candidate':b['runId'],'baselineSeconds':base,'candidateSeconds':cand,
                      'rawGainSeconds':round(raw,3),'conservativeGainSeconds':round(conservative,3),'gainFraction':round(raw/base,4),'passes':ok})
    return {'threshold':THRESHOLD,'pairs':pairs,'decision':'ADOPT_CANDIDATE' if all(p['passes'] for p in pairs) else 'HOLD_BASELINE'}


def verified_runs(runs, ledger, catalog, threshold, budget, *, package=None,
                  auditor=None, run_root=None, artifacts_root=None, fixed_route=None):
    """Bind a completed comparison to the owner receipts it is allowed to use."""
    from scripts import feedback_evidence
    auditor = feedback_evidence.audit if auditor is None else auditor
    run_root = launch.DEFAULT.parent / 'runs' if run_root is None else Path(run_root)
    artifacts_root = AREA / 'artifacts' if artifacts_root is None else Path(artifacts_root)
    order = threshold.get('order')
    launch.require(isinstance(order, list) and len(order) == (2 if fixed_route else 4),
                   'This comparison round has no complete fixed order')
    launch.require(isinstance(ledger, dict) and set(ledger) == {'budget','attempts'} and ledger['budget'] == budget,
                   'Comparison ledger budget changed')
    attempts = ledger['attempts']
    launch.require(isinstance(attempts, list) and len(attempts) == len(order), 'Comparison ledger is incomplete')
    launch.require([row.get('runId') for row in attempts if isinstance(row, dict)] == order and
                   all(isinstance(row, dict) and set(row) == {'runId','node','archiveSha256'} and
                       row['archiveSha256'] == PINNED_ARCHIVE for row in attempts), 'Comparison ledger identity changed')
    launch.require(isinstance(runs, list) and len(runs) == len(order) and
                   all(isinstance(row, dict) and row.get('runId') == key for row,key in zip(runs,order)),
                   'Comparison records differ from the ledger')
    package = hoh_package if package is None else package
    metadata, _ = package()
    candidate = metadata.get('candidateDigest')
    launch.require(isinstance(candidate, str) and re.fullmatch(r'[a-f0-9]{64}', candidate), 'HOH candidate digest missing')
    verified = []
    for attempt, record in zip(attempts, runs):
        launch.require(isinstance(record, dict) and record.get('schema') == 'omc-d05-attempt/1' and
                       record.get('runId') == attempt['runId'] and record.get('node') == attempt['node'] and
                       record.get('archiveSha256') == PINNED_ARCHIVE and record.get('candidateDigest') == candidate,
                       'Comparison record identity changed')
        launch.require(record.get('status') == 'SUCCEEDED' and record.get('taskState') == 'PASS' and
                       type(record.get('nativeElapsedSeconds')) in (int,float) and
                       math.isfinite(record['nativeElapsedSeconds']) and record['nativeElapsedSeconds'] > 0,
                       'Comparison record is not a completed positive-duration pass')
        timing = record.get('coordinatorSeconds')
        launch.require(isinstance(timing, dict) and set(timing) == {'stage','execute','collect','total'} and
                       all(type(x) in (int,float) and math.isfinite(x) and x >= 0 for x in timing.values()),
                       'Comparison coordinator duration is invalid')
        # Each of the three phases and the total is independently rounded to milliseconds.
        phase_total = sum(timing[k] for k in ('stage','execute','collect'))
        launch.require(timing['total'] > 0 and round(abs(timing['total'] - phase_total), 6) <= 0.002,
                       'Comparison total differs from its phases')
        node = catalog['nodes'].get(attempt['node'])
        launch.require(isinstance(node, dict) and isinstance(record.get('physicalHost'), str) and
                       record['physicalHost'] and record['physicalHost'] == node.get('physical_host_uid'),
                       'Comparison physical host changed')
        observed = auditor(run_root / attempt['runId'], artifacts_root / attempt['runId'])
        launch.require(observed.get('status') == 'HISTORICAL_VERIFIED' and observed.get('run_id') == attempt['runId'] and
                       observed.get('host_uid') == node.get('uid') and observed.get('archive_sha256') == PINNED_ARCHIVE and
                       observed.get('candidate_digest') == candidate and observed.get('native_elapsed_seconds') == record['nativeElapsedSeconds'],
                       'Owner evidence differs from comparison record')
        profile = observed.get('execution_profile')
        if profile is not None:
            launch.require(profile['revision'] == metadata['baseCommit'] and
                           profile['runtime_lock_sha256'] == metadata['files']['browser-runtime/package-lock.json'],
                           'Comparison revision or runtime lock differs from current HOH input')
            expected_input = {'archive_sha256': PINNED_ARCHIVE, 'revision': metadata['baseCommit']}
            launch.require(profile['input_sha256'] == launch.digest(expected_input),
                           'Comparison execution input differs from the fixed HOH request')
        verified.append({**record, 'execution_profile': profile,
                         'phase_attestation': (phase_attestation(record, observed, profile)
                                               if profile is not None else None)})
    if fixed_route:
        launch.require(all(row['node'] == fixed_route for row in verified), 'Calibration route changed')
    else:
        launch.require(len({row['physicalHost'] for row in verified}) == 2, 'Comparison needs two physical hosts')
    return verified


def route_timing(catalog, route, samples):
    """Backtest on the later same-route run; forecast only for a compatible registration."""
    first, later = samples
    history = [first['runId'], later['runId']]
    result = {'source_runs': history, 'retrospective': None, 'forecast_seconds': None}
    profile = first['execution_profile']
    if profile is None or later['execution_profile'] is None:
        return {**result, 'status':'PROFILE_UNAVAILABLE'}
    if profile != later['execution_profile']:
        return {**result, 'status':'MIXED_HISTORICAL_PROFILES'}
    attestations = [sample.get('phase_attestation') for sample in samples]
    if any(attestation is None for attestation in attestations):
        return {**result, 'status':'PHASE_ATTESTATION_UNAVAILABLE'}
    if any(attestation.get('schema') != 'omc-d05-phase-attestation/1' or
           attestation.get('profile_sha256') != timing_profile_digest(profile, sample['physicalHost'])
           for sample, attestation in zip(samples, attestations)):
        return {**result, 'status':'PHASE_ATTESTATION_MISMATCH'}
    starts = [sample.get('startedAtEpoch') for sample in samples]
    if not all(type(t) in (int,float) and math.isfinite(t) and t > 0 for t in starts):
        return {**result, 'status':'HISTORICAL_TIME_UNAVAILABLE'}
    previous, actual = (attestation['coordinator_seconds'] for attestation in attestations)
    if starts[0] + previous['total'] > starts[1]:
        return {**result, 'status':'HISTORICAL_RUNS_OVERLAP'}
    result['retrospective'] = {
        'predicted_from_run': history[0], 'evaluated_run': history[1],
        'predicted_seconds': previous, 'actual_seconds': actual,
        'actual_minus_predicted_seconds': timing_residual(previous, actual),
    }
    node = catalog['nodes'][route]
    program = catalog['programs'][PROGRAM]
    if node.get('disk_request_version') != 1 or type(node.get('max_run_bytes')) is not int:
        return {**result, 'status':'CURRENT_DISK_BOUND_UNAVAILABLE'}
    current = {
        'host_uid': node['uid'], 'policy_sha256': node['policy_sha256'],
        'runner_sha256': node['runner_sha256'], 'python_sha256': node['python_sha256'],
        'program_sha256': launch.digest(program),
        'execution_binding_sha256': launch.execution_binding(catalog, PROGRAM, route),
        'memory_bytes': MEMORY_BYTES, 'timeout_seconds': program['timeout_seconds'],
        'disk_bytes': min(program['max_disk_bytes'], node['max_run_bytes']),
    }
    result['changed_fields'] = sorted(key for key, value in current.items() if profile.get(key) != value)
    result['profile_sha256'] = timing_profile_digest(profile, first['physicalHost'])
    result['physical_host_uid'] = first['physicalHost']
    if result['changed_fields']:
        return {**result, 'status':'PROFILE_CHANGED'}
    result['forecast_seconds'] = {p:round(median((previous[p], actual[p])), 3) for p in PHASES}
    return {**result, 'status':'MATCHED', 'phase_attestations': attestations}


def next_plan(runs, ledger, catalog, threshold=THRESHOLD, budget=BUDGET, planner=launch.plan, **verification):
    """Consume one settled comparison when planning the next identical HOH job.

    The comparison only chooses the route.  The existing launcher still makes
    the fresh owner-admission observation and creates no reservation for this
    read-only planning call.
    """
    runs = verified_runs(runs, ledger, catalog, threshold, budget, **verification)
    decision = decide(runs, threshold)
    routes = {}
    for route in (threshold['baseline'], threshold['candidate']):
        node = catalog['nodes'][route]
        launch.require(node.get('authority') == 'Dimension Walker' and node.get('adapter') == 'cluster-job',
                       'Comparison requires a personal cluster owner')
        routes[route] = route_timing(catalog, route, [row for row in runs if row['node'] == route])
    current = decision['decision'] if all(r['status']=='MATCHED' for r in routes.values()) else 'HOLD_UNCALIBRATED'
    selected = threshold['candidate'] if current == 'ADOPT_CANDIDATE' else threshold['baseline']
    value = planner(catalog, PROGRAM, MEMORY_BYTES, on=selected)
    launch.require(isinstance(value, dict) and value.get('program') == PROGRAM and
                   ((value.get('status') == 'READY' and value.get('selected') == selected) or
                    (value.get('status') == 'WAITING' and value.get('selected') is None)),
                   'Next plan program or destination mismatch')
    return {'schema':'omc-d05-next-plan/1', 'status':value.get('status'),
            'selection':{'decision':current, 'historical_decision':decision['decision'], 'route':selected,
                         'measurement_applicable':current != 'HOLD_UNCALIBRATED',
                         'source_runs':[row['runId'] for row in runs], 'pairs':decision['pairs']},
            'timing_feedback':{'method':'PER_ROUTE_PHASE_MEDIAN', 'unit':'seconds',
                               'scope':'Coordinator stage through verified collection, warm-cache round 2',
                               'routes':routes},
            'plan':value,
            'scope':'READ_ONLY_NEXT_ASSIGNMENT_PLAN; owner admission is refreshed and no job is submitted'}


def plan_from_round_two(catalog, *, run_root=None):
    """Use the pre-registered comparison from the owner's local evidence store."""
    spec = ROUNDS['2']
    ledger = launch.load(AREA / spec['ledger'])
    runs = [launch.load(AREA / (key + '.json')) for key in spec['threshold']['order']]
    return next_plan(runs, ledger, catalog, spec['threshold'], spec['budget'], run_root=run_root)


def validation_catalog(catalog):
    """Enforce the smaller per-job scratch cap used for this three-run WSL study."""
    effective = copy.deepcopy(catalog)
    program = effective['programs'][PROGRAM]
    program['max_disk_bytes'] = min(program['max_disk_bytes'], 1024**3)
    return effective


def plan_from_wsl_calibration(catalog):
    catalog = validation_catalog(catalog)
    node = catalog['nodes'][WSL_ROUTE]
    launch.require(node['authority'] == 'Dimension Walker' and node['adapter'] == 'cluster-job',
                   'Personal WSL owner required')
    ledger = launch.load(AREA / ROUNDS['3']['ledger'])
    runs = [launch.load(AREA / (key + '.json')) for key in WSL_CALIBRATION['order']]
    samples = verified_runs(runs, ledger, catalog, WSL_CALIBRATION, WSL_BUDGET, fixed_route=WSL_ROUTE)
    timing = route_timing(catalog, WSL_ROUTE, samples)
    matched = timing['status'] == 'MATCHED'
    plan = launch.plan(catalog, PROGRAM, MEMORY_BYTES, on=WSL_ROUTE)
    return {'schema':'omc-d05-next-plan/1', 'status':plan['status'], 'plan':plan,
            'selection':{'route':WSL_ROUTE, 'decision':'FIXED_ROUTE_CALIBRATED' if matched else 'HOLD_UNCALIBRATED',
                         'measurement_applicable':matched, 'cross_route_comparison':False,
                         'source_runs':list(WSL_CALIBRATION['order'])},
            'timing_feedback':{'method':'PER_ROUTE_PHASE_MEDIAN', 'unit':'seconds',
                               'routes':{WSL_ROUTE:timing}, 'scope':'Fixed WSL calibration, coordinator stage through collection'},
            'scope':'Read-only forecast for a single fixed route'}


def hoh_package():
    path=ROOT.parent/'HOH/scripts/feedback-cluster.py'
    spec=importlib.util.spec_from_file_location('hoh_feedback_cluster',path);module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    metadata,files,emit=module.package('verify')
    raw=io.BytesIO();emit(raw)
    launch.require(digest(raw.getvalue())==PINNED_ARCHIVE,'HOH candidate drifted from the pinned archive')
    return metadata,emit


def owner_python(node, code, timeout):
    from deploy.upgrade_cluster_archive import owner_command
    return subprocess.run(owner_command(node,code),capture_output=True,timeout=timeout)


def pressure(node):
    r=owner_python(node,"print(open('/proc/pressure/memory').read())",30)
    return r.stdout.decode(errors='replace').strip() if r.returncode==0 else None


def collect(node, value):
    """Fetch the run's artifacts through the owner's installed worker and check each byte."""
    suffix='' if value['node']=='windows-metahumo-wsl' else '-'+value['node']
    worker=(ROOT/'..'/'HOH/scripts/feedback-cluster-worker.py').resolve()
    installed=json.loads((launch.DEFAULT.parent/('feedback-install-'+digest(worker.read_bytes())+suffix+'.json')).read_text())
    code=("import runpy,sys;sys.argv=[%r,'collect',%r,%r];runpy.run_path(%r,run_name='__main__')"
          %(installed['worker'],node['config'],value['run_id'],installed['worker']))
    wire=owner_python(node,code,90)
    launch.require(wire.returncode==0 and len(wire.stdout)<=12*1024**2,'Artifact collection failed: '+wire.stderr.decode(errors='replace')[-500:])
    payload=json.loads(wire.stdout)
    launch.require(payload['key']==value['run_id'] and payload['archiveSha256']==value['owner_receipt']['archive_sha256'],'Collected execution identity')
    launch.require(payload['result']==value['owner_receipt']['task_result'],'Collected result differs from native receipt')
    expected={x['name']:x for x in payload['result']['artifacts']}
    launch.require(set(payload['files'])==set(expected),'Artifact coverage')
    target=AREA/'artifacts'/value['run_id'];target.mkdir(parents=True,exist_ok=True)
    for name,encoded in payload['files'].items():
        launch.require(re.fullmatch(r'feedback-[a-z-]+\.(json|png|zip)',name),'Artifact path')
        data=base64.b64decode(encoded,validate=True)
        launch.require(len(data)==expected[name]['bytes'] and digest(data)==expected[name]['sha256'],'Artifact byte mismatch')
        (target/name).write_bytes(data)
    (target/'result.json').write_text(json.dumps(payload['result'],indent=2))
    return {'directory':str(target),'files':sorted(expected),'bytes':sum(x['bytes'] for x in expected.values())}


def settled_seconds(runs):
    out={}
    for path in runs.glob('*/run.json'):
        value=json.loads(path.read_text());receipt=value.get('owner_receipt') or {}
        if value.get('status') in {'SUCCEEDED','FAILED'} and receipt.get('status') in SETTLED:
            out[value['run_id']]=receipt.get('elapsed_seconds')
    return out


def replayed_attempt(key, node_name, node, ledger, runs, round_name):
    """Return a preserved terminal sample, or a safe state for an unfinished one.

    D05 measurements are immutable observations.  A launcher's idempotent replay
    is evidence retrieval, not another timed attempt, so it must never overwrite
    the original phase timings.
    """
    attempt = [row for row in ledger['attempts'] if row.get('runId') == key]
    run_path = runs / key / 'run.json'
    sample_path = AREA / (key + '.json')
    for name, spec in ROUNDS.items():
        if name == round_name:
            continue
        other_path = AREA / spec['ledger']
        if other_path.exists():
            other = launch.load(other_path)
            launch.require(all(row.get('runId') != key for row in other.get('attempts', [])),
                           'Existing launch belongs to another comparison round')
    launch.require(not run_path.is_symlink() and not sample_path.is_symlink(), 'Comparison evidence path changed')
    if attempt or run_path.exists() or sample_path.exists():
        launch.require(len(attempt) == 1 and attempt[0].get('node') == node_name and
                       attempt[0].get('archiveSha256') == PINNED_ARCHIVE,
                       'Existing launch is not bound to this comparison ledger')
    if not run_path.exists() and not sample_path.exists():
        return None  # No launcher intent; an interrupted package/stage can resume under the same ID.
    owner = launch.load(run_path) if run_path.exists() else {}
    sample = launch.load(sample_path) if sample_path.exists() else {}
    request = owner.get('request', {})
    if owner:
        launch.require(owner.get('run_id') == key and request.get('program') == PROGRAM and
                       request.get('on') == node_name and request.get('memory') == MEMORY_BYTES and
                       request.get('input_present') is True, 'Original launch request differs')
    if sample:
        launch.require(sample.get('schema') == 'omc-d05-attempt/1' and sample.get('runId') == key and
                       sample.get('node') == node_name and sample.get('archiveSha256') == PINNED_ARCHIVE and
                       isinstance(sample.get('candidateDigest'), str) and launch.SHA.fullmatch(sample['candidateDigest']),
                       'Stored measurement identity differs')
    if owner.get('status') == 'WAITING':
        plan = owner.get('plan') or {}
        preplan_wait = (plan.get('status') == 'WAITING' and plan.get('selected') is None and not owner.get('node'))
        launch.require((owner.get('execution_started') is False or
                        (preplan_wait and 'execution_started' not in owner)) and owner.get('owner_receipt') is None and
                       (not sample or sample.get('status') == 'WAITING'), 'Ambiguous prestart evidence')
        return None
    if not owner or not sample or owner['status'] not in SETTLED or sample.get('status') not in SETTLED:
        return {'schema':'omc-d05-attempt-replay/1', 'runId':key, 'node':node_name,
                'status':'RECONCILE_REQUIRED', 'replayed':True,
                'reason':'Existing attempt has incomplete local evidence or an uncertain launch'}
    launch.require(owner.get('node') == node_name and owner.get('execution_host_uid') == node['uid'] and
                   owner.get('execution_owner') == 'cluster-job', 'Existing execution host differs')
    receipt = owner.get('owner_receipt')
    terminal_states = {'SUCCEEDED': {'SUCCEEDED'}, 'FAILED': {'FAILED','CANCELLED'}, 'CANCELLED': {'CANCELLED'}}
    launch.require(isinstance(receipt, dict) and receipt.get('status') in SETTLED and
                   receipt['status'] in terminal_states[owner['status']] and
                   receipt.get('key') == key and receipt.get('archive_sha256') == PINNED_ARCHIVE and
                   receipt.get('host_uid') == node.get('uid') and receipt.get('task') == 'feedback-browser' and
                   receipt.get('input_sha256') == request.get('input_sha256'),
                   'Terminal launch lacks a settled owner receipt')
    task = receipt.get('task_result')
    if task is None:
        launch.require(owner['status'] != 'SUCCEEDED' and sample.get('taskState') is None,
                       'Terminal receipt lacks a recorded task result')
    else:
        launch.require(isinstance(task, dict) and task.get('archiveSha256') == PINNED_ARCHIVE and
                       task.get('candidateDigest') == sample['candidateDigest'] and
                       task.get('state') == sample.get('taskState'),
                       'Terminal receipt differs from the stored D05 measurement')
    launch.require(sample.get('status') == owner['status'], 'Stored measurement differs from terminal launch state')
    return {**sample, 'replayed':True, 'performance_sample_reused':owner['status']=='SUCCEEDED' and sample.get('taskState')=='PASS',
            'owner_effect':'NONE_REPLAYED_TERMINAL_RUN'}


def execute_reserved_attempt(key, node_name, catalog, runs, metadata, emit):
    node = catalog['nodes'][node_name]
    before=pressure(node);start=time.monotonic();wall=time.time()
    body=json.dumps({'archive_sha256':PINNED_ARCHIVE,'revision':metadata['baseCommit']},sort_keys=True,separators=(',',':')).encode()
    stage, stage_observation = launch_phases.stage_for_run(catalog, PROGRAM, node_name, key, body, emit, AREA,
                                                          external_artifacts=True)
    staged=time.monotonic()
    request=AREA/(key+'.input.json')
    if request.exists():launch.require(request.read_bytes()==body,'Run input changed')
    else:request.write_bytes(body)
    value=launch.run(catalog,PROGRAM,runs,key,request,memory=MEMORY_BYTES,on=node_name,archive_stage=stage_observation)
    if value.get('replayed'):
        return {'schema':'omc-d05-attempt-replay/1', 'runId':key, 'node':node_name,
                'status':'RECONCILE_REQUIRED', 'replayed':True,
                'reason':'Native run was already handled without a preserved D05 sample',
                'next':'Use the existing OMC launch show/reconcile and feedback artifact paths before another D05 call.'}
    executed=time.monotonic()
    receipt=value.get('owner_receipt') or {}
    with launch_phases.external_collection(runs, value):
        collected=collect(node,value) if receipt.get('task_result') else None
    end=time.monotonic();after=pressure(node)
    task=receipt.get('task_result') or {}
    record={'schema':'omc-d05-attempt/1','runId':key,'node':node_name,'physicalHost':node['physical_host_uid'],
            'startedAtEpoch':wall,'status':value['status'],'reason':value.get('reason'),
            'archiveSha256':PINNED_ARCHIVE,'candidateDigest':metadata['candidateDigest'],
            'coordinatorSeconds':{'stage':round(staged-start,3),'execute':round(executed-staged,3),'collect':round(end-executed,3),'total':round(end-start,3)},
            'nativeElapsedSeconds':receipt.get('elapsed_seconds'),'peakSampledBytes':receipt.get('peak_sampled_bytes'),
            'taskState':task.get('state'),'browserChecks':task.get('browserChecks'),'focusedTests':task.get('focusedTests'),'typecheck':task.get('typecheck'),
            'memoryPressureBefore':before,'memoryPressureAfter':after,'collected':collected,
            'scope':'ONE_ATTEMPT_ON_ONE_ROUTE; not a placement-gain claim by itself'}
    launch.atomic(AREA/(key+'.json'),record)
    return record


def run(key, node_name, round_name='1'):
    launch.token(key);AREA.mkdir(parents=True,exist_ok=True);spec=ROUNDS[round_name]
    if spec['threshold'].get('order'):launch.require(key in spec['threshold']['order'],'Run ID is not in the pre-registered order')
    c=launch.validate(launch.load(launch.DEFAULT))
    if round_name == '3':
        launch.require(node_name == WSL_ROUTE, 'Calibration requires the registered WSL route')
        c = validation_catalog(c)
    node=c['nodes'][node_name]
    launch.require(node_name in c['programs'][PROGRAM]['profiles'],'Route has no profile for this program')
    launch.require(node['authority']=='Dimension Walker' and node.get('physical_host_uid'),'Personal route with a known physical host')
    runs=launch.DEFAULT.parent/'runs'
    ledger_path=AREA/spec['ledger']
    with launch.run_lock(AREA / ('.attempt-' + key + '.lock')), ledger_path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        ledger=json.loads(ledger_path.read_text()) if ledger_path.exists() else {'budget':spec['budget'],'attempts':[]}
        if round_name == '3':
            ids = [row['runId'] for row in ledger['attempts']]
            if key not in ids:
                launch.require(ids + [key] == WSL_CALIBRATION['order'][:len(ids)+1],
                               'Calibration attempts must start in the registered order')
        replay=replayed_attempt(key,node_name,node,ledger,runs,round_name)
        if replay is not None:return replay
        ledger=reserve(ledger,key,node_name,PINNED_ARCHIVE,settled=settled_seconds(runs),budget=spec['budget'])
        launch.atomic(ledger_path,ledger)
        metadata,emit=hoh_package()
        return execute_reserved_attempt(key,node_name,c,runs,metadata,emit)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('command',choices=['run','ledger','decide','next-plan'])
    ap.add_argument('--id');ap.add_argument('--on');ap.add_argument('--round',choices=sorted(ROUNDS),default='1')
    a=ap.parse_args();spec=ROUNDS[a.round]
    if a.command=='ledger':
        path=AREA/spec['ledger'];print(path.read_text() if path.exists() else json.dumps({'budget':spec['budget'],'attempts':[]}));return 0
    if a.command=='decide':
        launch.require(a.round != '3', 'Single-route calibration has no comparative decision; use next-plan')
        ledger=json.loads((AREA/spec['ledger']).read_text())
        print(json.dumps(decide([json.loads((AREA/(r['runId']+'.json')).read_text()) for r in ledger['attempts']],spec['threshold']),ensure_ascii=False,indent=2));return 0
    if a.command=='next-plan':
        launch.require(spec['threshold'].get('order'), 'Round 1 did not complete a fixed passing A-B-B-A comparison')
        catalog=launch.validate(launch.load(launch.DEFAULT))
        value = plan_from_wsl_calibration(catalog) if a.round == '3' else plan_from_round_two(catalog)
        print(json.dumps(value,ensure_ascii=False,indent=2));return 0
    launch.require(a.id and a.on,'run needs --id and --on')
    value=run(a.id,a.on,a.round);print(json.dumps(value,ensure_ascii=False,indent=2))
    return 0 if value['status']=='SUCCEEDED' and value['taskState']=='PASS' else 2


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as error:
        print(json.dumps({'status':'REJECTED','reason':str(error)},ensure_ascii=False));raise SystemExit(2)
