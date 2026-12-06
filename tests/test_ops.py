import copy
import hashlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlsplit, parse_qs
from unittest.mock import patch

from scripts import ops
from deploy import install_ops_tools as installer

NOW = 1000.0


def vector(number, stamp=NOW):
    return {'status': 'success', 'data': {'resultType': 'vector', 'result': [{'value': [stamp, str(number)]}]}}


def configuration():
    return {'schema': 'omc-ops-config/1', 'prometheus': 'http://127.0.0.1:19090',
            'routing': {'enabled': True, 'socket': 'unused.sock', 'backend': 'model', 'model_revision': 'sha256:test', 'model_root': 'test/model',
                        'max_weight_delta': 10, 'cooldown_seconds': 30, 'ttl_seconds': 30,
                        'servers': [{'id': name, 'model_revision': 'sha256:test', 'identity_url': 'http://127.0.0.1:8000/v1/models', 'queue_query': f'queue{{server="{name}"}}',
                                     'kv_query': f'kv{{server="{name}"}}'} for name in ('a', 'b')]}}


def telemetry(_base, expression, **_kwargs):
    if expression.startswith('timestamp('): return vector(NOW-2)
    if expression.startswith('queue'): return vector(0 if '"a"' in expression else 20)
    return vector(0.1 if '"a"' in expression else 0.8)


