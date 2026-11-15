#!/usr/bin/env node
/** Freeze a bounded factual-lookup pilot from the actual native HSWM RDF view.
 * This is an explicit-UID selection experiment, not semantic retrieval or a
 * whole-program learning evaluation. Existing source/model bytes stay intact.
 */
import assert from 'node:assert/strict';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { spawnSync } from 'node:child_process';
import { ROOT, V, loadModel, loadNative, compile, check, dataset } from './agent_cloud_research.mjs';
import { sha, unwrap, commitAtoms } from './continuous_tool_graph.mjs';

const [action, destination] = process.argv.slice(2);
assert.equal(action, 'prepare', 'Usage: node scripts/p2p_hswm_evaluate.mjs prepare NEW_DIRECTORY');
assert(destination);
const out = resolve(destination), now = new Date().toISOString();
await mkdir(out, { mode: 0o700 });
const put = async (name, value) => {
  const raw = typeof value === 'string' ? value : JSON.stringify(value, null, 2) + '\n';
  await writeFile(join(out, name), raw, {flag:'wx', mode:0o600});
  return {path:name,sha256:sha(raw),bytes:Buffer.byteLength(raw)};
};
const native = await loadNative();
const modelPath = 'graph/p2p-hswm-research.json';
const model = await loadModel(ROOT, modelPath), c = await compile(model, native);
const checked = await check(c), store = dataset(c);
const fields = ['uid','type','label','text','status','authority','observedOutcome','predicate'];
const rows = model.nodes.map(node => {
  const subject = store.getQuads(null, native.DataFactory.namedNode(V+'uid'), native.DataFactory.literal(node.uid), null)[0].subject;
  const row = {};
  for (const field of fields) {
    const values = store.getQuads(subject, native.DataFactory.namedNode(V+field), null, null);
    assert(values.length <= 1);
    if (values.length) row[field] = values[0].object.value;
  }
  assert.deepEqual(row, Object.fromEntries(fields.filter(f => typeof node[f] === 'string').map(f => [f,node[f]])));
  return row;
});
const source = await put('native-view.json', rows);
const full = await put('full.txt', 'Provide the complete validated native content view to the model.');
const selected = await put('selected.txt', 'Select the exact requested UID from the validated native content view before calling the model.');
// Related observation/relation records belong to the same split. Each UID is
// queried once; the shared corpus and narrow lookup task limit generalization.
const candidates = model.nodes.filter(n => !['omcr:p2ph:s:user','omcr:p2ph:r:research','omcr:p2ph:s:hswm'].includes(n.uid));
assert.equal(candidates.length,32);
const family = uid => uid.replace(/^omcr:p2ph:(s|f|c|e|o|rel):/, '').replace(/^(check-|apply-)/,'');
const families = [...new Set(candidates.map(n => family(n.uid)))].sort();
const split = f => families.indexOf(f) % 2 ? 'holdout' : 'train';
const protocol = await put('protocol.txt', JSON.stringify({
  question:'For this fixed corpus, does exact-UID native context selection change factual lookup correctness and model token cost?',
  budget:{units:32,maxCallsPerUnit:1,maxOutputTokens:128,maxTotalTokensPerUnit:32768,perCallSeconds:60},
  design:'Fixed randomized 1:1 logging, one call per atom UID, related family confined to one split. Gold fixed before execution and absent from model request.',
  scope:'Operational model calls over a fixed authored lookup cohort. No semantic retrieval, novel-question generalization, long-term learning or live placement claim. Shared source corpus limits independent-family generalization.',
  inference:'Finite-table W and fixed holdout under declared randomized-unit assumptions; task distinctness does not establish population independence. No tuning after holdout.',
  receiver:'Adapter byte receipt, not model comprehension. Selected model prompts contain the chosen record only; full arm contains all records.',
  metric:'EXACT_BYTES after whitespace-only JSON array serialization. Utility=success-0.1*tokens/32768; no latency reward.',
  acceptance:{alpha:0.05,minimumGain:0.01,successNonInferiorityMargin:0.05,minTrainChosen:4,minHoldoutChosen:4},
  source:{path:modelPath,sha256:sha(await readFile(join(ROOT,modelPath)))},nativeCheck:checked,
  deferred:['WAN/NAT','semantic generalization','learned transition dispositions','shared HSWM writes']
},null,2));
const evidence = [source,full,selected,protocol].map((s,i)=>({id:['view','full','selected','protocol'][i],path:s.path,sha256:s.sha256,method:'CONTROLLED_EVALUATION',observedAt:now,description:i===0?'Verified native RDF content fields':'Predeclared local pilot input'}));
const template = {schema:'hswm-w-learning/v1',uid:'dataset:omc-p2p-hswm-lookup',revision:'1',recordedAt:now,actor:'agent:codex',dataKind:'OPERATIONAL',
  protocol:{uid:'protocol:omc-p2p-hswm-lookup',revision:'1',evidenceId:'protocol',fixedBeforeOutcomes:true,independentUnits:true,randomizedLogging:true,selector:'hswm-likeness:crypto-random-tickets',outcomeEvaluator:'hswm-likeness:EXACT_BYTES/v1',environmentRevision:'dev-01-dgx-20261018',tokenizerRevision:'served-qwen-tokenizer-unverified'},
  config:{tokenCostWeight:0.1,maxTokens:32768,minTrainChosen:4,minHoldoutChosen:4,minPropensity:0.05,alpha:0.05,minimumGain:0.01,successNonInferiorityMargin:0.05},evidence,
  graph:{uid:'graph:omc-p2p-hswm-lookup',revision:'1',rules:[{uid:'rule:native-view',revision:'1',evidenceId:'view',bytes:source.bytes},{uid:'rule:full',revision:'1',evidenceId:'full',bytes:full.bytes},{uid:'rule:selected',revision:'1',evidenceId:'selected',bytes:selected.bytes}],
    actions:['full','selected'].map(a=>({uid:'action:'+a,revision:'1',members:[{ruleUid:'rule:native-view',role:'source',ordinal:0},{ruleUid:'rule:'+a,role:'selection',ordinal:0}]})),
    contexts:[{uid:'context:lookup',revision:'1',allowedActions:['action:full','action:selected'],requiredRules:['rule:native-view'],requiredRoles:['source','selection'],maxActiveRules:2,maxBytes:131072}],
    placements:[{uid:'placement:lookup',revision:'1',contextUid:'context:lookup',actionUid:'action:full'}]},episodes:[],interactions:[]};
