"""PVE pressure-triggered, isolated restore and service/FS comparison. Does not pivot the production disk."""
import argparse
import datetime
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import time

if __package__:
    from .journal_archive_cycle import write, need
else:
    from journal_archive_cycle import write, need


def run(*args, timeout=40):
    return subprocess.check_output(list(map(str,args)),text=True,stderr=subprocess.PIPE,timeout=timeout).strip()


def api(route,*extra):
    return json.loads(run('pvesh','get',route,*extra,'--output-format','json'))


def qga(vmid,args,timeout=100):
    x=json.loads(run('qm','guest','exec',vmid,'--timeout',timeout,'--',*args,timeout=timeout+8))
    need(x.get('exited') and x.get('exitcode')==0,'Guest operation refused: '+str(x.get('err-data',''))[-280:])
    return x.get('out-data','')


def native_conf(p,vmid):
    return api(f"/nodes/{p['node']}/qemu/{vmid}/config",'--current','1')


def parse_backup(text):
    return dict(x.split(': ',1) for x in text.splitlines() if ': ' in x and not x.startswith('#'))


def check_hardware(p,conf,*,trial=False):
    slots={k for k in conf if re.fullmatch(r'(?:scsi|sata|virtio|ide|efidisk|tpmstate|usb|hostpci|serial|unused|net|virtiofs)\d+',k)}
    allowed={p['slot'],'ide2','efidisk0','serial0','net0'}
    need(p['slot'] in slots and slots<=allowed,'Unreviewed disk, adapter or passthrough device')
    need(not ({'args','hookscript','cicustom','ivshmem','rng0','vmstatestorage','vmstate'} & conf.keys()),
         'Guest has an external state or device dependency')
    need(not conf.get('serial0') or conf['serial0']=='socket','Unreviewed serial device')
    if 'ide2' in conf:need('media=cdrom' in conf['ide2'] and 'cloudinit' in conf['ide2'],'Unexpected CD image')
    if trial:
        need(conf['name']==p['trial_name'] and conf.get('description','').strip()==p['description'] and p['tag'] in conf.get('tags','').split(';')
             and not int(conf.get('onboot',0)) and int(conf.get('protection',0))==1,'Not the enrolled disposable VM')
        for k in slots & {p['slot'],'ide2','efidisk0'}:
            vol=conf[k].split(',')[0]
            need(vol.startswith(p['target']+':'+str(p['trial'])+'/') and
                 bool(re.search(r'/vm-'+str(p['trial'])+r'-(disk-[0-9]+\.(raw|qcow2)|cloudinit\.(raw|qcow2))$',vol)),
                 'Replica storage ownership differs')
        if 'net0' in conf:need('link_down=1' in conf['net0'].split(','),'Replica network unexpectedly connected')
    else:
        need(conf['name']==p['source_name'] and conf[p['slot']].split(',')[0]==p['source_volume'],'Source volume binding changed')


def check_target(p):
    st=api('/storage/'+p['target'])
    need(st['type']=='nfs' and st['server']+':'+st['export']==p['target_source'] and 'images' in st['content'].split(','),
         'Destination identity or image support changed')
    need(run('findmnt','--mountpoint','/mnt/pve/'+p['target'],'-n','-o','SOURCE')==p['target_source'],
         'Target mount missing or redirected')
    budget=api(f"/nodes/{p['node']}/storage/{p['target']}/status")
    need(budget['active'] and budget['avail']>p['target_reserve_bytes'],'Insufficient independent storage reserve')
    return budget


