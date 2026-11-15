#!/usr/bin/env python3
"""One-off, bounded 2026-10-26 migration; run on metahumo through managed SSH.

Existing disks are retained. No source is retired until its replacement passes
the application probe. Credentials stay on the host and are never printed.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import urllib.request

BACKUP = Path('/var/lib/omc-consolidation/20261026')
TARGET = 308


def run(args, timeout=90, check=True, **kw):
    return subprocess.run(args, timeout=timeout, check=check, capture_output=True, **kw)


def ct(i, *args, **kw):
    return run(['pct', 'exec', str(i), '--', *args], **kw)


def root(i):
    pid = run(['lxc-info', '-n', str(i), '-pH']).stdout.decode().strip()
    p = Path('/proc') / pid / 'root'
    assert pid.isdigit() and p.is_dir()
    return p


def write(p, content, mode=0o644, uid=100000, gid=100000):
    p.parent.mkdir(parents=True, exist_ok=True)
    # Newly made parents belong to the container root, not unmapped host root.
    q = p.parent
    while str(q).startswith(str(root(TARGET))) and q.stat().st_uid == 0:
        os.chown(q, uid, gid)
        q = q.parent
    p.write_text(content)
    p.chmod(mode)
    os.chown(p, uid, gid)


def save_config(i):
    BACKUP.mkdir(mode=0o700, parents=True, exist_ok=True)
    p = BACKUP / f'{i}.conf'
    if not p.exists():
        shutil.copy2(f'/etc/pve/lxc/{i}.conf', p)
        p.chmod(0o600)


def user(name, home='/nonexistent', system=True):
    if ct(TARGET, 'id', name, check=False).returncode:
        args = ['useradd', '--user-group', '--no-create-home', '--home-dir', home,
                '--shell', '/usr/sbin/nologin' if system else '/bin/bash']
        if system:
            args.append('--system')
        ct(TARGET, *args, name)
    return (int(ct(TARGET, 'id', '-u', name).stdout),
            int(ct(TARGET, 'id', '-g', name).stdout))


def copy_paths(i, paths, mapping=None, excludes=(), verify=True):
    src, dst = root(i), root(TARGET)
    args = ['rsync', '-aH', '--numeric-ids', '--relative']
    if mapping:
        ou, og, nu, ng = mapping
        args += [f'--usermap={100000+ou}:{100000+nu}',
                 f'--groupmap={100000+og}:{100000+ng}']
    args += [f'--exclude={x}' for x in excludes]
    args += [str(src) + '/./' + p.lstrip('/') for p in paths]
    args += [str(dst) + '/']
    run(args, timeout=180)
    if not verify:
        return
    # Validate copied contents and metadata, including files that may be state.
    result = run(args[:1] + ['--dry-run', '--checksum', '--itemize-changes'] + args[1:], timeout=180)
    assert not result.stdout.strip(), f'Copy verification failed for CT{i}'


def addresses(ips):
    p = root(TARGET) / 'etc/systemd/system/runtime-addresses.service'
    body = '[Unit]\nDescription=Compatibility addresses for consolidated runtime services\nAfter=networking.service network-online.target\nRequires=networking.service\nWants=network-online.target\nBefore=lakatotree.service openobserve.service mcp-grafana.service graphspec-validator.service\n\n[Service]\nType=oneshot\nRemainAfterExit=yes\n'
    for ip in sorted(ips):
        body += f'ExecStart=/usr/sbin/ip address replace {ip}/24 dev eth0\n'
        body += f'ExecStart=/usr/bin/arping -U -c 2 -I eth0 {ip}\n'
    body += '\n[Install]\nWantedBy=multi-user.target\n'
    write(p, body)
    ct(TARGET, 'systemctl', 'daemon-reload')
    ct(TARGET, 'systemctl', 'enable', 'runtime-addresses.service')
    ct(TARGET, 'systemctl', 'restart', 'runtime-addresses.service')
    for ip in ips:
        run(['ip', 'neigh', 'flush', 'to', ip, 'dev', 'vmbr0'])


def probe(url, payload=None, headers=None):
    req = urllib.request.Request(url, data=None if payload is None else json.dumps(payload).encode(),
                                 headers=headers or {})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, r.read(1048576), dict(r.headers)


def firewall():
    p = Path('/etc/pve/firewall/308.fw')
    if p.exists() and not (BACKUP/'308.fw').exists():
        shutil.copy2(p, BACKUP/'308.fw')
    rules = ['[OPTIONS]', 'enable: 1', 'policy_in: ACCEPT', 'policy_out: ACCEPT', '', '[RULES]']
    for src in ['192.168.0.2', '192.168.0.81', '192.168.0.32']:
        rules.append(f'IN ACCEPT -source {src}/32 -dest 192.168.0.31/32 -p tcp -dport 18087')
    rules += ['IN DROP -dest 192.168.0.31/32',
              'IN ACCEPT -source 192.168.0.81/32 -dest 192.168.0.35/32 -p tcp -dport 22',
              'IN DROP -dest 192.168.0.35/32']
    p.write_text('\n'.join(rules)+'\n')


SPECS = {
    305: ('golink-keyring', '192.168.0.35',
          ['/home/golink', '/usr/local/bin/golink', '/usr/local/libexec/golink-bin',
           '/usr/local/libexec/golink-keyring-session', '/etc/systemd/system/golink-keyring.service'], None),
    306: ('graphspec-validator', '192.168.0.31',
          ['/opt/graphspec-validator', '/var/lib/graphspec-validator', '/etc/systemd/system/graphspec-validator.service'],
          'http://192.168.0.31:18087/healthz'),
    304: ('mcp-grafana', '192.168.0.29',
          ['/usr/local/bin/mcp-grafana', '/usr/local/bin/mcp-grafana-stdio',
           '/usr/local/bin/mcp-grafana-stdio-run', '/etc/mcp-grafana', '/etc/systemd/system/mcp-grafana.service'],
          'http://192.168.0.29:9090/metrics'),
    302: ('openobserve', '192.168.0.27',
          ['/opt/openobserve', '/etc/systemd/system/openobserve.service'],
          'http://192.168.0.27:5081/healthz'),
}


def keyring_probe(i):
    value = ct(i, 'runuser', '-u', 'golink', '--', 'busctl',
               '--address=unix:path=/run/golink-keyring/bus', 'get-property',
               'org.freedesktop.secrets', '/org/freedesktop/secrets/collection/login',
               'org.freedesktop.Secret.Collection', 'Locked').stdout.strip()
    assert value == b'b false', 'Credential store is locked'
    return 200, b'unlocked', {}


def migrate_small(i):
    unit, ip, paths, url = SPECS[i]
    save_config(i)
    save_config(TARGET)
    state_file = BACKUP/'state.json'
    state = json.loads(state_file.read_text()) if state_file.exists() else {'migrated': [], 'ips': []}
    assert i not in state['migrated'], 'Already migrated'
    before = keyring_probe(i) if i == 305 else probe(url)
    assert before[0] == 200
    mapping = None
    if i in (304, 306):
        nu, ng = user(unit, '/var/lib/graphspec-validator' if i == 306 else '/nonexistent')
        ou, og = int(ct(i, 'id', '-u', unit).stdout), int(ct(i, 'id', '-g', unit).stdout)
        mapping = ou, og, nu, ng
    if i == 305:
        nu, ng = user('golink', '/home/golink', system=False)
        mapping = 1000, 1000, nu, ng
    copy_paths(i, paths, mapping, verify=False)
    ct(i, 'systemctl', 'stop', unit)
    old_stopped = False
    try:
        copy_paths(i, paths, mapping)
        dst = root(TARGET)
        p = dst/f'etc/systemd/system/{unit}.service'
        content = p.read_text()
        if i == 304:
            content = content.replace('127.0.0.1:8000', '127.0.0.1:18080').replace('localhost:8000', 'localhost:18080')
            content = content.replace('0.0.0.0:9090', '192.168.0.29:9090')
        content = content.replace('After=network.target', 'After=network-online.target runtime-addresses.service')
        content = content.replace('After=network-online.target\n', 'After=network-online.target runtime-addresses.service\n')
        content = content.replace('[Service]', 'Requires=runtime-addresses.service\nStartLimitIntervalSec=300\nStartLimitBurst=3\n\n[Service]', 1)
        if i == 302:
            content = content.replace('Restart=always', 'Restart=on-failure')
            content = content.replace('[Service]', '[Service]\nMemoryMax=2G\nTasksMax=256\n', 1)
        if i == 305:
            content = content.replace('[Service]', '[Service]\nMemoryMax=128M\nTasksMax=64\n', 1)
            wrapper = dst/'usr/local/bin/golink'
            write(wrapper, wrapper.read_text().replace('" -ne 1000 ]', f'" -ne {nu} ]'), mode=0o755)
            cred_dir = dst/'etc/credstore.encrypted'
            cred_dir.mkdir(mode=0o700, exist_ok=True)
            os.chown(cred_dir, 100000, 100000)
            clear = ct(i, 'systemd-creds', 'decrypt', '--name=keyring-password',
                       '/etc/credstore.encrypted/golink-keyring-password', '-').stdout
            ct(TARGET, 'systemd-creds', 'encrypt', '--name=keyring-password', '--with-key=host',
               '-', '/etc/credstore.encrypted/golink-keyring-password', input=clear)
            del clear
            write(dst/'etc/ssh/sshd_config.d/90-golink-address.conf',
                  'Match LocalAddress 192.168.0.35\n    AllowUsers golink\n    PermitRootLogin no\n'
                  '    PasswordAuthentication no\n    KbdInteractiveAuthentication no\n'
                  '    X11Forwarding no\n    AllowAgentForwarding no\n    AllowTcpForwarding local\n'
                  '    PermitTunnel no\nMatch all\n')
            ct(TARGET, 'install', '-d', '-m', '0755', '/run/sshd')
            ct(TARGET, 'sshd', '-t')
            ct(TARGET, 'systemctl', 'reload-or-restart', 'ssh')
        write(p, content)
        firewall()
        run(['pct', 'shutdown', str(i), '--timeout', '30'], timeout=40)
        old_stopped = True
        addresses(state['ips'] + [ip])
        ct(TARGET, 'systemctl', 'daemon-reload')
        ct(TARGET, 'systemctl', 'start', unit)
        # systemd starts Type=simple before its listener is ready.
        ct(TARGET, 'sh', '-c', 'sleep 2')
        after = keyring_probe(TARGET) if i == 305 else probe(url)
        assert after[0] == 200
        if i == 306:
            assert json.loads(after[1]) == json.loads(before[1]), 'Validator profile changed'
        ct(TARGET, 'systemctl', 'enable', unit)
        run(['pct', 'set', str(i), '--onboot', '0', '--tags', 'rollback-only;merged-308'])
        state['migrated'].append(i)
        state['ips'].append(ip)
        state_file.write_text(json.dumps(state, indent=2)+'\n')
        print(json.dumps({'migrated': i, 'target': TARGET, 'unit': unit, 'health': after[0], 'source_disk': 'retained'}))
    except BaseException:
        ct(TARGET, 'systemctl', 'stop', unit, check=False)
        ct(TARGET, 'ip', 'address', 'del', ip+'/24', 'dev', 'eth0', check=False)
        if state['ips']:
            addresses(state['ips'])
        else:
            ct(TARGET, 'systemctl', 'disable', 'runtime-addresses.service', check=False)
        if old_stopped:
            run(['pct', 'start', str(i)], timeout=60)
            run(['ip', 'neigh', 'flush', 'to', ip, 'dev', 'vmbr0'])
        ct(i, 'systemctl', 'start', unit)
        raise


def prepare_laka():
    save_config(TARGET)
    save_config(301)
    run(['pct', 'set', '308', '--memory', '8192', '--dev0', '/dev/net/tun',
         '--mp1', '/mnt/pve/dgx-backup/lakatotree-data,mp=/data,backup=0'])
    run(['pct', 'reboot', '308', '--timeout', '45'], timeout=70)
    ct(308, 'systemctl', 'start', 'runtime-addresses', 'mhb-ts', 'ttest-chain', 'ttest-arena',
       'mcp-grafana', 'graphspec-validator', 'openobserve', 'golink-keyring')
    assert ct(308, 'test', '-c', '/dev/net/tun').returncode == 0
    assert ct(308, 'test', '-d', '/data/runtime-archive').returncode == 0
    print('runtime-01 rebooted with existing NAS mount and tun; services started')


def migrate_laka():
    i, unit, ip = 301, 'lakatotree', '192.168.0.26'
    state_file = BACKUP/'state.json'
    state = json.loads(state_file.read_text())
    assert i not in state['migrated']
    assert probe('http://192.168.0.26:55170/healthz')[0] == 200
    src = root(i)
    paths = ['/opt/lakatotree', '/opt/lakatotree-ops', '/opt/lakatotree-verifiers',
             '/root/.config/lakatotree', '/root/lakatotree-ceremony', '/etc/lakatotree',
             '/usr/local/share/ca-certificates/metahumotonic-pg-ca.crt',
             '/usr/bin/tailscale', '/usr/sbin/tailscaled',
             '/usr/lib/systemd/system/tailscaled.service', '/etc/default/tailscaled']
    paths += ['/'+str(p.relative_to(src)) for p in (src/'etc/systemd/system').glob('lakatotree*') if p.is_file()]
    paths += ['/'+str(p.relative_to(src)) for p in (src/'usr/local/sbin').glob('lakatotree*') if p.is_file()]
    runtime_root = src/'opt/lakatotree/.runtime'
    current = Path(os.readlink(runtime_root/'research-current')).name
    assert (runtime_root/current).is_dir()
    # Keep the selected release, evidence, HSWM and operational files online.
    # Superseded release trees remain on the intact CT301 disk and existing NAS
    # archive; they are not duplicated into the active service filesystem.
    archived = [p.name for p in runtime_root.glob('research-*')
                if not p.is_symlink() and p.name != current and p.is_dir()]
    excludes = ['/opt/lakatotree/.runtime/'+name for name in archived]
    copy_paths(i, paths, excludes=excludes, verify=False)
    hosts = root(TARGET)/'etc/hosts'
    host_entry = '192.168.0.24 hs.metahumotonic.com'
    assert host_entry in (src/'etc/hosts').read_text().splitlines()
    if not (BACKUP/'308.hosts').exists():
        shutil.copy2(hosts, BACKUP/'308.hosts')
    lines = [line for line in hosts.read_text().splitlines() if 'hs.metahumotonic.com' not in line.split('#')[0].split()]
    write(hosts, '\n'.join(lines+[host_entry])+'\n')
    ct(TARGET, 'update-ca-certificates')
    ct(TARGET, 'curl', '-fsS', '--connect-timeout', '5', '--max-time', '10',
       'https://hs.metahumotonic.com:8443/health')
    timers = ['lakatotree-contract-refresh.timer', 'lakatotree-rearm.timer', 'lakatotree-watchdog.timer']
    ct(i, 'systemctl', 'stop', *timers)
    ct(i, 'systemctl', 'stop', 'lakatotree-contract-refresh', 'lakatotree-rearm',
       'lakatotree-watchdog', unit, 'tailscaled')
    stopped = False
    try:
        copy_paths(i, paths+['/var/lib/tailscale'], excludes=excludes)
        dst = root(TARGET)
        p = dst/'etc/systemd/system/lakatotree.service'
        body = p.read_text().replace('After=network-online.target',
                                    'After=network-online.target runtime-addresses.service\nRequires=runtime-addresses.service')
        body = body.replace('[Service]', 'StartLimitIntervalSec=300\nStartLimitBurst=3\n\n[Service]\nMemoryMax=3G\nMemorySwapMax=256M\nTasksMax=256\n',1)
        write(p,body)
        run(['pct', 'shutdown', '301', '--timeout', '30'], timeout=40)
        stopped = True
        addresses(state['ips']+[ip])
        ct(TARGET, 'systemctl', 'daemon-reload')
        ct(TARGET, 'systemctl', 'start', unit, 'tailscaled')
        ct(TARGET, 'tailscale', 'wait', '--timeout=60s', timeout=70)
        run(['curl', '-fsS', '--retry', '6', '--retry-connrefused', '--retry-delay', '2',
             '--retry-max-time', '30', '--max-time', '5', 'http://192.168.0.26:55170/healthz'], timeout=40)
        assert probe('http://192.168.0.26:55170/healthz')[0] == 200
        ts = json.loads(ct(TARGET, 'tailscale', 'status', '--json').stdout)
        assert ts['BackendState']=='Running' and '100.64.0.12' in ts['TailscaleIPs'], {
            'state':ts.get('BackendState'),'ips':ts.get('TailscaleIPs'),'health':ts.get('Health')}
        ct(TARGET, 'systemctl', 'enable', unit, 'tailscaled', *timers)
        ct(TARGET, 'systemctl', 'start', *timers)
        run(['pct', 'set', '301', '--onboot', '0', '--tags', 'rollback-only;merged-308'])
        state['migrated'].append(i)
        state['ips'].append(ip)
        state_file.write_text(json.dumps(state,indent=2)+'\n')
        print(json.dumps({'migrated':301,'target':308,'health':200,'tailscale_ip':'100.64.0.12',
                          'runtime':current,'checksum_verified':True,'archived_release_count':len(archived),
                          'source_disk':'retained with all historical releases'}))
    except BaseException:
        ct(TARGET, 'systemctl', 'stop', unit, 'tailscaled', *timers, check=False)
        ct(TARGET, 'ip', 'address', 'del', ip+'/24', 'dev', 'eth0', check=False)
        addresses(state['ips'])
        if stopped:
            run(['pct', 'start', '301'],timeout=60)
            run(['ip','neigh','flush','to',ip,'dev','vmbr0'])
        ct(i, 'systemctl', 'start', unit, 'tailscaled', *timers)
        raise


if __name__ == '__main__':
    if sys.argv[1]=='prepare-laka':
        prepare_laka()
    elif sys.argv[1]=='301':
        migrate_laka()
    else:
        migrate_small(int(sys.argv[1]))
