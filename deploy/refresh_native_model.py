#!/usr/bin/env python3
"""Refresh a replaced, otherwise identical DGX receiver without restarting it."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deploy.install_resource_native import Admin, OWNER, ROOT, install
from scripts.p2p_release import require
sys.path.insert(0, str(OWNER / 'scripts'))
from resource_remote_proposal import _configured_model, _configured_port


def encoded(value): return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def main():
    with (OWNER / '.cache/resource-broker/execution.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        status = subprocess.run([sys.executable, str(OWNER / 'scripts/resource_broker.py'), 'status'], check=True, capture_output=True, timeout=15)
        require(not any(j.get('reservation_active') for j in json.loads(status.stdout)['jobs']), 'Active broker reservation')
        path = OWNER / 'graph/resource-policy.json'; original = path.read_bytes(); policy = json.loads(original)
        old = policy['remote_omc_proposal']['service']
        require(old['service_uid'] == 'omc:service:dgx-receiver' and old['endpoint'] == 'http://127.0.0.1:8001/v1/chat/completions', 'Fixed receiver registration required')
        admin = Admin('dgx')
        previous = json.loads(admin.root('/usr/bin/docker', 'inspect', old['container_id']))[0]
        current = json.loads(admin.root('/usr/bin/docker', 'inspect', 'vllm-receiver'))[0]
        require(not previous['State']['Running'] and previous['State']['ExitCode'] == 0 and not previous['State']['OOMKilled'], 'Previous receiver was not cleanly replaced')
        require(current['State']['Running'] and current['Id'] != old['container_id'] and current['Image'] == previous['Image'], 'Replacement image identity mismatch')
        require(_configured_model(current['Config']['Cmd']) == old['model_root'] and _configured_port(current['Config']['Cmd']) == '8000', 'Replacement model or port changed')
        require(any(b['HostPort'] == '8001' for b in current['NetworkSettings']['Ports']['8000/tcp']), 'Replacement endpoint changed')
        boot = admin.remote('/usr/bin/cat', '/proc/sys/kernel/random/boot_id').decode().strip()
        require(boot == old['boot_id'], 'Receiver host boot changed')
        gpus = admin.remote('/usr/bin/nvidia-smi', '--query-gpu=uuid', '--format=csv,noheader').decode().splitlines()
        require(gpus == [policy['remote_omc_proposal']['uuid']], 'Fixed single DGX GPU identity changed')
        def http(suffix):
            return json.loads(admin.remote('/usr/bin/curl', '--noproxy', '*', '--proto', '=http', '--max-time', '5',
                '--max-filesize', '16384', '--silent', '--show-error', '--fail', 'http://127.0.0.1:8001' + suffix))
        models, version = http('/v1/models'), http('/version')
        require(version.get('version') == old['vllm_version'], 'Replacement vLLM version changed')
        require(any(m.get('id') == old['model_id'] and m.get('root') == old['model_root'] for m in models['data']), 'Replacement model API identity changed')
        new = old | {'container_id': current['Id'], 'container_started_at': current['State']['StartedAt']}
        new.pop('registration_digest')
        evidence = dict(schema='omc-native-model-registration-evidence/1', observed_at=datetime.now(timezone.utc).isoformat(),
            previous_service=old, service=new, image_sha256=current['Image'], previous_finished_at=previous['State']['FinishedAt'],
            configured_command=current['Config']['Cmd'], ports=current['NetworkSettings']['Ports'],
            observed_models=[{k:m.get(k) for k in ('id','root')} for m in models['data']], observed_version=version,
            gpu_uuids=gpus, boot_id=boot, operation='REGISTRATION_REFRESH_ONLY_NO_CONTAINER_MUTATION', actor='Codex')
        sha = hashlib.sha256(encoded(evidence)).hexdigest()
        evidence_path = OWNER / 'data/resource-orchestration' / ('native-model-registration-' + sha + '.json')
        require(not evidence_path.exists(), 'Evidence path already exists')
        evidence_path.write_bytes(encoded(evidence) + b'\n')
        policy['remote_omc_proposal']['service'] = new | {'registration_digest': 'sha256:' + sha}
        require(path.read_bytes() == original, 'Owner policy changed during observation')
        staging = path.with_name(path.name + '.native-refresh')
        with staging.open('x') as stream:
            json.dump(policy, stream, indent=2, ensure_ascii=False); stream.write('\n'); stream.flush(); os.fsync(stream.fileno())
        staging.replace(path)
        receipt = install('dgx', upgrade=True, service_refresh=True)
        receipt['model_registration_evidence'] = str(evidence_path)
        (ROOT / '.cache/native-resource/dgx/service-refresh.json').write_bytes(encoded(receipt) + b'\n')
        print(json.dumps(receipt), flush=True)


if __name__ == '__main__': main()