def stage(p,state,root,apply):
    source=p['source'];trial=p['trial']
    need(source!=trial and source!=p['storage_guest'] and trial!=p['storage_guest'],'Circular or self placement')
    need(run('hostname')==p['node'],'PVE node changed')
    conf=native_conf(p,source);check_hardware(p,conf);available=check_target(p)
    lvs=json.loads(run('lvs','--reportformat','json','--units','b','--nosuffix','-o','lv_name,vg_name,lv_uuid,pool_lv,data_percent,lv_size'))['report'][0]['lv']
    pool=next(v for v in lvs if v['lv_uuid']==p['pool_uuid'])
    lv=next(v for v in lvs if v['lv_uuid']==p['source_lv_uuid'])
    need(lv['vg_name']==pool['vg_name'] and lv['pool_lv']==pool['lv_name'] and
         run('lvs','--noheadings','-o','lv_uuid',run('pvesm','path',p['source_volume']))==lv['lv_uuid'],'Physical source binding changed')
    need(available['avail']>=p['target_reserve_bytes']+int(lv['lv_size']),'No room to restore the complete guest')
    intent=root/'restore-intent.json'
    if intent.exists():
        j=json.loads(intent.read_bytes())
        need(j['source']==source and j['trial']==trial and j['destination']==p['target'] and j['unit']==p['unit'],
             'Prior restore intent belongs to another policy')
        need(j['backup'].startswith(p['target']+':backup/vzdump-qemu-'+str(source)+'-'),'Unexpected backup owner')
        a=Path(run('pvesm','path',j['backup']));info=a.stat()
        need([info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]==j['backup_identity'],'Backup replaced')
        return j
    if float(pool['data_percent'])<=p['target_percent']:return {'status':'NO_PRESSURE'}
    deficit=int(lv['lv_size'])*float(lv['data_percent'])/100
    if deficit<int(pool['lv_size'])*(float(pool['data_percent'])-p['target_percent'])/100:
        return {'status':'DISK_TOO_SMALL_FOR_GOAL'}
    need(not any(v.get('vmid')==trial for v in api('/cluster/resources','--type','vm')),'Trial VMID already occupied')
    backups=api(f"/nodes/{p['node']}/storage/{p['target']}/content",'--vmid',str(source),'--content','backup')
    choices=[b for b in backups if re.fullmatch(re.escape(p['target'])+r':backup/vzdump-qemu-'+str(source)+r'-[0-9_-]+\.vma\.zst',b['volid'])
             and 0<=time.time()-b['ctime']<=p['backup_max_age']]
    need(choices,'No recent native backup')
    chosen=max(choices,key=lambda b:b['ctime']);archive=chosen['volid'];text=run('pvesm','extractconfig',archive)
    check_hardware(p,parse_backup(text));a=Path(run('pvesm','path',archive));info=a.stat()
    args=['pvesh','create',f"/nodes/{p['node']}/qemu",'--vmid',str(trial),'--archive',archive,'--storage',p['target'],
          '--bwlimit',str(p['bwlimit_kib']),'--start','0','--onboot','0','--unique','1','--ha-managed','0',
          '--name',p['trial_name'],'--description',p['description'],'--protection','1','--tags',p['tag'],'--net0','virtio,link_down=1','--output-format','json']
    if not apply:return {'status':'READY_FOR_ISOLATED_RESTORE','backup':archive}
    j={'source':source,'trial':trial,'destination':p['target'],'backup':archive,'unit':p['unit'],'created_at':time.time(),
       'backup_identity':[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns],'source_conf_sha256':hashlib.sha256(text.encode()).hexdigest(),'argv':args}
    write(intent,j)
    run('systemd-run','--unit='+p['unit'],'--property=Nice=15','--property=IOSchedulingClass=idle','--property=RuntimeMaxSec=3h',
        '--property=CPUQuota=200%','--property=TasksMax=128','--','/usr/bin/pvesh',*args[1:])
    return j


def compare(p,source,trial):
    reasons=[]
    if source['machine']!=trial['machine'] or source['boot_id']==trial['boot_id']:reasons.append('GUEST_IDENTITY')
    if source['release_sha256']!=trial['release_sha256']:reasons.append('APPLICATION_REVISION')
    for key,r in source['units'].items():
        t=trial['units'][key]
        if any(x.get('ActiveState')!='active' or int(x.get('MainPID',0))<=0 for x in (r,t)):reasons.append('SERVICE:'+key)
    def slower(base,test):
        return test>max(base*p['latency_ratio'],base+p['latency_slack_ms'])
    for key,r in source['http'].items():
        t=trial['http'][key]
        if any(x['errors'] or x['n']<20 or x['status_codes']!=[200] for x in (r,t)):reasons.append('HTTP:'+key)
        elif slower(r['p95_ms'],t['p95_ms']):reasons.append('HTTP_LATENCY:'+key)
    if slower(source['sqlite_full_sync']['p95_ms'],trial['sqlite_full_sync']['p95_ms']):reasons.append('DURABLE_WRITE_LATENCY')
    return reasons


