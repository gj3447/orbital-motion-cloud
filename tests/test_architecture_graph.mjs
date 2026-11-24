import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtemp,rm,symlink} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
import {ROOT,NS,V,loadModel,validateModel,dataset,shacl,query,check,verifySources,ownerRoots,explain,exportRdf} from '../scripts/architecture_graph.mjs';

const model=await loadModel(),compiled=await dataset(model);
const find=(m,id)=>m['@graph'].find(n=>n.id===id||n.id===NS+id);
const copy=()=>structuredClone(model);
const rowsKey=rows=>rows.map(r=>JSON.stringify(Object.fromEntries(Object.entries(r).sort()))).sort();

test('real JSON-LD is SHACL-conformant and RDF roundtrip preserves every triple',async()=>{
 assert.equal((await shacl(compiled)).conforms,true);
 const text=await exportRdf(model),round=new compiled.rdf.Store(new compiled.rdf.Parser().parse(text));
 assert.equal(round.size,compiled.store.size);
 for(const q of compiled.store)assert(round.has(q));
});

for(const q of model['@graph'].filter(n=>n.type==='CompetencyQuestion'))test('SPARQL exact answers: '+q.label,async()=>{
 assert.deepEqual(rowsKey((await query(model,q.id,compiled)).rows),rowsKey(q.expectedRows));
});

test('why follows benefit to primary source, existing claim, implementation and falsifier',()=>{
 const packet=explain(model,'contribution-return'),ids=new Set(packet.records.map(n=>n.id));
 assert(ids.has('omc:source:economy'));
 assert(ids.has('omc:flywheel:claim:settlement'));
 assert(ids.has(NS+'source:settlement'));
 assert(ids.has(NS+'eval:economy'));
 assert(ids.has(NS+'owner:mhc'));
 assert(ids.has(NS+'role:budget'));
 assert.equal(packet.subject.status,'HYPOTHESIS');
 assert.equal(find(model,'omc:source:economy').authority,'USER_PRIMARY');
 assert.match(find(model,'eval:economy').falsifier,/중복 청구/);
 assert.equal(packet.executionAuthorized,false);
});

test('funding is explicit before execution and separate from result settlement',()=>{
 const edges=model['@graph'].filter(n=>n.type==='Interaction');
 assert(edges.some(e=>e.from===NS+'cap:context'&&e.to===NS+'cap:budget'));
 assert(edges.some(e=>e.from===NS+'cap:budget'&&e.to===NS+'cap:transport'));
 assert(!edges.some(e=>e.from===NS+'cap:context'&&e.to===NS+'cap:transport'));
 assert(edges.some(e=>e.from===NS+'cap:verification'&&e.to===NS+'cap:settlement'));
 assert(find(model,'flow:transfer-execute').guard.includes(NS+'rule:reservations'));
 assert.equal(find(model,'role:budget').owner,NS+'owner:mhc');
});

test('333 recommendation preserves the source blockchain claim without ratifying a chain',()=>{
 const p=explain(model,'333');
 assert.equal(p.subject.decision,'NOT_REQUIRED_FOR_BASELINE');
 assert.equal(p.subject.status,'PROPOSED');
 assert(p.records.some(n=>n.id===NS+'statement:blockchain'&&n.status==='SOURCE_ASSERTED'));
 assert.equal(find(model,'component:333').selection,'REFERENCE_ONLY');
 assert.equal(find(model,'component:iroh').selection,'CANDIDATE');
});

test('feedback cycle is retained; only specific dependency relations could require acyclicity',()=>{
 const edges=model['@graph'].filter(n=>n.type==='Interaction');
 const adjacency=new Map();for(const e of edges)adjacency.set(e.from,[...(adjacency.get(e.from)||[]),e.to]);
 const reach=(start,target,seen=new Set())=>start===target||(!seen.has(start)&&Boolean(seen.add(start))&&(adjacency.get(start)||[]).some(n=>reach(n,target,seen)));
 assert(reach(NS+'cap:learning',NS+'cap:verification'));
 assert(reach(NS+'cap:verification',NS+'cap:learning'));
 assert.doesNotThrow(()=>validateModel(model));
});

test('source bytes, exact quotations, preserved claim IDs and research publication pins match',async()=>{
 assert.equal((await verifySources(model)).status,'MATCH');
 const prior=model['@graph'].filter(n=>n.type==='ExistingClaim');
 assert.equal(prior.length,8);
 assert.equal(find(model,'omc:flywheel:claim:premise').status,'HYPOTHESIS');
});

