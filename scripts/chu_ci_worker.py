"""Run CHU's own `./chu check --json` on a fixed commit under an OMC cluster-job owner.

The owner extracted the archive into OMC_CLUSTER_SOURCE (repository under repo/,
metadata in cluster-input.json). Managers the CHU bootstrap expects (rustup, elan)
are installed from pinned official assets into the owner cache and reused; uv comes
from the owner's tools. Toolchains, the Cargo target and the project environment
live in the cache so the run workspace stays within its disk budget. The report and
evidence files are copied beside task-result.json with their digests.
"""
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request

MIB=1024**2
RUSTUP={'aarch64':('https://static.rust-lang.org/rustup/archive/1.29.1/aarch64-unknown-linux-gnu/rustup-init',
                   '15f6e4ce9f583b929c996c91562bad6d4454f3281de858b02cdfdef615fac433')}
ARTIFACTS=(('report.json','chu-report.json'),('evidence.ttl','chu-evidence.ttl'))


def require(ok, message):
    if not ok:raise ValueError(message)


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda:stream.read(MIB),b''):h.update(block)
    return h.hexdigest()


def save(path, value):
    temporary=path.with_suffix('.writing');temporary.write_text(json.dumps(value,sort_keys=True));temporary.replace(path)


def fetch(url, expected, target, limit=256*MIB):
    """Download once into the cache; a cached file is reused only with the pinned digest."""
    if target.is_file() and sha(target)==expected:return target
    partial=target.with_suffix('.partial');count=0
    with urllib.request.urlopen(url,timeout=120) as stream,partial.open('wb') as out:
        for block in iter(lambda:stream.read(MIB),b''):
            count+=len(block);require(count<=limit,'Download bound: '+url);out.write(block)
    require(sha(partial)==expected,'Pinned digest mismatch: '+url)
    partial.replace(target);return target


def managers(repo, cache, env, log):
    machine=platform.machine();require(machine in RUSTUP,'No pinned rustup for '+machine)
    downloads=cache/'chu-downloads';downloads.mkdir(parents=True,exist_ok=True)
    if not (Path(env['CARGO_HOME'])/'bin/rustup').is_file():
        init=fetch(*RUSTUP[machine],downloads/'rustup-init-1.29.1');init.chmod(0o700)
        run([str(init),'-y','--no-modify-path','--default-toolchain','none','--profile','minimal'],repo,env,600,log,'rustup-init')
    if not (Path(env['ELAN_HOME'])/'bin/elan').is_file():
        # CHU pins its own elan-init asset per platform; reuse that pin, never a floating one.
        spec=json.loads((repo/'dev/downloads.json').read_text())['elan-init']
        variant=spec.get('Linux-'+machine,spec)
        archive=fetch(variant['url'],variant['sha256'],downloads/Path(variant['url']).name)
        unpacked=downloads/('elan-'+variant['sha256'][:12]);unpacked.mkdir(exist_ok=True)
        with tarfile.open(archive) as bundle:bundle.extractall(unpacked,filter='data')
        init=unpacked/variant['member'];init.chmod(0o700)
        run([str(init),'-y','--no-modify-path','--default-toolchain','none'],repo,env,600,log,'elan-init')


def run(argv, cwd, env, timeout, log, name):
    started=time.monotonic()
    with (log/(name+'.log')).open('ab') as out:
        result=subprocess.run(argv,cwd=cwd,env=env,stdout=out,stderr=subprocess.STDOUT,timeout=timeout)
    step={'name':name,'exitCode':result.returncode,'seconds':round(time.monotonic()-started,3),
          'status':'passed' if result.returncode==0 else 'failed'}
    if result.returncode:raise StepFailed(step)
    return step


class StepFailed(Exception):
    def __init__(self, step):super().__init__(step['name']);self.step=step


def prepare_repository(repo, metadata, env, log):
    """Give the archived tree the git index and links `./chu check` expects.

    Links come from the input metadata, must stay inside the repository and are
    recreated before a deterministic snapshot commit naming the original revision.
    """
    for name,target in sorted((metadata.get('links') or {}).items()):
        path=repo/name
        require(isinstance(target,str) and not Path(target).is_absolute() and not path.exists() and not path.is_symlink(),'Link binding: '+name)
        require((path.parent/target).resolve().is_relative_to(repo.resolve()),'Link escapes the repository: '+name)
        path.symlink_to(target)
    git={**env,'GIT_AUTHOR_NAME':'OMC CI','GIT_AUTHOR_EMAIL':'omc-ci@localhost','GIT_COMMITTER_NAME':'OMC CI',
         'GIT_COMMITTER_EMAIL':'omc-ci@localhost','GIT_AUTHOR_DATE':'2000-01-01T00:00:00Z','GIT_COMMITTER_DATE':'2000-01-01T00:00:00Z'}
    run(['git','init','-q','-b','ci'],repo,git,60,log,'git-init')
    bundle=repo.parent/'history.bundle'
    if bundle.is_file():
        # The original commit becomes HEAD; the extracted files are its tree, so the index matches it.
        run(['git','fetch','-q','--update-head-ok',str(bundle),'refs/heads/ci:refs/heads/ci'],repo,git,300,log,'git-fetch')
        run(['git','reset','-q'],repo,git,300,log,'git-reset')
        head=subprocess.run(['git','rev-parse','HEAD'],cwd=repo,env=git,capture_output=True,text=True,check=True).stdout.strip()
        require(head==metadata['revision'],'History bundle HEAD differs from the requested revision')
        return
    run(['git','add','-A'],repo,git,300,log,'git-add')
    run(['git','commit','-q','--no-gpg-sign','-m','OMC CI snapshot of '+metadata['repository']+'@'+metadata['revision']],repo,git,300,log,'git-commit')


