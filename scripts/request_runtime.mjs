#!/usr/bin/env node
/** Bounded local OMC query execution. The native HSWM adaptive interpreter owns
 * route selection, observed costs, outcome-bound updates and durable revisions.
 * This is query-route adaptation, not canonical Semantic Weight or fleet control.
 */
import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { createRequire } from 'node:module';
import { mkdir, readFile, realpath, lstat, open, rename, rm } from 'node:fs/promises';
import { join, resolve, relative, isAbsolute } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { performance } from 'node:perf_hooks';

export const ROOT = resolve(fileURLToPath(new URL('..', import.meta.url)));
export const sha = value => createHash('sha256').update(value).digest('hex');
export const jsonSha = value => sha(JSON.stringify(value));
export const validId = value => typeof value === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(value);
const WORKER = join(ROOT, 'scripts/request_worker.mjs');
const MAX_STATE_BYTES = 16 * 1024 * 1024;

export async function readJson(path, max = 1048576) {
  const info = await lstat(path);
  assert(info.isFile() && info.size <= max, 'Expected bounded regular JSON file');
  const raw = await readFile(path); assert(raw.length <= max, 'JSON grew beyond bound');
  return JSON.parse(raw.toString('utf8'));
}

export async function publish(path, value) {
  const raw = JSON.stringify(value); assert(Buffer.byteLength(raw) <= 131072, 'Output exceeds bound');
  const temp = `${path}.pending-${randomUUID()}`;
  const file = await open(temp, 'wx', 0o600);
  try {
    try { await file.writeFile(raw); await file.sync(); } finally { await file.close(); }
    await rename(temp, path);
    const parent = await open(resolve(path, '..'), 'r');
    try { await parent.sync(); } finally { await parent.close(); }
  } finally { await rm(temp, { force: true }); }
}

async function source(root, path) {
  assert(typeof path === 'string' && !isAbsolute(path), 'Relative source required');
  const target = resolve(root, path), rel = relative(root, await realpath(target));
  assert(rel !== '..' && !rel.startsWith('../') && !isAbsolute(rel), 'Source escapes owner');
  const info = await lstat(target);
  assert(info.isFile() && info.size <= 1048576, 'Source exceeds regular-file budget');
  const raw = await readFile(target); assert(raw.length <= 1048576);
  return raw;
}

/** Recheck bytes/authority at the read boundary. No graph compilation or SHACL
 * on unchanged requests; a changed valid model receives a different cache key.
 */
export async function inputPin(candidate, checkout) {
  assert(validId(candidate.id) && candidate.origin.authority === 'AI_AUTHORED', 'Invalid capability');
  assert(typeof candidate.sparql === 'string' && candidate.sparql.length <= 8192);
  assert(Array.isArray(candidate.expected) && candidate.expected.length > 0);
  assert.equal(sha(await source(ROOT, candidate.origin.sourcePath)), candidate.origin.sourceSha256, 'Capability source drift');
  const modelRaw = await source(ROOT, 'graph/continuous-tool-growth.json');
  const model = JSON.parse(modelRaw), sources = [];
  for (const node of model.nodes.filter(n => n.type === 'SOURCE')) {
    const digest = sha(await source(ROOT, node.path));
    assert.equal(digest, node.sha256, `Graph source drift: ${node.path}`);
    sources.push([node.uid, node.path, digest]);
  }
  const runtime = join(checkout, 'src/hswm/effect-runtime');
  const implementation = [];
  for (const path of ['scripts/continuous_tools.mjs', 'scripts/continuous_tool_graph.mjs',
    'scripts/request_runtime.mjs', 'scripts/request_hoh.mjs', 'scripts/request_worker.mjs',
    'scripts/request_placement.mjs', 'scripts/request_rebalance.py', 'scripts/rebalance.py',
    'scripts/placement.py', 'graph/continuous-tool-growth.shacl.ttl'])
    implementation.push([path, sha(await source(ROOT, path))]);
  for (const path of ['package-lock.json', 'dist/adaptive-runtime.js', 'dist/adaptive-domain.js',
    'dist/adaptive-store.js', 'dist/adaptive-executor.js', 'dist/adaptive-observation.js', 'dist/effect-bounded-subprocess.js',
    'dist/canonical-atom-v2-domain.js', 'dist/canonical-atom-v2-state-journal.js',
    'dist/canonical-atom-v2-content.js', 'dist/canonical-atom-v2-content-bound.js', 'dist/canonical-atom-v2-schema.js',
    'dist/canonical-atom-v2-rdf-projection.js', 'dist/native-kg-standards.js'])
    implementation.push([path, sha(await readFile(join(runtime, path)))]);
  return { key: jsonSha({ candidate, model: sha(modelRaw), sources, implementation }),
    implementationSha256: jsonSha(implementation), modelSha256: sha(modelRaw), sourceCount: sources.length };
}

