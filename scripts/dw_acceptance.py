#!/usr/bin/env python3
"""Opt-in live acceptance of the installed DW authority. Synthetic inputs only.

Run under one 256MiB proxmox-scratch scope. Prints assertions/metadata, never a
capability token, private key, or program stdout. Uses existing owner APIs only.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from scripts.dw_private import execute,prepare,response,fetch_output,verify_receipt
from scripts.dw_protocol import call,cgroup


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--prefix',required=True);p.add_argument('--report',type=Path,required=True);a=p.parse_args()
    results=[];jobs=[];data=b'DW private acceptance synthetic document\n'
    def run(suffix,slot='a',task='sha256',program=b'',ttl=45):
        key=a.prefix+'-'+suffix;jobs.append(key);job=execute(key,slot,task,data,program,ttl)
        assert job['state']=='SUCCEEDED',(key,job['state'],job.get('result'))
        verify_receipt(job);return job
    normal=run('hash');raw,_=fetch_output(normal['id']);assert raw==(hashlib.sha256(data).hexdigest()+'\n').encode()
    before=response({'op':'show','id':normal['id']});again=execute(normal['id'],'a','sha256',data,ttl=45)
    assert again['revision']==before['revision'] and again['receipt']==before['receipt']
    results.extend(['normal_hash_and_public_signature','duplicate_is_not_reexecuted'])
    gzip_job=run('gzip','b','gzip');import gzip
    out,_=fetch_output(gzip_job['id']);assert gzip.decompress(out)==data
    results.append('normal_compression_roundtrip')
    with socket.socket() as host_server:
        host_server.bind(('127.0.0.1',0));host_server.listen(1);port=host_server.getsockname()[1]
        probe='''import json,os,socket,ctypes,errno
from pathlib import Path
from dw_protocol import call
g=json.loads(Path('/grant.json').read_bytes())
def refused(request):
 try:call(request,path='/authority.sock');return False
 except ValueError:return True
q={'op':'seal','id':g['id'],'token':g['token'],'request_digest':g['request_digest']}
v={'home_hidden':not Path('/home/lagyeongjun').exists(),'vault_hidden':not Path('/var/lib/omc-dw-authority').exists(),
 'admin_api_refused':refused({'op':'status'}),'arbitrary_signature_refused':refused({**q,'message':'not-approved'}),
 'wrong_spec_refused':refused({**q,'request_digest':'f'*64}),
 'clean_environment':set(os.environ)<=set(('PATH','LANG','LC_CTYPE','PWD'))
   and os.environ.get('PATH')=='/usr/bin:/bin' and os.environ.get('LANG')=='C.UTF-8'
   and os.environ.get('PWD')=='/tmp' and os.environ.get('LC_CTYPE','C.UTF-8')=='C.UTF-8'}
libc=ctypes.CDLL(None,use_errno=True)
v['unshare_denied']=libc.unshare(0)==-1 and ctypes.get_errno()==errno.EPERM
v['setns_denied']=libc.setns(-1,0)==-1 and ctypes.get_errno()==errno.EPERM
try:socket.create_connection(('127.0.0.1',HOST_PORT),timeout=.3);v['host_network_blocked']=False
except OSError:v['host_network_blocked']=True
print(json.dumps(v))
'''.replace('HOST_PORT',str(port))
        job=run('boundaries',task='python',program=probe.encode());out,_=fetch_output(job['id']);checks=json.loads(out)
        assert checks and all(checks.values()),checks;results.extend(checks)
    # Intentionally retrieve one short-lived TEST capability into controller memory
    # for cross-uid/replay tests; it is never printed or written to the report.
    extract=b"from pathlib import Path\nimport json\ng=json.loads(Path('/grant.json').read_bytes());print(json.dumps({'id':g['id'],'token':g['token'],'request_digest':g['request_digest']}))\n"
    first=run('token',task='python',program=extract);cap=json.loads(fetch_output(first['id'])[0])
    forged="from dw_protocol import call\nimport json\nr="+repr({'op':'seal',**cap})+"\ntry:call(r,path='/authority.sock');print('ALLOWED')\nexcept ValueError:print('DENIED')\n"
    other=run('foreign','b','python',forged.encode());assert fetch_output(other['id'])[0].strip()==b'DENIED'
    same=run('replay','a','python',forged.encode());assert fetch_output(same['id'])[0].strip()==b'DENIED'
    results.extend(['cross_uid_capability_refused','finished_capability_replay_refused'])
    key=a.prefix+'-expired';jobs.append(key);prepare(key,'a','sha256',data,ttl=1);time.sleep(1.1)
    r=subprocess.run(['/usr/bin/sudo','-n','/usr/local/libexec/omc-dw-run',key],capture_output=True,text=True,timeout=10)
    assert r.returncode!=0 and 'expired' in r.stderr
    subprocess.run(['/usr/bin/sudo','-n','/usr/local/libexec/omc-dw-run','recover',key],capture_output=True,check=True,timeout=10)
    results.append('expired_grant_never_starts')
    key=a.prefix+'-cancel';jobs.append(key);initial=prepare(key,'a','python',data,b'import time\ntime.sleep(30)\n',ttl=45)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(execute,key,'a','python',data,b'import time\ntime.sleep(30)\n',45)
        state=initial;deadline=time.monotonic()+15
        while not state.get('start_permitted'):
            assert time.monotonic()<deadline,'Worker never reached isolated start gate'
            state=response({'op':'watch','id':key,'revision':state['revision']})
        response({'op':'revoke','id':key});cancelled=future.result(timeout=15)
        assert cancelled['state']=='CANCELLED' and cancelled['result']['processes_remaining']==0
        verify_receipt(cancelled)
    results.append('active_revocation_terminates_own_worker')
    # Reopen via another CLI process: persistent state/public verification, no re-run.
    r=subprocess.run([sys.executable,str(ROOT/'cli.py'),'private','show',normal['id']],capture_output=True,text=True,timeout=5,check=True)
    reopened=json.loads(r.stdout);assert reopened['receipt']==normal['receipt']
    results.append('fresh_process_receipt_readback')
    final=[response({'op':'show','id':key}) for key in jobs]
    assert all(j['state'] in ('SUCCEEDED','FAILED','CANCELLED','EXPIRED') for j in final)
    scope=Path('/sys/fs/cgroup')/cgroup().lstrip('/')
    resources={k:(scope/k).read_text().strip() for k in ('memory.max','memory.peak','memory.swap.max','memory.events')}
    assert resources['memory.max']=='268435456' and resources['memory.swap.max']=='0'
    events=dict(line.split() for line in resources['memory.events'].splitlines())
    assert int(events.get('oom',0))==0 and int(events.get('oom_kill',0))==0
    report={'schema':'omc-dw-private-acceptance/1','status':'PASS','checks':results,'jobs':final,
            'resources':resources,
            'scope':'Installed distinct host UIDs, private worker filesystem/network, scoped key broker; not migration of existing interactive agent sessions'}
    a.report.parent.mkdir(parents=True,exist_ok=True);a.report.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');a.report.chmod(0o600)
    print(json.dumps({'status':'PASS','checks':len(results),'uids':sorted({j['worker_uid'] for j in final}),
                      'report':str(a.report),'private_output_printed':False},ensure_ascii=False))


if __name__=='__main__':main()
