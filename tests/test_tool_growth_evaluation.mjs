import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { test } from 'node:test';
import { mkdir, mkdtemp, readFile, rename, rm, writeFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createHoldoutCommitment, digest, evaluate, executeTrial, materialize, preparePairedPlan, preparePlan, validatePlan,
  verifyHoldoutReveal, workerInput } from '../scripts/tool_growth_evaluation.mjs';

const hex = value => value.repeat(64);
const sha256 = value => createHash('sha256').update(value).digest('hex');
const plan = () => ({ schema: 'omc-d06-four-condition-plan/1',
  workload: { uid: 'hoh-fixed', programId: 'hoh-feedback-browser', inputSha256: hex('a'), revision: hex('b'), taskSetSha256: hex('c'), hiddenEvaluationCommitment: hex('d') },
  model: { id: 'qwen-fixed', revision: hex('d'), tokenBudget: 100 },
  budget: { trialsPerCondition: 2, maxTotalTokens: 800 },
  acceptance: { evaluatorSha256: hex('f'), minimumSuccessfulTrialsPerCondition: 2, metric: 'HIDDEN_EVALUATOR_VERDICT' },
  conditions: [
    { id: 'baseline-without-tools', toolsEnabled: false, placementMode: 'baseline' },
    { id: 'baseline-with-tools', toolsEnabled: true, placementMode: 'baseline' },
    { id: 'rebalanced-without-tools', toolsEnabled: false, placementMode: 'rebalanced' },
    { id: 'rebalanced-with-tools', toolsEnabled: true, placementMode: 'rebalanced' },
  ] });

const conditionOrder = new Map(plan().conditions.map((condition, index) => [condition.id, index + 1]));
const trial = (p, conditionId, attempt, status = 'SUCCEEDED', value = status === 'SUCCEEDED' ? 'PASS' : 'UNKNOWN') => ({ attempt, sequence: (attempt - 1) * 4 + conditionOrder.get(conditionId), conditionId, status, tokenUsage: status === 'SUCCEEDED' ? 100 : 0,
  model: p.model, workload: p.workload,
  execution: { hostUid: 'host:fixture', placementMode: conditionId.startsWith('rebalanced') ? 'rebalanced' : 'baseline',
    runId: `trial-${conditionId}-${attempt}`, executionBindingSha256: hex('a'), runRecordSha256: hex('b'), ownerReceiptSha256: hex('c'), modelUsageReceiptSha256: hex('d'),
    toolEvidence: conditionId.endsWith('with-tools') ? { catalogSha256: hex('e'), requestId: `trial-${conditionId}-${attempt}`, runPayloadSha256: hex('f'), toolIds: ['fixed-tool'] } : null },
  outcome: { evaluatorSha256: hex('f'), evaluatorReceiptSha256: hex('e'), value } });

const pythonPhysicalCatalog = (catalogRoot, firstParent, secondParent) => {
  const source = [
    'import json, sys',
    'from pathlib import Path',
    'from scripts import program_launch as launch',
    'from tests.test_program_launch import catalog',
    'root = Path(sys.argv[1]); value = catalog()',
    "value['source_refs'] = ['유니코드 카탈로그']",
    "value['nodes']['dev-01']['physical_host_uid'] = sys.argv[2]",
    "value['nodes']['delltower']['physical_host_uid'] = sys.argv[3]",
    'launch.validate(value)',
    'digest = launch.digest(value)',
    "(root / (digest + '.json')).write_bytes(launch.canonical(value) + b'\\n')",
    "print(json.dumps({'digest': digest, 'program': launch.digest(value['programs']['hash']), 'automatic': launch.execution_binding(value, 'hash', None), 'fixed': launch.execution_binding(value, 'hash', 'delltower'), 'hosts': {'automatic': value['nodes']['dev-01']['uid'], 'fixed': value['nodes']['delltower']['uid']}}, separators=(',', ':')))"].join('\n');
  const result = spawnSync('python3', ['-B', '-c', source, catalogRoot, firstParent, secondParent],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
  assert.equal(result.status, 0, result.stderr);
  return JSON.parse(result.stdout);
};

const physicalFixture = async (directory, { firstParent = 'host:proxmox', secondParent = 'host:proxmox', stale = false, tamper = false } = {}) => {
  const p = plan(), runs = join(directory, 'runs'), catalogs = join(directory, 'catalogs');
  p.workload.programId = 'hash';
  await Promise.all([mkdir(runs), mkdir(catalogs)]);
  const catalog = pythonPhysicalCatalog(catalogs, firstParent, secondParent);
  if (tamper) await writeFile(join(catalogs, catalog.digest + '.json'), Buffer.from('{"changed":true}\n'), { mode: 0o600 });
  const rows = [trial(p, 'baseline-without-tools', 1), trial(p, 'rebalanced-without-tools', 1)];
  for (const row of rows) {
    const automatic = row.execution.placementMode === 'baseline';
    const hostUid = automatic ? catalog.hosts.automatic : catalog.hosts.fixed;
    row.execution.hostUid = hostUid;
    row.execution.executionBindingSha256 = automatic ? catalog.automatic : catalog.fixed;
    const ownerReceipt = { host_uid: hostUid, key: row.execution.runId, status: 'SUCCEEDED', returncode: 0,
      started_at_epoch: stale ? 1031 : 1010 };
    row.execution.ownerReceiptSha256 = digest(ownerReceipt);
    const node = automatic ? 'dev-01' : 'delltower';
    const record = { schema: 'omc-program-run/1', run_id: row.execution.runId, node, status: 'SUCCEEDED',
      returncode: 0, execution_host_uid: hostUid,
      request: { binding_schema: 'omc-launch-intent/2', catalog_sha256: catalog.digest,
        program_sha256: catalog.program, execution_binding_sha256: row.execution.executionBindingSha256,
        program: p.workload.programId, input_sha256: p.workload.inputSha256, on: automatic ? null : node },
      plan: { program: p.workload.programId, status: 'READY', selected: node,
        candidates: [{ node, host_uid: hostUid, eligible: true, observation: { at: 1000, ttl: 30, reservation: false } }] },
      owner_receipt: ownerReceipt };
    const raw = Buffer.from(JSON.stringify(record));
    row.execution.runRecordSha256 = sha256(raw);
    const run = join(runs, row.execution.runId); await mkdir(run); await writeFile(join(run, 'run.json'), raw, { mode: 0o600 });
  }
  return { plan: p, evidence: { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: rows }, runs, catalogs };
};

test('four-condition contract reaches analysis only with equal sealed evidence', () => {
  const p = plan(), trials = [];
  for (const condition of p.conditions) for (let attempt = 1; attempt <= 2; attempt += 1) trials.push(trial(p, condition.id, attempt));
  const report = evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials });
  assert.equal(report.status, 'INCOMPLETE');
  assert.equal(report.totalTokenUsage, 800);
  assert(report.reasons.includes('MATERIALIZED_RECEIPTS_REQUIRED'));
  const forged = evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials },
    { materialized: true, toolReuseVerified: true, modelUsageVerified: true, hiddenEvaluationVerified: true });
  assert.equal(forged.status, 'INCOMPLETE');
  assert(forged.reasons.includes('MATERIALIZED_RECEIPTS_REQUIRED'));
});