def resource_configuration():
    value = configuration()
    policy = value['routing']
    del policy['model_revision'], policy['model_root']
    policy.update(mode='resource', service_uid='service:render', service_revision='build-7',
                  resources=['disk', 'ram', 'cpu'])
    for row in policy['servers']:
        del row['model_revision'], row['kv_query']
        row['pressure_queries'] = {key: f'{key}{{server="{row["id"]}"}}' for key in policy['resources']}
    return value


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.value = configuration()
        self.current = {('model', name): {'weight': 100, 'status': 'UP'} for name in ('a', 'b')}
        self.enterContext(patch.object(ops, 'weights', side_effect=lambda _: copy.deepcopy(self.current)))
        self.enterContext(patch.object(ops, 'query', side_effect=telemetry))
        self.enterContext(patch.object(ops, 'url_read', return_value={'data': [{'root': 'test/model', 'id': 'alias'}]}))
        self.enterContext(patch.object(ops.time, 'time', return_value=NOW))
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(self.temp)/'state.json'

    def test_busy_replica_gets_bounded_lower_weight(self):
        plan = ops.route_plan(self.value)
        self.assertEqual([r['weight'] for r in plan['servers']], [100, 90])

    def test_resource_bottleneck_nullifies_idle_queue_advantage(self):
        value = resource_configuration()
        identity = {'service_uid': 'service:render', 'service_revision': 'build-7'}
        def sample(_base, expr, **kwargs):
            if expr.startswith('timestamp('):
                return vector(NOW-28)
            return vector(1 if expr == 'disk{server="a"}' else 0)
        with patch.object(ops, 'query', side_effect=sample), patch.object(ops, 'url_read', return_value=identity):
            plan = ops.route_plan(value)
            self.assertEqual([r['weight'] for r in plan['servers']], [90, 100])
            self.assertEqual(plan['expires_at_epoch'], NOW+2)
            value['routing']['servers'][1]['pressure_queries'].pop('disk')
            with self.assertRaisesRegex(ValueError, 'gauges required'):
                ops.route_plan(value)

    def test_all_saturated_and_wrong_service_revision_cannot_apply(self):
        value = resource_configuration()
        identity = {'service_uid': 'service:render', 'service_revision': 'build-7'}
        with patch.object(ops, 'url_read', return_value=identity), patch.object(
                ops, 'query', side_effect=lambda _, expr, **kw: vector(NOW-1 if expr.startswith('timestamp(') else 1)):
            plan = ops.route_plan(value)
            self.assertEqual(plan['status'], 'HOLD_SATURATED')
            with self.assertRaisesRegex(ValueError, 'not ready'):
                ops.route_apply(value, plan, self.state)
            identity['service_revision'] = 'other'
            with self.assertRaisesRegex(ValueError, 'revision changed'):
                ops.route_plan(value)

    def test_disabled_policy_is_observation_only(self):
        self.value['routing']['enabled'] = False
        plan = ops.route_plan(self.value)
        self.assertEqual(plan['status'], 'OBSERVE_ONLY')
        with self.assertRaisesRegex(ValueError, 'disabled'): ops.route_apply(self.value, plan, self.state)
        self.assertFalse(self.state.exists())

    def test_stale_source_rejected_even_when_query_evaluation_is_fresh(self):
        def stale(base, expression, **_kwargs):
            return vector(NOW-31) if expression.startswith('timestamp(kv') else telemetry(base, expression)
        with patch.object(ops, 'query', side_effect=stale), self.assertRaisesRegex(ValueError, 'kv source observation expired'):
            ops.route_plan(self.value)

    def test_missing_metric_is_not_zero(self):
        empty = {'data': {'resultType': 'vector', 'result': []}}
        with patch.object(ops, 'query', return_value=empty), self.assertRaisesRegex(ValueError, 'exactly one'):
            ops.route_plan(self.value)

    def test_aggregate_cannot_hide_stale_samples(self):
        self.value['routing']['servers'][0]['queue_query'] = 'sum(queue)'
        with self.assertRaisesRegex(ValueError, 'raw metric selectors'): ops.route_plan(self.value)

    def test_different_model_revision_rejected(self):
        self.value['routing']['servers'][1]['model_revision'] = 'different'
        with self.assertRaisesRegex(ValueError, 'model revisions'): ops.route_plan(self.value)

    def test_live_model_change_rejected_even_when_registration_matches(self):
        with patch.object(ops, 'url_read', return_value={'data': [{'root': 'other/model'}]}):
            with self.assertRaisesRegex(ValueError, 'Live model root changed'): ops.route_plan(self.value)

    def test_drained_or_out_of_range_server_never_reenabled(self):
        self.current[('model', 'b')]['weight'] = 0
        with self.assertRaisesRegex(ValueError, 'weight outside'): ops.route_plan(self.value)
        self.current[('model', 'b')] = {'weight': 100, 'status': 'DRAIN'}
        with self.assertRaisesRegex(ValueError, 'down/draining'): ops.route_plan(self.value)

    def test_duplicate_server_rejected(self):
        self.value['routing']['servers'][1]['id'] = 'a'
        with self.assertRaisesRegex(ValueError, 'Duplicate'): ops.route_plan(self.value)

    def test_forged_weights_rejected_before_any_write(self):
        plan = ops.route_plan(self.value); plan['servers'][1]['weight'] = 1
        with self.assertRaisesRegex(ValueError, 'changed'): ops.route_apply(self.value, plan, self.state)
        self.assertFalse(self.state.exists())

    def test_config_change_and_expired_plan_rejected(self):
        plan = ops.route_plan(self.value); self.value['routing']['max_weight_delta'] = 20
        with self.assertRaisesRegex(ValueError, 'mismatch'): ops.route_apply(self.value, plan, self.state)
        plan = ops.route_plan(self.value); plan['created_at_epoch'] -= 20; plan['expires_at_epoch'] -= 20
        with self.assertRaisesRegex(ValueError, 'expired'): ops.route_apply(self.value, plan, self.state)

    def test_successful_readback_then_cooldown(self):
        def update(_socket, command):
            _, _, target, _, weight = command.split()
            backend, server = target.split('/'); self.current[(backend, server)]['weight'] = int(weight)
            return ''
        with patch.object(ops, 'haproxy', side_effect=update):
            result = ops.route_apply(self.value, ops.route_plan(self.value), self.state)
        self.assertEqual(result['status'], 'COMPLETE')
        self.assertEqual(self.current[('model', 'b')]['weight'], 90)
        with self.assertRaisesRegex(ValueError, 'cooldown'):
            ops.route_apply(self.value, ops.route_plan(self.value), self.state)

    def test_failed_readback_latches_and_prevents_retry(self):
        with patch.object(ops, 'haproxy', return_value=''), self.assertRaisesRegex(ValueError, 'readback'):
            ops.route_apply(self.value, ops.route_plan(self.value), self.state)
        self.assertEqual(ops.read(self.state)['status'], 'APPLYING')
        with self.assertRaisesRegex(ValueError, 'Interrupted'):
            ops.route_apply(self.value, ops.route_plan(self.value), self.state)


