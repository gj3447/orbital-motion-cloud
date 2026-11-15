"""Bounded Windows-only CUDA environment installation using the existing owner lock.

Run on Windows with the currently installed windows_job.py path. CUDA wheels
come from the official PyTorch index and the selected wheel hash is fixed.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import venv

WHEEL = 'https://download-r2.pytorch.org/whl/cu128/torch-2.11.0%2Bcu128-cp310-cp310-win_amd64.whl#sha256=7c792fe95ad5edaf622cf9e4f5573f5aecf2bc0654c7e866eda6134088f95d72'


def worker(root):
    root=Path(root); environment=root/'venv'
    for name in ('tmp','cache'): (root/name).mkdir(exist_ok=True)
    os.environ.update(TMP=str(root/'tmp'),TEMP=str(root/'tmp'),PIP_CACHE_DIR=str(root/'cache'),
                      PIP_DISABLE_PIP_VERSION_CHECK='1',PYTHONNOUSERSITE='1')
    venv.EnvBuilder(with_pip=True).create(environment)
    python=environment/'Scripts/python.exe'
    subprocess.run([str(python),'-m','pip','install','--no-cache-dir','--disable-pip-version-check',
                    '--report',str(root/'install-report.json'),WHEEL,'numpy==2.2.6'],check=True,timeout=1500)
    probe='import torch,json; assert torch.cuda.is_available(); x=torch.arange(1024,device="cuda",dtype=torch.float32); y=x.square().sum(); torch.cuda.synchronize(); print(json.dumps({"torch":torch.__version__,"cuda":torch.version.cuda,"device":torch.cuda.get_device_name(0),"capability":torch.cuda.get_device_capability(0),"sum_squares":y.item()}))'
    r=subprocess.run([str(python),'-c',probe],capture_output=True,check=True,timeout=60)
    info=json.loads(r.stdout); print(json.dumps(info),flush=True)
    freeze=subprocess.run([str(python),'-m','pip','freeze','--all'],capture_output=True,check=True,timeout=30).stdout
    (root/'requirements.installed.txt').write_bytes(freeze)
    manifest={'schema':'omc-windows-gpu-environment/1','python':str(python),
              'python_sha256':hashlib.sha256(python.read_bytes()).hexdigest(),'probe':info,
              'requirements_sha256':hashlib.sha256(freeze).hexdigest(),'wheel':WHEEL,'installed_at_epoch':time.time()}
    (root/'environment.json').write_text(json.dumps(manifest,sort_keys=True),encoding='utf-8')


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--worker',action='store_true')
    ap.add_argument('--root',required=True);ap.add_argument('--runner');ap.add_argument('--config')
    a=ap.parse_args()
    if a.worker: worker(a.root);return 0
    spec=importlib.util.spec_from_file_location('omc_windows_owner',a.runner)
    owner=importlib.util.module_from_spec(spec);spec.loader.exec_module(owner)
    p=owner.policy(a.config);root=Path(a.root)
    owner.require(not root.exists(),'GPU environment already exists; inspect its result before retry')
    owner.require(owner.resources()['available_bytes']>=p['reserve_bytes']+4*1024**3,'MEMORY_RESERVE')
    with owner.Lock(Path(p['state_root'])/'owner.lock'):
        root.mkdir(parents=True);(root/'input').write_bytes(b'')
        result=owner.job([sys.executable,str(Path(__file__).resolve()),'--worker','--root',str(root)],root,
                         4*1024**3,p['cpu_rate'],1800,1024**2,12*1024**3)
        result['status']='SUCCEEDED' if result['returncode']==0 and not result['reason'] else 'FAILED'
        owner.write(root/'setup-result.json',result);print(json.dumps(result));return 0 if result['status']=='SUCCEEDED' else 2


if __name__=='__main__':raise SystemExit(main())
