import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { cached, inputPin, jsonSha, program, publish, readJson, sha, ROOT } from '../scripts/request_runtime.mjs';
import { placementCheck } from '../scripts/request_placement.mjs';

const checkout = join(ROOT, '../HSWM');
const candidate = await readJson(join(ROOT, 'examples/continuous-tools/triad-roles.json'));

test('source pins cover worker meaning; old implementation cannot share a learned program', async () => {
  const pin = await inputPin(candidate, checkout);
  assert.match(pin.key, /^[0-9a-f]{64}$/);
  const changed = structuredClone(candidate); changed.origin.sourceSha256 = '0'.repeat(64);
  await assert.rejects(inputPin(changed, checkout), /source drift/);
  assert.notEqual(program(candidate, checkout, 'a'.repeat(64)).graph_id,
    program(candidate, checkout, 'b'.repeat(64)).graph_id);
});

test('existing HSWM program contract admits the bounded routes and gates reuse', async () => {
  const native = await import(pathToFileURL(join(checkout, 'src/hswm/effect-runtime/dist/adaptive-domain.js')));
  const spec = program(candidate, checkout, 'a'.repeat(64));
  const parsed = native.validateProgram(spec);
  assert.equal(parsed._tag, 'Right', JSON.stringify(parsed));
  const guard = spec.relations.find(row => row.uid === 'reuse').guard;
  assert.equal(native.evaluateGuard(guard, { cache: 'COLD' }), 'FALSE');
  assert.equal(native.evaluateGuard(guard, { cache: 'WARM' }), 'TRUE');
  assert.equal(native.evaluateGuard(guard, {}), 'UNKNOWN');
});

test('cached answers require exact content, unexpired TTL and current pins', async () => {
  const root = await mkdtemp(join(tmpdir(), 'omc-request-cache-'));
  try {
    const path = join(root, 'cache.json'), result = { answers: candidate.expected };
    const value = { key: 'a', expiresAt: 301000, result, digest: jsonSha(result) };
    await publish(path, value);
    assert.deepEqual(await cached(path, { key: 'a' }, candidate, 1000), result);
    assert.equal(await cached(path, { key: 'b' }, candidate, 1000), null);
    assert.equal(await cached(path, { key: 'a' }, candidate, 301000), null);
    await publish(path, { ...value, digest: 'corrupt' });
    await assert.rejects(cached(path, { key: 'a' }, candidate, 1000), /digest mismatch/);
    const wrong = { answers: [{ role: 'invented' }] };
    await publish(path, { ...value, result: wrong, digest: jsonSha(wrong) });
    await assert.rejects(cached(path, { key: 'a' }, candidate, 1000), /capability contract/);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('unchanged placement inputs avoid Python startup; changes wait for cooldown', async () => {
  const root = await mkdtemp(join(tmpdir(), 'omc-request-gate-'));
  try {
    const config = {}, inputBytes = {}, revision = 'a'.repeat(64);
    for (const key of ['registry', 'state', 'observations']) {
      config[key] = join(root, key + '.json');
      await publish(config[key], {}); inputBytes[key] = sha('{}');
    }
    const path = join(root, 'config.json'), state = join(root, 'gate.json');
    await publish(path, config);
    await publish(state, { schema: 'omc-request-rebalance-gate/1', checked_at: 1000, pressure: false,
      plan_status: 'HOLD', capability_revision: revision, input_bytes: inputBytes });
    const result = await placementCheck(path, state, revision, undefined, 1200);
    assert.equal(result.subprocess_calls, 0);
    assert.equal(result.planner_calls, 0);
    assert.equal(result.pending_change, false);
    assert.equal(result.execution_authority, false);
    await publish(config.observations, { changed: true });
    const changed = await placementCheck(path, state, revision, undefined, 1001);
    assert.equal(changed.pending_change, true); assert.equal(changed.subprocess_calls, 0);
    await assert.rejects(placementCheck(path, state, revision, undefined, 999), /clock moved backwards/);
  } finally { await rm(root, { recursive: true, force: true }); }
});
