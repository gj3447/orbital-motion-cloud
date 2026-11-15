"""Upgrade archive storage on one idle enrolled CI owner without replacing its workers."""
import argparse
import ast
import base64
import fcntl
import hashlib
import inspect
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import cluster_job,cluster_owner,program_launch as launch


def patch_runner(source):
    tree=ast.parse(source);lines=source.splitlines(True)
    has_storage_binding=any(isinstance(n,ast.FunctionDef) and n.name=='require_storage' for n in tree.body)
    def compatible(body):
        # Archive-only upgrades do not invent a storage identity contract on a
        # legacy runner. Full lifecycle enrollment installs the bound version.
        if not has_storage_binding:
            body=''.join(line for line in body.splitlines(True) if line.strip()!='require_storage(p)')
        return body
    names={'archive_path','stage','archive_identity','compact_archive','repair_empty_stage'}
    replacements=[]
    for node in tree.body:
        if isinstance(node,ast.FunctionDef) and node.name in names:
            body=inspect.getsource(getattr(cluster_job,node.name))
            if node.name=='stage' and not any(isinstance(n,ast.FunctionDef) and n.name=='source_metadata' for n in tree.body):
                body=body.replace('        source_metadata(temporary,p)\n','')
            replacements.append((node.lineno-1,node.end_lineno,compatible(body)))
    assert {'archive_path','stage'} <= {n.name for n in tree.body if isinstance(n,ast.FunctionDef)},'Unknown runner archive interface'
    for start,end,body in sorted(replacements,reverse=True):lines[start:end]=[body]
    source=''.join(lines)
    if 'import gzip\n' not in source:source=source.replace('import fcntl\n','import fcntl\nimport gzip\n',1)
    functions={n.name for n in ast.parse(source).body if isinstance(n,ast.FunctionDef)}
    for name in ('archive_identity','compact_archive','repair_empty_stage'):
        if name not in functions:source=source.replace('def archive_path(',compatible(inspect.getsource(getattr(cluster_job,name)))+'\n\ndef archive_path(',1)
    source=source.replace("tarfile.open(path, 'r:')","tarfile.open(path, 'r:*')")
    source=source.replace("tarfile.open(archive,'r:')","tarfile.open(archive,'r:*')")
    source=source.replace('sha(archive)==','archive_identity(archive)[0]==')
    source=source.replace("'worker','maintain']","'worker','maintain','compact']")
    source=source.replace("'maintain','compact']","'maintain','compact','repair-empty-stage']")
    marker="elif a.action=='maintain': value={**identity(p),**maintenance(p)}"
    if "elif a.action=='compact':" not in source:
        assert source.count(marker)==1
        source=source.replace(marker,marker+"\n        elif a.action=='compact': value={**identity(p),**compact_archive(p,a.sha256)}",1)
    if "elif a.action=='repair-empty-stage':" not in source:
        source=source.replace(marker,marker+"\n        elif a.action=='repair-empty-stage': value={**identity(p),**repair_empty_stage(p,a.sha256)}",1)
    if "'stage_accepts_expected_bytes': True" not in source:
        source=source.replace("'schema': 'omc-cluster-status/1',","'schema': 'omc-cluster-status/1', 'stage_accepts_expected_bytes': True,",1)
    if "ap.add_argument('--expected-bytes',type=int)" not in source:
        source=source.replace("ap.add_argument('--key')","ap.add_argument('--key');ap.add_argument('--expected-bytes',type=int)",1)
    source=source.replace('value=stage(p,a.sha256,sys.stdin.buffer)','value=stage(p,a.sha256,sys.stdin.buffer,a.expected_bytes)')
    compile(source,'cluster_job.py','exec')
    return source


def owner_command(node,code):
    # Windows native argv parsing may strip quotes inside a Python -c argument.
    if node.get('wsl_distribution'):
        code="import base64;exec(base64.b64decode('"+base64.b64encode(code.encode()).decode()+"'))"
    argv=[node['python'],'-c',code]
    if node.get('wsl_distribution'):
        argv=['wsl.exe','-d',node['wsl_distribution'],'-u','root','--exec',*argv]
        ps='$a=@('+','.join("'"+v.replace("'","''")+"'" for v in argv)+'); & $a[0] @($a[1..($a.Count-1)]); exit $LASTEXITCODE'
        return [*launch.SSH,node['ssh'][0],'powershell.exe -NoProfile -NonInteractive -EncodedCommand '+base64.b64encode(ps.encode('utf-16le')).decode()]
    if node.get('sudo'):
        cluster_owner.require_eval_owner(node);argv=['sudo','-n',*argv]
    return launch.remote(node,argv)


