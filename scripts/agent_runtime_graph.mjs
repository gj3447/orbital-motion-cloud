#!/usr/bin/env node
/** Local HSWM operational evidence, with native journal, RDF, SHACL and bounded queries. */
import assert from 'node:assert/strict';
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { execFile } from 'node:child_process';
import { promisify } from 'node:util';
import { parseArgs } from 'node:util';
import { ROOT, NATIVE, loadNative, sha, unwrap, commitAtoms } from './continuous_tool_graph.mjs';

export const V='https://gj3447.github.io/orbital_motion_cloud/agents/v1/';
const PROV='http://www.w3.org/ns/prov#', RDF='http://www.w3.org/1999/02/22-rdf-syntax-ns#';
const bytes=x=>Buffer.from(JSON.stringify(x));
const identifier=x=>typeof x==='string' && /^omca:[A-Za-z0-9:_-]{1,180}$/.test(x);

export function validate(model) {
  assert.equal(model.schema,'omc-agent-graph/1');assert.equal(model.scope,'LOCAL_OPERATIONAL_EVIDENCE');
  assert.equal(model.authority,'SECONDARY_AI');assert.equal(new Date(model.recordedAt).toISOString(),model.recordedAt);
  const contract=model.contract;
  assert.equal(contract.schema,'omc-agent-graph-contract/1');assert.equal(contract.authority,'SECONDARY_AI');
  assert.equal(contract.scope,model.scope);assert.equal(contract.owner,'omca:owner:gateway');
  assert(model.nodes.length>0 && model.nodes.length<=64 && model.relations.length<=64);
  const nodes=new Map(),ids=new Set(),pairs=new Set();
  for(const n of model.nodes) {
    assert(identifier(n.uid)&&!ids.has(n.uid),'Duplicate/invalid UID');ids.add(n.uid);nodes.set(n.uid,n);
    assert(contract.types.includes(n.type),'Unknown type');assert(typeof n.label==='string' && n.label);
    const expected=n.type==='SOURCE'?'LOCAL_SOURCE_BYTES':['TOOL','AGENT'].includes(n.type)?'SECONDARY_AI':'LOCAL_OBSERVATION';
    assert.equal(n.authority,expected,'Authority escalation');
    if(n.type==='SOURCE') {
      const raw=Buffer.from(n.data.content_base64,'base64');assert.equal(raw.length,n.data.bytes);assert.equal(sha(raw),n.data.sha256,'Source changed');
      if(n.uid==='omca:source:contract')assert.deepEqual(JSON.parse(raw),contract,'Contract/source mismatch');
    }
  }
  const evidence=n=>{assert(Array.isArray(n.sources)&&n.sources.length>=1&&n.sources.length<=4,'Missing evidence');for(const s of n.sources)assert.equal(nodes.get(s)?.type,'SOURCE','Dangling evidence');};
  for(const n of model.nodes) if(n.type!=='SOURCE')evidence(n);
  for(const r of model.relations) {
    assert(identifier(r.uid)&&!ids.has(r.uid),'Duplicate relation');ids.add(r.uid);evidence(r);
    const c=contract.relations[r.type];assert(c,'Unknown predicate');
    assert.equal(nodes.get(r.from_uid)?.type,c.domain,'Domain mismatch');assert.equal(nodes.get(r.to_uid)?.type,c.range,'Range mismatch');
    assert.equal(r.authority,'LOCAL_OBSERVATION');
    const pair=JSON.stringify([r.type,r.from_uid,r.to_uid]);assert(!pairs.has(pair),'Duplicate edge');pairs.add(pair);
    if(r.type==='REPLIES_TO') {
      const a=nodes.get(r.from_uid).data,b=nodes.get(r.to_uid).data;
      assert.equal(a.direction,'RESPONSE');assert.equal(b.direction,'REQUEST');assert.equal(a.task_id,b.task_id);assert.equal(a.context_id,b.context_id);
    }
  }
  for(const [type,c] of Object.entries(contract.relations)) {
    assert(['1','0..1'].includes(c.outgoing));assert(typeof c.meaning==='string' && c.meaning);
    for(const n of model.nodes.filter(n=>n.type===c.domain)) {
      const count=model.relations.filter(r=>r.type===type&&r.from_uid===n.uid).length;
      assert(c.outgoing==='1'?count===1:count<=1,'Cardinality '+type+' '+n.uid);
    }
  }
  for(const s of model.nodes.filter(n=>n.type==='SOURCE'&&n.data.path.startsWith('run:'))) {
    const run=JSON.parse(Buffer.from(s.data.content_base64,'base64'));
    assert.equal(run.state,'COMPLETE');assert.equal(run.effect_scope,'READ_ONLY');
    for(const field of ['observation','review']) {
      const rec=run.result[field],id='omca:result:'+rec.request.request_id;
      assert.deepEqual(nodes.get(id)?.data.payload,rec.result,'Result/source mismatch');
      assert.equal(nodes.get(id)?.data.receipt_sha256,rec.sha256);
      assert.equal(rec.request.run_id,run.input.run_id);
    }
    assert.equal(run.result.review.result.based_on,run.result.observation.sha256,'Review/source mismatch');
  }
  return nodes;
}

