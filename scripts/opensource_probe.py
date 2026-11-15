#!/usr/bin/env python3
"""Bounded checks of pinned upstream mechanisms; never a cloud efficacy benchmark."""
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import json
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def pinned(model, project, suffix):
    source = next(n for n in model['nodes'] if n.get('project') == project and n['type'] == 'SOURCE')
    pin = next(f for f in source['files'] if f['path'].endswith(suffix))
    path = (ROOT / pin['path']).resolve()
    assert path.is_relative_to(ROOT / '.local/opensource-validation')
    raw = path.read_bytes()
    assert len(raw) == pin['bytes'] and digest(raw) == pin['sha256']
    return path, {'project': project, 'commit': source['commit'], 'file': pin['path'], 'sha256': pin['sha256']}


def goodput_probe(model):
    import numpy as np
    path, pin = pinned(model, 'adaptdl', '/adaptdl/adaptdl/goodput.py')
    spec = importlib.util.spec_from_file_location('upstream_goodput', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    perf = [0.05, 0.002, 0.1, 0.03, 0.02, 0.01, 1.5]
    grad = [1.0, 64.0]
    goodput = module.GoodputFunction(module.PerfParams(*perf), module.GradParams(*grad), 16)
    rows = []
    for nodes, replicas in [(1, 1), (1, 2), (1, 4), (2, 4)]:
        value, atomic, accum = goodput.optimize(nodes, replicas, max_batch_size=256,
                                                atomic_bsz_range=(1, 64), accumulation=True)
        value, atomic, accum = float(value), int(atomic), int(accum)
        assert 1 <= atomic <= 64 and 16 <= atomic * replicas * (accum + 1) <= 256
        assert np.isclose(value, goodput(nodes, replicas, atomic, accum))
        fixed = float(goodput(nodes, replicas, 16, 0))
        # Finite independent enumeration checks this small domain, not general optimality.
        candidates = [(float(goodput(nodes, replicas, a, k)), a, k)
                      for a in range(1, 65) for k in range(16)
                      if 16 <= a * replicas * (k + 1) <= 256]
        oracle = max(candidates)
        assert value >= fixed and value <= oracle[0] * (1 + 1e-12)
        rows.append({'nodes': nodes, 'replicas': replicas, 'atomicBatch': atomic,
                     'accumulationSteps': accum, 'predictedGoodput': value,
                     'fixedAtomic16Goodput': fixed, 'finiteOracleGoodput': oracle[0],
                     'oracleConfigurations': len(candidates)})
    compatible = {'id': 'pollux-goodput', 'result': 'PASS',
                  'scope': 'SYNTHETIC_GOODPUT_MODEL_ONLY', 'source': pin,
                  'input': {'perfParams': perf, 'gradParams': grad, 'initialBatch': 16,
                            'maxBatch': 256, 'atomicRange': [1, 64], 'accumulation': True},
                  'rows': rows, 'performanceMeasuredOnGpu': False}
    try:
        goodput.optimize(1, 1, max_batch_size=256, atomic_bsz_range=(1, 64), accumulation=False)
    except AttributeError as error:
        assert "int" in str(error) and "numpy" in str(error)
        compatibility = {'id': 'pollux-numpy-compatibility', 'result': 'COMPATIBILITY_FAILURE',
                         'scope': 'MODERN_NUMPY_NO_ACCUMULATION_BRANCH', 'source': pin,
                         'errorType': type(error).__name__, 'error': str(error)}
    else:
        raise AssertionError('Pinned legacy np.int incompatibility no longer reproduced; review environment')
    return [compatible, compatibility]


async def mcp_probe(model):
    import anyio
    import mcp.types as types
    from mcp.server import Server
    from mcp.server.lowlevel import NotificationOptions
    import mcp.shared.memory as memory

    _, pin = pinned(model, 'mcp', '/src/mcp/shared/memory.py')
    assert importlib.metadata.version('mcp') == '1.26.0'
    assert digest(Path(memory.__file__).read_bytes()) == pin['sha256'], 'Installed SDK source differs'

    class DynamicServer(Server):
        def create_initialization_options(self, **kwargs):
            return super().create_initialization_options(
                notification_options=NotificationOptions(tools_changed=True), **kwargs)

    server = DynamicServer('omc-local-discovery-probe')
    installed = False
    notifications = []
    changed = anyio.Event()
    integer = {'type': 'object', 'properties': {'n': {'type': 'integer'}},
               'required': ['n'], 'additionalProperties': False}

    @server.list_tools()
    async def list_tools():
        result = [types.Tool(name='install_square', inputSchema={'type': 'object', 'properties': {}})]
        if installed:
            result.append(types.Tool(name='square', inputSchema=integer))
        return result

    @server.call_tool()
    async def call_tool(name, arguments):
        nonlocal installed
        if name == 'install_square':
            installed = True
            await server.request_context.session.send_tool_list_changed()
            return [types.TextContent(type='text', text='registered')]
        if name == 'square' and installed:
            return [types.TextContent(type='text', text=str(arguments['n'] ** 2))]
        raise ValueError('Unknown or unavailable tool')

    async def message_handler(message):
        if isinstance(message, Exception):
            raise message
        if isinstance(message, types.ServerNotification):
            notifications.append(message.root.method)
            if isinstance(message.root, types.ToolListChangedNotification):
                changed.set()

    with anyio.fail_after(10):
        async with memory.create_connected_server_and_client_session(
            server, message_handler=message_handler, raise_exceptions=True
        ) as client:
            before = [tool.name for tool in (await client.list_tools()).tools]
            absent = await client.call_tool('square', {'n': 4})
            assert absent.isError
            registration = await client.call_tool('install_square', {})
            assert not registration.isError
            await changed.wait()
            after = [tool.name for tool in (await client.list_tools()).tools]
            answer = await client.call_tool('square', {'n': 4})
            invalid = await client.call_tool('square', {'n': 'invalid'})
            assert before == ['install_square'] and after == ['install_square', 'square']
            assert not answer.isError and answer.content[0].text == '16'
            assert invalid.isError
    return {'id': 'mcp-discovery', 'result': 'PASS', 'scope': 'IN_MEMORY_PROTOCOL_ONLY',
            'source': pin, 'transport': 'anyio memory streams', 'catalogBefore': before,
            'catalogAfter': after, 'notifications': notifications, 'callOutput': '16',
            'unknownToolRejected': absent.isError, 'invalidArgumentRejected': invalid.isError,
            'llmGeneratedTool': False, 'serverRestarted': False, 'externalNetworkUsed': False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='New observation file; refuses overwrite')
    args = parser.parse_args()
    if args.output.exists():
        parser.error('Output exists; retain the old observation and choose a new path')
    model = json.loads((ROOT / 'graph/opensource-validation.json').read_text())
    print('Checking pinned Pollux goodput code...', file=sys.stderr, flush=True)
    checks = goodput_probe(model)
    print('Checking MCP dynamic discovery...', file=sys.stderr, flush=True)
    import anyio
    checks.append(anyio.run(mcp_probe, model))
    result = {'schema': 'omc-opensource-probe/1', 'observedAt': datetime.now(timezone.utc).isoformat(),
              'runnerSha256': digest(Path(__file__).read_bytes()),
              'environment': {'python': sys.version, 'platform': platform.platform(),
                              'packages': sorted([{'name': d.metadata['Name'], 'version': d.version}
                                                  for d in importlib.metadata.distributions()], key=lambda d: d['name'].lower())},
              'checks': checks, 'cloudEfficacy': 'NOT_EVALUATED'}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open('x') as output:
        json.dump(result, output, ensure_ascii=False, indent=2)
        output.write('\n')
    print(json.dumps({'output': str(args.output), 'checks': [{k: c[k] for k in ['id', 'result', 'scope']} for c in checks]}))


if __name__ == '__main__':
    main()
