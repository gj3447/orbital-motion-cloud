#!/usr/bin/env python3
"""Move the idle SUPULLIM runner from CT303 to VM309; retain source disk."""
import json
import os
import shlex
import subprocess

UNIT = 'actions.runner.gj3447-SUPULLIM.supullim-ci-01.service'
DEST = 'inspect@192.168.0.34'


def ssh(host, args, **kw):
    return subprocess.run(['ssh', '-o', 'BatchMode=yes', host, shlex.join(args)],
                          capture_output=True, check=True, timeout=180, **kw)


def source(*args, **kw):
    return ssh('proxmox', ['pct', 'exec', '303', '--', *args], **kw)


def target(code):
    return ssh(DEST, ['sudo', '-n', 'python3', '-c', 'from pathlib import Path\n'+code])


def main():
    assert os.environ.get('STORAGE_ARTIFACT_DIR'), 'Use proxmox-scratch run'
    assert b'Runner.Worker' not in source('ps', '-eo', 'comm').stdout, 'CI job is active'
    prep = '''
import subprocess,pwd
try: pwd.getpwnam('supullim-ci')
except KeyError:
 subprocess.run(['useradd','--system','--user-group','--no-create-home','--home-dir','/home/supullim-ci','--shell','/bin/bash','supullim-ci'],check=True)
assert not Path('/opt/actions-runner-supullim').exists(), 'Target already populated'
'''
    target(prep)
    source('systemctl', 'stop', UNIT)
    try:
        assert b'Runner.Worker' not in source('ps', '-eo', 'comm').stdout, 'Worker appeared during drain'
        cmd = ['timeout', '300', 'pct', 'exec', '303', '--', 'tar', '-C', '/', '-cf', '-',
               'opt/actions-runner-supullim', 'home/supullim-ci', 'etc/systemd/system/'+UNIT]
        # Stream through bounded pipes: no plaintext credential archive or multi-GB
        # NFS page cache in the coordinator's workload cgroup.
        producer = subprocess.Popen(['ssh', 'proxmox', shlex.join(cmd)],
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        consumer = subprocess.Popen(['ssh', DEST, 'sudo -n timeout 300 tar -C / -xf -'],
                                    stdin=producer.stdout, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        producer.stdout.close()
        consumer.communicate(timeout=310)
        assert producer.wait(timeout=15) == 0 and consumer.returncode == 0, 'Transfer failed'
        validation = target('''
import subprocess,hashlib,json
root=Path('/opt/actions-runner-supullim')
p=subprocess.run(['runuser','-u','supullim-ci','--',str(root/'bin/Runner.Listener'),'--version'],capture_output=True,text=True,check=True)
print(json.dumps({'version':p.stdout.strip(),'credential_hashes':{x:hashlib.sha256((root/x).read_bytes()).hexdigest() for x in ['.credentials','.credentials_rsaparams','.runner']}}))
''')
        dest = json.loads(validation.stdout)
        src = json.loads(source('python3', '-c', '''
from pathlib import Path
import hashlib,json
root=Path('/opt/actions-runner-supullim')
print(json.dumps({x:hashlib.sha256((root/x).read_bytes()).hexdigest() for x in ['.credentials','.credentials_rsaparams','.runner']}))
''').stdout)
        assert src == dest['credential_hashes'], 'Runner identity differs'
        target('''
import subprocess
p=Path('/etc/systemd/system/'''+UNIT+'''.d/50-runtime-budget.conf')
p.parent.mkdir(exist_ok=True)
p.write_text('[Unit]\\nStartLimitIntervalSec=300\\nStartLimitBurst=3\\n[Service]\\nMemoryHigh=6G\\nMemoryMax=8G\\nMemorySwapMax=0\\nTasksMax=512\\nOOMPolicy=continue\\nRestart=on-failure\\nRestartSec=10\\n')
subprocess.run(['systemctl','daemon-reload'],check=True)
subprocess.run(['systemctl','start','''+repr(UNIT)+'''],check=True)
''')
        # Connection establishment is inspected after startup; not a retry loop.
        target('import time; time.sleep(8)')
        check = json.loads(target('''
import subprocess,json
unit='''+repr(UNIT)+'''
log=subprocess.check_output(['journalctl','-u',unit,'--since','2 minutes ago','--no-pager'],text=True)
active=subprocess.check_output(['systemctl','is-active',unit],text=True).strip()
print(json.dumps({'active':active,'connected':'Connected to GitHub' in log,'listening':'Listening for Jobs' in log}))
''').stdout)
        assert check == {'active': 'active', 'connected': True, 'listening': True}, check
        target("import subprocess; subprocess.run(['systemctl','enable',"+repr(UNIT)+"],check=True)")
        ssh('proxmox', ['pct', 'shutdown', '303', '--timeout', '30'])
        ssh('proxmox', ['pct', 'set', '303', '--onboot', '0', '--tags', 'rollback-only;merged-309'])
        print(json.dumps({'source': 303, 'target': 309, 'version':dest['version'], **check, 'source_disk':'retained'}))
    except BaseException:
        try:
            target("import subprocess; subprocess.run(['systemctl','stop',"+repr(UNIT)+"],check=False)")
        finally:
            status = ssh('proxmox', ['pct', 'status', '303']).stdout
            if b'stopped' in status:
                ssh('proxmox', ['pct', 'start', '303'])
            source('systemctl', 'start', UNIT)
        raise


if __name__ == '__main__':
    main()