export async function compile(model,native) {
  validate(model);
  const {domain,journal,content,projection,schema:api}=native,contract=model.contract;
  const common={revisionPolicy:'SINGLETON',allowedOwners:[contract.owner]};
  const evidence={referenceType:'omca:ref:evidence',roles:[{role:'omca:role:source',targetKinds:['omca:kind:SOURCE'],minimum:0,maximum:3}]};
  const schema={_tag:'HSWMCanonicalSchemaV2',contractVersion:api.HSWM_CANONICAL_SCHEMA_V2_CONTRACT_VERSION,
    schemaVersion:contract.schemaVersion,scientificStatus:'UNJUDGED',
    bootstrapTrustStatement:'Local operational evidence. Admission is not user ratification, resource authority, model correctness or live HSWM publication.',
    owners:[{address:contract.owner,obligation:'Preserve source bytes, application agents, requests, observations and interpretations separately.'}],
    kinds:[...contract.types.map(t=>({kind:'omca:kind:'+t,form:'ENTITY',...common,minimumArity:0,referenceContracts:t==='SOURCE'?[]:[evidence]})),
      ...Object.entries(contract.relations).map(([t,c])=>({kind:'omca:kind:'+t,form:'RELATION',...common,minimumArity:2,
        referenceContracts:[evidence,{referenceType:'omca:ref:member',roles:[['from',c.domain],['to',c.range]].map(([role,type])=>({role:'omca:role:'+role,targetKinds:['omca:kind:'+type],minimum:1,maximum:1}))}]}))]};
  unwrap(domain.validateHSWMCanonicalSchemaV2(schema));
  const hash=sha(bytes(model)),lineage='i:'+Buffer.from(hash,'hex').toString('base64url');
  const key=uid=>({schemaVersion:schema.schemaVersion,lineageId:lineage,atomUid:uid,revisionId:0});
  const atoms=[...model.nodes,...model.relations].map(n=>({_tag:'CanonicalAtomV2',contractVersion:api.HSWM_CANONICAL_ATOM_V2_CONTRACT_VERSION,
    key:key(n.uid),kind:'omca:kind:'+n.type,responsibilityOwner:contract.owner,
    content:unwrap(content.makeCanonicalAtomV2ContentDescriptor('application/json',bytes(n))),
    provenance:{mode:n.type==='SOURCE'?'BOOTSTRAP':'DERIVATION',evidenceSha256:n.type==='SOURCE'?n.data.sha256:sha(bytes(n)),sourceRef:n.type==='SOURCE'?null:key(n.sources[0])},
    lifecycle:'ADMITTED',references:[...(n.sources??[]).slice(1).map(s=>({referenceType:'omca:ref:evidence',role:'omca:role:source',target:key(s)})),
      ...(n.from_uid?[{referenceType:'omca:ref:member',role:'omca:role:from',target:key(n.from_uid)},{referenceType:'omca:ref:member',role:'omca:role:to',target:key(n.to_uid)}]:[])]})).sort((a,b)=>domain.compareCanonicalAtomV2Keys(a.key,b.key));
  const genesis=unwrap(journal.makeCanonicalAtomV2StateJournalGenesis('j:'+lineage,schema));
  const prior=unwrap(journal.applyCanonicalAtomV2StateJournalGenesis(schema,genesis));
  let baseline={state:prior,descriptor:unwrap(journal.describeCanonicalAtomV2StateJournalRecord(genesis)),journalLineageId:genesis.journalLineageId,schema:genesis.schema};
  const entityIds=new Set(model.nodes.map(n=>n.uid)),commits=[];
  let result;
  // Native transitions admit at most 64 writes. Admit entities (and their sources)
  // before relations, with the prior entities in the relation transition's read set.
  for(const writes of [atoms.filter(a=>entityIds.has(a.key.atomUid)),atoms.filter(a=>!entityIds.has(a.key.atomUid))]) {
    if(!writes.length)continue;
    const command={_tag:'CommitCanonicalAtomsV2',contractVersion:api.HSWM_CANONICAL_TRANSITION_V2_CONTRACT_VERSION,
      transitionId:'omca:import:'+hash+':'+commits.length,expectedStateRevision:baseline.state.revision,
      schemaVersion:schema.schemaVersion,actorClaim:'actor:omc-gateway',authorizationRef:'omca:local-evidence',
      scope:'omca:local-content',decidedAt:model.recordedAt,traceRef:null,
      readSet:baseline.state.atoms.map(a=>a.key),writes,provenanceSha256:hash};
    result=commitAtoms(native,schema,baseline,command);baseline=result.baseline;
    commits.push({record:result.tail,envelopes:result.envelopes.map(b=>Buffer.from(b).toString('base64url'))});
  }
  const projected=unwrap(projection.compileCanonicalAtomV2RdfProjection(schema,result.source));
  unwrap(projection.verifyCanonicalAtomV2RdfProjection(schema,result.source,projected));
  return {...result,native,model,schema,genesis,commits,projected};
}

