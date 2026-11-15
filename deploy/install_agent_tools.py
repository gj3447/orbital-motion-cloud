#!/usr/bin/env python3
"""Install the pinned A2A/LangGraph SDKs in a managed, isolated environment."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    artifact = os.environ.get('STORAGE_ARTIFACT_DIR')
    if not artifact:
        raise SystemExit('Run through proxmox-scratch; STORAGE_ARTIFACT_DIR is required')
    base = Path(artifact) / 'agent-runtime'
    base.mkdir(mode=0o700)
    env = os.environ.copy()
    env['UV_CACHE_DIR'] = str(base / 'uv-cache')
    req = ROOT / 'deploy/agent-requirements.in'
    lock = ROOT / 'deploy/agent-requirements.lock'
    def run(argv):
        subprocess.run(argv, env=env, check=True, timeout=600)
    if not lock.exists():
        run(['uv', 'pip', 'compile', str(req), '--python-version', '3.12',
             '--generate-hashes', '--no-header', '--no-annotate', '--no-build',
             '--output-file', str(lock)])
    run(['uv', 'venv', '--python', '3.12', str(base / 'venv')])
    python = base / 'venv/bin/python'
    run(['uv', 'pip', 'sync', '--python', str(python), '--require-hashes',
         '--no-build', str(lock)])
    probe = subprocess.check_output([str(python), '-c',
        'import a2a,langgraph,uvicorn,json,importlib.metadata as m;'
        'print(json.dumps({p:m.version(p) for p in ["a2a-sdk","langgraph","uvicorn"]}))'], env=env, timeout=30)
    state = ROOT / '.local/agents'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    value = {'schema': 'omc-agent-install/1', 'python': str(python),
             'versions': json.loads(probe), 'requirements_sha256': hashlib.sha256(req.read_bytes()).hexdigest(),
             'lock_sha256': hashlib.sha256(lock.read_bytes()).hexdigest(),
             'status': 'SDK_READY', 'artifact_root': str(base)}
    temp = state / 'install.json.pending'
    temp.write_text(json.dumps(value, indent=2) + '\n')
    temp.replace(state / 'install.json')
    print(json.dumps(value))


if __name__ == '__main__':
    main()