test('materialization re-reads the OMC receipt and rejects a changed record', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-materialize-'));
  try {
    const p = plan(), row = trial(p, 'baseline-without-tools', 1);
    const runs = join(directory, 'runs'), run = join(runs, row.execution.runId);
    await mkdir(run, { recursive: true });
    const ownerReceipt = { host_uid: 'host:fixture', key: row.execution.runId, state: 'receipt' };
    const record = { run_id: row.execution.runId, status: 'SUCCEEDED', execution_host_uid: 'host:fixture',
      request: { execution_binding_sha256: hex('a'), program: p.workload.programId, input_sha256: p.workload.inputSha256 }, owner_receipt: ownerReceipt };
    const raw = Buffer.from(JSON.stringify(record));
    row.execution.runRecordSha256 = sha256(raw);
    row.execution.ownerReceiptSha256 = sha256(Buffer.from(JSON.stringify(ownerReceipt)));
    await writeFile(join(run, 'run.json'), raw, { mode: 0o600 });
    const evidence = { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [row] };
    const result = await materialize(p, evidence, { runsRoot: runs });
    assert.equal(result.status, 'INCOMPLETE');
    assert(result.reasons.includes('MODEL_OWNER_USAGE_RECEIPT_REQUIRED'));
    record.status = 'FAILED'; await writeFile(join(run, 'run.json'), JSON.stringify(record));
    await assert.rejects(materialize(p, evidence, { runsRoot: runs }), /Run record bytes changed/);
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('physical route helper distinguishes shared and distinct physical parents through native catalog bindings', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-physical-route-'));
  try {
    const same = await physicalFixture(directory);
    const report = await materialize(same.plan, same.evidence, { runsRoot: same.runs, catalogRoot: same.catalogs });
    assert.equal(report.physicalRouteEvidence.status, 'VERIFIED');
    assert.equal(report.physicalRouteEvidence.comparison, 'SAME_PHYSICAL_PARENT');
    assert(report.reasons.includes('DISTINCT_PHYSICAL_REBALANCED_ROUTE_REQUIRED'));
    assert.deepEqual(report.physicalRouteEvidence.baselinePhysicalHosts, ['host:proxmox']);
    assert.deepEqual(report.physicalRouteEvidence.rebalancedPhysicalHosts, ['host:proxmox']);

    const other = await mkdtemp(join(tmpdir(), 'omc-d06-physical-distinct-'));
    try {
      const distinct = await physicalFixture(other, { secondParent: 'host:windows-metahumo' });
      const route = await materialize(distinct.plan, distinct.evidence, { runsRoot: distinct.runs, catalogRoot: distinct.catalogs });
      assert.equal(route.physicalRouteEvidence.comparison, 'DISTINCT_PHYSICAL_PARENTS');
      assert(!route.reasons.includes('DISTINCT_PHYSICAL_REBALANCED_ROUTE_REQUIRED'));
    } finally { await rm(other, { recursive: true, force: true }); }
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('a recorded candidate on a different selected route and an empty cohort cannot prove placement', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-plan-selection-'));
  try {
    const fixture = await physicalFixture(directory);
    const roots = { runsRoot: fixture.runs, catalogRoot: fixture.catalogs };
    const empty = await materialize(fixture.plan, { ...fixture.evidence, trials: [] }, roots);
    assert.equal(empty.physicalRouteEvidence.status, 'INCOMPLETE');
    const row = fixture.evidence.trials[0], path = join(fixture.runs, row.execution.runId, 'run.json');
    const record = JSON.parse(await readFile(path));
    record.plan.selected = 'another-node';
    const changed = Buffer.from(JSON.stringify(record));
    row.execution.runRecordSha256 = sha256(changed);
    await writeFile(path, changed);
    const report = await materialize(fixture.plan, fixture.evidence, roots);
    assert.equal(report.physicalRouteEvidence.routes[0].status, 'SELECTED_ROUTE_MISMATCH');
    assert.equal(report.physicalRouteEvidence.comparison, 'INCOMPLETE');
    record.owner_receipt.status = 'FAILED';
    record.owner_receipt.returncode = 2;
    row.execution.ownerReceiptSha256 = digest(record.owner_receipt);
    const conflicting = Buffer.from(JSON.stringify(record));
    row.execution.runRecordSha256 = sha256(conflicting);
    await writeFile(path, conflicting);
    await assert.rejects(materialize(fixture.plan, fixture.evidence, { runsRoot: fixture.runs }),
      /Native terminal status differs/);
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('physical route helper marks stale or changed native evidence incomplete and CLI consumes catalog root', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-physical-unproven-'));
  try {
    const stale = await physicalFixture(directory, { stale: true });
    const report = await materialize(stale.plan, stale.evidence, { runsRoot: stale.runs, catalogRoot: stale.catalogs });
    assert.equal(report.physicalRouteEvidence.comparison, 'INCOMPLETE');
    assert(report.physicalRouteEvidence.routes.every(route => route.status === 'PHYSICAL_OBSERVATION_STALE'));
    assert(report.physicalRouteEvidence.routes.every(route => route.registeredPhysicalHostUid && route.physicalHostUid === null));
    assert(report.reasons.includes('DISTINCT_PHYSICAL_REBALANCED_ROUTE_REQUIRED'));

    const planPath = join(directory, 'plan.json'), trialsPath = join(directory, 'trials.json');
    await writeFile(planPath, JSON.stringify(stale.plan), { mode: 0o600 });
    await writeFile(trialsPath, JSON.stringify(stale.evidence), { mode: 0o600 });
    const cli = spawnSync(process.execPath, ['scripts/tool_growth_evaluation.mjs', 'evaluate', '--plan', planPath,
      '--trials', trialsPath, '--runs-root', stale.runs, '--catalog-root', stale.catalogs],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(cli.status, 0, cli.stderr);
    assert.equal(JSON.parse(cli.stdout).physicalRouteEvidence.comparison, 'INCOMPLETE');

    const changed = await mkdtemp(join(tmpdir(), 'omc-d06-physical-changed-'));
    try {
      const tampered = await physicalFixture(changed, { tamper: true });
      const value = await materialize(tampered.plan, tampered.evidence, { runsRoot: tampered.runs, catalogRoot: tampered.catalogs });
      assert.equal(value.physicalRouteEvidence.comparison, 'INCOMPLETE');
      assert(value.physicalRouteEvidence.routes.every(route => route.status === 'CATALOG_SNAPSHOT_UNAVAILABLE'));
    } finally { await rm(changed, { recursive: true, force: true }); }
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('tool-enabled materialization requires a matching admitted-tool run record', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-tool-receipt-'));
  try {
    const p = plan(), row = trial(p, 'baseline-with-tools', 1);
    const runs = join(directory, 'runs'), run = join(runs, row.execution.runId), store = join(directory, 'store');
    await mkdir(run, { recursive: true }); await mkdir(store);
    const ownerReceipt = { host_uid: 'host:fixture', key: row.execution.runId, state: 'receipt' };
    const record = { run_id: row.execution.runId, status: 'SUCCEEDED', execution_host_uid: 'host:fixture',
      request: { execution_binding_sha256: hex('a'), program: p.workload.programId, input_sha256: p.workload.inputSha256 }, owner_receipt: ownerReceipt };
    const raw = Buffer.from(JSON.stringify(record));
    row.execution.runRecordSha256 = sha256(raw); row.execution.ownerReceiptSha256 = sha256(Buffer.from(JSON.stringify(ownerReceipt)));
    await writeFile(join(run, 'run.json'), raw, { mode: 0o600 });
    const manifest = Buffer.from('{"schema":"fixture"}'); await writeFile(join(store, 'manifest.json'), manifest, { mode: 0o600 });
    const payload = { toolId: 'fixed-tool', status: 'SUCCEEDED', request: { requestId: row.execution.runId } };
    row.execution.toolEvidence.catalogSha256 = sha256(manifest);
    row.execution.toolEvidence.runPayloadSha256 = digest(payload);
    await writeFile(join(store, '000001.json'), JSON.stringify({
      tail: { receipt: { writeSet: [{ atomUid: 'omc:tool:fixture' }] } },
      payload: { type: 'tool', data: { candidate: { id: 'fixed-tool' } } },
    }), { mode: 0o600 });
    await writeFile(join(store, '000002.json'), JSON.stringify({ tail: { receipt: { readSet: [{ atomUid: 'omc:tool:fixture' }] } }, payload: { type: 'run', data: payload } }), { mode: 0o600 });
    const evidence = { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [row] };
    const report = await materialize(p, evidence, { runsRoot: runs, toolStore: store });
    assert.equal(report.status, 'INCOMPLETE');
    assert.deepEqual(report.toolReuseEvidence, [{ runId: row.execution.runId, toolId: 'fixed-tool',
      atomUid: 'omc:tool:fixture', trialStatus: 'SUCCEEDED',
      admissionRecord: '000001.json', executionRecord: '000002.json' }]);
    row.execution.toolEvidence.toolIds = ['other-tool'];
    await assert.rejects(materialize(p, evidence, { runsRoot: runs, toolStore: store }), /Tool reuse receipt unavailable/);
    row.execution.toolEvidence.toolIds = ['fixed-tool', 'unverified-tool'];
    await assert.rejects(materialize(p, evidence, { runsRoot: runs, toolStore: store }), /Missing admitted tool evidence/);
    row.execution.toolEvidence.toolIds = ['fixed-tool'];
    await rename(join(store, '000001.json'), join(store, '000003.json'));
    await assert.rejects(materialize(p, evidence, { runsRoot: runs, toolStore: store }), /must follow its admission/);
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('owned model and evaluator receipts make a fully materialized cohort ready for analysis', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-owned-cohort-'));
  try {
    const p = plan(), rows = [];
    const heldoutFixture = Buffer.from('private fixture bytes'), heldoutSalt = Buffer.from('owner-private-salt-material');
    const commitment = createHoldoutCommitment(heldoutFixture, heldoutSalt);
    p.workload.hiddenEvaluationCommitment = commitment.commitment;
    for (const condition of p.conditions) for (let attempt = 1; attempt <= 2; attempt += 1) rows.push(trial(p, condition.id, attempt));
    const runs = join(directory, 'runs'), store = join(directory, 'store'), models = join(directory, 'models'), evaluators = join(directory, 'evaluators');
    const commitmentPath = join(directory, 'commitment.json'), fixturePath = join(directory, 'heldout.bin'), saltPath = join(directory, 'salt.bin');
    await Promise.all([mkdir(runs), mkdir(store), mkdir(models), mkdir(evaluators)]);
    await Promise.all([writeFile(commitmentPath, JSON.stringify(commitment), { mode: 0o600 }),
      writeFile(fixturePath, heldoutFixture, { mode: 0o600 }), writeFile(saltPath, heldoutSalt, { mode: 0o600 })]);
    const manifest = Buffer.from('{"schema":"fixture"}'); await writeFile(join(store, 'manifest.json'), manifest, { mode: 0o600 });
    await writeFile(join(store, '000001.json'), JSON.stringify({
      tail: { receipt: { writeSet: [{ atomUid: 'omc:tool:fixture' }] } },
      payload: { type: 'tool', data: { candidate: { id: 'fixed-tool' } } },
    }), { mode: 0o600 });
    let toolIndex = 1;
    for (const row of rows) {
      row.execution.hostUid = row.execution.placementMode === 'baseline' ? 'host:baseline' : 'host:rebalanced';
      const run = join(runs, row.execution.runId); await mkdir(run);
      const ownerReceipt = { host_uid: row.execution.hostUid, key: row.execution.runId, state: 'receipt' };
      const record = { run_id: row.execution.runId, status: 'SUCCEEDED', execution_host_uid: row.execution.hostUid,
        request: { execution_binding_sha256: row.execution.executionBindingSha256, program: p.workload.programId, input_sha256: p.workload.inputSha256 }, owner_receipt: ownerReceipt };
      const raw = Buffer.from(JSON.stringify(record)); row.execution.runRecordSha256 = sha256(raw);
      row.execution.ownerReceiptSha256 = digest(ownerReceipt); await writeFile(join(run, 'run.json'), raw, { mode: 0o600 });
      const outputSha256 = hex('a');
      const model = { schema: 'omc-d06-model-usage-receipt/1', runId: row.execution.runId,
        executionBindingSha256: row.execution.executionBindingSha256, ownerReceiptSha256: row.execution.ownerReceiptSha256,
        model: p.model, workload: p.workload, tokenUsage: row.tokenUsage, outputSha256 };
      const modelRaw = Buffer.from(JSON.stringify(model)); row.execution.modelUsageReceiptSha256 = sha256(modelRaw);
      await writeFile(join(models, row.execution.runId + '.json'), modelRaw, { mode: 0o600 });
      const evaluator = { schema: 'omc-d06-hidden-evaluator-receipt/1', runId: row.execution.runId,
        ownerReceiptSha256: row.execution.ownerReceiptSha256, workload: p.workload, evaluatorSha256: row.outcome.evaluatorSha256,
        modelOutputSha256: outputSha256, value: row.outcome.value };
      const evaluatorRaw = Buffer.from(JSON.stringify(evaluator)); row.outcome.evaluatorReceiptSha256 = sha256(evaluatorRaw);
      await writeFile(join(evaluators, row.execution.runId + '.json'), evaluatorRaw, { mode: 0o600 });
      if (row.execution.toolEvidence) {
        const payload = { toolId: 'fixed-tool', status: 'SUCCEEDED', request: { requestId: row.execution.runId } };
        row.execution.toolEvidence.catalogSha256 = sha256(manifest); row.execution.toolEvidence.runPayloadSha256 = digest(payload);
        await writeFile(join(store, String(++toolIndex).padStart(6, '0') + '.json'), JSON.stringify({ tail: { receipt: { readSet: [{ atomUid: 'omc:tool:fixture' }] } }, payload: { type: 'run', data: payload } }), { mode: 0o600 });
      }
    }
    const evidence = { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: rows };
    const holdout = { holdoutCommitment: commitmentPath, holdoutFixture: fixturePath, holdoutSalt: saltPath };
    const unrevealed = await materialize(p, evidence, {
      runsRoot: runs, toolStore: store, modelEvidenceRoot: models, evaluatorEvidenceRoot: evaluators,
    });
    assert.equal(unrevealed.status, 'READY_FOR_EFFECT_ANALYSIS');
    assert.equal(unrevealed.holdoutCommitmentVerified, false);
    const report = await materialize(p, evidence, { runsRoot: runs, toolStore: store, modelEvidenceRoot: models, evaluatorEvidenceRoot: evaluators, ...holdout });
    assert.equal(report.status, 'READY_FOR_EFFECT_ANALYSIS', JSON.stringify(report));
    assert.deepEqual(report.reasons, []);
    assert.equal(report.holdoutCommitmentVerified, true);
    await writeFile(fixturePath, Buffer.from('changed fixture'), { mode: 0o600 });
    await assert.rejects(materialize(p, evidence, { runsRoot: runs, toolStore: store, modelEvidenceRoot: models, evaluatorEvidenceRoot: evaluators, ...holdout }),
      /Heldout fixture or salt differs/);
    await writeFile(fixturePath, heldoutFixture, { mode: 0o600 });
    const reused = structuredClone(evidence); reused.trials[1].execution.runId = reused.trials[0].execution.runId;
    reused.trials[1].execution.runRecordSha256 = reused.trials[0].execution.runRecordSha256;
    reused.trials[1].execution.ownerReceiptSha256 = reused.trials[0].execution.ownerReceiptSha256;
    reused.trials[1].execution.modelUsageReceiptSha256 = reused.trials[0].execution.modelUsageReceiptSha256;
    reused.trials[1].outcome.evaluatorReceiptSha256 = reused.trials[0].outcome.evaluatorReceiptSha256;
    await assert.rejects(materialize(p, reused, { runsRoot: runs, toolStore: store, modelEvidenceRoot: models, evaluatorEvidenceRoot: evaluators }), /run ID cannot satisfy multiple trials/);
    const wrongEvaluator = structuredClone(evidence); wrongEvaluator.trials[0].outcome.evaluatorSha256 = hex('a');
    assert.throws(() => evaluate(p, wrongEvaluator), /Invalid hidden outcome/);
    const sameRoute = structuredClone(evidence); for (const row of sameRoute.trials) row.execution.hostUid = 'host:baseline';
    assert(evaluate(p, sameRoute).reasons.includes('DISTINCT_REBALANCED_ROUTE_REQUIRED'));

    const fixed = preparePlan(p, ['fixed-tool']);
    const prior = digest(fixed);
    const ordered = structuredClone(evidence);
    ordered.planSha256 = prior;
    const roots = { runsRoot: runs, toolStore: store, modelEvidenceRoot: models, evaluatorEvidenceRoot: evaluators };
    for (const row of ordered.trials) {
      const slots = fixed.trialOrder.flatMap((condition, index) => condition === row.conditionId ? [index + 1] : []);
      row.sequence = slots[row.attempt - 1];
      const input = workerInput(fixed, row.execution.runId, row.sequence);
      assert.equal(input.placementMode, row.execution.placementMode);
      assert.equal(input.attempt, row.attempt);
      const path = join(models, row.execution.runId + '.json');
      const usage = JSON.parse(await readFile(path));
      Object.assign(usage, { schema: input.requiredReceipts.modelUsage, sequence: input.sequence,
        planSha256: input.planSha256, visibleToolIds: input.visibleToolIds });
      const raw = JSON.stringify(usage);
      await writeFile(path, raw);
      row.execution.modelUsageReceiptSha256 = sha256(raw);
    }
    const callbackRow = ordered.trials[0];
    const { modelUsageReceiptSha256: _previousModelReceipt, ...callbackExecution } = callbackRow.execution;
    const providerOutput = Buffer.from('provider-backed output');
    const callbackResult = await executeTrial(fixed, {
      execution: callbackExecution, sequence: callbackRow.sequence,
    }, {
      async invokeModel(input) {
        const value = { schema: input.requiredReceipts.modelUsage, runId: input.runId,
          executionBindingSha256: callbackRow.execution.executionBindingSha256,
          ownerReceiptSha256: callbackRow.execution.ownerReceiptSha256, model: input.model,
          workload: input.workload, tokenUsage: 41, outputSha256: sha256(providerOutput),
          planSha256: input.planSha256, sequence: input.sequence, visibleToolIds: input.visibleToolIds };
        return { output: providerOutput, usageReceipt: { raw: JSON.stringify(value), value } };
      },
      async evaluateHidden(context) {
        const value = { schema: context.workerInput.requiredReceipts.hiddenEvaluator, runId: context.workerInput.runId,
          ownerReceiptSha256: context.execution.ownerReceiptSha256, workload: context.workerInput.workload,
          evaluatorSha256: context.workerInput.requiredReceipts.evaluatorSha256,
          modelOutputSha256: context.outputSha256, value: 'PASS' };
        return { raw: JSON.stringify(value), value };
      },
    });
    ordered.trials[0] = callbackResult.trial;
    await writeFile(join(models, callbackResult.trial.execution.runId + '.json'), callbackResult.modelUsageReceipt);
    await writeFile(join(evaluators, callbackResult.trial.execution.runId + '.json'), callbackResult.hiddenEvaluatorReceipt);
    assert.equal((await materialize(fixed, ordered, roots)).status, 'READY_FOR_EFFECT_ANALYSIS');

    const scorePlan = {
      ...preparePairedPlan(p, ['fixed-tool'], ['seed-one', 'seed-two']),
      acceptance: { ...p.acceptance, metric: 'HIDDEN_EVALUATOR_SCORE' },
    };
    const scoreEvidence = structuredClone(ordered);
    scoreEvidence.planSha256 = digest(scorePlan);
    const scoreValues = {
      'baseline-without-tools': [1.5, 2.5],
      'baseline-with-tools': [3, 5],
      'rebalanced-without-tools': [4, 8],
      'rebalanced-with-tools': [6, 10],
    };
    const originals = new Map();
    for (const row of scoreEvidence.trials) {
      row.seed = scorePlan.pairedSeeds[row.attempt - 1];
      const modelPath = join(models, row.execution.runId + '.json');
      const evaluatorPath = join(evaluators, row.execution.runId + '.json');
      originals.set(row.execution.runId, { model: await readFile(modelPath), evaluator: await readFile(evaluatorPath) });
      const model = JSON.parse(await readFile(modelPath));
      model.schema = 'omc-d06-model-usage-receipt/3';
      model.planSha256 = scoreEvidence.planSha256;
      model.seed = row.seed;
      const modelRaw = JSON.stringify(model);
      await writeFile(modelPath, modelRaw);
      row.execution.modelUsageReceiptSha256 = sha256(modelRaw);
      const evaluator = JSON.parse(await readFile(evaluatorPath));
      evaluator.value = scoreValues[row.conditionId][row.attempt - 1];
      const evaluatorRaw = JSON.stringify(evaluator);
      await writeFile(evaluatorPath, evaluatorRaw);
      row.outcome.value = evaluator.value;
      row.outcome.evaluatorReceiptSha256 = sha256(evaluatorRaw);
    }
    const scoreReport = await materialize(scorePlan, scoreEvidence, roots);
    assert.equal(scoreReport.status, 'READY_FOR_EFFECT_ANALYSIS');
    const baselineScore = scoreReport.conditions.find(row => row.id === 'baseline-without-tools');
    assert.deepEqual(
      { successfulTrials: baselineScore.successfulTrials, scoreCount: baselineScore.scoreCount,
        scoreSum: baselineScore.scoreSum, scoreMean: baselineScore.scoreMean },
      { successfulTrials: 2, scoreCount: 2, scoreSum: 4, scoreMean: 2 },
    );
    assert(!('passCount' in baselineScore));
    assert.deepEqual(
      scoreReport.pairedContrasts.summary,
      {
        bMinusA: { status: 'FINITE', count: 2, sum: 4, mean: 2 },
        cMinusA: { status: 'FINITE', count: 2, sum: 8, mean: 4 },
        dMinusA: { status: 'FINITE', count: 2, sum: 12, mean: 6 },
        interaction: { status: 'FINITE', count: 2, sum: 0, mean: 0 },
      },
    );
    const mismatchedSeed = structuredClone(scoreEvidence);
    const mismatchRow = mismatchedSeed.trials[0];
    const mismatchModelPath = join(models, mismatchRow.execution.runId + '.json');
    const validModelRaw = await readFile(mismatchModelPath);
    const mismatchModel = JSON.parse(validModelRaw);
    mismatchModel.seed = 'unregistered-seed';
    const mismatchRaw = JSON.stringify(mismatchModel);
    await writeFile(mismatchModelPath, mismatchRaw);
    mismatchRow.execution.modelUsageReceiptSha256 = sha256(mismatchRaw);
    await assert.rejects(materialize(scorePlan, mismatchedSeed, roots), /paired seed differs/);
    await writeFile(mismatchModelPath, validModelRaw);
    const failed = structuredClone(scoreEvidence);
    const failedRow = failed.trials.find(row => row.conditionId === 'baseline-with-tools' && row.attempt === 1);
    failedRow.status = 'FAILED';
    failedRow.tokenUsage = 7;
    failedRow.outcome.value = 'UNKNOWN';
    const failedReport = evaluate(scorePlan, failed);
    assert.equal(failedReport.totalTokenUsage, 648);
    assert.equal(failedReport.conditions.find(row => row.id === 'baseline-with-tools').tokenUsage, 107);
    assert.equal(failedReport.pairedContrasts.status, 'UNVERIFIED_RECEIPTS');
    assert.equal(failedReport.pairedContrasts.excludedByReason.FAILED_TRIAL, 1);
    assert.throws(() => preparePairedPlan(p, ['fixed-tool'], ['same-seed', 'same-seed']), /distinct fixed seeds/);
    const wrongSeed = structuredClone(scoreEvidence);
    wrongSeed.trials[0].seed = 'other-seed';
    assert.throws(() => evaluate(scorePlan, wrongSeed), /Trial seed differs/);
    const overflow = structuredClone(scoreEvidence);
    for (const row of overflow.trials) {
      const evaluatorPath = join(evaluators, row.execution.runId + '.json');
      const evaluator = JSON.parse(await readFile(evaluatorPath));
      evaluator.value = ['baseline-with-tools', 'rebalanced-with-tools'].includes(row.conditionId) ? 1e308 : 0;
      const evaluatorRaw = JSON.stringify(evaluator);
      await writeFile(evaluatorPath, evaluatorRaw);
      row.outcome.value = evaluator.value;
      row.outcome.evaluatorReceiptSha256 = sha256(evaluatorRaw);
    }
    const overflowReport = await materialize(scorePlan, overflow, roots);
    const overflowCell = overflowReport.conditions.find(cell => cell.id === 'baseline-with-tools');
    assert.equal(overflowCell.scoreAggregationStatus, 'NONFINITE_SUM');
    assert.equal(overflowCell.scoreSum, null);
    assert.equal(overflowCell.scoreCount, 2);
    assert.equal(overflowReport.pairedContrasts.summary.bMinusA.status, 'NONFINITE_SUM');
    assert.equal(overflowReport.pairedContrasts.summary.bMinusA.sum, null);
    assert.equal(overflowReport.pairedContrasts.summary.bMinusA.mean, null);
    for (const [runId, raw] of originals) {
      await writeFile(join(models, runId + '.json'), raw.model);
      await writeFile(join(evaluators, runId + '.json'), raw.evaluator);
    }
    const shuffled = structuredClone(ordered);
    shuffled.trials[0].sequence++;
    assert.throws(() => evaluate(fixed, shuffled), /registered position/);
    const noTool = ordered.trials.find(row => !row.execution.toolEvidence);
    const file = join(models, noTool.execution.runId + '.json');
    const unexpected = { ...JSON.parse(await readFile(file)), visibleToolIds: ['fixed-tool'] };
    await writeFile(file, JSON.stringify(unexpected));
    noTool.execution.modelUsageReceiptSha256 = sha256(JSON.stringify(unexpected));
    await assert.rejects(materialize(fixed, ordered, roots), /Visible tool menu differs/);
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('missing, unknown and factor-drift evidence stay incomplete or reject', () => {
  const p = plan(), one = trial(p, 'baseline-without-tools', 1);
  assert.equal(evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [one] }).status, 'INCOMPLETE');
  const drift = trial(p, 'baseline-with-tools', 1); drift.execution.toolEvidence = null;
  assert.throws(() => evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [drift] }), /Missing admitted tool evidence/);
  const receipt = trial(p, 'baseline-without-tools', 2); receipt.execution.ownerReceiptSha256 = 'missing';
  assert.throws(() => evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [receipt] }), /Missing execution receipt bindings/);
  const hidden = plan(); hidden.workload.hiddenEvaluationCommitment = 'not-a-digest';
  assert.throws(() => validatePlan(hidden), /Invalid fixed workload pin/);
});

test('fixed factor combinations reject duplicate or altered budgets', () => {
  const p = plan(); p.conditions[3].placementMode = 'baseline';
  assert.throws(() => validatePlan(p), /Condition does not match/);
  const q = plan(); q.budget.maxTotalTokens = 799;
  assert.throws(() => validatePlan(q), /Total token budget/);
});

test('score metric accepts finite scores, separates UNKNOWN, and never converts scores to verdicts', () => {
  const p = plan();
  p.acceptance.metric = 'HIDDEN_EVALUATOR_SCORE';
  const valid = trial(p, 'baseline-without-tools', 1, 'SUCCEEDED', 1.25);
  const report = evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [valid] });
  const condition = report.conditions[0];
  assert.deepEqual(
    { successfulTrials: condition.successfulTrials, scoreCount: condition.scoreCount,
      scoreSum: condition.scoreSum, scoreMean: condition.scoreMean },
    { successfulTrials: 1, scoreCount: 1, scoreSum: 1.25, scoreMean: 1.25 },
  );
  assert(!('passCount' in condition));
  const unknown = trial(p, 'baseline-without-tools', 1, 'SUCCEEDED', 'UNKNOWN');
  assert(evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [unknown] })
    .reasons.includes('UNKNOWN_TRIAL_REQUIRES_RECONCILIATION'));
  const nonFinite = trial(p, 'baseline-without-tools', 1, 'SUCCEEDED', Infinity);
  assert.throws(() => evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [nonFinite] }),
    /finite/);
  const failedWithScore = trial(p, 'baseline-without-tools', 1, 'FAILED', 1);
  assert.throws(() => evaluate(p, { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p), trials: [failedWithScore] }),
    /Unsettled/);
});

