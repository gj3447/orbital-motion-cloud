#!/usr/bin/env node
/** Internal reader: only the Python receiver exposes the current-use gate. */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { compile, loadNative, replay, query } from './agent_cloud_research.mjs';

try {
  const [root, question, ...extra] = process.argv.slice(2);
  assert(root && question && extra.length === 0, 'Receiver root and question required');
  const bundle = join(resolve(root), 'bundle'), sources = join(resolve(root), 'sources');
  const native = await loadNative();
  const verified = await replay(bundle, native, sources);
  const content = await compile(JSON.parse(await readFile(join(bundle, 'content.json'), 'utf8')), native, sources);
  const rows = await query(content, question);
  console.log(JSON.stringify({ status: 'PASS', question, rows, replay: verified }));
} catch (error) {
  console.error(JSON.stringify({ status: 'REJECTED', reason: error.message }));
  process.exitCode = 1;
}
