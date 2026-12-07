"""Bounded pressure response for enrolled Linux guests' archived system journals."""
import argparse
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
import sys
import time

MIB=1024**2
HERE=Path(__file__).resolve().parent
if __package__:
    from . import guest_backup
    from .pool_placement_evidence import private_json
else:
    sys.path.insert(0,str(HERE))
    import guest_backup
    from pool_placement_evidence import private_json

SSH=['ssh','-T','-o','BatchMode=yes','-o','StrictHostKeyChecking=yes','-o','ConnectTimeout=8',
     '-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3']
PRESERVE={'JOURNAL_INTEGRITY_FAILED','SOURCE_NOT_SEALED','BUNDLE_INELIGIBLE','BUNDLE_DIGEST_MISMATCH','BUNDLE_MANIFEST_MISMATCH'}


def need(ok,why):
    if not ok:raise ValueError(why)


def call(args,timeout=30):
    r=subprocess.run(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    need(r.returncode==0,r.stderr.decode(errors='replace')[-400:] or 'Command refused')
    return r.stdout


def write(path,value):
    fd,tmp=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w') as f:
            json.dump(value,f,allow_nan=False);f.flush();os.fsync(f.fileno())
        os.replace(tmp,path)
        d=os.open(path.parent,os.O_DIRECTORY)
        try:os.fsync(d)
        finally:os.close(d)
    finally:Path(tmp).unlink(missing_ok=True)


def read_policy(path):
    st=path.lstat()
    need(path.resolve()==path and stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid()
         and not st.st_mode&0o077 and st.st_size<=32768,'Use a direct private owner policy')
    p=json.loads(path.read_bytes())
    need(p['schema']=='omc-journal-archive/1' and 1<=len(p['guests'])<=16 and len(p['stores'])==2,'Invalid policy')
    need(86400<=p['age']<=366*86400 and 256*MIB<=p['batch']<=2*1024*MIB
         and MIB<=p['rate']<=64*MIB and p['reserve']>=1024*MIB and p['batch']<=p['archive_cap']<=256*1024*MIB,
         'Invalid archive bounds')
    for host in [p['pve'],p['nas']]+[g['ssh'] for g in p['guests']]:
        need(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._@-]{0,190}',host),'Invalid SSH owner')
    ids=set()
    for g in p['guests']:
        need(g['kind'] in ('vm','ct') and type(g['id']) is int and g['id']>=100 and g['id'] not in ids
             and re.fullmatch('[0-9a-f]{32}',g['machine']) and type(g.get('root_fsid')) is int
             and g.get('root_source') and g.get('volume_uuid'),
             'Invalid guest binding')
        ids.add(g['id'])
        if 'release_inputs' in g:
            need(g['release_inputs'] is True and g['kind']=='vm','Release inputs need an enrolled VM')
        need(g['kind']!='ct' or g['ssh']==p['pve'],'CT access must use its host')
    need(len({g['machine'] for g in p['guests']})==len(ids),'Duplicate journal source')
    return p


def cmd(host,argv):
    return [*SSH,host,shlex.join(argv)]


def stalled(p):
    limits=p.get('max_full_avg10',{})
    if not limits:return {}
    need(set(limits)=={'memory','io'} and all(type(v) in (float,int) and 0<=v<=100 for v in limits.values()),
         'Invalid PSI budgets')
    code="import json,pathlib;print(json.dumps({k:float(next(x.split('=')[1] for line in pathlib.Path('/proc/pressure',k).read_text().splitlines() if line.startswith('full ') for x in line.split() if x.startswith('avg10='))) for k in ('io','memory')}))"
    actual=json.loads(call(cmd(p['pve'],['python3','-Ic',code])))
    need(all(type(actual[k]) in (int,float) and 0<=actual[k]<=100 for k in limits),'Invalid host pressure sample')
    return {k:actual[k] for k in limits if actual[k]>limits[k]}


def native(p,g,action,request):
    code=(HERE/'journal_archive_owner.py').read_text()
    storage=action in ('store','readback','capacity','export-bundle')
    prefix=['sudo','-n'] if storage or g['kind']=='vm' else ['pct','exec',str(g['id']),'--']
    host=p['nas'] if storage else g['ssh']
    return cmd(host,[*prefix,'/usr/bin/python3','-ISB','-c',code,action,json.dumps(request,separators=(',',':'))])


def physical(policy,guest=None):
    lvs=json.loads(call(cmd(policy['pve'],['lvs','--reportformat','json','--units','b','--nosuffix',
            '-o','vg_name,lv_name,lv_uuid,pool_lv,lv_size,data_percent,metadata_percent'])))['report'][0]['lv']
    pool=next(x for x in lvs if x['lv_uuid']==policy['pool_uuid'])
    used=float(pool['data_percent']);size=int(pool['lv_size'])
    need(math.isfinite(used) and 0<=used<=100 and size>0,'Invalid physical pool sample')
    if guest:
        target=(guest['kind'],guest['id'],guest['slot'],guest['volume'])
        guest_backup.require_clear(policy['pve'],*target)
        vol=guest['volume']
        lv=next(x for x in lvs if x['lv_uuid']==guest['volume_uuid'])
        need(lv['vg_name']==pool['vg_name'] and lv['pool_lv']==pool['lv_name'],'Source no longer uses pressured pool')
        path=call(cmd(policy['pve'],['pvesm','path',vol])).decode().strip()
        identity=call(cmd(policy['pve'],['lvs','--noheadings','-o','lv_uuid',path])).decode().strip()
        need(identity==guest['volume_uuid'],'Volume now resolves to another device')
    return {'at':time.time(),'uuid':pool['lv_uuid'],'size':size,'percent':used}


def request(p,g,row=None):
    return {'machine':g['machine'],'root_source':g['root_source'],'root_fsid':g['root_fsid'],'age':p['age'],'file':row,
            'stores':p['stores'],'reserve':p['reserve'],'rate':p['rate'],'archive_cap':p['archive_cap'],
            'release_inputs':g.get('release_inputs',False)}


def archive_one(p,g,row):
    q=request(p,g,row)
    checked=json.loads(call(native(p,g,'verify',q),timeout=140))
    if checked.get('status') in PRESERVE:return checked
    need(checked=={'status':'VERIFIED'},'Invalid source verification')
    with subprocess.Popen(native(p,g,'stream',q),stdout=subprocess.PIPE,stderr=subprocess.PIPE) as src:
        try:
            proc=subprocess.run(native(p,g,'store',q),stdin=src.stdout,stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE,timeout=360)
        finally:
            src.stdout.close()
            if src.poll() is None:
                try:src.wait(timeout=12)
                except subprocess.TimeoutExpired:src.kill();src.wait()
        need(src.returncode==0 and proc.returncode==0,'Journal copy failed: '+(src.stderr.read()+proc.stderr).decode(errors='replace')[-400:])
    receipt=json.loads(proc.stdout)
    if row.get('kind')=='hoh-release-input' and receipt=={'status':'BUNDLE_MANIFEST_MISMATCH'}:return receipt
    need(receipt['status']=='TWO_COPIES_VERIFIED' and receipt['bytes']==row['id'][2]
         and re.fullmatch('[a-f0-9]{64}',receipt['sha256'])
         and receipt['volumes']==[s['uuid'] for s in p['stores']],'Invalid readback receipt')
    return receipt


def finish(p,g,entry,replaying,admitted=None):
    receipt=entry['verified']
    q=request(p,g,entry['file'])
    q['sha256']=receipt['sha256']
    if replaying:
        saved=json.loads(call(native(p,g,'readback',q),timeout=150))
        need(saved=={'status':'VERIFIED','sha256':q['sha256']},'Recovered copies did not match')
    presence=json.loads(call(native(p,g,'stat',q)))['status']
    if presence=='ABSENT':return {'status':'ALREADY_ABSENT','allocated':0}
    if presence=='CHANGED' and entry['file'].get('kind')=='hoh-release-input':
        return {'status':'NEW_GENERATION_PRESERVED','allocated':0}
    need(presence=='MATCH','Journal path now identifies a different file')
    with guest_backup.mutation_guard(p['pve'],g['kind'],g['id'],g['slot'],g['volume']):
        if admitted is not None and not admitted():
            return {'status':'PRIMARY_WINDOW_CLOSED'}
        return json.loads(call(native(p,g,'retire',q),timeout=90))


def cycle(p,state,path,apply):
    # Keep the actual waited-on identities, even if another guest made progress that round.
    old=state.get('backup_waits',{})
    starting_count=state.get('confirmed_files',0)
    starting_bytes=state.get('confirmed_source_bytes',0)
    need(set(old)<=set(str(g['id']) for g in p['guests']),'Waited-on guest is no longer enrolled')
    waiting=dict(old)
    resumed={}
    confirmed={}
    def inspect_guest(g):
        key=str(g['id'])
        try:
            sample=physical(p,g)
        except guest_backup.GuestHeld as hold:
            if hold.evidence['status']=='WAIT_FOR_BACKUP':
                confirmed[key]=hold.evidence
                waiting[key]={**hold.evidence,'volume_uuid':g['volume_uuid'],'pool_uuid':p['pool_uuid']}
                resumed.pop(key,None)
            else:confirmed.pop(key,None)
            raise
        except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError):
            confirmed.pop(key,None)
            raise
        confirmed.pop(key,None)
        if key in waiting:
            resumed[key]={'upid':waiting.pop(key)['upid'],'pool_uuid':sample['uuid'],'volume_uuid':g['volume_uuid'],
                          'rechecked_at':sample['at'],'percent':sample['percent']}
        return sample
    for g in p['guests']:
        saved=old.get(str(g['id']))
        if not saved:continue
        need(saved['pool_uuid']==p['pool_uuid'] and saved['volume']==g['volume']
             and saved['volume_uuid']==g['volume_uuid'],'Guest binding changed while waiting for backup')
        try:inspect_guest(g)
        except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError):pass
    try:
        result=_cycle(p,state,path,apply,inspect_guest)
    except guest_backup.GuestHeld as hold:
        e=hold.evidence;key=str(e['guest'])
        if e['status']=='WAIT_FOR_BACKUP':
            confirmed[key]=e
            waiting[key]={**e,'volume_uuid':next(g['volume_uuid'] for g in p['guests'] if g['id']==e['guest']),
                          'pool_uuid':p['pool_uuid']}
            resumed.pop(key,None)
            result={'status':'WAIT_FOR_BACKUP'}
        else:
            confirmed.pop(key,None)
            result={'status':'SOURCE_UNAVAILABLE','unavailable_sources':{key:e['reason']}}
    if confirmed:result['backup_waits']=confirmed
    if result.get('backup_waits'):
        result['confirmed_retirements_this_tick']=state.get('confirmed_files',0)-starting_count
        result['confirmed_retired_bytes_this_tick']=state.get('confirmed_source_bytes',0)-starting_bytes
    if resumed:result['reassessed_after_backup']=resumed
    if apply and (waiting!=old or resumed):
        state['backup_waits']=waiting
        if resumed:state['last_backup_reassessment']=resumed
        write(path,state)
    return result