const templatePin = await put('template.json',template);
const units=[];
for (const [i,n] of candidates.entries()) {
  const prompt=await put(`task-${i}.json`,JSON.stringify({uid:n.uid}));
  const expected=await put(`gold-${i}.txt`,JSON.stringify([n.type,n.status,n.authority,n.observedOutcome??null]));
  units.push({uid:'unit:'+i,familyUid:'family:'+family(n.uid),split:split(family(n.uid)),contextUid:'context:lookup',prompt:{path:prompt.path,sha256:prompt.sha256},expected:{path:expected.path,sha256:expected.sha256},requiredRuleUids:['rule:native-view']});
}
const owner=resolve(ROOT,'../METAHUMOTONIC_DASHBOARD');
const routeResult=spawnSync('python3',[join(owner,'scripts/fleet.py'),'command','dgx','--','python3','-c','pass'],{cwd:owner,encoding:'utf8',timeout:10000});
assert.equal(routeResult.status,0,routeResult.stderr);
const route=JSON.parse(routeResult.stdout); assert.equal(route.argv[0],'ssh');
await put('route.json',{argv:route.argv.slice(0,-1)});
const worker=join(ROOT,'scripts/p2p_hswm_llm_worker.py');
await put('plan.json',{schema:'hswm-w-producer/v1',uid:'plan:omc-p2p-hswm-lookup',revision:'1',template:{path:templatePin.path,sha256:templatePin.sha256},
 runner:{kind:'json-process',executable:'/usr/bin/python3',args:[worker,'--route',join(out,'route.json'),'--model','qwen3.8-27b'],cliRevision:sha(await readFile(worker)),modelRevision:'served-qwen3.8-27b-20261018-weights-unverified',model:'qwen3.8-27b',timeoutMs:65000,maxOutputBytes:65536},
 distributions:[{contextUid:'context:lookup',choices:[{actionUid:'action:full',tickets:1},{actionUid:'action:selected',tickets:1}]}],units});

// Exercise the existing native journal under competing/reordered deliveries.
// These are concrete kernel calls, not a new distributed merge implementation.
const a=structuredClone(c.command), b=structuredClone(c.command);
a.transitionId+=':writer-a';b.transitionId+=':writer-b';
a.actorClaim='actor:writer-a';b.actorClaim='actor:writer-b';
// A source atom content changes on one competing branch; descriptors stay valid.
b.writes[0].content=unwrap(native.content.makeCanonicalAtomV2ContentDescriptor('application/json',Buffer.from('{"branch":"b"}')));
const genesis={state:c.prior,descriptor:unwrap(native.journal.describeCanonicalAtomV2StateJournalRecord(c.genesis)),journalLineageId:c.genesis.journalLineageId,schema:c.genesis.schema};
const A=commitAtoms(native,c.schema,genesis,a), B=commitAtoms(native,c.schema,genesis,b);
const cases=[];
const attempt=(id,previous,tail,envelopes)=>{
 const t=performance.now();const r=native.journal.applyCanonicalAtomV2StateJournalCommit(c.schema,previous,tail,envelopes);
 cases.push({id,outcome:r._tag==='Left'?'REJECTED':'ACCEPTED',reason:r._tag==='Left'?r.left.code:null,elapsedMs:performance.now()-t});
 return r;
};
attempt('branch-a-from-common-parent',genesis,A.tail,A.envelopes);
attempt('branch-b-from-common-parent',genesis,B.tail,B.envelopes);
attempt('b-after-a-stale-parent',A.baseline,B.tail,B.envelopes);
attempt('a-after-b-stale-parent',B.baseline,A.tail,A.envelopes);
attempt('duplicate-a',A.baseline,A.tail,A.envelopes);
attempt('branch-a-with-b-envelopes',genesis,A.tail,B.envelopes);
assert.deepEqual(cases.map(x=>x.outcome),['ACCEPTED','ACCEPTED','REJECTED','REJECTED','REJECTED','REJECTED']);
assert.notEqual(unwrap(native.journal.canonicalAtomV2StateSha256(A.state)),unwrap(native.journal.canonicalAtomV2StateSha256(B.state)));
await put('native-concurrency.json',{schema:'omc-p2p-hswm-native-concurrency/1',observedAt:now,cases,statesDiffer:true,
 automaticMerge:'NOT_IMPLEMENTED_IN_OMC_SNAPSHOT_PATH',scope:'LOCAL_NATIVE_JOURNAL_CONFLICT_DETECTION_NOT_BFT_CONVERGENCE',modelSha256:sha(await readFile(join(ROOT,modelPath))),runnerSha256:sha(await readFile(new URL(import.meta.url)))});
console.log(JSON.stringify({status:'PREPARED',directory:out,units:units.length,train:units.filter(u=>u.split==='train').length,holdout:units.filter(u=>u.split==='holdout').length,nativeCases:cases}));