test('prepared worker input fixes the trial condition, visible tools, and receipt formats', () => {
  const fixed = preparePlan(plan(), ['fixed-tool']);
  const withoutTools = workerInput(fixed, 'worker-run-1', 1);
  const withTools = workerInput(fixed, 'worker-run-2', 2);
  assert.deepEqual(withoutTools.visibleToolIds, []);
  assert.deepEqual(withTools.visibleToolIds, ['fixed-tool']);
  assert.equal(withTools.conditionId, 'baseline-with-tools');
  assert.equal(withTools.attempt, 1);
  assert.equal(withTools.requiredReceipts.modelUsage, 'omc-d06-model-usage-receipt/2');
  assert.equal(withTools.requiredReceipts.evaluatorSha256, fixed.acceptance.evaluatorSha256);
  assert.throws(() => workerInput(plan(), 'worker-run-3', 1), /prepared version 2/);
  assert.throws(() => workerInput(fixed, 'worker-run-4', 9), /Invalid worker sequence/);
});

test('heldout commitment is created and revealed only from matching private bytes', async () => {
  const fixture = Buffer.from('fixture\nwith rubric\n'), salt = Buffer.from('sixteen-bytes-or-more-secret');
  const descriptor = createHoldoutCommitment(fixture, salt);
  const p = plan(); p.workload.hiddenEvaluationCommitment = descriptor.commitment;
  assert.equal(verifyHoldoutReveal(p, descriptor, fixture, salt).verified, true);
  assert.throws(() => verifyHoldoutReveal(p, descriptor, Buffer.from('changed'), salt), /Heldout fixture or salt differs/);
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-holdout-'));
  try {
    const fixturePath = join(directory, 'fixture.bin'), saltPath = join(directory, 'salt.bin');
    const commitmentPath = join(directory, 'commitment.json'), planPath = join(directory, 'plan.json');
    await Promise.all([writeFile(fixturePath, fixture, { mode: 0o600 }), writeFile(saltPath, salt, { mode: 0o600 })]);
    const commit = spawnSync(process.execPath, ['scripts/tool_growth_evaluation.mjs', 'holdout-commit', '--fixture', fixturePath, '--salt', saltPath],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(commit.status, 0, commit.stderr);
    const committed = JSON.parse(commit.stdout);
    assert.deepEqual(committed, descriptor);
    assert.deepEqual(Object.keys(committed).sort(), ['commitment', 'schema']);
    assert(!commit.stdout.includes(fixture.toString()) && !commit.stdout.includes(salt.toString()));
    await Promise.all([writeFile(commitmentPath, JSON.stringify(committed), { mode: 0o600 }), writeFile(planPath, JSON.stringify(p), { mode: 0o600 })]);
    const reveal = spawnSync(process.execPath, ['scripts/tool_growth_evaluation.mjs', 'holdout-reveal', '--plan', planPath,
      '--holdout-commitment', commitmentPath, '--fixture', fixturePath, '--salt', saltPath],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(reveal.status, 0, reveal.stderr);
    assert.equal(JSON.parse(reveal.stdout).verified, true);
    assert(!reveal.stdout.includes(fixture.toString()) && !reveal.stdout.includes(salt.toString()));
  } finally { await rm(directory, { recursive: true, force: true }); }
});

test('provider callbacks receive the fixed condition and return owner-issued raw receipts', async () => {
  const fixed = preparePlan(plan(), ['fixed-tool']);
  const execution = { hostUid: 'host:baseline', placementMode: 'baseline', runId: 'provider-run',
    executionBindingSha256: hex('a'), runRecordSha256: hex('b'), ownerReceiptSha256: hex('c'), toolEvidence: null };
  const output = Buffer.from('provider output');
  let evaluatorCalled = false;
  const result = await executeTrial(fixed, { execution, sequence: 1 }, {
    async invokeModel(input) {
      assert.equal(input.conditionId, 'baseline-without-tools');
      assert.deepEqual(input.visibleToolIds, []);
      assert.throws(() => { input.model.tokenBudget = 1; }, TypeError);
      assert.throws(() => { input.workload.uid = 'changed'; }, TypeError);
      assert.throws(() => { input.visibleToolIds.push('fixed-tool'); }, TypeError);
      const value = { schema: 'omc-d06-model-usage-receipt/2', runId: input.runId,
        executionBindingSha256: execution.executionBindingSha256, ownerReceiptSha256: execution.ownerReceiptSha256,
        model: input.model, workload: input.workload, tokenUsage: 37, outputSha256: sha256(output),
        planSha256: input.planSha256, sequence: input.sequence, visibleToolIds: input.visibleToolIds };
      return { output, usageReceipt: { raw: JSON.stringify(value), value } };
    },
    async evaluateHidden(context) {
      evaluatorCalled = true;
      assert.equal(context.output.toString(), output.toString());
      assert.deepEqual(context.workerInput.visibleToolIds, []);
      assert.throws(() => { context.workerInput.model.id = 'changed'; }, TypeError);
      assert.throws(() => { context.execution.ownerReceiptSha256 = hex('d'); }, TypeError);
      const value = { schema: 'omc-d06-hidden-evaluator-receipt/1', runId: context.workerInput.runId,
        ownerReceiptSha256: execution.ownerReceiptSha256, workload: context.workerInput.workload,
        evaluatorSha256: fixed.acceptance.evaluatorSha256, modelOutputSha256: context.outputSha256, value: 'PASS' };
      return { raw: JSON.stringify(value), value };
    },
  });
  assert(evaluatorCalled);
  assert.equal(result.trial.tokenUsage, 37);
  assert.equal(result.trial.outcome.value, 'PASS');
  assert.equal(result.trial.execution.modelUsageReceiptSha256, sha256(result.modelUsageReceipt));
  await assert.rejects(executeTrial(fixed, {
    execution: { ...execution, toolEvidence: { catalogSha256: hex('e'), requestId: execution.runId,
      runPayloadSha256: hex('f'), toolIds: ['fixed-tool'] } }, sequence: 1,
  }, { async invokeModel() { throw Error('tool validation must precede model execution'); }, async evaluateHidden() {} }),
  /Tool-free execution supplied tool evidence/);
  await assert.rejects(executeTrial(fixed, { execution, sequence: 1 }, {
    async invokeModel(input) {
      const value = { schema: 'omc-d06-model-usage-receipt/2', runId: input.runId,
        executionBindingSha256: execution.executionBindingSha256, ownerReceiptSha256: execution.ownerReceiptSha256,
        model: input.model, workload: input.workload, tokenUsage: 101, outputSha256: sha256(output),
        planSha256: input.planSha256, sequence: input.sequence, visibleToolIds: input.visibleToolIds };
      return { output, usageReceipt: { raw: JSON.stringify(value), value } };
    },
    async evaluateHidden() { throw Error('budget validation must precede evaluation'); },
  }), /token budget exceeded/);
  await assert.rejects(executeTrial(fixed, { execution, sequence: 1 }, {
    async invokeModel(input) {
      const value = { schema: 'omc-d06-model-usage-receipt/2', runId: input.runId,
        executionBindingSha256: execution.executionBindingSha256, ownerReceiptSha256: hex('d'),
        model: input.model, workload: input.workload, tokenUsage: 37, outputSha256: sha256(output),
        planSha256: input.planSha256, sequence: input.sequence, visibleToolIds: input.visibleToolIds };
      return { output, usageReceipt: { raw: JSON.stringify(value), value } };
    },
    async evaluateHidden() { throw Error('owner binding validation must precede evaluation'); },
  }), /owner receipt differs/);
});

test('score metric executeTrial preserves the evaluator number without applying a threshold', async () => {
  const fixed = preparePairedPlan(plan(), ['fixed-tool'], ['seed-one', 'seed-two']);
  fixed.acceptance.metric = 'HIDDEN_EVALUATOR_SCORE';
  const execution = { hostUid: 'host:baseline', placementMode: 'baseline', runId: 'score-provider-run',
    executionBindingSha256: hex('a'), runRecordSha256: hex('b'), ownerReceiptSha256: hex('c'), toolEvidence: null };
  const output = Buffer.from('score-provider-output');
  const result = await executeTrial(fixed, { execution, sequence: 1 }, {
    async invokeModel(input) {
      const value = { schema: input.requiredReceipts.modelUsage, runId: input.runId,
        executionBindingSha256: execution.executionBindingSha256, ownerReceiptSha256: execution.ownerReceiptSha256,
        model: input.model, workload: input.workload, tokenUsage: 3, outputSha256: sha256(output),
        planSha256: input.planSha256, sequence: input.sequence, visibleToolIds: input.visibleToolIds, seed: input.seed };
      return { output, usageReceipt: { raw: JSON.stringify(value), value } };
    },
    async evaluateHidden(context) {
      const value = { schema: context.workerInput.requiredReceipts.hiddenEvaluator, runId: context.workerInput.runId,
        ownerReceiptSha256: execution.ownerReceiptSha256, workload: context.workerInput.workload,
        evaluatorSha256: fixed.acceptance.evaluatorSha256, modelOutputSha256: context.outputSha256, value: 2.75 };
      return { raw: JSON.stringify(value), value };
    },
  });
  assert.equal(result.trial.outcome.value, 2.75);
  assert.equal(result.trial.seed, 'seed-one');
  assert.equal(JSON.parse(result.modelUsageReceipt).seed, 'seed-one');
  assert.equal(result.trial.status, 'SUCCEEDED');
});

test('CLI returns a bounded incomplete result until every condition is observed', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-d06-contract-'));
  try {
    const p = plan(), evidence = { schema: 'omc-d06-four-condition-trials/1', planSha256: digest(p),
      trials: [trial(p, 'baseline-without-tools', 1)] };
    const planPath = join(directory, 'plan.json'), trialsPath = join(directory, 'trials.json');
    await writeFile(planPath, JSON.stringify(p), { mode: 0o600 });
    await writeFile(trialsPath, JSON.stringify(evidence), { mode: 0o600 });
    const prepare = spawnSync('python3', ['-B', 'cli.py', 'tool-evaluation', 'prepare', '--plan', planPath, '--tool-id', 'fixed-tool'],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(prepare.status, 0, prepare.stderr);
    const fixed = JSON.parse(prepare.stdout);
    assert.deepEqual(fixed.trialOrder, [...p.conditions.map(c => c.id), ...p.conditions.slice(1).map(c => c.id), p.conditions[0].id]);
    assert.deepEqual(fixed.enabledToolIds, ['fixed-tool']);
    const worker = spawnSync('python3', ['-B', 'cli.py', 'tool-evaluation', 'worker-input', '--plan', planPath, '--run-id', 'worker-run', '--sequence', '1'],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(worker.status, 2, worker.stderr);
    const fixedPath = join(directory, 'fixed-plan.json'); await writeFile(fixedPath, JSON.stringify(fixed), { mode: 0o600 });
    const admitted = spawnSync('python3', ['-B', 'cli.py', 'tool-evaluation', 'worker-input', '--plan', fixedPath, '--run-id', 'worker-run', '--sequence', '1'],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(admitted.status, 0, admitted.stderr);
    assert.deepEqual(JSON.parse(admitted.stdout).visibleToolIds, []);
    const paired = spawnSync('python3', ['-B', 'cli.py', 'tool-evaluation', 'prepare', '--plan', planPath,
      '--tool-id', 'fixed-tool', '--seed', 'pair-one', '--seed', 'pair-two'],
    { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(paired.status, 0, paired.stderr);
    const pairedPlan = JSON.parse(paired.stdout);
    assert.equal(pairedPlan.schema, 'omc-d06-four-condition-plan/3');
    assert.deepEqual(pairedPlan.pairedSeeds, ['pair-one', 'pair-two']);
    const pairedPath = join(directory, 'paired-plan.json'); await writeFile(pairedPath, JSON.stringify(pairedPlan), { mode: 0o600 });
    const pairedInput = spawnSync('python3', ['-B', 'cli.py', 'tool-evaluation', 'worker-input', '--plan', pairedPath, '--run-id', 'paired-worker', '--sequence', '5'],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(pairedInput.status, 0, pairedInput.stderr);
    assert.deepEqual(JSON.parse(pairedInput.stdout).seed, 'pair-two');
    const result = spawnSync(process.execPath, ['scripts/tool_growth_evaluation.mjs', 'evaluate', '--plan', planPath, '--trials', trialsPath],
      { cwd: new URL('../', import.meta.url), encoding: 'utf8' });
    assert.equal(result.status, 0, result.stderr);
    assert.equal(JSON.parse(result.stdout).status, 'INCOMPLETE');
  } finally { await rm(directory, { recursive: true, force: true }); }
});
