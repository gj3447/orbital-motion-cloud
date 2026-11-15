/** Placement planning inside the native HSWM leaf execution. */
import assert from 'node:assert/strict';
import { readFile, lstat } from 'node:fs/promises';
import { join } from 'node:path';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { ROOT, sha, readJson } from './request_runtime.mjs';
const run = promisify(execFile);

/** The common path avoids even starting Python. This only coalesces placement
 * planning; fresh owner admission is always required by the effect runtime. */
export async function placementCheck(configPath, gatePath, revision, signal, now = Date.now() / 1000) {
  const config = await readJson(configPath, 32768);
  assert(Object.keys(config).sort().join('|') === 'observations|registry|state', 'Invalid planner inputs');
  let previous;
  try { previous = await readJson(gatePath, 32768); }
  catch (error) { if (error.code !== 'ENOENT') throw error; }
  if (previous) {
    assert.equal(previous.schema, 'omc-request-rebalance-gate/1');
    const age = now - previous.checked_at;
    assert(Number.isFinite(age) && age >= 0, 'Gate clock moved backwards');
    let changed = previous.capability_revision !== revision;
    for (const [key, path] of Object.entries(config)) {
      const info = await lstat(path); assert(info.isFile() && info.size <= 2097152, 'Invalid planner input');
      const raw = await readFile(path); assert(raw.length <= 2097152);
      changed ||= sha(raw) !== previous.input_bytes?.[key];
    }
    if (!previous.pressure && (age < 60 || (!changed && age < 300)))
      return { status: 'COALESCED', planner_calls: 0, subprocess_calls: 0,
        last_plan_status: previous.plan_status, pending_change: changed,
        retry_after_epoch: previous.checked_at + (changed ? 60 : 300), execution_authority: false };
  }
  const child = await run('python3', [join(ROOT, 'scripts/request_rebalance.py'), '--config', configPath,
    '--gate', gatePath, '--revision', revision], { cwd: ROOT, timeout: 10000, maxBuffer: 16384, signal });
  return { ...JSON.parse(child.stdout), subprocess_calls: 1 };
}

