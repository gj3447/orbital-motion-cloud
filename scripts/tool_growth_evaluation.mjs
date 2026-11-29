#!/usr/bin/env node
/**
 * Seal and evaluate the D06 four-condition experiment contract.
 *
 * This tool never calls a model, selects a host, or supplies hidden answers.
 * A task owner writes the observed trial evidence after each real execution.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { spawn } from 'node:child_process';
import { lstat, readdir, readFile, realpath } from 'node:fs/promises';
import { isAbsolute, relative, resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const PLAN_SCHEMA = 'omc-d06-four-condition-plan/1';
const ORDERED_PLAN_SCHEMA = 'omc-d06-four-condition-plan/2';
const PAIRED_PLAN_SCHEMA = 'omc-d06-four-condition-plan/3';
const TRIALS_SCHEMA = 'omc-d06-four-condition-trials/1';
const REPORT_SCHEMA = 'omc-d06-four-condition-report/1';
const WORKER_INPUT_SCHEMA = 'omc-d06-worker-input/1';
const HOLDOUT_COMMITMENT_SCHEMA = 'omc-d06-holdout-commitment/1';
const HOLDOUT_REVEAL_SCHEMA = 'omc-d06-holdout-reveal/1';
const MAX_TRIALS = 32;
const PHYSICAL_ROUTE_HELPER = fileURLToPath(new URL('./d06_physical_route_evidence.py', import.meta.url));
const sha = value => createHash('sha256').update(value).digest('hex');
const normalize = value => {
  if (Array.isArray(value)) return value.map(normalize);
  if (value && typeof value === 'object') return Object.fromEntries(Object.keys(value).sort().map(key => [key, normalize(value[key])]));
  return value;
};
const canonical = value => JSON.stringify(normalize(value));
const hex = value => typeof value === 'string' && /^[a-f0-9]{64}$/.test(value);
const id = value => typeof value === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(value);
const exact = (value, keys) => assert(value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).sort().join('|') === [...keys].sort().join('|'), 'Unexpected fields');
const positive = (value, name) => assert(Number.isInteger(value) && value > 0, 'Invalid ' + name);
const seed = value => (typeof value === 'string' && value.length > 0 && value.length <= 128 && !value.includes('\0')) ||
  (Number.isSafeInteger(value) && value >= 0);

const expectedCondition = new Map([
  ['baseline-without-tools', { toolsEnabled: false, placementMode: 'baseline' }],
  ['baseline-with-tools', { toolsEnabled: true, placementMode: 'baseline' }],
  ['rebalanced-without-tools', { toolsEnabled: false, placementMode: 'rebalanced' }],
  ['rebalanced-with-tools', { toolsEnabled: true, placementMode: 'rebalanced' }],
]);

const boundedJson = async (path, maximum = 1024 * 1024) => {
  assert.equal(await realpath(path), resolve(path), 'Indirect evidence path');
  const info = await lstat(path);
  assert(info.isFile() && !path.includes('\0') && info.size <= maximum, 'Expected bounded regular JSON evidence');
  const raw = await readFile(path); assert(raw.length === info.size && raw.length <= maximum, 'Evidence changed while reading');
  return { raw, value: JSON.parse(raw) };
};

const directChild = (root, name) => {
  assert(id(name), 'Invalid evidence run ID');
  const target = resolve(root, name), base = resolve(root), path = relative(base, target);
  assert(!isAbsolute(path) && path !== '..' && !path.startsWith('../'), 'Evidence path escapes its root');
  return target;
};
const directEvidenceFile = (root, runId) => {
  const base = resolve(root), target = resolve(base, runId + '.json'), path = relative(base, target);
  assert(!isAbsolute(path) && path !== '..' && !path.startsWith('../'), 'Evidence path escapes its root');
  return target;
};

const physicalRouteEvidence = async (trials, runsRoot, catalogRoot) => {
  if (catalogRoot === null) return Object.freeze({ schema: 'omc-d06-physical-route-evidence/1',
    status: 'NOT_REQUESTED', comparison: 'NOT_EVALUATED', routes: [],
    baselinePhysicalHosts: [], rebalancedPhysicalHosts: [] });
  assert(typeof catalogRoot === 'string' && catalogRoot, 'Catalog snapshot root is required');
  const request = { schema: 'omc-d06-physical-route-helper-request/1', trials: trials.map(trial => ({
    runId: trial.execution.runId, runRecordSha256: trial.execution.runRecordSha256,
    executionHostUid: trial.execution.hostUid, executionBindingSha256: trial.execution.executionBindingSha256,
    programId: trial.workload.programId, inputSha256: trial.workload.inputSha256,
    placementMode: trial.execution.placementMode, trialStatus: trial.status,
  })) };
  const raw = Buffer.from(JSON.stringify(request));
  assert(raw.length <= 128 * 1024, 'Physical route request exceeds the bound');
  const result = await new Promise((resolveResult, rejectResult) => {
    const child = spawn('/usr/bin/python3', ['-B', PHYSICAL_ROUTE_HELPER, '--runs-root', runsRoot,
      '--catalog-root', catalogRoot], { stdio: ['pipe', 'pipe', 'pipe'] });
    const stdout = [], stderr = [];
    let bytes = 0, finished = false;
    const timeout = setTimeout(() => { child.kill('SIGTERM'); }, 10_000);
    const collect = (target, chunk) => {
      bytes += chunk.length;
      if (bytes > 1024 * 1024) { child.kill('SIGTERM'); return; }
      target.push(chunk);
    };
    child.stdout.on('data', chunk => collect(stdout, chunk));
    child.stderr.on('data', chunk => collect(stderr, chunk));
    child.on('error', rejectResult);
    child.on('close', code => {
      if (finished) return;
      finished = true; clearTimeout(timeout);
      if (code !== 0) return rejectResult(new Error('Physical route helper failed: ' + Buffer.concat(stderr).toString('utf8').slice(-240)));
      try { resolveResult(JSON.parse(Buffer.concat(stdout).toString('utf8'))); }
      catch (error) { rejectResult(error); }
    });
    child.stdin.end(raw);
  });
  exact(result, ['routes', 'schema']);
  assert.equal(result.schema, 'omc-d06-physical-route-helper-result/1', 'Physical route helper schema');
  assert(Array.isArray(result.routes) && result.routes.length === trials.length, 'Physical route helper coverage');
  const routes = result.routes;
  for (let index = 0; index < trials.length; index += 1) {
    const route = routes[index], trial = trials[index];
    exact(route, ['catalogSha256', 'executionHostUid', 'observedAtEpoch', 'physicalHostUid', 'placementMode', 'reason', 'runId', 'status', 'ttlSeconds']);
    assert.equal(route.runId, trial.execution.runId, 'Physical route run differs');
    assert.equal(route.executionHostUid, trial.execution.hostUid, 'Physical route host differs');
    assert.equal(route.placementMode, trial.execution.placementMode, 'Physical route placement differs');
  }
  const successful = trials.filter(trial => trial.status === 'SUCCEEDED');
  const byRun = new Map(routes.map(route => [route.runId, route]));
  const baseline = new Set(), rebalanced = new Set();
  let incomplete = false;
  for (const trial of successful) {
    const route = byRun.get(trial.execution.runId);
    if (!route || route.status !== 'VERIFIED') { incomplete = true; continue; }
    (trial.execution.placementMode === 'baseline' ? baseline : rebalanced).add(route.physicalHostUid);
  }
  const hasBaseline = successful.some(trial => trial.execution.placementMode === 'baseline');
  const hasRebalanced = successful.some(trial => trial.execution.placementMode === 'rebalanced');
  const comparison = hasBaseline && hasRebalanced ? (incomplete ? 'INCOMPLETE' :
    [...rebalanced].some(host => baseline.has(host)) ? 'SAME_PHYSICAL_PARENT' : 'DISTINCT_PHYSICAL_PARENTS') : 'NOT_APPLICABLE';
  return Object.freeze({ schema: 'omc-d06-physical-route-evidence/1',
    status: routes.every(route => route.status === 'VERIFIED') ? 'VERIFIED' : 'INCOMPLETE', comparison, routes,
    baselinePhysicalHosts: [...baseline].sort(), rebalancedPhysicalHosts: [...rebalanced].sort() });
};

const privateBytes = async (path, maximum, label) => {
  const resolved = await realpath(path);
  assert.equal(resolved, resolve(path), 'Indirect ' + label + ' path');
  const info = await lstat(path);
  assert(info.isFile() && info.size > 0 && info.size <= maximum, 'Expected bounded private ' + label + ' file');
  const raw = await readFile(path);
  assert.equal(raw.length, info.size, label + ' changed while read');
  return raw;
};

const holdoutDigest = (fixture, salt) => {
  const result = createHash('sha256');
  for (const part of [Buffer.from(HOLDOUT_COMMITMENT_SCHEMA + '\0'), Buffer.from(String(salt.length) + '\0'), salt,
    Buffer.from(String(fixture.length) + '\0'), fixture]) result.update(part);
  return result.digest('hex');
};

export function createHoldoutCommitment(fixture, salt) {
  assert(Buffer.isBuffer(fixture) && fixture.length > 0 && fixture.length <= 1024 * 1024,
    'Heldout fixture bytes are required');
  assert(Buffer.isBuffer(salt) && salt.length >= 16 && salt.length <= 64 * 1024,
    'Private holdout salt must be 16 bytes or more');
  return Object.freeze({ schema: HOLDOUT_COMMITMENT_SCHEMA, commitment: holdoutDigest(fixture, salt) });
}

export function verifyHoldoutReveal(plan, descriptor, fixture, salt) {
  validatePlan(plan);
  exact(descriptor, ['commitment', 'schema']);
  assert.equal(descriptor.schema, HOLDOUT_COMMITMENT_SCHEMA, 'Unknown holdout commitment schema');
  assert(hex(descriptor.commitment),
    'Invalid holdout commitment fields');
  const expected = createHoldoutCommitment(fixture, salt);
  assert.deepEqual(descriptor, expected, 'Heldout fixture or salt differs from commitment');
  assert.equal(plan.workload.hiddenEvaluationCommitment, descriptor.commitment,
    'Plan hidden evaluation commitment differs');
  return Object.freeze({ schema: HOLDOUT_REVEAL_SCHEMA, verified: true, commitment: descriptor.commitment });
}

export function digest(value) { return sha(Buffer.from(canonical(value))); }

export function validatePlan(plan) {
  const paired = plan?.schema === PAIRED_PLAN_SCHEMA;
  const ordered = paired || plan?.schema === ORDERED_PLAN_SCHEMA;
  assert(ordered || plan?.schema === PLAN_SCHEMA, 'Unknown plan schema');
  exact(plan, ['acceptance', 'budget', 'conditions', 'model', 'schema', 'workload',
    ...(ordered ? ['trialOrder', 'enabledToolIds'] : []), ...(paired ? ['pairedSeeds'] : [])]);
  exact(plan.workload, ['hiddenEvaluationCommitment', 'inputSha256', 'programId', 'revision', 'taskSetSha256', 'uid']);
  assert(id(plan.workload.uid) && id(plan.workload.programId) && hex(plan.workload.inputSha256) &&
    hex(plan.workload.revision) && hex(plan.workload.taskSetSha256) &&
    hex(plan.workload.hiddenEvaluationCommitment), 'Invalid fixed workload pin');
  exact(plan.model, ['id', 'revision', 'tokenBudget']);
  assert(id(plan.model.id) && hex(plan.model.revision), 'Invalid model pin'); positive(plan.model.tokenBudget, 'token budget');
  exact(plan.budget, ['maxTotalTokens', 'trialsPerCondition']);
  positive(plan.budget.trialsPerCondition, 'trials per condition');
  assert(plan.budget.trialsPerCondition * expectedCondition.size <= MAX_TRIALS, 'Trial budget exceeds bound');
  assert(Number.isInteger(plan.budget.maxTotalTokens) && plan.budget.maxTotalTokens >=
    plan.model.tokenBudget * plan.budget.trialsPerCondition * expectedCondition.size, 'Total token budget cannot fund all trials');
  exact(plan.acceptance, ['evaluatorSha256', 'minimumSuccessfulTrialsPerCondition', 'metric']);
  positive(plan.acceptance.minimumSuccessfulTrialsPerCondition, 'minimum successful trials');
  assert(plan.acceptance.minimumSuccessfulTrialsPerCondition <= plan.budget.trialsPerCondition, 'Success threshold exceeds planned trials');
  assert(hex(plan.acceptance.evaluatorSha256) && ['HIDDEN_EVALUATOR_VERDICT', 'HIDDEN_EVALUATOR_SCORE'].includes(plan.acceptance.metric), 'Unknown hidden metric');
  assert(Array.isArray(plan.conditions) && plan.conditions.length === expectedCondition.size, 'Exactly four conditions required');
  const seen = new Set();
  for (const condition of plan.conditions) {
    exact(condition, ['id', 'placementMode', 'toolsEnabled']);
    assert(expectedCondition.has(condition.id) && !seen.has(condition.id), 'Missing or duplicate condition');
    assert.deepEqual({ toolsEnabled: condition.toolsEnabled, placementMode: condition.placementMode }, expectedCondition.get(condition.id),
      'Condition does not match its fixed factor levels');
    seen.add(condition.id);
  }
  if (ordered) {
    assert(Array.isArray(plan.enabledToolIds) && plan.enabledToolIds.length > 0 &&
      plan.enabledToolIds.every(id) && new Set(plan.enabledToolIds).size === plan.enabledToolIds.length,
    'Expected a distinct, nonempty visible tool list');
    assert(Array.isArray(plan.trialOrder) && plan.trialOrder.length === plan.budget.trialsPerCondition * seen.size,
      'Trial order must cover the fixed budget');
    for (const condition of seen) {
      assert.equal(plan.trialOrder.filter(value => value === condition).length, plan.budget.trialsPerCondition,
        'Trial order must cover each condition');
    }
  }
  if (paired) {
    assert(Array.isArray(plan.pairedSeeds) && plan.pairedSeeds.length === plan.budget.trialsPerCondition &&
      plan.pairedSeeds.every(seed) && new Set(plan.pairedSeeds.map(value => canonical(value))).size === plan.pairedSeeds.length,
    'Paired plan requires distinct fixed seeds for every round');
  }
  return plan;
}

// Rotate the first condition across rounds. Owners can also supply their own fixed order in a v2 plan.
export function preparePlan(plan, enabledToolIds) {
  validatePlan(plan);
  assert.equal(plan.schema, PLAN_SCHEMA, 'Prepare expects a version 1 plan');
  const ids = plan.conditions.map(condition => condition.id);
  const trialOrder = [];
  for (let round = 0; round < plan.budget.trialsPerCondition; round++) {
    for (let slot = 0; slot < ids.length; slot++) trialOrder.push(ids[(round + slot) % ids.length]);
  }
  return validatePlan({ ...plan, schema: ORDERED_PLAN_SCHEMA, trialOrder, enabledToolIds });
}

export function preparePairedPlan(plan, enabledToolIds, pairedSeeds) {
  const ordered = preparePlan(plan, enabledToolIds);
  assert(Array.isArray(pairedSeeds), 'Paired seeds are required');
  return validatePlan({ ...ordered, schema: PAIRED_PLAN_SCHEMA, pairedSeeds });
}

// This is a sealed instruction for an already-authorized worker.  It carries no
// credentials, hidden answer, model invocation, or host selection.
export function workerInput(plan, runId, sequence) {
  validatePlan(plan);
  assert(plan.schema === ORDERED_PLAN_SCHEMA || plan.schema === PAIRED_PLAN_SCHEMA,
    'Worker input requires a prepared version 2 or 3 plan');
  assert(id(runId), 'Invalid worker run ID');
  assert(Number.isInteger(sequence) && sequence >= 1 && sequence <= plan.trialOrder.length, 'Invalid worker sequence');
  const conditionId = plan.trialOrder[sequence - 1];
  const condition = expectedCondition.get(conditionId);
  const attempt = plan.trialOrder.slice(0, sequence).filter(value => value === conditionId).length;
  const visibleToolIds = condition.toolsEnabled ? plan.enabledToolIds : [];
  return {
    schema: WORKER_INPUT_SCHEMA, planSha256: digest(plan), runId, sequence, attempt, conditionId,
    workload: plan.workload, model: plan.model, placementMode: condition.placementMode, visibleToolIds,
    ...(plan.schema === PAIRED_PLAN_SCHEMA ? { seed: plan.pairedSeeds[attempt - 1] } : {}),
    requiredReceipts: {
      modelUsage: 'omc-d06-model-usage-receipt/' + (plan.schema === PAIRED_PLAN_SCHEMA ? '3' : '2'),
      hiddenEvaluator: 'omc-d06-hidden-evaluator-receipt/1',
      evaluatorSha256: plan.acceptance.evaluatorSha256,
    },
  };
}

const ownerResult = (result, label) => {
  assert(result && typeof result === 'object' && !Array.isArray(result), 'Missing ' + label + ' result');
  assert(Buffer.isBuffer(result.raw) || typeof result.raw === 'string', label + ' raw bytes are required');
  const raw = Buffer.isBuffer(result.raw) ? Buffer.from(result.raw) : Buffer.from(result.raw);
  assert(raw.length > 0 && raw.length <= 1024 * 1024, label + ' raw bytes exceed the bound');
  assert(result.value && typeof result.value === 'object' && !Array.isArray(result.value), label + ' value is required');
  const parsed = JSON.parse(raw.toString('utf8'));
  assert.deepEqual(parsed, result.value, label + ' raw/value identity differs');
  return { raw, value: immutableJson(parsed) };
};

const outputBytes = (value, label) => {
  assert(Buffer.isBuffer(value) || typeof value === 'string', label + ' output is required');
  const raw = Buffer.isBuffer(value) ? Buffer.from(value) : Buffer.from(value);
  assert(raw.length > 0 && raw.length <= 1024 * 1024, label + ' output exceeds the bound');
  return raw;
};

const immutableJson = value => {
  if (Array.isArray(value)) return Object.freeze(value.map(immutableJson));
  if (value && typeof value === 'object') {
    return Object.freeze(Object.fromEntries(Object.entries(value).map(([key, item]) => [key, immutableJson(item)])));
  }
  return value;
};

/**
 * Invoke distinct owner callbacks for one preregistered D06 trial.
 *
 * The callbacks issue their own raw receipts. This adapter only constrains their
 * inputs and returns those bytes plus a trial declaration for materialize().
 * Separate callbacks preserve a call boundary but do not attest independent
 * institutions or evaluation governance.
 */
