#!/usr/bin/env node
/** Source-backed architecture and adoption reasoning. Read/query/export only. */
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFile,lstat,mkdir,writeFile} from 'node:fs/promises';
import {dirname,resolve,join,isAbsolute,relative} from 'node:path';
import {fileURLToPath} from 'node:url';
import {parseArgs} from 'node:util';
import {loadRdf} from './rdf_runtime.mjs';

export const ROOT=resolve(dirname(fileURLToPath(import.meta.url)),'..');
export const GRAPH='graph/hswm-architecture.jsonld';
export const SHAPES='graph/hswm-architecture.shacl.ttl';
export const NS='omc:architecture:';
export const V='urn:omc:architecture:vocab:';
export const sha=v=>createHash('sha256').update(v).digest('hex');
const list=v=>v===undefined?[]:Array.isArray(v)?v:[v];
const pathOK=p=>typeof p==='string'&&p.length>0&&p.length<=512&&!isAbsolute(p)&&!p.split(/[\\/]/).some(x=>['..','.',''].includes(x))&&!p.includes('\\');
export const CONTEXT={
 '@version':1.1,'@vocab':V,ag:V,rdfs:'http://www.w3.org/2000/01/rdf-schema#',prov:'http://www.w3.org/ns/prov#',xsd:'http://www.w3.org/2001/XMLSchema#',
 id:'@id',type:'@type',label:'rdfs:label',
 derivedFrom:{'@id':'prov:wasDerivedFrom','@type':'@id'},attributedTo:{'@id':'prov:wasAttributedTo','@type':'@id'},
 storedBy:{'@type':'@id'},quotedFrom:{'@type':'@id'},projectionOf:{'@type':'@id'},
 basedOn:{'@type':'@id'},needs:{'@type':'@id'},evaluatedBy:{'@type':'@id'},realizedBy:{'@type':'@id'},
 component:{'@type':'@id'},capability:{'@type':'@id'},owner:{'@type':'@id'},
 from:{'@type':'@id'},to:{'@type':'@id'},guard:{'@type':'@id'},targets:{'@type':'@id'},
 system:{'@type':'@id'},atLevel:{'@type':'@id'},appliesTo:{'@type':'@id'},
 interfacesWith:{'@type':'@id'},informs:{'@type':'@id'},
 bytes:{'@type':'xsd:integer'},recordedAt:{'@type':'xsd:dateTime'},expectedRows:{'@type':'@json'}
};
const COMMON=['id','type','label','authority','status','derivedFrom','attributedTo'];
const FIELDS={
 Architecture:['version','scope','executionAuthorized','runtimeIntegrated','effectValidated','liveKgPublished','recordedAt'],
 Agent:['role'],Owner:['ownerKey','repository'],
 SourceArtifact:['artifactKind','storedBy','path','sha256','bytes','ownerWorkId','ownerArtifactKind','ownerCommit'],
 Statement:['quote','quotedFrom','recordedAt'],
 ExistingClaim:['projectionOf','originalType','qualification'],
 Motivation:['audience','benefit','condition','alternative','basedOn','needs','evaluatedBy'],
 Component:['externalUid','selection'],Capability:['integrationState','effectState','realizedBy','evaluatedBy'],
 RoleBinding:['component','capability','owner','role','rationale','basedOn'],
 Interaction:['from','to','guard','rationale','basedOn'],
 Invariant:['rule','negativeCase'],
 Evaluation:['baseline','metric','criterion','falsifier'],
 Gap:['targets','detail','nextAction','evaluatedBy'],
 DesignDecision:['component','decision','rationale','basedOn'],
 SystemScope:['component','model','scope','integrationState','basedOn'],
 OperatingLevel:['system','levelKind','scope','basedOn'],
 ParticipationDomain:['system','domainKind','permissionState','condition','guard','basedOn'],
 OperatingContract:['atLevel','component','interfacesWith','appliesTo','needs','guard','evaluatedBy','rationale','basedOn'],
 ResearchReference:['paperId','uri','pageRange','sha256','informs','rationale','basedOn'],
 ReportedObservation:['excerpt','scope','informs','basedOn'],
 CompetencyQuestion:['sparql','expectedRows']
};
const TYPES=Object.keys(FIELDS);
const REF_TYPES={
 derivedFrom:['SourceArtifact'],attributedTo:['Agent'],storedBy:['Owner'],quotedFrom:['SourceArtifact'],projectionOf:['SourceArtifact'],
 basedOn:['SourceArtifact','Statement','ExistingClaim'],needs:['Capability'],evaluatedBy:['Evaluation'],realizedBy:['SourceArtifact'],
 component:['Component'],capability:['Capability'],owner:['Owner'],from:['Capability'],to:['Capability'],guard:['Invariant'],targets:['Capability'],
 system:['SystemScope'],atLevel:['OperatingLevel'],appliesTo:['ParticipationDomain'],
 interfacesWith:['Component'],informs:['OperatingContract']
};
const ONE=new Set(['storedBy','quotedFrom','projectionOf','component','capability','owner','from','to','system','atLevel']);
const AI_TYPES=new Set(TYPES.filter(t=>!['SourceArtifact','Statement'].includes(t)));
const LEVEL_KINDS=['HOST','PEER','CLUSTER','MESH'];
const DOMAIN_PERMISSIONS={DW_PRIVATE:'EXPLICIT_SCOPED_DECISION',METAHUMO_COMPANY:'OWNER_POLICY_REQUIRED',METAHUMO_PUBLIC:'USER_DECISION_OPEN'};
const nonempty=value=>typeof value==='string'&&value.trim().length>0;

