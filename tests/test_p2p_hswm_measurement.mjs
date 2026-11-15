import assert from 'node:assert/strict';
import {test} from 'node:test';
import {loadModel,ROOT,loadNative,compile,check} from '../scripts/agent_cloud_research.mjs';
import {validateMeasurements} from '../scripts/p2p_hswm_measure_check.mjs';

test('follow-up metrics bind original answers, outcomes and exact native query results',async()=>{
 const model=await loadModel(ROOT,'graph/p2p-hswm-measurement.json');
 const data=await validateMeasurements(model);
 assert.equal(data.llm.episodes.length,32);
 assert.equal((await check(await compile(model,await loadNative()))).status,'PASS');
});
test('a changed reported measurement cannot reuse the observation source',async()=>{
 const model=await loadModel(ROOT,'graph/p2p-hswm-measurement.json');
 model.nodes.find(n=>n.metricPath).measurementValue='"invented improvement"';
 await assert.rejects(validateMeasurements(model),/differs from observation/);
});
test('current implementation keeps original measurement model and prior source pins',async()=>{
 const model=await loadModel(ROOT,'graph/p2p-hswm-measurement.json');
 const data=await validateMeasurements(model);
 const source=model.nodes.find(n=>n.uid==='omcr:p2pm:s:measurement');
 const snapshot=source.files.find(f=>f.originalPath===data.sourceModel.path);
 assert.equal(snapshot.sha256,data.sourceModel.sha256);
 assert.notEqual(snapshot.path,data.sourceModel.path);
 const current=await loadModel(ROOT,'graph/p2p-hswm-research.json');
 const pin=current.nodes.find(n=>n.uid==='omcr:p2ph:s:implementation').files.find(f=>f.path.endsWith('/main.rs'));
 assert.equal(pin.previousPin.sha256,'076de26b9b6c138feca7e481cfdb4eb4579a18538729caa857ac4a337e8a282d');
 assert.notEqual(pin.sha256,pin.previousPin.sha256);
 assert.equal(model.nodes.find(n=>n.uid==='omcr:p2pm:s:implementation').files.find(f=>f.path.endsWith('llm_worker.py')).previousPin.sha256,
  '641c34d868a6e868e0ebb81a80ee9567cd8d327d5418881fd6920c85cf7d536f');
});
test('changed, ambiguous or escaping historical model references are rejected',async()=>{
 for(const mutate of [
  f=>{f[0].sha256='0'.repeat(64);},
  f=>{f[0].bytes++;},
  f=>{f[0].path='graph/p2p-hswm-research.json';},
  f=>{f[0].path=ROOT+'/graph/p2p-hswm-research.json';},
  f=>{f.push(structuredClone(f[0]));},
 ]){
  const model=await loadModel(ROOT,'graph/p2p-hswm-measurement.json');
  mutate(model.nodes.find(n=>n.uid==='omcr:p2pm:s:measurement').files);
  await assert.rejects(validateMeasurements(model));
 }
});
