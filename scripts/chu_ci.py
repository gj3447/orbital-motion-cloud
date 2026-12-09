"""Run CHU's `./chu check --json` for one fixed commit on the scoped DGX CI owner.

The archive is `git archive` of the exact commit under repo/ plus cluster-input.json.
Symbolic links and credential-like paths are left out (the DGX input check refuses
them) and listed in the local record. Results are read back through the owner's
privileged path and checked against the digests the worker recorded.
"""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import async_phase_evidence, launch_phases
from scripts import chu_phase_evidence,cluster_owner,program_launch as launch

REPOSITORIES={'CHU':'gj3447/CHU','CHU_OS':'gj3447/CHU_OS'}
AREA=ROOT/'.local/chu-ci'
CREDENTIAL_PARTS={'.env','id_rsa','id_ed25519','.credentials','.netrc'}


def excluded(member):
    parts=PurePosixPath(member.name).parts
    return (member.issym() or member.islnk() or
            any(p in CREDENTIAL_PARTS or p.startswith('.env.') for p in parts))


def history_bundle(checkout, revision):
    """A git bundle of the commit and its ancestry, made without touching the checkout's refs."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        bare=Path(tmp)/'h.git'
        subprocess.run(['git','init','-q','--bare',str(bare)],check=True)
        subprocess.run(['git','-C',str(bare),'fetch','-q',str(checkout.resolve()),revision+':refs/heads/ci'],check=True)
        out=Path(tmp)/'history.bundle'
        subprocess.run(['git','-C',str(bare),'bundle','create','-q',str(out),'refs/heads/ci'],check=True)
        return out.read_bytes()


def package(checkout, revision, repository):
    """Archive bytes for the owner, and what was left out of the commit."""
    raw=subprocess.run(['git','-C',str(checkout),'archive','--format=tar','--prefix=repo/',revision],capture_output=True,check=True).stdout
    history=history_bundle(checkout,revision)
    dropped=[];links={};out=io.BytesIO()
    with tarfile.open(fileobj=out,mode='w') as target,tarfile.open(fileobj=io.BytesIO(raw),mode='r') as source:
        for member in source:
            if member.name.startswith('pax_global_header'):continue
            if excluded(member):
                dropped.append(member.name)
                # A relative in-repository link is recreated by the worker; the DGX input check refuses links in the archive.
                if member.issym() and member.name.startswith('repo/'):links[member.name[5:]]=member.linkname
                continue
            target.addfile(member,source.extractfile(member) if member.isfile() else None)
        meta=json.dumps({'schema':'hoh-cluster-input/1','repository':repository,'revision':revision,'links':links},sort_keys=True).encode()
        info=tarfile.TarInfo('cluster-input.json');info.size=len(meta);info.mode=0o600;target.addfile(info,io.BytesIO(meta))
        # Checks read earlier revisions (git show, merge-base); the worker restores HEAD from this bundle.
        info=tarfile.TarInfo('history.bundle');info.size=len(history);info.mode=0o600;target.addfile(info,io.BytesIO(history))
    return out.getvalue(),dropped


def owner_read(node, path):
    from deploy.upgrade_cluster_archive import owner_command
    limit = chu_phase_evidence.MAX_ARTIFACT_BYTES
    code = (f"import base64,pathlib,sys\np=pathlib.Path({path!r})\n"
            f"if not p.is_file() or p.is_symlink() or p.stat().st_size>{limit}: sys.stdout.write('-')\n"
            "else:\n"
            f" with p.open('rb') as f: raw=f.read({limit + 1})\n"
            f" sys.stdout.write(base64.b64encode(raw).decode() if len(raw)<={limit} else '-')")
    r=subprocess.run(owner_command(node,code),capture_output=True,timeout=60)
    launch.require(r.returncode==0,'Owner read failed: '+r.stderr.decode(errors='replace')[-300:])
    return None if r.stdout == b'-' else base64.b64decode(r.stdout, validate=True)


def _result_status(value, task):
    if value.get('status') == 'SUCCEEDED' and task.get('state') == 'success':
        return 'SUCCEEDED'
    return 'UNKNOWN' if value.get('status') in {'UNKNOWN', 'WAITING', 'START_INTENT'} else 'FAILED'


def _verify_native_success(value, node, key, archive_sha256, revision, input_sha256):
    receipt = value.get('owner_receipt')
    task = receipt.get('task_result') if isinstance(receipt, dict) else None
    launch.require(value.get('status') == 'SUCCEEDED' and value.get('returncode') == 0 and
                   value.get('run_id') == key and value.get('execution_host_uid') == node['uid'] and
                   isinstance(receipt, dict) and receipt.get('status') == 'SUCCEEDED' and
                   receipt.get('returncode') == 0 and receipt.get('key') == key and
                   receipt.get('host_uid') == node['uid'] and
                   receipt.get('archive_sha256') == archive_sha256 and
                   receipt.get('revision') == revision and receipt.get('input_sha256') == input_sha256 and
                   isinstance(task, dict) and task.get('schema') == 'omc-chu-check/1' and
                   task.get('state') == 'success' and task.get('archiveSha256') == archive_sha256 and
                   isinstance(task.get('artifacts'), list),
                   'Native CHU receipt or task result differs from the staged request')
    return receipt, task


def _record(local, *, key, repository, revision, archive_sha256, dropped, value, task,
            stage, coordinator_seconds, collected, phase_reference=None, reason=None):
    record = {
        'schema': 'omc-chu-ci-run/1',
        'runId': key,
        'repository': repository,
        'revision': revision,
        'archiveSha256': archive_sha256,
        'droppedFromArchive': dropped,
        'status': value.get('status'),
        'reason': reason if reason is not None else value.get('reason'),
        'taskState': task.get('state'),
        'machine': task.get('machine'),
        'steps': task.get('steps'),
        'chuRun': task.get('chuRun'),
        'failure': task.get('failure'),
        'nativeElapsedSeconds': (value.get('owner_receipt') or {}).get('elapsed_seconds'),
        'peakSampledBytes': (value.get('owner_receipt') or {}).get('peak_sampled_bytes'),
        'coordinatorSeconds': coordinator_seconds,
        'stageReused': stage.get('reused'),
        'collected': collected,
    }
    if phase_reference is not None:
        record['phaseEvidence'] = phase_reference
    launch.atomic(local / 'record.json', record)
    return record


def _existing_record(path, *, key, repository, revision, archive_sha256):
    prior = json.loads(path.read_bytes())
    launch.require(prior.get('schema') == 'omc-chu-ci-run/1' and prior.get('runId') == key and
                   prior.get('repository') == repository and prior.get('revision') == revision and
                   prior.get('archiveSha256') == archive_sha256, 'CHU producer record differs from replay')
    return prior


def _collect(node, directory, task, local):
    """Keep CHU's existing external artifact readback for successes and failures."""
    collected = {}
    artifacts = task.get('artifacts', []) if isinstance(task, dict) else []
    launch.require(isinstance(artifacts, list), 'Native CHU artifact list')
    names = [row.get('name') for row in artifacts if isinstance(row, dict)]
    launch.require(len(names) == len(artifacts) and
                   all(isinstance(name, str) and name in chu_phase_evidence.CHU_ARTIFACT_NAMES for name in names) and
                   len(set(names)) == len(names), 'Invalid native CHU artifact name')
    rows = []
    for row in artifacts:
        launch.require(isinstance(row,dict) and set(row)=={'name','bytes','sha256'} and
                       type(row['bytes']) is int and 0 <= row['bytes'] <= chu_phase_evidence.MAX_ARTIFACT_BYTES and
                       isinstance(row['sha256'],str) and launch.SHA.fullmatch(row['sha256']),'Native CHU artifact declaration')
        target = chu_phase_evidence.artifact_path(local,row['name'])
        blob=owner_read(node,str(directory/row['name']))
        launch.require(blob is not None and len(blob)==row['bytes'] and hashlib.sha256(blob).hexdigest()==row['sha256'],
                       'Artifact mismatch: '+row['name'])
        chu_phase_evidence.write_artifact(target, blob, 'Collected artifact', replace=True)
        rows.append(row);collected[row['name']]=row['bytes']
    for artifact_name in ('chu-check.json','chu-check.stderr','bootstrap.log','rustup-init.log','elan-init.log'):
        blob=owner_read(node,str(directory/artifact_name))
        if blob is not None and len(blob)<=8*1024**2:
            chu_phase_evidence.write_artifact(chu_phase_evidence.artifact_path(local, artifact_name), blob,
                                              'Supplemental artifact', replace=True)
    return rows, collected