def stop_trial(p,state,root):
    need(state.get('boot_intent') and p['trial'] not in (p['source'],p['storage_guest']),'Missing trial boot ownership')
    conf=native_conf(p,p['trial']);check_hardware(p,conf,trial=True)
    need(not any(re.fullmatch('net[0-9]+',k) for k in conf),'Trial connectivity changed')
    need(conf['digest']==state.get('isolated_config_digest'),'Trial configuration changed after isolation')
    if any(r.startswith('OWNER_EVIDENCE_LOST:') for r in state.get('reasons',[])):
        state['reasons']=sorted(set(state['reasons'])|{r for sample in state.get('comparisons',[]) for r in sample['reasons']})
    if run('qm','status',p['trial'])=='status: running':
        attempts=state.get('shutdown_attempts',0)
        need(attempts<3,'Isolated trial termination needs native task reconciliation')
        state['shutdown_attempts']=attempts+1
        write(root/'qualification.json',state)
        if attempts==0:
            run('qm','shutdown',p['trial'],'--timeout','60',timeout=85)
        else:
            # This disposable machine has no NIC, a dedicated VMID, a verified
            # restore and a durable boot intent. Never stop the source VM.
            state['reasons']=sorted(set(state['reasons'])|{'REPLICA_SHUTDOWN_TIMEOUT'})
            write(root/'qualification.json',state)
            run('qm','stop',p['trial'],'--timeout','45',timeout=75)
    need(run('qm','status',p['trial'])=='status: stopped','Trial not stopped')
    state.update(phase='NOT_QUALIFIED' if state['reasons'] else 'QUALIFIED',finished=time.time())
    write(root/'qualification.json',state)
    return {'phase':state['phase'],'reasons':state['reasons']}


