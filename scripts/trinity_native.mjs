/** Evaluate OMC's closed Boolean resource program using the pinned HSWM implementation. */
import {createHash} from 'node:crypto';
import {readFile} from 'node:fs/promises';
import {resolve} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';

const root = fileURLToPath(new URL('../', import.meta.url));
const checkout = process.env.OMC_HSWM_CHECKOUT || resolve(root, '../HSWM');
const native = resolve(checkout, 'src/hswm/effect-runtime/src/boolean-rule-domain.ts');
const sha = bytes => createHash('sha256').update(bytes).digest('hex');
const graph = JSON.parse(await readFile(resolve(root, 'graph/omc-trinity.jsonld'), 'utf8'));
const contract = graph['@graph'].find(n => n.id === 'omc:program:resource-verdicts');
const raw = await readFile(resolve(root, 'programs/resource-verdicts.json'), 'utf8');
if (sha(raw) !== contract.sha256 || sha(await readFile(native)) !== contract.nativeSourceSha256)
  throw Error('OMC program or HSWM evaluator differs from its registered revision');
const {parseStoredRule, truthTable} = await import(pathToFileURL(native));
const inputs = JSON.parse(await new Promise((done, fail) => {
  let text = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', chunk => { text += chunk; if (text.length > 4096) process.stdin.destroy(Error('Input limit')); });
  process.stdin.on('error', fail).on('end', () => done(text));
}));
function value(either) {
  if (either._tag !== 'Right') throw Error(either.left.detail);
  return either.right;
}
const tables = {};
for (const {controller} of JSON.parse(raw).rules) {
  const [domain] = controller.split('.');
  const variables = inputs[domain];
  if (!Array.isArray(variables) || variables.length > 8) throw Error('Invalid input vector');
  tables[controller] = value(truthTable(value(parseStoredRule(raw, controller)), variables));
}
console.log(JSON.stringify({program_sha256:sha(raw), native_source_sha256:contract.nativeSourceSha256, tables}));
