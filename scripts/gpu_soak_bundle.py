#!/usr/bin/env python3
"""Package the bounded personal GPU validation payload; never launch a job."""
import argparse
import json
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--device-uuid', required=True, help='Exact UUID from the registered owner observation')
    parser.add_argument('--seconds', type=int, default=30, help='Actual workload duration, 30..3600 seconds')
    args = parser.parse_args()
    from gpu_soak_workload import validate_parameters
    parameters = {'seconds': args.seconds, 'matrix_size': 4096,
                  'allocator_bytes': 4*1024**3, 'reserve_bytes': 2*1024**3,
                  'device_uuid': args.device_uuid, 'sample_seconds': 10,
                  'thermal_pause_c': 78, 'thermal_stop_c': 85}
    validate_parameters(parameters)
    value = {'schema': 'omc-gpu-python-bundle/1', 'entrypoint': 'gpu_soak_workload.py',
             'files': {'gpu_soak_workload.py': Path(__file__).with_name('gpu_soak_workload.py').read_text()},
             'parameters': parameters}
    raw = json.dumps(value, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > 1024**2:
        raise ValueError('Registered owner input bound exceeded')
    args.out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(args.out, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as output:
        output.write(raw)
    print(json.dumps({'path': str(args.out), 'bytes': len(raw), 'execution': False}))


if __name__ == '__main__':
    main()
