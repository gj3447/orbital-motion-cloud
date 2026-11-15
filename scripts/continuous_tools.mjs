#!/usr/bin/env node
/** Local, growing catalog of read-only graph programs. HSWM owns admission and
 * journal replay; its existing SPARQL engine interprets the stored programs.
 * No model endpoint, arbitrary code execution, HOH service or shared KG write.
 */
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { mkdir, open, readdir, readFile, lstat, realpath, rename, rm } from 'node:fs/promises';
import { execFile } from 'node:child_process';
import { join, resolve, relative, isAbsolute } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';
import { ROOT, loadNative, loadModel, compile, query, validateShapes, commitAtoms, sha, unwrap } from './continuous_tool_graph.mjs';

const SCRIPT = fileURLToPath(import.meta.url);
const OWNER = 'omc:owner:local-query-tools';
const VERSION = 'omc:query-tools:v1';
const MAX_RECORDS = 256;
const MAX_RECORD_BYTES = 131072; // At most 32 MiB of committed local events.
const encode = value => Buffer.from(JSON.stringify(value));
const id = value => typeof value === 'string' && /^[a-z][a-z0-9-]{0,63}$/.test(value);
const exact = (value, keys) => assert(value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).sort().join('|') === [...keys].sort().join('|'), 'Unexpected fields');
const text = (value, max = 4000) => assert(typeof value === 'string' && value.trim() && value.length <= max, 'Invalid text');
const hash = value => sha(encode(value));

export function toolSchema(native) {
  const ref = (role, target) => ({ referenceType: 'omc:tool-reference', roles: [
    { role, targetKinds: [`omc:${target}`], minimum: 1, maximum: 1 },
  ] });
  return {
    _tag: 'HSWMCanonicalSchemaV2', contractVersion: native.schema.HSWM_CANONICAL_SCHEMA_V2_CONTRACT_VERSION,
    schemaVersion: VERSION, scientificStatus: 'UNJUDGED',
    bootstrapTrustStatement: 'Local query-tool observations, not shared HSWM authority, authenticated user assessments or learned Semantic Weight.',
    owners: [{ address: OWNER, obligation: 'Keep immutable programs, exact executions and caller-reported assessments distinct.' }],
    kinds: [['tool', []], ['run', [ref('program', 'tool')]], ['assessment', [ref('outcome', 'run')]]].map(([kind, refs]) => ({
      kind: `omc:${kind}`, form: kind === 'tool' ? 'ENTITY' : 'RELATION', revisionPolicy: 'SINGLETON',
      allowedOwners: [OWNER], minimumArity: refs.length, referenceContracts: refs,
    })),
  };
}

export async function validateCandidate(candidate, native) {
  exact(candidate, ['id', 'label', 'description', 'tags', 'sparql', 'expected', 'origin']);
  assert(id(candidate.id), 'Invalid tool ID'); text(candidate.label, 160); text(candidate.description);
  assert(Array.isArray(candidate.tags) && candidate.tags.length > 0 && candidate.tags.length <= 8 &&
    candidate.tags.every(id) && new Set(candidate.tags).size === candidate.tags.length, 'Invalid exact-match tags');
  text(candidate.sparql, 8192);
  assert.equal(unwrap(native.standards.validateKgQuery(candidate.sparql)), 'SELECT');
  assert(Array.isArray(candidate.expected) && candidate.expected.length > 0 && candidate.expected.length <= 256, 'Expected answers required');
  assert(candidate.expected.every(row => row && typeof row === 'object' && !Array.isArray(row) &&
    Object.values(row).every(value => typeof value === 'string')), 'Expected answers must be string bindings');
  exact(candidate.origin, ['authority', 'sourcePath', 'sourceSha256']);
  assert.equal(candidate.origin.authority, 'AI_AUTHORED');
  text(candidate.origin.sourcePath, 512);
  const path = await realpath(resolve(ROOT, candidate.origin.sourcePath)), rel = relative(await realpath(ROOT), path);
  assert(!isAbsolute(candidate.origin.sourcePath) && rel !== '..' && !rel.startsWith('../') && !isAbsolute(rel), 'Source escapes owner');
  assert.equal(sha(await readFile(path)), candidate.origin.sourceSha256, 'Tool origin source changed');
  assert(encode(candidate).length <= 32768, 'Candidate exceeds bound');
}

export async function readJson(path, maximum = 1_048_576) {
  const stat = await lstat(path);
  assert(stat.isFile() && stat.size <= maximum, 'Expected bounded regular file');
  const raw = await readFile(path);
  assert(raw.length <= maximum, 'File grew past bound');
  return JSON.parse(raw.toString('utf8'));
}

