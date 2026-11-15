import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtemp, mkdir, readFile, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, dirname } from 'node:path';
import { spawnSync } from 'node:child_process';
import {
  ROOT, NATIVE, VOCAB, loadNative, loadModel, validateModel, compile,
  dataset, validateShapes, check, query, sha,
} from '../scripts/continuous_tool_graph.mjs';

const native = await loadNative(process.env.OMC_TEST_HSWM_CHECKOUT);
const model = await loadModel();
const compiled = await compile(model, native);

test('native HSWM state, replay, SHACL and exact competency answers agree', async () => {
  const result = await check(compiled);
  assert.equal(result.status, 'PASS');
  assert.equal(result.atomVersions, 60);
  assert.equal(result.questions.length, 10);
  assert.equal(compiled.projected.manifest.writeBack, 'FORBIDDEN');
  assert.equal(compiled.projected.manifest.sourceAttestation,
    'CALLER_SUPPLIED_SELF_CONSISTENT_BUNDLE_NOT_DURABLE_RECOVERY_ATTESTED');
});

test('original user quote cannot be rewritten or AI prose promoted', async () => {
  const changed = structuredClone(model);
  const quote = changed.nodes.find(node => node.type === 'USER_ASSERTION');
  quote.text = quote.quote = '사용자는 이렇게 말하지 않았다.';
  await assert.rejects(validateModel(changed), /Quote does not occur/);
  const promoted = structuredClone(model);
  promoted.nodes.find(node => node.type === 'AI_INTERPRETATION').authority = 'USER_PRIMARY';
  await assert.rejects(validateModel(promoted));
});

test('source byte changes invalidate the model', async () => {
  const root = await mkdtemp(join(tmpdir(), 'omc-source-test-'));
  try {
    for (const node of model.nodes.filter(node => node.type === 'SOURCE')) {
      const path = join(root, node.path);
      await mkdir(dirname(path), { recursive: true });
      await writeFile(path, await readFile(join(ROOT, node.path)));
    }
    await validateModel(model, root);
    await writeFile(join(root, model.nodes[0].path), 'changed');
    await assert.rejects(validateModel(model, root), /Source changed/);
  } finally { await rm(root, { recursive: true, force: true }); }
});

test('relation order, dangling targets and duplicate IDs are rejected', async () => {
  for (const mutate of [
    graph => graph.nodes.push(graph.nodes[0]),
    graph => { graph.nodes.find(n => n.type === 'RELATION').participants[0].target = 'omc:missing'; },
    graph => { graph.nodes.find(n => n.type === 'RELATION').participants.reverse(); },
  ]) {
    const changed = structuredClone(model); mutate(changed);
    await assert.rejects(validateModel(changed));
  }
});

test('native kernel independently rejects wrong owner, role target and duplicate key', () => {
  for (const mutate of [
    command => { command.writes[0].responsibilityOwner = 'owner:unregistered'; },
    command => { command.writes.push(command.writes[0]); },
    command => {
      const relation = command.writes.find(atom => atom.kind === 'omc:kind:growth-cycle');
      const basis = relation.references.find(ref => ref.role === 'omc:role:basis');
      basis.target = relation.references.find(ref => ref.role === 'omc:role:request').target;
    },
  ]) {
    const command = structuredClone(compiled.command); mutate(command);
    assert.equal(native.domain.evolveCanonicalAtomsV2(compiled.schema, compiled.prior, command)._tag, 'Left');
  }
});

test('SHACL rejects lost provenance, missing role and authority escalation in RDF', async () => {
  const { DataFactory: { namedNode, literal, quad } } = native;
  for (const mutate of [
    store => {
      const interpretation = store.getQuads(null, namedNode(VOCAB + 'uid'), literal('omc:continuous:retained-capability'), null)[0].subject;
      store.removeQuads(store.getQuads(interpretation, namedNode('http://www.w3.org/ns/prov#wasDerivedFrom'), null, null));
    },
    store => { store.removeQuad(store.getQuads(null, namedNode(NATIVE + 'vocab/role'), null, null)[0]); },
    store => {
      const assertion = store.getQuads(null, namedNode(VOCAB + 'uid'), literal('omc:continuous:continuous-tools'), null)[0].subject;
      const current = store.getQuads(assertion, namedNode(VOCAB + 'authority'), null, null)[0];
      store.removeQuad(current); store.addQuad(quad(current.subject, current.predicate, literal('SECONDARY_AI'), current.graph));
    },
  ]) {
    const store = dataset(compiled); mutate(store);
    assert.equal((await validateShapes(compiled, store)).conforms, false);
  }
});