export async function cached(path, pin, candidate, now = Date.now()) {
  try {
    const value = await readJson(path, 131072);
    if (value.key !== pin.key || !Number.isSafeInteger(value.expiresAt) || value.expiresAt <= now
      || value.expiresAt > now + 300001) return null;
    assert.deepEqual(value.result.answers, candidate.expected, 'Cached answer does not match capability contract');
    assert.equal(value.digest, jsonSha(value.result), 'Cached result digest mismatch');
    return value.result;
  } catch (error) { if (error.code === 'ENOENT') return null; throw error; }
}

export async function loadCanonical(checkout) {
  const runtime = resolve(checkout, 'src/hswm/effect-runtime');
  const load = name => import(pathToFileURL(join(runtime, 'dist', `${name}.js`)));
  const [domain, journal, content, bound, projection, schema, standards] = await Promise.all([
    'canonical-atom-v2-domain', 'canonical-atom-v2-state-journal',
    'canonical-atom-v2-content', 'canonical-atom-v2-content-bound',
    'canonical-atom-v2-rdf-projection', 'canonical-atom-v2-schema', 'native-kg-standards',
  ].map(load));
  return { domain, journal, content, bound, projection, schema, standards };
}

export async function loadAdaptive(checkout) {
  const root = join(checkout, 'src/hswm/effect-runtime'), require = createRequire(join(root, 'package.json'));
  const EffectModule = require('effect');
  const load = name => import(pathToFileURL(join(root, 'dist', name + '.js')));
  const [runtime, store, process] = await Promise.all(['adaptive-runtime', 'adaptive-store', 'effect-bounded-subprocess'].map(load));
  return { ...EffectModule, ...runtime, ...store, ...process };
}

export function program(candidate, checkout, implementationRevision) {
  assert(/^[0-9a-f]{64}$/.test(implementationRevision), 'Reviewed implementation revision required');
  return { schema_version: 'hswm-adaptive-program/v1', graph_id: 'omc-request-' + jsonSha([candidate, implementationRevision]).slice(0, 32), root: 'route',
    context_domain: { cache: ['COLD', 'WARM'] },
    cells: [
      { cell_id: 'route', kind: 'router', owner: 'omc:request-query', input_type: 'text', output_type: 'text' },
      ...['query', 'reuse'].map(mode => ({ cell_id: mode, kind: 'command', owner: 'omc:request-query', input_type: 'text', output_type: 'text',
        argv: [process.execPath, '--max-old-space-size=256', WORKER, mode, checkout, jsonSha(candidate)] })),
    ],
    relations: [
      { uid: 'query', source: 'route', members: ['query'], reads: ['cache'], cost_hint: 2 },
      { uid: 'reuse', source: 'route', members: ['reuse'], reads: ['cache'], cost_hint: 0.05,
        guard: { op: 'eq', left: { role: 'context', field: 'cache' }, right: 'WARM' } },
    ],
  };
}

/** The selected tool is a registered exact capability; free-form chat text is
 * evidence only. It is never executable code or an arbitrary file/URL selector.
 */