export async function executeTrial(plan, { execution, sequence }, { invokeModel, evaluateHidden }) {
  validatePlan(plan);
  assert(plan.schema === ORDERED_PLAN_SCHEMA || plan.schema === PAIRED_PLAN_SCHEMA,
    'Trial execution requires a prepared version 2 or 3 plan');
  assert(typeof invokeModel === 'function' && typeof evaluateHidden === 'function' && invokeModel !== evaluateHidden,
    'Distinct model and hidden evaluator callbacks are required');
  const pinnedExecution = immutableJson(execution);
  exact(pinnedExecution, ['executionBindingSha256', 'hostUid', 'ownerReceiptSha256', 'placementMode', 'runId', 'runRecordSha256', 'toolEvidence']);
  assert(id(pinnedExecution.runId) && typeof pinnedExecution.hostUid === 'string' && /^host:[a-z][a-z0-9-]{0,63}$/.test(pinnedExecution.hostUid),
    'Invalid owner execution identity');
  assert(hex(pinnedExecution.executionBindingSha256) && hex(pinnedExecution.runRecordSha256) && hex(pinnedExecution.ownerReceiptSha256),
    'Missing owner execution receipts');
  const input = immutableJson(workerInput(plan, pinnedExecution.runId, sequence));
  assert.equal(pinnedExecution.placementMode, input.placementMode, 'Owner route differs from the preregistered condition');
  if (input.visibleToolIds.length) {
    assert(pinnedExecution.toolEvidence !== null, 'Tool-enabled execution lacks tool evidence');
    exact(pinnedExecution.toolEvidence, ['catalogSha256', 'requestId', 'runPayloadSha256', 'toolIds']);
    assert(hex(pinnedExecution.toolEvidence.catalogSha256) && hex(pinnedExecution.toolEvidence.runPayloadSha256) &&
      pinnedExecution.toolEvidence.requestId === input.runId && Array.isArray(pinnedExecution.toolEvidence.toolIds) &&
      pinnedExecution.toolEvidence.toolIds.length > 0 && pinnedExecution.toolEvidence.toolIds.every(id),
    'Invalid tool execution evidence');
    assert(pinnedExecution.toolEvidence.toolIds.every(tool => input.visibleToolIds.includes(tool)),
      'Execution used a tool outside the preregistered menu');
  } else assert.equal(pinnedExecution.toolEvidence, null, 'Tool-free execution supplied tool evidence');
  const modelResult = await invokeModel(input);
  const output = outputBytes(modelResult?.output, 'Model');
  const model = ownerResult(modelResult?.usageReceipt, 'Model usage receipt');
  const modelValue = model.value;
  exact(modelValue, ['executionBindingSha256', 'model', 'outputSha256', 'ownerReceiptSha256', 'runId', 'schema',
    'tokenUsage', 'workload', 'planSha256', 'sequence', 'visibleToolIds',
    ...(plan.schema === PAIRED_PLAN_SCHEMA ? ['seed'] : [])]);
  assert.equal(modelValue.schema, 'omc-d06-model-usage-receipt/' + (plan.schema === PAIRED_PLAN_SCHEMA ? '3' : '2'),
    'Unknown model usage receipt');
  assert.equal(modelValue.runId, input.runId, 'Model receipt run differs');
  if (plan.schema === PAIRED_PLAN_SCHEMA) assert.deepEqual(modelValue.seed, input.seed, 'Model receipt seed differs');
  assert.equal(modelValue.planSha256, input.planSha256, 'Model receipt plan differs');
  assert.equal(modelValue.sequence, input.sequence, 'Model receipt sequence differs');
  assert.deepEqual(modelValue.model, input.model, 'Model receipt model differs');
  assert.deepEqual(modelValue.workload, input.workload, 'Model receipt workload differs');
  assert.deepEqual(modelValue.visibleToolIds, input.visibleToolIds, 'Model received a different tool menu');
  assert.equal(modelValue.executionBindingSha256, pinnedExecution.executionBindingSha256, 'Model receipt execution binding differs');
  assert.equal(modelValue.ownerReceiptSha256, pinnedExecution.ownerReceiptSha256, 'Model receipt owner receipt differs');
  assert(Number.isInteger(modelValue.tokenUsage) && modelValue.tokenUsage >= 0 &&
    modelValue.tokenUsage <= input.model.tokenBudget, 'Model token budget exceeded');
  assert.equal(modelValue.outputSha256, sha(output), 'Model output digest differs');
  const evaluatorResult = await evaluateHidden(Object.freeze({
    workerInput: input,
    execution: pinnedExecution,
    output: Buffer.from(output),
    outputSha256: modelValue.outputSha256,
    modelUsageReceipt: Buffer.from(model.raw),
  }));
  const evaluator = ownerResult(evaluatorResult, 'Hidden evaluator receipt');
  const evaluatorValue = evaluator.value;
  exact(evaluatorValue, ['evaluatorSha256', 'modelOutputSha256', 'ownerReceiptSha256', 'runId', 'schema', 'value', 'workload']);
  assert.equal(evaluatorValue.schema, input.requiredReceipts.hiddenEvaluator, 'Unknown hidden evaluator receipt');
  assert.equal(evaluatorValue.runId, input.runId, 'Hidden evaluator run differs');
  assert.equal(evaluatorValue.ownerReceiptSha256, pinnedExecution.ownerReceiptSha256, 'Hidden evaluator owner receipt differs');
  assert.deepEqual(evaluatorValue.workload, input.workload, 'Hidden evaluator workload differs');
  assert.equal(evaluatorValue.evaluatorSha256, input.requiredReceipts.evaluatorSha256, 'Hidden evaluator identity differs');
  assert.equal(evaluatorValue.modelOutputSha256, modelValue.outputSha256, 'Evaluator did not score the model output');
  validateOutcomeValue(plan.acceptance.metric, evaluatorValue.value, 'SUCCEEDED');
  const trial = {
    attempt: input.attempt, sequence: input.sequence, conditionId: input.conditionId, status: 'SUCCEEDED',
    tokenUsage: modelValue.tokenUsage, model: input.model, workload: input.workload,
    execution: { ...pinnedExecution, modelUsageReceiptSha256: sha(model.raw) },
    outcome: { evaluatorSha256: evaluatorValue.evaluatorSha256, evaluatorReceiptSha256: sha(evaluator.raw), value: evaluatorValue.value },
    ...(plan.schema === PAIRED_PLAN_SCHEMA ? { seed: input.seed } : {}),
  };
  validateTrial(trial, plan, new Set(plan.conditions.map(condition => condition.id)));
  return { schema: 'omc-d06-executed-trial/1', workerInput: input, trial, output, modelUsageReceipt: model.raw,
    hiddenEvaluatorReceipt: evaluator.raw };
}

