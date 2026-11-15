/** Explicit managed integration run; ordinary unit discovery does not start a
 * HOH host or a native SQLite writer. See CONTINUOUS_TOOL_GROWTH.md. */
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, rm, readdir, stat, readFile, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { performance } from 'node:perf_hooks';
import { ROOT, readJson, publish, sha, loadAdaptive } from '../scripts/request_runtime.mjs';

const run = promisify(execFile);
const candidatePath = join(ROOT, 'examples/continuous-tools/triad-roles.json');

test('real HOH accepted turns use persisted native HSWM feedback in the next process', {
  skip: process.env.OMC_REQUEST_INTEGRATION !== '1', timeout: 120000,
}, async () => {
  const root = await mkdtemp(join(tmpdir(), 'omc-request-integration-'));
  const directory = join(root, 'host'), candidate = await readJson(candidatePath);
  const cli = async (action, path) => {
    const started = performance.now();
    const { stdout } = await run(process.execPath, [join(ROOT, 'scripts/request_hoh.mjs'), action,
      '--directory', directory, ...(path ? ['--input', path] : []),
      ...(action === 'init' && process.env.OMC_REQUEST_REBALANCE_CONFIG
        ? ['--rebalance-config', process.env.OMC_REQUEST_REBALANCE_CONFIG] : [])],
    { cwd: ROOT, timeout: 25000, maxBuffer: 131072, env: { ...process.env, TSX_DISABLE_CACHE: '1' } });
    return { ...JSON.parse(stdout), processElapsedMs: performance.now() - started };
  };
  const request = async (id, extras = {}) => {
    const path = join(root, id + '.json');
    await publish(path, { requestId: id, toolId: candidate.id, message: '입운구 삼단 구조의 원문 순서를 조회해줘', ...extras });
    return cli('submit', path);
  };
  try {
    await cli('init', candidatePath);
    const first = await request('first'), second = await request('second'), third = await request('third');
    assert.deepEqual(first.execution.answers, candidate.expected);
    assert.equal(first.execution.route, 'query');
    assert.equal(second.execution.route, 'reuse');
    assert.equal(third.execution.route, 'reuse');
    for (const result of [first, second, third]) {
      assert.equal(result.turn.status, 'SUCCEEDED');
      assert.equal(result.execution.modelCalls, 0);
      assert.equal(result.execution.feedback.learningStatus, 'WEIGHTS_UPDATED');
      assert.equal(result.execution.leafCalls, 1);
    }
    const selected = third.execution.selected;
    const learned = second.execution.modelAfter.find(row => row.uid === selected.uid);
    assert(learned && learned.revision > 0);
    assert.equal(selected.revision, learned.revision);
    assert.equal(selected.digest, learned.digest);
    assert.deepEqual(third.execution.modelBefore, second.execution.modelAfter);
    assert.deepEqual(first.execution.binding, second.execution.binding);
    assert.equal(first.execution.hostFingerprint, first.turn.fingerprint);
    const inspection = await cli('inspect', join(root, 'third.json'));
    assert(inspection.modelChanged, 'A changed model, not only a feedback record, is required');
    assert(inspection.learnedModel.model.n > inspection.selectedModel.model.n);
    assert.equal(inspection.learnedModel.lastOutcome, inspection.outcome.uid);
    assert.equal(inspection.outcome.payload.source, third.execution.feedback.source);
    assert.deepEqual(inspection.selected, selected);
    // Re-deliver the same feedback through the existing native owner API, then
    // reopen from a separate process. No extra revision/event may be produced.
    const runtimeDir = join(directory, 'runtime', sha('omc-local-operator'));
    const nativePath = join(runtimeDir, sha(JSON.stringify(candidate)), third.execution.pin.implementationSha256, 'adaptive.sqlite3');
    const api = await loadAdaptive(join(ROOT, '../HSWM')), { Effect } = api;
    const { program } = await import('../scripts/request_runtime.mjs');
    await Effect.runPromise(Effect.scoped(Effect.gen(function* () {
      const native = yield* api.makeAdaptiveRuntime(program(candidate, join(ROOT, '../HSWM'),
        third.execution.pin.implementationSha256), ROOT);
      yield* native.feedback(third.execution.episodeId, true, third.execution.feedback.source);
    }).pipe(Effect.provide(api.makeAdaptiveStoreSqliteLayer(nativePath)))));
    const repeatedFeedback = await cli('inspect', join(root, 'third.json'));
    const stable = ({ processElapsedMs, ...value }) => value;
    assert.deepEqual(stable(repeatedFeedback), stable(inspection));
    assert.deepEqual(inspection.placement, third.placement);
    if (process.env.OMC_REQUEST_REBALANCE_CONFIG) {
      assert.equal(first.placement.planner_calls, 1);
      assert.equal(first.placement.execution_authority, false);
      assert.equal(second.placement.planner_calls, 0);
      assert.equal(second.placement.subprocess_calls, 0);
    }
    const replay = await request('third');
    assert.equal(replay.replayed, true); assert.equal(replay.execution, null);
    assert.deepEqual(replay.response, third.response);
    await assert.rejects(request('third', { message: 'Changed input' }));
    await assert.rejects(request('unknown', { toolId: 'not-admitted' }));
    await assert.rejects(request('builtin', { message: '메모 저장 권한검사|저장 금지' }));

    const configPath = join(directory, 'request-config.json'), config = await readJson(configPath);
    const changedConfig = structuredClone(config);
    changedConfig.capabilities[candidate.id].description = 'Unadmitted program edit';
    await publish(configPath, changedConfig);
    await assert.rejects(request('unadmitted-edit'), /canonical admission/);
    await publish(configPath, config);
    const eventPath = join(directory, 'capabilities', '000001.json'), eventBytes = await readFile(eventPath);
    const changedEvent = JSON.parse(eventBytes);
    changedEvent.payload.data.candidate.description = 'Corrupt journal';
    await writeFile(eventPath, JSON.stringify(changedEvent));
    await assert.rejects(request('corrupt-catalog'), /Payload binding changed/);
    await writeFile(eventPath, eventBytes);
    await publish(configPath, { ...config, access: { ...config.access, expiresAt: 0 } });
    await assert.rejects(request('expired'), /expired/);
    await publish(configPath, config);

    const other = join(ROOT, 'examples/continuous-tools/hoh-evidence.json');
    const admission = await cli('admit', other);
    assert.equal(admission.capabilities, 2);
    const secondTool = await readJson(other);
    const newTool = await request('growth', { toolId: secondTool.id });
    assert.deepEqual(newTool.execution.answers, secondTool.expected);
    await assert.rejects(request('third', { toolId: secondTool.id }));
    const batchPath = join(root, 'batch.json');
    await publish(batchPath, ['resident-first', 'resident-second'].map(requestId =>
      ({ requestId, toolId: candidate.id, message: '삼단 순서를 다시 조회해줘' })));
    const batch = await cli('batch', batchPath);
    assert.equal(batch.results.length, 2);
    for (const result of batch.results) {
      assert.equal(result.execution.route, 'reuse');
      assert.equal(result.execution.feedback.learningStatus, 'WEIGHTS_UPDATED');
    }
    assert.deepEqual(batch.results[1].execution.modelBefore, batch.results[0].execution.modelAfter);

    const sizes = async path => {
      const info = await stat(path); if (info.isFile()) return info.size;
      let total = 0; for (const name of await readdir(path)) total += await sizes(join(path, name)); return total;
    };
    const runtimeBytes = await sizes(runtimeDir);
    assert(runtimeBytes < 16777216);
    await cli('revoke');
    await assert.rejects(request('revoked'), /revoked/);
    const report = { status: 'PASS', scope: 'LOCAL_HOH_NATIVE_ADAPTIVE_QUERY',
      coldMs: first.elapsedMs, warmMs: [second.elapsedMs, third.elapsedMs],
      processColdMs: first.processElapsedMs, processWarmMs: [second.processElapsedMs, third.processElapsedMs],
      residentRequestMs: batch.results.map(result => result.elapsedMs),
      nativeLeafSeconds: [first, second, third].map(result => result.execution.nativeCost.leaf_execution_seconds),
      selectedFromPersistedRevision: selected, capabilities: admission.capabilities, runtimeBytes,
      canonicalTool: first.execution.binding, hostFingerprint: first.turn.fingerprint,
      learnedModel: inspection.learnedModel, outcomeRef: inspection.outcome.uid, repeatedFeedback: 'NO_CHANGE',
      placement: [first.placement, second.placement, third.placement],
      modelCalls: 0, fleetMigration: 'NOT_EXERCISED', canonicalSemanticWeight: 'NOT_EXERCISED' };
    if (process.env.OMC_REQUEST_EVIDENCE) await publish(process.env.OMC_REQUEST_EVIDENCE, report);
    console.log(JSON.stringify(report));
  } finally { await rm(root, { recursive: true, force: true }); }
});
