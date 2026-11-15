#!/usr/bin/env python3
"""Install locked graph tools into the existing private import artifact store."""
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.ailab_import import DEFAULT_CONFIG, atomic, read

if 'STORAGE_ARTIFACT_DIR' not in os.environ:
    raise SystemExit('Use proxmox-scratch run; no unbounded installation fallback')
config = read(DEFAULT_CONFIG)
runtime = Path(config['store']) / 'tools'
if not (runtime / 'bin/python').exists():
    subprocess.run([sys.executable, '-m', 'venv', '--without-pip', str(runtime)], check=True)
subprocess.run(['uv', 'pip', 'sync', '--python', str(runtime / 'bin/python'), '--require-hashes',
                '--no-cache', str(ROOT / 'deploy/ailab-requirements.lock')], check=True)
config['graph_python'] = str(runtime / 'bin/python')
atomic(DEFAULT_CONFIG, config)
subprocess.run([config['graph_python'], '-c', 'import rdflib, pyshacl; print("rdflib", rdflib.__version__, "pyshacl", pyshacl.__version__)'], check=True)