function validateTrial(trial, plan, conditionIds) {
  const paired = plan.schema === PAIRED_PLAN_SCHEMA;
  exact(trial, ['attempt', 'conditionId', 'execution', 'model', 'outcome', 'sequence', 'status', 'tokenUsage', 'workload',
    ...(paired ? ['seed'] : [])]);
  positive(trial.attempt, 'attempt'); assert(conditionIds.has(trial.conditionId), 'Unknown condition');
  positive(trial.sequence, 'trial sequence');
  assert(trial.attempt <= plan.budget.trialsPerCondition &&
    trial.sequence <= plan.conditions.length * plan.budget.trialsPerCondition, 'Trial outside the fixed budget');
  if (plan.schema !== PLAN_SCHEMA) {
    assert.equal(plan.trialOrder[trial.sequence - 1], trial.conditionId, 'Trial differs from its registered position');
    const occurrence = plan.trialOrder.slice(0, trial.sequence).filter(condition => condition === trial.conditionId).length;
    assert.equal(trial.attempt, occurrence, 'Attempt differs from its registered position');
  }
  if (paired) {
    assert(seed(trial.seed) && Object.is(trial.seed, plan.pairedSeeds[trial.attempt - 1]),
      'Trial seed differs from its paired round');
  }
  assert(['SUCCEEDED', 'FAILED', 'UNKNOWN'].includes(trial.status), 'Unknown trial status');
  exact(trial.model, ['id', 'revision', 'tokenBudget']);
  assert.deepEqual(trial.model, plan.model, 'Model or token budget drift');
  exact(trial.workload, ['hiddenEvaluationCommitment', 'inputSha256', 'programId', 'revision', 'taskSetSha256', 'uid']);
  assert.deepEqual(trial.workload, plan.workload, 'Workload or hidden evaluation drift');
  exact(trial.execution, ['executionBindingSha256', 'hostUid', 'modelUsageReceiptSha256', 'ownerReceiptSha256', 'placementMode', 'runId', 'runRecordSha256', 'toolEvidence']);
  assert(typeof trial.execution.hostUid === 'string' && /^host:[a-z][a-z0-9-]{0,63}$/.test(trial.execution.hostUid), 'Invalid execution host');
  assert(id(trial.execution.runId), 'Invalid evidence run ID');
  assert(hex(trial.execution.executionBindingSha256) && hex(trial.execution.runRecordSha256) &&
    hex(trial.execution.ownerReceiptSha256) && hex(trial.execution.modelUsageReceiptSha256),
    'Missing execution receipt bindings');
  assert.equal(trial.execution.placementMode, expectedCondition.get(trial.conditionId).placementMode, 'Placement factor drift');
  const expectsTools = expectedCondition.get(trial.conditionId).toolsEnabled;
  if (expectsTools) {
    assert(trial.execution.toolEvidence !== null, 'Missing admitted tool evidence');
    exact(trial.execution.toolEvidence, ['catalogSha256', 'requestId', 'runPayloadSha256', 'toolIds']);
    assert(hex(trial.execution.toolEvidence.catalogSha256) && Array.isArray(trial.execution.toolEvidence.toolIds) &&
      trial.execution.toolEvidence.toolIds.length === 1 && trial.execution.toolEvidence.toolIds.every(id) &&
      hex(trial.execution.toolEvidence.runPayloadSha256), 'Missing admitted tool evidence');
    assert.equal(trial.execution.toolEvidence.requestId, trial.execution.runId, 'Tool request is not bound to this trial');
  } else assert.equal(trial.execution.toolEvidence, null, 'Tool-free condition cannot claim a tool');
  assert(Number.isInteger(trial.tokenUsage) && 0 <= trial.tokenUsage && trial.tokenUsage <= plan.model.tokenBudget, 'Token usage exceeds fixed budget');
  exact(trial.outcome, ['evaluatorReceiptSha256', 'evaluatorSha256', 'value']);
  assert(hex(trial.outcome.evaluatorSha256) && trial.outcome.evaluatorSha256 === plan.acceptance.evaluatorSha256 &&
    hex(trial.outcome.evaluatorReceiptSha256), 'Invalid hidden outcome');
  validateOutcomeValue(plan.acceptance.metric, trial.outcome.value, trial.status);
  return trial;
}