def cycle(p,root,state,apply):
    if state.get('disposal',{}).get('phase')=='REMOVED':
        return {'phase':state['phase'],'trial':'REMOVED','reasons':state['reasons']}
    if state.get('phase') in ('NOT_QUALIFIED','QUALIFIED','STOPPED_UNCERTAIN'):
        return {k:state.get(k) for k in ('phase','reasons','upid')}
    if state.get('phase')=='STOP_INTENT' and apply:return stop_trial(p,state,root)
    j=stage(p,state,root,apply)
    if 'status' in j:return j
    tasks=api(f"/nodes/{p['node']}/tasks",'--source','all','--vmid',str(p['trial']),'--typefilter','qmrestore','--limit','15')
    records=[t for t in tasks if t['node']==p['node'] and str(t['id'])==str(p['trial']) and t['starttime']>=int(j['created_at'])-2]
    if not records:return {'phase':'RESTORE_INTENT_AWAITING_NATIVE_TASK'}
    need(len(records)==1 and state.get('upid',records[0]['upid'])==records[0]['upid'],'Ambiguous native restore')
    t=records[0];upid=t['upid']
    if t['status']=='RUNNING':return {'phase':'RESTORING','upid':upid}
    result=api(f"/nodes/{p['node']}/tasks/{upid}/status")
    need(result['status']=='stopped' and result.get('exitstatus')=='OK','Native restore did not verify')
    vmid=p['trial']; conf=native_conf(p,vmid);check_hardware(p,conf,trial=True)
    need(not conf.get('lock'),'Restore still holds the guest lock')
    current=run('qm','status',vmid)
    if not apply:return {'phase':'RESTORED','upid':upid,'native_state':current}
    state['upid']=upid
    path=root/'qualification.json'
    if 'net0' in conf:
        need(current=='status: stopped','Connected test hardware must remain stopped')
        run('qm','set',vmid,'--delete','net0','--digest',conf['digest'])
        conf=native_conf(p,vmid);check_hardware(p,conf,trial=True)
    need(not any(re.fullmatch('net[0-9]+',k) for k in conf),'Guest cannot be started with a NIC')
    if current=='status: stopped':
        need(not state.get('boot_intent'),'Trial already received a boot intent; reconcile it')
        resources=api(f"/nodes/{p['node']}/status")
        if resources['memory']['available']<int(conf['memory'])*1024**2+p['host_memory_reserve']:
            return {'phase':'WAIT_HOST_MEMORY'}
        state.update(phase='BOOTING',boot_intent=time.time(),isolated_config_digest=conf['digest'])
        write(path,state)
        run('qm','start',vmid,timeout=90)
        return {'phase':'BOOTING','upid':upid}
    need(current=='status: running' and state.get('boot_intent'),'Unowned running trial')
    def sample(v):
        code=Path(__file__).with_name('guest_storage_probe.py').read_text()
        return json.loads(qga(v,['/usr/bin/python3','-ISB','-c',code,json.dumps(p['probe'])],125))
    if time.time()-state['boot_intent']>900:
        state.update(phase='STOP_INTENT',reasons=['GUEST_AGENT_OR_SERVICES_TIMEOUT']);write(path,state);return {'phase':'STOP_INTENT'}
    if not state.get('prepared'):
        try:
            machine=qga(vmid,['cat','/etc/machine-id'],12).strip()
        except (subprocess.SubprocessError,ValueError):return {'phase':'WAIT_GUEST_AGENT'}
        need(machine==p['probe']['machine_id'],'Wrong restored guest')
        for addr in p['loopback_addresses']:
            ip=ipaddress.IPv4Address(addr);need(ip.is_private and not ip.is_multicast,'Private guest address required')
            qga(vmid,['ip','addr','replace',str(ip)+'/32','dev','lo'])
        for unit in p['probe']['units']:
            need(re.fullmatch('[a-zA-Z0-9_.@-]+\\.service',unit),'Invalid unit')
            qga(vmid,['systemctl','start','--no-block',unit])
        state['prepared']=time.time();write(path,state)
        return {'phase':'WAIT_SERVICE_SETTLE'}
    if time.time()-state['prepared']<30:return {'phase':'WAIT_SERVICE_SETTLE'}
    previous=state.get('comparisons',[])
    if previous and time.time()-previous[-1]['at']<30:return {'phase':'WAIT_BETWEEN_SAMPLES'}
    try:
        baseline=sample(p['source']);test=sample(vmid)
        reasons=compare(p,baseline,test)
        previous.append({'at':time.time(),'source':baseline,'trial':test,'reasons':reasons})
    except (subprocess.SubprocessError,ValueError,OSError,KeyError) as error:
        reasons=['PROBE_UNAVAILABLE:'+type(error).__name__]
        previous.append({'at':time.time(),'reasons':reasons})
    state.update(phase='COMPARING',comparisons=previous,reasons=reasons)
    if (len(previous)>=2 and previous[-2]['reasons']==reasons) or len(previous)>=3:
        if len(previous)>=3 and previous[-2]['reasons']!=reasons:
            reasons=sorted(set(r for comparison in previous for r in comparison['reasons']))+['UNSTABLE_COMPARISON']
        state.update(phase='STOP_INTENT',reasons=reasons)
    write(path,state)
    return {'phase':state['phase'],'reasons':state['reasons']}