export function dataset(c) {
  const {Store,Parser,DataFactory:{namedNode,literal,quad}}=c.native;
  const store=new Store(new Parser({format:'N-Quads'}).parse(Buffer.from(c.projected.nquads).toString()));
  const iri=id=>namedNode('urn:'+id);
  const add=(s,p,o)=>store.addQuad(quad(s,namedNode(p),o));
  for(const n of c.model.nodes) {
    const s=iri(n.uid);add(s,RDF+'type',namedNode(V+n.type));add(s,V+'uid',literal(n.uid));add(s,V+'authority',literal(n.authority));
    add(s,RDF+'type',namedNode(PROV+(n.type==='AGENT'?'Agent':['RUN','INVOCATION'].includes(n.type)?'Activity':'Entity')));
    for(const [k,v] of Object.entries(n.data)) if(typeof v==='string'&&k!=='content_base64')add(s,V+k,literal(v));
    for(const src of n.sources)add(s,PROV+'wasDerivedFrom',iri(src));
  }
  for(const r of c.model.relations) {
    add(iri(r.from_uid),V+r.type,iri(r.to_uid));
    if(r.type==='PRODUCED')add(iri(r.to_uid),PROV+'wasGeneratedBy',iri(r.from_uid));
    if(r.type==='PERFORMED_BY')add(iri(r.from_uid),PROV+'wasAssociatedWith',iri(r.to_uid));
  }
  return new Store([...store].map(q=>quad(q.subject,q.predicate,q.object)));
}

