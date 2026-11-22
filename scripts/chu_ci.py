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

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import cluster_owner,program_launch as launch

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
    code='import base64,pathlib,sys;p=pathlib.Path(%r);sys.stdout.write(base64.b64encode(p.read_bytes()).decode() if p.is_file() else "")'%path
    r=subprocess.run(owner_command(node,code),capture_output=True,timeout=60)
    launch.require(r.returncode==0,'Owner read failed: '+r.stderr.decode(errors='replace')[-300:])
    return base64.b64decode(r.stdout) if r.stdout.strip() else None


def run(name, commit, key):
    launch.token(key);launch.require(name in REPOSITORIES,'Unknown CHU repository')
    checkout=ROOT.parent/name;repository=REPOSITORIES[name]
    revision=subprocess.run(['git','-C',str(checkout),'rev-parse','--verify',commit+'^{commit}'],capture_output=True,text=True,check=True).stdout.strip()
    c=launch.validate(launch.load(launch.DEFAULT));node=c['nodes']['dgx']
    launch.require(repository in node['source_scope']['projects'],'Repository outside the recorded DGX scope')
    data,dropped=package(checkout,revision,repository)
    local=AREA/key;local.mkdir(parents=True,exist_ok=True)
    started=time.monotonic()
    stage=cluster_owner.stage(node,lambda output:output.write(data))
    launch.require(stage['sha256']==hashlib.sha256(data).hexdigest(),'Staged archive differs')
    request=local/'input.json'
    body=json.dumps({'archive_sha256':stage['sha256'],'revision':revision},sort_keys=True,separators=(',',':')).encode()
    if request.exists():launch.require(request.read_bytes()==body,'Run input changed')
    else:request.write_bytes(body)
    value=launch.run(c,'chu-ci-check',launch.DEFAULT.parent/'runs',key,request,memory=4*1024**3,on='dgx')
    receipt=value.get('owner_receipt') or {};task=receipt.get('task_result') or {}
    directory=Path(node['state_root'])/'runs'/key;collected={}
    for row in task.get('artifacts',[]):
        blob=owner_read(node,str(directory/row['name']))
        launch.require(blob is not None and len(blob)==row['bytes'] and hashlib.sha256(blob).hexdigest()==row['sha256'],'Artifact mismatch: '+row['name'])
        (local/row['name']).write_bytes(blob);collected[row['name']]=row['bytes']
    for name in ('chu-check.json','chu-check.stderr','bootstrap.log','rustup-init.log','elan-init.log'):
        blob=owner_read(node,str(directory/name))
        if blob is not None and len(blob)<=8*1024**2:(local/name).write_bytes(blob)
    record={'schema':'omc-chu-ci-run/1','runId':key,'repository':repository,'revision':revision,'archiveSha256':stage['sha256'],
            'droppedFromArchive':dropped,'status':value['status'],'reason':value.get('reason'),'taskState':task.get('state'),
            'machine':task.get('machine'),'steps':task.get('steps'),'chuRun':task.get('chuRun'),'failure':task.get('failure'),
            'nativeElapsedSeconds':receipt.get('elapsed_seconds'),'peakSampledBytes':receipt.get('peak_sampled_bytes'),
            'coordinatorSeconds':round(time.monotonic()-started,3),'collected':collected}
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
