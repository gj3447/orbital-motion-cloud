#!/usr/bin/env bash
# Run inside proxmox-scratch; isolated wheels and explicit system interpreter.
set -euo pipefail
: "${TMPDIR:?Run through proxmox-scratch}"
if [[ $# != 1 ]]; then
    echo 'Usage: proxmox-scratch run omc-oss --timeout 600 --max-bytes 1073741824 -- bash scripts/run_opensource_probe.sh NEW_OBSERVATION.json' >&2
    exit 2
fi
if [[ -e "$1" ]]; then
    echo 'Observation already exists; choose a new output.' >&2
    exit 2
fi
uv pip install --target "$TMPDIR/deps" --python /usr/bin/python3 \
    --no-managed-python --no-python-downloads --only-binary :all: --no-cache \
    --require-hashes -r records/2026-10-17/opensource-validation/probe.lock
PYTHONPATH="$TMPDIR/deps" OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 \
    /usr/bin/python3 -S scripts/opensource_probe.py --output "$1"
