"""Run a fixed OMC core regression snapshot on an existing personal Linux owner.

No owner installation, global registration, credential copy or application
deployment. The archive is capped at 16 MiB and execution at 180 s / 768 MiB.
"""
import argparse
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch,cluster_owner

SUITES=('tests.test_runtime_contract_audit','tests.test_owner_receipt','tests.test_cluster_termination',
        'tests.test_program_launch','tests.test_launch_timing','tests.test_cluster_job','tests.test_hardcoding_fixes',
        'tests.test_cluster_node_lifecycle','tests.test_cluster_storage_transition',
        'tests.test_cluster_admission_storage','tests.test_retained_refresh','tests.test_retained_observer',
        'tests.test_development_capacity_probe','tests.test_development_canary_probe',
        'tests.test_install_retained_observer','tests.test_cluster_maintenance','tests.test_stage_capacity',
        'tests.test_cluster_archive_compaction','tests.test_feedback_evidence','tests.test_mobility_compare',
        'tests.test_mobility_replay','tests.test_feedback_scratch_adapter','tests.test_async_phase_evidence',
        'tests.test_versioned_rollout','tests.test_feedback_memory','tests.test_feedback_debian_libraries',
        'tests.test_feedback_task','tests.test_catalog_snapshot','tests.test_comparison_routes',
        'tests.test_create_proxmox_parent_catalog','tests.test_legacy_native_reconcile',
        'tests.test_retained_native_admission','tests.test_versioned_rollout_review',
        'tests.test_chu_ci','tests.test_chu_timing','tests.test_chu_phase_evidence')
WORKER='''import hashlib,json,os,pathlib,sys,unittest
root=pathlib.Path(os.environ['OMC_CLUSTER_SOURCE'])
meta=json.loads((root/'cluster-input.json').read_text())
manifest=(root/'source-manifest.json').read_bytes()
assert hashlib.sha256(manifest).hexdigest()==meta['sourceManifestSha256']
for name,sha in json.loads(manifest).items():
 p=root/name;assert p.is_file() and not p.is_symlink() and hashlib.sha256(p.read_bytes()).hexdigest()==sha,name
os.chdir(root/'repo');sys.path.insert(0,str(root/'repo'))
suite=unittest.defaultTestLoader.loadTestsFromNames(meta['suites'])
result=unittest.TextTestRunner(verbosity=2).run(suite)
report={'schema':'omc-core-regression/1','snapshotCommit':meta['revision'],'sourceManifestSha256':meta['sourceManifestSha256'],
 'tests':result.testsRun,'skipped':len(result.skipped),'expectedFindings':[test.id() for test,_ in result.expectedFailures],
 'failures':[{'test':test.id(),'trace':trace} for test,trace in result.failures],
 'errors':[{'test':test.id(),'trace':trace} for test,trace in result.errors],
 'unexpectedSuccesses':[test.id() for test in result.unexpectedSuccesses],
 'status':'PASS_WITH_OPEN_NATIVE_ADMISSION_FINDINGS' if result.wasSuccessful() and result.expectedFailures else ('PASS' if result.wasSuccessful() else 'FAIL')}
pathlib.Path(os.environ['OMC_CLUSTER_RESULT']).write_text(json.dumps(report))
raise SystemExit(0 if result.wasSuccessful() else 1)
'''