function validateOutcomeValue(metric, value, status) {
  if (status !== 'SUCCEEDED') {
    assert.equal(value, 'UNKNOWN', 'Unsettled trial cannot receive an outcome');
    return;
  }
  if (metric === 'HIDDEN_EVALUATOR_VERDICT') {
    assert(['PASS', 'FAIL', 'UNKNOWN'].includes(value), 'Invalid hidden evaluator verdict');
    return;
  }
  assert(metric === 'HIDDEN_EVALUATOR_SCORE', 'Unknown hidden metric');
  assert(value === 'UNKNOWN' || (typeof value === 'number' && Number.isFinite(value)),
    'Hidden evaluator score must be finite or UNKNOWN');
}

function numericSummary(values, emptyStatus) {
  if (!values.length) return { status: emptyStatus, count: 0, sum: 0, mean: null };
  let sum = 0;
  for (const value of values) {
    sum += value;
    if (!Number.isFinite(sum)) return { status: 'NONFINITE_SUM', count: values.length, sum: null, mean: null };
  }
  return { status: 'FINITE', count: values.length, sum, mean: sum / values.length };
}

function pairedDescriptiveContrasts(plan, rows, receiptsVerified) {
  const unit = plan.acceptance.metric === 'HIDDEN_EVALUATOR_VERDICT'
    ? 'VERDICT_INDICATOR_1_FOR_PASS_0_FOR_FAIL' : 'EVALUATOR_SCORE_AS_ISSUED';
  const excludedByReason = {};
  const exclude = reason => { excludedByReason[reason] = (excludedByReason[reason] || 0) + 1; };
  const summaries = {
    bMinusA: [], cMinusA: [], dMinusA: [], interaction: [],
  };
  const bySeed = new Map();
  for (const row of rows) {
    const key = canonical(row.seed);
    const cells = bySeed.get(key) || new Map();
    cells.set(row.conditionId, row);
    bySeed.set(key, cells);
  }
  const order = ['baseline-without-tools', 'baseline-with-tools', 'rebalanced-without-tools', 'rebalanced-with-tools'];
  const pairs = [];
  for (const seedValue of plan.pairedSeeds) {
    const cells = bySeed.get(canonical(seedValue)) || new Map();
    if (order.some(condition => !cells.has(condition))) {
      exclude('MISSING_CONDITION'); continue;
    }
    const rowsForSeed = order.map(condition => cells.get(condition));
    if (rowsForSeed.some(row => row.status === 'FAILED')) {
      exclude('FAILED_TRIAL'); continue;
    }
    if (rowsForSeed.some(row => row.status !== 'SUCCEEDED')) {
      exclude('UNKNOWN_TRIAL'); continue;
    }
    if (rowsForSeed.some(row => row.outcome.value === 'UNKNOWN')) {
      exclude('UNKNOWN_OUTCOME'); continue;
    }
    if (!receiptsVerified) {
      exclude('UNVERIFIED_RECEIPTS'); continue;
    }
    const numeric = value => plan.acceptance.metric === 'HIDDEN_EVALUATOR_VERDICT'
      ? (value === 'PASS' ? 1 : 0) : value;
    const [a, b, c, d] = rowsForSeed.map(row => numeric(row.outcome.value));
    const contrast = { bMinusA: b - a, cMinusA: c - a, dMinusA: d - a, interaction: (d - c) - (b - a) };
    if (Object.values(contrast).some(value => !Number.isFinite(value))) {
      exclude('NONFINITE_CONTRAST'); continue;
    }
    pairs.push({ seed: seedValue, ...contrast });
    for (const key of Object.keys(summaries)) summaries[key].push(contrast[key]);
  }
  return {
    status: receiptsVerified ? 'DESCRIPTIVE' : 'UNVERIFIED_RECEIPTS',
    unit, pairedSeedCount: plan.pairedSeeds.length, eligibleSeedCount: pairs.length,
    excludedSeedCount: plan.pairedSeeds.length - pairs.length, excludedByReason, pairs,
    summary: Object.fromEntries(Object.entries(summaries)
      .map(([key, values]) => [key, numericSummary(values, 'NO_ELIGIBLE_PAIRS')])),
  };
}

