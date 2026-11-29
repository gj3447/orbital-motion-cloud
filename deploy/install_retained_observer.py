"""Enroll a measurement-only release beside the existing personal WSL execution owner.

The execution catalog and owner policy remain the sources for all jobs. The local
observer registration is scoped to their current owner and runtime digests.
"""
import argparse
import base64
import fcntl
import inspect
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from deploy.bind_cluster_storage import verify_regression
from deploy.retained_observer import build_observer
from deploy.upgrade_cluster_archive import owner_command
from scripts import cluster_owner, program_launch as launch

NODE = 'windows-metahumo-wsl'


def publish(request):
    """Install one content-addressed observer file without rotating the owner."""
    import base64
    import fcntl
    import hashlib
    import json
    import os
    from pathlib import Path
    import tempfile

    def require(condition, message):
        if not condition:
            raise ValueError(message)

    def sha(raw):
        return hashlib.sha256(raw).hexdigest()

    data = base64.b64decode(request['content'], validate=True)
    digest = sha(data)
    require(0 < len(data) <= 128 * 1024 and digest == request['observer_sha256'], 'Observer digest changed')
    compile(data, 'observer.py', 'exec')
    config = Path(request['config'])
    root = config.parent
    require(config.is_absolute() and config.resolve() == config and config.is_file(), 'Invalid owner config path')
    with (root / 'owner.lock').open('a') as lock, (root / 'stage.lock').open('a') as stage:
        for handle in (lock, stage):
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raw = config.read_bytes()
        require(sha(raw) == request['policy_sha256'], 'Policy changed before publication')
        policy = json.loads(raw)
        require(policy['enabled'] and policy['authority'] == 'Dimension Walker'
                and policy['host_uid'] == request['host_uid'] == 'host:windows-metahumo-wsl'
                and policy['root'] == str(root), 'Wrong personal owner')
        runner = Path(policy['runner'])
        require(runner.resolve() == runner and sha(runner.read_bytes()) == request['runner_sha256'],
                'Execution runner changed')
        require(policy['python_sha256'] == request['python_sha256'], 'Interpreter pin changed')
        runtime = root / 'runtime'
        require(runtime.is_dir() and runtime.resolve() == runtime, 'Runtime directory changed')
        release = runtime / ('retained-observer-' + digest)
        release.mkdir(exist_ok=True)
        require(release.is_dir() and release.resolve() == release, 'Invalid observer release')
        target = release / 'observer.py'
        require(not target.is_symlink(), 'Indirect observer path')
        if not target.exists():
            with tempfile.NamedTemporaryFile(dir=release, delete=False) as handle:
                temporary = Path(handle.name)
                try:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.chmod(temporary, 0o644)
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
        require(target.is_file() and target.read_bytes() == data, 'Immutable observer changed')
        return {'host_uid': policy['host_uid'], 'observer_sha256': digest,
                'path': str(target), 'policy_sha256': sha(config.read_bytes())}


def checked_source(state):
    verify_regression(state)
    report = launch.load(state / 'result.json')['owner_receipt']['task_result']
    revision = report['snapshotCommit']
    for path in ('deploy/retained_observer.py', 'deploy/install_retained_observer.py',
                 'tests/test_retained_observer.py', 'tests/test_install_retained_observer.py'):
        tested = subprocess.check_output(['git', '--git-dir=' + str(state / 'source.git'),
                                          'show', revision + ':repo/' + path])
        launch.require(tested == (ROOT / path).read_bytes(), 'Observer code differs from native CI: ' + path)
    return build_observer((ROOT / 'scripts/cluster_job.py').read_bytes()), revision


def publication_command(node):
    # A Windows SSH shell may limit its command line to 8191 characters. Only
    # the digest travels in argv. The fixed publisher and its data use stdin.
    program = inspect.getsource(publish)
    expected = launch.sha(program.encode())
    loader = ("import hashlib,json,sys\n"
              "wire=json.load(sys.stdin)\n"
              f"if hashlib.sha256(wire['publisher'].encode()).hexdigest() != '{expected}': "
              "raise ValueError('Publisher digest changed')\n"
              "scope={}\nexec(compile(wire['publisher'],'retained_observer_install','exec'),scope)\n"
              "print(json.dumps(scope['publish'](wire['request'])))")
    return owner_command(node, loader), program


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node', required=True, choices=[NODE])
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--census', action='store_true',
                        help='Enroll the single-use census observer beside the ordinary refresh registration')
    parser.add_argument('--verification', type=Path, help='Successful OMC core native regression directory')
    args = parser.parse_args(argv)
    catalog = launch.validate(launch.load(launch.DEFAULT))
    node = catalog['nodes'][args.node]
    launch.require(node['authority'] == 'Dimension Walker' and node['adapter'] == 'cluster-job'
                   and node['uid'] == 'host:windows-metahumo-wsl' and node.get('wsl_distribution'),
                   'Expected the enrolled personal WSL cluster owner')
    observed = cluster_owner.query(node)
    if not args.apply:
        return {'status': 'PLAN', 'host_uid': node['uid'], 'active': observed['active'],
                'native_refresh': cluster_owner.supports_retained_refresh(observed)}
    launch.require(args.verification is not None, 'Native regression evidence required')
    data, revision = checked_source(args.verification.resolve())
    guard = {k: observed[k] for k in ('host_uid', 'policy_sha256', 'runner_sha256', 'python_sha256')}
    pin = {'schema': 'omc-retained-observer/1', **guard, 'observer_sha256': launch.sha(data),
           'tested_revision': revision}
    location = cluster_owner.observer_path(node, pin)
    registry = cluster_owner.census_registration if args.census else cluster_owner.observer_registration
    registration = registry(launch.DEFAULT.parent, args.node)
    with launch.DEFAULT.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        launch.require(launch.load(launch.DEFAULT) == catalog, 'Catalog changed before publication')
        command, program = publication_command(node)
        request = {**pin, 'config': node['config'], 'content': base64.b64encode(data).decode('ascii')}
        wire = json.dumps({'publisher': program, 'request': request}).encode()
        result = subprocess.run(command, input=wire, capture_output=True, timeout=45)
        if result.returncode != 0:
            detail = result.stderr[-500:].decode(errors='replace').strip()
            raise ValueError('Observer publication failed: ' + detail)
        receipt = json.loads(result.stdout)
        launch.require(receipt == {'host_uid': node['uid'], 'observer_sha256': pin['observer_sha256'],
                                   'path': location, 'policy_sha256': node['policy_sha256']},
                       'Publication receipt differs from intended observer')
        cluster_owner.query(node)
        launch.atomic(registration, pin)
    return {'status': 'ENROLLED', 'host_uid': node['uid'], 'observer_sha256': pin['observer_sha256'],
            'tested_revision': revision, 'execution_catalog_sha256': launch.digest(catalog)}


if __name__ == '__main__':
    try:
        print(json.dumps(main(), ensure_ascii=False))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as error:
        print(json.dumps({'status': 'REJECTED', 'reason': str(error)[:400]}))
        raise SystemExit(2)
