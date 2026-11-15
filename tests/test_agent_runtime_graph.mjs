import test from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtemp,readFile,writeFile,rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { validate,compile,check,query,save,replay } from '../scripts/agent_runtime_graph.mjs';
import { loadNative,ROOT } from '../scripts/continuous_tool_graph.mjs';

const model=JSON.parse(execFileSync('python3',['-m','scripts.agent_graph'],{cwd:ROOT,maxBuffer:1048576}));
test('catalog keeps tool identity separate from time-scoped acquisition',()=>{
  validate(model);
  assert(model.nodes.some(n=>n.uid==='omca:tool:haproxy'&&n.type==='TOOL'&&!('acquisition' in n.data)));
  assert(model.nodes.some(n=>n.uid==='omca:acquisition:haproxy'&&n.type==='OBSERVATION'&&n.data.observed_at));
});
for(const [name,change] of [
  ['duplicate UID',m=>m.nodes.push(structuredClone(m.nodes[0]))],
  ['unknown predicate',m=>m.relations[0].type='GRANTS_AUTHORITY'],
  ['wrong range',m=>m.relations[0].to_uid='omca:agent:reviewer'],
  ['missing cardinality',m=>m.relations.pop()],
  ['source mutation',m=>m.nodes.find(n=>n.type==='SOURCE').data.sha256='0'.repeat(64)],
  ['authority escalation',m=>m.nodes.find(n=>n.type==='TOOL').authority='USER_PRIMARY'],
  ['dangling evidence',m=>m.nodes.find(n=>n.type==='TOOL').sources=['omca:missing']],
])test('rejects '+name,()=>{const m=structuredClone(model);change(m);assert.throws(()=>validate(m));});

test('actual HSWM admission, RDF/SHACL, semantic queries and independent replay',async()=>{
  const native=await loadNative(),c=await compile(model,native);
  const shape=await readFile(join(ROOT,'graph/agent-runtime.shacl.ttl'),'utf8');
  const result=await check(c,shape);assert.equal(result.shacl,'PASS');assert.equal(result.writeBack,'FORBIDDEN');
  assert((await query(c,'tools')).some(r=>r.uid==='omca:tool:a2a'));
  assert((await query(c,'acquisition')).some(r=>r.tool==='omca:tool:haproxy'));
  const tmp=await mkdtemp(join(tmpdir(),'omc-agent-graph-')),out=join(tmp,'bundle');
  try {
    await save(c,out,shape);
    assert.equal((await replay(out,native)).persistedReplay,'PASS');
    await writeFile(join(out,'graph.usl.json'),'{}');
    await assert.rejects(replay(out,native),/Bundle changed/);
  } finally { await rm(tmp,{recursive:true,force:true}); }
});
