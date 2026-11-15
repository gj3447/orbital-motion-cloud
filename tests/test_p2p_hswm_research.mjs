import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { ROOT, loadNative, loadModel, compile, validate, check, query, exportBundle } from '../scripts/agent_cloud_research.mjs';

const native = await loadNative(process.env.OMC_TEST_HSWM_CHECKOUT);
const model = await loadModel(ROOT, 'graph/p2p-hswm-research.json');
const compiled = await compile(model, native);

test('native research connects accepted snapshot, six rejected offers and remaining efficacy questions', async () => {
  const result = await check(compiled);
  assert.equal(result.atoms, 35);
  assert.equal(result.questions.length, 6);
  assert.equal(result.efficacy, 'NOT_EVALUATED');
  assert.equal(result.writeBack, 'FORBIDDEN');
  const rows = await query(compiled, 'observed-outcomes');
  assert.deepEqual(rows.map(r => [r.uid, r.observedOutcome]), [
    ['omcr:p2ph:o:ai-authority-promoted', 'REJECTED'],
    ['omcr:p2ph:o:intact-snapshot', 'PASS'],
    ['omcr:p2ph:o:journal-envelope-mutated', 'REJECTED'],
    ['omcr:p2ph:o:relation-roles-swapped', 'REJECTED'],
    ['omcr:p2ph:o:source-mutated', 'REJECTED'],
    ['omcr:p2ph:o:source-omitted', 'REJECTED'],
    ['omcr:p2ph:o:unselected-model', 'REJECTED'],
  ]);
  assert.deepEqual((await query(compiled, 'remaining-work')).map(r => [r.uid, r.status]), [
    ['omcr:p2ph:e:distributed', 'NOT_RUN'], ['omcr:p2ph:e:merge', 'NOT_RUN'], ['omcr:p2ph:e:utility', 'NOT_RUN'],
  ]);
});

test('outcome, scope, input model, implementation and runner pins cannot be promoted or replaced', async () => {
  for (const mutate of [
    m => { m.nodes.find(n => n.checkId === 'source-mutated').observedOutcome = 'PASS'; },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').scope = 'WAN_AND_LEARNING_VALIDATED'; },
    m => { m.nodes.find(n => n.type === 'OBSERVATION').evidenceSha256 = '0'.repeat(64); },
    m => { m.nodes.find(n => n.uid === 'omcr:p2ph:s:observation').runnerPath = 'unrelated'; },
    m => { m.nodes.find(n => n.uid === 'omcr:p2ph:s:implementation').files = m.nodes.find(n => n.uid === 'omcr:p2ph:s:implementation').files.filter(f => f.path !== 'graph/opensource-validation.json'); },
    m => { m.nodes.find(n => n.uid === 'omcr:p2ph:s:implementation').origin = 'EXTERNAL_PRIMARY'; },
    m => { m.nodes.find(n => n.type === 'EVALUATION').status = 'PASS'; },
  ]) {
    const candidate = structuredClone(model);
    mutate(candidate);
    await assert.rejects(validate(candidate));
  }
});

test('the final feedback graph is persisted and replayed by a fresh process', async () => {
  const temp = await mkdtemp(join(tmpdir(), 'omc-p2ph-graph-'));
  try {
    const output = join(temp, 'bundle');
    await exportBundle(compiled, output);
    const args = ['scripts/agent_cloud_research.mjs', 'replay', '--output-dir', output];
    if (process.env.OMC_TEST_HSWM_CHECKOUT) args.push('--hswm-checkout', process.env.OMC_TEST_HSWM_CHECKOUT);
    const result = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 90000 });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(JSON.parse(result.stdout).persistedReplay, 'PASS');
  } finally {
    await rm(temp, { recursive: true, force: true });
  }
});
