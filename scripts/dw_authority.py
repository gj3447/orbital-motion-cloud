#!/usr/bin/python3
"""DW capability authority; its Ed25519 key never enters a worker.

Resource admission belongs to proxmox-scratch. This store holds permissions,
not compute reservations, a token balance, or general signing authority.
"""
import base64
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dw_protocol import CONFIG, canonical, digest, require, read_sealed, sealed, receive, send, peer, cgroup

ID = re.compile(r'[a-z0-9][a-z0-9-]{0,47}\Z')
FINAL = {'SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'}


class Authority:
    def __init__(self, config, *, clock=time.time):
        self.config = config; self.clock = clock
        self.root = Path(config['state']); self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(self.root.stat().st_uid == os.getuid() and self.root.stat().st_mode & 0o077 == 0, 'Authority state must be private')
        self.lock = threading.RLock(); self.changed = threading.Condition(self.lock)
        self.db = sqlite3.connect(self.root/'grants.sqlite3', check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, record TEXT NOT NULL);')
        self.key = self.root/'authority.pem'
        if not self.key.exists():
            subprocess.run(['/usr/bin/openssl', 'genpkey', '-algorithm', 'ED25519', '-out', str(self.key)], check=True, capture_output=True, timeout=5)
            self.key.chmod(0o600)
        require(not self.key.is_symlink() and self.key.stat().st_uid == os.getuid() and self.key.stat().st_mode & 0o077 == 0, 'Signing key ownership')
        self.public = subprocess.run(['/usr/bin/openssl', 'pkey', '-in', str(self.key), '-pubout'], check=True, capture_output=True, timeout=5).stdout.decode()

    def get(self, key):
        require(isinstance(key, str) and ID.fullmatch(key), 'Invalid job ID')
        row = self.db.execute('SELECT record FROM jobs WHERE id=?', (key,)).fetchone()
        require(row is not None, 'Unknown job'); return json.loads(row['record'])

    def put(self, job):
        job['revision'] = job.get('revision', 0) + 1
        with self.db:
            self.db.execute('INSERT INTO jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET record=excluded.record', (job['id'], canonical(job).decode()))
        self.changed.notify_all()

    @staticmethod
    def public_job(job):
        value = {k:v for k,v in job.items() if k not in ('token_hash',)}
        if 'result' in value:
            result = value['result']; value['result'] = {k:v for k,v in result.items() if k not in ('stdout','stderr')}
            value['result']['stdout_bytes'] = len(base64.b64decode(result['stdout']))
            value['result']['stderr_bytes'] = len(base64.b64decode(result['stderr']))
        return value

    def sign(self, body):
        # No caller-selected message is accepted by the public protocol.
        with tempfile.TemporaryDirectory(prefix='sign-', dir=self.root) as folder:
            p = Path(folder)/'message'; p.write_bytes(canonical(body))
            result = subprocess.run(['/usr/bin/openssl', 'pkeyutl', '-sign', '-rawin', '-inkey', str(self.key), '-in', str(p)],
                                    capture_output=True, check=True, timeout=5)
        return {'body': body, 'signature': base64.b64encode(result.stdout).decode(), 'public_key_sha256': digest(self.public.encode())}

    def handle(self, request, credential, fds=()):
        pid, uid, gid = credential
        op = request.get('op'); admin = uid in (0, self.config['admin_uid'])
        allowed = {0, self.config['admin_uid'], *(x['uid'] for x in self.config['workers'].values())}
        require(uid in allowed, 'Caller principal not admitted')
        with self.lock:
            if op == 'status':
                require(admin and set(request) == {'op'} and not fds, 'Status authority')
                return {'schema': 'omc-dw-authority-status/1', 'public_key': self.public,
                        'workers': self.config['workers'], 'authority_uid': os.getuid(),
                        'jobs': [{k:j.get(k) for k in ('id','state','worker_uid','expires_at','revision','revoked')}
                                 for r in self.db.execute('SELECT record FROM jobs ORDER BY id') for j in [json.loads(r['record'])]]}, []
            if op == 'prepare':
                require(admin and set(request) == {'op', 'id', 'slot', 'task', 'input_sha256', 'program_sha256', 'ttl', 'classification'}, 'Prepare contract')
                require(ID.fullmatch(request['id']) and request['slot'] in self.config['workers'], 'Job/worker identity')
                require(request['task'] in ('sha256', 'gzip', 'python') and request['classification'] == 'DW_ONLY', 'Private task/classification required')
                require(type(request['ttl']) is int and 1 <= request['ttl'] <= 120, 'Grant lifetime is 1..120 seconds')
                require(len(fds) == (2 if request['task'] == 'python' else 1), 'Sealed input/program descriptors required')
                data = read_sealed(fds[0], 1024**2); code = read_sealed(fds[1], 262144) if len(fds) == 2 else b''
                require(not re.search(br'-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----', data+code),
                        'Private keys belong to the authority, not worker input')
                require(digest(data) == request['input_sha256'] and digest(code) == request['program_sha256'], 'Prepared bytes differ')
                spec = {k:v for k,v in request.items() if k != 'op'}
                row = self.db.execute('SELECT record FROM jobs WHERE id=?', (request['id'],)).fetchone()
                if row:
                    old = json.loads(row['record']); require(old['spec'] == spec, 'Job ID reused with another request')
                    return self.public_job(old), []
                require(self.db.execute('SELECT count(*) FROM jobs').fetchone()[0] < 64, 'Authority retention limit; archive confirmed jobs first')
                retained = sum(p.stat().st_size for p in self.root.rglob('*') if p.is_file())
                require(retained+len(data)+len(code)+1048576 <= 64*1024**2, 'Authority data budget')
                folder = self.root/'jobs'/request['id']; folder.mkdir(mode=0o700, parents=True)
                (folder/'input').write_bytes(data); (folder/'program').write_bytes(code)
                job = {'id': request['id'], 'spec': spec, 'worker_uid': self.config['workers'][request['slot']]['uid'],
                       'state': 'PREPARED', 'created_at': self.clock(), 'expires_at': self.clock()+request['ttl'],
                       'request_digest': digest(canonical(spec)), 'revoked': False, 'ticket': None,
                       'boot_id': Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                       'authority_revision': self.config.get('source_revision','TEST_FIXTURE')}
                self.put(job); return self.public_job(job), []
            require('id' in request and not fds, 'No descriptors for this operation')
            job = self.get(request['id'])
            if op == 'show':
                require(admin and set(request) == {'op', 'id'}, 'Show authority')
                return self.public_job(job), []
            if op == 'output':
                require(admin and set(request)=={'op','id'} and job['state'] in FINAL and 'result' in job, 'Explicit controller output retrieval required')
                return {'classification':'DW_ONLY','job_id':job['id']}, [sealed(base64.b64decode(job['result'][k])) for k in ('stdout','stderr')]
            if op == 'revoke':
                require(admin and set(request) == {'op', 'id'}, 'Revoke authority')
                if job['state'] not in FINAL:
                    job['revoked'] = True
                    if job['state'] == 'PREPARED': job['state'] = 'CANCELLED'
                    self.put(job)
                return self.public_job(job), []
            if op == 'claim':
                require(uid == 0 and set(request) == {'op', 'id', 'cgroup', 'launcher_pid', 'launcher_start'}, 'Root launcher required')
                require(job['state'] == 'PREPARED' and not job['revoked'] and self.clock() < job['expires_at'], 'Grant inactive/expired; never resubmit a claimed run')
                require(job['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()
                        and job['authority_revision']==self.config.get('source_revision','TEST_FIXTURE'), 'Grant boot/runtime revision changed')
                require(request['launcher_pid'] == pid and cgroup(pid) == request['cgroup']
                        and re.search(r'/omc-managed-[a-f0-9]{32}\.scope$', request['cgroup']), 'Managed scope identity')
                active = [json.loads(r['record']) for r in self.db.execute('SELECT record FROM jobs')]
                require(not any(x['worker_uid'] == job['worker_uid'] and x['state'] == 'RUNNING' for x in active), 'Worker principal busy')
                token = secrets.token_hex(32)
                job.update(state='RUNNING', token_hash=digest(token.encode()), cgroup=request['cgroup'],
                           launcher_pid=pid, launcher_start=request['launcher_start'], start_permitted=False)
                self.put(job)
                body = {**self.public_job(job), 'token': token}
                folder = self.root/'jobs'/job['id']
                return body, [sealed((folder/'input').read_bytes()), sealed((folder/'program').read_bytes())]
            if op in ('seal', 'await_start'):
                require(set(request) == {'op', 'id', 'token', 'request_digest'}, 'Only a fixed task ticket can be signed')
                require(uid == job['worker_uid'], 'Cross-principal request denied')
                require(job['state'] == 'RUNNING' and not job['revoked'] and self.clock() < job['expires_at'], 'Grant inactive/expired')
                require(job['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip(), 'Grant belongs to another boot')
                require(isinstance(request['token'], str) and hmac.compare_digest(digest(request['token'].encode()), job['token_hash'])
                        and request['request_digest'] == job['request_digest'] and cgroup(pid) == job['cgroup'], 'Capability/scope mismatch')
                if op == 'await_start':
                    require(job.get('authorized_pid') == pid, 'Worker process changed')
                    if not job['start_permitted']:
                        self.changed.wait(timeout=min(1, max(0, job['expires_at']-self.clock())))
                    current = self.get(job['id'])
                    require(not current['revoked'] and self.clock() < current['expires_at'], 'Grant revoked/expired')
                    return {'start_permitted': current['start_permitted']}, []
                if job['ticket'] is None:
                    body = {'schema': 'omc-dw-task-ticket/1', 'job_id': job['id'], 'worker_uid': uid,
                            'request_digest': job['request_digest'], 'input_sha256': job['spec']['input_sha256'],
                            'task': job['spec']['task'], 'classification': 'DW_ONLY', 'expires_at': job['expires_at'],
                            'boot_id': job['boot_id'], 'authority_revision': job['authority_revision']}
                    job['ticket'] = self.sign(body); job['authorized_pid'] = pid
                    job['authorized_start'] = Path('/proc/'+str(pid)+'/stat').read_text().rsplit(')',1)[1].split()[19]
                    self.put(job)
                return job['ticket'], []
            if op == 'admit':
                require(uid == 0 and pid == job['launcher_pid'] and set(request) == {'op','id','isolation'}, 'Root isolation observation required')
                isolation = request['isolation']
                require(isolation['host_worker_uid'] == job['worker_uid'] and isolation['peer_pid'] == job['authorized_pid']
                        and isolation['peer_start'] == job['authorized_start'] and not job['revoked'] and self.clock() < job['expires_at'], 'Worker isolation binding')
                require(all(isolation['worker_namespaces'][k] != isolation['controller_namespaces'][k] for k in ('mnt','net','pid','user')), 'Namespace boundary missing')
                job.update(start_permitted=True, isolation=isolation); self.put(job)
                return {'start_permitted': True}, []
            if op == 'watch':
                require(set(request)=={'op','id','revision'} and (uid==self.config['admin_uid'] or uid==0 and pid==job['launcher_pid']), 'Launcher/controller watch identity')
                if job['revision'] == request['revision'] and not job['revoked']:
                    self.changed.wait(timeout=min(1, max(0, job['expires_at']-self.clock())))
                return self.public_job(self.get(job['id'])), []
            if op == 'recover':
                require(uid==0 and set(request)=={'op','id','launcher_start','processes_remaining'}
                        and request['processes_remaining']==0 and request['launcher_start']==job['launcher_start'], 'Root recovery proof')
                require(job['state']=='RUNNING','Only incomplete claimed work can be recovered')
                try:
                    start=Path('/proc/'+str(job['launcher_pid'])+'/stat').read_text().rsplit(')',1)[1].split()[19]
                    require(start != job['launcher_start'],'Original launcher still active')
                except FileNotFoundError: pass
                job.update(state='CANCELLED',revoked=True,recovery='NO_WORKER_AFTER_LOST_LAUNCHER',recovered_at=self.clock())
                self.put(job);return self.public_job(job),[]
            if op == 'complete':
                require(uid == 0 and set(request) == {'op', 'id', 'result'} and pid == job['launcher_pid'], 'Launcher completion identity')
                if job['state'] in FINAL: return self.public_job(job), []
                result = request['result']
                require(set(result) == {'returncode', 'stdout', 'stderr', 'cancelled', 'namespace', 'processes_remaining'}
                        and type(result['returncode']) is int and result['processes_remaining'] == 0, 'Completion proof contract')
                out = base64.b64decode(result['stdout'], validate=True); err = base64.b64decode(result['stderr'], validate=True)
                require(len(out)+len(err) <= 65536, 'Result bound')
                ok = result['returncode'] == 0 and job['ticket'] is not None and job['start_permitted'] and not job['revoked'] and self.clock() < job['expires_at']
                require(not ok or result['namespace'] == job['isolation'], 'Isolation observation changed')
                if ok and job['spec']['task'] == 'sha256': ok = out == (job['spec']['input_sha256']+'\n').encode()
                if ok and job['spec']['task'] == 'gzip':
                    import gzip, io
                    with gzip.GzipFile(fileobj=io.BytesIO(out)) as stream: expanded = stream.read(1024**2+1)
                    ok = digest(expanded) == job['spec']['input_sha256']
                state = 'CANCELLED' if job['revoked'] else 'EXPIRED' if self.clock() >= job['expires_at'] else 'SUCCEEDED' if ok else 'CANCELLED' if result['cancelled'] else 'FAILED'
                receipt = {'schema': 'omc-dw-execution-receipt/1', 'job_id': job['id'], 'request_digest': job['request_digest'],
                           'worker_uid': job['worker_uid'], 'state': state, 'stdout_sha256': digest(out),
                           'stderr_sha256':digest(err),
                           'boot_id':job['boot_id'],'authority_revision':job['authority_revision'],
                           'classification': 'DW_ONLY', 'processes_remaining': 0, 'namespace': result['namespace'],
                           'semantic_validation': 'FIXED_HASH_OR_GZIP' if job['spec']['task'] != 'python' else 'EXIT_AND_BYTES_ONLY'}
                job.update(state=state, completed_at=self.clock(), result=result, receipt=self.sign(receipt)); self.put(job)
                return self.public_job(job), []
            raise ValueError('Unknown operation; arbitrary signing is not available')


class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True; request_queue_size = 8
    slots = threading.BoundedSemaphore(8)
    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False): request.close(); return
        super().process_request(request, address)
    def process_request_thread(self, request, address):
        try: super().process_request_thread(request, address)
        finally: self.slots.release()


class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        incoming = []; outgoing = []
        try:
            self.request.settimeout(3); cred = peer(self.request)
            allowed = {0, self.server.authority.config['admin_uid'], *(x['uid'] for x in self.server.authority.config['workers'].values())}
            require(cred[1] in allowed, 'Unknown principal')
            data, incoming = receive(self.request)
            result, outgoing = self.server.authority.handle(data, cred, incoming)
            send(self.request, {'ok': True, 'result': result}, outgoing)
        except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as e:
            try: send(self.request, {'ok': False, 'error': str(e)[:250]})
            except OSError: pass
        finally:
            for fd in incoming+outgoing: os.close(fd)


def main():
    os.umask(0o077); p = Path(CONFIG)
    require(p.stat().st_uid == 0 and p.stat().st_mode & 0o022 == 0 and not p.is_symlink(), 'Root-owned policy required')
    config = json.loads(p.read_bytes()); require(os.getuid() == config['authority_uid'], 'Dedicated authority UID required')
    authority = Authority(config)
    require(os.environ.get('LISTEN_PID') == str(os.getpid()) and os.environ.get('LISTEN_FDS') == '1', 'Use the installed socket unit')
    server = Server(config['socket'], Handler, bind_and_activate=False); server.socket.close()
    server.socket = socket.socket(fileno=3); server.authority = authority
    server.serve_forever(poll_interval=0.5)


if __name__ == '__main__': main()
