"""Read the existing LVM autoextend policy and the native restore/latency decision."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from decimal import Decimal, ROUND_CEILING


def need(ok,msg):
    if not ok:raise ValueError(msg)


def private_json(path,uid):
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==uid and not st.st_mode & 0o077 and
         st.st_size<=512*1024,'Unexpected private evidence file')
    return json.loads(path.read_bytes())


def capacity(size,percent,target,extent,free,step):
    need(size>0 and extent>0 and free>=0 and 0<target<100 and 0<=percent<=100 and 0<step<=100,'Invalid LV measurement')
    used=Decimal(size)*min(Decimal(100),Decimal(str(percent))+Decimal('0.01'))/100
    add=max(Decimal(0),used*100/Decimal(str(target))-size)
    round_extents=lambda n:int((n/extent).to_integral_value(rounding=ROUND_CEILING))*extent
    return {'used_percent':percent,'configured_percent_step_bytes':round_extents(Decimal(size)*step/100),
            'vg_free_bytes':free,'added_bytes_to_target':round_extents(add),
            'reclaim_bytes_to_target':max(0,int((used-size*Decimal(str(target))/100).to_integral_value(rounding=ROUND_CEILING)))}


def host_view(locator):
    p=private_json(Path(locator['policy']),0)
    pin=hashlib.sha256(Path(locator['policy']).read_bytes()).hexdigest()
    need(pin==locator['sha256'] and p['pool_uuid']==locator['pool_uuid'] and p['schema']=='omc-pve-capacity-trial/1',
         'Trial policy or pool changed')
    def run(*args):return subprocess.check_output(args,text=True,timeout=15).strip()
    volumes=json.loads(run('lvs','--reportformat','json','--units','b','--nosuffix','-o',
            'vg_name,lv_name,lv_uuid,pool_lv,lv_size,data_percent,lv_profile,seg_monitor,vg_extent_size,vg_free'))['report'][0]['lv']
    lv=next(r for r in volumes if r['lv_uuid']==p['pool_uuid'])
    profile=['--metadataprofile',lv['lv_profile']] if lv['lv_profile'] else []
    policy=run('lvmconfig','--type','full',*profile,'activation/thin_pool_autoextend_threshold','activation/thin_pool_autoextend_percent')
    values={k:int(v) for k,v in re.findall(r'(thin_pool_autoextend_[a-z]+)\s*=\s*(\d+)',policy)}
    start=values['thin_pool_autoextend_threshold']
    observed=capacity(int(lv['lv_size']),float(lv['data_percent']),p['target_percent'],int(lv['vg_extent_size']),int(lv['vg_free']),values['thin_pool_autoextend_percent'])
    observed.update(threshold_percent=start,step_percent=values['thin_pool_autoextend_percent'],monitor=lv['seg_monitor'])
    observed['status']='NATIVE_MONITOR_DISABLED'
    if start<100 and lv['seg_monitor'].strip()=='monitored':
        observed['status']='BELOW_DATA_THRESHOLD'
        if observed['used_percent']>=start:
            # LVM can request several increments when the pool already exceeds
            # its threshold. Only its dry run measures the actual policy request.
            proc=subprocess.run(['lvextend','--test','--usepolicies',lv['vg_name']+'/'+lv['lv_name']],
                                env={**os.environ,'LC_ALL':'C'},capture_output=True,text=True,timeout=18)
            shortage=re.search(r'Insufficient free space: (\d+) extents needed, but only (\d+) available',
                               proc.stdout+proc.stderr)
            if proc.returncode and shortage:
                unit=int(lv['vg_extent_size'])
                observed.update(status='INSUFFICIENT_VG_EXTENTS',native_required_bytes=int(shortage[1])*unit,
                                native_available_bytes=int(shortage[2])*unit)
            else:
                observed['status']='NATIVE_DRY_RUN_ACCEPTED' if proc.returncode==0 else 'NATIVE_DRY_RUN_UNAVAILABLE'
    path=Path(p['root'])/'qualification.json'
    trial={'source_vm':p['source'],'trial_vm':p['trial'],'target_storage':p['target'],'phase':'AWAITING_NATIVE_EVIDENCE'}
    source=next((r for r in volumes if r['lv_uuid']==p.get('source_lv_uuid') and
                 r['pool_lv']==lv['lv_name'] and r['vg_name']==lv['vg_name']),None)
    if source is not None:
        # Thin-LV gauges include shared extents; this is an optimistic estimate, not a release credit.
        percent=Decimal(source['data_percent'])
        need(0<=percent<=100,'Invalid source LV measurement')
        trial.update(source_volume=p['source_volume'],source_volume_uuid=source['lv_uuid'],
                     source_allocated_estimate_bytes=int(Decimal(source['lv_size'])*percent/100))
    if path.exists():
        s=private_json(path,0);need(s['policy']==pin,'Foreign trial evidence')
        reasons=list(s.get('reasons',[]))
        comps=s.get('comparisons',[])
        if s.get('phase')=='NOT_QUALIFIED':
            reasons=sorted(set(reasons)|{r for a in comps for r in a['reasons']})
        trial.update(phase=s['phase'],reasons=reasons,finished=s.get('finished'),upid=s.get('upid'),
                     disposal=s.get('disposal',{}).get('phase'),comparisons=len(comps),
                     commit_p95_ms=[{'source':a['source']['sqlite_full_sync']['p95_ms'],'trial':a['trial']['sqlite_full_sync']['p95_ms']}
                                    for a in comps if 'source' in a and 'trial' in a])
    return {'schema':'omc-placement-alternatives/1','pool_uuid':p['pool_uuid'],'observed_at':time.time(),
            'native_growth':observed,'vm_trial':trial}


if __name__=='__main__':
    import sys
    print(json.dumps(host_view(json.loads(sys.argv[1]))))
