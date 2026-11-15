#!/usr/bin/env python3
"""Install the personal D-drive owner and bind its verified tasks to OMC."""
import argparse
import base64
import copy
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch, windows_owner

INSTALL=r'''
$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'
$r=$global:OMCInstallRequest
$root='D:\OMC'; $state=Join-Path $root 'runs'
if ((Get-PSDrive D).Free -lt 2GB) { throw 'DISK_RESERVE' }
$pythonHash=(Get-FileHash -LiteralPath $r.python -Algorithm SHA256).Hash.ToLower()
$release=Join-Path $root ('runtime\'+$r.sha256)
New-Item -ItemType Directory -Force -Path $release,$state | Out-Null
$runner=Join-Path $release 'windows_job.py'
$bytes=[Convert]::FromBase64String($r.source)
$actual=([BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash($bytes))).Replace('-','').ToLower()
if ($actual -ne $r.sha256) { throw 'Source hash mismatch' }
if (Test-Path -LiteralPath $runner) {
  if ((Get-FileHash -LiteralPath $runner -Algorithm SHA256).Hash.ToLower() -ne $actual) { throw 'Existing release mismatch' }
} else { [IO.File]::WriteAllBytes($runner,$bytes) }
$policy=[ordered]@{schema='omc-windows-owner/1';enabled=$true;host_uid='host:windows-metahumo';state_root=$state;
 max_memory_bytes=8589934592;reserve_bytes=8589934592;cpu_rate=5000;max_seconds=7200;
 max_output_bytes=8388608;max_state_bytes=268435456;python_sha256=$pythonHash;
 tasks=@('sha256-stdin','gzip-stdin','python-version','python-unittest-bundle')}
$config=Join-Path $root 'owner.json'
$text=$policy | ConvertTo-Json -Depth 5 -Compress
if (Test-Path -LiteralPath $config) {
  $old=Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
  if ($old.schema -ne 'omc-windows-owner/1' -or $old.host_uid -ne 'host:windows-metahumo') { throw 'Foreign owner configuration' }
  if ($old.enabled -ne $true) { throw 'Owner revoked; preserve disabled policy' }
  if ($old.python_sha256 -ne $pythonHash) { throw 'Interpreter changed; review the owner policy first' }
  $oldHash=(Get-FileHash -LiteralPath $config -Algorithm SHA256).Hash.ToLower()
  $backup=$config+'.before-'+$oldHash
  if (!(Test-Path -LiteralPath $backup)) { Copy-Item -LiteralPath $config -Destination $backup }
} else {
  [IO.File]::WriteAllText($config+'.writing',$text,[Text.UTF8Encoding]::new($false))
  Move-Item -LiteralPath ($config+'.writing') -Destination $config
}
if ($r.gpu_environment) {
  $lock=[IO.File]::Open((Join-Path $state 'owner.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::ReadWrite)
  try {
    $lock.Lock(0,1)
    foreach($record in @(Get-ChildItem -LiteralPath $state -Directory | ForEach-Object {Join-Path $_.FullName 'run.json'})) {
      if (Test-Path -LiteralPath $record) {
        $run=Get-Content -LiteralPath $record -Raw | ConvertFrom-Json
        if ($run.status -notin @('SUCCEEDED','FAILED','CANCELLED')) {throw 'Unresolved owner run blocks upgrade'}
      }
    }
    $old=Get-Content -LiteralPath $config -Raw | ConvertFrom-Json
    if($old.gpu -and $old.gpu.enabled -ne $true){throw 'GPU owner revoked'}
    $manifest=Join-Path $r.gpu_environment 'environment.json'
    $envInfo=Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json
    if($envInfo.schema -ne 'omc-windows-gpu-environment/1'){throw 'GPU environment schema'}
    if((Get-FileHash -LiteralPath $envInfo.python -Algorithm SHA256).Hash.ToLower() -ne $envInfo.python_sha256){throw 'GPU interpreter changed'}
    $gpu=[ordered]@{enabled=$true;python=$envInfo.python;python_sha256=$envInfo.python_sha256;manifest=$manifest;
      manifest_sha256=(Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash.ToLower();
      torch_version=$envInfo.probe.torch;cuda_version=$envInfo.probe.cuda;uuid=$r.gpu_uuid;
      allocator_bytes=4294967296;reserve_bytes=2147483648}
    if($old.gpu){$gpu.allocator_bytes=$old.gpu.allocator_bytes;$gpu.reserve_bytes=$old.gpu.reserve_bytes}
    $old | Add-Member -MemberType NoteProperty -Name gpu -Value $gpu -Force
    $old.tasks=@($old.tasks+@('torch-inference-bundle','torch-training-bundle') | Select-Object -Unique)
    [IO.File]::WriteAllText($config+'.writing',($old|ConvertTo-Json -Depth 8 -Compress),[Text.UTF8Encoding]::new($false))
    Move-Item -LiteralPath ($config+'.writing') -Destination $config -Force
  } finally { $lock.Dispose() }
}
& $r.python $runner --config $config status
if ($LASTEXITCODE -ne 0) { throw 'Installed status failed' }
'''


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--apply',action='store_true')
    ap.add_argument('--python',default=r'C:\Users\gj344\AppData\Local\Programs\Python\Python310\python.exe')
    ap.add_argument('--catalog',type=Path,default=launch.DEFAULT)
    ap.add_argument('--gpu-environment',help='Verified existing personal Windows GPU environment directory')
    a=ap.parse_args(); source=(ROOT/'scripts/windows_job.py').read_bytes(); sha=hashlib.sha256(source).hexdigest()
    if not a.apply:
        print(json.dumps({'status':'PLAN','node':'windows-metahumo','root':'D:\\OMC','runner_sha256':sha,
                          'tasks':['sha256-stdin','gzip-stdin','python-version','python-unittest-bundle']})); return 0
    c=launch.validate(launch.load(a.catalog)); original=copy.deepcopy(c)
    launch.require(c['nodes']['windows-metahumo']['authority']=='Dimension Walker','Personal Windows authority')
    if c['nodes']['windows-metahumo']['adapter']=='windows-job':
        old_status=windows_owner.query(c['nodes']['windows-metahumo'])
        launch.require(not old_status['busy'],'Existing Windows owner is busy')
    else: old_status={}
    gpu_uuid=None
    if a.gpu_environment:
        windows_owner.absolute(a.gpu_environment)
        devices=old_status.get('gpu',{}).get('devices',[])
        launch.require(len(devices)==1,'Choose an explicitly observed GPU before enrollment')
        gpu_uuid=devices[0]['uuid']
    loader="$r=[Console]::In.ReadLine() | ConvertFrom-Json; $global:OMCInstallRequest=$r; & ([ScriptBlock]::Create($r.installer))"
    script=base64.b64encode(loader.encode('utf-16-le')).decode()
    r=subprocess.run([*launch.SSH,'windows-metahumo','powershell.exe -NoProfile -NonInteractive -EncodedCommand '+script],
        input=json.dumps({'python':a.python,'sha256':sha,'source':base64.b64encode(source).decode(),
                          'gpu_environment':a.gpu_environment,'gpu_uuid':gpu_uuid,'installer':INSTALL}).encode()+b'\n',
        capture_output=True,timeout=40)
    launch.require(r.returncode==0,'Windows install failed: '+r.stderr.decode(errors='replace')[-1200:])
    raw=json.loads(r.stdout); launch.require(raw['runner_sha256']==sha,'Installed artifact mismatch')
    n=c['nodes']['windows-metahumo']; n.update(adapter='windows-job',ssh=['windows-metahumo'],python=a.python,
        runner='D:\\OMC\\runtime\\'+sha+'\\windows_job.py',config='D:\\OMC\\owner.json',state_root='D:\\OMC\\runs',
        reserve_bytes=8*launch.GIB,max_job_bytes=8*launch.GIB,
        **{k:raw[k] for k in ('runner_sha256','policy_sha256','python_sha256')})
    windows_owner.validate_identity(n,raw)
    for task in raw['tasks']:
        p=c['programs'].setdefault(task,dict(kind='batch',memory_bytes=512*1024**2,timeout_seconds=300,
            max_disk_bytes=32*1024**2,max_output_bytes=1024**2,stdin='workload-data',profiles={},
            source_ref='docs/PROGRAM_LAUNCH.md:Windows owner'))
        if task.startswith('torch-'): p.update(memory_bytes=4*1024**3,timeout_seconds=600)
        p['profiles']['windows-metahumo']={'argv':[n['python'],n['runner'],'--worker',task],
                                         'cwd':n['state_root'],'executable_sha256':raw['python_sha256']}
    launch.validate(c)
    with a.catalog.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        launch.require(launch.load(a.catalog)==original,'Catalog changed; installed owner retained, binding not applied')
        backup=a.catalog.with_name('catalog.before-windows-'+launch.digest(original)[:12]+'.json')
        if not backup.exists(): launch.atomic(backup,original); backup.chmod(0o600)
        launch.atomic(a.catalog,c)
    print(json.dumps({'status':'INSTALLED_AND_BOUND','node':'windows-metahumo','tasks':raw['tasks'],
                      'owner':{k:raw[k] for k in ('host_uid','runner_sha256','policy_sha256')},'limits':raw['limits']})); return 0


if __name__=='__main__': raise SystemExit(main())
