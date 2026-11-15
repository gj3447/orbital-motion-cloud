"""OMC access to the owner's signed, source-free METAHUMO endpoint."""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import time

OWNER = Path(__file__).resolve().parents[2] / 'METAHUMOTONIC_DASHBOARD'
HOSTS = {'delltower': 'host:delltower-precision-7960', 'dgx': 'host:dgx'}


def transport():
    path = OWNER / 'scripts/resource_native.py'
    spec = importlib.util.spec_from_file_location('omc_owner_resource_native', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def call(alias, action, payload, *, timeout=45):
    def execute(argv, **kwargs):
        kwargs['timeout'] = min(kwargs['timeout'], timeout)
        return subprocess.run(argv, **kwargs)
    return transport().call(OWNER, HOSTS[alias], alias, action, payload, executor=execute)


def tcp_receive(payload, sender):
    """Signed listener admission, bounded readiness, then a bound final receipt."""
    native = transport(); prepared = native.prepare(OWNER, HOSTS['dgx'], 'dgx', 'diagnostic', payload)
    process = subprocess.Popen(prepared['argv'], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, start_new_session=True)
    deadline = time.monotonic() + 12; pending = bytearray()
    def line():
        while b'\n' not in pending:
            remain = deadline - time.monotonic()
            if remain <= 0 or not select.select([process.stdout], [], [], remain)[0]:
                raise TimeoutError('Native listener response deadline')
            chunk = os.read(process.stdout.fileno(), 4097)
            native.require(chunk and len(pending) + len(chunk) <= 8192, 'Native listener response bound/EOF')
            pending.extend(chunk)
        row, _, rest = pending.partition(b'\n'); pending[:] = rest
        return json.loads(row)
    try:
        process.stdin.write(prepared['input']); process.stdin.close()
        hello = line()
        native.require(set(hello) == {'schema', 'request_sha256', 'nonce', 'port', 'artifact_sha256'}
            and hello['schema'] == 'omc-diagnostic-ready/1'
            and hello['request_sha256'] == hashlib.sha256(prepared['raw']).hexdigest()
            and hello['nonce'] == prepared['request']['nonce']
            and hello['artifact_sha256'] == prepared['entry']['binary_sha256']
            and type(hello['port']) is int and 1024 <= hello['port'] <= 65535, 'Native listener admission identity')
        sent = sender(hello['port'])
        receipt = native.validate_response(prepared, line())
        native.require(process.wait(timeout=max(.001, deadline - time.monotonic())) == 0 and not pending,
                       'Native listener completion failed')
        native.require(receipt.get('artifact_sha256') == prepared['entry']['binary_sha256'], 'Native listener artifact mismatch')
        return sent, receipt
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL); process.wait()
        for stream in (process.stdin, process.stdout, process.stderr): stream.close()