async function publish(directory, name, value) {
  const temporary = join(directory, `.pending-${randomUUID()}`), destination = join(directory, name);
  const raw = encode(value); assert(raw.length <= MAX_RECORD_BYTES, 'Local record byte bound exceeded');
  const file = await open(temporary, 'wx', 0o600);
  try {
    try { await file.writeFile(raw); await file.sync(); } finally { await file.close(); }
    // The exclusive store lock serializes publishers; every name is append-only.
    try { await lstat(destination); assert.fail('Immutable record already exists'); }
    catch (error) { if (error.code !== 'ENOENT') throw error; }
    await rename(temporary, destination);
    const parent = await open(directory, 'r');
    try { await parent.sync(); } finally { await parent.close(); }
  } finally { await rm(temporary, { force: true }); }
}

export async function withStore(path, native, action) {
  const directory = resolve(path);
  await mkdir(directory, { recursive: true, mode: 0o700 });
  assert((await realpath(directory)) === directory, 'Store must be a direct directory');
  const lock = join(directory, '.lock');
  try { await mkdir(lock); } catch (error) {
    if (error.code === 'EEXIST') throw new Error('Store is locked; inspect its active writer before recovering a stale lock');
    throw error;
  }
  try {
    const schema = toolSchema(native), manifestPath = join(directory, 'manifest.json');
    let manifest;
    try { manifest = await readJson(manifestPath); } catch (error) {
      if (error.code !== 'ENOENT') throw error;
      const entries = await readdir(directory);
      assert(entries.every(name => name === '.lock' || name.startsWith('.pending-')), 'Missing manifest in nonempty store');
      const lineage = `omc:query-store:${randomUUID()}`;
      manifest = { schema, genesis: unwrap(native.journal.makeCanonicalAtomV2StateJournalGenesis(lineage, schema)) };
      await publish(directory, 'manifest.json', manifest);
    }
    exact(manifest, ['schema', 'genesis']); assert.deepEqual(manifest.schema, schema, 'Store schema drift');
    let baseline = {
      state: unwrap(native.journal.applyCanonicalAtomV2StateJournalGenesis(schema, manifest.genesis)),
      descriptor: unwrap(native.journal.describeCanonicalAtomV2StateJournalRecord(manifest.genesis)),
      journalLineageId: manifest.genesis.journalLineageId, schema: manifest.genesis.schema,
    };
    const names = (await readdir(directory)).filter(name => name !== 'manifest.json' && name !== '.lock' && !name.startsWith('.pending-')).sort();
    assert(names.length <= MAX_RECORDS, 'Local journal record budget exceeded');
    const events = [];
    for (const [index, name] of names.entries()) {
      assert.equal(name, `${String(index + 1).padStart(6, '0')}.json`, 'Journal gap or unexpected file');
      const record = await readJson(join(directory, name), MAX_RECORD_BYTES);
      exact(record, ['tail', 'envelopes', 'payload']); assert.equal(record.envelopes.length, 1);
      const envelopes = record.envelopes.map(raw => Buffer.from(raw, 'base64url'));
      const replay = unwrap(native.journal.applyCanonicalAtomV2StateJournalCommit(schema, baseline, record.tail, envelopes));
      const atom = replay.state.atoms.find(atom => !baseline.state.atoms.some(old => native.schema.canonicalAtomV2KeyId(old.key) === native.schema.canonicalAtomV2KeyId(atom.key)));
      assert(atom && replay.state.atoms.length === baseline.state.atoms.length + 1, 'One event per commit required');
      assert.deepEqual(unwrap(native.content.makeCanonicalAtomV2ContentDescriptor('application/json', encode(record.payload))), atom.content, 'Payload binding changed');
      assert.equal(atom.kind, `omc:${record.payload.type}`);
      events.push({ ...record.payload, key: atom.key });
      baseline = { ...baseline, state: replay.state, descriptor: replay.descriptor };
    }
    const store = { events, schema, native, get baseline() { return baseline; },
      async append(type, data, target = null) {
        assert(events.length < MAX_RECORDS, 'Local journal record budget exceeded');
        const payload = { type, data }, digest = hash(payload);
        const key = { schemaVersion: VERSION, lineageId: baseline.journalLineageId, atomUid: `omc:${type}:${digest}`, revisionId: 0 };
        const atom = { _tag: 'CanonicalAtomV2', contractVersion: native.schema.HSWM_CANONICAL_ATOM_V2_CONTRACT_VERSION,
          key, kind: `omc:${type}`, responsibilityOwner: OWNER, lifecycle: 'ADMITTED',
          content: unwrap(native.content.makeCanonicalAtomV2ContentDescriptor('application/json', encode(payload))),
          provenance: { mode: target ? 'DERIVATION' : 'OBSERVATION', evidenceSha256: digest, sourceRef: target },
          references: target ? [{ referenceType: 'omc:tool-reference', role: type === 'run' ? 'program' : 'outcome', target }] : [],
        };
        const command = { _tag: 'CommitCanonicalAtomsV2', contractVersion: native.schema.HSWM_CANONICAL_TRANSITION_V2_CONTRACT_VERSION,
          transitionId: `omc:event:${digest}`, expectedStateRevision: baseline.state.revision, schemaVersion: VERSION,
          actorClaim: 'actor:omc-local-cli', authorizationRef: 'omc:local-query-tool-store', scope: 'omc:local-read-only-queries',
          decidedAt: new Date().toISOString(), traceRef: null, readSet: target ? [target] : [], writes: [atom], provenanceSha256: digest,
        };
        const committed = commitAtoms(native, schema, baseline, command);
        await publish(directory, `${String(committed.state.revision).padStart(6, '0')}.json`, {
          tail: committed.tail, envelopes: committed.envelopes.map(raw => Buffer.from(raw).toString('base64url')), payload,
        });
        baseline = committed.baseline;
        const event = { ...payload, key }; events.push(event); return event;
      },
    };
    return await action(store);
  } finally { await rm(lock, { recursive: true }); }
}

