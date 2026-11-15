import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { ROOT, V, loadNative, loadModel, validate, compile, dataset, shapes, query, check, exportBundle, replay } from '../scripts/agent_cloud_research.mjs';
const native = await loadNative(process.env.OMC_TEST_HSWM_CHECKOUT);
const model = await loadModel(), c = await compile(model, native);

test('primary bytes, native admission, journal, SHACL and source-to-requirement queries agree', async () => {
  const result = await check(c);
  assert.equal(result.atoms, 56); assert.equal(result.primaryPublications, 11);
  assert.equal(result.sources, 18); assert.equal(result.questions.length, 6);
  assert.equal(result.writeBack, 'FORBIDDEN'); assert.equal(result.efficacy, 'NOT_EVALUATED');
  assert(result.nativeRdfBytes <= 1048576);
});
test('changed sources, rewritten user quotes, promoted findings and invented evaluations are rejected', async () => {
  for (const change of [
    m => { m.nodes.find(n => n.type === 'SOURCE').sha256 = '0'.repeat(64); },
    m => { const n = m.nodes.find(n => n.type === 'REQUIREMENT'); n.text = n.quote = 'invented'; },
    m => { m.nodes.find(n => n.type === 'FINDING').authority = 'USER_PRIMARY'; },
    m => { m.nodes.find(n => n.type === 'EVALUATION').status = 'PASSED'; },
    m => { delete m.nodes.find(n => n.type === 'FINDING').limitation; },
  ]) { const bad = structuredClone(model); change(bad); await assert.rejects(validate(bad)); }
});
test('role swaps, dangling edges and native owner/target corruption are rejected', async () => {
  const bad = structuredClone(model); bad.nodes.find(n => n.predicate === 'APPLICATION').participants.reverse();
  await assert.rejects(validate(bad), /role order/);
  for (const change of [
    command => { command.writes[0].responsibilityOwner = 'wrong-owner'; },
    command => { command.writes.find(n => n.kind === 'omcr:kind:APPLICATION').references[0].target = command.writes.find(n => n.kind === 'omcr:kind:EVALUATION').key; },
  ]) { const command = structuredClone(c.command); change(command); assert.equal(native.domain.evolveCanonicalAtomsV2(c.schema, c.prior, command)._tag, 'Left'); }
});
test('SHACL catches removed provenance and a forged empirical success in the view', async () => {
  const { namedNode, literal, quad } = native.DataFactory;
  for (const change of [
    store => { const subject = store.getQuads(null, namedNode(V+'uid'), literal('omcr:f:pollux'), null)[0].subject; store.removeQuads(store.getQuads(subject, namedNode('http://www.w3.org/ns/prov#wasDerivedFrom'), null, null)); },
    store => { const subject = store.getQuads(null, namedNode(V+'uid'), literal('omcr:e:resources'), null)[0].subject; const old = store.getQuads(subject, namedNode(V+'status'), null, null)[0]; store.removeQuad(old); store.addQuad(quad(old.subject,old.predicate,literal('PASSED'),old.graph)); },
  ]) { const store = dataset(c); change(store); assert.equal((await shapes(c, store)).conforms, false); }
});
test('content mutations cannot reuse admitted descriptors and queries cannot contact endpoints', async () => {
  const stale = { ...c, model: structuredClone(model) }; stale.model.nodes[0].text += ' changed';
  assert.throws(() => dataset(stale), /changed after admission/);
  const remote = structuredClone(model); remote.questions[0].sparql = 'SELECT ?x WHERE { SERVICE <https://example.invalid/> { ?x ?p ?o } }';
  await assert.rejects(query(await compile(remote, native), 'user-core'), /bounded local SELECT/);
});
test('export survives a fresh process and rejects journal tampering and overwrite', async () => {
  const temp = await mkdtemp(join(tmpdir(), 'omcr-'));
  try {
    const output = join(temp, 'bundle'); await exportBundle(c, output);
    const args = ['scripts/agent_cloud_research.mjs', 'replay', '--output-dir', output];
    if (process.env.OMC_TEST_HSWM_CHECKOUT) args.push('--hswm-checkout', process.env.OMC_TEST_HSWM_CHECKOUT);
    const run = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
    assert.equal(run.status, 0, run.stderr); assert.equal(JSON.parse(run.stdout).persistedReplay, 'PASS');
    await assert.rejects(exportBundle(c, output), /EEXIST/);
    const envelopes = JSON.parse(await readFile(join(output, 'envelopes.json'), 'utf8'));
    const bytes = Buffer.from(envelopes[0], 'base64url'); bytes[10] ^= 1; envelopes[0] = bytes.toString('base64url');
    await writeFile(join(output, 'envelopes.json'), JSON.stringify(envelopes));
    await assert.rejects(replay(output, native));
  } finally { await rm(temp, { recursive: true, force: true }); }
});