def dispose(p,root,state,apply):
    """Release only disks of this stopped, identified test guest after persisting its results."""
    need(state.get('phase') in ('QUALIFIED','NOT_QUALIFIED') and state.get('boot_intent') and state.get('finished')
         and p['trial'] not in (p['source'],p['storage_guest']),'No terminal disposable trial')
    record=state.get('disposal',{})
    if record.get('phase')=='REMOVED':return record
    intent=json.loads((root/'restore-intent.json').read_bytes())
    need(intent['trial']==p['trial'] and intent['source']==p['source'] and intent['destination']==p['target'],'Restore identity changed')
    # Verify the original backup still exists on the same destination before releasing the replica.
    check_target(p)
    info=Path(run('pvesm','path',intent['backup'])).stat()
    need([info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]==intent['backup_identity'],'Source backup changed')
    exists=any(r.get('vmid')==p['trial'] for r in api('/cluster/resources','--type','vm'))
    if exists:
        conf=native_conf(p,p['trial'])
        check_hardware(p,{**conf,'protection':1},trial=True)
        need(not any(re.fullmatch('net[0-9]+',k) for k in conf) and not conf.get('lock') and
             run('qm','status',p['trial'])=='status: stopped','Trial is not isolated and stopped')
        need(not any(r.get('name')!='current' for r in api(f"/nodes/{p['node']}/qemu/{p['trial']}/snapshot")),
             'An additional snapshot has an owner')
        stable=hashlib.sha256(json.dumps({k:v for k,v in conf.items() if k not in ('digest','protection')},
                                         sort_keys=True).encode()).hexdigest()
        if not record:
            need(conf['digest']==state['isolated_config_digest'] and int(conf.get('protection',0))==1,
                 'Trial changed since the isolated boot')
            volumes=[conf[k].split(',')[0] for k in (p['slot'],'ide2','efidisk0') if k in conf]
            record={'phase':'RETIRE_INTENT','config':stable,'volumes':volumes}
            if not apply:return {'phase':'DISPOSAL_READY','volumes':volumes}
            state['disposal']=record;write(root/'qualification.json',state)
        need(record['config']==stable,'Trial changed after disposal intent')
        if not apply:return record
        if int(conf.get('protection',0))==1:run('qm','set',p['trial'],'--protection','0','--digest',conf['digest'])
        again=native_conf(p,p['trial'])
        need(not int(again.get('protection',0)) and all(again.get(k)==v for k,v in conf.items() if k not in ('digest','protection'))
             and set(again)-set(conf)<={'protection'},'Foreign configuration change before disposal')
        run('qm','destroy',p['trial'],'--destroy-unreferenced-disks','0',timeout=120)
    need(record.get('phase')=='RETIRE_INTENT' and
         not any(r.get('vmid')==p['trial'] for r in api('/cluster/resources','--type','vm')),
         'Trial disappearance cannot be attributed')
    for volume in record['volumes']:
        need(not os.path.lexists(run('pvesm','path',volume)),'Trial volume still exists')
    if apply:
        record.update(phase='REMOVED',at=time.time());write(root/'qualification.json',state)
    return record


def main():
    ap=argparse.ArgumentParser(description=__doc__);ap.add_argument('--policy',type=Path,required=True);ap.add_argument('--apply',action='store_true')
    ap.add_argument('--retire-trial',action='store_true',help='Check or retire only the completed disposable replica')
    args=ap.parse_args();file=args.policy;st=file.lstat()
    need(os.geteuid()==0 and file.resolve()==file and stat.S_ISREG(st.st_mode) and st.st_uid==0 and not st.st_mode&0o077,'Root-private owner policy required')
    p=json.loads(file.read_bytes());root=Path(p['root'])
    need(p['schema']=='omc-pve-capacity-trial/1' and root.is_relative_to('/var/lib/omc-pool-recovery') and root.resolve()==root,'Invalid recovery owner')
    need(0<p['target_percent']<100 and 0<p['latency_ratio']<=10 and 0<=p['latency_slack_ms']<=100 and 1024<=p['bwlimit_kib']<=131072,
         'Invalid trial limits')
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (root/'trial.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        path=root/'qualification.json';state=json.loads(path.read_bytes()) if path.exists() else {}
        pin=hashlib.sha256(file.read_bytes()).hexdigest()
        need(state.get('policy',pin)==pin,'Policy changed during an existing trial')
        state['policy']=pin
        try:
            result=dispose(p,root,state,args.apply) if args.retire_trial else cycle(p,root,state,args.apply)
        except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError) as error:
            if args.apply and state.get('boot_intent') and state.get('phase') not in ('QUALIFIED','NOT_QUALIFIED'):
                reasons=set(state.get('reasons',[]))
                for sample in state.get('comparisons',[]):reasons.update(sample['reasons'])
                reasons.add('OWNER_EVIDENCE_LOST:'+type(error).__name__)
                state.update(phase='STOP_INTENT',reasons=sorted(reasons))
                write(path,state)
            raise
        print(json.dumps(result))


if __name__=='__main__':main()