def _failed_phase_status(error):
    return 'UNKNOWN' if isinstance(error, (subprocess.TimeoutExpired, TimeoutError, ConnectionError)) else 'FAILED'


def _record_stage_failure(local, *, key, program_sha256, body, started_at, finished_at, error):
    input_sha256 = launch.sha(body)
    attempt_id = 'stage-failure-' + uuid.uuid4().hex
    async_phase_evidence.record_phase(
        local / 'async-stage-failures.json', run_id=key, attempt_id=attempt_id,
        program_sha256=program_sha256, input_sha256=input_sha256, phase_name='archive_stage',
        status=_failed_phase_status(error), input_artifact={'name':'input.json','sha256':input_sha256,'bytes':len(body)},
        output_artifact=None, started_at=started_at, finished_at=finished_at)
    return attempt_id


def _phase_reference(local, *, key, program_sha256, body, data, stage, stage_started, stage_finished,
                     launch_result, launch_started, launch_finished, collector_started, collector_finished,
                     node, revision, artifact_rows, collector_status='SUCCEEDED'):
    """Persist phase evidence only for a non-replayed native attempt."""
    if launch_result.get('replayed'):
        return None, 'REPLAYED_WITHOUT_CHU_PHASE_EVIDENCE'
    if launch_result.get('status') == 'WAITING':
        return None, 'NATIVE_EXECUTION_NOT_CONFIRMED'
    with launch.run_lock(local / '.phase.lock'):
        context=chu_phase_evidence.start(
            local,run_id=key,program_sha256=program_sha256,request_body=body,stage_bytes=data,
            stage_result=stage,stage_started_at=stage_started,stage_finished_at=stage_finished,
        )
        context=chu_phase_evidence.bind_launch(context,launch_result)
        receipt=launch_result.get('owner_receipt') or {}
        task=receipt.get('task_result') or {}
        verifier_status=_result_status(launch_result,task)
        if verifier_status!='SUCCEEDED':
            chu_phase_evidence.record_verifier(context,status=verifier_status,started_at=launch_started,
                                                finished_at=launch_finished)
        else:
            receipt,task=_verify_native_success(
                launch_result,node,key,stage['sha256'],revision,hashlib.sha256(body).hexdigest(),
            )
            chu_phase_evidence.record_verifier(context,status='SUCCEEDED',started_at=launch_started,
                                                finished_at=launch_finished,receipt=receipt)
            chu_phase_evidence.record_collector(context,status=collector_status,started_at=collector_started,
                                                finished_at=collector_finished,artifacts=artifact_rows)
        run_raw=chu_phase_evidence.read_run_record_bytes(launch.DEFAULT.parent/'runs'/key/'run.json')
        return chu_phase_evidence.reference(context,run_raw), None


