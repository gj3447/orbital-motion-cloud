#!/usr/bin/env python3
"""Move VM309's evaluation disk with the native live block-mirror operation.

Keep protection enabled. The native owner retires the old volume only after
successful synchronization and configuration pivot. Never move the NAS VM's root.
"""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time
import subprocess

if __package__:
    from .relocate_rollback_storage import BASE, MOUNT, SOURCE, STORAGE, call, save
else:
    from relocate_rollback_storage import BASE, MOUNT, SOURCE, STORAGE, call, save


def require_unsnapshotted(raw, snapshots):
    # PVE stores cloud-init metadata in a special section; it is not a snapshot.
    sections = [line.strip() for line in raw.splitlines() if line.startswith('[')]
    assert all(section == '[special:cloudinit]' for section in sections), \
        'Snapshot, pending or unknown configuration section requires review'
    assert snapshots and all(row.get('name') == 'current' for row in snapshots), \
        'Native snapshot inventory must contain only the current state'

PROBE = r'''
from pathlib import Path
import json,os,subprocess
units={}
for name in ['inspect-view.service','actions.runner.gj3447-SUPULLIM.supullim-ci-01.service']:
    raw=subprocess.check_output(['systemctl','show',name,'-p','ActiveState','-p','MainPID'],text=True)
    value=dict(line.split('=',1) for line in raw.splitlines())
    assert value['ActiveState']=='active' and int(value['MainPID'])>0
    units[name]=value
http=int(subprocess.check_output(['curl','-sS','--max-time','10','-o','/dev/null','-w','%{http_code}',
                                '-H','Host: inspect.metahumotonic.com','http://127.0.0.1:7575/'],text=True))
assert http in (200,401)
base=Path('/var/lib/omc-maintenance');base.mkdir(mode=0o700,exist_ok=True)
p=base/'volume-probe-20261027';data=b'OMC native live disk verification\n'*128
with p.open('xb') as f:
    os.chmod(p,0o600);f.write(data);f.flush();os.fsync(f.fileno())
assert p.read_bytes()==data
p.unlink()
print(json.dumps({'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),'units':units,'root_write_readback':'PASS','viewer_http':http,'viewer_readiness':'AUTH_REQUIRED' if http==401 else 'HTTP_READY'}))
'''


def probe():
    result = json.loads(call('qm', 'guest', 'exec', '309', '--timeout', '30', '--',
                             'python3', '-c', PROBE, timeout=40))
    assert result.get('exited') and result.get('exitcode') == 0, result
    return json.loads(result['out-data'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    assert os.geteuid() == 0
    BASE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (BASE/'migration.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert call('qm', 'status', '309').strip() == 'status: running'
        conf = json.loads(call('pvesh','get','/nodes/metahumo/qemu/309/config','--output-format','json'))
        assert conf.get('protection') == 1 and not conf.get('lock')
        raw = Path('/etc/pve/qemu-server/309.conf').read_text()
        snapshots = json.loads(call('pvesh', 'get', '/nodes/metahumo/qemu/309/snapshot',
                                    '--output-format', 'json'))
        require_unsnapshotted(raw, snapshots)
        assert not any(k.startswith('unused') for k in conf), 'Unresolved prior disk operation'
        mount = json.loads(call('findmnt','--json','--mountpoint',str(MOUNT),'-o','SOURCE,FSTYPE'))['filesystems'][0]
        assert mount['source'] == SOURCE and mount['fstype'] == 'nfs4'
        assert os.statvfs(MOUNT).f_bavail * os.statvfs(MOUNT).f_frsize > 500*1024**3
        record = BASE/'309-eval.json'
        state = json.loads(record.read_text()) if record.exists() else {
            'vmid':309,'source':'local-lvm:vm-309-disk-0','original_config':raw,'status':'PLANNED',
            'implementation_sha256':hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'support_sha256':hashlib.sha256(Path(__file__).with_name('relocate_rollback_storage.py').read_bytes()).hexdigest()}
        current = conf['scsi0'].split(',')[0]
        if state['status'] == 'COMPLETE':
            assert current == state['target']
            print(json.dumps({'vmid':309,'status':'COMPLETE','replayed':True})); return
        print(json.dumps({'vmid':309,'status':state['status'],'destination':STORAGE}),flush=True)
        if not args.apply: return
        if current == state['source']:
            assert state['status'] == 'PLANNED', 'Inspect the previous native task before any retry'
            before = probe()
            storage = json.loads(call('pvesh','get',f'/storage/{STORAGE}','--output-format','json'))
            assert storage['type']=='nfs' and storage['server']=='192.168.0.25'
            assert storage['export']=='/srv/expansion20tb/backups/proxmox'
            content=set(storage['content'].split(','))
            if 'images' not in content:
                call('pvesm','set',STORAGE,'--content',','.join(sorted(content|{'images'})))
            state.update(status='MIGRATING',before=before,started_at=time.time());save(record,state)
            with (BASE/'309-eval.copy.log').open('w') as log:
                os.chmod(log.name,0o600)
                # PVE's native --delete retires the source only after clone_disk's
                # synchronized live pivot and config write. Protection stays on.
                subprocess.run(['qm','disk','move','309','scsi0',STORAGE,'--format','qcow2',
                                '--delete','1','--bwlimit','65536','--digest',conf['digest']],
                               check=True,stdout=log,stderr=subprocess.STDOUT,timeout=5400)
            state['status']='MOVED';save(record,state)
        final=json.loads(call('pvesh','get','/nodes/metahumo/qemu/309/config','--output-format','json'))
        target=final['scsi0'].split(',')[0]
        assert target.startswith(f'{STORAGE}:309/') and final.get('protection')==1
        assert not Path('/dev/pve/vm-309-disk-0').exists(), 'Native source retirement incomplete'
        assert Path(call('pvesm','path',target).strip()).is_file()
        after=probe()
        assert after==state['before'], \
            'Guest or service identity changed; inspect before declaring completion'
        state.update(status='COMPLETE',target=target,after=after,completed_at=time.time());save(record,state)
        print(json.dumps({'vmid':309,'status':'COMPLETE','target':target,'guest_and_service_identity_preserved':True}),flush=True)


if __name__ == '__main__':
    main()
