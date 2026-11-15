#!/usr/bin/env python3
"""Coalesce request-triggered placement checks; never issue an owner effect.

The current bounded request executor stays on its existing host. A READY plan
must use the existing owner cycle/runtime, whose admission is never cached here.
One small state file is read by the next trigger; no per-request audit snapshots.
"""
import argparse
import hashlib
import json
import math
import re
import time
from pathlib import Path

try:
    from . import rebalance
    from .placement import atomic, digest, load, require
    from .rebalance_runtime import locked
except ImportError:
    import rebalance
    from placement import atomic, digest, load, require
    from rebalance_runtime import locked


def gate(previous, fingerprint, now, pressure=False, cooldown=60, refresh=300):
    require(type(pressure) is bool, 'Pressure must be an observed boolean')
    require(type(now) in (int, float) and math.isfinite(now) and now >= 0, 'Invalid time')
    if previous is None:
        return 'FIRST_CHECK'
    require(previous.get('schema') == 'omc-request-rebalance-gate/1', 'Unknown gate state')
    age = now - previous['checked_at']
    require(age >= 0, 'Gate clock moved backwards')
    # A new pressure event bypasses ordinary cooldown; repeated identical
    # alarms are coalesced, never silently turned into permission to migrate.
    if pressure and not previous['pressure']:
        return 'PRESSURE_ENTERED'
    if age < cooldown:
        return None
    if fingerprint != previous['fingerprint']:
        return 'INPUT_CHANGED'
    if age >= refresh:
        return 'PERIODIC_REFRESH'
    return None


def check(config, path, capability_revision, pressure=False, now=None, planner=rebalance.make_plan):
    now = time.time() if now is None else now
    require(set(config) == {'registry', 'state', 'observations'}, 'Expected registered planner input paths')
    require(isinstance(capability_revision, str) and re.fullmatch('[0-9a-f]{64}', capability_revision), 'Capability revision required')
    values, input_bytes = {}, {}
    for key, value in config.items():
        source = Path(value)
        require(source.is_file() and not source.is_symlink() and source.stat().st_size <= 2097152,
                'Planner input must be a bounded regular file')
        raw = source.read_bytes()
        require(len(raw) <= 2097152, 'Planner input grew beyond bound')
        values[key] = json.loads(raw)
        input_bytes[key] = hashlib.sha256(raw).hexdigest()
    fingerprint = digest({'capability_revision': capability_revision, **values})
    path = Path(path).absolute()
    started = time.perf_counter()
    with locked(path):
        previous = load(path) if path.exists() else None
        trigger = gate(previous, fingerprint, now, pressure)
        if trigger is None:
            if previous['pressure'] != pressure:
                previous['pressure'] = pressure
                atomic(path, previous)
            return {'status': 'COALESCED', 'planner_calls': 0, 'last_plan_status': previous['plan_status'],
                    'pending_change': fingerprint != previous['fingerprint'],
                    'retry_after_epoch': previous['checked_at'] + 60, 'execution_authority': False}
        try:
            plan = planner(values['registry'], values['state'], values['observations'], now=now)
            status, reason = plan['status'], None
        except (ValueError, KeyError, OSError) as error:
            plan, status, reason = None, 'BLOCKED', str(error)
        summary = {'schema': 'omc-request-rebalance-gate/1', 'fingerprint': fingerprint,
                   'input_bytes': input_bytes, 'capability_revision': capability_revision,
                   'checked_at': now, 'pressure': pressure, 'trigger': trigger, 'plan_status': status,
                   'plan_digest': digest(plan) if plan else None, 'reason': reason,
                   'scope': 'PLACEMENT_CHECK_ONLY; execute through registered owner runtime with fresh admission'}
        atomic(path, summary)
        return {'status': status, 'trigger': trigger, 'planner_calls': 1, 'reason': reason,
                'elapsed_ms': (time.perf_counter() - started) * 1000,
                'moves_proposed': len(plan['moves']) if plan else 0,
                'execution_authority': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--gate', required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--pressure', action='store_true')
    args = parser.parse_args()
    print(json.dumps(check(load(args.config), args.gate, args.revision, args.pressure)))


if __name__ == '__main__':
    main()
