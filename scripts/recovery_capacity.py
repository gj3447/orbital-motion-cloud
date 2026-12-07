"""Read-only inventory for the registered physical pool. Estimates never issue a reservation."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import sys
import time

from deploy import guest_backup, journal_archive_cycle as journals, native_release_archive as releases, relocate_cold_tree as cold
from . import launch_pool, program_launch as launch

ERRORS=(OSError,ValueError,KeyError,TypeError,StopIteration,subprocess.SubprocessError)


def journal_rows(policy, state):
    held=state.get('held_files',{})
    try:
        pressure=journals.stalled(policy)
    except ERRORS:
        pressure={'observation':'UNAVAILABLE'}
    rows=[]
    for guest in policy['guests']:
        row={'owner':'journal','guest':guest['id'],'source_volume':guest['volume_uuid'],
             'observed_source_bytes':None,'ready_source_bytes':0,'candidates':[]}
        rows.append(row)
        request=journals.request(policy,guest)
        try:
            destination=json.loads(journals.call(journals.native(policy,guest,'capacity',request)))
            launch.require(destination['status']=='TWO_DESTINATIONS_OBSERVED' and
                           [s['volume'] for s in destination['stores']]==[s['uuid'] for s in policy['stores']],
                           'Destination registration differs')
            row['destination']=destination
        except ERRORS as error:
            row['destination']={'status':'UNVERIFIED','reason':str(error)[:180]}
        try:
            journals.physical(policy,guest)
            inventory=json.loads(journals.call(journals.native(policy,guest,'inventory',request),timeout=45))
            row['observed_source_bytes']=sum(f['allocated'] for f in inventory)
            row['status']='WAITING_HOST_HEADROOM' if pressure else 'INVENTORIED'
            row['observed_bytes_by_kind']={}
            if pressure:row['host_full_avg10']=pressure
            checked=0;files_checked=0
            for f in inventory:
                op=journals.fingerprint([guest['machine'],f])
                kind=f.get('kind','journal')
                row['observed_bytes_by_kind'][kind]=row['observed_bytes_by_kind'].get(kind,0)+f['allocated']
                item={'id':op,'kind':kind,'source_allocated_bytes':f['allocated'],'copy_bytes':f['id'][2]}
                row['candidates'].append(item)
                if op in held:item['status']=held[op];continue
                if pressure:item['status']='WAITING_HOST_HEADROOM';continue
                if state.get('busy_inputs',{}).get(op,0)>time.time():item['status']='WAITING_UPLOAD';continue
                if item['copy_bytes']>policy['batch']:item['status']='EXCEEDS_BATCH';continue
                if files_checked>=32 or checked+item['copy_bytes']>policy['batch']:
                    item['status']='UNVERIFIED_IN_THIS_BATCH';continue
                checked+=item['copy_bytes'];files_checked+=1
                verified=json.loads(journals.call(journals.native(policy,guest,'verify',journals.request(policy,guest,f)),timeout=140))
                item['status']=verified['status']
        except guest_backup.GuestHeld as hold:
            row.update(status=hold.evidence['status'],guest_guard=hold.evidence)
        except ERRORS as error:
            row.update(status='SOURCE_UNAVAILABLE',reason=str(error)[:180])
    allocate_journals(rows)
    return rows


def allocate_journals(rows):
    # Both destinations must fit every selected segment; free space is shared across guests.
    available={}
    for row in rows:
        for d in row['destination'].get('stores',[]):
            k=d['volume'];available[k]=min(available.get(k,d['free_after_reserve_bytes']),d['free_after_reserve_bytes'])
    for row in rows:
        stores=row['destination'].get('stores',[])
        quotas={d['volume']:d['quota_remaining_bytes'] for d in stores}
        row['ready_source_bytes']=0
        for item in row['candidates']:
            if item.get('status')!='VERIFIED':continue
            size=item['copy_bytes']
            if row['status']!='INVENTORIED' or len(quotas)!=2 or any(min(available[k],q)<size for k,q in quotas.items()):
                item['status']='DESTINATION_OR_SOURCE_UNCONFIRMED';continue
            for k in quotas:
                available[k]-=size;quotas[k]-=size
            item['status']='PREFLIGHT_FITS'
            row['ready_source_bytes']+=item['source_allocated_bytes']


def cold_row():
    row={'owner':'cold_tree','guest':307,'ready_source_bytes':0,'observed_source_bytes':None,'candidates':[]}
    area=cold.mount_binding()
    fs=os.statvfs(area)
    available=max(0,fs.f_bavail*fs.f_frsize-4*1024**3)
    row['destination']={'status':'REGISTERED_MOUNT_OBSERVED','path':str(area.parent),'available_after_reserve_bytes':available}
    guard=guest_backup.probe('proxmox',*guest_backup.CT307)
    if guard['status']!='CLEAR':
        return {**row,'status':guard['status'],'guest_guard':guard}
    row.update(status='INVENTORIED',observed_source_bytes=0)
    launch.require(cold.LEGACY.resolve()==cold.LEGACY and cold.LEGACY.stat().st_uid==os.getuid() and
                   cold.LEGACY.stat().st_dev==cold.SYSTEM_ROOT.stat().st_dev,'Legacy owner changed')
    for path in sorted(cold.LEGACY.iterdir()):
        if not re.fullmatch(r'tmp[a-zA-Z0-9_]{8}',path.name):continue
        st=path.lstat()
        if not stat.S_ISDIR(st.st_mode) or st.st_dev!=cold.SYSTEM_ROOT.stat().st_dev or st.st_nlink<=2 or time.time()-st.st_mtime<86400:continue
        try:cold.scratch_scope(path)
        except (ValueError,sqlite3.Error):continue
        info=cold.inventory(path,content=False,with_allocation=True)
        if info['bytes']<16*1024**2:continue
        allocated=info['allocated_bytes'];row['observed_source_bytes']+=allocated
        item={'id':hashlib.sha256(os.fsencode(path)).hexdigest(),'source_allocated_bytes':allocated,'copy_bytes':info['bytes']}
        row['candidates'].append(item)
        if info['bytes']>available:item['status']='DESTINATION_RESERVE';continue
        try:cold.audit_open([path])
        except ERRORS:item['status']='OPEN_OR_UNVERIFIED';continue
        item['status']='PREFLIGHT_FITS';available-=info['bytes'];row['ready_source_bytes']+=allocated
    return row


def native_release_row(path):
    config=launch.load(path)
    launch.require(config.get('schema')=='omc-native-release-archive/1' and
                   Path(config['tier_config'])==Path.home()/'.config/storage-tier/config.json' and
                   path.resolve()==path and path.stat().st_uid==os.getuid() and not path.stat().st_mode&0o077,
                   'Unrecognized native release policy')
    choices=releases.select(config)
    guard=guest_backup.probe('proxmox',*guest_backup.CT307) if choices else {'status':'CLEAR'}
    candidates=[]
    for name,dev,ino,mtime,ctime in choices:
        source=Path(name);st=source.lstat()
        launch.require((st.st_dev,st.st_ino,st.st_mtime_ns,st.st_ctime_ns)==(dev,ino,mtime,ctime),'Release source changed')
        # The registered directories can contain shared files; allocated bytes are a source estimate.
        size=int(subprocess.check_output(['du','-s','-x','-B1','--',name],timeout=45).split()[0])
        candidates.append({'id':source.name,'source_allocated_bytes':size})
    # Query the pinned native owner's own mount and scoped backup transport checks.
    check="import json,os,sys;from pathlib import Path;sys.path.insert(0,'scripts');import storage_tier as t,storage_closed_tree as c;p=t.read_config(Path(sys.argv[1]));g=t.guard(p);c.transport_config(Path(p['state'])/'closed-tree/transport.json',p);s=os.statvfs(g['bulk_mount']);print(json.dumps({'status':'MOUNT_AND_TRANSPORT_VERIFIED','storage_id':p['storage_id'],'free_after_reserve_bytes':max(0,s.f_bavail*s.f_frsize-g['bulk_reserve_bytes']),'full_restore':'REQUIRED_BEFORE_RETIREMENT'}))"
    try:
        destination=json.loads(subprocess.check_output([sys.executable,'-IB','-c',check,config['tier_config']],
                                cwd=config['checkout'],stderr=subprocess.PIPE,timeout=30))
    except ERRORS as error:destination={'status':'UNVERIFIED','reason':type(error).__name__}
    return {'owner':'inactive_cli' ,'guest':307,'status':'NATIVE_SELECTION' if guard['status']=='CLEAR' else guard['status'],'guest_guard':guard,'candidates':candidates,
            'observed_source_bytes':sum(x['source_allocated_bytes'] for x in candidates),'ready_source_bytes':0,
            'destination':destination}


def report(catalog=None):
    registry=launch.validate(launch.load(catalog or launch.DEFAULT))
    binding=registry['nodes']['pve']['observed_pool'];uid=binding['pool_uuid']
    view=launch_pool.status(registry)['pools'][uid]
    missing=view.get('reclaim_to_ceiling_bytes')
    launch.require(type(missing) is int and missing>=0,'Physical gap unavailable')
    rows=[]
    for owner in view.get('archive_owners',{}).values():
        rows.append({'owner':'hoh_primary','status':owner['status'],'ready_source_bytes':0,
                     'observed_source_bytes':owner.get('prefilter_allocated_bytes'),'measurement_scope':'PREFILTER_SNAPSHOT',
                     'prefilter_allocated_bytes':owner.get('prefilter_allocated_bytes'),
                     'candidate_count':owner.get('candidate_count'),'eligibility_reason':owner.get('eligibility_reason'),
                     'destination':{'status':'NATIVE_ARCHIVE_READBACK_REQUIRED'}})
    def append_read(owner,reader):
        try:rows.append(reader())
        except ERRORS as error:rows.append({'owner':owner,'status':'UNAVAILABLE','reason':str(error)[:180],
            'ready_source_bytes':0,'observed_source_bytes':None,'destination':{'status':'UNVERIFIED'}})
    claims=launch_pool.read_claims(binding)
    if 'journal_owner' in claims:
        try:
            registration=claims['journal_owner'];path=Path(registration['path'])
            p=journals.read_policy(path)
            launch.require(p['pool_uuid']==uid and journals.fingerprint(p)==registration['sha256'],'Journal owner changed')
            state=launch.load(path.with_name('state.json')) if path.with_name('state.json').is_file() else {}
            launch.require(state.get('policy',registration['sha256'])==registration['sha256'],'Journal state owner changed')
            rows.extend(journal_rows(p,state))
            if path.with_name('releases.json').exists():
                append_read('inactive_cli',lambda:native_release_row(path.with_name('releases.json')))
        except ERRORS as error:
            rows.append({'owner':'journal','status':'UNAVAILABLE','reason':str(error)[:180],
                         'observed_source_bytes':None,'ready_source_bytes':0,'destination':{'status':'UNVERIFIED'}})
    append_read('cold_tree',cold_row)
    alternatives=view.get('secondary_journal_owner',{}).get('placement_alternatives',{})
    ready=sum(r['ready_source_bytes'] for r in rows)
    return {'schema':'omc-reclaim-inventory/1','scope':'READ_ONLY','pool_uuid':uid,'pool_observed_at':view['observed_at'],
            'observed_at':time.time(),'reclaim_to_ceiling_bytes':missing,'owners':rows,'placement_alternatives':alternatives,
            'preflight_source_allocated_bytes':ready,'gap_if_preflight_bytes_fully_reclaimed':max(0,missing-ready),
            'assessment':'TARGET_SATISFIED' if not missing else 'MEASURE_POOL_AFTER_OWNER_EFFECT' if ready>=missing
                         else 'KNOWN_READY_BYTES_BELOW_TARGET','admission_credit_bytes':0}