const QUERIES={
  tools:'SELECT ?uid WHERE { ?s a r:TOOL; r:uid ?uid } ORDER BY ?uid',
  acquisition:'SELECT ?tool ?status WHERE { ?o a r:OBSERVATION; r:acquisition ?status; r:OBSERVES_TOOL ?t . ?t r:uid ?tool } ORDER BY ?tool',
  messages:'SELECT ?message ?sender ?recipient WHERE { ?m a r:MESSAGE; r:uid ?message; r:SENT_BY/r:uid ?sender; r:SENT_TO/r:uid ?recipient } ORDER BY ?message',
  invocations:'SELECT ?invocation ?agent ?tool WHERE { ?i a r:INVOCATION; r:uid ?invocation; r:PERFORMED_BY/r:uid ?agent; r:USES_TOOL/r:uid ?tool } ORDER BY ?invocation',
  provenance:'SELECT ?review ?observation WHERE { ?r r:BASED_ON ?o; r:uid ?review . ?o r:uid ?observation } ORDER BY ?review',
};
export async function query(c,id,store=dataset(c)) {
  assert(QUERIES[id],'Unknown question');const text=`PREFIX r: <${V}> ${QUERIES[id]}`;
  assert.equal(unwrap(c.native.standards.validateKgQuery(text)),'SELECT');
  const stream=await new c.native.QueryEngine().queryBindings(text,{sources:[store],fetch:()=>Promise.reject(new Error('Remote queries forbidden'))});
  const rows=[];for await(const b of stream){assert(rows.length<256);rows.push(Object.fromEntries([...b].map(([k,v])=>[k.value,v.value])));}return rows;
}
export async function check(c,shapeText) {
  const store=dataset(c),n=c.native;
  const shapes=new n.Store(new n.Parser().parse(shapeText));
  const result=await new n.SHACLValidator(shapes,{importGraph:()=>Promise.reject(new Error('Remote shapes forbidden'))}).validate(store);
  assert(result.conforms,'SHACL failed: '+JSON.stringify(result.results.map(r=>r.message.map(m=>m.value))));
  const nodes=c.model.nodes,rels=c.model.relations;
  const target=(id,type)=>rels.find(r=>r.from_uid===id&&r.type===type)?.to_uid;
  const sort=(rows,key)=>rows.sort((a,b)=>a[key]<b[key]?-1:a[key]>b[key]?1:0);
  const expected={tools:sort(nodes.filter(n=>n.type==='TOOL').map(n=>({uid:n.uid})),'uid'),
    acquisition:sort(nodes.filter(n=>n.type==='OBSERVATION').map(n=>({tool:target(n.uid,'OBSERVES_TOOL'),status:n.data.acquisition})),'tool'),
    messages:sort(nodes.filter(n=>n.type==='MESSAGE').map(n=>({message:n.uid,sender:target(n.uid,'SENT_BY'),recipient:target(n.uid,'SENT_TO')})),'message'),
    invocations:sort(nodes.filter(n=>n.type==='INVOCATION').map(n=>({invocation:n.uid,agent:target(n.uid,'PERFORMED_BY'),tool:target(n.uid,'USES_TOOL')})),'invocation'),
    provenance:sort(rels.filter(r=>r.type==='BASED_ON').map(r=>({review:r.from_uid,observation:r.to_uid})),'review')};
  for(const id of Object.keys(QUERIES))assert.deepEqual(await query(c,id,store),expected[id],'Competency answer differs: '+id);
  return {status:'PASS',scope:c.model.scope,nodes:nodes.length,relations:rels.length,atoms:c.state.atoms.length,
    sourceBytes:'MATCH',nativeSchema:'PASS',nativeCommits:c.commits.length,journalReplay:'PASS',shacl:'PASS',questions:Object.keys(QUERIES),
    nativeRdfBytes:c.projected.nquads.length,writeBack:c.projected.manifest.writeBack,liveHswmPublished:false};
}

