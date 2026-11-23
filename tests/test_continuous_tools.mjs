import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { ROOT, loadNative } from '../scripts/continuous_tool_graph.mjs';
import { withStore, discover, admit, runTool, assess, validateCandidate, evaluate } from '../scripts/continuous_tools.mjs';

const native = await loadNative(process.env.OMC_TEST_HSWM_CHECKOUT);
const checkout = process.env.OMC_TEST_HSWM_CHECKOUT;
const example = async name => JSON.parse(await readFile(join(ROOT, 'examples/continuous-tools', `${name}.json`), 'utf8'));
const candidate = await example('triad-roles');
const request = await example('request');
const hohRequest = await example('hoh-evidence-request');
const hohAssessment = await example('hoh-evidence-assessment');
const temporary = async action => {
  const root = await mkdtemp(join(tmpdir(), 'omc-query-tools-'));
  try { await action(root); } finally { await rm(root, { recursive: true, force: true }); }
};
const cli = (store, action, input) => {
  const args = ['scripts/continuous_tools.mjs', action, '--store', store];
  if (input) args.push('--input', input);
  if (checkout) args.push('--hswm-checkout', checkout);
  const result = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 20000 });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout).result;
};

test('new programs survive process restart; execution and assessment bind native versions', async () => temporary(async root => {
  const directory = join(root, 'store');
  assert.deepEqual(cli(directory, 'discover'), []);
  const first = cli(directory, 'admit', join(ROOT, 'examples/continuous-tools/triad-roles.json'));
  assert.equal(first.type, 'tool');
  assert.equal(cli(directory, 'discover').length, 1);
  cli(directory, 'admit', join(ROOT, 'examples/continuous-tools/hoh-evidence.json'));
  assert.equal(cli(directory, 'discover').length, 2);
  const run = cli(directory, 'run', join(ROOT, 'examples/continuous-tools/request.json'));
  assert.deepEqual(run.data.answers, candidate.expected);
  assert.equal(run.data.graphStateSha256.length, 64);
  const feedback = cli(directory, 'assess', join(ROOT, 'examples/continuous-tools/assessment.json'));
  const recovered = cli(directory, 'inspect');
  assert.equal(recovered.state.revision, 4);
  const runAtom = recovered.state.atoms.find(atom => atom.key.atomUid === run.key.atomUid);
  const assessmentAtom = recovered.state.atoms.find(atom => atom.key.atomUid === feedback.key.atomUid);
  assert.deepEqual(runAtom.references, [{ referenceType: 'omc:tool-reference', role: 'program', target: first.key }]);
  assert.deepEqual(assessmentAtom.references, [{ referenceType: 'omc:tool-reference', role: 'outcome', target: run.key }]);
  const hohRun = cli(directory, 'run', join(ROOT, 'examples/continuous-tools/hoh-evidence-request.json'));
  assert.equal(hohRun.data.status, 'SUCCEEDED');
  assert.equal(hohRun.data.request.toolId, hohRequest.toolId);
  assert.equal(cli(directory, 'discover', undefined).find(tool => tool.id === 'hoh-evidence').executions, 1);
  const hohFeedback = cli(directory, 'assess', join(ROOT, 'examples/continuous-tools/hoh-evidence-assessment.json'));
  assert.equal(hohFeedback.data.requestId, hohAssessment.requestId);
  await withStore(directory, native, async store => {
    const before = store.baseline.state.revision;
    assert.deepEqual((await admit(store, candidate, checkout)).key, first.key);
    assert.deepEqual((await runTool(store, request, checkout)).key, run.key);
    assert.equal(store.baseline.state.revision, before);
    await assert.rejects(runTool(store, { ...request, message: 'Changed' }, checkout), /changed input/);
    await assert.rejects(admit(store, { ...candidate, description: 'Changed' }, checkout), /immutable/);
  });
}));

test('negative outcome changes the next discovery and blocks reuse after restart', async () => temporary(async root => {
  await withStore(root, native, async store => {
    await admit(store, candidate, checkout);
    await runTool(store, request, checkout);
    await assess(store, { requestId: request.requestId, verdict: 'REJECT', reason: 'Synthetic negative-feedback test, not user evaluation.' });
  });
  await withStore(root, native, async store => {
    assert.equal(discover(store, 'triad')[0].eligible, false);
    assert.deepEqual(discover(store, 'hoh'), []);
    await assert.rejects(runTool(store, { ...request, requestId: 'second-request' }, checkout), /unavailable/);
    await assert.rejects(assess(store, { requestId: 'unknown-request', verdict: 'ACCEPT', reason: 'No execution' }), /actual recorded execution/);
  });
}));

test('remote queries, changed sources, false examples and mismatched payloads are refused', async () => temporary(async root => {
  for (const mutate of [
    value => { value.sparql = 'SELECT ?x WHERE { SERVICE <https://example.invalid> { ?x ?p ?o } }'; },
    value => { value.origin.sourceSha256 = '0'.repeat(64); },
    value => { value.origin.sourcePath = '../HOH/AGENTS.md'; },
  ]) {
    const changed = structuredClone(candidate); mutate(changed);
    await assert.rejects(validateCandidate(changed, native));
  }
  await withStore(root, native, async store => {
    const wrong = structuredClone(candidate); wrong.expected[0].label = 'WRONG';
    await assert.rejects(admit(store, wrong, checkout), /declared example/);
    assert.equal(store.baseline.state.revision, 0);
    await admit(store, candidate, checkout);
  });
  const path = join(root, '000001.json'), record = JSON.parse(await readFile(path, 'utf8'));
  record.payload.data.candidate.sparql = 'SELECT ?x WHERE { ?x ?p ?o }';
  await writeFile(path, JSON.stringify(record));
  await assert.rejects(withStore(root, native, async () => null), /Payload binding changed/);
}));

test('exclusive writer lock and journal gaps refuse partial histories', async () => temporary(async root => {
  await withStore(root, native, async () => {
    await assert.rejects(withStore(root, native, async () => null), /locked/);
  });
  await writeFile(join(root, '000002.json'), '{}');
  await assert.rejects(withStore(root, native, async () => null), /Journal gap/);
}));

test('bounded worker refuses excess answers; failed attempts remain assessable and idempotent', async () => temporary(async root => {
  await assert.rejects(evaluate('SELECT ?x WHERE { ?x ?p ?o }', checkout), /row bound/);
  await withStore(root, native, async store => {
    await admit(store, candidate, checkout);
    const failed = await runTool(store, request, checkout, async () => { throw new Error('Synthetic worker termination'); });
    assert.equal(failed.data.status, 'FAILED');
    assert.equal((await runTool(store, request, checkout)).data.status, 'FAILED');
    await assess(store, { requestId: request.requestId, verdict: 'REJECT', reason: 'Execution failed.' });
  });
  await withStore(root, native, async store => {
    assert.equal(discover(store)[0].eligible, false);
    assert.equal(store.events.find(event => event.type === 'run').data.failure, 'Synthetic worker termination');
  });
}));
