#!/usr/bin/env python3
"""One-off CT308 -> VM200 cutover; retain stopped source and private state."""
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.request

from consolidate_four import (DATA, PYTHON, STATE, ct, ct_to_data, data,
    copy_directory_to_data, install_network, remote, remote_write, retire,
    save_source, ssh, run)

BASE='/srv/dgx4tb/nas/omc-runtime'
BULK={p:BASE+'/'+n for p,n in [
    ('/opt/lakatotree','lakatotree'),('/opt/lakatotree-ops','lakatotree-ops'),
    ('/opt/lakatotree-verifiers','lakatotree-verifiers'),('/opt/graphspec-validator','graphspec-validator'),
    ('/opt/openobserve','openobserve'),('/opt/ttest-arena','ttest-arena'),
    ('/srv/mhb','mhb'),('/var/lib/ttest-arena-chain','ttest-arena-chain'),
    ('/var/lib/ttest-arena','ttest-arena-state')]}
CORE=['mhb-ts','ttest-chain','ttest-arena','lakatotree','openobserve',
      'mcp-grafana','graphspec-validator','golink-keyring']
HELPERS=['lakatotree-rearm','lakatotree-contract-refresh','lakatotree-watchdog']
USERS=['mhb','ttest-chain','ttest-arena','golink','mcp-grafana','graphspec-validator']
SMALL=['/etc/mhb','/etc/ttest-arena','/etc/mcp-grafana','/etc/lakatotree',
       '/root/.config/lakatotree','/root/lakatotree-ceremony',
       '/usr/local/sbin/lakatotree-rearm.sh','/usr/local/sbin/lakatotree-contract-refresh.sh',
       '/usr/local/bin/mcp-grafana','/usr/local/bin/mcp-grafana-stdio',
       '/usr/local/bin/mcp-grafana-stdio-run','/usr/local/bin/golink',
       '/usr/local/libexec/golink-bin','/usr/local/libexec/golink-keyring-session',
       '/var/lib/graphspec-validator','/home/golink',
       '/etc/ssh/sshd_config.d/90-golink-address.conf',
       '/usr/local/share/ca-certificates/metahumotonic-pg-ca.crt']


def probe(url):
    with urllib.request.urlopen(url,timeout=15) as r:
        return json.load(r)


def chain_status(i):
    return json.loads(remote(i,['python3','-c',
        'import urllib.request;print(urllib.request.urlopen("http://127.0.0.1:26657/status",timeout=10).read().decode())']).stdout)['result']


def manifest(i, paths):
    # Private names/content never leave the SSH pipe or appear in logs.
    code='''from pathlib import Path
import hashlib,json,os,sys
h=hashlib.sha256()
for root in json.loads(sys.argv[1]):
 p=Path(root)
 entries=[p] if not p.is_dir() else sorted(p.rglob('*'))
 for q in entries:
  if '__pycache__' in q.parts: continue
  if q.is_symlink(): value=('link:'+os.readlink(q)).encode()
  elif q.is_file():
   f=hashlib.sha256()
   with q.open('rb') as stream:
    for b in iter(lambda:stream.read(1048576),b''): f.update(b)
   value=f.digest()
  else: continue
  h.update(str(q.relative_to(p) if q!=p else '.').encode()+b'\\0'+value+b'\\0')
print(h.hexdigest())
'''
    return remote(i,['python3','-c',code,json.dumps(paths)],timeout=600).stdout.strip()


