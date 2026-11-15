"""Bounded 10-minute, 20-request native SHA256 observation; releases owner each time."""
import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts import program_launch as launch


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--state',type=Path,required=True);ap.add_argument('--apply',action='store_true');a=ap.parse_args()
    if not a.apply:
        print(json.dumps({'samples':20,'interval_seconds':30,'observation_seconds':600,
                          'node':'windows-metahumo','memory_bytes':128*1024**2}));return
    launch.require(os.environ.get('STORAGE_ARTIFACT_DIR'),'Use the managed local coordinator for this long observation')
    root=a.state.resolve();launch.require(not root.exists(),'Inspect existing evidence before a new cohort')
    root.mkdir(parents=True,mode=0o700)
    c=copy.deepcopy(launch.validate(launch.load(launch.DEFAULT)))
    p=copy.deepcopy(c['programs']['sha256-stdin']);p['profiles']={'windows-metahumo':p['profiles']['windows-metahumo']}
    p.update(timeout_seconds=60,memory_bytes=128*1024**2,max_output_bytes=65536)
    c['programs']={'sha256-stdin':p};launch.validate(c);launch.atomic(root/'catalog.json',c)
    rows=[];started=time.monotonic();failures=0
    for i in range(20):
        if time.monotonic()-started>=600:break
        time.sleep(max(0,started+i*30-time.monotonic()))
        key='omc-soak-'+root.name+'-'+str(i);launch.token(key)
        source=root/('input-'+str(i));data=('OMC native recovery soak '+str(i)+'\n').encode();source.write_bytes(data)
        begin=time.monotonic()
        try:
            value=launch.run(c,'sha256-stdin',root/'runs',key,source,memory=128*1024**2,on='windows-metahumo')
            launch.require(value['status']=='SUCCEEDED','Native result: '+value['status']+' '+str(value.get('reason','')))
            receipt=value['owner_receipt'];expected=hashlib.sha256(data).hexdigest()
            launch.require(Path(value['stdout']).read_text().split()==[expected,'-'],'SHA256 output differs')
            launch.require(receipt['input_sha256']==expected and receipt['active_processes_after']==0,'Input/cleanup differs')
            replay=launch.run(c,'sha256-stdin',root/'runs',key,source,memory=128*1024**2,on='windows-metahumo')
            launch.require(replay.get('replayed') and replay['owner_receipt']==receipt,'Duplicate request did not reuse its result')
            row={'sample':i,'run_id':key,'status':'PASS','seconds':round(time.monotonic()-begin,3),
                 'owner_seconds':receipt['elapsed_seconds'],'termination_seconds':receipt.get('termination_wait_seconds'),
                 'peak_bytes':receipt['peak_job_memory_bytes'],'active_after':receipt['active_processes_after']}
            failures=0
        except Exception as error:
            failures+=1;row={'sample':i,'run_id':key,'status':'FAILED_OR_DEFERRED','error':str(error)}
        rows.append(row);launch.atomic(root/'result.json',{'status':'RUNNING','samples':rows,
            'elapsed_seconds':time.monotonic()-started,'catalog_sha256':launch.digest(c)})
        print(json.dumps(row),flush=True)
        if failures>=3:break
    if len(rows)==20 and all(row['status']=='PASS' for row in rows):time.sleep(max(0,started+600-time.monotonic()))
    passed=len(rows)==20 and all(row['status']=='PASS' for row in rows)
    result={'status':'PASS' if passed else 'NOT_COMPLETE','samples':rows,'elapsed_seconds':time.monotonic()-started,
            'catalog_sha256':launch.digest(c),'owner_runner_sha256':c['nodes']['windows-metahumo']['runner_sha256']}
    launch.atomic(root/'result.json',result);print(json.dumps({'status':result['status'],'samples':len(rows),'elapsed_seconds':result['elapsed_seconds']}))
    raise SystemExit(0 if passed else 1)


if __name__=='__main__':main()