def snapshot(state):
    files={'repo/cli.py': (ROOT/'cli.py').read_bytes()}
    for dirname in ('scripts','tests','deploy','research'):
        for path in sorted((ROOT/dirname).rglob('*.py')):
            if path.is_symlink() or '__pycache__' in path.parts:continue
            files['repo/'+str(path.relative_to(ROOT))]=path.read_bytes()
    files['ORCA_SETTING/scripts/storage_guard.py']=(ROOT.parent/'ORCA_SETTING/scripts/storage_guard.py').read_bytes()
    for name in ('programs/resource-verdicts.json', 'graph/omc-trinity.jsonld'):
        files['repo/' + name] = (ROOT/name).read_bytes()
    files['repo/tests/fixtures/resource-selection-v1.json']=(ROOT/'tests/fixtures/resource-selection-v1.json').read_bytes()
    files['acceptance-worker.py']=WORKER.encode()
    launch.require(sum(map(len,files.values()))<=16*1024**2,'Bounded source snapshot')
    repo=state/'source.git'
    subprocess.run(['git','init','--bare','--quiet',str(repo)],check=True)
    env={**os.environ,'GIT_INDEX_FILE':str(state/'source.index')}
    def git(*args,data=None):
        return subprocess.check_output(['git','--git-dir='+str(repo),*args],input=data,env=env).decode().strip()
    entries=[]
    for name,data in sorted(files.items()):
        oid=git('hash-object','-w','--stdin',data=data)
        entries.append(('100644 '+oid+'\t'+name+'\0').encode())
    git('update-index','-z','--index-info',data=b''.join(entries))
    tree=git('write-tree')
    revision=git('-c','user.name=OMC core regression','-c','user.email=fixture@localhost','commit-tree',tree,'-m','Exact bounded OMC core regression source')
    manifest=json.dumps({k:hashlib.sha256(v).hexdigest() for k,v in files.items()},sort_keys=True).encode()
    files['source-manifest.json']=manifest
    files['cluster-input.json']=json.dumps({'schema':'omc-core-input/1','repository':'gj3447/orbital_motion_cloud',
        'revision':revision,'suites':list(SUITES),'sourceManifestSha256':hashlib.sha256(manifest).hexdigest(),
        'acceptanceWorkerSha256':hashlib.sha256(WORKER.encode()).hexdigest()}).encode()
    def emit(stream):
        with tarfile.open(fileobj=stream,mode='w|') as archive:
            for name,data in sorted(files.items()):
                item=tarfile.TarInfo(name);item.size=len(data);item.mode=0o600
                archive.addfile(item,io.BytesIO(data))
    return revision,emit,len(files)


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--state',required=True,type=Path)
    ap.add_argument('--node',choices=['inspect-eval-01','windows-metahumo-wsl','mac-operator'],default='inspect-eval-01')
    ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    if not a.apply:print(json.dumps({'node':a.node,'suites':SUITES,'memory_bytes':768*1024**2,'timeout_seconds':180}));return
    state=a.state.resolve();launch.require(not state.exists(),'Inspect the existing immutable run before another attempt')
    state.mkdir(parents=True,mode=0o700)
    original=launch.validate(launch.load(launch.DEFAULT));node=original['nodes'][a.node]
    launch.require(node['authority']=='Dimension Walker' and node['adapter']=='cluster-job','Existing personal source owner required')
    catalog=copy.deepcopy(original);program=copy.deepcopy(catalog['programs']['omc-core-contract-tests' if a.node=='mac-operator' else 'hoh-ci-acceptance'])
    program.update(memory_bytes=768*1024**2,timeout_seconds=180,max_output_bytes=1024**2,
                   max_disk_bytes=64*1024**2,source_ref='tests/cluster_core_regression.py')
    program['profiles']={a.node:program['profiles'][a.node]};catalog['programs']={'omc-core-contract-tests':program}
    catalog['nodes']={a.node:node};launch.validate(catalog);launch.atomic(state/'catalog.json',catalog)
    plan=launch.plan(catalog,'omc-core-contract-tests',on=a.node)
    launch.atomic(state/'plan.json',plan);launch.require(plan['status']=='READY','Selected owner is not ready')
    revision,emit,count=snapshot(state)
    staged=cluster_owner.stage(node,emit,timeout=90);launch.atomic(state/'stage.json',staged)
    source=state/'input.json';source.write_text(json.dumps({'archive_sha256':staged['sha256'],'revision':revision}))
    key='omc-core-'+revision[:16];print(json.dumps({'run':key,'node':a.node,'files':count,'bytes':staged['bytes']}),flush=True)
    result=launch.run(catalog,'omc-core-contract-tests',state/'runs',key,source,on=a.node)
    launch.atomic(state/'result.json',result)
    report=result.get('owner_receipt',{}).get('task_result') or {}
    print(json.dumps({'status':result['status'],'report':report,'node':a.node}),flush=True)
    return 0 if result['status']=='SUCCEEDED' else 1


if __name__=='__main__':raise SystemExit(main())