test('multicluster OS links the user definition and retains distinct participation permissions',async()=>{
 const [definition]= (await query(model,'os-scope',compiled)).rows;
 assert.equal(definition.model,'MULTI_CLUSTER_P2P_OS');
 assert.equal(definition.integrationState,'NOT_VERIFIED');
 assert.match(definition.quote,/멀티 클러스터 기반의 os 야 전체 컴퓨터 p2p/);
 assert.equal(definition.quotedFrom,NS+'source:os-user');
 const domains=Object.fromEntries((await query(model,'os-domains',compiled)).rows.map(row=>[row.domainKind,row.permissionState]));
 assert.deepEqual(domains,{
  DW_PRIVATE:'EXPLICIT_SCOPED_DECISION',
  METAHUMO_COMPANY:'OWNER_POLICY_REQUIRED',
  METAHUMO_PUBLIC:'USER_DECISION_OPEN'
 });
});

test('placement explains its CHU_OS interface, observed inputs, and unexecuted comparisons',()=>{
 const packet=explain(model,'contract:placement');
 const records=new Map(packet.records.map(record=>[record.id,record]));
 assert.equal(packet.subject.status,'PROPOSED');
 assert(records.has(NS+'component:chu-os'));
 assert(records.has(NS+'component:hoh'));
 assert(records.has(NS+'source:os-user'));
 assert.equal(records.get(NS+'paper:os-p08').status,'SOURCE_REPORTED');
 assert.equal(records.get(NS+'observation:os-d05-hold-baseline').status,'SOURCE_REPORTED');
 assert.equal(records.get(NS+'eval:os-hardware').status,'NOT_EXECUTED');
 assert.equal(packet.executionAuthorized,false);
});

const invalid=(name,mutate,pattern)=>test(name,()=>{const m=copy();mutate(m);assert.throws(()=>validateModel(m),pattern);});
invalid('duplicates rejected before RDF coalesces identities',m=>m['@graph'].push({...m['@graph'][0]}),/Duplicate/);
invalid('dangling needs are rejected',m=>find(m,'reason:better-answers').needs.push(NS+'missing'),/Dangling/);
invalid('semantic domain/range cannot point from an interaction to a source',m=>find(m,'flow:verify-settle').to=NS+'source:settlement',/mistyped/);
invalid('AI design cannot become user canon',m=>find(m,'decision:333').authority='USER_PRIMARY',/user canon/);
invalid('an attributed source assertion must keep its source authority',m=>find(m,'statement:entry').authority='USER_PRIMARY',/Statement source/);
invalid('a recommendation cannot become an approved runtime effect',m=>find(m,'decision:333').status='ACTIVE',/Qualified relation/);
invalid('missing source rationale is refused',m=>delete find(m,'role:settle').basedOn,/Qualified relation/);
invalid('ownership is not silently transferred with a binding',m=>find(m,'role:settle').owner=NS+'owner:omc',/owner differs/);
invalid('existing code needs a real source binding',m=>find(m,'cap:settlement').realizedBy=[],/implementation source/);
invalid('benefit cannot be promoted to measured efficacy',m=>find(m,'reason:better-answers').status='VERIFIED',/Motivation/);
invalid('execution and effect assertions cannot come from graph checks',m=>find(m,'design').runtimeIntegrated=true,/does not prove runtime/);
invalid('evaluation cannot be declared passed without new evidence contract',m=>find(m,'eval:utility').status='PASS',/Evaluation/);
invalid('unknown fields cannot disappear in JSON-LD',m=>find(m,'reason:better-answers').guaranteedReturn=true,/Unknown node property/);
invalid('remote contexts cannot fetch external documents',m=>m['@context']='https://example.invalid/context',/inline owner context/);
invalid('source path traversal is rejected',m=>find(m,'source:request').path='../other',/source path/);
invalid('SPARQL cannot reach external endpoints',m=>find(m,'question:why').sparql='SELECT ?id WHERE { SERVICE <https://example.invalid/> {?id ?p ?o} }',/local SELECT/);
invalid('OS scope cannot substitute an AI summary for the defining user statement',
 m=>find(m,'scope:multicluster-p2p-os').basedOn=[NS+'source:os-operating-boundary'],/OS definition/);
invalid('corporate owner policy cannot replace the open public-eligibility decision',
 m=>find(m,'domain:public').permissionState='OWNER_POLICY_REQUIRED',/not an access grant/);
