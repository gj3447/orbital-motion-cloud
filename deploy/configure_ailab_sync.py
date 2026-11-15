#!/usr/bin/env python3
"""Install a private user timer for admitted, bounded AILAB collection."""
import argparse
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def quote(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%') + '"'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--start', action='store_true')
    args = parser.parse_args()
    units = Path.home() / '.config/systemd/user'
    units.mkdir(parents=True, exist_ok=True)
    runner = shutil.which('proxmox-scratch')
    if not runner:
        raise SystemExit('Managed runner is required')
    command = [sys.executable, str(ROOT / 'deploy/run_ailab_sync.py'), '--runner', runner]
    condition = [sys.executable, str(ROOT / 'deploy/run_ailab_sync.py'), '--ready']
    native_path = str(Path.home() / '.local/bin') + ':/usr/local/bin:/usr/bin:/bin'
    service = '\n'.join([
        '[Unit]', 'Description=OMC private AILAB acquisition through DellTower',
        'After=network-online.target', '[Service]', 'Type=oneshot',
        'WorkingDirectory=' + str(ROOT).replace('%', '%%'), 'Environment=' + quote('PATH=' + native_path),
        'ExecCondition=' + ' '.join(map(quote, condition)), 'ExecStart=' + ' '.join(map(quote, command)),
        'TimeoutStartSec=11100', 'TimeoutStopSec=45', 'UMask=0077',
        'MemoryMax=3G', 'MemorySwapMax=0', 'CPUQuota=100%', 'TasksMax=96',
        'Nice=10', 'Restart=no', ''
    ])
    timer = '\n'.join(['[Unit]', 'Description=Continue AILAB acquisition; refresh completed collections every six hours', '[Timer]',
                       'OnBootSec=10min', 'OnUnitInactiveSec=15min', 'RandomizedDelaySec=1min',
                       'Unit=omc-ailab-import.service', '[Install]', 'WantedBy=timers.target', ''])
    for name, content in [('omc-ailab-import.service', service), ('omc-ailab-import.timer', timer)]:
        path = units / name
        if path.exists() and path.read_text() != content:
            backup = path.with_suffix(path.suffix + '.previous')
            if not backup.exists():
                backup.write_text(path.read_text())
        path.write_text(content)
    subprocess.run(['systemd-analyze', '--user', 'verify', str(units / 'omc-ailab-import.service'), str(units / 'omc-ailab-import.timer')], check=True)
    subprocess.run(['systemctl', '--user', 'daemon-reload'], check=True)
    subprocess.run(['systemctl', '--user', 'enable', '--now', 'omc-ailab-import.timer'], check=True)
    if args.start:
        subprocess.run(['systemctl', '--user', 'start', '--no-block', 'omc-ailab-import.service'], check=True)


if __name__ == '__main__':
    main()