test('changed payload or projection cannot pass as admitted content', () => {
  const changed = { ...compiled, model: structuredClone(model) };
  changed.model.nodes[3].text = 'changed after admission';
  assert.throws(() => dataset(changed), /changed after native admission/);
  const stale = { ...compiled.source, state: { ...compiled.state, revision: 2 } };
  assert.equal(native.projection.compileCanonicalAtomV2RdfProjection(compiled.schema, stale)._tag, 'Left');
  const corrupted = { ...compiled.projected, nquads: Buffer.from('corrupted') };
  assert.equal(native.projection.verifyCanonicalAtomV2RdfProjection(compiled.schema, compiled.source, corrupted)._tag, 'Left');
});

test('projection retains context and ordered relation occurrences and is deterministic', async () => {
  const again = await compile(await loadModel(), native);
  assert.equal(sha(again.projected.nquads), sha(compiled.projected.nquads));
  const relation = compiled.state.atoms.find(atom => atom.kind === 'omc:kind:growth-cycle');
  assert.equal(relation.references[6].role, 'omc:role:context');
  assert.equal(relation.references[6].target.atomUid, 'omc:continuous:hswm');
  assert.equal(relation.references[7].target.atomUid, 'omc:continuous:continuous-tools');
});

test('new content uses a separate import lineage without rewriting old atom keys', async () => {
  const changed = structuredClone(model);
  changed.nodes.find(node => node.type === 'AI_INTERPRETATION').text += ' 후속 AI 설명.';
  const newer = await compile(changed, native);
  assert.deepEqual(newer.state.atoms.map(atom => atom.key.atomUid), compiled.state.atoms.map(atom => atom.key.atomUid));
  assert.notEqual(newer.state.atoms[0].key.lineageId, compiled.state.atoms[0].key.lineageId);
});

test('content queries cannot turn into remote SERVICE calls', async () => {
  const changed = structuredClone(model);
  changed.questions[0].sparql = 'SELECT ?x WHERE { SERVICE <https://example.invalid/query> { ?x ?p ?o } }';
  const candidate = await compile(changed, native);
  await assert.rejects(query(candidate, 'core-difference'), /bounded local SELECT/);
});

test('export in a new directory can replay native journal and preserves original payload', async () => {
  const temp = await mkdtemp(join(tmpdir(), 'omc-export-test-'));
  try {
    const output = join(temp, 'export');
    const args = ['scripts/continuous_tool_graph.mjs', 'export', '--output-dir', output];
    if (process.env.OMC_TEST_HSWM_CHECKOUT) args.push('--hswm-checkout', process.env.OMC_TEST_HSWM_CHECKOUT);
    const run = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
    assert.equal(run.status, 0, run.stderr);
    const data = JSON.parse(await readFile(join(output, 'content.json'), 'utf8'));
    assert.deepEqual(data, model);
    const json = async name => JSON.parse(await readFile(join(output, name), 'utf8'));
    const schema = await json('schema.json'), genesis = await json('genesis.json');
    const prior = native.journal.applyCanonicalAtomV2StateJournalGenesis(schema, genesis).right;
    const tail = await json('tail.json');
    const envelopes = (await json('envelopes.json')).map(value => Buffer.from(value, 'base64url'));
    const result = native.journal.applyCanonicalAtomV2StateJournalCommit(schema, {
      state: prior, descriptor: native.journal.describeCanonicalAtomV2StateJournalRecord(genesis).right,
      journalLineageId: genesis.journalLineageId, schema: genesis.schema,
    }, tail, envelopes);
    assert.equal(result._tag, 'Right');
    assert.deepEqual(result.right.state, await json('state.json'));
    const retry = spawnSync(process.execPath, args, { cwd: ROOT, encoding: 'utf8', timeout: 30000 });
    assert.notEqual(retry.status, 0);
    assert.match(retry.stderr, /EEXIST/);
  } finally { await rm(temp, { recursive: true, force: true }); }
});