export async function save(c,output,shapeText) {
  await mkdir(output);
  const files={'content.json':bytes(c.model),'schema.json':bytes(c.schema),'state.json':bytes(c.state),
    'genesis.json':unwrap(c.native.journal.canonicalAtomV2StateJournalRecordBytes(c.genesis)),
    'commits.json':bytes(c.commits),
    'native.nq':c.projected.nquads,'native-projection.json':bytes(c.projected.manifest),'shapes.ttl':Buffer.from(shapeText)};
  const graph={schema:'property-graph/v2',nodes:c.model.nodes.map(n=>({uid:n.uid,labels:[n.type],properties:{label:n.label,authority:n.authority,sources:n.sources,...Object.fromEntries(Object.entries(n.data).filter(([k])=>!['content_base64','payload'].includes(k)))}})),
    relations:c.model.relations.map(r=>({uid:r.uid,type:r.type,from_uid:r.from_uid,to_uid:r.to_uid,properties:{authority:r.authority,sources:r.sources}}))};
  files['graph.usl.json']=bytes(graph);
  for(const [name,raw]of Object.entries(files))await writeFile(join(output,name),raw,{flag:'wx'});
  await writeFile(join(output,'manifest.json'),bytes(Object.fromEntries(Object.entries(files).map(([name,raw])=>[name,sha(raw)]))),{flag:'wx'});
}
export async function replay(output,native) {
  const get=async name=>JSON.parse(await readFile(join(output,name)));
  for(const [name,hash]of Object.entries(await get('manifest.json'))){assert(/^[a-z.-]+$/.test(name));assert.equal(sha(await readFile(join(output,name))),hash,'Bundle changed: '+name);}
  const schema=await get('schema.json'),genesis=await get('genesis.json');
  const state=unwrap(native.journal.applyCanonicalAtomV2StateJournalGenesis(schema,genesis));
  let baseline={state,descriptor:unwrap(native.journal.describeCanonicalAtomV2StateJournalRecord(genesis)),journalLineageId:genesis.journalLineageId,schema:genesis.schema};
  const commits=await get('commits.json');assert(commits.length>=1&&commits.length<=2);
  for(const entry of commits) {
    const r=unwrap(native.journal.applyCanonicalAtomV2StateJournalCommit(schema,baseline,entry.record,entry.envelopes.map(x=>Buffer.from(x,'base64url'))));
    baseline={...baseline,state:r.state,descriptor:r.descriptor};
  }
  assert.deepEqual(baseline.state,await get('state.json'));
  const c=await compile(await get('content.json'),native);assert.deepEqual(c.schema,schema);assert.deepEqual(c.state,baseline.state);
  assert.equal(sha(c.projected.nquads),sha(await readFile(join(output,'native.nq'))));
  return {...await check(c,await readFile(join(output,'shapes.ttl'),'utf8')),persistedReplay:'PASS'};
}

export async function main(argv=process.argv.slice(2)) {
  const {positionals,values}=parseArgs({args:argv,allowPositionals:true,options:{run:{type:'string'},config:{type:'string'},model:{type:'string'},'output-dir':{type:'string'},'hswm-checkout':{type:'string'},help:{type:'boolean'}}});
  if(values.help){console.log('omc agents graph check | query tools|acquisition|messages|invocations|provenance | export --output-dir NEW_DIR | replay --output-dir DIR [--run ID] [--config PATH] [--model SNAPSHOT] [--hswm-checkout PATH]');return;}
  const [action,id,...extra]=positionals;assert(!extra.length&&['check','query','export','replay'].includes(action),'Use --help');
  assert(action==='query'?id&&QUERIES[id]:id===undefined);assert(['export','replay'].includes(action)===!!values['output-dir']);
  const native=await loadNative(values['hswm-checkout']);
  if(action==='replay'){assert(!values.run&&!values.model);console.log(JSON.stringify(await replay(resolve(values['output-dir']),native),null,2));return;}
  let model;
  if(values.model)model=JSON.parse(await readFile(values.model));
  else {const args=['-m','scripts.agent_graph',...(values.run?['--run',values.run]:[]),...(values.config?['--config',values.config]:[])];model=JSON.parse((await promisify(execFile)('python3',args,{cwd:ROOT,timeout:30000,maxBuffer:1048576})).stdout);}
  const c=await compile(model,native),shapeText=await readFile(join(ROOT,'graph/agent-runtime.shacl.ttl'),'utf8');
  const result=await check(c,shapeText);
  if(action==='query'){console.log(JSON.stringify(await query(c,id),null,2));return;}
  if(action==='export'){await save(c,resolve(values['output-dir']),shapeText);result.exported=resolve(values['output-dir']);}
  console.log(JSON.stringify(result,null,2));
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url))main().catch(e=>{console.error(JSON.stringify({status:'REJECTED',reason:e.message}));process.exitCode=1;});