def prepare():
    save_source(308)
    for unit in CORE:
        assert remote(200,['systemctl','is-active',unit],check=False).returncode
    data('''from pathlib import Path
import subprocess,pwd
base=Path('''+repr(BASE)+''');base.mkdir(exist_ok=True)
for link,target in '''+repr(BULK)+'''.items():
 p=Path(link);q=Path(target);q.mkdir(exist_ok=True)
 if p.exists(): assert (p.is_symlink() and p.resolve()==q) or link=='/opt/lakatotree-ops'
 else: p.symlink_to(q,target_is_directory=True)
for name in '''+repr(USERS)+''':
 try: pwd.getpwnam(name)
 except KeyError:
  argv=['useradd','--user-group','--no-create-home','--home-dir','/home/golink' if name=='golink' else '/nonexistent','--shell','/bin/bash' if name=='golink' else '/usr/sbin/nologin']
  if name!='golink': argv.append('--system')
  subprocess.run(argv+[name],check=True)
# Correct extraction modes only for this public interpreter distribution.
for p in (base/'python').rglob('*'):
 if p.is_symlink(): continue
 p.chmod(p.stat().st_mode | (0o555 if p.is_dir() else 0o444))
(base/'python').chmod(0o755)
p=Path('/data');q=Path('/srv/dgx4tb/nas/proxmox-backup/lakatotree-data')
assert q.is_dir()
if p.exists(): assert p.resolve()==q
else: p.symlink_to(q,target_is_directory=True)
''')
    for p,q in BULK.items():
        if p=='/var/lib/ttest-arena-chain': continue  # Copy only after stopping its writer.
        copy_directory_to_data(308,p,q)
        print('runtime_staged',p,flush=True)
    finish_prepare()


def finish_prepare():
    for name in ['lakatotree-ops','lakatotree-verifiers']:
        copy_directory_to_data(308,'/opt/'+name,BASE+'/'+name)
        data('from pathlib import Path\np=Path('+repr('/opt/'+name)+');q=Path('+repr(BASE+'/'+name)+');\nif not p.exists(): p.symlink_to(q,target_is_directory=True)')
    ct_to_data(308,SMALL)
    configure()
    # Import without serving or opening a data writer.
    remote(200,['/opt/lakatotree/.venv/bin/python','-c','import uvicorn,fastapi;print("laka_imports_ok")'])
    remote(200,['runuser','-u','graphspec-validator','--','/opt/graphspec-validator/.venv/bin/python','-c','import yaml,jsonschema;print("validator_imports_ok")'])
    remote(200,['runuser','-u','mhb','--','/opt/ttest-arena/node/bin/node','--version'])
    remote(200,['/usr/local/bin/mcp-grafana','--version'])
    remote(200,['/opt/openobserve/openobserve','--version'])
    remote(200,['/opt/ttest-arena/bin/evmd','version'])
    print('runtime_binaries_and_python_verified',flush=True)