def candidate_batch(rows,budget,gap):
    """Estimate one oldest-first batch under the existing byte and file limits."""
    batch=[]
    allocated=transfer=0
    for row in rows:
        size=row['id'][2]
        if size>budget-transfer:continue
        batch.append(row)
        transfer+=size
        allocated+=row['allocated']
        if allocated>=gap or len(batch)==32:break
    return batch,allocated,transfer


def independent_guests(p,route):
    """Resolve the deferred application's and storage server's enrolled VM identities."""
    evidence=route.get('independent_review')
    if not evidence or route.get('owner_status')!='WAITING_DEPLOYMENT_REVALIDATION':return set()
    try:
        if (route['retry_at']<=time.time() or evidence['secondary_policy_sha256']!=fingerprint(p)
                or route['pool_uuid']!=p['pool_uuid']):return set()
        path=Path(evidence['watch_policy'])
        policy=private_json(path,os.getuid())
        if policy['schema']!='hoh/storage-watch@1' or policy['pool_uuid']!=p['pool_uuid']:return set()
        source=private_json(Path(policy['owner_config']),os.getuid())
        if (fingerprint(policy)!=evidence['watch_sha256'] or fingerprint(source)!=evidence['source_sha256']
                or source['schema']!='hoh/object-archive-owner@1' or source['storage_host']!=p['nas']
                or [source['primary_uuid'],source['backup_uuid']]!=[s['uuid'] for s in p['stores']]):return set()
        protected_volumes=set()
        for host in (source['app_host'],source['storage_host']):
            matches=[g['volume_uuid'] for g in p['guests'] if g['kind']=='vm' and g['ssh']==host]
            if len(matches)!=1:return set()
            protected_volumes.add(matches[0])
        state=private_json(path.with_name('watch-state.json'),os.getuid())
        if (state['effective_pool_thresholds']['pool_uuid']!=p['pool_uuid'] or state['status']!=route['owner_status']
                or state.get('operation_id')!=route['operation'] or state.get('next_retry_at_epoch')!=route['retry_at']
                or not 0<=time.time()-state['observed_at_epoch']<=1800):return set()
        return {g['id'] for g in p['guests'] if g['volume_uuid'] not in protected_volumes}
    except (OSError,ValueError,KeyError,TypeError):return set()


