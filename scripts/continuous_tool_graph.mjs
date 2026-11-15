#!/usr/bin/env node
/** Compile OMC architecture content with HSWM's existing canonical atom kernel.
 * Local content modelling only: no model invocation, shared store or owner effects.
 */
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFile, realpath, mkdir, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { dirname, resolve, relative, isAbsolute, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';

export const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
export const VOCAB = 'https://gj3447.github.io/orbital_motion_cloud/continuous-tools/v1/';
export const NATIVE = 'https://hswm.invalid/canonical-atom-v2/rdf/v1/';
const OWNER = 'omc:owner:continuous-tool-content';
const PROV = 'http://www.w3.org/ns/prov#';
const RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#';
export const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const bytes = value => Buffer.from(JSON.stringify(value));
export const unwrap = result => {
  if (result._tag === 'Left') throw new Error(`${result.left.code}: ${result.left.detail}`);
  return result.right;
};
const contained = (root, path) => {
  const rel = relative(root, path);
  return rel !== '..' && !rel.startsWith('../') && !isAbsolute(rel);
};
const identifier = value => typeof value === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$/.test(value);

export async function loadNative(checkout = resolve(ROOT, '../HSWM')) {
  const runtime = resolve(checkout, 'src/hswm/effect-runtime');
  const require = createRequire(join(runtime, 'package.json'));
  const load = name => import(pathToFileURL(join(runtime, 'dist', `${name}.js`)));
  const [domain, journal, content, bound, projection, schema, standards] = await Promise.all([
    'canonical-atom-v2-domain', 'canonical-atom-v2-state-journal',
    'canonical-atom-v2-content', 'canonical-atom-v2-content-bound',
    'canonical-atom-v2-rdf-projection', 'canonical-atom-v2-schema', 'native-kg-standards',
  ].map(load));
  const n3 = require('n3');
  const shacl = await import(pathToFileURL(require.resolve('rdf-validate-shacl')));
  const { QueryEngine } = require('@comunica/query-sparql-rdfjs');
  return { domain, journal, content, bound, projection, schema, standards, ...n3,
    SHACLValidator: shacl.default, QueryEngine };
}

export async function loadModel(root = ROOT) {
  return JSON.parse(await readFile(join(root, 'graph/continuous-tool-growth.json'), 'utf8'));
}

/** A single native transition, journal commit and independent replay. */
export function commitAtoms(native, schema, baseline, command) {
  const { domain, journal, bound, schema: api } = native;
  const state = unwrap(domain.evolveCanonicalAtomsV2(schema, baseline.state, command));
  const receipt = domain.makeCanonicalAtomV2AcceptedReceipt(command, baseline.state.revision, state.revision);
  const persisted = [...command.writes].sort((left, right) => {
    const a = api.canonicalAtomV2KeyId(left.key), b = api.canonicalAtomV2KeyId(right.key);
    return a < b ? -1 : a > b ? 1 : 0;
  });
  const envelopes = persisted.map(atom => unwrap(bound.canonicalAtomV2EnvelopeBytes(atom)));
  const bindings = persisted.map(atom => ({ key: atom.key, payload: atom.content, envelope: unwrap(bound.describeCanonicalAtomV2Envelope(atom)) }));
  const tail = unwrap(journal.makeCanonicalAtomV2StateJournalCommit(schema, baseline, receipt, bindings, envelopes));
  const replay = unwrap(journal.applyCanonicalAtomV2StateJournalCommit(schema, baseline, tail, envelopes));
  assert.deepEqual(replay.state, state);
  const source = { journalLineageId: baseline.journalLineageId, schemaBinding: baseline.schema, state,
    tailDescriptor: replay.descriptor, tailRecordBytes: unwrap(journal.canonicalAtomV2StateJournalRecordBytes(tail)) };
  return { state, receipt, source, tail, envelopes, baseline: { ...baseline, state, descriptor: replay.descriptor } };
}

/** Validate content authority at the boundary that reads original bytes. */
export async function validateModel(model, root = ROOT) {
  assert.equal(model.schema, 'omc-continuous-tool-content/1');
  assert.equal(model.authority, 'SECONDARY_AI_MODEL_OF_USER_SOURCES');
  assert.equal(model.scope, 'LOCAL_CONTENT_GRAPH');
  assert(identifier(model.schemaVersion));
  assert(model.nodes.length > 0 && model.nodes.length <= 64);
  const nodes = new Map();
  const ids = new Set();
  for (const node of model.nodes) {
    assert(identifier(node.uid) && !ids.has(node.uid), 'Duplicate or invalid UID');
    ids.add(node.uid); nodes.set(node.uid, node);
    assert(typeof node.text === 'string' && node.text.length > 0);
    assert(typeof node.label === 'string' && node.label.length > 0);
    assert(['SOURCE', 'USER_ASSERTION', 'AI_INTERPRETATION', 'CONCEPT', 'RELATION'].includes(node.type));
  }
  const textBySource = new Map();
  const actualRoot = await realpath(root);
  for (const node of model.nodes.filter(node => node.type === 'SOURCE')) {
    assert.equal(node.authority, 'USER_PRIMARY');
    assert.equal(node.status, 'SOURCE_ONLY');
    assert(!isAbsolute(node.path) && contained(actualRoot, resolve(actualRoot, node.path)), 'Source path escapes owner');
    const path = await realpath(resolve(actualRoot, node.path));
    assert(contained(actualRoot, path), 'Source symlink escapes owner');
    const raw = await readFile(path);
    assert.equal(sha(raw), node.sha256, `Source changed: ${node.path}`);
    textBySource.set(node.uid, raw.toString('utf8'));
  }
  for (const node of model.nodes.filter(node => node.type !== 'SOURCE')) {
    assert(Array.isArray(node.sources) && node.sources.length > 0, 'Missing source');
    for (const source of node.sources) assert(textBySource.has(source), `Missing source: ${source}`);
    if (node.type === 'USER_ASSERTION') {
      assert.equal(node.authority, 'USER_PRIMARY');
      assert.equal(node.status, 'USER_ASSERTED_NOT_EMPIRICALLY_VERIFIED');
      assert(node.sources.length === 1 && node.text === node.quote, 'User text must remain verbatim');
      assert(textBySource.get(node.sources[0]).includes(node.quote), 'Quote does not occur in source');
    } else {
      assert.equal(node.authority, 'SECONDARY_AI');
      assert.equal(node.status, 'INTERPRETATION_NOT_USER_RATIFICATION');
    }
    if (node.type === 'RELATION') {
      const spec = model.relations[node.predicate];
      assert(spec, `Unknown predicate: ${node.predicate}`);
      assert.equal(node.participants.length, spec.roles.length, 'Wrong relation arity');
      spec.roles.forEach((role, i) => {
        const participant = node.participants[i];
        assert.equal(participant.role, role.role, 'Role order changed');
        assert.equal(participant.ordinal, i, 'Ordinal changed');
        const target = nodes.get(participant.target);
        assert(target && role.targetTypes.includes(target.type), 'Role target has wrong type');
      });
    } else assert.equal(node.participants, undefined);
  }
  return nodes;
}

export async function compile(model, native, root = ROOT) {
  await validateModel(model, root);
  const { domain, journal, content, projection, schema: api } = native;
  const allTypes = ['SOURCE', 'USER_ASSERTION', 'AI_INTERPRETATION', 'CONCEPT'];
  const kind = node => `omc:kind:${node.type === 'RELATION' ? node.predicate : node.type}`;
  const referenceType = 'omc:reference:member';
  const sourceContract = { referenceType: 'omc:reference:source', roles: [
    // The first source occupies native provenance.sourceRef; additional
    // evidence remains typed references instead of duplicating that first edge.
    { role: 'omc:role:evidence', targetKinds: ['omc:kind:SOURCE'], minimum: 0, maximum: 7 },
  ] };
  const common = { revisionPolicy: 'SINGLETON', allowedOwners: [OWNER] };
  const schema = {
    _tag: 'HSWMCanonicalSchemaV2', contractVersion: api.HSWM_CANONICAL_SCHEMA_V2_CONTRACT_VERSION,
    schemaVersion: model.schemaVersion, scientificStatus: 'UNJUDGED',
    bootstrapTrustStatement: 'Local OMC content model. Native admission means schema validity, not user ratification, live canonical authority, execution or efficacy.',
    owners: [{ address: OWNER, obligation: 'Preserve original sources and separately attributed interpretations in this OMC content graph.' }],
    kinds: [
      ...allTypes.map(type => ({ kind: `omc:kind:${type}`, form: 'ENTITY', ...common,
        minimumArity: 0, referenceContracts: type === 'SOURCE' ? [] : [sourceContract] })),
      ...Object.entries(model.relations).map(([predicate, contract]) => ({
        kind: `omc:kind:${predicate}`, form: 'RELATION', ...common,
        minimumArity: contract.roles.length,
        referenceContracts: [sourceContract, { referenceType, roles: contract.roles.map(role => ({
          role: `omc:role:${role.role}`, targetKinds: role.targetTypes.map(type => `omc:kind:${type}`), minimum: 1, maximum: 1,
        })) }],
      })),
    ],
  };
  unwrap(domain.validateHSWMCanonicalSchemaV2(schema));
  // Each content import is an isolated, content-addressed lineage. Rebuilding
  // changed input cannot silently reuse an old immutable canonical atom key.
  // Full SHA-256 in base64url keeps repeated RDF atom IRIs within the native
  // 1 MiB canonical artifact bound without dropping digest bits or references.
  const snapshot = Buffer.from(sha(bytes(model)), 'hex').toString('base64url');
  const key = uid => ({ schemaVersion: model.schemaVersion, lineageId: `i:${snapshot}`, atomUid: uid, revisionId: 0 });
  const payloads = new Map(model.nodes.map(node => [node.uid, bytes(node)]));
  const atoms = model.nodes.map(node => ({
    _tag: 'CanonicalAtomV2', contractVersion: api.HSWM_CANONICAL_ATOM_V2_CONTRACT_VERSION,
    key: key(node.uid), kind: kind(node), responsibilityOwner: OWNER,
    content: unwrap(content.makeCanonicalAtomV2ContentDescriptor('application/json', payloads.get(node.uid))),
    provenance: { mode: node.type === 'SOURCE' ? 'BOOTSTRAP' : 'DERIVATION',
      evidenceSha256: node.type === 'SOURCE' ? node.sha256 : sha(payloads.get(node.uid)),
      sourceRef: node.type === 'SOURCE' ? null : key(node.sources[0]) },
    lifecycle: 'ADMITTED',
    references: [
      ...(node.participants ?? []).map(p => ({ referenceType, role: `omc:role:${p.role}`, target: key(p.target) })),
      ...(node.sources ?? []).slice(1).map(source => ({ referenceType: 'omc:reference:source', role: 'omc:role:evidence', target: key(source) })),
    ],
  })).sort((left, right) => domain.compareCanonicalAtomV2Keys(left.key, right.key));
  const journalLineageId = `j:${snapshot}`;
  const genesis = unwrap(journal.makeCanonicalAtomV2StateJournalGenesis(journalLineageId, schema));
  const prior = unwrap(journal.applyCanonicalAtomV2StateJournalGenesis(schema, genesis));
  const command = {
    _tag: 'CommitCanonicalAtomsV2', contractVersion: api.HSWM_CANONICAL_TRANSITION_V2_CONTRACT_VERSION,
    transitionId: `omc:content-import:${sha(bytes(model))}`, expectedStateRevision: 0, schemaVersion: model.schemaVersion,
    actorClaim: 'actor:Codex', authorizationRef: 'omc:local-content-modelling', scope: 'omc:local-content-only',
    decidedAt: model.recordedAt, traceRef: null, readSet: [], writes: atoms, provenanceSha256: sha(bytes(model)),
  };
  const baseline = { state: prior, descriptor: unwrap(journal.describeCanonicalAtomV2StateJournalRecord(genesis)), journalLineageId, schema: genesis.schema };
  const { state, source, tail, envelopes } = commitAtoms(native, schema, baseline, command);
  const projected = unwrap(projection.compileCanonicalAtomV2RdfProjection(schema, source));
  unwrap(projection.verifyCanonicalAtomV2RdfProjection(schema, source, projected));
  return { model, native, schema, source, projected, payloads, state, command, prior, genesis, tail, envelopes };
}

/** Native projection omits raw content. Add an explicitly separate, hash-bound
 * content view; preserve all native named graphs and relation occurrences. */
export function dataset(compiled) {
  const { native, model, projected, state } = compiled;
  assert.equal(sha(bytes(model)), compiled.command.provenanceSha256, 'Content model changed after native admission');
  for (const node of model.nodes) {
    const atom = state.atoms.find(atom => atom.key.atomUid === node.uid);
    assert.equal(sha(bytes(node)), atom?.content.sha256, 'Payload does not match native content descriptor');
  }
  const { Parser, Store, DataFactory: { namedNode, literal, quad } } = native;
  const store = new Store(new Parser({ format: 'N-Quads' }).parse(Buffer.from(projected.nquads).toString()));
  const graph = namedNode(`${VOCAB}view/${sha(bytes(model))}`);
  const atomIri = uid => namedNode(`${NATIVE}atom/${encodeURIComponent(native.schema.canonicalAtomV2KeyId(state.atoms.find(atom => atom.key.atomUid === uid).key))}`);
  const add = (subject, property, object) => store.addQuad(quad(subject, namedNode(property), object, graph));
  for (const node of model.nodes) {
    const subject = atomIri(node.uid);
    add(subject, `${RDF}type`, namedNode(`${VOCAB}${node.type}`));
    add(subject, `${RDF}type`, namedNode(`${PROV}Entity`));
    for (const field of ['uid', 'label', 'text', 'authority', 'status', 'quote', 'path', 'sha256', 'externalUid', 'predicate']) {
      if (node[field] !== undefined) add(subject, `${VOCAB}${field}`, literal(node[field]));
    }
    for (const source of node.sources ?? []) add(subject, `${PROV}wasDerivedFrom`, atomIri(source));
    add(subject, `${PROV}wasAttributedTo`, namedNode(node.authority === 'USER_PRIMARY' ? 'urn:omc:agent:user' : 'urn:omc:agent:codex'));
  }
  return store;
}

export async function validateShapes(compiled, store = dataset(compiled), root = ROOT) {
  const { Parser, Store, SHACLValidator, DataFactory: { quad, defaultGraph } } = compiled.native;
  const shapes = new Store(new Parser().parse(await readFile(join(root, 'graph/continuous-tool-growth.shacl.ttl'), 'utf8')));
  // SHACL validates the explicit union view; original named graphs remain intact.
  const union = new Store([...store].map(q => quad(q.subject, q.predicate, q.object, defaultGraph())));
  const report = await new SHACLValidator(shapes, { importGraph: () => Promise.reject(new Error('Shape imports disabled')) }).validate(union);
  return { conforms: report.conforms, results: report.results.map(result => ({
    focus: result.focusNode?.value, path: result.path?.value,
    message: result.message.map(message => message.value),
  })) };
}

export async function query(compiled, id, store = dataset(compiled), maxRows = 256) {
  const question = compiled.model.questions.find(question => question.id === id);
  assert(question, `Unknown question: ${id}`);
  const { Store, DataFactory: { quad, defaultGraph }, QueryEngine } = compiled.native;
  const union = new Store([...store].map(q => quad(q.subject, q.predicate, q.object, defaultGraph())));
  const engine = new QueryEngine();
  const sparql = `PREFIX omc: <${VOCAB}>\nPREFIX h: <${NATIVE}vocab/>\nPREFIX prov: <${PROV}>\n${question.sparql}`;
  assert.equal(unwrap(compiled.native.standards.validateKgQuery(sparql)), 'SELECT');
  const stream = await engine.queryBindings(sparql, { sources: [union],
    fetch: () => Promise.reject(new Error('Network access is disabled for content queries')) });
  const bindings = [];
  for await (const binding of stream) {
    if (bindings.length >= maxRows) { stream.destroy(); throw new Error('Query row bound exceeded'); }
    bindings.push(binding);
  }
  return bindings.map(binding => Object.fromEntries([...binding].map(([key, value]) => [key.value, value.value])));
}

export async function check(compiled) {
  const store = dataset(compiled);
  const shacl = await validateShapes(compiled, store);
  assert(shacl.conforms, JSON.stringify(shacl));
  const questions = [];
  for (const question of compiled.model.questions) {
    const answers = await query(compiled, question.id, store);
    assert.deepEqual(answers, question.expected, `Competency answer changed: ${question.id}`);
    questions.push({ id: question.id, answers });
  }
  return { status: 'PASS', scope: 'LOCAL_HSWM_CONTENT_GRAPH', nativeStateRevision: compiled.state.revision,
    atomVersions: compiled.state.atoms.length, typedReferences: compiled.projected.manifest.counts.typedReferences,
    sourceBytes: 'MATCH', nativeSchema: 'PASS', journalReplay: 'PASS', shacl, questions,
    runtime: 'CONTENT_MODEL_ONLY_NO_AUTONOMOUS_TOOL_GENERATION_OR_SHARED_STATE_WRITE' };
}

export async function main(argv = process.argv.slice(2)) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: {
    help: { type: 'boolean' }, 'hswm-checkout': { type: 'string' }, 'output-dir': { type: 'string' },
  } });
  if (values.help) {
    console.log('node scripts/continuous_tool_graph.mjs check|query QUESTION|export --output-dir NEW_DIRECTORY [--hswm-checkout PATH]\nLocal HSWM content model, RDF/SHACL/SPARQL. No model calls or shared state writes.'); return;
  }
  const [action, question, ...extra] = positionals;
  assert(['check', 'query', 'export'].includes(action) && extra.length === 0, 'Use --help');
  assert(action === 'query' ? typeof question === 'string' : question === undefined, 'Unexpected arguments');
  assert(action === 'export' ? !!values['output-dir'] : !values['output-dir'], 'Output directory is only for export');
  const compiled = await compile(await loadModel(), await loadNative(values['hswm-checkout']));
  if (action === 'query') {
    const shape = await validateShapes(compiled); assert(shape.conforms, JSON.stringify(shape));
    console.log(JSON.stringify({ question, answers: await query(compiled, question) }, null, 2)); return;
  }
  const result = await check(compiled);
  if (action === 'export') {
    const output = resolve(values['output-dir']);
    await mkdir(output); // A pre-existing directory is never overwritten.
    const { Writer } = compiled.native;
    const nquads = await new Promise((resolve, reject) => {
      const writer = new Writer({ format: 'N-Quads' }); writer.addQuads([...dataset(compiled)]);
      writer.end((error, text) => error ? reject(error) : resolve(text));
    });
    const artifacts = {
      'native.nq': compiled.projected.nquads, 'content-view.nq': nquads,
      'native-projection.json': bytes(compiled.projected.manifest), 'schema.json': bytes(compiled.schema),
      'content.json': bytes(compiled.model), 'state.json': bytes(compiled.state),
      'genesis.json': unwrap(compiled.native.journal.canonicalAtomV2StateJournalRecordBytes(compiled.genesis)),
      'tail.json': compiled.source.tailRecordBytes,
      'envelopes.json': bytes(compiled.envelopes.map(raw => Buffer.from(raw).toString('base64url'))),
    };
    for (const [name, data] of Object.entries(artifacts)) await writeFile(join(output, name), data, { flag: 'wx' });
    result.exported = Object.keys(artifacts);
  }
  console.log(JSON.stringify(result, null, 2));
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch(error => { console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 1; });
}
