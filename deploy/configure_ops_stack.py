#!/usr/bin/env python3
"""Configure the local OMC monitoring gateway and optionally start user services.

Only loopback listeners are created. Clusters, GPU workers and model routing
require explicit owner registrations; the default HAProxy backend serves OMC
health/metrics. Re-running preserves the AI routing/memory policy file.
"""
import argparse
import json
import os
from pathlib import Path
import secrets
import shlex
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ops import controller_ready, native_command, read, require, write

MARKER = '# Managed by orbital_motion_cloud/deploy/configure_ops_stack.py\n'


def managed(path, content, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    require(not path.exists() or path.read_text().startswith(MARKER), f'Unowned file: {path}')
    path.write_text(MARKER+content); path.chmod(mode)


def systemd_word(value):
    # systemd command-line quoting is not shell quoting.
    return '"'+str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%').replace('$', '$$')+'"'


def configure_work_controller(start=False, configuration=None):
    """Renew bounded observations, retaining workflow and actuator budgets."""
    configuration = (configuration or ROOT/'.local/ops/config.json').resolve()
    local = configuration.parent
    policy = read(configuration)
    memory_work = policy.get('memory_work',{}).get('enabled') is True
    require(memory_work or policy.get('pool_recoveries'), 'Register memory work or physical pool recovery')
    require(controller_ready(policy)['status']=='CONFIGURED','Operations controller is not ready')
    require(configuration != local/'controller.json','Controller state must be separate from its configuration')
    units=Path.home()/'.config/systemd/user'
    condition=[sys.executable,str(ROOT/'cli.py'),'ops',*(['memory','work-ready'] if memory_work else ['controller-ready']),
               '--config',str(configuration)]
    command=[sys.executable,str(ROOT/'cli.py'),'ops','loop','--config',str(configuration),
             '--state',str(local/'controller.json'),'--steps','120','--interval','30','--apply']
    text='[Unit]\nDescription=OMC bounded operations and registered resource recovery\nStartLimitIntervalSec=300\nStartLimitBurst=3\n\n[Service]\nType=exec\n'
    text+='WorkingDirectory='+str(ROOT)+'\nExecCondition='+' '.join(systemd_word(x) for x in condition)+'\n'
    text+='ExecStart='+' '.join(systemd_word(x) for x in command)+'\n'
    text+='CPUQuota=25%\nMemoryMax=128M\nMemorySwapMax=0\nTasksMax=96\nRestart=no\nTimeoutStopSec=20\nRuntimeMaxSec=3600\nNoNewPrivileges=yes\nUMask=0077\nStandardOutput=journal\nStandardError=journal\nLogRateLimitIntervalSec=30s\nLogRateLimitBurst=100\n'
    managed(units/'omc-ops-controller.service',text)
    managed(units/'omc-ops-controller.timer','[Unit]\nDescription=OMC renew bounded observation rounds\n\n[Timer]\nOnStartupSec=30s\nOnUnitInactiveSec=30s\nAccuracySec=1s\nUnit=omc-ops-controller.service\n\n[Install]\nWantedBy=timers.target\n')
    subprocess.run(['systemctl','--user','daemon-reload'],check=True,timeout=15)
    if start:
        subprocess.run(['systemctl','--user','enable','--now','omc-ops-controller.timer'],check=True,timeout=15)
        subprocess.run(['systemctl','--user','start','omc-ops-controller.service'],check=True,timeout=20)
    return {'status':'CONFIGURED','controller_round_seconds':3600,'state_preserved':True,
            'native_limits_unchanged':True,'started':start}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--install-state', default=str(ROOT/'.local/ops/install.json'))
    p.add_argument('--data-dir', help='Previously admitted local POSIX data directory (never NFS)')
    p.add_argument('--volatile-data', action='store_true', help='Use bounded tmpfs data; history is lost on logout/reboot')
    p.add_argument('--vllm-target', action='append', help='Existing registered loopback API tunnel, e.g. 127.0.0.1:18800')
    p.add_argument('--start', action='store_true', help='Start available components for this user')
    p.add_argument('--controller-only',action='store_true',help='Configure the registered resource supervisor and its bounded-round timer')
    p.add_argument('--controller-config', type=Path, help='Existing ops policy for --controller-only')
    p.add_argument('--service-mode', choices=('bounded', 'persistent'),
                   help='Persist passive services at login; controller stays bounded. Omitted: preserve current mode.')
    args = p.parse_args(argv)
    require(args.controller_only or args.controller_config is None, '--controller-config requires --controller-only')
    if args.controller_only:
        print(json.dumps(configure_work_controller(args.start, args.controller_config)),flush=True);return 0
    installation = read(args.install_state)
    local = ROOT/'.local/ops'; local.mkdir(parents=True, exist_ok=True)
    local.chmod(0o700)
    # TSDB and SQLite require local POSIX storage; release archives stay on bulk.
    stack_path = local/'stack.json'
    previous = read(stack_path) if stack_path.exists() else {}
    service_mode = args.service_mode or previous.get('service_mode', 'bounded')
    volatile = args.volatile_data or previous.get('volatile_data', False)
    location = args.data_dir or previous.get('data')
    if args.volatile_data and not args.data_dir:
        runtime = os.environ.get('XDG_RUNTIME_DIR')
        require(runtime and Path(runtime).stat().st_uid == os.getuid(), 'Owned XDG_RUNTIME_DIR required')
        location = str(Path(runtime)/'omc-ops-data')
    if not location:
        artifact = os.environ.get('STORAGE_ARTIFACT_DIR')
        require(artifact, 'Initial configuration must run through proxmox-scratch --tier ssd')
        location = str(Path(artifact)/'runtime')
    data = Path(location).resolve(); data.mkdir(parents=True, exist_ok=True)
    filesystem = subprocess.run(['stat', '-f', '-c', '%T', str(data)], check=True, capture_output=True, text=True).stdout.strip()
    require(filesystem in ('ext2/ext3', 'xfs', 'btrfs', 'zfs', 'overlayfs') or (volatile and filesystem == 'tmpfs'),
            'TSDB requires local POSIX storage; NFS is unsupported')
    targets = args.vllm_target if args.vllm_target is not None else previous.get('vllm_targets', [])
    require(len(targets) <= 8 and all(re.fullmatch(r'127\.0\.0\.1:\d{4,5}', target) and 1024 <= int(target.split(':')[1]) <= 65535 for target in targets),
            'At most eight registered unprivileged loopback vLLM targets')
    units = Path.home()/'.config/systemd/user'; services = []; passive_services = []
    def unit(name, command, memory, env=None, runtime='24h', data_path=None, condition=None):
        filename = f'omc-ops-{name}.service'
        passive = name != 'controller'
        persistent = service_mode == 'persistent' and passive
        if passive:
            passive_services.append(filename)
        content = '[Unit]\nDescription=OMC operations '+name+'\nStartLimitIntervalSec=300\nStartLimitBurst=3\n\n[Service]\nType=simple\n'
        if condition:
            content += 'ExecCondition='+' '.join(systemd_word(s) for s in condition)+'\n'
        if data_path is not None:
            # Volatile database directories disappear when the user runtime is recreated.
            content += 'ExecStartPre=/usr/bin/mkdir -p '+systemd_word(data_path)+'\n'
        content += 'WorkingDirectory='+str(ROOT).replace('%', '%%')+'\nExecStart='+' '.join(systemd_word(s) for s in command)+'\n'
        for key, value in (env or {}).items():
            content += 'Environment='+systemd_word(key+'='+value)+'\n'
        restart = 'on-failure' if persistent else 'no'
        lifetime = 'infinity' if persistent else runtime
        content += f'CPUQuota=25%\nMemoryMax={memory}\nTasksMax=96\nRestart={restart}\nRestartSec=10s\nTimeoutStopSec=20\nRuntimeMaxSec={lifetime}\nNoNewPrivileges=yes\nUMask=0077\nStandardOutput=journal\nStandardError=journal\nLogRateLimitIntervalSec=30s\nLogRateLimitBurst=100\n'
        if passive:
            content += '\n[Install]\nWantedBy=default.target\n'
        managed(units/filename, content); services.append(filename)
    def binary(tool, argv, executable=None):
        command, env = native_command(tool, argv, args.install_state, executable)
        return command, {'LD_LIBRARY_PATH': env['LD_LIBRARY_PATH']} if installation['tools'][tool].get('library_path') else {}
    unit('metrics', [sys.executable, str(ROOT/'cli.py'), 'ops', 'serve-metrics'], '128M')
    command, env = binary('node-exporter', ['--web.listen-address=127.0.0.1:19100', '--collector.disable-defaults',
        '--collector.cpu', '--collector.meminfo', '--collector.loadavg', '--collector.pressure', '--collector.stat', '--collector.netdev'])
    unit('node', command, '128M', env)
    blackbox = local/'blackbox.yml'
    managed(blackbox, 'modules:\n  http_2xx:\n    prober: http\n    timeout: 5s\n    http:\n      preferred_ip_protocol: ip4\n')
    command, env = binary('blackbox-exporter', ['--web.listen-address=127.0.0.1:19115', '--config.file='+str(blackbox)])
    unit('blackbox', command, '128M', env)
    promconfig = local/'prometheus.yml'
    promtext = '''global:
  scrape_interval: 30s
  scrape_timeout: 10s
  sample_limit: 5000
  body_size_limit: 2MB
scrape_configs:
  - job_name: node
    static_configs:
      - targets: ['127.0.0.1:19100']
  - job_name: omc
    static_configs:
      - targets: ['127.0.0.1:19108']
  - job_name: blackbox
    static_configs:
      - targets: ['127.0.0.1:19115']
  - job_name: gateway-health
    metrics_path: /probe
    params:
      module: [http_2xx]
    static_configs:
      - targets: ['http://127.0.0.1:18080/health']
    relabel_configs:
      - source_labels: [__address__]
        target_label: __param_target
      - source_labels: [__param_target]
        target_label: instance
      - target_label: __address__
        replacement: '127.0.0.1:19115'
'''
    if targets:
        promtext += '  - job_name: vllm\n    static_configs:\n      - targets: '+json.dumps(targets)+'\n'
    managed(promconfig, promtext)
    promdata = data/'prometheus'; promdata.mkdir(exist_ok=True)
    command, env = binary('prometheus', ['--config.file='+str(promconfig), '--web.listen-address=127.0.0.1:19090',
        '--storage.tsdb.path='+str(promdata), '--storage.tsdb.retention.time=24h', '--storage.tsdb.retention.size=256MB',
        '--storage.tsdb.wal-segment-size=32MB', '--query.max-concurrency=4', '--query.timeout=15s'])
    unit('prometheus', command, '768M' if volatile else '384M', env, data_path=promdata)
    sock = local/'haproxy.sock'; require(len(str(sock).encode()) < 104, 'HAProxy socket path too long')
    hapconfig = local/'haproxy.cfg'
    managed(hapconfig, f'''global
    maxconn 128
    nbthread 1
    stats socket {sock} mode 600 level admin
defaults
    mode http
    timeout connect 3s
    timeout client 30s
    timeout server 30s
frontend gateway
    bind 127.0.0.1:18080
    default_backend omc_health
backend omc_health
    option httpchk GET /health
    server local 127.0.0.1:19108 check weight 100
''')
    command, env = binary('haproxy', ['-db', '-f', str(hapconfig)])
    unit('haproxy', command, '128M', env)
    health = {'prometheus': 'http://127.0.0.1:19090/-/ready', 'node': 'http://127.0.0.1:19100/',
              'omc': 'http://127.0.0.1:19108/health', 'blackbox': 'http://127.0.0.1:19115/-/healthy',
              'haproxy': 'http://127.0.0.1:18080/health'}
    for target in targets: health['vllm-'+target.split(':')[1]] = 'http://'+target+'/health'
    if installation['tools'].get('grafana', {}).get('status') == 'BINARIES_READY':
        grafbin = Path(installation['tools']['grafana']['executables']['grafana'])
        # Debian package layout is root/usr/share/grafana/bin/grafana.
        grafhome = next(parent for parent in grafbin.parents if (parent/'conf/defaults.ini').is_file())
        grafdata = data/'grafana'; grafdata.mkdir(exist_ok=True)
        provisioning = local/'provisioning'
        for folder in ('datasources', 'dashboards', 'plugins', 'alerting'):
            (provisioning/folder).mkdir(parents=True, exist_ok=True)
        managed(provisioning/'datasources/prometheus.yml', 'apiVersion: 1\ndatasources:\n  - name: OMC Prometheus\n    uid: omc-prometheus\n    type: prometheus\n    access: proxy\n    url: http://127.0.0.1:19090\n    isDefault: true\n    editable: false\n')
        disabled_plugins = sorted({json.loads(path.read_text())['id'] for path in (grafhome/'data/plugins-bundled').glob('*/plugin.json')} - {'prometheus'})
        credential = local/'grafana-admin.password'
        if not credential.exists():
            fd = os.open(credential, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream: stream.write(secrets.token_urlsafe(32)+'\n')
        grafconfig = local/'grafana.ini'
        managed(grafconfig, f'''[paths]
data = {grafdata}
logs = {grafdata}/log
plugins = {grafdata}/plugins
provisioning = {provisioning}
[server]
http_addr = 127.0.0.1
http_port = 13000
[security]
admin_user = admin
admin_password = $__file{{{credential}}}
[analytics]
reporting_enabled = false
check_for_updates = false
check_for_plugin_updates = false
[plugins]
preinstall_disabled = true
disable_plugins = {','.join(disabled_plugins)}
[log]
mode = console
level = warn
''')
        command, env = binary('grafana', ['server', '--homepath', str(grafhome), '--config', str(grafconfig)])
        env.update(GOMAXPROCS='2', GOMEMLIMIT='320MiB')
        unit('grafana', command, '512M', env, data_path=grafdata); health['grafana'] = 'http://127.0.0.1:13000/api/health'
    configuration = local/'config.json'
    if not configuration.exists():
        write(configuration, {'schema': 'omc-ops-config/1', 'host_uid': 'host:dev-01', 'prometheus': 'http://127.0.0.1:19090',
            'health': health, 'routing': {'enabled': False, 'socket': str(sock), 'backend': 'omc_health',
            'model_revision': 'omc-health-v1', 'servers': [], 'ttl_seconds': 60, 'max_weight_delta': 10, 'cooldown_seconds': 30},
            'memory_targets': {}})
    policy = read(configuration)
    readiness = controller_ready(policy)
    # Monitor configured dependencies through the existing passive Prometheus /
    # blackbox stack, independently of the optional model-weight controller.
    health_targets = policy.get('health', {})
    require(isinstance(health_targets, dict) and 0 < len(health_targets) <= 24, 'Health endpoint bound')
    from urllib.parse import urlsplit
    for target in health_targets.values():
        parsed = urlsplit(target)
        require(parsed.scheme in ('http', 'https') and parsed.hostname and not parsed.username
                and not parsed.password, 'HTTP health URL without credentials required')
    promtext = promtext.replace("- targets: ['http://127.0.0.1:18080/health']",
                                '- targets: '+json.dumps(list(health_targets.values())))
    managed(promconfig, promtext)
    unit('controller', [sys.executable, '-u', str(ROOT/'cli.py'), 'ops', 'loop', '--config', str(configuration),
         '--state', str(local/'controller.json'), '--steps', '120', '--interval', '30', '--apply'], '128M', runtime='1h',
         condition=[sys.executable, str(ROOT/'cli.py'), 'ops', 'controller-ready', '--config', str(configuration)])
    launcher = Path.home()/'.local/bin/omc'
    content = '#!/bin/sh\n'+MARKER+'exec '+shlex.quote(sys.executable)+' '+shlex.quote(str(ROOT/'cli.py'))+' "$@"\n'
    require(not launcher.exists() or MARKER in launcher.read_text(), 'Existing omc command belongs to another installer')
    launcher.parent.mkdir(parents=True, exist_ok=True); launcher.write_text(content); launcher.chmod(0o755)
    for tool, argv, executable in (
            ('prometheus', ['check', 'config', str(promconfig)], 'promtool'),
            ('haproxy', ['-c', '-f', str(hapconfig)], None),
            ('blackbox-exporter', ['--config.file='+str(blackbox), '--config.check'], None)):
        command, env = native_command(tool, argv, args.install_state, executable)
        subprocess.run(command, env=env, check=True, timeout=30)
    subprocess.run(['systemd-analyze', '--user', 'verify', *[str(units/name) for name in services]], check=True, timeout=30)
    write(local/'stack.json', {'schema': 'omc-ops-stack/1', 'services': services, 'data': str(data),
                              'config': str(configuration), 'service_mode': service_mode,
                              'runtime_hours': None if service_mode == 'persistent' else 24,
                              'enabled_at_login': service_mode == 'persistent',
                              'controller_runtime_hours': 1, 'controller_enabled_at_login': False,
                              'controller_readiness': readiness,
                              'volatile_data': volatile, 'vllm_targets': targets})
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True, timeout=30)
    subprocess.run(['systemctl', '--user', 'enable' if service_mode == 'persistent' else 'disable', *passive_services], check=True, timeout=30)
    if args.start:
        # ExecCondition handles disabled routing, including an old failed unit.
        # Keep its historical failure receipt; do not erase or retry routing intents.
        subprocess.run(['systemctl', '--user', 'start', *services], check=True, timeout=60)
    print(json.dumps({'services': services, 'started': args.start, 'config': str(configuration), 'data': str(data)}))


if __name__ == '__main__':
    main()