def _cycle(p,state,path,apply,inspect_guest):
    health=json.loads(call([p['omc'],'launch','pool-status']))['pools'][p['pool_uuid']]
    need(health.get('capacity_bytes') and health.get('reason')!='POOL_METADATA_PRESSURE','Missing pool evidence or metadata pressure')
    if state.get('intent'):
        need(state.get('policy')==fingerprint(p),'Policy changed during an archive operation')
    target=p['target_percent']
    need(0<target<100,'Invalid target water mark')
    before=physical(p)
    if before['percent']<=target or not health['reclaim_to_ceiling_bytes']:
        return {'status':'TARGET_REACHED_OR_PRESSURE_CLEARED','before':before}
    route=health.get('archive_route')
    independent=None
    if route is not None:
        need(route['pool_uuid']==p['pool_uuid'],'Archive route is for another physical pool')
        if route['owner']!='secondary_archive' or route['decision']!='EVALUATE_OWNER_STEP':
            independent=independent_guests(p,route) if route['decision']=='RECONCILE_SAME_OPERATION' else set()
            pending=state.get('intent') or {}
            if not independent or pending and (pending['guest'] not in independent or pending['file'].get('kind')):
                return {'status':'WAITING_PRIMARY_OWNER','before':before,'archive_route':route}
    elif not any(a.get('status')=='NO_ELIGIBLE_DATA' or a.get('gap_if_snapshot_fully_reclaimed_bytes',0)>0
                 for a in health.get('archive_owners',{}).values()):
        return {'status':'WAITING_PRIMARY_OWNER','before':before}
    if state.get('next_check',0)>time.time() and not state.get('intent'):
        return {'status':'COOLDOWN','next_check':state['next_check']}
    ids={g['id']:g for g in p['guests']}
    selected=None
    unavailable={}
    waiting={}
    count=0;retired=0;processed=0;scanned=0
    by_kind={}
    selection=None
    while True:
        pressure=stalled(p)
        if pressure:
            if count:break
            return {'status':'WAITING_HOST_HEADROOM','full_avg10':pressure}
        intent=state.get('intent')
        if intent:
            g=ids[intent['guest']]
            inspect_guest(g)
            if not apply:return {'status':'PENDING_READBACK','guest':g['id']}
            if independent is not None and g['id'] not in independent_guests(p,route):
                return {'status':'WAITING_PRIMARY_OWNER','before':before,'archive_route':route}
            receipt=intent.get('verified')
            replaying=receipt is not None
            if not receipt:
                presence=json.loads(call(native(p,g,'stat',request(p,g,intent['file']))))['status']
                if presence in ('ABSENT','CHANGED'):
                    state.update(intent=None,last_file={'guest':g['id'],'name':intent['file']['name'],
                                 'result':'SOURCE_CHANGED_BEFORE_COPY'});write(path,state)
                    return {'status':'RESCAN_SOURCE','guest':g['id']}
                receipt=archive_one(p,g,intent['file'])
                if receipt['status'] in PRESERVE:
                    held=state.setdefault('held_files',{})
                    need(len(held)<512,'Too many journal integrity failures')
                    held[fingerprint([g['machine'],intent['file']])]=receipt['status']
                    state.update(intent=None);write(path,state)
                    if selected is not None and scanned<32:continue
                    return {'status':'PRESERVED_INELIGIBLE_JOURNAL','guest':g['id'],'file':intent['file']['name']}
                intent['verified']=receipt;write(path,state)
            if inspect_guest(g)['percent']<=target:
                return {'status':'TARGET_REACHED_OR_PRESSURE_CLEARED','before':before}
            # A previous call may already have retired the exact source. Recheck
            # both durable copies before relying on that absence on restart.
            if independent is None:result=finish(p,g,intent,replaying)
            else:
                result=finish(p,g,intent,replaying,lambda:g['id'] in independent_guests(p,route) and not stalled(p))
                if result['status']=='PRIMARY_WINDOW_CLOSED':
                    return {'status':'WAITING_PRIMARY_OWNER','before':before,'archive_route':route}
            if result['status'] in ('BUNDLE_INELIGIBLE','NEW_GENERATION_PRESERVED','BUNDLE_IN_USE'):
                if result['status']=='BUNDLE_IN_USE':
                    state.setdefault('busy_inputs',{})[fingerprint([g['machine'],intent['file']])]=time.time()+300
                state.update(intent=None);write(path,state)
                return {'status':'RESCAN_SOURCE','guest':g['id']}
            need(result['status'] in ('RETIRED','ALREADY_ABSENT'),'Source retirement not confirmed')
            retired+=result.get('allocated',0);processed+=intent['file']['id'][2];count+=1
            if result['status']=='RETIRED':
                kind=intent['file'].get('kind','journal')
                subtotal=by_kind.setdefault(kind,{'files':0,'source_bytes':0})
                subtotal['files']+=1;subtotal['source_bytes']+=result['allocated']
                state.setdefault('accounted_since',time.time())
                state['confirmed_files']=state.get('confirmed_files',0)+1
                state['confirmed_source_bytes']=state.get('confirmed_source_bytes',0)+result['allocated']
            state.update(intent=None,last_file={'guest':g['id'],'name':intent['file']['name'],'kind':intent['file'].get('kind','journal'),
                         'sha256':receipt['sha256'],'result':result['status']})
            write(path,state)
            if selected is None:selected=(g,[])
        if selected is None:
            busy={k:v for k,v in state.get('busy_inputs',{}).items() if v>time.time()}
            if 'busy_inputs' in state:state['busy_inputs']=busy
            best=None
            gap=max(1,math.ceil(before['size']*(before['percent']-target)/100))
            for g in p['guests']:
                if independent is not None and g['id'] not in independent:continue
                try:
                    inspect_guest(g)
                    rows=json.loads(call(native(p,g,'inventory',request(p,g)),timeout=45))
                except guest_backup.GuestHeld as hold:
                    if hold.evidence['status']=='WAIT_FOR_BACKUP':
                        waiting[str(g['id'])]=hold.evidence
                    else:unavailable[str(g['id'])]=hold.evidence['reason']
                    continue
                except (OSError,ValueError,KeyError,StopIteration,subprocess.SubprocessError) as error:
                    unavailable[str(g['id'])]=str(error)[:240]
                    continue
                rows=[r for r in rows if r['id'][2]<=p['batch']
                      and r['allocated']>0 and (independent is None or not r.get('kind'))
                      and fingerprint([g['machine'],r]) not in state.get('held_files',{})
                      and fingerprint([g['machine'],r]) not in busy]
                batch,allocated,transfer=candidate_batch(rows,p['batch'],1 if independent is not None else gap)
                if not batch or not allocated:continue
                rank=(min(allocated,gap),-transfer,-batch[0]['id'][3],-g['id'])
                if best is None or rank>best:
                    best=rank
                    selected=(g,batch)
                    selection={'guest':g['id'],'volume_uuid':g['volume_uuid'],'estimated_source_bytes':allocated,
                               'transfer_bytes':transfer,'gap_bytes_at_selection':gap,'files':len(batch)}
            if independent is not None and selected is None:
                return {'status':'WAITING_PRIMARY_OWNER','before':before,'archive_route':route,
                        'independently_checked_guests':sorted(independent),'unavailable_sources':unavailable,'backup_waits':waiting}
            if selected is None:return {'status':'SOURCE_UNAVAILABLE' if unavailable else 'WAIT_FOR_BACKUP' if waiting else 'WAITING_UPLOAD' if busy else 'NO_ARCHIVED_SEGMENTS',
                                       'before':before,'unavailable_sources':unavailable,'backup_waits':waiting}
        g,rows=selected
        if not rows or scanned>=32 or processed+rows[0]['id'][2]>p['batch']:break
        if count==0 and not scanned and (pressure:=stalled(p)):
            return {'status':'WAITING_HOST_HEADROOM','full_avg10':pressure}
        if not apply:return {'status':'READY','guest':g['id'],'candidate_files':len(rows),
                             'source_bytes':sum(r['allocated'] for r in rows),'before':before,'selection':selection}
        if inspect_guest(g)['percent']<=target:break
        row=rows.pop(0);scanned+=1
        state.update(policy=fingerprint(p),intent={'guest':g['id'],'file':row,'selected_at':time.time()});write(path,state)
    if count:
        inspect_guest(g)
        if g['kind']=='ct':
            call(cmd(p['pve'],['pct','fstrim',str(g['id']),'--ignore-mountpoints','1']),timeout=180)
        else:
            call(cmd(g['ssh'],['sudo','-n','fstrim','/']),timeout=180)
    if count==0:return {'status':'PRESERVED_INELIGIBLE_JOURNAL','guest':g['id']}
    after=inspect_guest(g)
    need(before['size']==after['size'],'Pool capacity changed during measurement')
    return {'status':'MEASURED' if after['percent']<before['percent'] else 'NO_NET_DECREASE',
            'guest':g['id'],'files':count,'source_allocated_bytes_retired':retired,'before':before,'after':after,
            'unavailable_sources':unavailable,'backup_waits':waiting,'retired_by_kind':by_kind,'selection':selection}