function evaluateReport(plan, evidence, { materialized = false, toolReuseVerified = false,
  modelUsageVerified = false, hiddenEvaluationVerified = false, holdoutCommitmentVerified = false,
  physicalRouteEvidence: routeEvidence = null } = {}) {
  validatePlan(plan);
  exact(evidence, ['planSha256', 'schema', 'trials']);
  assert.equal(evidence.schema, TRIALS_SCHEMA, 'Unknown trial evidence schema');
  assert.equal(evidence.planSha256, digest(plan), 'Evidence does not bind this plan');
  assert(Array.isArray(evidence.trials) && evidence.trials.length <= MAX_TRIALS, 'Trial evidence exceeds bound');
  const ids = new Set(plan.conditions.map(row => row.id)), seen = new Set(), sequences = new Set(), rows = [];
  for (const trial of evidence.trials) {
    validateTrial(trial, plan, ids);
    const key = trial.conditionId + ':' + trial.attempt;
    assert(!seen.has(key), 'Duplicate condition attempt'); seen.add(key); rows.push(trial);
    assert(!sequences.has(trial.sequence), 'Duplicate trial sequence'); sequences.add(trial.sequence);
  }
  const conditions = plan.conditions.map(condition => {
    const trials = rows.filter(row => row.conditionId === condition.id);
    const successful = trials.filter(row => row.status === 'SUCCEEDED');
    const unresolvedCount = trials.filter(row => row.status === 'UNKNOWN' || row.outcome.value === 'UNKNOWN').length;
    const report = { ...condition, submittedTrials: trials.length, successfulTrials: successful.length,
      unresolvedCount, tokenUsage: trials.reduce((sum, row) => sum + row.tokenUsage, 0) };
    if (plan.acceptance.metric === 'HIDDEN_EVALUATOR_VERDICT') return { ...report,
      passCount: successful.filter(row => row.outcome.value === 'PASS').length,
      failedCount: successful.filter(row => row.outcome.value === 'FAIL').length };
    const scores = successful.map(row => row.outcome.value).filter(value => typeof value === 'number');
    const summary = numericSummary(scores, 'NO_SCORED_TRIALS');
    return { ...report, scoreCount: summary.count, scoreSum: summary.sum, scoreMean: summary.mean,
      scoreAggregationStatus: summary.status };
  });
  const totalTokens = conditions.reduce((sum, row) => sum + row.tokenUsage, 0);
  const reasons = [];
  if (!materialized) reasons.push('MATERIALIZED_RECEIPTS_REQUIRED');
  if (!toolReuseVerified && rows.some(row => row.execution.toolEvidence !== null)) reasons.push('TOOL_REUSE_RECEIPT_REQUIRED');
  if (conditions.some(row => row.submittedTrials < plan.budget.trialsPerCondition)) reasons.push('PLANNED_TRIALS_MISSING');
  if (conditions.some(row => row.successfulTrials < plan.acceptance.minimumSuccessfulTrialsPerCondition)) reasons.push('SUCCESS_THRESHOLD_NOT_MET');
  if (conditions.some(row => row.unresolvedCount > 0)) reasons.push('UNKNOWN_TRIAL_REQUIRES_RECONCILIATION');
  const baselineHosts = new Set(rows.filter(row => row.status === 'SUCCEEDED' && row.execution.placementMode === 'baseline').map(row => row.execution.hostUid));
  const rebalancedHosts = new Set(rows.filter(row => row.status === 'SUCCEEDED' && row.execution.placementMode === 'rebalanced').map(row => row.execution.hostUid));
  if (baselineHosts.size && rebalancedHosts.size && [...rebalancedHosts].some(host => baselineHosts.has(host))) reasons.push('DISTINCT_REBALANCED_ROUTE_REQUIRED');
  if (routeEvidence && ['SAME_PHYSICAL_PARENT', 'INCOMPLETE'].includes(routeEvidence.comparison)) {
    reasons.push('DISTINCT_PHYSICAL_REBALANCED_ROUTE_REQUIRED');
  }
  if (!modelUsageVerified) reasons.push('MODEL_OWNER_USAGE_RECEIPT_REQUIRED');
  if (!hiddenEvaluationVerified) reasons.push('HIDDEN_EVALUATOR_RECEIPT_REQUIRED');
  const fullSchedule = plan.budget.trialsPerCondition * plan.conditions.length;
  if (rows.length === fullSchedule && [...sequences].sort((left, right) => left - right).some((sequence, index) => sequence !== index + 1)) reasons.push('TRIAL_ORDER_SEQUENCE_INVALID');
  const pairedContrasts = plan.schema === PAIRED_PLAN_SCHEMA
    ? pairedDescriptiveContrasts(plan, rows, materialized && modelUsageVerified && hiddenEvaluationVerified)
    : undefined;
  return { schema: REPORT_SCHEMA, planSha256: digest(plan), status: reasons.length ? 'INCOMPLETE' : 'READY_FOR_EFFECT_ANALYSIS',
    conditions, totalTokenUsage: totalTokens, totalTokenBudget: plan.budget.maxTotalTokens,
    materialized, toolReuseVerified, modelUsageVerified, hiddenEvaluationVerified, holdoutCommitmentVerified,
    ...(pairedContrasts ? { pairedContrasts } : {}),
    ...(routeEvidence ? { physicalRouteEvidence: routeEvidence } : {}),
    reasons: [...new Set(reasons)],
    nextAction: reasons.length ? 'Register matching model-usage and hidden-evaluator receipts for each fixed-workload trial, then materialize again.' :
      'Apply the preregistered independent decision rule to the comparable condition evidence.',
    limitations: ['Missing, failed, or unknown trials cannot be treated as zero-quality outcomes.',
      'Placement labels alone do not establish a rebalancing effect. Distinct owner receipts only establish separate observed routes.',
      'Comparable trial declarations alone never establish a D06 effect.',
      'A digest becomes a checked private holdout commitment only when a local reveal is verified.'] };
}

