"""Read an explicitly registered AILAB owner; never issue a control command.

The existing OMC inspect/metrics/routing consumers share this projection.
Session names, PIDs and working directories stay out of the projection.
"""
import json
import math
import os
import re
import selectors
import subprocess
import time

LIMIT = 262144
TIMEOUT = 3
LEVELS = ('ok', 'tight', 'critical')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def registrations(value):
    entries = value.get('owner_rebalancers', [])
    require(isinstance(entries, list) and len(entries) <= 2, 'At most two owner readers')
    seen = set()
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {
            'id', 'namespace', 'node', 'host_uid', 'ssh_alias', 'ttl_seconds'}, 'Owner registration fields')
        for key in ('id', 'namespace', 'node', 'host_uid', 'ssh_alias'):
            require(isinstance(entry[key], str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_:.-]{0,95}', entry[key]),
                    'Invalid owner identity')
        require(entry['id'] not in seen, 'Duplicate owner identity')
        require(type(entry['ttl_seconds']) is int and 1 <= entry['ttl_seconds'] <= 30, 'Owner TTL must be 1..30 seconds')
        seen.add(entry['id'])
    return entries


def read_status(alias, *, storage=False):
    # The caller cannot supply a command, profile, shell program or SSH option.
    argv = ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ConnectTimeout=2', '-o', 'ConnectionAttempts=1', alias,
            '~/.local/bin/nas-tier resource-status' if storage else '~/.local/bin/ailab-rebalance status --json']
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        raw = bytearray()
        deadline = time.monotonic() + TIMEOUT
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not ready.select(remaining):
                        raise TimeoutError('Owner status deadline')
                    chunk = os.read(process.stdout.fileno(), 16384)
                    if not chunk:
                        break
                    raw.extend(chunk)
                    require(len(raw) <= LIMIT, 'Owner status response too large')
            code = process.wait(timeout=max(.001, deadline - time.monotonic()))
            require(code == 0, 'Owner status unavailable')
            return json.loads(raw)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()


def number(value):
    return type(value) in (int, float) and math.isfinite(value) and value >= 0


def project(entry, raw, now):
    require(isinstance(raw, dict) and raw.get('node') == entry['node'], 'Owner node mismatch')
    require(raw.get('controlScope') in ('interactive_and_batch', 'batch_only'), 'Unknown owner control scope')
    require(number(raw.get('at')) and number(now), 'Missing owner observation time')
    require(raw['at'] <= now + 2, 'Owner clock is in the future')
    daemon = raw.get('daemonAt')
    require(daemon is None or (number(daemon) and daemon <= raw['at'] + 2), 'Invalid owner heartbeat')
    age = max(0, now - raw['at'])
    daemon_age = max(0, now - daemon) if daemon is not None else None
    fresh = age <= entry['ttl_seconds'] and daemon_age is not None and daemon_age <= entry['ttl_seconds']
    level = raw.get('level')
    require(level in LEVELS or level is None, 'Unknown owner pressure level')
    host = raw.get('host', {})
    require(isinstance(host, dict), 'Invalid owner host observation')
    total, available = host.get('total'), host.get('available')
    require(total is None or (number(total) and total > 0), 'Invalid owner total memory')
    require(available is None or (number(available) and total is not None and available <= total), 'Invalid owner available memory')
    return {
        'id': entry['id'], 'namespace': entry['namespace'], 'node': entry['node'], 'host_uid': entry['host_uid'],
        'status': 'OBSERVED' if fresh and level is not None else ('STALE' if not fresh else 'UNKNOWN'),
        'observed_at_epoch': raw['at'], 'received_at_epoch': now, 'daemon_at_epoch': daemon,
        'observation_age_seconds': age, 'daemon_age_seconds': daemon_age,
        'ttl_seconds': entry['ttl_seconds'], 'fresh': fresh,
        'reported_level': level, 'level': level if fresh else None,
        'control_scope': raw['controlScope'], 'memory_total_bytes': total, 'memory_available_bytes': available,
        'policy_revision': None, 'allocation_authority': False,
        'source': 'AILAB_DASHBOARD:ailab-rebalance status --json',
    }


def observe(value, *, reader=None, clock=None):
    reader = reader or read_status
    clock = clock or time.time
    rows = []
    for entry in registrations(value):
        try:
            raw = reader(entry['ssh_alias'])
            rows.append(project(entry, raw, clock()))
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            # Do not publish remote stderr, raw session details or a stale healthy value.
            rows.append({k: entry[k] for k in ('id', 'namespace', 'node', 'host_uid')} | {
                'status': 'UNAVAILABLE', 'fresh': False, 'level': None,
                'allocation_authority': False})
    return rows


