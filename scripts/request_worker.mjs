#!/usr/bin/env node
/** Fixed worker used only by the HSWM request program; no arbitrary commands. */
import assert from 'node:assert/strict';
import { inputPin, cached, publish, jsonSha } from './request_runtime.mjs';
import { placementCheck } from './request_placement.mjs';

try {
  const [mode, checkout, capability] = process.argv.slice(2);
  assert(['query', 'reuse'].includes(mode) && checkout && /^[0-9a-f]{64}$/.test(capability));
  let raw = '';
  for await (const bytes of process.stdin) { raw += bytes; assert(Buffer.byteLength(raw) <= 65536, 'Request too large'); }
  const payload = JSON.parse(raw), task = JSON.parse(payload.task);
  assert.equal(jsonSha(task.candidate), capability, 'Capability changed');
  const before = await inputPin(task.candidate, checkout);
  assert.equal(before.key, task.pin.key, 'Request input drift');
  let result;
  if (mode === 'reuse') {
    result = await cached(task.cachePath, before, task.candidate);
    assert(result, 'Cache expired or unavailable');
  } else {
    const { evaluate } = await import('./continuous_tools.mjs');
    result = await evaluate(task.candidate.sparql, checkout);
    assert.deepEqual(result.answers, task.candidate.expected, 'Query contract mismatch');
  }
  const placement = task.placementConfig
    ? await placementCheck(task.placementConfig, task.placementGate, before.key)
    : { status: 'NOT_CONFIGURED', planner_calls: 0, execution_authority: false };
  assert.equal((await inputPin(task.candidate, checkout)).key, before.key, 'Source changed while reading');
  if (mode === 'query') await publish(task.cachePath, { key: before.key, digest: jsonSha(result), result, expiresAt: Date.now() + 300000 });
  process.stdout.write(JSON.stringify({ ...result, inputKey: before.key, route: mode, placement }));
} catch (error) { process.stderr.write(String(error.message)); process.exitCode = 1; }