export async function executeRequest({ directory, checkout, candidate, requestId, message, principal, binding, host, authorize,
  placementConfig = null, placementGate = null }) {
  const started = performance.now();
  assert(validId(requestId) && typeof principal === 'string' && principal.length <= 256 && principal.length > 0);
  assert(typeof message === 'string' && message.trim() && message.length <= 4000);
  assert(typeof authorize === 'function', 'An owner authorization check is required');
  assert(binding?.scope === 'LOCAL_CANONICAL_QUERY_CATALOG' && binding.key?.atomUid && binding.content);
  assert(host?.requestId === requestId && /^[0-9a-f]{64}$/.test(host.fingerprint), 'Accepted HOH request binding required');
  const root = resolve(directory), owner = sha(principal), capability = jsonSha(candidate);
  await authorize();
  await mkdir(root, { recursive: true, mode: 0o700 });
  assert.equal(await realpath(root), root, 'Direct runtime directory required');
  const pin = await inputPin(candidate, checkout);
  const directoryForTool = join(root, owner, capability, pin.implementationSha256);
  await mkdir(directoryForTool, { recursive: true, mode: 0o700 });
  assert.equal(await realpath(directoryForTool), directoryForTool, 'Direct capability directory required');
  const statePath = join(directoryForTool, 'adaptive.sqlite3'), cachePath = join(directoryForTool, 'answer.json');
  let stateBytes = 0;
  for (const suffix of ['', '-wal', '-shm']) {
    try {
      const info = await lstat(statePath + suffix);
      assert(info.isFile(), 'Regular native state files required'); stateBytes += info.size;
    }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
  }
  assert(stateBytes < MAX_STATE_BYTES, 'Request state capacity reached');
  const hit = await cached(cachePath, pin, candidate);
  const task = JSON.stringify({ candidate, pin, cachePath, requestId, message, principalHash: owner, binding, host,
    placementConfig, placementGate });
  const api = await loadAdaptive(checkout), { Effect, Layer, AdaptiveStore } = api;
  const spec = program(candidate, checkout, pin.implementationSha256), episodeId = 'omc:' + owner.slice(0, 32) + ':' + requestId;
  const run = Effect.gen(function* () {
    const runtime = yield* api.makeAdaptiveRuntime(spec, ROOT);
    const store = yield* AdaptiveStore;
    const relationRows = () => Effect.gen(function* () {
      const heads = yield* store.heads(spec.graph_id, 'relation');
      return yield* Effect.forEach(heads, head => store.getRevision(spec.graph_id, head.uid, head.revision));
    });
    const before = yield* relationRows();
    const episodes = yield* store.heads(spec.graph_id, 'episode');
    assert(episodes.length < 256 || episodes.some(row => row.uid === 'episode:' + episodeId), 'Request count budget reached');
    const old = episodes.find(row => row.uid === 'episode:' + episodeId);
    const prior = old ? yield* store.getRevision(spec.graph_id, old.uid, old.revision) : null;
    if (prior) assert.equal(prior.payload.intent.task, task, 'Request reused with changed input or source revision');
    const context = prior?.payload.intent.context ?? { cache: hit ? 'WARM' : 'COLD' };
    yield* Effect.promise(authorize);
    const episode = yield* runtime.run(task, context, { episodeId, budget: 12, maxCalls: 1, learn: true, exploration: 0 });
    assert.equal(episode.status === 'FEEDBACK_RECORDED' ? episode.result.status : episode.status, 'SUCCEEDED', 'Native query execution did not succeed');
    const output = JSON.parse(episode.result.output);
    assert.deepEqual(output.answers, candidate.expected, 'Outcome differs from exact capability contract');
    assert.equal(output.inputKey, pin.key, 'Execution input changed');
    const afterPin = yield* Effect.promise(() => inputPin(candidate, checkout));
    assert.equal(afterPin.key, pin.key, 'Source changed during execution');
    yield* Effect.promise(authorize);
    const feedbackSource = 'omc:exact-query-contract:' + jsonSha(output);
    const feedback = yield* runtime.feedback(episodeId, true, feedbackSource);
    const feedbackEvent = yield* store.getEvent(spec.graph_id, `${episodeId}:feedback`);
    const after = yield* relationRows();
    const selected = episode.visits.find(row => row.cell === 'route')?.selected_relation;
    assert(selected, 'Native route selection missing');
    return { answers: output.answers, graphId: spec.graph_id, episodeId, selected, binding,
      hostFingerprint: host.fingerprint, replayed: !!prior,
      route: output.route, cacheHit: output.route === 'reuse', pin, placement: output.placement,
      feedback: { source: feedbackSource, learningStatus: feedback.learning_status,
        eventId: feedbackEvent.eventId, produced: feedbackEvent.produced,
        meaning: 'EXACT_QUERY_CONTRACT_MATCH; not user satisfaction or causal credit' },
      modelBefore: before.map(modelRow),
      modelAfter: after.map(modelRow),
      leafCalls: episode.leaf_calls, modelCalls: 0, nativeCost: episode.cost_observation };
  });
  const result = await Effect.runPromise(Effect.scoped(run.pipe(Effect.provide(Layer.merge(
    api.makeAdaptiveStoreSqliteLayer(statePath), api.NodeBoundedSubprocessLive)))));
  return { ...result, elapsedMs: performance.now() - started, scope: 'LOCAL_HSWM_ADAPTIVE_QUERY_ROUTE; not canonical Semantic Weight or fleet migration' };
}

