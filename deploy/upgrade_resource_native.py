#!/usr/bin/env python3
"""Upgrade both existing native endpoints under one broker admission lock.

Verify signed native observation/capabilities before publishing DW registration.
A failed upgrade records its stage and leaves dispatch unable to use old pins;
it never falls back to shipping source. Rerun only after resolving that stage.
"""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.install_resource_native import ROOT, OWNER, HOSTS, install, diagnostics
sys.path.insert(0, str(OWNER / 'scripts'))
import resource_native as native
import fleet


def main():
    receipt = {'schema': 'omc-native-upgrade/1', 'started_at': datetime.now(timezone.utc).isoformat(), 'hosts': []}
    out = ROOT / '.cache/native-resource/upgrade.json'
    def save(): out.write_text(json.dumps(receipt, indent=2) + '\n')
    with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = json.loads(subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'],
            check=True, capture_output=True, timeout=15).stdout)['jobs']
        native.require(not any(j.get('reservation_active') for j in jobs), 'Active reservation blocks upgrade')
        registration = native.registration_path(OWNER); before = native.secure_read(registration, 16384)
        updated = json.loads(before)
        try:
            for alias, (host, _, templates, _) in HOSTS.items():
                receipt['stage'] = 'INSTALL_' + alias; save()
                result = install(alias, upgrade=True)
                if alias == 'dgx': diagnostics(alias, ROOT / '.local/link-probe/dev01-dgx-lan-registration.json')
                receipt['stage'] = 'VERIFY_' + alias; save()
                candidate = Path(result['candidate_registration'])
                with tempfile.TemporaryDirectory(prefix='omc-native-verify-') as temporary:
                    root = Path(temporary); path = native.registration_path(root); path.parent.mkdir(parents=True)
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                    with os.fdopen(fd, 'wb') as stream: stream.write(native.secure_read(candidate, 16384))
                    fleet.validate_probe(native.call(root, host, alias, 'observe', {}))
                    caps = native.call(root, host, alias, 'capabilities', {})
                    native.require(caps.get('native_boundary', {}).get('runtime_uid') == 994
                                   and caps.get('enforcement_available') is True
                                   and set(templates) <= set(caps.get('templates', [])), 'Native capability identity')
                    if alias == 'dgx': native.call(root, host, alias, 'diagnostic', {'kind': 'counter', 'interface': 'enP7s7'})
                    updated['endpoints'][host] = native.registration(root, host, alias)[0]
                result['status'] = 'VERIFIED'; receipt['hosts'].append(result); save()
            native.require(native.secure_read(registration, 16384) == before, 'Live native registration drift')
            fd, temporary = tempfile.mkstemp(prefix='.native-upgrade-', dir=registration.parent)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(native.encoded(updated)); stream.flush(); os.fsync(stream.fileno())
                os.replace(temporary, registration)
            finally:
                if os.path.exists(temporary): os.unlink(temporary)
            receipt['stage'] = 'PUBLISHED_AWAITING_BROKER_CANARIES'; save()
            print(json.dumps({'stage': receipt['stage'], 'hosts': [{k: h[k] for k in ('host_uid', 'artifact_sha256')} for h in receipt['hosts']]}), flush=True)
        except Exception as error:
            receipt['error'] = str(error); save(); raise


if __name__ == '__main__': main()
