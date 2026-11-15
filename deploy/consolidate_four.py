#!/usr/bin/env python3
"""Owner-authorized four-guest consolidation. Run through proxmox-scratch.

No source volume is deleted. Private application state travels only over SSH.
Stages are explicit so service cutovers follow inspection of their prerequisites.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

DATA = 'root@192.168.0.25'
STATE = '/var/lib/omc-consolidation/20261026-four'
PYTHON = '/opt/omc-python/cpython-3.13.5-linux-x86_64-gnu/bin/python3.13'


def run(argv, timeout=180, check=True, **kw):
    r = subprocess.run(argv, timeout=timeout, capture_output=True, **kw)
    if check and r.returncode:
        # Never include command arguments or remote payloads in exceptions.
        raise RuntimeError(f'{argv[0]} exited {r.returncode}: {r.stderr.decode(errors="replace")[-1600:]}')
    return r


def ssh(host, argv, **kw):
    return run(['ssh', '-o', 'BatchMode=yes', host, shlex.join(argv)], **kw)


def ct(i, argv, **kw):
    return ssh('proxmox', ['pct', 'exec', str(i), '--', *argv], **kw)


def data(code, **kw):
    return ssh(DATA, ['python3', '-c', code], **kw)


def remote(i, argv, **kw):
    return ssh(DATA, argv, **kw) if i == 200 else ct(i, argv, **kw)


def remote_write(i, path, content, mode=0o644):
    return remote(i, ['python3','-c',
        'from pathlib import Path\nimport sys\np=Path(sys.argv[1]);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(sys.stdin.buffer.read());p.chmod(int(sys.argv[2],8))',path,oct(mode)],input=content.encode())


def install_network(i, config):
    here=Path(__file__).parent
    for name in config.get('tailscale',{}):
        if remote(i,['id','omctail-'+name],check=False).returncode:
            remote(i,['useradd','--system','--user-group','--no-create-home','--home-dir','/var/lib/omc-tail-'+name,'--shell','/usr/sbin/nologin','omctail-'+name])
    remote_write(i,'/usr/local/lib/omc_consolidated_network.py',(here/'consolidated_network.py').read_text(),0o755)
    remote_write(i,'/etc/systemd/system/omc-tail@.service',(here/'omc-tail@.service').read_text())
    remote_write(i,'/etc/omc-consolidated-network.json',json.dumps(config,indent=2)+'\n',0o600)
    remote_write(i,'/etc/systemd/system/omc-consolidated-network.service',
        '[Unit]\nDescription=Addresses and access rules for consolidated services\nAfter=network-online.target networking.service nftables.service docker.service\nWants=network-online.target\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\nExecStart=/usr/bin/python3 /usr/local/lib/omc_consolidated_network.py\nExecReload=/usr/bin/python3 /usr/local/lib/omc_consolidated_network.py\n\n[Install]\nWantedBy=multi-user.target\n')
    remote(i,['systemctl','daemon-reload'])
    remote(i,['systemctl','enable','omc-consolidated-network.service'])
    active=remote(i,['systemctl','is-active','omc-consolidated-network.service'],check=False).returncode==0
    remote(i,['systemctl','reload' if active else 'start','omc-consolidated-network.service'])


def save_source(i):
    ssh('proxmox',['python3','-c',
        'from pathlib import Path\nimport shutil,sys\np=Path(sys.argv[1]);p.mkdir(parents=True,exist_ok=True,mode=0o700);d=p/(sys.argv[2]+".conf");\nif not d.exists(): shutil.copy2("/etc/pve/lxc/"+sys.argv[2]+".conf",d);d.chmod(0o600)',STATE,str(i)])


def copy_directory_to_data(i, source, target):
    data('from pathlib import Path\nPath('+repr(target)+').mkdir(parents=True,exist_ok=True)')
    transfer(['ssh','proxmox',shlex.join(['timeout','600','pct','exec',str(i),'--','tar','-C',source,'-cf','-','.'])],
             ['ssh',DATA,shlex.join(['timeout','600','tar','--numeric-owner','--same-permissions','-C',target,'-xf','-'])])


def database_probe(i, uri):
    code='''from pathlib import Path
import json,sys
sys.path.append('/opt/codekg/venv-blarify/lib/python3.13/site-packages')
from neo4j import GraphDatabase
with GraphDatabase.driver(sys.argv[1],auth=('neo4j',Path('/etc/codekg/neo4j-password').read_text().strip()),connection_timeout=10,max_transaction_retry_time=10) as d:
 with d.session(database='neo4j',default_access_mode='READ') as s:
  n=s.run('MATCH (n) RETURN count(n) AS count').single()['count']
  r=s.run('MATCH ()-[r]->() RETURN count(r) AS count').single()['count']
print(json.dumps({'nodes':n,'relationships':r}))
'''
    python=PYTHON if i==200 else '/opt/codekg/venv-blarify/bin/python'
    return json.loads(remote(i,[python,'-c',code,uri],timeout=45).stdout)


def retire(i, target):
    ssh('proxmox',['pct','set',str(i),'--onboot','0','--tags',f'rollback-only;merged-{target}'])
    print(json.dumps({'retired':i,'target':target,'source_disk':'retained'}),flush=True)


def transfer(source, target, timeout=600):
    """Two argv vectors, bounded streaming; no intermediate credential archive."""
    a = subprocess.Popen(source, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    b = subprocess.Popen(target, stdin=a.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    a.stdout.close()
    try:
        out, err = b.communicate(timeout=timeout)
        _, aerr = a.communicate(timeout=20)
        if a.returncode or b.returncode:
            raise RuntimeError(f'transfer failed: producer={a.returncode}, consumer={b.returncode}; {(aerr+err)[-1200:].decode(errors="replace")}')
        return out
    finally:
        for p in (a, b):
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=10)


def ct_to_data(i, paths):
    source = ['ssh', 'proxmox', shlex.join(['timeout', '600', 'pct', 'exec', str(i), '--', 'tar', '-C', '/', '-cf', '-', *[p.lstrip('/') for p in paths]])]
    target = ['ssh', DATA, 'timeout 600 tar --numeric-owner --same-permissions --keep-directory-symlink -C / -xf -']
    return transfer(source, target)


def prepare_data():
    bulk = '/srv/expansion20tb/pool/Development/' + str(Path(os.environ['STORAGE_ARTIFACT_DIR']).relative_to('/mnt/development')) + '/apt-cache'
    data('''from pathlib import Path
import subprocess,os
p=Path('''+repr(bulk)+''');p.mkdir(mode=0o755,exist_ok=True)
(p/'partial').mkdir(exist_ok=True)
subprocess.run(['chown','-R','1000:1000',str(p)],check=True)
subprocess.run(['systemd-run','--scope','--quiet','-p','MemoryMax=2G','-p','MemorySwapMax=0','env','DEBIAN_FRONTEND=noninteractive','NEEDRESTART_MODE=l','apt-get','-o','Dir::Cache::archives='+str(p),'-o','APT::Sandbox::User=metahumotonic27','install','-y','--no-install-recommends','openjdk-21-jre-headless','libsecret-tools','gnome-keyring','dbus-x11','iputils-arping'],check=True,timeout=600,stdout=subprocess.DEVNULL)
subprocess.run(['chown','-R','1000:1000',str(p)],check=True)
print('data_dependencies_ready')
''', timeout=650)
    print('data_dependencies_ready', flush=True)


def prepare_codekg():
    data('''from pathlib import Path
import subprocess,pwd
base=Path('/srv/dgx4tb/nas/omc-runtime');base.mkdir(mode=0o755,exist_ok=True)
for name in ['codekg','joern','src']:
 target=base/name;target.mkdir(exist_ok=True)
 link=Path('/opt')/name
 if link.exists(): assert link.is_symlink() and link.resolve()==target
 else: link.symlink_to(target,target_is_directory=True)
try: pwd.getpwnam('neo4j')
except KeyError: subprocess.run(['useradd','--system','--user-group','--no-create-home','--home-dir','/var/lib/neo4j','--shell','/usr/sbin/nologin','neo4j'],check=True)
''')
    ct_to_data(300, ['/usr/share/neo4j','/etc/neo4j'])
    for name in ['codekg','joern','src']:
        transfer(['ssh','proxmox',shlex.join(['timeout','600','pct','exec','300','--','tar','-C','/opt/'+name,'-cf','-','.'])],
                 ['ssh',DATA,shlex.join(['timeout','600','tar','--numeric-owner','-C','/srv/dgx4tb/nas/omc-runtime/'+name,'-xf','-'])])
        print('codekg_copied',name,flush=True)
    data('''from pathlib import Path
import subprocess
Path('/var/lib/neo4j').mkdir(exist_ok=True)
Path('/var/log/neo4j').mkdir(exist_ok=True)
subprocess.run(['chown','-R','neo4j:neo4j','/var/lib/neo4j','/var/log/neo4j','/etc/neo4j'],check=True)
r=subprocess.run(['runuser','-u','neo4j','--','env','NEO4J_CONF=/etc/neo4j','NEO4J_HOME=/var/lib/neo4j','/usr/share/neo4j/bin/neo4j','--version'],capture_output=True,text=True,check=True)
print(r.stdout.strip())
''')
    print('codekg_binaries_staged_source_still_running', flush=True)


def prepare_desk():
    import re
    artifacts = Path(os.environ['STORAGE_ARTIFACT_DIR'])
    packages = []
    for package in ['chromium', 'chromium-common', 'chromium-sandbox']:
        stage = Path(os.environ['TMPDIR']) / package
        stage.mkdir()
        status = ct(310, ['dpkg-query', '-s', package]).stdout.decode()
        fields = re.split(r'\n(?=[A-Za-z][A-Za-z-]*:)', status.rstrip())
        control = '\n'.join(f for f in fields if f.split(':', 1)[0] not in ['Status', 'Conffiles', 'Config-Version']) + '\n'
        code = '''import subprocess,os,sys
files=subprocess.check_output(['dpkg-query','-L',sys.argv[1]],text=True).splitlines()
files=[p for p in files if os.path.lexists(p)]
p=subprocess.run(['tar','--no-recursion','--null','-C','/','-cf','-','-T','-'],input=b''.join(p.lstrip('/').encode()+b'\\0' for p in files))
sys.exit(p.returncode)
'''
        transfer(['ssh','proxmox',shlex.join(['pct','exec','310','--','python3','-c',code,package])],
                 ['tar','--no-same-owner','--same-permissions','-C',str(stage),'-xf','-'])
        debian = stage/'DEBIAN';debian.mkdir();debian.chmod(0o755)
        (debian/'control').write_text(control);(debian/'control').chmod(0o644)
        for suffix in ['preinst','postinst','prerm','postrm','triggers','conffiles','md5sums']:
            r=ct(310,['cat',f'/var/lib/dpkg/info/{package}.{suffix}'],check=False)
            if r.returncode == 0:
                p=debian/suffix;p.write_bytes(r.stdout)
                p.chmod(0o755 if suffix in ['preinst','postinst','prerm','postrm'] else 0o644)
        dest=artifacts/(package+'_152.0.7977.82-1~deb13u1_amd64.deb')
        run(['dpkg-deb','--root-owner-group','-Zgzip','-z1','--build',str(stage),str(dest)],timeout=180)
        packages.append(str(dest))
        print('repacked_installed_browser',package,flush=True)
    cache=artifacts/'apt-cache';cache.mkdir();(cache/'partial').mkdir()
    ct(307,['systemd-run','--scope','--quiet','-p','MemoryMax=2G','-p','MemorySwapMax=0',
            'env','DEBIAN_FRONTEND=noninteractive','NEEDRESTART_MODE=l','apt-get',
            '-o','Dir::Cache::archives='+str(cache),'-o','APT::Sandbox::User=lagyeongjun',
            'install','-y','--no-install-recommends',*packages,'xrdp','xorgxrdp','xfce4',
            'xfce4-terminal','dbus-x11','xauth','x11-utils','iputils-arping'],timeout=650)
    # Force reinstall the recovered payload even when apt sees the same version.
    ct(307,['dpkg','-i',*packages],timeout=180)
    repair_browser_permissions()


def repair_browser_permissions():
    code='''from pathlib import Path
import subprocess,stat,json
out={}
for pkg in ['chromium','chromium-common','chromium-sandbox']:
 for name in subprocess.check_output(['dpkg-query','-L',pkg],text=True).splitlines():
  p=Path(name)
  if not p.exists() or p.is_symlink(): continue
  out[name]=stat.S_IMODE(p.stat().st_mode)
print(json.dumps(out))
'''
    modes=ct(310,['python3','-c',code]).stdout
    ct(307,['python3','-c','''from pathlib import Path
import sys,json,stat
count=0
for name,mode in json.load(sys.stdin).items():
 p=Path(name)
 if p.exists() and not p.is_symlink() and stat.S_IMODE(p.stat().st_mode)!=mode:
  p.chmod(mode);count+=1
print('source_package_modes_restored',count)
'''],input=modes)
    r=ct(307,['runuser','-u','lagyeongjun','--','python3','-c',"import os;os.chdir('/home/lagyeongjun');os.execvp('chromium',['chromium','--version'])"])
    print(r.stdout.decode().strip(),flush=True)


def prepare_python():
    stage=Path(os.environ['TMPDIR'])/'python'
    run(['uv','python','install','3.13.5','--install-dir',str(stage),'--no-bin',
         '--cache-dir',str(Path(os.environ['TMPDIR'])/'uv')],timeout=300)
    data('''from pathlib import Path
p=Path('/srv/dgx4tb/nas/omc-runtime/python');p.mkdir(exist_ok=True)
link=Path('/opt/omc-python')
if not link.exists(): link.symlink_to(p,target_is_directory=True)
else: assert link.resolve()==p
''')
    transfer(['tar','-C',str(stage),'-cf','-','.'],
             ['ssh',DATA,'tar --no-same-owner -C /srv/dgx4tb/nas/omc-runtime/python -xf -'])
    print(ssh(DATA,['/opt/omc-python/cpython-3.13.5-linux-x86_64-gnu/bin/python3.13','--version']).stdout.decode().strip(),flush=True)


def migrate_codekg():
    import time
    save_source(300)
    before=database_probe(300,'bolt://127.0.0.1:7687')
    print('codekg_before',json.dumps(before),flush=True)
    # Stage a listener visible only within the data VM before publishing addresses.
    config={'addresses':{},'tailscale':{'codekg':{'7687':'192.168.0.19:7687'}},'tail_ips':{'codekg':'100.64.0.8'}}
    install_network(200,config)
    ct_to_data(300,['/etc/codekg'])
    source_stopped=False
    published=False
    try:
        ct(300,['systemctl','disable','neo4j.service'])
        ct(300,['systemctl','stop','neo4j.service'])
        ct_to_data(300,['/var/lib/neo4j'])
        # Compare every regular file while both database writers are stopped.
        digest='''from pathlib import Path
import hashlib,json,os,stat
h=hashlib.sha256();count=0
base=Path('/var/lib/neo4j')
for root,dirs,files in os.walk(base,followlinks=False):
 dirs.sort()
 for name in sorted(files):
  p=Path(root)/name
  if not stat.S_ISREG(p.lstat().st_mode): continue
  h.update(str(p.relative_to(base)).encode()+b'\\0')
  with p.open('rb') as f:
   for chunk in iter(lambda:f.read(1048576),b''): h.update(chunk)
  count+=1
print(json.dumps({'files':count,'sha256':h.hexdigest()}))
'''
        assert json.loads(ct(300,['python3','-c',digest]).stdout)==json.loads(data(digest).stdout),'Database file checksum mismatch'
        data('''from pathlib import Path
import subprocess
p=Path('/etc/neo4j/neo4j.conf');text=p.read_text()
for key in ['server.default_listen_address','server.bolt.listen_address','server.bolt.advertised_address']:
 text='\\n'.join(l for l in text.splitlines() if not l.startswith(key+'='))+'\\n'
p.write_text(text+'server.default_listen_address=127.0.0.1\\nserver.bolt.listen_address=127.0.0.1:17687\\nserver.bolt.advertised_address=100.64.0.8:7687\\n')
subprocess.run(['chown','-R','neo4j:neo4j','/var/lib/neo4j','/var/log/neo4j','/etc/neo4j'],check=True)
''')
        remote_write(200,'/etc/systemd/system/codekg.service',
            '[Unit]\nDescription=CodeKG Neo4j 2026.06, migrated from CT300\nAfter=network-online.target omc-consolidated-network.service\nRequires=omc-consolidated-network.service\nStartLimitIntervalSec=300\nStartLimitBurst=3\n\n[Service]\nUser=neo4j\nGroup=neo4j\nEnvironment=NEO4J_CONF=/etc/neo4j\nEnvironment=NEO4J_HOME=/var/lib/neo4j\nExecStart=/usr/share/neo4j/bin/neo4j console\nLimitNOFILE=60000\nTimeoutSec=120\nMemoryHigh=3G\nMemoryMax=4G\nMemorySwapMax=512M\nTasksMax=512\nRestart=on-failure\nRestartSec=10\n\n[Install]\nWantedBy=multi-user.target\n')
        remote(200,['systemctl','daemon-reload'])
        remote(200,['systemctl','start','codekg'])
        time.sleep(15)
        assert database_probe(200,'bolt://127.0.0.1:17687')==before,'Isolated target database counts differ'
        print('codekg_isolated_restore_verified',flush=True)
        ct(300,['systemctl','stop','tailscaled'])
        copy_directory_to_data(300,'/var/lib/tailscale','/var/lib/omc-tail-codekg')
        remote(200,['chown','-R','omctail-codekg:omctail-codekg','/var/lib/omc-tail-codekg'])
        ssh('proxmox',['pct','shutdown','300','--timeout','30'],timeout=45)
        source_stopped=True
        config['addresses']['192.168.0.19']=[7687]
        install_network(200,config)
        data("from pathlib import Path\np=Path('/etc/neo4j/neo4j.conf');p.write_text(p.read_text().replace('server.bolt.listen_address=127.0.0.1:17687','server.bolt.listen_address=192.168.0.19:7687'))")
        remote(200,['systemctl','restart','codekg'])
        time.sleep(15)
        assert database_probe(200,'bolt://192.168.0.19:7687')==before
        remote(200,['systemctl','start','omc-tail@codekg'])
        time.sleep(5)
        sock='--socket=/run/omc-tail-codekg/tailscaled.sock'
        remote(200,['tailscale',sock,'set','--accept-dns=false','--accept-routes=false','--netfilter-mode=off'])
        remote(200,['tailscale',sock,'serve','--bg','--tcp=7687','tcp://192.168.0.19:7687'])
        published=True
        time.sleep(5)
        status=json.loads(remote(200,['tailscale',sock,'status','--json']).stdout)
        assert '100.64.0.8' in status.get('TailscaleIPs',[]), 'Tailscale identity mismatch'
        assert database_probe(200,'bolt://100.64.0.8:7687')==before
        remote(200,['systemctl','enable','codekg','omc-tail@codekg'])
        retire(300,200)
        print('codekg_lan_and_tailnet_counts_verified',json.dumps(before),flush=True)
    except BaseException:
        if not published:
            remote(200,['systemctl','stop','codekg','omc-tail@codekg'],check=False)
            remote(200,['ip','address','del','192.168.0.19/24','dev','eth0'],check=False)
            config['addresses']={};install_network(200,config)
            if source_stopped: ssh('proxmox',['pct','start','300'])
            ct(300,['systemctl','enable','--now','neo4j','tailscaled'])
        # Once publicly writable, preserve the target's newest data for repair.
        raise


def finish_codekg():
    import time,socket
    config=json.loads(remote(200,['cat','/etc/omc-consolidated-network.json']).stdout)
    config['tail_ips']={'codekg':'100.64.0.8'}
    install_network(200,config)
    remote(200,['systemctl','start','codekg','omc-tail@codekg'])
    time.sleep(15)
    before=database_probe(200,'bolt://192.168.0.19:7687')
    # The primary data VM Tailscale identity does not have this peer in its
    # authorized map. Validate from the existing dev client, not by widening it.
    with socket.create_connection(('100.64.0.8',7687),timeout=10) as s:
        s.sendall(bytes.fromhex('6060b017000001ff000808050002040400000003'))
        assert s.recv(4) in [bytes.fromhex('000001ff'),bytes.fromhex('00000805')]
    remote(200,['systemctl','enable','codekg','omc-tail@codekg'])
    retire(300,200)
    print('codekg_lan_counts_and_external_tailnet_protocol_verified',json.dumps(before),flush=True)


def migrate_desk():
    import time,urllib.request
    save_source(310);save_source(307)
    assert ct(307,['systemctl','is-active','chatgpt-web-relay'],check=False).returncode
    browser_units=[f'chatgpt-web-browser@pro-{i}' for i in range(1,5)]
    tabs_code='''import json,urllib.request
print(json.dumps({str(p):[x['url'] for x in json.load(urllib.request.urlopen(f'http://127.0.0.1:{p}/json/list',timeout=5)) if x.get('type')=='page' and x.get('url','').startswith('https://chatgpt.com/')] for p in range(9231,9235)}))
'''
    before_tabs=json.loads(ct(310,['python3','-c',tabs_code]).stdout)
    copy_code='''from pathlib import Path
import subprocess,os,sys
def root(i):
 pid=subprocess.check_output(['lxc-info','-n',str(i),'-pH'],text=True).strip()
 assert pid.isdigit()
 return Path('/proc')/pid/'root'
s,t=root(310),root(307)
paths=['opt/chatgpt-web-relay','usr/local/lib/chatgpt-web-relay','home/lagyeongjun/.local/share/chatgpt-web-relay','home/lagyeongjun/.local/bin/chatgpt-web-browsers','etc/systemd/system/chatgpt-web-display.service','etc/systemd/system/chatgpt-web-browser@.service','etc/systemd/system/chatgpt-web-relay.service']
args=['rsync','-aH','--omit-dir-times','--numeric-ids','--relative']+(['--checksum'] if sys.argv[1]=='final' else [])+[str(s)+'/./'+p for p in paths]+[str(t)+'/']
subprocess.run(args,check=True,timeout=600)
cfg=t/'etc/chatgpt-web-relay';cfg.mkdir(mode=0o700,exist_ok=True);os.chown(cfg,101000,101000)
subprocess.run(['rsync','-aH','--numeric-ids',str(s/'home/lagyeongjun/.config/chatgpt-web-relay')+'/',str(cfg)+'/'],check=True,timeout=30)
if sys.argv[1]=='final':
 # Remove stale WAL and browser lock files only inside the newly staged state
 # directory, after both source relay services and browsers have stopped.
 rel='home/lagyeongjun/.local/share/chatgpt-web-relay'
 subprocess.run(['rsync','-aH','--checksum','--delete','--numeric-ids',str(s/rel)+'/',str(t/rel)+'/'],check=True,timeout=300)
 r=subprocess.run(args[:1]+['--dry-run','--checksum','--itemize-changes']+args[1:],check=True,capture_output=True,timeout=300)
 assert not r.stdout.strip(), 'Desk file checksum mismatch: '+str([line[:11].decode() for line in r.stdout.splitlines()[:10]])
 for p in ['xfce4','autostart','chromium']:
  src=s/('home/lagyeongjun/.config/'+p);dst=t/('home/lagyeongjun/.config/'+p)
  if src.exists() and not dst.exists(): subprocess.run(['rsync','-aH','--numeric-ids',str(src),str(dst.parent)+'/'],check=True,timeout=30)
'''
    ssh('proxmox',['python3','-c',copy_code,'stage'],timeout=650)
    print('desk_files_staged',flush=True)
    for account in ['pro-1','pro-2','pro-3','pro-4']:
        r=run(['/home/lagyeongjun/CD/chatgpt-api/chatgpt-api','generation',account,'--json'],timeout=40)
        state=json.loads(r.stdout)
        assert state.get('state')=='IDLE' and state.get('scan_complete') and not state.get('ui_busy'), 'Browser generation is not idle'
    before_tabs=json.loads(ct(310,['python3','-c',tabs_code]).stdout)
    source_stopped=False
    relay_started=False
    config={'addresses':{},'tailscale':{'desk':{'22':'127.0.0.1:22','3389':'127.0.0.1:3389','5515':'192.168.0.30:5515'}},'tail_ips':{'desk':'100.64.0.17'}}
    install_network(307,config)
    try:
        ct(310,['runuser','-u','lagyeongjun','--','env','XDG_RUNTIME_DIR=/run/user/1000','systemctl','--user','stop','chatgpt-web-relay'])
        ct(310,['systemctl','stop','chatgpt-web-relay'])
        # No new submissions after the relay stops. Existing UNKNOWN receipts
        # and account pauses are copied without resending or clearing them.
        ct(310,['systemctl','stop','chatgpt-web-display',*browser_units])
        assert ct(310,['pgrep','-x','chromium'],check=False).returncode, 'Source browser still running'
        ssh('proxmox',['python3','-c',copy_code,'final'],timeout=650)
        # Preserve the owner launcher and its startup behavior. Old SNSS window
        # recovery is separate from the service cutover and remains incomplete.
        remote_write(307,'/etc/systemd/system/chatgpt-web-browser@.service.d/50-consolidated.conf',
            '[Service]\nMemoryMax=6G\nMemorySwapMax=512M\nTasksMax=512\n')
        remote_write(307,'/etc/systemd/system/chatgpt-web-relay.service.d/50-consolidated.conf',
            '[Unit]\nAfter=omc-consolidated-network.service\nRequires=omc-consolidated-network.service\nStartLimitIntervalSec=300\nStartLimitBurst=3\n[Service]\nEnvironment=WEB_RELAY_CONFIG_DIR=/etc/chatgpt-web-relay\nEnvironment=WEB_RELAY_STATE_DIR=/home/lagyeongjun/.local/share/chatgpt-web-relay\nReadOnlyPaths=/etc/chatgpt-web-relay\nExecCondition=/usr/bin/python3 /home/lagyeongjun/.local/share/chatgpt-web-relay/repair/2026-10-15-current/serve-condition.py\nTasksMax=128\n')
        # Copy the stopped network identity after all application state is final.
        ct(310,['systemctl','stop','tailscaled'])
        ssh('proxmox',['python3','-c','''from pathlib import Path
import subprocess,os
roots=[]
for i in [310,307]:
 pid=subprocess.check_output(['lxc-info','-n',str(i),'-pH'],text=True).strip();roots.append(Path('/proc')/pid/'root')
t=roots[1]/'var/lib/omc-tail-desk';t.mkdir(mode=0o700,exist_ok=True)
subprocess.run(['rsync','-aH','--numeric-ids',str(roots[0]/'var/lib/tailscale')+'/',str(t)+'/'],check=True)
'''])
        ct(307,['chown','-R','omctail-desk:omctail-desk','/var/lib/omc-tail-desk'])
        ssh('proxmox',['pct','shutdown','310','--timeout','30'],timeout=45)
        source_stopped=True
        # The initial live copy captured Chromium singleton links. A later
        # rsync without --delete retains them after graceful source shutdown.
        # Remove only these stale locks, with both browser instances stopped.
        ct(307,['python3','-c','''from pathlib import Path
import subprocess
assert subprocess.run(['pgrep','-x','chromium'],stdout=subprocess.DEVNULL).returncode != 0
for i in range(1,5):
 p=Path(f'/home/lagyeongjun/.local/share/chatgpt-web-relay/profiles/pro-{i}')
 for name in ['SingletonLock','SingletonCookie','SingletonSocket']:
  q=p/name
  if q.is_symlink(): q.unlink()
'''])
        config['addresses']['192.168.0.30']=[22,3389,5515]
        install_network(307,config)
        ct(307,['systemctl','daemon-reload'])
        ct(307,['systemctl','start','chatgpt-web-display',*browser_units],timeout=120)
        time.sleep(15)
        after_tabs=json.loads(ct(307,['python3','-c',tabs_code]).stdout)
        print('desk_restored_tab_counts',{p:len(v) for p,v in after_tabs.items()},flush=True)
        assert all(set(urls)<=set(after_tabs[port]) for port,urls in before_tabs.items()), 'Some source conversation tabs were not restored'
        # The older SNSS snapshot does not restore the original window layout
        # in Chromium. Keep it intact on the host; do not equate today's tab
        # counts with proof that all pre-migration tabs have been recovered.
        print('desk_current_source_tabs_verified_original_layout_unverified',{p:len(v) for p,v in after_tabs.items()},flush=True)
        ct(307,['systemctl','start','chatgpt-web-relay'])
        relay_started=True
        time.sleep(5)
        with urllib.request.urlopen('http://192.168.0.30:5515/healthz',timeout=10) as r: assert r.status==200
        ct(307,['systemctl','start','omc-tail@desk'])
        time.sleep(5)
        sock='--socket=/run/omc-tail-desk/tailscaled.sock'
        ct(307,['tailscale',sock,'set','--accept-dns=false','--accept-routes=false','--netfilter-mode=off'])
        for port,target in config['tailscale']['desk'].items():
            ct(307,['tailscale',sock,'serve','--bg','--tcp='+port,'tcp://'+target])
        status=json.loads(ct(307,['tailscale',sock,'status','--json']).stdout)
        assert '100.64.0.17' in status.get('TailscaleIPs',[])
        ct(307,['systemctl','enable','chatgpt-web-display','chatgpt-web-relay',*browser_units,'omc-tail@desk','xrdp'])
        retire(310,307)
        print('desk_cutover_verified',flush=True)
    except BaseException:
        if not relay_started:
            ct(307,['systemctl','stop','chatgpt-web-display',*browser_units,'chatgpt-web-relay','omc-tail@desk'],check=False)
            ct(307,['ip','address','del','192.168.0.30/24','dev','eth0'],check=False)
            config['addresses']={};install_network(307,config)
            if source_stopped: ssh('proxmox',['pct','start','310'])
            ct(310,['systemctl','start','tailscaled','chatgpt-web-display',*browser_units],timeout=120)
            ct(310,['runuser','-u','lagyeongjun','--','env','XDG_RUNTIME_DIR=/run/user/1000','systemctl','--user','start','chatgpt-web-relay'])
        raise


def probe_desk_tabs():
    import time
    assert ct(307,['systemctl','is-active','chatgpt-web-relay'],check=False).returncode
    ssh('proxmox',['python3','-c','''from pathlib import Path
import subprocess
pid=subprocess.check_output(['lxc-info','-n','307','-pH'],text=True).strip()
root=Path('/proc')/pid/'root'
for i in range(1,5):
 assert subprocess.run(['pct','exec','307','--','systemctl','is-active','--quiet',f'chatgpt-web-browser@pro-{i}']).returncode != 0
 s=Path('/var/lib/omc-consolidation/20261026-four/desk-sessions-before-cutover')/f'pro-{i}'
 t=root/f'home/lagyeongjun/.local/share/chatgpt-web-relay/profiles/pro-{i}/Default/Sessions'
 subprocess.run(['rsync','-a','--delete','--chown=101000:101000',str(s)+'/',str(t)+'/'],check=True)
'''])
    code='''const port=Number(process.argv[1]);
const list=()=>fetch(`http://127.0.0.1:${port}/json/list`).then(r=>r.json());
let page=(await list()).find(x=>x.type==='page');
const ws=new WebSocket(page.webSocketDebuggerUrl);await new Promise((ok,no)=>{ws.onopen=ok;ws.onerror=no});
let seq=0;
const send=(method,params={})=>new Promise((ok,no)=>{const id=++seq;const listener=e=>{const d=JSON.parse(e.data);if(d.id===id){ws.removeEventListener('message',listener);d.error?no(Error(d.error.message)):ok(d.result)}};ws.addEventListener('message',listener);ws.send(JSON.stringify({id,method,params}))});
await send('Page.bringToFront');
await send('Input.dispatchKeyEvent',{type:'keyDown',key:'T',code:'KeyT',modifiers:10,windowsVirtualKeyCode:84,nativeVirtualKeyCode:84});
await send('Input.dispatchKeyEvent',{type:'keyUp',key:'T',code:'KeyT',modifiers:10,windowsVirtualKeyCode:84,nativeVirtualKeyCode:84});
ws.close();
await new Promise(r=>setTimeout(r,4000));
const pages=(await list()).filter(x=>x.type==='page');
console.log(JSON.stringify(pages.map(x=>x.url)));
'''
    try:
        for i in range(1,5):
            ct(307,['systemctl','start',f'chatgpt-web-browser@pro-{i}'],timeout=60)
            time.sleep(3)
            urls=json.loads(ct(307,['/opt/chatgpt-web-relay/node/bin/node','--input-type=module','-e',code,str(9230+i)],timeout=20).stdout)
            print('native_closed_window_restore',i,len(urls),sum(x.startswith('https://chatgpt.com/') for x in urls),flush=True)
            ssh('proxmox',['python3','-c','from pathlib import Path\nimport sys\np=Path(sys.argv[1]);p.write_bytes(sys.stdin.buffer.read());p.chmod(0o600)',STATE+f'/desk-restored-pro-{i}.json'],input=json.dumps(urls).encode())
            ct(307,['systemctl','stop',f'chatgpt-web-browser@pro-{i}'])
    finally:
        ct(307,['systemctl','stop','chatgpt-web-display',*[f'chatgpt-web-browser@pro-{i}' for i in range(1,5)]],check=False)


def main():
    assert os.environ.get('STORAGE_ARTIFACT_DIR'), 'Use proxmox-scratch run'
    commands = {'prepare-data': prepare_data, 'prepare-codekg': prepare_codekg,
                'prepare-desk': prepare_desk, 'prepare-python': prepare_python,
                'codekg': migrate_codekg, 'finish-codekg': finish_codekg,
                'desk': migrate_desk, 'repair-browser-permissions':repair_browser_permissions,
                'probe-desk-tabs':probe_desk_tabs}
    commands[sys.argv[1]]()


if __name__ == '__main__':
    main()