// Evaluating even a read-only query is bounded in a disposable child process.
export async function evaluate(sparql, checkout) {
  const args = ['--max-old-space-size=256', SCRIPT, 'evaluate'];
  if (checkout) args.push('--hswm-checkout', checkout);
  const child = execFile(process.execPath, args, { cwd: ROOT, timeout: 12000, maxBuffer: 131072, killSignal: 'SIGKILL' });
  child.stdin.end(JSON.stringify({ sparql }));
  const output = await new Promise((resolveResult, reject) => {
    let stdout = '', stderr = '';
    child.stdout.on('data', chunk => { stdout += chunk; }); child.stderr.on('data', chunk => { stderr += chunk; });
    child.on('error', reject);
    child.on('close', (code, signal) => code === 0 ? resolveResult(stdout) : reject(new Error(`Query worker failed (${signal ?? code}): ${stderr.slice(0,300)}`)));
  });
  return JSON.parse(output);
}

export function discover(store, tag) {
  if (tag !== undefined) assert(id(tag), 'Invalid tag');
  return store.events.filter(event => event.type === 'tool' && (!tag || event.data.candidate.tags.includes(tag))).map(event => {
    const runs = store.events.filter(run => run.type === 'run' && run.data.toolId === event.data.candidate.id);
    const assessments = store.events.filter(item => item.type === 'assessment' && runs.some(run => run.data.request.requestId === item.data.requestId));
    // Conservative, explicit eligibility rule, not a learned Semantic Weight.
    const eligible = !assessments.some(item => item.data.verdict === 'REJECT');
    return { id: event.data.candidate.id, label: event.data.candidate.label, tags: event.data.candidate.tags, eligible,
      executions: runs.length, assessments: assessments.length, key: event.key };
  });
}

export async function admit(store, candidate, checkout) {
  await validateCandidate(candidate, store.native);
  const prior = store.events.find(event => event.type === 'tool' && event.data.candidate.id === candidate.id);
  if (prior) { assert.deepEqual(prior.data.candidate, candidate, 'Tool ID is immutable; use a new ID for a new program'); return prior; }
  const observed = await evaluate(candidate.sparql, checkout);
  assert.deepEqual(observed.answers, candidate.expected, 'Candidate does not answer its declared example');
  return store.append('tool', { candidate, admission: { ...observed, interpretation: 'DECLARED_EXAMPLE_MATCH_NOT_GENERAL_CORRECTNESS' } });
}

