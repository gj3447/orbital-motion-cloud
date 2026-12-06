"""Renew the enrolled evaluation VM's interpreter from the signed Ubuntu security suite."""
import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts import cluster_owner, program_launch as launch

NODE = 'inspect-eval-01'
HERE = Path(__file__).resolve().parent
HASH = re.compile(r'[0-9a-f]{64}')

# Invoked only after unprivileged verification of the distro payload. Locks are the
# native owner's admission and stage locks. Both sides retain their exact old bytes.
UPDATE = """
import fcntl, hashlib, json, os, pathlib, stat, sys, tempfile
r = json.load(sys.stdin)
def check(value, message):
    if not value: raise ValueError(message)
def sha(raw): return hashlib.sha256(raw).hexdigest()
def publish(target, raw, mode):
    fd, tmp = tempfile.mkstemp(dir=target.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            os.fchmod(out.fileno(), mode)
            out.write(raw); out.flush(); os.fsync(out.fileno())
        os.replace(tmp, target)
        directory = os.open(target.parent, os.O_DIRECTORY)
        try: os.fsync(directory)
        finally: os.close(directory)
    finally:
        pathlib.Path(tmp).unlink(missing_ok=True)
root = pathlib.Path('/var/lib/omc-hoh-worker')
path = root/'owner.json'
check(path.resolve() == path and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022, 'Policy ownership changed')
with (root/'owner.lock').open('a') as owner, (root/'stage.lock').open('a') as stage:
    for lock in (owner, stage): fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    before = path.read_bytes()
    backup = root/('owner.before-interpreter-' + r['old_policy'] + '.json')
    original = before if sha(before) == r['old_policy'] else backup.read_bytes()
    check(sha(original) == r['old_policy'], 'Original owner binding unavailable')
    policy = json.loads(original)
    check(policy['enabled'] is True and policy['host_uid'] == 'host:inspect-eval-01'
          and policy['root'] == str(root) and policy['python'] == '/usr/bin/python3'
          and policy['python_sha256'] == r['old_python'], 'Owner identity or interpreter binding changed')
    check(sha(pathlib.Path('/proc/self/exe').read_bytes()) == r['python'] == sha(pathlib.Path(policy['python']).read_bytes()),
          'Interpreter changed after package verification')
    check(sha(pathlib.Path(policy['runner']).read_bytes()) == r['runner'] and
          sha(pathlib.Path(policy['worker']).read_bytes()) == policy['worker_sha256'], 'Runner or worker changed')
    new = dict(policy, python_sha256=r['python'])
    payload = json.dumps(new, sort_keys=True).encode() if r['old_python'] != r['python'] else original
    check(before in (original, payload), 'Competing policy update')
    if before != payload:
        for run in (root/'runs').glob('*/run.json'):
            check(json.loads(run.read_bytes())['status'] in ('SUCCEEDED','FAILED','CANCELLED'), 'Owner has unsettled runs')
        if r['apply']:
            if backup.exists(): check(backup.read_bytes() == original, 'Backup differs')
            else: publish(backup, original, 0o600)
            publish(path, payload, stat.S_IMODE(path.stat().st_mode))
    print(sha(payload))
"""


def attest(node):
    launch.require(node['uid'] == 'host:inspect-eval-01' and node['authority'] == 'Dimension Walker'
                   and node['ssh'] == [NODE] and node.get('sudo') is True and node['adapter'] == 'cluster-job'
                   and node['config'] == '/var/lib/omc-hoh-worker/owner.json' and node['python'] == '/usr/bin/python3',
                   'Expected enrolled personal evaluation owner')
    result = subprocess.run(launch.remote(node, ['/bin/sh', '-s']), input=(HERE/'verify_eval_python.sh').read_bytes(),
                            capture_output=True, timeout=90, check=True)
    version, package, executable = result.stdout.decode().split()
    launch.require(re.fullmatch(r'[0-9A-Za-z.+:~\-]{1,100}', version) and HASH.fullmatch(package)
                   and HASH.fullmatch(executable), 'Unexpected attestation')
    return {'version': version, 'package_sha256': package, 'python_sha256': executable}


def rebind(catalog, original, executable, policy):
    import copy
    result = copy.deepcopy(catalog)
    node = result['nodes'][NODE]
    launch.require(node == original, 'Competing catalog update')
    for program in result['programs'].values():
        profile = program.get('profiles', {}).get(NODE)
        if profile and profile['argv'][0] == original['python']:
            launch.require(profile['executable_sha256'] == original['python_sha256'], 'Profile has independent interpreter pin')
            profile['executable_sha256'] = executable
    node.update(python_sha256=executable, policy_sha256=policy)
    return launch.validate(result)


def renew(path, apply):
    path = Path(path)
    observed = launch.validate(launch.load(path))['nodes'][NODE]
    proof = attest(observed)
    executable = proof['python_sha256']
    floor = path.parent/'eval-interpreter-release.json'
    minimum = '3.12.3-1ubuntu0.18'
    if floor.exists():
        prior = launch.load(floor)
        launch.require(prior['node'] == NODE and isinstance(prior['version'],str), 'Invalid release history')
        minimum = prior['version']
    launch.require(subprocess.run(['dpkg','--compare-versions',proof['version'],'ge',minimum]).returncode == 0,
                   'Signed interpreter version is older than its accepted version')
    if observed['python_sha256'] == executable:
        ready = cluster_owner.query(observed)
        if apply and not floor.exists():
            launch.atomic(floor, {'node':NODE,**proof})
        return {'status': 'CURRENT', 'host': ready['host_uid'], **proof}
    request = {'old_python': observed['python_sha256'], 'old_policy': observed['policy_sha256'],
               'runner': observed['runner_sha256'], 'python': executable, 'apply': False}
    # Verify again with the system digest utility before starting the root interpreter.
    guard = 'test "$(/usr/bin/sha256sum /usr/bin/python3 | /usr/bin/cut -d\' \' -f1)" = "$1" && exec /usr/bin/python3 -I -c "$2"'
    cmd = launch.remote(observed, ['sudo','-n','/bin/sh','-c',guard,'omc-interpreter', executable, UPDATE])
    def update_owner(apply):
        result = subprocess.run(cmd, input=json.dumps({**request,'apply':apply}).encode(),
                                capture_output=True, timeout=30)
        launch.require(result.returncode == 0, 'Owner update refused: ' + result.stderr.decode(errors='replace')[-300:])
        digest = result.stdout.decode().strip()
        launch.require(HASH.fullmatch(digest), 'Owner readback missing')
        return digest
    with path.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = launch.validate(launch.load(path))
        launch.require(current['nodes'][NODE] == observed, 'Owner binding changed during attestation')
        pin = update_owner(False)
        updated = rebind(current, observed, executable, pin)
        if apply:
            launch.capture_catalog_snapshot(path.parent, current)
            launch.require(update_owner(True) == pin, 'Owner changed after preflight')
            cluster_owner.query(updated['nodes'][NODE])
            launch.atomic(path, updated)
            launch.require(launch.load(path) == updated, 'Catalog publication readback failed')
            launch.atomic(floor, {'node':NODE,**proof})
    return {'status':'RENEWED' if apply else 'RENEWABLE','node':NODE,'previous_policy_sha256':observed['policy_sha256'],
            'policy_sha256':pin, **proof}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog',type=Path,default=launch.DEFAULT)
    parser.add_argument('--apply',action='store_true')
    args = parser.parse_args()
    print(json.dumps(renew(args.catalog,args.apply)))