INSTALL='''
import base64,fcntl,hashlib,json,os,pathlib,sys
r=json.load(sys.stdin);path=pathlib.Path(r['config']);before=path.read_bytes();p=json.loads(before);root=pathlib.Path(p['root'])
assert hashlib.sha256(before).hexdigest()==r['expected_policy'],'Policy changed'
with (root/'owner.lock').open('a') as lock,(root/'stage.lock').open('a') as stage:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(stage,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert path.read_bytes()==before,'Policy changed under lock'
 assert all(json.loads(f.read_text())['status'] in ('SUCCEEDED','FAILED','CANCELLED') for f in (root/'runs').glob('*/run.json')),'Owner has unsettled runs'
 assert hashlib.sha256(pathlib.Path(p['runner']).read_bytes()).hexdigest()==r['expected_runner'],'Runner changed'
 assert hashlib.sha256(pathlib.Path(p['worker']).read_bytes()).hexdigest()==p['worker_sha256'],'Existing worker changed'
 data=base64.b64decode(r['runner']);assert hashlib.sha256(data).hexdigest()==r['runner_sha256'];compile(data,'cluster_job.py','exec')
 release=root/'runtime'/('archive-'+r['runner_sha256']);release.mkdir(exist_ok=True);target=release/'cluster_job.py'
 if target.exists():assert target.read_bytes()==data,'Immutable runner changed'
 else:target.write_bytes(data);target.chmod(0o644)
 backup=root/('owner.before-archive-'+r['expected_policy']+'.json')
 if not backup.exists():backup.write_bytes(before)
 old=dict(p);p['runner']=str(target)
 assert all(p[k]==v for k,v in old.items() if k!='runner'),'Only runner location may change'
 temporary=path.with_suffix('.archive-writing');temporary.write_text(json.dumps(p,sort_keys=True));temporary.chmod(0o644);temporary.replace(path)
 print(json.dumps({'runner':str(target),'runner_sha256':r['runner_sha256'],'policy_sha256':hashlib.sha256(path.read_bytes()).hexdigest(),'resource_limits_changed':False,'worker_sha256':p['worker_sha256']}))
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--node',required=True);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    catalog=launch.validate(launch.load(launch.DEFAULT));node=catalog['nodes'][a.node]
    launch.require(node['adapter']=='cluster-job','Existing CI owner required')
    before=cluster_owner.query(node);launch.require(before['active']==0,'Owner busy')
    read='import pathlib,sys;sys.stdout.buffer.write(pathlib.Path('+repr(node['runner'])+').read_bytes())'
    result=subprocess.run(owner_command(node,read),capture_output=True,timeout=30,check=True)
    raw=result.stdout;launch.require(hashlib.sha256(raw).hexdigest()==node['runner_sha256'],'Runner changed before upgrade')
    patched=patch_runner(raw.decode()).encode();new_sha=hashlib.sha256(patched).hexdigest()
    evidence=ROOT/'.local/ops/ci-storage-20261111';evidence.mkdir(parents=True,exist_ok=True)
    (evidence/(a.node+'-runner-before.py')).write_bytes(raw);(evidence/(a.node+'-runner-candidate.py')).write_bytes(patched)
    if not a.apply:print(json.dumps({'status':'PLAN','node':a.node,'runner_sha256':new_sha,'resource_limits_changed':False}));return
    request={'config':node['config'],'expected_policy':node['policy_sha256'],'expected_runner':node['runner_sha256'],
             'runner':base64.b64encode(patched).decode(),'runner_sha256':new_sha,'installer':INSTALL}
    loader='import io,json,sys;r=json.load(sys.stdin);sys.stdin=io.StringIO(json.dumps(r));exec(r["installer"])'
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed before upgrade')
        result=subprocess.run(owner_command(node,loader),input=json.dumps(request).encode(),capture_output=True,timeout=60)
        launch.require(result.returncode==0,'Upgrade failed: '+result.stderr.decode(errors='replace')[-700:])
        outcome=json.loads(result.stdout);launch.atomic(evidence/(a.node+'-upgrade.json'),outcome)
        launch.require(launch.load(launch.DEFAULT)==catalog,'Catalog changed; reconcile saved upgrade outcome')
        backup=launch.DEFAULT.with_name('catalog.before-archive-'+launch.digest(catalog)[:12]+'.json')
        if not backup.exists():launch.atomic(backup,catalog)
        old_runner=node['runner'];node.update({k:outcome[k] for k in ('runner','runner_sha256','policy_sha256')})
        for program in catalog['programs'].values():
            profile=program.get('profiles',{}).get(a.node)
            if profile and profile['argv'][1]==old_runner:profile['argv'][1]=node['runner']
        launch.validate(catalog);launch.atomic(launch.DEFAULT,catalog)
    observed=cluster_owner.query(node)
    launch.require(observed['limits']==before['limits'],'Resource limits changed')
    print(json.dumps({'status':'UPGRADED','node':a.node,**outcome,'active':observed['active']}))


if __name__=='__main__':main()