/** Public parsing view. Declarations cannot assert that their receipts were materialized. */
export function evaluate(plan, evidence) { return evaluateReport(plan, evidence); }

/** Re-read private local run and tool-store evidence before trusting a trial declaration. */
export async function materialize(plan, evidence, { runsRoot, toolStore = null, modelEvidenceRoot = null,
  evaluatorEvidenceRoot = null, holdoutCommitment = null, holdoutFixture = null, holdoutSalt = null,
  catalogRoot = null }) {
  validatePlan(plan);
  assert(typeof runsRoot === 'string' && runsRoot, 'Run evidence root is required');
  const holdoutFiles = [holdoutCommitment, holdoutFixture, holdoutSalt];
  assert(holdoutFiles.every(Boolean) || holdoutFiles.every(value => value === null),
    'Holdout commitment, fixture and salt must be supplied together');
  let verifiedHoldout = null;
  if (holdoutCommitment !== null) {
    const descriptor = (await boundedJson(holdoutCommitment, 131072)).value;
    verifiedHoldout = verifyHoldoutReveal(plan, descriptor,
      await privateBytes(holdoutFixture, 1024 * 1024, 'heldout fixture'),
      await privateBytes(holdoutSalt, 64 * 1024, 'holdout salt'));
  }
  const root = resolve(runsRoot), conditionIds = new Set(plan.conditions.map(row => row.id));
  const catalog = new Map(), toolAtoms = new Map();
  if (toolStore) {
    const directory = resolve(toolStore), manifest = await boundedJson(join(directory, 'manifest.json'), 131072);
    catalog.set('manifest', sha(manifest.raw));
    const names = (await readdir(directory)).filter(name => /^\d{6}\.json$/.test(name)).sort();
    assert(names.length <= 256, 'Tool store record budget exceeded');
    for (const name of names) {
      const record = await boundedJson(join(directory, name), 131072);
      const data = record.value?.payload?.data;
      if (record.value?.payload?.type === 'tool' && id(data?.candidate?.id)) {
        const atomUid = record.value?.tail?.receipt?.writeSet?.[0]?.atomUid;
        assert(typeof atomUid === 'string' && atomUid.startsWith('omc:tool:'), 'Tool admission atom unavailable');
        assert(!toolAtoms.has(data.candidate.id), 'Duplicate admitted tool ID');
        toolAtoms.set(data.candidate.id, { atomUid, journalFile: name });
      }
      if (record.value?.payload?.type === 'run' && data?.status === 'SUCCEEDED' && id(data.toolId)) {
        const key = sha(Buffer.from(canonical(data)));
        assert(!catalog.has(key), 'Duplicate tool execution evidence');
        catalog.set(key, { data, record: record.value, journalFile: name });
      }
    }
  }
  const boundTrials = [], seenRuns = new Set(), seenRunRecords = new Set(), seenOwnerReceipts = new Set(),
    canVerifyModel = Boolean(modelEvidenceRoot), canVerifyEvaluator = Boolean(evaluatorEvidenceRoot);
  const toolReuseEvidence = [];
  for (const trial of evidence.trials) {
    validateTrial(trial, plan, conditionIds);
    const runId = trial.execution.runId;
    assert(id(runId), 'Trial requires a run ID');
    assert(!seenRuns.has(runId), 'A run ID cannot satisfy multiple trials'); seenRuns.add(runId);
    const record = await boundedJson(join(directChild(root, runId), 'run.json'));
    assert.equal(sha(record.raw), trial.execution.runRecordSha256, 'Run record bytes changed');
    assert(!seenRunRecords.has(trial.execution.runRecordSha256), 'A run record cannot satisfy multiple trials'); seenRunRecords.add(trial.execution.runRecordSha256);
    assert(record.value.owner_receipt && typeof record.value.owner_receipt === 'object', 'Owner receipt unavailable');
    assert.equal(sha(Buffer.from(canonical(record.value.owner_receipt))), trial.execution.ownerReceiptSha256, 'Owner receipt changed');
    assert(!seenOwnerReceipts.has(trial.execution.ownerReceiptSha256), 'An owner receipt cannot satisfy multiple trials'); seenOwnerReceipts.add(trial.execution.ownerReceiptSha256);
    assert.equal(record.value.execution_host_uid, trial.execution.hostUid, 'Execution host differs');
    assert.equal(record.value.owner_receipt.host_uid, trial.execution.hostUid, 'Receipt host differs');
    assert.equal(record.value.request?.execution_binding_sha256, trial.execution.executionBindingSha256, 'Execution binding differs');
    assert.equal(record.value.request?.program, plan.workload.programId, 'Registered workload differs');
    assert.equal(record.value.request?.input_sha256, plan.workload.inputSha256, 'Workload input differs');
    assert.equal(record.value.status, trial.status, 'Run status differs');
    assert.equal(record.value.run_id, runId, 'Run record ID differs');
    assert.equal(record.value.owner_receipt.key, runId, 'Owner receipt run ID differs');
    if (trial.execution.toolEvidence !== null) {
      assert(toolStore, 'Tool store is required for a tool-enabled trial');
      assert.equal(catalog.get('manifest'), trial.execution.toolEvidence.catalogSha256, 'Tool catalog changed');
      const run = catalog.get(trial.execution.toolEvidence.runPayloadSha256), toolId = trial.execution.toolEvidence.toolIds[0];
      const admission = toolAtoms.get(toolId);
      assert(admission && run && run.data.toolId === toolId && run.data.request?.requestId === trial.execution.toolEvidence.requestId &&
        run.record?.tail?.receipt?.readSet?.some(reference => reference?.atomUid === admission.atomUid),
      'Tool reuse receipt unavailable');
      assert(admission.journalFile < run.journalFile, 'Tool execution must follow its admission in the journal');
      toolReuseEvidence.push({ runId, toolId, atomUid: admission.atomUid, trialStatus: trial.status,
        admissionRecord: admission.journalFile, executionRecord: run.journalFile });
    }
    let modelOutputSha256;
    if (canVerifyModel) {
      const model = await boundedJson(directEvidenceFile(modelEvidenceRoot, runId));
      assert.equal(sha(model.raw), trial.execution.modelUsageReceiptSha256, 'Model usage receipt changed');
      const ordered = plan.schema !== PLAN_SCHEMA;
      exact(model.value, ['executionBindingSha256', 'model', 'outputSha256', 'ownerReceiptSha256', 'runId', 'schema', 'tokenUsage', 'workload',
        ...(ordered ? ['planSha256', 'sequence', 'visibleToolIds'] : []),
        ...(plan.schema === PAIRED_PLAN_SCHEMA ? ['seed'] : [])]);
      assert.equal(model.value.schema, 'omc-d06-model-usage-receipt/' +
        (plan.schema === PAIRED_PLAN_SCHEMA ? '3' : ordered ? '2' : '1'), 'Unknown model usage receipt');
      assert(hex(model.value.outputSha256), 'Invalid model output digest');
      modelOutputSha256 = model.value.outputSha256;
      if (ordered) {
        assert.equal(model.value.planSha256, evidence.planSha256, 'Model ran under a different plan');
        assert.equal(model.value.sequence, trial.sequence, 'Model receipt trial position differs');
        if (plan.schema === PAIRED_PLAN_SCHEMA) assert.deepEqual(model.value.seed, trial.seed,
          'Model receipt paired seed differs');
        const expectedTools = expectedCondition.get(trial.conditionId).toolsEnabled ? plan.enabledToolIds : [];
        assert.deepEqual(model.value.visibleToolIds, expectedTools, 'Visible tool menu differs from the plan');
        if (trial.execution.toolEvidence) assert(trial.execution.toolEvidence.toolIds.every(tool => expectedTools.includes(tool)),
          'Used tool is outside the registered menu');
      }
      assert.equal(model.value.runId, runId, 'Model receipt run differs');
      assert.equal(model.value.executionBindingSha256, trial.execution.executionBindingSha256, 'Model receipt binding differs');
      assert.equal(model.value.ownerReceiptSha256, trial.execution.ownerReceiptSha256, 'Model receipt owner differs');
      assert.deepEqual(model.value.model, plan.model, 'Model usage receipt model differs');
      assert.deepEqual(model.value.workload, plan.workload, 'Model usage receipt workload differs');
      assert.equal(model.value.tokenUsage, trial.tokenUsage, 'Model usage token count differs');
    }
    if (canVerifyEvaluator) {
      const evaluator = await boundedJson(directEvidenceFile(evaluatorEvidenceRoot, runId));
      assert.equal(sha(evaluator.raw), trial.outcome.evaluatorReceiptSha256, 'Hidden evaluator receipt changed');
      exact(evaluator.value, ['evaluatorSha256', 'modelOutputSha256', 'ownerReceiptSha256', 'runId', 'schema', 'value', 'workload']);
      assert.equal(evaluator.value.schema, 'omc-d06-hidden-evaluator-receipt/1', 'Unknown hidden evaluator receipt');
      assert.equal(evaluator.value.runId, runId, 'Hidden evaluator run differs');
      assert.equal(evaluator.value.ownerReceiptSha256, trial.execution.ownerReceiptSha256, 'Hidden evaluator owner differs');
      assert.deepEqual(evaluator.value.workload, plan.workload, 'Hidden evaluator workload differs');
      assert.equal(evaluator.value.evaluatorSha256, plan.acceptance.evaluatorSha256, 'Hidden evaluator identity differs');
      assert.equal(evaluator.value.value, trial.outcome.value, 'Hidden evaluator result differs');
      assert(hex(evaluator.value.modelOutputSha256), 'Invalid evaluated output digest');
      if (canVerifyModel) assert.equal(evaluator.value.modelOutputSha256, modelOutputSha256, 'Evaluator did not score this model output');
    }
    boundTrials.push(trial);
  }
  const report = evaluateReport(plan, { ...evidence, trials: boundTrials }, { materialized: true, toolReuseVerified: true,
    modelUsageVerified: canVerifyModel, hiddenEvaluationVerified: canVerifyEvaluator,
    holdoutCommitmentVerified: verifiedHoldout !== null,
    physicalRouteEvidence: await physicalRouteEvidence(boundTrials, runsRoot, catalogRoot) });
  return { ...report, toolReuseEvidence };
}

