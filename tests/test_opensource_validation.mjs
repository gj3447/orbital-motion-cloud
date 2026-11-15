import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { ROOT, V, loadNative, loadModel, validate, compile, dataset, shapes, check, exportBundle } from '../scripts/agent_cloud_research.mjs';

const native = await loadNative(process.env.OMC_TEST_HSWM_CHECKOUT);
const model = await loadModel(ROOT, 'graph/opensource-validation.json');
const c = await compile(model, native);

test('open-source graph admits pinned code, observed checks and still-unrun efficacy separately', async () => {
  const result = await check(c);
  assert.equal(result.atoms, 48);
  assert.equal(result.primaryPublications, 5);
  assert.equal(result.sources, 11);
  assert.equal(result.questions.length, 7);
  assert.equal(result.efficacy, 'NOT_EVALUATED');
  assert.equal(result.writeBack, 'FORBIDDEN');
  assert.equal(model.nodes.filter(n => n.type === 'EVALUATION' && n.status === 'NOT_RUN').length, 8);
  assert.equal(model.nodes.filter(n => n.type === 'OBSERVATION').length, 3);
  assert(result.nativeRdfBytes <= 1048576);
});

test('modified code pins, invented observation results and expanded scope are rejected', async () => {
  for (const mutate of [
    m => { m.nodes.find(n => n.project === 'adaptdl').files[1].sha256 = '0'.repeat(64); },
    m => { m.nodes.find(n => n.project === 'mcp').files[1].path = '../outside'; },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').result = 'COMPATIBILITY_FAILURE'; },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').scope = 'WHOLE_CLOUD_VALIDATED'; },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').evidenceSha256 = '0'.repeat(64); },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').checkId = 'invented'; },
    m => { m.nodes.find(n => n.type === 'EVALUATION').status = 'PASS'; },
    m => { m.nodes.find(n => n.predicate === 'CHECKS').participants[3].target = 'omcr:oss:e:factorial'; },
  ]) {
    const bad = structuredClone(model); mutate(bad);
    await assert.rejects(validate(bad));
  }
});

test('SHACL rejects missing observed scope and empirical promotion of a plan', async () => {
  const { namedNode, literal, quad } = native.DataFactory;
  for (const [id, field, replacement] of [
    ['omcr:oss:o:mcp-discovery', 'scope', null],
    ['omcr:oss:e:factorial', 'status', 'PASS'],
  ]) {
    const store = dataset(c);
    const subject = store.getQuads(null, namedNode(V + 'uid'), literal(id), null)[0].subject;
    const old = store.getQuads(subject, namedNode(V + field), null, null)[0];
    store.removeQuad(old);
    if (replacement) store.addQuad(quad(subject, old.predicate, literal(replacement), old.graph));
    assert.equal((await shapes(c, store)).conforms, false);
  }
});

test('persisted source and observation graph replays in a separate process', async () => {
  const temp = await mkdtemp(join(tmpdir(), 'omc-oss-'));
  try {
    const output = join(temp, 'bundle');
    await exportBundle(c, output);
    const args = ['scripts/agent_cloud_research.mjs', 'replay', '--output-dir', output];
    if (process.env.OMC_TEST_HSWM_CHECKOUT) args.push('--hswm-checkout', process.env.OMC_TEST_HSWM_CHECKOUT);
    const run = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
    assert.equal(run.status, 0, run.stderr);
    assert.equal(JSON.parse(run.stdout).persistedReplay, 'PASS');
  } finally {
    await rm(temp, { recursive: true, force: true });
  }
});