class MemoryAndAcquisitionTests(unittest.TestCase):
    def test_memory_reclaim_requires_explicit_target_and_policy(self):
        with self.assertRaisesRegex(ValueError, 'Unregistered'): ops.reclaim({}, 'x', 1024)
        with self.assertRaisesRegex(ValueError, 'not enabled'):
            ops.reclaim({'memory_targets': {'x': {'allow_reclaim': False}}}, 'x', 1024)

    def test_memory_reclaim_rejects_wrong_boot_and_root_cgroup(self):
        target = {'allow_reclaim': True, 'max_reclaim_bytes': 1024, 'boot_id': 'old', 'cgroup': '/sys/fs/cgroup'}
        value = {'memory_targets': {'x': target}}
        with self.assertRaisesRegex(ValueError, 'boot changed'): ops.reclaim(value, 'x', 1024)
        target['boot_id'] = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        with self.assertRaisesRegex(ValueError, 'non-root'): ops.reclaim(value, 'x', 1024)

    def test_native_rejects_changed_executable_and_preserves_literal_args(self):
        with tempfile.TemporaryDirectory() as temp:
            binary = Path(temp)/'prometheus'; binary.write_bytes(b'original'); binary.chmod(0o700)
            state = Path(temp)/'install.json'
            ops.write(state, {'schema': 'omc-ops-install/1', 'tools': {'prometheus': {
                'status': 'BINARIES_READY', 'executables': {'prometheus': str(binary)},
                'binary_sha256': {'prometheus': hashlib.sha256(b'original').hexdigest()}}}})
            argv, _ = ops.native_command('prometheus', ['$(do-not-execute)'], state)
            self.assertEqual(argv[-1], '$(do-not-execute)')
            binary.write_bytes(b'changed')
            with self.assertRaisesRegex(ValueError, 'changed'): ops.native_command('prometheus', [], state)

    def test_tar_path_traversal_rejected(self):
        import tarfile
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'bad.tar'
            with tarfile.open(path, 'w') as archive:
                member = tarfile.TarInfo('../outside'); member.size = 1
                archive.addfile(member, io.BytesIO(b'x'))
            with self.assertRaises(tarfile.FilterError): installer.untar(path, Path(temp)/'extract')
            self.assertFalse((Path(temp)/'outside').exists())


class LoopTests(unittest.TestCase):
    def test_disabled_model_routing_does_not_need_a_controller(self):
        self.assertEqual(ops.controller_ready({'routing': {'enabled': False, 'servers': []}})['status'], 'NOT_CONFIGURED')
        self.assertEqual(ops.controller_ready({'routing': {'enabled': True, 'servers': [{}]}})['status'], 'CONFIGURED')
        for policy in ({'enabled': True, 'servers': []}, {'enabled': 'false', 'servers': []},
                       {'enabled': False, 'servers': None}):
            with self.assertRaises(ValueError):
                ops.controller_ready({'routing': policy})

    def setUp(self):
        self.snapshot = {'observed_at_epoch': NOW, 'endpoints': {'prometheus': {'status': 'HEALTHY'}}, 'memory': {}}
        self.enterContext(patch.object(ops, 'inspect', side_effect=lambda _: copy.deepcopy(self.snapshot)))
        self.value = configuration()
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.directory)/'routing.json'

    def test_unhealthy_dependency_blocks_actions_and_stops_at_three(self):
        self.snapshot['endpoints']['prometheus']['status'] = 'UNAVAILABLE'
        state = {}
        with patch.object(ops, 'route_apply') as apply:
            for _ in range(3): state = ops.loop_step(self.value, state, self.path, apply=True)
        apply.assert_not_called()
        self.assertEqual(state['status'], 'STOPPED_CONSECUTIVE_FAILURES')
        self.assertEqual(state['consecutive_failures'], 3)

    def test_unregistered_models_are_observed_without_fabricated_actions(self):
        self.value['routing']['servers'] = []
        with patch.object(ops, 'route_apply') as apply:
            state = ops.loop_step(self.value, {}, self.path, apply=True)
        apply.assert_not_called()
        self.assertEqual(state['decision']['action'], 'OBSERVE_ONLY')
        self.assertEqual(state['status'], 'OBSERVED')

    def test_healthy_iteration_resets_failures_and_bounds_history(self):
        self.value['routing']['servers'] = []
        state = ops.loop_step(self.value, {'consecutive_failures': 2, 'history': [{}]*64}, self.path)
        self.assertEqual(state['consecutive_failures'], 0)
        self.assertEqual(len(state['history']), 64)

    def test_no_change_does_not_mutate_weights(self):
        plan = {'status': 'READY', 'servers': [{'before': 100, 'weight': 100}]}
        with patch.object(ops, 'route_plan', return_value=plan), patch.object(ops, 'route_apply') as apply:
            state = ops.loop_step(self.value, {}, self.path, apply=True)
        self.assertEqual(state['decision']['action'], 'NO_CHANGE')
        apply.assert_not_called()

    def test_interrupted_update_is_not_automatically_cleared(self):
        ops.write(self.path, {'status': 'APPLYING'})
        with patch.object(ops, 'route_plan', return_value={'status': 'READY'}):
            state = ops.loop_step(self.value, {}, self.path, apply=True)
        self.assertEqual(state['status'], 'DEGRADED')
        self.assertEqual(ops.read(self.path)['status'], 'APPLYING')