const modelRow = row => ({ uid: row.uid, revision: row.revision, digest: row.digest,
  model: row.payload.model, lastOutcome: row.payload.last_outcome ?? null });

/** Read back native atoms and their existing event contracts. This does not
 * create a second receipt store, initialize a program, or invoke feedback.
 */
export async function inspectRequest({ directory, checkout, candidate, requestId, principal, binding, fingerprint }) {
  assert(validId(requestId));
  const pin = await inputPin(candidate, checkout), owner = sha(principal);
  const root = join(resolve(directory), owner, jsonSha(candidate), pin.implementationSha256);
  assert.equal(await realpath(root), root, 'Direct capability directory required');
  const statePath = join(root, 'adaptive.sqlite3');
  const info = await lstat(statePath); assert(info.isFile() && info.size < MAX_STATE_BYTES, 'Missing bounded native state');
  const api = await loadAdaptive(checkout), { Effect, AdaptiveStore } = api;
  const spec = program(candidate, checkout, pin.implementationSha256), episodeId = 'omc:' + owner.slice(0, 32) + ':' + requestId;
  return Effect.runPromise(Effect.scoped(Effect.gen(function* () {
    const store = yield* AdaptiveStore;
    const latest = uid => Effect.gen(function* () {
      const head = yield* store.head(spec.graph_id, uid);
      return yield* store.getRevision(spec.graph_id, uid, head.revision);
    });
    const episode = yield* latest('episode:' + episodeId), value = episode.payload;
    const task = JSON.parse(value.intent.task);
    assert.deepEqual(task.binding, binding, 'Execution refers to another admitted capability');
    assert.equal(task.host.fingerprint, fingerprint, 'Execution refers to another accepted HOH turn');
    assert.equal(task.pin.key, pin.key, 'Execution source revision differs');
    assert.equal(task.principalHash, owner);
    const selected = value.visits?.find(row => row.cell === 'route')?.selected_relation;
    assert(selected, 'Execution did not select a route');
    const original = yield* store.getRevision(spec.graph_id, selected.uid, selected.revision);
    assert.equal(original.digest, selected.digest, 'Selection revision mismatch');
    const result = { graphId: spec.graph_id, episodeId, status: value.status, resultStatus: value.result?.status,
      binding, hostFingerprint: fingerprint, selected, selectedModel: modelRow(original),
      nativeCost: value.cost_observation, learningStatus: value.learning_status ?? 'NO_FEEDBACK',
      placement: value.result?.status === 'SUCCEEDED' ? JSON.parse(value.result.output).placement : null };
    if (!value.feedback) return result;
    const event = yield* store.getEvent(spec.graph_id, `${episodeId}:feedback`);
    const outcome = yield* latest(`feedback:${episodeId}`);
    assert.equal(outcome.payload.source, value.feedback.source);
    assert.equal(outcome.payload.output_digest, value.result.output_digest);
    assert.deepEqual(outcome.payload.selected_relation, selected);
    const rewritten = event.produced.find(row => row.uid === selected.uid);
    const learned = rewritten ? yield* store.getRevision(spec.graph_id, rewritten.uid, rewritten.revision) : null;
    if (learned) {
      assert.equal(learned.digest, rewritten.digest);
      assert.equal(learned.payload.last_outcome, outcome.uid, 'Updated model lacks exact feedback reference');
    }
    return { ...result, feedbackEvent: event, outcome,
      learnedModel: learned ? modelRow(learned) : null,
      modelChanged: learned !== null && jsonSha(original.payload.model) !== jsonSha(learned.payload.model) };
  }).pipe(Effect.provide(api.makeAdaptiveStoreSqliteLayer(statePath)))));
}
