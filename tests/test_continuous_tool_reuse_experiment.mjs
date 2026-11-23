import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { median, compare } from '../scripts/continuous_tool_reuse_experiment.mjs';
import { ROOT } from '../scripts/continuous_tool_graph.mjs';

test('median retains the middle cost and rejects invalid observations', () => {
  assert.equal(median([7, 1, 4]), 4);
  assert.equal(median([7, 1, 4, 10]), 5.5);
  assert.throws(() => median([]));
  assert.throws(() => median([1, Number.NaN]));
});

test('compares direct and approved-tool execution with the same answer contract', async () => {
  const candidate = join(ROOT, 'examples/continuous-tools/hoh-evidence.json');
  const request = join(ROOT, 'examples/continuous-tools/hoh-evidence-request.json');
  const result = await compare(candidate, request, 1);
  assert.equal(result.repetitions, 1);
  assert.equal(result.result.direct_and_approved_tool_match, true);
  assert.equal(result.costs.direct_query_ms.length, 1);
  assert.equal(result.costs.approved_tool_process_ms.length, 1);
  assert.equal(result.candidate.id, 'hoh-evidence');
});

test('refuses a direct query whose answer differs from the approved contract', async () => {
  const directory = await mkdtemp(join(tmpdir(), 'omc-tool-reuse-input-'));
  try {
    const source = await readFile(join(ROOT, 'examples/continuous-tools/hoh-evidence.json'), 'utf8');
    const changed = JSON.parse(source);
    changed.expected[0].path = 'records/not-the-admitted-source.txt';
    const candidate = join(directory, 'candidate.json');
    await writeFile(candidate, JSON.stringify(changed));
    await assert.rejects(compare(candidate, join(ROOT, 'examples/continuous-tools/hoh-evidence-request.json'), 1),
      /declared example|Direct query answers changed/);
  } finally {
    await rm(directory, { recursive: true, force: true });
  }
});