export async function runTool(store, request, checkout, evaluator = evaluate) {
  exact(request, ['requestId', 'toolId', 'message', 'origin']);
  assert(id(request.requestId) && id(request.toolId), 'Invalid request or tool ID'); text(request.message);
  assert(['LOCAL_CLI', 'HOH_CHAT_EXPORT'].includes(request.origin), 'Unknown caller-reported origin');
  const prior = store.events.find(event => event.type === 'run' && event.data.request.requestId === request.requestId);
  if (prior) { assert.deepEqual(prior.data.request, request, 'Request ID reused with changed input'); return prior; }
  const entry = discover(store).find(tool => tool.id === request.toolId);
  assert(entry?.eligible, 'Tool unavailable or rejected by recorded assessment');
  const tool = store.events.find(event => event.type === 'tool' && event.data.candidate.id === request.toolId);
  let observed;
  try {
    await validateCandidate(tool.data.candidate, store.native);
    observed = { status: 'SUCCEEDED', ...await evaluator(tool.data.candidate.sparql, checkout) };
  } catch (error) {
    observed = { status: 'FAILED', failure: String(error.message).slice(0, 500) };
  }
  return store.append('run', { request, toolId: request.toolId, querySha256: sha(Buffer.from(tool.data.candidate.sparql)),
    ...observed, originAttestation: 'CALLER_SUPPLIED_NOT_AUTHENTICATED_HOH' }, tool.key);
}

export async function assess(store, input) {
  exact(input, ['requestId', 'verdict', 'reason']); assert(id(input.requestId));
  assert(['ACCEPT', 'REJECT'].includes(input.verdict)); text(input.reason);
  const prior = store.events.find(event => event.type === 'assessment' && event.data.requestId === input.requestId);
  if (prior) { assert.deepEqual(prior.data, { ...input, authority: 'CALLER_REPORTED' }, 'Assessment is immutable'); return prior; }
  const run = store.events.find(event => event.type === 'run' && event.data.request.requestId === input.requestId);
  assert(run, 'Assessment requires an actual recorded execution');
  return store.append('assessment', { ...input, authority: 'CALLER_REPORTED' }, run.key);
}

export async function main(argv = process.argv.slice(2)) {
  const { values, positionals } = parseArgs({ args: argv, allowPositionals: true, options: {
    help: { type: 'boolean' }, store: { type: 'string' }, input: { type: 'string' }, tag: { type: 'string' }, 'hswm-checkout': { type: 'string' },
  } });
  if (values.help) {
    console.log('node scripts/continuous_tools.mjs admit|run|assess --store DIR --input FILE\nnode scripts/continuous_tools.mjs discover|inspect --store DIR [--tag EXACT_TAG]\nAll actions support --hswm-checkout PATH. Programs are local SELECT queries, not arbitrary code.'); return;
  }
  const [action] = positionals; assert.equal(positionals.length, 1, 'Use --help');
  const native = await loadNative(values['hswm-checkout']);
  if (action === 'evaluate') {
    let input = ''; for await (const chunk of process.stdin) { input += chunk; assert(input.length <= 32768); }
    const { sparql } = JSON.parse(input);
    const compiled = await compile(await loadModel(), native);
    assert((await validateShapes(compiled)).conforms, 'Graph SHACL failed');
    const model = { ...compiled.model, questions: [...compiled.model.questions, { id: 'dynamic-query', sparql }] };
    // Only the query list changes, never the admitted content or its dataset.
    const { dataset } = await import('./continuous_tool_graph.mjs');
    const answers = await query({ ...compiled, model }, 'dynamic-query', dataset(compiled));
    const result = { answers, graphModelSha256: hash(compiled.model), graphStateSha256: compiled.projected.manifest.source.stateSha256 };
    assert(encode(result).length <= 65536, 'Answer byte bound exceeded');
    console.log(JSON.stringify(result)); return;
  }
  assert(['admit', 'run', 'assess', 'discover', 'inspect'].includes(action) && values.store, 'Use --help');
  assert(['admit', 'run', 'assess'].includes(action) ? values.input && !values.tag : !values.input, 'Unexpected input/tag');
  const result = await withStore(values.store, native, async store => {
    if (action === 'discover') return discover(store, values.tag);
    if (action === 'inspect') return { state: store.baseline.state, events: store.events };
    const input = await readJson(values.input, 32768);
    if (action === 'admit') return admit(store, input, values['hswm-checkout']);
    if (action === 'run') return runTool(store, input, values['hswm-checkout']);
    return assess(store, input);
  });
  console.log(JSON.stringify({ scope: 'LOCAL_GRAPH_QUERY_TOOL_LOOP', result }, null, 2));
}

if (process.argv[1] && resolve(process.argv[1]) === SCRIPT) {
  main().catch(error => { console.error(JSON.stringify({ status: 'REJECTED', reason: error.message })); process.exitCode = 1; });
}