def fingerprint(p):
    return hashlib.sha256(json.dumps(p,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def observe_alternatives(policy_file,p):
    locator=policy_file.with_name('placement-owner.json')
    if not locator.exists():return
    # A failed disk trial cannot prevent verified journal recovery.
    result={'schema':'omc-placement-alternatives/1','pool_uuid':p['pool_uuid'],'observed_at':time.time()}
    try:
        st=locator.lstat()
        need(locator.resolve()==locator and stat.S_ISREG(st.st_mode) and st.st_uid==os.getuid()
             and not st.st_mode&0o077 and st.st_size<=4096,'Unsafe placement owner')
        binding=json.loads(locator.read_bytes())
        need(binding['pool_uuid']==p['pool_uuid'] and re.fullmatch('[0-9a-f]{64}',binding['sha256']) and
             re.fullmatch('/etc/omc/capacity-trial-[0-9]+\\.json',binding['policy']),'Invalid placement owner binding')
        script=(HERE/'pool_placement_evidence.py').read_text()
        result=json.loads(call(cmd(p['pve'],['/usr/bin/python3','-ISB','-c',script,json.dumps(binding)]),timeout=24))
    except (OSError,ValueError,KeyError,subprocess.SubprocessError) as error:
        result['status']='UNAVAILABLE';result['reason']=str(error)[:200]
    write(policy_file.with_name('placement-status.json'),result)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--policy',type=Path,required=True);parser.add_argument('--apply',action='store_true')
    parser.add_argument('--restore-bundle',metavar='ARCHIVE_NAME')
    parser.add_argument('--guest',type=int);parser.add_argument('--output',type=Path)
    parser.add_argument('--copy',choices=['primary','secondary'],default='primary')
    args=parser.parse_args();p=read_policy(args.policy)
    if args.restore_bundle:
        name=args.restore_bundle
        match=re.fullmatch(r'hoh-[a-f0-9]{40}-([a-f0-9]{64})\.tar\.gz',name)
        need(match and args.output and not args.apply and args.guest is not None,'Specify guest and a new restore output')
        g=next(g for g in p['guests'] if g['id']==args.guest and g.get('release_inputs'))
        output=args.output.absolute()
        need(output.parent.resolve()==output.parent and not os.path.lexists(output),'Use a new direct output path')
        q=request(p,g,{'name':name});q['copy']=args.copy
        fd,tmp=tempfile.mkstemp(dir=output.parent)
        try:
            with os.fdopen(fd,'w+b') as f:
                subprocess.run(native(p,g,'export-bundle',q),stdout=f,check=True,timeout=360)
                f.flush();os.fsync(f.fileno());f.seek(0)
                need(hashlib.file_digest(f,'sha256').hexdigest()==match[1],'Restored bytes differ')
            os.link(tmp,output)
            parent=os.open(output.parent,os.O_DIRECTORY)
            try:os.fsync(parent)
            finally:os.close(parent)
        finally:Path(tmp).unlink(missing_ok=True)
        print(json.dumps({'status':'RESTORED','sha256':match[1],'bytes':output.stat().st_size}));return
    need(args.guest is None and args.output is None,'Missing --restore-bundle')
    path=args.policy.with_name('state.json')
    with args.policy.with_name('cycle.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        state=json.loads(path.read_bytes()) if path.exists() else {}
        if args.apply:observe_alternatives(args.policy,p)
        old_probe=(str(state.get('failure','')).rstrip().endswith('ValueError: Journal writer has not sealed this segment')
                   and state.get('intent') and not state['intent'].get('verified'))
        if state.get('failure') and not old_probe and state.get('retry_after',0)>time.time():
            print(json.dumps({'status':'BACKOFF','reason':state['failure']}));return
        try:
            result=cycle(p,state,path,args.apply)
            result['finished_at']=time.time()
        except Exception as error:
            if args.apply:
                state['failure']=str(error)[:600]
                state['retry_after']=time.time()+1800;write(path,state)
            raise
        if args.apply and result['status'] not in ('COOLDOWN','WAITING_PRIMARY_OWNER'):
            if result.get('files'):state['last_effect']=result
            state.update(last=result,failure=None,retry_after=0,next_check=time.time()+
                         (1800 if result['status'] in ('NO_NET_DECREASE','NO_ARCHIVED_SEGMENTS') else 0))
            write(path,state)
        elif args.apply and (result.get('backup_waits') or result.get('reassessed_after_backup') or result.get('archive_route')):
            state['last']=result
            write(path,state)
        print(json.dumps(result))


if __name__=='__main__':main()
