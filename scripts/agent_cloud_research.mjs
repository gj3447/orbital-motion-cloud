#!/usr/bin/env node
/** OMC research content admitted by the existing HSWM canonical atom kernel. */
import assert from 'node:assert/strict';
import { readFile, writeFile, mkdir, realpath } from 'node:fs/promises';
import { resolve, relative, isAbsolute, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { ROOT, NATIVE, loadNative, sha, unwrap, commitAtoms } from './continuous_tool_graph.mjs';

export { ROOT, loadNative };
export const V = 'https://gj3447.github.io/orbital_motion_cloud/research/v1/';
const PROV = 'http://www.w3.org/ns/prov#';
const RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#';
const OWNER = 'omcr:owner:research';
const jsonBytes = value => Buffer.from(JSON.stringify(value));
const TYPES = ['SOURCE', 'REQUIREMENT', 'FINDING', 'COMPONENT', 'EVALUATION'];
const PROBES = ['omc-opensource-probe/1', 'omc-p2p-hswm-probe/1'];
const inside = (root, path) => { const r = relative(root, path); return r !== '..' && !r.startsWith('../') && !isAbsolute(r); };
const identifier = x => typeof x === 'string' && /^omcr:[a-zA-Z0-9:_-]{1,80}$/.test(x);
export const loadModel = async (root = ROOT, path = 'graph/agent-cloud-research.json') => JSON.parse(await readFile(resolve(root, path), 'utf8'));

export async function validate(model, root = ROOT) {
  assert.equal(model.schema, 'omc-agent-cloud-research/1');
  assert.equal(model.authority, 'SECONDARY_AI');
  assert.equal(model.scope, 'LOCAL_HSWM_RESEARCH');
  assert(identifier(model.schemaVersion));
  assert.equal(new Date(model.recordedAt).toISOString(), model.recordedAt, 'Canonical millisecond UTC instant required');
  assert(model.nodes.length > 0 && model.nodes.length <= 64);
  const nodes = new Map(), sources = new Map();
  const actualRoot = await realpath(root);
  for (const node of model.nodes) {
    assert(identifier(node.uid) && !nodes.has(node.uid), 'Invalid or duplicate UID');
    nodes.set(node.uid, node);
    assert([...TYPES, 'OBSERVATION', 'RELATION'].includes(node.type));
    for (const field of ['label', 'text', 'authority', 'status']) assert(typeof node[field] === 'string' && node[field].length > 0, `Missing ${field}`);
    if (node.type !== 'SOURCE') continue;
    assert.equal(node.status, 'SOURCE_ONLY');
    assert.equal(node.authority, { USER_MESSAGE: 'USER_PRIMARY', EXTERNAL_PRIMARY: 'PRIMARY_PUBLICATION', LOCAL_RESEARCH: 'SECONDARY_AI', LOCAL_OBSERVATION: 'SECONDARY_AI' }[node.origin], 'Source authority does not match origin');
    assert(typeof node.path === 'string' && !isAbsolute(node.path) && inside(actualRoot, resolve(actualRoot, node.path)), 'Source path escapes owner');
    const path = await realpath(resolve(actualRoot, node.path));
    assert(inside(actualRoot, path), 'Source symlink escapes owner');
    const raw = await readFile(path);
    assert.equal(raw.length, node.bytes, `Source size changed: ${node.path}`);
    assert.equal(sha(raw), node.sha256, `Source changed: ${node.path}`);
    if (node.files !== undefined) {
      assert(Array.isArray(node.files) && node.files.length > 0 && node.files.length <= 16);
      for (const file of node.files) {
        assert(typeof file.path === 'string' && !isAbsolute(file.path) && inside(actualRoot, resolve(actualRoot, file.path)), 'Pinned file escapes owner');
        const path = await realpath(resolve(actualRoot, file.path));
        assert(inside(actualRoot, path), 'Pinned symlink escapes owner');
        const bytes = await readFile(path);
        assert.equal(bytes.length, file.bytes, `Pinned size changed: ${file.path}`);
        assert.equal(sha(bytes), file.sha256, `Pinned file changed: ${file.path}`);
      }
    }
    if (node.origin === 'EXTERNAL_PRIMARY') {
      for (const field of ['creator', 'version', 'locator', 'accessedAt']) assert(typeof node[field] === 'string' && node[field].length > 0);
      assert.equal(new URL(node.url).protocol, 'https:');
    }
    if (node.origin === 'LOCAL_OBSERVATION') {
      const record = JSON.parse(raw.toString('utf8'));
      assert(PROBES.includes(record.schema), 'Unknown observation contract');
      assert.equal(record.cloudEfficacy, 'NOT_EVALUATED');
      assert(Array.isArray(record.checks) && record.checks.length > 0 && record.checks.length <= 32);
      assert.equal(new Set(record.checks.map(c => c.id)).size, record.checks.length, 'Duplicate observed check');
      assert.equal(node.files?.find(f => f.path === node.runnerPath)?.sha256, record.runnerSha256, 'Observation runner pin differs');
    }
    sources.set(node.uid, { node, text: raw.toString('utf8') });
  }
  for (const node of model.nodes.filter(n => n.type !== 'SOURCE')) {
    assert(Array.isArray(node.sources) && node.sources.length >= 1 && node.sources.length <= 4, 'Missing source');
    for (const id of node.sources) assert(sources.has(id), 'Dangling source');
    if (node.type === 'REQUIREMENT') {
      assert.equal(node.authority, 'USER_PRIMARY'); assert.equal(node.status, 'USER_ASSERTED');
      assert.equal(node.sources.length, 1); assert.equal(node.text, node.quote);
      const source = sources.get(node.sources[0]);
      assert.equal(source.node.authority, 'USER_PRIMARY');
      assert(source.text.includes(node.quote), 'Quote not in user source');
    } else {
      assert.equal(node.authority, 'SECONDARY_AI', 'AI authority escalation');
      assert.equal(node.status, { FINDING: 'SOURCE_REPORTED', COMPONENT: 'INTERPRETATION', EVALUATION: 'NOT_RUN', OBSERVATION: 'OBSERVED', RELATION: 'PROPOSED' }[node.type]);
    }
    if (node.type === 'FINDING') {
      assert.equal(sources.get(node.sources[0]).node.origin, 'EXTERNAL_PRIMARY');
      assert(typeof node.limitation === 'string' && node.limitation.length > 0, 'Missing limitation');
    }
    if (node.type === 'EVALUATION') assert(typeof node.falsifier === 'string' && node.falsifier.length > 0);
    if (node.type === 'OBSERVATION') {
      const source = sources.get(node.sources[0]);
      assert.equal(source.node.origin, 'LOCAL_OBSERVATION');
      const record = JSON.parse(source.text);
      assert(PROBES.includes(record.schema), 'Unknown observation contract');
      const observation = record.checks.find(item => item.id === node.checkId);
      assert(observation, 'Missing observed check');
      assert.equal(node.result, observation.result, 'Observation outcome differs from source');
      assert.equal(node.evidenceSha256, sha(jsonBytes(observation)), 'Observation bytes differ');
      assert.equal(node.scope, observation.scope, 'Observation scope differs from source');
      if (record.schema === 'omc-p2p-hswm-probe/1') {
        assert(['PASS', 'REJECTED'].includes(observation.observedOutcome), 'Unknown receiver outcome');
        assert.equal(node.observedOutcome, observation.observedOutcome, 'Receiver outcome differs from source');
      }
      const implementation = sources.get(node.sources[1])?.node;
      assert.equal(implementation?.origin, record.schema === 'omc-opensource-probe/1' ? 'EXTERNAL_PRIMARY' : 'LOCAL_RESEARCH');
      assert.equal(implementation.project, observation.source.project, 'Observed project differs');
      if (record.schema === 'omc-opensource-probe/1') assert.equal(implementation.commit, observation.source.commit, 'Observed commit differs');
      assert.equal(implementation.files?.find(f => f.path === observation.source.file)?.sha256, observation.source.sha256, 'Observed code pin differs');
      if (record.schema === 'omc-p2p-hswm-probe/1') {
        assert.equal(implementation.files?.find(f => f.path === record.sourceModel)?.sha256, record.sourceModelFileSha256, 'Transferred model pin differs');
      }
      assert(typeof node.limitation === 'string' && node.limitation.length > 0);
    }
    if (node.type !== 'RELATION') { assert.equal(node.participants, undefined); continue; }
    const roles = model.relations[node.predicate]; assert(roles, 'Unknown relation');
    assert.equal(node.participants.length, roles.length, 'Wrong arity');
    roles.forEach(([role, type], i) => {
      const p = node.participants[i];
      assert.equal(p.role, role, 'Wrong role order'); assert.equal(p.ordinal, i);
      assert.equal(nodes.get(p.target)?.type, type, 'Wrong role target');
    });
  }
  return nodes;
}

export async function compile(model, native, root = ROOT) {
  await validate(model, root);
  const { domain, schema: api, content, journal, projection } = native;
  const types = model.nodes.some(n => n.type === 'OBSERVATION') ? [...TYPES, 'OBSERVATION'] : TYPES;
  const kind = n => `omcr:kind:${n.type === 'RELATION' ? n.predicate : n.type}`;
  const common = { revisionPolicy: 'SINGLETON', allowedOwners: [OWNER] };
  const evidence = { referenceType: 'omcr:ref:evidence', roles: [{ role: 'omcr:role:source', targetKinds: ['omcr:kind:SOURCE'], minimum: 0, maximum: 3 }] };
  const schema = {
    _tag: 'HSWMCanonicalSchemaV2', contractVersion: api.HSWM_CANONICAL_SCHEMA_V2_CONTRACT_VERSION,
    schemaVersion: model.schemaVersion, scientificStatus: 'UNJUDGED',
    bootstrapTrustStatement: 'Local research content; schema admission and replay do not establish efficacy, user ratification or shared live authority.',
    owners: [{ address: OWNER, obligation: 'Preserve user requirements, primary source bytes, attributed findings, proposed applications and unrun evaluations separately.' }],
    kinds: [
      ...types.map(type => ({ kind: `omcr:kind:${type}`, form: 'ENTITY', ...common, minimumArity: 0, referenceContracts: type === 'SOURCE' ? [] : [evidence] })),
      ...Object.entries(model.relations).map(([predicate, roles]) => ({ kind: `omcr:kind:${predicate}`, form: 'RELATION', ...common, minimumArity: roles.length,
        referenceContracts: [evidence, { referenceType: 'omcr:ref:member', roles: roles.map(([role, type]) => ({ role: `omcr:role:${role}`, targetKinds: [`omcr:kind:${type}`], minimum: 1, maximum: 1 })) }] })),
    ],
  };
  unwrap(domain.validateHSWMCanonicalSchemaV2(schema));
  const digest = sha(jsonBytes(model)), lineage = Buffer.from(digest, 'hex').toString('base64url');
  const key = uid => ({ schemaVersion: model.schemaVersion, lineageId: `i:${lineage}`, atomUid: uid, revisionId: 0 });
  const atoms = model.nodes.map(node => ({
    _tag: 'CanonicalAtomV2', contractVersion: api.HSWM_CANONICAL_ATOM_V2_CONTRACT_VERSION,
    key: key(node.uid), kind: kind(node), responsibilityOwner: OWNER,
    content: unwrap(content.makeCanonicalAtomV2ContentDescriptor('application/json', jsonBytes(node))),
    provenance: { mode: node.type === 'SOURCE' ? 'BOOTSTRAP' : 'DERIVATION', evidenceSha256: node.type === 'SOURCE' ? node.sha256 : sha(jsonBytes(node)), sourceRef: node.type === 'SOURCE' ? null : key(node.sources[0]) },
    lifecycle: 'ADMITTED', references: [
      ...(node.participants ?? []).map(p => ({ referenceType: 'omcr:ref:member', role: `omcr:role:${p.role}`, target: key(p.target) })),
      ...(node.sources ?? []).slice(1).map(id => ({ referenceType: 'omcr:ref:evidence', role: 'omcr:role:source', target: key(id) })),
    ],
  })).sort((a, b) => domain.compareCanonicalAtomV2Keys(a.key, b.key));
  const genesis = unwrap(journal.makeCanonicalAtomV2StateJournalGenesis(`j:${lineage}`, schema));
  const prior = unwrap(journal.applyCanonicalAtomV2StateJournalGenesis(schema, genesis));
  const baseline = { state: prior, descriptor: unwrap(journal.describeCanonicalAtomV2StateJournalRecord(genesis)), journalLineageId: genesis.journalLineageId, schema: genesis.schema };
  const command = { _tag: 'CommitCanonicalAtomsV2', contractVersion: api.HSWM_CANONICAL_TRANSITION_V2_CONTRACT_VERSION,
    transitionId: `omcr:import:${digest}`, expectedStateRevision: 0, schemaVersion: model.schemaVersion,
    actorClaim: 'actor:Codex', authorizationRef: 'omcr:local-research', scope: 'omcr:local-content',
    decidedAt: model.recordedAt, traceRef: null, readSet: [], writes: atoms, provenanceSha256: digest };
  const result = commitAtoms(native, schema, baseline, command);
  const projected = unwrap(projection.compileCanonicalAtomV2RdfProjection(schema, result.source));
  unwrap(projection.verifyCanonicalAtomV2RdfProjection(schema, result.source, projected));
  return { ...result, model, native, schema, genesis, prior, command, projected };
}

export function dataset(c) {
  assert.equal(sha(jsonBytes(c.model)), c.command.provenanceSha256, 'Content changed after admission');
  const { Store, Parser, DataFactory: { namedNode, literal, quad } } = c.native;
  const store = new Store(new Parser({ format: 'N-Quads' }).parse(Buffer.from(c.projected.nquads).toString()));
  const graph = namedNode(`${V}content/${c.command.provenanceSha256}`);
  const iri = uid => namedNode(`${NATIVE}atom/${encodeURIComponent(c.native.schema.canonicalAtomV2KeyId(c.state.atoms.find(a => a.key.atomUid === uid).key))}`);
  const add = (s, p, o) => store.addQuad(quad(s, namedNode(p), o, graph));
  for (const n of c.model.nodes) {
    assert.equal(sha(jsonBytes(n)), c.state.atoms.find(a => a.key.atomUid === n.uid).content.sha256);
    const s = iri(n.uid);
    add(s, RDF + 'type', namedNode(V + n.type)); add(s, RDF + 'type', namedNode(PROV + 'Entity'));
    for (const [field, value] of Object.entries(n)) if (typeof value === 'string') add(s, V + field, literal(value));
    for (const source of n.sources ?? []) add(s, PROV + 'wasDerivedFrom', iri(source));
    const actor = n.authority === 'USER_PRIMARY' ? 'user' : n.authority === 'PRIMARY_PUBLICATION' ? encodeURIComponent(n.creator) : 'codex';
    add(s, PROV + 'wasAttributedTo', namedNode('urn:omcr:agent:' + actor));
  }
  return store;
}
const union = (c, store) => new c.native.Store([...store].map(q => c.native.DataFactory.quad(q.subject, q.predicate, q.object, c.native.DataFactory.defaultGraph())));
export async function shapes(c, store = dataset(c)) {
  const shape = new c.native.Store(new c.native.Parser().parse(await readFile(join(ROOT, 'graph/agent-cloud-research.shacl.ttl'), 'utf8')));
  const report = await new c.native.SHACLValidator(shape, { importGraph: () => Promise.reject(new Error('No remote shapes')) }).validate(union(c, store));
  return { conforms: report.conforms, results: report.results.map(r => ({ focus: r.focusNode?.value, path: r.path?.value, message: r.message.map(m => m.value) })) };
}
export async function query(c, id, store = dataset(c)) {
  const question = c.model.questions.find(q => q.id === id); assert(question, 'Unknown question');
  const sparql = `PREFIX r: <${V}> PREFIX h: <${NATIVE}vocab/> PREFIX prov: <${PROV}> ${question.sparql}`;
  assert.equal(unwrap(c.native.standards.validateKgQuery(sparql)), 'SELECT');
  const stream = await new c.native.QueryEngine().queryBindings(sparql, { sources: [union(c, store)], fetch: () => Promise.reject(new Error('No remote queries')) });
  const rows = [];
  for await (const binding of stream) {
    if (rows.length >= 256) { stream.destroy(); throw new Error('Row bound exceeded'); }
    rows.push(Object.fromEntries([...binding].map(([key, value]) => [key.value, value.value])));
  }
  return rows;
}
export async function check(c) {
  const store = dataset(c), shacl = await shapes(c, store); assert(shacl.conforms, JSON.stringify(shacl));
  for (const question of c.model.questions) assert.deepEqual(await query(c, question.id, store), question.expected, `Competency answer: ${question.id}`);
  return { status: 'PASS', atoms: c.state.atoms.length, primaryPublications: c.model.nodes.filter(n => n.origin === 'EXTERNAL_PRIMARY').length,
    sources: c.model.nodes.filter(n => n.type === 'SOURCE').length, nativeStateRevision: c.state.revision,
    nativeRdfBytes: c.projected.nquads.length, sourceBytes: 'MATCH', nativeSchema: 'PASS', journalReplay: 'PASS', shacl: shacl.conforms,
    questions: c.model.questions.map(q => q.id), writeBack: c.projected.manifest.writeBack,
    scope: 'LOCAL_HSWM_RESEARCH_CONTENT', efficacy: 'NOT_EVALUATED', liveHswmPublished: false };
}
export async function exportBundle(c, output) {
  await mkdir(output); // Immutable exports: refuse replacement of any existing directory.
  const nquads = await new Promise((resolve, reject) => {
    const writer = new c.native.Writer({ format: 'N-Quads' }); writer.addQuads([...dataset(c)]);
    writer.end((error, text) => error ? reject(error) : resolve(text));
  });
  const artifacts = { 'content.json': jsonBytes(c.model), 'schema.json': jsonBytes(c.schema), 'state.json': jsonBytes(c.state),
    'genesis.json': unwrap(c.native.journal.canonicalAtomV2StateJournalRecordBytes(c.genesis)), 'tail.json': c.source.tailRecordBytes,
    'envelopes.json': jsonBytes(c.envelopes.map(b => Buffer.from(b).toString('base64url'))),
    'native.nq': c.projected.nquads, 'native-projection.json': jsonBytes(c.projected.manifest), 'content-view.nq': nquads };
  for (const [name, bytes] of Object.entries(artifacts)) await writeFile(join(output, name), bytes, { flag: 'wx' });
}
export async function replay(output, native, sourceRoot = ROOT) {
  const json = async name => JSON.parse(await readFile(join(output, name), 'utf8'));
  const schema = await json('schema.json'), genesis = await json('genesis.json');
  const state = unwrap(native.journal.applyCanonicalAtomV2StateJournalGenesis(schema, genesis));
  const result = unwrap(native.journal.applyCanonicalAtomV2StateJournalCommit(schema, {
    state, descriptor: unwrap(native.journal.describeCanonicalAtomV2StateJournalRecord(genesis)), journalLineageId: genesis.journalLineageId, schema: genesis.schema,
  }, await json('tail.json'), (await json('envelopes.json')).map(b => Buffer.from(b, 'base64url'))));
  assert.deepEqual(result.state, await json('state.json'), 'Persisted state differs from replay');
  const c = await compile(await json('content.json'), native, sourceRoot);
  assert.deepEqual(c.schema, schema); assert.deepEqual(c.state, result.state);
  assert.equal(sha(await readFile(join(output, 'native.nq'))), sha(c.projected.nquads), 'Persisted RDF differs');
  assert.deepEqual(await json('native-projection.json'), c.projected.manifest);
  const saved = new native.Store(new native.Parser({ format: 'N-Quads' }).parse(await readFile(join(output, 'content-view.nq'), 'utf8')));
  assert(saved.equals(dataset(c)), 'Persisted content view differs');
  return { ...await check(c), persistedReplay: 'PASS' };
}

export async function main(argv = process.argv.slice(2)) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: { model: { type: 'string' }, 'output-dir': { type: 'string' }, 'source-root': { type: 'string' }, 'hswm-checkout': { type: 'string' }, help: { type: 'boolean' } } });
  if (values.help) { console.log('node scripts/agent_cloud_research.mjs check|query ID|export --output-dir NEW_DIR|replay --output-dir DIR [--model PATH] [--hswm-checkout PATH] [--source-root DIR (replay only)]'); return; }
  const [action, id, ...extra] = positionals;
  assert(['check', 'query', 'export', 'replay'].includes(action) && extra.length === 0, 'Use --help');
  assert(action === 'query' ? typeof id === 'string' : id === undefined);
  assert(['export', 'replay'].includes(action) === !!values['output-dir']);
  assert(action !== 'replay' || !values.model, 'Replay uses its persisted content model');
  assert(action === 'replay' || !values['source-root'], 'Source root is only valid for replay');
  const native = await loadNative(values['hswm-checkout']);
  if (action === 'replay') { console.log(JSON.stringify(await replay(resolve(values['output-dir']), native, values['source-root'] ? resolve(values['source-root']) : ROOT), null, 2)); return; }
  const c = await compile(await loadModel(ROOT, values.model), native);
  if (action === 'query') { assert((await shapes(c)).conforms); console.log(JSON.stringify(await query(c, id), null, 2)); return; }
  const result = await check(c);
  if (action === 'export') { await exportBundle(c, resolve(values['output-dir'])); result.exported = resolve(values['output-dir']); }
  console.log(JSON.stringify(result, null, 2));
}
if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) main().catch(error => { console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 1; });