async function read(path) { return (await boundedJson(path)).value; }
export async function main(argv = process.argv.slice(2)) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: {
    plan: { type: 'string' }, trials: { type: 'string' }, 'runs-root': { type: 'string' }, 'tool-store': { type: 'string' },
    'tool-id': { type: 'string', multiple: true }, seed: { type: 'string', multiple: true },
    'run-id': { type: 'string' }, sequence: { type: 'string' },
    'model-evidence-root': { type: 'string' }, 'evaluator-evidence-root': { type: 'string' }, 'catalog-root': { type: 'string' },
    'holdout-commitment': { type: 'string' }, 'holdout-fixture': { type: 'string' }, 'holdout-salt': { type: 'string' },
    fixture: { type: 'string' }, salt: { type: 'string' }, help: { type: 'boolean' },
  } });
  if (values.help) {
    console.log('tool-evaluation holdout-commit --fixture PRIVATE_TASK --salt PRIVATE_SALT\ntool-evaluation holdout-reveal --plan PLAN --holdout-commitment COMMITMENT --fixture PRIVATE_TASK --salt PRIVATE_SALT\ntool-evaluation prepare --plan V1_PLAN.json --tool-id TOOL [--tool-id TOOL ...] [--seed SEED ...]\ntool-evaluation worker-input --plan V2_OR_V3_PLAN --run-id RUN --sequence N\ntool-evaluation evaluate --plan PLAN --trials TRIALS [--runs-root RUNS --catalog-root CATALOG_SNAPSHOTS --tool-store STORE --model-evidence-root MODEL --evaluator-evidence-root EVALUATOR --holdout-commitment COMMITMENT --holdout-fixture PRIVATE_TASK --holdout-salt PRIVATE_SALT]');
    return 0;
  }
  if (positionals.length === 1 && positionals[0] === 'holdout-commit') {
    assert(values.fixture && values.salt, 'Heldout fixture and salt are required');
    const result = createHoldoutCommitment(await privateBytes(values.fixture, 1024 * 1024, 'heldout fixture'),
      await privateBytes(values.salt, 64 * 1024, 'holdout salt'));
    console.log(JSON.stringify(result, null, 2)); return 0;
  }
  if (positionals.length === 1 && positionals[0] === 'holdout-reveal') {
    assert(values.plan && values['holdout-commitment'] && values.fixture && values.salt,
      'Plan, holdout commitment, fixture and salt are required');
    const plan = await read(values.plan), descriptor = (await boundedJson(values['holdout-commitment'], 131072)).value;
    const result = verifyHoldoutReveal(plan, descriptor,
      await privateBytes(values.fixture, 1024 * 1024, 'heldout fixture'),
      await privateBytes(values.salt, 64 * 1024, 'holdout salt'));
    console.log(JSON.stringify(result, null, 2)); return 0;
  }
  if (positionals.length === 1 && positionals[0] === 'prepare') {
    assert(values.plan && Object.keys(values).every(key => ['plan', 'tool-id', 'seed'].includes(key)),
      'Prepare takes a plan, visible tools, and optional paired seeds');
    const plan = await read(values.plan);
    const prepared = values.seed ? preparePairedPlan(plan, values['tool-id'], values.seed) : preparePlan(plan, values['tool-id']);
    console.log(JSON.stringify(prepared, null, 2));
    return 0;
  }
  if (positionals.length === 1 && positionals[0] === 'worker-input') {
    assert(values.plan && values['run-id'] && values.sequence && Object.keys(values).every(key => ['plan', 'run-id', 'sequence'].includes(key)),
      'Worker input takes a plan, run ID, and sequence');
    assert(/^[1-9][0-9]*$/.test(values.sequence), 'Worker sequence is invalid');
    console.log(JSON.stringify(workerInput(await read(values.plan), values['run-id'], Number(values.sequence)), null, 2));
    return 0;
  }
  assert(!values['tool-id'] && !values.seed && !values['run-id'] && !values.sequence && !values.fixture && !values.salt,
    'Use the holdout commands or worker-input for these options');
  assert.deepEqual(positionals, ['evaluate']); assert(values.plan && values.trials, 'Plan and trials are required');
  assert(!(values['holdout-commitment'] || values['holdout-fixture'] || values['holdout-salt']) || values['runs-root'],
    'Holdout reveal requires materialized owner receipts');
  const plan = await read(values.plan), evidence = await read(values.trials);
  const report = values['runs-root'] ? await materialize(plan, evidence, { runsRoot: values['runs-root'], toolStore: values['tool-store'],
    modelEvidenceRoot: values['model-evidence-root'], evaluatorEvidenceRoot: values['evaluator-evidence-root'],
    holdoutCommitment: values['holdout-commitment'], holdoutFixture: values['holdout-fixture'],
    holdoutSalt: values['holdout-salt'], catalogRoot: values['catalog-root'] ?? null }) : evaluate(plan, evidence);
  console.log(JSON.stringify(report, null, 2)); return 0;
}
if (import.meta.url === new URL(process.argv[1], 'file:').href) main().catch(error => { console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 2; });