def configure():
    data('''from pathlib import Path
import os,pwd,subprocess
python=Path('''+repr(PYTHON)+''')
for name in ['lakatotree','graphspec-validator']:
 v=Path('/opt')/name/'.venv'
 cfg=v/'pyvenv.cfg';lines=cfg.read_text().splitlines()
 lines=[line for line in lines if not line.startswith(('home =','executable ='))]
 cfg.write_text('\\n'.join(lines)+f'\\nhome = {python.parent}\\nexecutable = {python}\\n')
 for name in ['python','python3','python3.13']:
  p=v/'bin'/name
  if p.exists() or p.is_symlink(): p.unlink()
  p.symlink_to(python)
owners={'mhb':['/srv/mhb','/etc/mhb'],'ttest-chain':['/var/lib/ttest-arena-chain'],
 'ttest-arena':['/var/lib/ttest-arena','/etc/ttest-arena'],
 'golink':['/home/golink'],'graphspec-validator':['/var/lib/graphspec-validator']}
for name,paths in owners.items():
 for p in paths: subprocess.run(['chown','-R',name+':'+name,str(Path(p).resolve())],check=True)
# Read-only application source may contain group-restricted assets.
for name,path in [('graphspec-validator','/opt/graphspec-validator'),('ttest-arena','/opt/ttest-arena')]:
 subprocess.run(['chown','-R','root:'+name,str(Path(path).resolve())],check=True)
subprocess.run(['chown','-R','root:mcp-grafana','/etc/mcp-grafana'],check=True)
p=Path('/usr/local/bin/golink');p.write_text(p.read_text().replace(' -ne 1001 ]',' -ne '+str(pwd.getpwnam('golink').pw_uid)+' ]'))
p=Path('/etc/mhb/ts.env');lines=p.read_text().splitlines();lines=[x for x in lines if not x.startswith('MHB_HOST=')];p.write_text('\\n'.join(lines)+'\\nMHB_HOST=192.168.0.33\\n')
''',timeout=180)
    for name in CORE+HELPERS:
        content=ct(308,['cat','/etc/systemd/system/'+name+'.service']).stdout.decode()
        content=content.replace('runtime-addresses.service','omc-consolidated-network.service')
        if name=='mhb-ts': content=content.replace('/usr/bin/node ','/opt/ttest-arena/node/bin/node ')
        remote_write(200,'/etc/systemd/system/'+name+'.service',content)
        remote_write(200,'/etc/systemd/system/'+name+'.service.d/50-consolidated.conf',
            '[Unit]\nRequiresMountsFor=/srv/dgx4tb\nAfter=omc-consolidated-network.service\nRequires=omc-consolidated-network.service\nStartLimitIntervalSec=300\nStartLimitBurst=3\n[Service]\nTasksMax=512\n' if name in ['ttest-chain','ttest-arena'] else
            '[Unit]\nRequiresMountsFor=/srv/dgx4tb\nAfter=omc-consolidated-network.service\nRequires=omc-consolidated-network.service\nStartLimitIntervalSec=300\nStartLimitBurst=3\n')
        if name=='lakatotree' or name in HELPERS:
            # data-01 already owns a distinct /opt/lakatotree-ops checkout.
            # Resolve the migrated helper only inside these migrated units.
            remote_write(200,'/etc/systemd/system/'+name+'.service.d/60-helper-path.conf',
                '[Service]\nBindReadOnlyPaths='+BASE+'/lakatotree-ops:/opt/lakatotree-ops\n')
    for name in HELPERS:
        remote_write(200,'/etc/systemd/system/'+name+'.timer',ct(308,['cat','/etc/systemd/system/'+name+'.timer']).stdout.decode())
    # Re-encrypt under this machine's host key. Cleartext stays in memory/SSH stdin.
    secret=ct(308,['systemd-creds','decrypt','--name=keyring-password','/etc/credstore.encrypted/golink-keyring-password','-']).stdout
    remote(200,['install','-d','-m','700','/etc/credstore.encrypted'])
    remote(200,['systemd-creds','encrypt','--name=keyring-password','--with-key=host','-','/etc/credstore.encrypted/golink-keyring-password'],input=secret)
    del secret
    remote(200,['sshd','-t'])
    remote(200,['update-ca-certificates'])
    remote(200,['systemctl','daemon-reload'])