def latest_run(repo):
    runs=sorted((p for p in (repo/'.chu/runs').glob('*/report.json')),key=lambda p:p.stat().st_mtime)
    return runs[-1].parent if runs else None


def main():
    require(len(sys.argv)==2 and sys.argv[1]=='chu-check','Fixed chu-check task only')
    source=Path(os.environ['OMC_CLUSTER_SOURCE']);result=Path(os.environ['OMC_CLUSTER_RESULT'])
    request=json.loads(Path(os.environ['OMC_CLUSTER_REQUEST']).read_text())
    tools=json.loads(os.environ['OMC_CLUSTER_TOOLS']);cache=Path(os.environ['OMC_CLUSTER_CACHE'])
    metadata=json.loads((source/'cluster-input.json').read_text())
    require(metadata['revision']==request['revision'] and metadata['repository'] in {'gj3447/CHU','gj3447/CHU_OS'},'CHU input identity')
    repo=source/'repo';log=result.parent;slot=metadata['repository'].split('/')[1]
    env={**os.environ,'CARGO_HOME':str(cache/'chu-cargo'),'RUSTUP_HOME':str(cache/'chu-rustup'),'ELAN_HOME':str(cache/'chu-elan'),
         'UV_CACHE_DIR':str(cache/'uv'),'UV_PYTHON_INSTALL_DIR':str(cache/'chu-uv-python'),
         'UV_PROJECT_ENVIRONMENT':str(cache/'chu-venv'/slot),'CARGO_TARGET_DIR':str(cache/'chu-target'/slot)}
    env['PATH']=':'.join([env['CARGO_HOME']+'/bin',env['ELAN_HOME']+'/bin',str(Path(tools['uv']).parent),'/usr/bin','/bin'])
    record={'schema':'omc-chu-check/1','state':'running','group':'chu-check','repository':metadata['repository'],
            'revision':metadata['revision'],'archiveSha256':request['archive_sha256'],'node':os.environ.get('OMC_CLUSTER_NODE'),
            'machine':platform.machine(),'steps':[],'artifacts':[]}
    save(result,record)
    try:
        managers(repo,cache,env,log)
        prepare_repository(repo,metadata,env,log)
        # Some checks call repo/.venv directly; the environment itself lives in the cache.
        (repo/'.venv').symlink_to(env['UV_PROJECT_ENVIRONMENT'])
        record['steps'].append(run([sys.executable,'scripts/bootstrap.py'],repo,env,1500,log,'bootstrap'))
        with (log/'chu-check.json').open('wb') as out:
            started=time.monotonic()
            check=subprocess.run(['./chu','check','--json'],cwd=repo,env=env,stdout=out,stderr=open(log/'chu-check.stderr','wb'),timeout=1800)
        record['steps'].append({'name':'chu-check','exitCode':check.returncode,'seconds':round(time.monotonic()-started,3),
                                'status':'passed' if check.returncode==0 else 'failed'})
        try:record['report']=json.loads((log/'chu-check.json').read_text())
        except (ValueError,OSError):record['report']=None
        record['state']='success' if check.returncode==0 else 'failure'
    except StepFailed as error:
        record['steps'].append(error.step);record['state']='failure'
    except (OSError,ValueError,subprocess.SubprocessError) as error:
        record.update(state='failure',failure=type(error).__name__+': '+str(error)[:500])
    finally:
        chu_run=latest_run(repo) if repo.is_dir() else None
        record['chuRun']=chu_run.name if chu_run else None
        for name,target in ARTIFACTS:
            path=chu_run/name if chu_run else None
            if path and path.is_file() and not path.is_symlink() and path.stat().st_size<=8*MIB:
                shutil.copyfile(path,log/target)
                record['artifacts'].append({'name':target,'bytes':(log/target).stat().st_size,'sha256':sha(log/target)})
        save(result,record)
    return 0 if record['state']=='success' else 1


if __name__=='__main__':sys.exit(main())