invalid('OS contracts need a real level rather than a capability or source',
 m=>find(m,'contract:recovery').atLevel=NS+'cap:execution',/mistyped atLevel/);

test('a forged quote is rejected even if its graph structure is valid',async()=>{
 const m=copy();find(m,'statement:contribution').quote+=' 원문에 없는 보장';
 await assert.rejects(verifySources(m),/Quote differs/);
});
test('projection cannot change an old claim while retaining its UID',async()=>{
 const m=copy();find(m,'omc:flywheel:claim:premise').qualification='성능 우위가 입증됐다';
 await assert.rejects(verifySources(m),/changed meaning/);
});
test('matching node count does not excuse source drift',async()=>{
 const m=copy();find(m,'source:request').sha256='0'.repeat(64);
 await assert.rejects(verifySources(m),/digest mismatch/);
});
test('a different registered research commit is not silently substituted',async()=>{
 const m=copy();find(m,'research:work:omc-hswm-p2p-333-review-20261108:HOW_TO').ownerCommit='0'.repeat(40);
 await assert.rejects(verifySources(m),/publication pin mismatch/);
});
test('the right paper digest cannot be used with another paper URL',async()=>{
 const m=copy();find(m,'paper:os-p04').uri=find(m,'paper:os-p05').uri;
 await assert.rejects(verifySources(m),/Paper reference differs/);
});
test('an observation cannot claim an invented sentence of its cited report',async()=>{
 const m=copy();find(m,'observation:os-thp-variation').excerpt='공개 P2P 실행에서 지연이 줄었다.';
 await assert.rejects(verifySources(m),/Reported observation differs/);
});
test('source symlinks cannot escape the declared owner root',async()=>{
 const dir=await mkdtemp(join(tmpdir(),'omc-architecture-'));
 try{
  await symlink(join(ROOT,'records'),join(dir,'records'));
  const roots=ownerRoots();roots.set('OMC',dir);
  await assert.rejects(verifySources(model,roots),/Source symlink/);
 }finally{await rm(dir,{recursive:true,force:true});}
});
test('wrong expected semantic answer fails the graph check',async()=>{
 const m=copy();find(m,'question:333').expectedRows[0].decision='REQUIRED';
 await assert.rejects(check(m),/Wrong competency answer/);
});

function modifiedRdf(id,predicate,value){
 const {namedNode,literal,quad}=compiled.rdf.DataFactory,store=new compiled.rdf.Store([...compiled.store]);
 const s=namedNode(id),p=namedNode(predicate);
 store.removeQuads(store.getQuads(s,p,null,null));
 if(value!==null)store.addQuad(quad(s,p,typeof value==='string'?literal(value):value));
 return {...compiled,store};
}
test('SHACL itself rejects a missing motivation condition',async()=>{
 assert.equal((await shacl(modifiedRdf(NS+'reason:better-answers',V+'condition',null))).conforms,false);
});
test('SHACL itself rejects a mistyped role owner',async()=>{
 const value=compiled.rdf.DataFactory.namedNode(NS+'source:settlement');
 assert.equal((await shacl(modifiedRdf(NS+'role:settle',V+'owner',value))).conforms,false);
});
test('SHACL itself rejects promotion of an unexecuted evaluation',async()=>{
 assert.equal((await shacl(modifiedRdf(NS+'eval:utility',V+'status','PASS'))).conforms,false);
});
test('SHACL itself rejects user authority for an AI interpretation',async()=>{
 assert.equal((await shacl(modifiedRdf(NS+'decision:333',V+'authority','USER_PRIMARY'))).conforms,false);
});
test('SHACL itself rejects putting public participants under corporate owner permission',async()=>{
 assert.equal((await shacl(modifiedRdf(NS+'domain:public',V+'permissionState','OWNER_POLICY_REQUIRED'))).conforms,false);
});
test('CLI exposes actual query and refuses unknown questions',()=>{
 const p=spawnSync('python3',['cli.py','architecture','query','333'],{cwd:ROOT,encoding:'utf8',timeout:15000});
 assert.equal(p.status,0,p.stderr);assert.equal(JSON.parse(p.stdout).rows[0].decision,'NOT_REQUIRED_FOR_BASELINE');
 const bad=spawnSync('python3',['cli.py','architecture','query','not-a-question'],{cwd:ROOT,encoding:'utf8',timeout:15000});
 assert.notEqual(bad.status,0);assert.match(bad.stderr,/Unknown question/);
});