class NativeRoutingIntegrationTests(unittest.TestCase):
    def test_real_http_queries_and_haproxy_weight_readback(self):
        self.exercise_proxy(resource_mode=False)

    def test_service_pressure_through_real_proxy(self):
        self.exercise_proxy(resource_mode=True)

    def exercise_proxy(self, resource_mode):
        if ops.installation()['tools'].get('haproxy', {}).get('status') != 'BINARIES_READY':
            self.skipTest('Optional integration requires the acquired HAProxy binary')

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parts = urlsplit(self.path)
                if parts.path == '/v1/models': body = {'data': [{'root': 'test/model', 'id': 'alias'}]}
                elif parts.path == '/identity': body = {'service_uid': 'service:render', 'service_revision': 'build-7'}
                elif parts.path == '/api/v1/query':
                    parameters = parse_qs(parts.query); expression = parameters['query'][0]
                    stamp = float(parameters['time'][0])
                    if expression.startswith('timestamp('): number = stamp-1
                    elif expression.startswith('queue'): number = 0 if '"a"' in expression else 20
                    else: number = 0.1 if '"a"' in expression else 0.8
                    body = vector(number, stamp)
                else: body = {'status': 'ok'}
                raw = json.dumps(body).encode(); self.send_response(200)
                self.send_header('Content-Length', str(len(raw))); self.end_headers()
                try: self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    if parts.path != '/health': raise
            def log_message(self, *_): pass

        server = HTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
        process = None
        try:
            with tempfile.TemporaryDirectory() as temp:
                # UNIX socket names have a kernel length limit. Managed scratch
                # may have a long absolute path; relative names use the same files.
                import os
                base = Path(os.path.relpath(temp)); control = base/'admin.sock'; frontend = base/'http.sock'
                socket_base = Path('/proc/self/cwd')/base
                configuration_path = base/'haproxy.cfg'
                configuration_path.write_text(f'''global
    nbthread 1
    stats socket {socket_base/'admin.sock'} mode 600 level admin
defaults
    mode http
    timeout connect 1s
    timeout client 2s
    timeout server 2s
frontend fixture
    bind {socket_base/'http.sock'}
    default_backend model
backend model
    option httpchk GET /health
    server a 127.0.0.1:{server.server_port} check inter 100ms rise 1 fall 1 weight 100
    server b 127.0.0.1:{server.server_port} check inter 100ms rise 1 fall 1 weight 100
''')
                command, env = ops.native_command('haproxy', ['-db', '-f', str(configuration_path)])
                process = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                deadline = time.monotonic()+5
                while not control.exists() and time.monotonic() < deadline and process.poll() is None:
                    threading.Event().wait(0.05)
                self.assertTrue(control.exists(), process.stderr.read(4096).decode(errors='replace')
                                if process.poll() is not None else 'HAProxy did not expose its control socket')
                value = resource_configuration() if resource_mode else configuration()
                value['prometheus'] = f'http://127.0.0.1:{server.server_port}'
                value['routing']['socket'] = str(control)
                for row in value['routing']['servers']:
                    row['identity_url'] = value['prometheus']+('/identity' if resource_mode else '/v1/models')
                plan = ops.route_plan(value)
                self.assertEqual(plan['servers'][1]['weight'], 90)
                result = ops.route_apply(value, plan, base/'routing.json')
                self.assertEqual(result['status'], 'COMPLETE')
                self.assertEqual(ops.weights(str(control))[('model', 'b')]['weight'], 90)
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(3); client.connect(str(frontend))
                    client.sendall(b'GET /health HTTP/1.0\r\n\r\n')
                    self.assertIn(b'200 OK', client.recv(4096))
        finally:
            if process is not None:
                process.terminate(); process.wait(timeout=5); process.stderr.close()
            server.shutdown(); server.server_close(); worker.join(timeout=2)


if __name__ == '__main__': unittest.main()
