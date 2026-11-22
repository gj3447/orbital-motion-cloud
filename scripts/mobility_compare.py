"""D05: run one fixed HOH workload on a chosen physical route and time it end to end.

HOH owns the package (its candidate, verifier and check IDs); this module imports
HOH's package() read-only and refuses any archive other than the pinned one. OMC
owns staging, placement, execution and collection, so those happen here. One
budget ledger bounds every attempt across routes; an uncertain run is reconciled,
never retried.
"""
import argparse
import base64
import fcntl
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner

PROGRAM='hoh-feedback-browser'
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
ROUNDS={'1':{'ledger':'ledger.json','budget':BUDGET,'threshold':THRESHOLD},
        '2':{'ledger':'round-2-ledger.json','budget':BUDGET2,'threshold':THRESHOLD2}}


def digest(data):return hashlib.sha256(data).hexdigest()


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


def run(key, node_name, round_name='1'):
    launch.token(key);AREA.mkdir(parents=True,exist_ok=True);spec=ROUNDS[round_name]
    if spec['threshold'].get('order'):launch.require(key in spec['threshold']['order'],'Run ID is not in the pre-registered order')
    c=launch.validate(launch.load(launch.DEFAULT));node=c['nodes'][node_name]
    launch.require(node_name in c['programs'][PROGRAM]['profiles'],'Route has no profile for this program')
    launch.require(node['authority']=='Dimension Walker' and node.get('physical_host_uid'),'Personal route with a known physical host')
    runs=launch.DEFAULT.parent/'runs'
    ledger_path=AREA/spec['ledger']
    with ledger_path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        ledger=json.loads(ledger_path.read_text()) if ledger_path.exists() else {'budget':spec['budget'],'attempts':[]}
        ledger=reserve(ledger,key,node_name,PINNED_ARCHIVE,settled=settled_seconds(runs),budget=spec['budget'])
        launch.atomic(ledger_path,ledger)
    metadata,emit=hoh_package()
    before=pressure(node);start=time.monotonic();wall=time.time()
    stage=cluster_owner.stage(node,emit)
    launch.require(stage['sha256']==PINNED_ARCHIVE,'Staged archive differs')
    staged=time.monotonic()
    request=AREA/(key+'.input.json')
    body=json.dumps({'archive_sha256':stage['sha256'],'revision':metadata['baseCommit']},sort_keys=True,separators=(',',':')).encode()
    if request.exists():launch.require(request.read_bytes()==body,'Run input changed')
    else:request.write_bytes(body)
    value=launch.run(c,PROGRAM,runs,key,request,memory=3*1024**3,on=node_name)
    executed=time.monotonic()
    receipt=value.get('owner_receipt') or {}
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


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('command',choices=['run','ledger','decide'])
    ap.add_argument('--id');ap.add_argument('--on');ap.add_argument('--round',choices=sorted(ROUNDS),default='1')
    a=ap.parse_args();spec=ROUNDS[a.round]
    if a.command=='ledger':
        path=AREA/spec['ledger'];print(path.read_text() if path.exists() else json.dumps({'budget':spec['budget'],'attempts':[]}));return 0
    if a.command=='decide':
        ledger=json.loads((AREA/spec['ledger']).read_text())
        print(json.dumps(decide([json.loads((AREA/(r['runId']+'.json')).read_text()) for r in ledger['attempts']],spec['threshold']),ensure_ascii=False,indent=2));return 0
    launch.require(a.id and a.on,'run needs --id and --on')
    value=run(a.id,a.on,a.round);print(json.dumps(value,ensure_ascii=False,indent=2))
    return 0 if value['status']=='SUCCEEDED' and value['taskState']=='PASS' else 2


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as error:
        print(json.dumps({'status':'REJECTED','reason':str(error)},ensure_ascii=False));raise SystemExit(2)
