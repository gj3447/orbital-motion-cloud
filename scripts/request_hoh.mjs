#!/usr/bin/env node
/** Local HOH host adapter for explicitly selected OMC query capabilities.
 * Uses the real HOH session/turn store and HSWM interpreter. No HTTP listener,
 * production session, remote disclosure, model endpoint or implicit migration.
 */
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { mkdir, readdir, realpath, readFile, lstat } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { pathToFileURL, fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { performance } from 'node:perf_hooks';
import { ROOT, executeRequest, inspectRequest, inputPin, readJson, publish, validId, jsonSha, sha } from './request_runtime.mjs';

const CONFIG = 'request-config.json';
const PRINCIPAL = 'omc-local-operator';
const loaders = new Map();

// Canonical replay is the source of the executable capability. The config is
// only an owner-selected allowlist/cache, never an alternative admission store.
export async function resolveCapability(root, config, toolId) {
  const allowed = config.capabilities[toolId]; assert(allowed, 'Capability not admitted');
  const directory = join(root, 'capabilities');
  await readJson(join(directory, 'manifest.json')); // Missing store must not bootstrap.
  const { loadCanonical } = await import('./request_runtime.mjs');
  const { withStore, discover } = await import('./continuous_tools.mjs');
  return withStore(directory, await loadCanonical(config.hswm), async store => {
    assert(discover(store).find(tool => tool.id === toolId)?.eligible, 'Canonical capability is unavailable');
    const event = store.events.find(row => row.type === 'tool' && row.data.candidate.id === toolId);
    assert.deepEqual(event.data.candidate, allowed, 'Capability config differs from canonical admission');
    const atom = store.baseline.state.atoms.find(row => jsonSha(row.key) === jsonSha(event.key));
    assert(atom && atom.lifecycle === 'ADMITTED', 'Missing admitted tool atom');
    return { candidate: event.data.candidate, binding: { key: event.key,
      responsibilityOwner: atom.responsibilityOwner, content: atom.content,
      scope: 'LOCAL_CANONICAL_QUERY_CATALOG' }, journalPin: await catalogPin(directory) };
  });
}

async function catalogPin(directory) {
  const names = (await readdir(directory)).filter(name => name !== '.lock' && !name.startsWith('.pending-')).sort();
  assert(names.length <= 257, 'Catalog capacity exceeded');
  const rows = [];
  for (const name of names) {
    const path = join(directory, name), info = await lstat(path);
    assert(info.isFile() && info.size <= 131072, 'Invalid catalog entry');
    const raw = await readFile(path); assert(raw.length <= 131072);
    rows.push([name, sha(raw)]);
  }
  return jsonSha(rows);
}

async function loadHoh(checkout) {
  let value = loaders.get(checkout);
  if (!value) {
    const root = join(checkout, 'backend/ts'), require = createRequire(join(root, 'package.json'));
    const { register } = await import(pathToFileURL(require.resolve('tsx/esm/api')));
    const loader = register({ namespace: 'omc-' + sha(checkout).slice(0, 20), tsconfig: join(root, 'tsconfig.json') });
    const load = name => loader.import(pathToFileURL(join(root, 'src/programFeed', name + '.ts')).href, import.meta.url);
    value = Promise.all([load('Store'), load('Chat'), load('Domain'), load('ContentActions')])
      .then(([store, chat, domain, actions]) => ({ ...store, ...chat, ...domain, ...actions }));
    loaders.set(checkout, value);
  }
  return value;
}

/** Selected source files are reachability evidence for this local adapter,
 * not a claim to cover every transitive runtime dependency.
 */
async function reachable(config) {
  assert(config.access.enabled && config.access.expiresAt > Date.now(), 'Local access revoked or expired');
  assert.equal(config.access.scope, 'LOCAL_HOH_OMC_QUERY_AND_ADAPTIVE_STATE');
  assert.equal(config.access.recipient, 'gj3447:local-hswm-operator');
  for (const path of [join(config.hoh, 'backend/ts/src/programFeed/Chat.ts'),
    join(config.hoh, 'backend/ts/src/programFeed/Store.ts'),
    join(config.hswm, 'src/hswm/effect-runtime/dist/adaptive-runtime.js')])
    assert((await readFile(path)).length > 0, 'Selected local runtime unreachable');
}

export async function initialize(directory, { hoh, hswm, candidate, rebalanceConfig = null }) {
  const root = resolve(directory);
  await mkdir(root, { recursive: true, mode: 0o700 });
  assert.equal(await realpath(root), root, 'Direct owner directory required');
  assert.equal((await readdir(root)).length, 0, 'Initialization requires a new empty directory');
  const config = { schema: 'omc-local-hoh-request/1', hoh: await realpath(hoh), hswm: await realpath(hswm),
    capabilities: {}, rebalanceConfig: rebalanceConfig ? resolve(rebalanceConfig) : null,
    access: { enabled: true, expiresAt: Date.now() + 3600000, recipient: 'gj3447:local-hswm-operator',
      scope: 'LOCAL_HOH_OMC_QUERY_AND_ADAPTIVE_STATE', transport: 'LOCAL_FILESYSTEM',
      repositories: ['github:repo:1403344489', 'gj3447/HOH', 'gj3447/HSWM'],
      revocation: 'Set access.enabled=false or use revoke; no remote grant' } };
  await reachable(config);
  const api = await loadHoh(config.hoh), store = await api.createFileStore({ directory: join(root, 'hoh'), catalog: api.seededCatalog() });
  try {
    const session = await store.issueSession({ principalId: PRINCIPAL, ttlMs: 3600000 });
    config.session = session.token;
    const actor = await store.authenticate(session.token);
    config.view = await store.open(actor, { contentId: 'design-note' });
  } finally { await store.close(); }
  // Keep only the host's opaque view identifiers, never copy the content catalog.
  config.view = { contentId: config.view.content.id, viewRevision: config.view.viewRevision, stateRevision: config.view.stateRevision };
  await publish(join(root, CONFIG), config);
  await admitCapability(root, candidate);
  return { status: 'READY', scope: config.access.scope, capabilities: [candidate.id], expiresAt: config.access.expiresAt };
}

export async function admitCapability(directory, candidate) {
  const root = resolve(directory), config = await readJson(join(root, CONFIG));
  await reachable(config);
  const { loadNative } = await import('./continuous_tool_graph.mjs');
  const { withStore, admit } = await import('./continuous_tools.mjs');
  const native = await loadNative(config.hswm);
  return await withStore(join(root, 'capabilities'), native, async store => {
    const current = await readJson(join(root, CONFIG));
    await reachable(current);
    assert.equal(current.hswm, config.hswm, 'Owner changed during admission');
    const previous = current.capabilities[candidate.id];
    if (previous) assert.deepEqual(previous, candidate, 'Capability ID is immutable');
    await admit(store, candidate, current.hswm);
    // Recheck revocation after the potentially expensive admission. Revocation
    // is serialized by the same capability lock in the CLI below.
    await reachable(await readJson(join(root, CONFIG)));
    current.capabilities[candidate.id] = candidate;
    await publish(join(root, CONFIG), current);
    return { status: 'ADMITTED', id: candidate.id, capabilities: Object.keys(current.capabilities).length };
  });
}

export async function submit(directory, request, { inspect = false } = {}) {
  const started = performance.now(), root = resolve(directory), config = await readJson(join(root, CONFIG));
  assert(config.schema === 'omc-local-hoh-request/1' && validId(request.requestId) && validId(request.toolId), 'Invalid request');
  assert(Object.keys(request).sort().join('|') === 'message|requestId|toolId', 'Unexpected request fields');
  await reachable(config);
  const { candidate, binding, journalPin } = await resolveCapability(root, config, request.toolId);
  const api = await loadHoh(config.hoh), store = await api.createFileStore({ directory: join(root, 'hoh'), catalog: api.seededCatalog() });
  let chat, execution, placement = { status: 'NOT_CONFIGURED', planner_calls: 0, execution_authority: false };
  try {
    const actor = await store.authenticate(config.session);
    assert(typeof request.message === 'string' && request.message.trim() && request.message.length <= 4000, 'Invalid message');
    const view = await store.readContent(actor, { contentId: config.view.contentId, viewRevision: config.view.viewRevision });
    assert(!api.parseContentCommand(request.message, view.content, view.manifest.kind),
      'Host content commands are outside this query capability');
    const authorize = async () => {
      const current = await readJson(join(root, CONFIG));
      await reachable(current);
      assert.equal(jsonSha(current), jsonSha(config), 'Local registration changed during request');
      assert.equal(await catalogPin(join(root, 'capabilities')), journalPin, 'Canonical catalog changed during request');
      await store.authenticate(config.session);
    };
    // The conversation identity binds the capability even when a host replays an
    // existing request. A changed tool cannot reuse another tool's request ID.
    const pin = await inputPin(candidate, config.hswm);
    const input = { requestId: request.requestId, conversationId: 'omc-' + sha(candidate.id + pin.key),
      contentId: config.view.contentId, viewRevision: config.view.viewRevision,
      expectedStateRevision: config.view.stateRevision, message: request.message };
    if (inspect) {
      const turn = await store.findChatTurn(actor, request.requestId);
      assert(turn && turn.request.message === request.message && turn.conversationId === input.conversationId,
        'No matching accepted HOH request');
      const result = await inspectRequest({ directory: join(root, 'runtime'), checkout: config.hswm,
        candidate, requestId: request.requestId, principal: actor.principalId, binding, fingerprint: turn.fingerprint });
      await authorize();
      return { ...result, hostStatus: turn.status };
    }
    const planner = {
      status: () => ({ status: 'READY', mode: 'OMC_REGISTERED_QUERY', reason: 'Local owner-selected capability' }), close() {},
      async plan(message, _view, signal) {
        assert(!signal?.aborted, 'Request cancelled');
        const accepted = await store.findChatTurn(actor, request.requestId);
        assert(accepted?.status === 'PENDING' && accepted.request.message === message, 'Missing accepted HOH turn');
        execution = await executeRequest({ directory: join(root, 'runtime'), checkout: config.hswm, candidate,
          requestId: request.requestId, message, principal: actor.principalId,
          binding, host: { fingerprint: accepted.fingerprint, requestId: accepted.request.requestId,
            conversationId: accepted.conversationId, observation: accepted.observation },
          placementConfig: config.rebalanceConfig,
          placementGate: config.rebalanceConfig ? join(root, 'rebalance-gate.json') : null,
          authorize: async () => { assert(!signal?.aborted, 'Request cancelled'); await authorize(); } });
        placement = execution.placement;
        await authorize();
        return { kind: 'answer', answer: execution.answers.map(row => Object.values(row).join(' · ')).join('\n') };
      },
    };
    chat = api.createContentChat(store, planner);
    const response = await chat.submit(actor, input);
    await authorize();
    const turn = await store.findChatTurn(actor, request.requestId);
    assert.equal(turn?.status, 'SUCCEEDED', 'HOH did not persist a successful turn');
    return { response, turn: { requestId: turn.request.requestId, status: turn.status,
      parentRequestId: turn.parentRequestId ?? null, fingerprint: turn.fingerprint },
      execution: execution ?? null, placement, replayed: !execution, elapsedMs: performance.now() - started,
      scope: 'LOCAL_HOH_HOST_AND_NATIVE_HSWM_ADAPTIVE_QUERY; production deployment and fleet migration not exercised' };
  } finally { chat?.close(); await store.close(); }
}

async function main() {
  const { values, positionals } = parseArgs({ allowPositionals: true, options: {
    help: { type: 'boolean' }, directory: { type: 'string' }, input: { type: 'string' },
    hoh: { type: 'string', default: resolve(ROOT, '../HOH') }, hswm: { type: 'string', default: resolve(ROOT, '../HSWM') },
    'rebalance-config': { type: 'string' },
  } });
  if (values.help) {
    console.log('request_hoh.mjs init|admit|submit|inspect|batch --directory DIR --input JSON [--hoh CHECKOUT --hswm CHECKOUT --rebalance-config JSON (init only)]\nrequest_hoh.mjs revoke --directory DIR\nbatch: 1..8 request objects, sequentially in one process, each authenticated.\nLocal authenticated HOH turns, registered query tools and native HSWM adaptation. No public server or automatic migration.'); return;
  }
  assert(positionals.length === 1 && values.directory, 'Use --help');
  let result;
  if (positionals[0] === 'revoke') {
    const path = join(resolve(values.directory), CONFIG), config = await readJson(path);
    const { loadNative } = await import('./continuous_tool_graph.mjs');
    const { withStore } = await import('./continuous_tools.mjs');
    await withStore(join(resolve(values.directory), 'capabilities'), await loadNative(config.hswm), async () => {
      const current = await readJson(path); current.access.enabled = false; await publish(path, current);
    });
    result = { status: 'REVOKED' };
  } else {
    assert(values.input, 'Input required'); const input = await readJson(values.input, 32768);
    if (positionals[0] === 'init') result = await initialize(values.directory, { candidate: input, hoh: values.hoh, hswm: values.hswm, rebalanceConfig: values['rebalance-config'] });
    else if (positionals[0] === 'admit') result = await admitCapability(values.directory, input);
    else if (positionals[0] === 'batch') {
      assert(Array.isArray(input) && input.length >= 1 && input.length <= 8, 'Expected 1..8 bounded requests');
      const results = [];
      for (const request of input) results.push(await submit(values.directory, request));
      result = { results };
    }
    else { assert(['submit', 'inspect'].includes(positionals[0]), 'Unknown action');
      result = await submit(values.directory, input, { inspect: positionals[0] === 'inspect' }); }
  }
  console.log(JSON.stringify(result));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(error => {
  console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 1;
});
