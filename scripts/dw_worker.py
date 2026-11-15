#!/usr/bin/python3
"""Runs only inside the DW sandbox; no owner key or general signing primitive."""
import gzip
import hashlib
import json
from pathlib import Path
import runpy
import sys

sys.path.insert(0, '/runtime')
from dw_protocol import call


def main():
    grant = json.loads(Path('/grant.json').read_bytes())
    ticket, fds = call({'op': 'seal', 'id': grant['id'], 'token': grant['token'],
                       'request_digest': grant['request_digest']}, path='/authority.sock')
    if fds: raise ValueError('Unexpected authority descriptors')
    while True:
        state, fds = call({'op': 'await_start', 'id': grant['id'], 'token': grant['token'],
                          'request_digest': grant['request_digest']}, path='/authority.sock')
        if fds: raise ValueError('Unexpected authority descriptors')
        if state['start_permitted']: break
    data = Path('/input').read_bytes()
    if grant['spec']['task'] == 'sha256':
        sys.stdout.write(hashlib.sha256(data).hexdigest()+'\n')
    elif grant['spec']['task'] == 'gzip':
        sys.stdout.buffer.write(gzip.compress(data, mtime=0))
    else:
        runpy.run_path('/program.py', run_name='__main__', init_globals={'DW_INPUT': data, 'DW_TICKET': ticket})


if __name__ == '__main__': main()