def cutover():
    config=json.loads(remote(200,['cat','/etc/omc-consolidated-network.json']).stdout)
    assert 'runtime' not in config.get('tailscale',{})
    before_validator=probe('http://192.168.0.31:18087/healthz')
    before_laka=probe('http://192.168.0.33:55170/healthz')
    before_chain=chain_status(308)
    previous_config=json.loads(json.dumps(config))
    timers=[x+'.timer' for x in HELPERS]
    source_off=False;published=False
    try:
        ct(308,['systemctl','stop',*timers,*HELPERS],timeout=120)
        ct(308,['systemctl','stop',*CORE],timeout=150)
        for unit in CORE:
            assert ct(308,['systemctl','is-active',unit],check=False).returncode
        # Final stopped-state copy, then compare complete file contents before
        # remapping service accounts or replacing interpreter paths.
        for p,q in BULK.items():
            data('''from pathlib import Path
import shutil,subprocess
p=Path('''+repr(p)+''');q=Path('''+repr(q)+''')
assert q.parent==Path('''+repr(BASE)+''')
for unit in '''+repr(CORE)+''':
 assert subprocess.run(['systemctl','is-active','--quiet',unit]).returncode != 0
if p.exists(): assert (p.is_symlink() and p.resolve()==q) or str(p)=='/opt/lakatotree-ops'
else: p.symlink_to(q,target_is_directory=True)
if q.exists(): shutil.rmtree(q)
q.mkdir()
''')
            copy_directory_to_data(308,p,q)
            assert manifest(308,[p])==manifest(200,[q]), 'Runtime copied tree differs'
            print('runtime_quiescent_copy_verified',p,flush=True)
        ct_to_data(308,SMALL)
        assert manifest(308,SMALL)==manifest(200,SMALL),'Runtime private state differs'
        configure()
        config['tailscale']['runtime']={str(p):target for p,target in [
            (22,'127.0.0.1:22'),(8000,'192.168.0.33:8000'),(3150,'127.0.0.1:3150'),
            (55170,'127.0.0.1:55170'),(5081,'127.0.0.1:5081'),(5082,'127.0.0.1:5082')]}
        config.setdefault('tail_ips',{})['runtime']='100.64.0.12'
        install_network(200,config)
        ct(308,['systemctl','stop','tailscaled'])
        copy_directory_to_data(308,'/var/lib/tailscale','/var/lib/omc-tail-runtime')
        remote(200,['chown','-R','omctail-runtime:omctail-runtime','/var/lib/omc-tail-runtime'])
        ssh('proxmox',['pct','shutdown','308','--timeout','30'],timeout=45)
        source_off=True
        for suffix in [26,27,29,33]:
            config['addresses']['192.168.0.'+str(suffix)]=[22,8000,3150,55170,5081,5082]+([9090] if suffix==29 else [])
        config['addresses']['192.168.0.31']=[18087]
        config['addresses']['192.168.0.35']=[22]
        install_network(200,config)
        remote(200,['systemctl','reload','ssh'])
        # Once target writers start, keep the newest state for repair, never
        # auto-roll back an already writable database to the old copy.
        published=True
        remote(200,['systemctl','start',*CORE],timeout=150)
        time.sleep(15)
        verify(before_validator,before_laka,before_chain)
        remote(200,['systemctl','start','omc-tail@runtime'])
        time.sleep(5)
        sock='--socket=/run/omc-tail-runtime/tailscaled.sock'
        remote(200,['tailscale',sock,'set','--accept-dns=false','--accept-routes=false','--netfilter-mode=off'])
        for port,target in config['tailscale']['runtime'].items():
            remote(200,['tailscale',sock,'serve','--bg','--tcp='+port,'tcp://'+target])
        status=json.loads(remote(200,['tailscale',sock,'status','--json']).stdout)
        assert '100.64.0.12' in status.get('TailscaleIPs',[])
        assert probe('http://100.64.0.12:55170/healthz')['status']==before_laka['status']
        remote(200,['systemctl','enable',*CORE,*timers,'omc-tail@runtime'])
        remote(200,['systemctl','start',*timers])
        retire(308,200)
        print('runtime_cutover_verified',flush=True)
    except BaseException:
        if not published:
            remote(200,['systemctl','stop','omc-tail@runtime'],check=False)
            for suffix in [26,27,29,31,33,35]:
                remote(200,['ip','address','del',f'192.168.0.{suffix}/24','dev','eth0'],check=False)
            install_network(200,previous_config)
            if source_off: ssh('proxmox',['pct','start','308'])
            ct(308,['systemctl','start','tailscaled',*CORE,*timers],timeout=150)
        raise


def verify(before_validator=None,before_laka=None,before_chain=None):
    for unit in CORE:
        assert remote(200,['systemctl','is-active',unit],check=False).returncode==0, unit+' is not active'
    v=probe('http://192.168.0.31:18087/healthz')
    assert v.get('ok')
    if before_validator: assert v==before_validator
    l=probe('http://192.168.0.33:55170/healthz')
    if before_laka: assert l['status']==before_laka['status']
    assert all(l['services'][key]=='ok' for key in ['neo4j','pg','mongo'])
    print('lakatotree_health',json.dumps(l),flush=True)
    assert probe('http://192.168.0.33:8000/health')['status']=='ok'
    with urllib.request.urlopen('http://192.168.0.33:3150/',timeout=15) as r: assert r.status==200
    with urllib.request.urlopen('http://192.168.0.27:5081/healthz',timeout=15) as r: assert r.status==200
    c=chain_status(200)
    if before_chain:
        assert c['node_info']['network']==before_chain['node_info']['network']
        assert int(c['sync_info']['latest_block_height'])>=int(before_chain['sync_info']['latest_block_height'])
    print('chain_identity_height_verified',c['node_info']['network'],c['sync_info']['latest_block_height'],flush=True)
    out=remote(200,['runuser','-u','golink','--','busctl','--address=unix:path=/run/golink-keyring/bus','get-property','org.freedesktop.secrets','/org/freedesktop/secrets/collection/login','org.freedesktop.Secret.Collection','Locked']).stdout
    assert out.strip()==b'b false','LinkedIn keyring is locked'
    code='''import urllib.request,json
headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
def req(body):
 r=urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:18080/mcp',data=json.dumps(body).encode(),headers=headers),timeout=20)
 if r.headers.get('Mcp-Session-Id'): headers['Mcp-Session-Id']=r.headers['Mcp-Session-Id']
 text=r.read().decode()
 if not text: return {}
 return json.loads(text if not text.startswith('event:') else next(x[6:] for x in text.splitlines() if x.startswith('data: ')))
req({'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'omc-migration-read-probe','version':'1'}}})
req({'jsonrpc':'2.0','method':'notifications/initialized'})
t=req({'jsonrpc':'2.0','id':2,'method':'tools/list'})['result']['tools']
assert len(t)==9 and any(x['name']=='list_datasources' for x in t)
r=req({'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'list_datasources','arguments':{}}})
assert not r.get('error') and not r.get('result',{}).get('isError')
print('grafana_mcp_initialize_list_read_verified')
'''
    print(remote(200,['python3','-c',code],timeout=60).stdout.decode().strip(),flush=True)
    print('runtime_http_and_keyring_verified',flush=True)


