#!/usr/bin/env node
/** Bind the follow-up interpretation fields to measured values before native admission. */
import assert from 'node:assert/strict';
import { readFile, realpath } from 'node:fs/promises';
import { resolve, relative, isAbsolute } from 'node:path';
import { parseArgs } from 'node:util';
import { ROOT, loadModel, loadNative, compile, check, exportBundle, replay } from './agent_cloud_research.mjs';
import { sha } from './continuous_tool_graph.mjs';

export async function validateMeasurements(model, root=ROOT) {
  const source=model.nodes.find(n=>n.uid==='omcr:p2pm:s:measurement');
  const raw=await readFile(resolve(root,source.path));
  assert.equal(sha(raw),source.sha256);
  const data=JSON.parse(raw);
  assert.equal(data.schema,'omc-p2p-hswm-measurement/1');
  // A later implementation update must not change the original model used to
  // derive the recorded answers. An explicit, byte-pinned snapshot preserves it.
  const snapshots=(source.files??[]).filter(f=>f.originalPath===data.sourceModel.path);
  assert(snapshots.length<=1,'Ambiguous original model snapshot');
  const snapshot=snapshots[0];
  if(snapshot) assert.equal(snapshot.sha256,data.sourceModel.sha256,'Original model snapshot pin differs');
  const selected=snapshot?.path??data.sourceModel.path;
  assert(!isAbsolute(selected),'Original model must stay inside owner');
  const actualRoot=await realpath(root), path=await realpath(resolve(actualRoot,selected));
  const inside=relative(actualRoot,path);
  assert(inside!=='..'&&!inside.startsWith('../')&&!isAbsolute(inside),'Original model escapes owner');
  const original=await readFile(path);
  if(snapshot) assert.equal(original.length,snapshot.bytes,'Original model snapshot size differs');
  assert.equal(sha(original),data.sourceModel.sha256,'Original model bytes differ');
  const old=JSON.parse(original);
  assert.equal(data.llm.episodes.length,32);
  const seen=new Set();
  for(const e of data.llm.episodes){
    assert(!seen.has(e.uid));seen.add(e.uid);
    const node=old.nodes.find(n=>n.uid===e.subjectUid);assert(node);
    const gold=JSON.stringify([node.type,node.status,node.authority,node.observedOutcome??null]);
    assert.equal(e.expected,gold);assert.equal(e.success,e.actual===gold);
  }
  for(const arm of data.llm.arms){
    const episodes=data.llm.episodes.filter(e=>e.action===arm.action);
    assert.equal(arm.n,episodes.length);
    assert.equal(arm.correct,episodes.filter(e=>e.success).length);
    assert.equal(arm.meanTokens,episodes.reduce((a,e)=>a+e.tokens,0)/episodes.length);
  }
  assert.equal(data.learning.evaluation.status,'MORE_EVIDENCE_OR_REJECT');
  assert.equal(data.learning.replay.replays.length,0);
  for(const node of model.nodes.filter(n=>n.metricPath)){
    let value=data;for(const part of node.metricPath.split('.'))value=value[part];
    assert.notEqual(value,undefined);assert.equal(node.measurementValue,JSON.stringify(value),'Metric interpretation differs from observation');
  }
  return data;
}

if(process.argv[1]===new URL(import.meta.url).pathname){
 const {values}=parseArgs({options:{model:{type:'string',default:'graph/p2p-hswm-measurement.json'},'output-dir':{type:'string'}}});
 const model=await loadModel(ROOT,values.model);await validateMeasurements(model);
 const native=await loadNative(),c=await compile(model,native);const result=await check(c);
 if(values['output-dir']){
   await exportBundle(c,resolve(values['output-dir']));
   result.persistedReplay=(await replay(resolve(values['output-dir']),native)).persistedReplay;
 }
 console.log(JSON.stringify(result));
}