def run(name, commit, key):
    launch.token(key);launch.require(name in REPOSITORIES,'Unknown CHU repository')
    checkout=ROOT.parent/name;repository=REPOSITORIES[name]
    revision=subprocess.run(['git','-C',str(checkout),'rev-parse','--verify',commit+'^{commit}'],capture_output=True,text=True,check=True).stdout.strip()
    c=launch.validate(launch.load(launch.DEFAULT));node=c['nodes']['dgx']
    launch.require(repository in node['source_scope']['projects'],'Repository outside the recorded DGX scope')
    data,dropped=package(checkout,revision,repository)
    local=AREA/key;local.mkdir(parents=True,exist_ok=True)
    launch.require(local.resolve() == local and not local.is_symlink(), 'Invalid CHU run directory')
    with launch.run_lock(local / '.coordinator.lock'):
        return _run_locked(c, node, key, repository, revision, data, dropped, local)


def _run_locked(c, node, key, repository, revision, data, dropped, local):
    archive_sha256 = hashlib.sha256(data).hexdigest()
    body=json.dumps({'archive_sha256':archive_sha256,'revision':revision},sort_keys=True,separators=(',',':')).encode()
    existing = local / 'record.json'
    prior = (_existing_record(existing,key=key,repository=repository,revision=revision,archive_sha256=archive_sha256)
             if existing.exists() else None)
    started=time.monotonic()
    stage_started = time.time()
    try:
        stage, stage_observation = launch_phases.stage_for_run(
            c, 'chu-ci-check', 'dgx', key, body, lambda output: output.write(data), local, external_artifacts=True)
        launch.require(stage.get('status') == 'READY' and stage.get('sha256') == archive_sha256 and
                       stage.get('bytes') == len(data) and type(stage.get('reused')) is bool, 'Staged archive differs')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        stage_finished = time.time()
        try:
            _record_stage_failure(local, key=key, program_sha256=launch.digest(c['programs']['chu-ci-check']),
                                  body=body, started_at=stage_started, finished_at=stage_finished, error=error)
        except (OSError, ValueError, KeyError, TypeError) as evidence_error:
            raise error from evidence_error
        raise
    stage_finished = time.time()
    request=local/'input.json'
    if request.exists():launch.require(request.read_bytes()==body,'Run input changed')
    else:request.write_bytes(body)
    launch_started = time.time()
    value=launch.run(c,'chu-ci-check',launch.DEFAULT.parent/'runs',key,request,memory=4*1024**3,on='dgx',
                     archive_stage=stage_observation)
    launch_finished = time.time()
    receipt=value.get('owner_receipt') or {};task=receipt.get('task_result') or {}
    collector_started=time.time()
    try:
        with launch_phases.external_collection(launch.DEFAULT.parent/'runs', value):
            artifacts,collected=_collect(node,Path(node['state_root'])/'runs'/key,task,local)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        collector_finished = time.time()
        try:
            _phase_reference(local,key=key,program_sha256=launch.digest(c['programs']['chu-ci-check']),body=body,data=data,
                             stage=stage,stage_started=stage_started,stage_finished=stage_finished,launch_result=value,
                             launch_started=launch_started,launch_finished=launch_finished,collector_started=collector_started,
                             collector_finished=collector_finished,node=node,revision=revision,artifact_rows=None,
                             collector_status=_failed_phase_status(error))
        except (OSError, ValueError, KeyError, TypeError) as evidence_error:
            raise error from evidence_error
        raise
    collector_finished=time.time()
    if value.get('replayed') and prior and (prior.get('status'), prior.get('taskState')) == (value['status'], task.get('state')):
        # Re-reading the same artifacts cannot replace the original stage time or cache state.
        return prior
    phase_reference = prior.get('phaseEvidence') if prior and value.get('replayed') else None
    phase_error = None
    if phase_reference is None:
        try:
            phase_reference, phase_error = _phase_reference(
                local,key=key,program_sha256=launch.digest(c['programs']['chu-ci-check']),body=body,data=data,
                stage=stage,stage_started=stage_started,stage_finished=stage_finished,launch_result=value,
                launch_started=launch_started,launch_finished=launch_finished,
                collector_started=collector_started,collector_finished=collector_finished,node=node,revision=revision,
                artifact_rows=artifacts,
            )
        except (OSError,ValueError,KeyError,TypeError,json.JSONDecodeError) as error:
            phase_error='PHASE_EVIDENCE_UNAVAILABLE:'+str(error)[:180]
    record=_record(local,key=key,repository=repository,revision=revision,archive_sha256=stage['sha256'],
                   dropped=dropped,value=value,task=task,stage=stage,
                   coordinator_seconds=round(time.monotonic()-started,3),collected=collected,
                   phase_reference=phase_reference)
    if phase_error:
        record['phaseEvidenceError']=phase_error
        launch.atomic(local/'record.json',record)
    return record


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('repository',choices=sorted(REPOSITORIES))
    ap.add_argument('commit');ap.add_argument('--id',required=True);a=ap.parse_args()
    value=run(a.repository,a.commit,a.id);print(json.dumps(value,ensure_ascii=False,indent=2))
    return 0 if value['status']=='SUCCEEDED' and value['taskState']=='success' else 2


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,subprocess.SubprocessError) as error:
        print(json.dumps({'status':'REJECTED','reason':str(error)},ensure_ascii=False));raise SystemExit(2)