def observe_storage(value, *, reader=None, clock=None):
    """Read the storage owner's outcome alongside the existing RAM controller.

    No commands, paths, policy overrides or execution authority cross this API.
    A live memory daemon cannot mask WAITING_ELIGIBLE or a stopped disk operation.
    """
    reader = reader or (lambda alias: read_status(alias, storage=True))
    clock = clock or time.time
    rows = []
    for entry in registrations(value):
        identity = {k: entry[k] for k in ('id', 'namespace', 'node', 'host_uid')}
        try:
            raw = reader(entry['ssh_alias']); now = clock()
            require(raw['schema'] == 'memory-manager.resource-rebalance/v1' and
                    raw['owner'] == 'MEMORY_MANAGER' and raw['node'] == entry['node'], 'Storage owner identity')
            require(number(raw['at']) and -2 <= now - raw['at'] <= entry['ttl_seconds'], 'Storage observation stale')
            require(isinstance(raw['volumes'], list) and 1 <= len(raw['volumes']) <= 4, 'Storage volume bound')
            volumes = []
            for v in raw['volumes']:
                require(all(number(v[k]) for k in ('free_bytes', 'total_bytes', 'trigger_bytes', 'target_bytes')) and
                        0 < v['trigger_bytes'] < v['target_bytes'] <= v['total_bytes'] and
                        v['free_bytes'] <= v['total_bytes'], 'Storage counters')
                volumes.append({k: v[k] for k in ('path', 'free_bytes', 'total_bytes', 'trigger_bytes', 'target_bytes')})
            fresh = raw.get('fresh') is True and raw.get('config_matches') is True
            catalog = raw.get('catalog_refresh', {'status': 'NOT_CONFIGURED', 'fresh': False})
            require(isinstance(catalog, dict) and catalog.get('status') in {
                'NOT_CONFIGURED', 'NOT_OBSERVED', 'VERIFIED', 'CURRENT', 'BLOCKED',
                'WAITING_OWNER', 'WAITING_MEMORY'}, 'Storage catalog state')
            catalog = {k: catalog[k] for k in ('status', 'fresh', 'last_success_at', 'checked_at',
                       'nas_revisions', 'air_revisions', 'of_revisions', 'reason') if k in catalog}
            rows.append({**identity, 'status': 'OBSERVED' if fresh else 'STALE', 'fresh': fresh,
                         'observed_at_epoch': raw['at'], 'execution_status': raw['record_status'],
                         'health_scope': 'REGISTERED_FILESYSTEMS_ONLY',
                         'controlled_filesystems': [v['path'] for v in volumes],
                         'pressure_active': raw.get('pressure_active') is True or any(v['free_bytes'] < v['trigger_bytes'] for v in volumes),
                         'volumes': volumes, 'completed_bytes': raw['completed_bytes'],
                         'rounds': raw['rounds'], 'no_progress': raw['no_progress'],
                         'graph_sha256': raw.get('graph_sha256'), 'allocation_authority': False,
                         'catalog_refresh': catalog,
                         'source': 'MEMORY_MANAGER:nas-tier resource-status'})
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
            rows.append({**identity, 'status': 'UNAVAILABLE', 'fresh': False, 'allocation_authority': False})
    return rows


def require_routing_owners(value):
    ids = value.get('routing', {}).get('owner_ids', [])
    require(isinstance(ids, list) and all(isinstance(x, str) for x in ids) and len(set(ids)) == len(ids),
            'Invalid routing owner references')
    registered = {row['id']: row for row in registrations(value)}
    require(all(uid in registered for uid in ids), 'Unregistered routing owner')
    if not ids:
        return
    for row in observe({'owner_rebalancers': [registered[uid] for uid in ids]}):
        require(row['status'] == 'OBSERVED' and row['level'] in ('ok', 'tight'),
                'Routing owner unavailable, stale or critical: ' + row['id'])


def metrics(rows):
    lines = []
    for row in rows:
        labels = ','.join(k + '=' + json.dumps(row[k]) for k in ('id', 'namespace', 'host_uid'))
        lines.append(f'omc_owner_rebalancer_fresh{{{labels}}} {int(row["fresh"])}')
        lines.append(f'omc_owner_rebalancer_observed{{{labels}}} {int(row["status"] == "OBSERVED")}')
        if row['status'] != 'OBSERVED':
            continue
        for level in LEVELS:
            lines.append(f'omc_owner_rebalancer_level{{{labels},level="{level}"}} {int(row["level"] == level)}')
        for key in ('observed_at_epoch', 'daemon_at_epoch', 'memory_available_bytes'):
            if number(row.get(key)):
                name = {'observed_at_epoch': 'observed_at_seconds', 'daemon_at_epoch': 'daemon_at_seconds'}.get(key, key)
                lines.append(f'omc_owner_rebalancer_{name}{{{labels}}} {row[key]}')
    return '\n'.join(lines) + ('\n' if lines else '')
