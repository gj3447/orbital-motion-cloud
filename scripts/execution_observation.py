"""Read-only OS-visible execution observations for OMC."""
import hashlib
import json
from pathlib import Path
import platform
import re
import shutil
import time

from scripts import placement


TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9:._-]{0,127}\Z')


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(',', ':'),
                      allow_nan=False).encode('ascii')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def cpu_features():
    """Return only CPU features visible on every reported CPU, or None."""
    try:
        records = Path('/proc/cpuinfo').read_text().split('\n\n')
        feature_sets = []
        for record in records:
            values = {}
            for line in record.splitlines():
                if ':' in line:
                    key, value = line.split(':', 1)
                    values[key.strip()] = value.strip()
            # /proc/cpuinfo can end with platform metadata. Only processor
            # records represent CPUs whose advertised feature sets must agree.
            if 'processor' not in values:
                continue
            features = values.get('flags', values.get('Features'))
            if not features:
                return None
            feature_sets.append(set(features.split()))
        if not feature_sets:
            return None
        return sorted(set.intersection(*feature_sets))
    except OSError:
        return None


def _error(snapshot, source, error):
    snapshot['errors'].append({'source': source, 'error': type(error).__name__})


def observe(host_uid, *, ttl_seconds=90):
    """Collect a bounded, local capability snapshot without executing anything."""
    if type(host_uid) is not str or not TOKEN.fullmatch(host_uid):
        raise ValueError('host_uid token required')
    if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 90:
        raise ValueError('ttl_seconds must be an integer from 1 to 90')

    observed_at_epoch = time.time()
    capabilities = {
        'architecture': platform.machine(),
        'system': platform.system(),
        'python_implementation': platform.python_implementation(),
        'python_version': [int(value) for value in platform.python_version_tuple()],
        'cpu_features': cpu_features(),
        'execution_scope': 'OS_VISIBLE_ONLY',
    }
    snapshot = {
        'schema': 'omc-execution-observation/1',
        'host_uid': host_uid,
        'boot_id': None,
        'observed_at_epoch': observed_at_epoch,
        'ttl_seconds': ttl_seconds,
        'status': 'OK',
        'errors': [],
        'capabilities': capabilities,
        'capabilities_sha256': digest(capabilities),
        'memory_available_bytes': None,
        'memory_basis': None,
        'outside_namespace_constraints': 'UNKNOWN',
        'disk_available_bytes': None,
        'disk_scope': '/',
    }
    try:
        snapshot['boot_id'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError as error:
        _error(snapshot, 'boot_id', error)
    try:
        memory = placement.memory()
        snapshot['memory_available_bytes'] = memory['available_bound_bytes']
        snapshot['memory_basis'] = memory['basis']
        snapshot['outside_namespace_constraints'] = memory['outside_namespace_constraints']
    except (KeyError, OSError, ValueError) as error:
        _error(snapshot, 'memory', error)
    try:
        snapshot['disk_available_bytes'] = shutil.disk_usage('/').free
    except OSError as error:
        _error(snapshot, 'disk', error)
    if snapshot['errors']:
        snapshot['status'] = 'PARTIAL'
    return snapshot