function validateOsModel(nodes){
 const scopes=[...nodes.values()].filter(n=>n.type==='SystemScope');
 assert.equal(scopes.length,1,'Exactly one OS definition');
 const [scope]=scopes;
 const [assertion]=list(scope.basedOn);
 assert(nodes.get(scope.component)?.externalUid==='github:repo:1403344489'&&scope.model==='MULTI_CLUSTER_P2P_OS'&&
  scope.status==='USER_DEFINED_SCOPE'&&nonempty(scope.scope)&&scope.integrationState==='NOT_VERIFIED'&&
  list(scope.basedOn).length===1&&nodes.get(assertion)?.type==='Statement'&&nodes.get(assertion)?.authority==='USER_PRIMARY',
 'OS definition requires the OMC identity and its primary statement');
 const scoped=(type,key)=>[...nodes.values()].filter(n=>n.type===type).map(n=>{
  assert(n.system===scope.id&&n.status==='PROPOSED'&&list(n.basedOn).length,'OS scope reference required');
  return n[key];
 }).sort();
 assert.deepEqual(scoped('OperatingLevel','levelKind'),[...LEVEL_KINDS].sort(),'Operating levels must be complete and distinct');
 assert.deepEqual(scoped('ParticipationDomain','domainKind'),Object.keys(DOMAIN_PERMISSIONS).sort(),'Participation domains must be complete and distinct');
 for(const n of nodes.values()){
  if(n.type==='OperatingLevel')assert(nonempty(n.scope),'Operating level scope required');
  if(n.type==='ParticipationDomain')assert(n.permissionState===DOMAIN_PERMISSIONS[n.domainKind]&&nonempty(n.condition)&&list(n.guard).length,
   'Participation boundary is not an access grant');
  if(n.type==='OperatingContract')assert(n.status==='PROPOSED'&&n.atLevel&&n.component&&nonempty(n.rationale)&&
   ['appliesTo','needs','guard','evaluatedBy','basedOn'].every(p=>list(n[p]).length),'Incomplete OS contract');
  if(['ResearchReference','ReportedObservation'].includes(n.type)){
   const [source]=list(n.basedOn);
   assert(n.status==='SOURCE_REPORTED'&&list(n.basedOn).length===1&&nodes.get(source)?.artifactKind==='RESEARCH'&&
    list(n.informs).length,'OS evidence must reference a pinned research artifact and a contract');
  }
  if(n.type==='ResearchReference')assert(/^P\d{2}$/.test(n.paperId)&&/^https:\/\/[^\s()]+#page=[1-9]\d*$/.test(n.uri)&&
   /^[a-f0-9]{64}$/.test(n.sha256)&&nonempty(n.pageRange)&&nonempty(n.rationale),'Invalid paper reference');
  if(n.type==='ReportedObservation')assert(nonempty(n.excerpt)&&nonempty(n.scope),'Observation requires excerpt and scope');
 }
}
export function validateModel(m){
 assert.deepEqual(Object.keys(m).sort(),['@context','@graph'],'Unknown envelope');
 assert.deepEqual(m['@context'],CONTEXT,'Only the inline owner context is accepted');
 assert(Array.isArray(m['@graph'])&&m['@graph'].length>0&&m['@graph'].length<=200,'Graph size bound');
 const nodes=new Map();
 for(const n of m['@graph']){
  assert(typeof n.id==='string'&&/^[a-z][a-z0-9+.-]*:[^\s]+$/i.test(n.id)&&!nodes.has(n.id),'Duplicate or invalid ID');
  assert(TYPES.includes(n.type),'Unknown node type');
  assert(Object.keys(n).every(k=>COMMON.includes(k)||FIELDS[n.type].includes(k)),'Unknown node property');
  assert(typeof n.label==='string'&&n.label.trim(),'Missing label');
  assert(['USER_PRIMARY','SOURCE_DOCUMENT','SECONDARY_AI'].includes(n.authority),'Unknown authority');
  if(AI_TYPES.has(n.type))assert(n.authority==='SECONDARY_AI','AI interpretation cannot become user canon');
  nodes.set(n.id,n);
 }
 const designs=[...nodes.values()].filter(n=>n.type==='Architecture');
 assert(designs.length===1,'Exactly one architecture');
 const design=designs[0];assert(design.scope==='OWNER_LOCAL_DESIGN'&&['executionAuthorized','runtimeIntegrated','effectValidated','liveKgPublished'].every(k=>design[k]===false),'Graph does not prove runtime, effects or permission');
 for(const n of nodes.values()){
  for(const [p,types] of Object.entries(REF_TYPES)){
   const ids=list(n[p]);assert(new Set(ids).size===ids.length,'Duplicate relation');
   if(ONE.has(p)&&n[p]!==undefined)assert(typeof n[p]==='string','Reference cardinality');
   for(const id of ids)assert(nodes.has(id)&&types.includes(nodes.get(id).type),`Dangling or mistyped ${p}: ${n.id}`);
  }
  if(n.type==='Owner')assert(['OMC','HSWM','MHC','THE_GREAT_FLOW','333'].includes(n.ownerKey),'Unknown owner');
  if(n.type==='SourceArtifact'){
   assert(pathOK(n.path)&&/^[a-f0-9]{64}$/.test(n.sha256)&&Number.isSafeInteger(n.bytes)&&n.bytes>0&&n.bytes<=4*1024*1024,'Invalid source path/pin');
   assert(['USER_MESSAGE','SOURCE_TEXT','AI_DOCUMENT','CODE','GRAPH','RESEARCH'].includes(n.artifactKind)&&n.status==='PINNED_BYTES','Invalid source kind/status');
   const expected={USER_MESSAGE:'USER_PRIMARY',SOURCE_TEXT:'SOURCE_DOCUMENT',CODE:'SOURCE_DOCUMENT',AI_DOCUMENT:'SECONDARY_AI',GRAPH:'SECONDARY_AI',RESEARCH:'SECONDARY_AI'};
   assert(n.authority===expected[n.artifactKind],'Source authority differs from content kind');
   if(n.artifactKind==='RESEARCH')assert(n.ownerWorkId&&['WHAT_IS','HOW_TO'].includes(n.ownerArtifactKind)&&/^[a-f0-9]{40}$/.test(n.ownerCommit),'Research publication pin required');
  }
  if(n.type==='Statement')assert(n.authority===nodes.get(n.quotedFrom)?.authority&&n.status==='SOURCE_ASSERTED'&&typeof n.quote==='string'&&n.quote.trim(),'Statement source authority/status');
  if(n.type==='ExistingClaim')assert(['HYPOTHESIS','PROPOSED_ANALYSIS'].includes(n.status)&&n.originalType==='Claim'&&nodes.get(n.projectionOf)?.artifactKind==='GRAPH','Prior claim state/source promoted');
  if(n.type==='Motivation')assert(n.status==='HYPOTHESIS'&&list(n.basedOn).length&&list(n.needs).length&&list(n.evaluatedBy).length,'Motivation requires evidence, capability and evaluation');
  if(n.type==='Capability'){
   assert(['EXISTING_CODE','PARTIAL_CODE','PLANNED'].includes(n.status)&&n.integrationState==='NOT_VERIFIED'&&n.effectState==='NOT_EVALUATED','Capability code is not integrated efficacy');
   assert(n.status==='PLANNED'?list(n.realizedBy).length===0:list(n.realizedBy).length>0,'Code presence requires implementation source');
   assert(list(n.evaluatedBy).length,'Capability evaluation required');
   for(const id of list(n.realizedBy))assert(nodes.get(id).artifactKind==='CODE','Implementation must reference actual code');
  }
  if(['RoleBinding','Interaction','DesignDecision'].includes(n.type))assert(n.status==='PROPOSED'&&n.rationale&&list(n.basedOn).length,'Qualified relation lacks rationale/provenance');
  if(n.type==='RoleBinding')for(const id of list(nodes.get(n.capability).realizedBy))assert(nodes.get(id).storedBy===n.owner,'Implementation owner differs from role binding');
  if(n.type==='Evaluation')assert(n.status==='NOT_EXECUTED'&&['baseline','metric','criterion','falsifier'].every(k=>typeof n[k]==='string'&&n[k].trim()),'Evaluation must retain unexecuted status and falsifiers');
  if(n.type==='Gap')assert(n.status==='OPEN'&&n.detail&&n.nextAction&&list(n.evaluatedBy).length,'Gap contract');
  if(n.type==='Invariant')assert(n.status==='REQUIRED'&&n.rule&&n.negativeCase,'Invariant counterexample required');
  if(n.type==='CompetencyQuestion'){
   assert(typeof n.sparql==='string'&&/^SELECT\b/i.test(n.sparql)&&! /\b(SERVICE|LOAD|INSERT|DELETE|CREATE|CLEAR|DROP|MOVE|COPY|ADD)\b/i.test(n.sparql),'Only bounded local SELECT');
   assert(Array.isArray(n.expectedRows)&&n.expectedRows.length&&n.expectedRows.every(r=>r.id&&Object.values(r).every(v=>typeof v==='string')),'Exact question answers required');
  }
 }
 validateOsModel(nodes);
 return nodes;
}
export async function loadModel(root=ROOT){const bytes=await readFile(join(root,GRAPH));assert(bytes.length<=1024*1024,'Model byte bound');const m=JSON.parse(bytes);validateModel(m);return m;}
export function ownerRoots(root=ROOT){return new Map([['OMC',root],['HSWM',resolve(root,'../HSWM')],['MHC',resolve(root,'../metahumocoin')],['THE_GREAT_FLOW',resolve(root,'../THE_GREAT_FLOW')],['333',resolve(root,'../333')]]);}
async function readPinned(base,n){
 assert(base&&pathOK(n.path),'Unmapped source owner/path');let cursor=base;
 for(const part of n.path.split('/')){cursor=join(cursor,part);assert(!(await lstat(cursor)).isSymbolicLink(),'Source symlink');}
 const stat=await lstat(cursor);assert(stat.isFile()&&stat.size===n.bytes,'Source size mismatch: '+n.id);
 const bytes=await readFile(cursor);assert(sha(bytes)===n.sha256,'Source digest mismatch: '+n.id);return bytes;
}
export async function verifySources(m,roots=ownerRoots()){
 const nodes=validateModel(m),raw=new Map();let size=0,ledger;
 for(const n of nodes.values())if(n.type==='SourceArtifact'){
  size+=n.bytes;assert(size<=32*1024*1024,'Source budget');const bytes=await readPinned(roots.get(nodes.get(n.storedBy).ownerKey),n);raw.set(n.id,bytes);
  if(n.artifactKind==='RESEARCH'){
   if(!ledger){const b=await readFile(join(roots.get('THE_GREAT_FLOW'),'graph/research-workflow.json'));assert(b.length<=16*1024*1024,'Research ledger byte bound');ledger=JSON.parse(b);}
   const runs=ledger.runs.filter(r=>r.id===n.ownerWorkId);assert(runs.length===1&&runs[0].state==='COMPLETE','Research publication incomplete');
   const a=runs[0].artifacts.filter(a=>a.kind===n.ownerArtifactKind);assert(a.length===1&&a[0].commit===n.ownerCommit&&a[0].source_sha256===n.sha256&&a[0].source_path===n.path&&a[0].authority===n.authority,'Research publication pin mismatch');
  }
 }
 for(const n of nodes.values()){
  if(n.type==='Statement')assert(raw.get(n.quotedFrom).toString('utf8').includes(n.quote),'Quote differs from source: '+n.id);
  if(n.type==='ExistingClaim'){
   const old=JSON.parse(raw.get(n.projectionOf));const candidates=old.nodes.filter(x=>x.uid===n.id);assert(candidates.length===1,'Prior identity missing or duplicated');const a=candidates[0];
   assert(a.label===n.label&&a.type===n.originalType&&a.authority===n.authority&&a.epistemic_state===n.status&&(a.qualification||a.text)===n.qualification,'Prior claim projection changed meaning: '+n.id);
  }
  if(n.type==='ResearchReference'){
   const source=raw.get(list(n.basedOn)[0]).toString('utf8');
   const rows=source.split('\n').filter(row=>row.startsWith('| '+n.paperId+' |'));
   const expected='| '+n.paperId+' | '+n.label+' | '+n.pageRange+' | [PDF]('+n.uri+') |';
   assert(rows.length===2&&rows.includes(expected)&&rows.some(row=>row.endsWith('| `'+n.sha256+'` |')),
    'Paper reference differs from pinned literature: '+n.id);
  }
  if(n.type==='ReportedObservation')assert(raw.get(list(n.basedOn)[0]).toString('utf8').includes(n.excerpt),
   'Reported observation differs from source: '+n.id);
 }
 return {status:'MATCH',files:raw.size,bytes:size};
}
export async function dataset(m,rdf){
 validateModel(m);rdf ||= await loadRdf();
 const nq=await rdf.jsonld.toRDF(m,{format:'application/n-quads',documentLoader:async()=>{throw Error('Remote contexts disabled');}});
 return {rdf,nq,store:new rdf.Store(new rdf.Parser({format:'N-Quads'}).parse(nq))};
}
export async function shacl(c,root=ROOT){
 const bytes=await readFile(join(root,SHAPES),'utf8');assert(bytes.length<=128*1024,'Shape size bound');
 const shapes=new c.rdf.Store(new c.rdf.Parser().parse(bytes));
 const report=await new c.rdf.SHACLValidator(shapes,{importGraph:async()=>{throw Error('Shape imports disabled');}}).validate(c.store);
 return {conforms:report.conforms,results:report.results.map(r=>({focus:r.focusNode?.value,path:r.path?.value,messages:r.message.map(x=>x.value)}))};
}
export async function query(m,id,c){
 const q=m['@graph'].find(n=>n.type==='CompetencyQuestion'&&(n.id===id||n.id===NS+'question:'+id));assert(q,'Unknown question');
 c ||= await dataset(m);const engine=new c.rdf.QueryEngine();
 const stream=await engine.queryBindings(`PREFIX ag: <${V}> PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#> PREFIX prov: <http://www.w3.org/ns/prov#> ${q.sparql}`,{sources:[c.store],fetch:async()=>{throw Error('Query network disabled');}});
 const rows=[],timer=setTimeout(()=>stream.destroy(Error('Query deadline')),5000);
 try{for await(const b of stream){assert(rows.length<256,'Query row bound');const row={};for(const [k,v] of b)row[k.value]=v.value;rows.push(row);}}finally{clearTimeout(timer);stream.destroy();}
 return {question:q.id,label:q.label,rows};
}
const normalized=rows=>rows.map(r=>JSON.stringify(Object.fromEntries(Object.entries(r).sort(([a],[b])=>a.localeCompare(b))))).sort();
export async function check(m,root=ROOT){
 const c=await dataset(m),report=await shacl(c,root);assert(report.conforms,JSON.stringify(report));const sources=await verifySources(m,ownerRoots(root));
 const questions=[];for(const q of m['@graph'].filter(n=>n.type==='CompetencyQuestion')){const result=await query(m,q.id,c);assert.deepEqual(normalized(result.rows),normalized(q.expectedRows),'Wrong competency answer: '+q.id);questions.push(result);}
 return {status:'PASS',nodes:m['@graph'].length,triples:c.store.size,shacl:report,sourceBytes:sources.status,sourceFiles:sources.files,questions,
  scope:'OWNER_LOCAL_JSONLD_RDF_SHACL_SPARQL_AND_SOURCE_PINS; NOT_RUNTIME_OR_EFFECT_PROOF',executionAuthorized:false,runtimeIntegrated:false,liveKgPublished:false};
}
export function explain(m,id){
 const nodes=validateModel(m),target=nodes.get(id)||nodes.get(NS+id)||nodes.get(NS+'reason:'+id)||nodes.get(NS+'decision:'+id);assert(target,'Unknown subject');
 const seen=new Set(),queue=[target.id];
 while(queue.length){
  const key=queue.shift();if(seen.has(key))continue;seen.add(key);const n=nodes.get(key);
  for(const p of ['basedOn','quotedFrom','projectionOf','needs','evaluatedBy','realizedBy','derivedFrom','storedBy','owner','component',
   'capability','system','atLevel','appliesTo','interfacesWith','guard','informs'])queue.push(...list(n[p]));
  if(n.type==='Capability')queue.push(...[...nodes.values()].filter(x=>x.type==='RoleBinding'&&x.capability===n.id).map(x=>x.id));
  if(n.type==='OperatingContract')queue.push(...[...nodes.values()].filter(x=>list(x.informs).includes(n.id)).map(x=>x.id));
 }
 return {subject:target,records:[...seen].sort().map(k=>nodes.get(k)),executionAuthorized:false};
}
export async function exportRdf(m,format='turtle'){
 assert(['turtle','nquads','jsonld'].includes(format),'Unknown export format');if(format==='jsonld')return JSON.stringify(m,null,2)+'\n';const c=await dataset(m);
 if(format==='nquads')return c.nq;
 return new Promise((res,rej)=>{const writer=new c.rdf.Writer({prefixes:{ag:V,prov:CONTEXT.prov,rdfs:CONTEXT.rdfs}});writer.addQuads([...c.store]);writer.end((e,t)=>e?rej(e):res(t));});
}
const HELP='cli.py architecture check|questions|query QUESTION_ID|why REASON_ID|show [NODE_ID]|export --format turtle|nquads|jsonld [--out .local/PATH]\nOffline, owner-local graph only. No runtime execution, learning, payment or KG publication. RDF libraries are reused from the installed HSWM package; OMC_RDF_RUNTIME can select that dependency package.';
async function main(){
 const {values,positionals}=parseArgs({allowPositionals:true,options:{help:{type:'boolean'},format:{type:'string',default:'turtle'},out:{type:'string'}}});
 if(values.help||!positionals.length){console.log(HELP);return;}const [cmd,arg]=positionals,m=await loadModel();let result;
 if(cmd==='check')result=await check(m);
 else if(cmd==='questions')result=m['@graph'].filter(n=>n.type==='CompetencyQuestion').map(({id,label})=>({id,label}));
 else if(cmd==='query'){await verifySources(m);result=await query(m,arg);}
 else if(cmd==='why'){await verifySources(m);result=explain(m,arg);}
 else if(cmd==='show')result=arg?m['@graph'].find(n=>n.id===arg):m;
 else if(cmd==='export'){
  await verifySources(m);const output=await exportRdf(m,values.format);
  if(!values.out){process.stdout.write(output);return;}
  const out=resolve(values.out);assert(out.startsWith(resolve(ROOT,'.local')+'/'),'Generated export must be under .local');
  let p=ROOT;for(const part of relative(ROOT,dirname(out)).split('/')){p=join(p,part);try{assert(!(await lstat(p)).isSymbolicLink(),'Export parent symlink');}catch(e){if(e.code!=='ENOENT')throw e;await mkdir(p);}}
  await writeFile(out,output,{flag:'wx'});result={path:relative(ROOT,out),bytes:Buffer.byteLength(output)};
 }else throw Error('Unknown action');assert(result!==undefined,'Unknown node');console.log(JSON.stringify(result,null,2));
}
if(process.argv[1]&&resolve(process.argv[1])===fileURLToPath(import.meta.url))main().catch(e=>{console.error(e.message);process.exitCode=1;});
