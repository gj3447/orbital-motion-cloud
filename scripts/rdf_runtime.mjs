/** Existing, pinned RDFJS dependencies only; loading these does not open an HSWM store. */
import {createRequire} from 'node:module';
import {resolve,dirname} from 'node:path';
import {fileURLToPath,pathToFileURL} from 'node:url';

export async function loadRdf(){
 const root=resolve(dirname(fileURLToPath(import.meta.url)),'..');
 const req=createRequire(process.env.OMC_RDF_RUNTIME||resolve(root,'../HSWM/src/hswm/effect-runtime/package.json'));
 const n3=req('n3'),jsonld=req('jsonld'),{QueryEngine}=req('@comunica/query-sparql-rdfjs');
 const {default:SHACLValidator}=await import(pathToFileURL(req.resolve('rdf-validate-shacl')));
 return {...n3,jsonld,QueryEngine,SHACLValidator};
}
