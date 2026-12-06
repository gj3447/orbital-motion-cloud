#!/usr/bin/env python3
"""Return unused extents from one registered running PVE container root under pool pressure."""
import argparse
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess

TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9+_.-]{0,126}\Z')


def need(ok, why):
    if not ok:
        raise ValueError(why)


def run(argv):
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=120).stdout.strip()


def observe(policy, command):
    ct = str(policy['ct_id'])
    need(type(policy['ct_id']) is int and 100<=policy['ct_id']<1_000_000_000, 'Invalid CT ID')
    vg, pool = policy['vg'],policy['pool']
    need(all(TOKEN.fullmatch(value) for value in (vg,pool,policy['pool_uuid'],policy['root_uuid'])), 'Invalid volume binding')
    root = policy['root_volume']
    need(isinstance(root,str) and re.fullmatch(r'[A-Za-z0-9][\w.-]*:[A-Za-z0-9][\w.-]*',root),'Invalid root volume')
    conf = command(['pct','config',ct,'--current','1']).splitlines()
    roots = [line.removeprefix('rootfs: ').split(',',1)[0] for line in conf if line.startswith('rootfs: ')]
    need(roots==[root] and not any(line.startswith('lock:') for line in conf),'CT root changed or locked')
    need(command(['pct','status',ct])=='status: running','CT is not running')
    root_path=command(['pvesm','path',root])
    need(root_path.startswith('/dev/'+vg+'/') and TOKEN.fullmatch(Path(root_path).name),'Root no longer in registered VG')
    records=json.loads(command(['lvs','--reportformat','json','--units','b','--nosuffix','-o',
        'vg_name,lv_name,lv_uuid,pool_lv,lv_attr,lv_size,chunksize','/dev/'+vg+'/'+pool,root_path]))['report'][0]['lv']
    data,=[r for r in records if r['lv_uuid']==policy['pool_uuid']]
    volume,=[r for r in records if r['lv_uuid']==policy['root_uuid']]
    need(data['lv_attr'].startswith('t') and data['vg_name']==vg and data['lv_name']==pool and
         volume['lv_attr'].startswith('V') and volume['vg_name']==vg and volume['pool_lv']==pool and
         volume['lv_name']==Path(root_path).name,'Physical pool or CT identity differs')
    mapper=vg.replace('-','--')+'-'+pool.replace('-','--')+'-tpool'
    status=command(['dmsetup','status',mapper]).split()
    need(len(status)>=9 and status[2]=='thin-pool' and 'rw' in status and 'discard_passdown' in status,
         'Thin pool is not read-write with discard')
    used,total=map(int,status[5].split('/'));chunk=int(data['chunk_size'])
    need(chunk>0 and 0<=used<=total and total*chunk==int(data['lv_size']), 'Unexpected thin pool geometry')
    return used,total,chunk


def cycle(policy, command=run):
    threshold=policy['start_percent']
    need(type(threshold) in (int,float) and 0<threshold<100,'Invalid pressure limit')
    used,total,chunk=observe(policy,command)
    result={'schema':'omc-root-discard/1','ct_id':policy['ct_id'],'at':datetime.now(timezone.utc).isoformat(),
            'pool_uuid':policy['pool_uuid'],'before_chunks':used,'total_chunks':total,'chunk_bytes':chunk}
    if 100*used < threshold*total:
        return dict(result,status='BELOW_THRESHOLD')
    command(['pct','fstrim',str(policy['ct_id']),'--ignore-mountpoints','1'])
    after,confirm_total,confirm_chunk=observe(policy,command)
    need((total,chunk)==(confirm_total,confirm_chunk),'Pool geometry changed during observation')
    return dict(result,status='MEASURED',after_chunks=after,net_pool_decrease_bytes=(used-after)*chunk)


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--policy',type=Path,required=True);a=p.parse_args()
    s=a.policy.lstat()
    need(a.policy.resolve()==a.policy.absolute() and stat.S_ISREG(s.st_mode) and s.st_uid==0 and not s.st_mode&0o022 and
         s.st_size<=8192 and os.geteuid()==0,'Expected a root-owned PVE policy')
    with open('/run/omc-pool-root-discard.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        print(json.dumps(cycle(json.loads(a.policy.read_bytes()))),flush=True)


if __name__=='__main__':main()
