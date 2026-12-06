"""Read-only service probes plus disposable FULL-sync SQLite transactions on the guest root."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit


def percentiles(values):
    ordered=sorted(values)
    return {'n':len(values),'p50_ms':round(statistics.median(ordered),3),
            'p95_ms':round(ordered[(95*len(ordered)+99)//100-1],3),'max_ms':round(ordered[-1],3)}


def sample(policy):
    machine=Path('/etc/machine-id').read_text().strip()
    if machine!=policy['machine_id']:raise ValueError('Guest machine identity differs')
    root_fsid=os.statvfs('/').f_fsid
    if os.statvfs('/var/tmp').f_fsid!=root_fsid:raise ValueError('Probe would miss the guest root disk')
    services={}
    for unit in policy['units']:
        raw=subprocess.check_output(['systemctl','show',unit,'-p','ActiveState','-p','MainPID'],text=True,timeout=8)
        services[unit]=dict(line.split('=',1) for line in raw.splitlines())
    endpoints={}
    class LocalOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self,*args,**kwargs):return None
    addresses={ip['local'] for link in json.loads(subprocess.check_output(['ip','-j','addr']))
               for ip in link.get('addr_info',[])}
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),LocalOnly())
    for name,q in policy['http'].items():
        url=urlsplit(q['url'])
        if url.scheme!='http' or url.hostname not in addresses or url.username or url.password:
            raise ValueError('Service probe must address this guest')
        samples=[];statuses=[];errors=0
        for _ in range(20):
            ts=time.monotonic()
            try:
                with opener.open(urllib.request.Request(q['url'],headers={'Host':q['host']}),timeout=2) as r:
                    if len(r.read(262145))>262144:raise ValueError('Probe body exceeds limit')
                    statuses.append(r.status)
            except (OSError,ValueError):errors+=1
            samples.append((time.monotonic()-ts)*1000)
            if errors>=2:break
        endpoints[name]={**percentiles(samples),'errors':errors,'status_codes':sorted(set(statuses))}
    with tempfile.TemporaryDirectory(dir='/var/tmp',prefix='.omc-root-probe-') as temp:
        db=sqlite3.connect(str(Path(temp)/'canary.sqlite'))
        try:
            if db.execute('pragma journal_mode=wal').fetchone()!=('wal',):raise ValueError('WAL unavailable')
            db.execute('pragma synchronous=FULL');db.execute('create table sample(i integer primary key,b blob)')
            data=bytes(range(256))*16;samples=[]
            for i in range(64):
                t=time.monotonic();db.execute('insert into sample values(?,?)',(i,data));db.commit()
                samples.append((time.monotonic()-t)*1000)
            if db.execute('pragma integrity_check').fetchone()!=('ok',):raise ValueError('Failed SQLite check')
        finally:db.close()
        restored=sqlite3.connect('file:'+temp+'/canary.sqlite?mode=ro',uri=True)
        try:
            if restored.execute('select count(*),sum(length(b)) from sample').fetchone()!=(64,262144):
                raise ValueError('Committed rows lost')
        finally:restored.close()
    release_file=Path(policy['release_file'])
    return {'machine':machine,'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
            'release_sha256':hashlib.sha256(release_file.read_bytes()).hexdigest(),'units':services,
            'http':endpoints,'sqlite_full_sync':percentiles(samples),'observed_at':time.time()}


if __name__=='__main__': print(json.dumps(sample(json.loads(sys.argv[1]))))
