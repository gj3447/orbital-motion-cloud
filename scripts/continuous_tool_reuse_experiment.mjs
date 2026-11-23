#!/usr/bin/env node
/**
 * Compare a direct fixed SELECT with the same approved local query tool.
 *
 * This is a bounded component experiment. It measures local process, journal,
 * and query costs. It does not call a model, execute HOH, or measure task quality.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { performance } from 'node:perf_hooks';
import { ROOT } from './continuous_tool_graph.mjs';
import { evaluate } from './continuous_tools.mjs';

const SCRIPT = fileURLToPath(import.meta.url);
const sha256 = value => createHash('sha256').update(value).digest('hex');
const json = async path => JSON.parse(await readFile(path, 'utf8'));
const exact = (value, keys) => assert(value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).sort().join('|') === [...keys].sort().join('|'), 'Unexpected fields');
const identifier = value => typeof value === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(value);

export const median = values => {
  assert(Array.isArray(values) && values.length > 0 && values.every(value => Number.isFinite(value) && value >= 0));
  const ordered = [...values].sort((left, right) => left - right), middle = Math.floor(ordered.length / 2);
  return ordered.length % 2 ? ordered[middle] : (ordered[middle - 1] + ordered[middle]) / 2;
};

const elapsed = async action => {
  const started = performance.now(), value = await action();
  return { milliseconds: Number((performance.now() - started).toFixed(3)), value };
};

const cli = (args, checkout) => {
  const command = ['scripts/continuous_tools.mjs', ...args];
  if (checkout) command.push('--hswm-checkout', checkout);
  const result = spawnSync(process.execPath, command, { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
  assert.equal(result.status, 0, result.stderr || result.stdout);
  return JSON.parse(result.stdout).result;
};

const requestFor = (template, index) => {
  exact(template, ['requestId', 'toolId', 'message', 'origin']);
  assert(identifier(template.requestId) && identifier(template.toolId));
  return { ...template, requestId: `${template.requestId}-${index + 1}` };
};

export async function compare(candidatePath, requestPath, repetitions, checkout) {
  assert(Number.isInteger(repetitions) && repetitions >= 1 && repetitions <= 8, 'Repetitions must be 1..8');
  const candidate = await json(candidatePath), template = await json(requestPath);
  assert.equal(candidate.id, template.toolId, 'Request must use the candidate ID');
  const temporary = await mkdtemp(join(tmpdir(), 'omc-tool-reuse-'));
  try {
    const store = join(temporary, 'store');
    const admission = await elapsed(async () => cli(['admit', '--store', store, '--input', candidatePath], checkout));
    assert.equal(admission.value.type, 'tool');
    const direct = [], reused = [];
    for (let index = 0; index < repetitions; index += 1) {
      const value = await elapsed(() => evaluate(candidate.sparql, checkout));
      assert.deepEqual(value.value.answers, candidate.expected, 'Direct query answers changed');
      direct.push(value.milliseconds);
      const input = join(temporary, `request-${index + 1}.json`), request = requestFor(template, index);
      await writeFile(input, JSON.stringify(request), { mode: 0o600 });
      const tool = await elapsed(async () => cli(['run', '--store', store, '--input', input], checkout));
      assert.equal(tool.value.type, 'run');
      assert.equal(tool.value.data.status, 'SUCCEEDED');
      assert.equal(tool.value.data.querySha256, sha256(Buffer.from(candidate.sparql)));
      assert.deepEqual(tool.value.data.answers, candidate.expected, 'Reused tool answers changed');
      reused.push(tool.milliseconds);
    }
    const source = await readFile(join(ROOT, candidate.origin.sourcePath));
    assert.equal(sha256(source), candidate.origin.sourceSha256, 'Candidate source changed during experiment');
    return {
      schema: 'omc-tool-reuse-component-experiment/1',
      scope: 'LOCAL_READ_ONLY_QUERY_COMPONENT; no model, HOH service, resource placement, or token accounting',
      repetitions,
      candidate: { id: candidate.id, query_sha256: sha256(Buffer.from(candidate.sparql)),
        source_path: candidate.origin.sourcePath, source_sha256: candidate.origin.sourceSha256,
        expected_answers_sha256: sha256(Buffer.from(JSON.stringify(candidate.expected))) },
      request: { tool_id: template.toolId, origin: template.origin,
        message_sha256: sha256(Buffer.from(template.message)),
        template_request_sha256: sha256(Buffer.from(JSON.stringify(template))) },
      costs: { tool_admission_ms: admission.milliseconds, direct_query_ms: direct,
        approved_tool_process_ms: reused, direct_query_median_ms: median(direct),
        approved_tool_process_median_ms: median(reused),
        approved_tool_minus_direct_median_ms: Number((median(reused) - median(direct)).toFixed(3)),
        model_calls: 0, token_count: 'NOT_MEASURED_NO_MODEL_CALL', network_calls: 0 },
      result: { answers_match_expected: true, source_matches_admitted_digest: true,
        direct_and_approved_tool_match: true },
      limitations: ['Request IDs differ because the append-only tool journal rejects reuse of one request ID with a different execution.',
        'The approved-tool cost includes a fresh Node CLI process, clean-store journal replay, and immutable run recording.',
        'This component comparison does not estimate HOH task quality, model tokens, tool-generation benefit, or D06 four-condition effect.'],
    };
  } finally {
    await rm(temporary, { recursive: true, force: true });
  }
}

export async function main(argv = process.argv.slice(2)) {
  const { values, positionals } = parseArgs({ args: argv, options: {
    candidate: { type: 'string' }, request: { type: 'string' }, repetitions: { type: 'string', default: '3' },
    'hswm-checkout': { type: 'string' }, help: { type: 'boolean' },
  }, allowPositionals: true });
  if (values.help) {
    console.log('node scripts/continuous_tool_reuse_experiment.mjs compare --candidate FILE --request FILE [--repetitions 1..8]'); return;
  }
  assert.deepEqual(positionals, ['compare'], 'Use compare --candidate FILE --request FILE');
  assert(values.candidate && values.request, 'Candidate and request are required');
  console.log(JSON.stringify(await compare(values.candidate, values.request, Number(values.repetitions), values['hswm-checkout']), null, 2));
}

if (process.argv[1] === SCRIPT) {
  main().catch(error => { console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 1; });
}