def repair_validator_python():
    artifact=Path(os.environ['STORAGE_ARTIFACT_DIR'])/'python3.13-noexecstack'
    prefix=Path(PYTHON).parent.parent
    run(['cc','-O2','-Wl,-z,noexecstack','-Wl,-rpath,'+str(prefix/'lib'),
         '-o',str(artifact),str(Path(__file__).with_name('python_noexecstack_launcher.c')),
         '-l:libpython3.13.so.1.0'])
    target=str(prefix/'bin/python3.13-noexecstack')
    data('from pathlib import Path\nimport sys\np=Path('+repr(target)+');p.write_bytes(sys.stdin.buffer.read());p.chmod(0o755)',input=artifact.read_bytes())
    remote(200,[target,'-c','import sys,threading; t=threading.Thread(target=lambda:None);t.start();t.join();assert sys.version_info[:3]==(3,13,5);print("python_abi_thread_probe_ok")'])
    remote(200,['systemctl','stop','graphspec-validator'])
    data('''from pathlib import Path
for name in ['python','python3','python3.13']:
 p=Path('/opt/graphspec-validator/.venv/bin')/name
 p.unlink();p.symlink_to('''+repr(target)+''')
''')
    remote(200,['systemctl','start','graphspec-validator'])
    time.sleep(5)
    assert probe('http://192.168.0.31:18087/healthz')['ok']
    assert remote(200,['systemctl','show','graphspec-validator','-p','MemoryDenyWriteExecute','--value']).stdout.strip()==b'yes'
    print('validator_thread_creation_fixed_hardening_preserved',flush=True)


def finish():
    verify()
    config=json.loads(remote(200,['cat','/etc/omc-consolidated-network.json']).stdout)
    remote(200,['systemctl','start','omc-tail@runtime'])
    time.sleep(5)
    sock='--socket=/run/omc-tail-runtime/tailscaled.sock'
    remote(200,['tailscale',sock,'set','--accept-dns=false','--accept-routes=false','--netfilter-mode=off'])
    for port,target in config['tailscale']['runtime'].items():
        remote(200,['tailscale',sock,'serve','--bg','--tcp='+port,'tcp://'+target])
    status=json.loads(remote(200,['tailscale',sock,'status','--json']).stdout)
    assert '100.64.0.12' in status.get('TailscaleIPs',[])
    # Existing tailnet policy allows the original Lakatotree endpoint. Other
    # runtime applications use their LAN addresses; do not widen tailnet ACLs.
    assert probe('http://100.64.0.12:55170/healthz')['status']=='degraded'
    timers=[x+'.timer' for x in HELPERS]
    remote(200,['systemctl','enable',*CORE,*timers,'omc-tail@runtime'])
    remote(200,['systemctl','start',*timers])
    retire(308,200)
    print('runtime_cutover_finalized',flush=True)


if __name__=='__main__':
    assert os.environ.get('STORAGE_ARTIFACT_DIR'),'Use proxmox-scratch run'
    {'prepare':prepare,'finish-prepare':finish_prepare,'cutover':cutover,'verify':verify,
     'repair-validator-python':repair_validator_python,'finish':finish}[sys.argv[1]]()
