"""Read-only workload plan checks and queries. Never dispatches jobs or grants authority."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
GRAPH = "graph/workload-mobility-plan.jsonld"
SHAPES = "graph/workload-mobility-plan.shacl.ttl"
NS = "urn:omc:workload-mobility:"
VOCAB = "https://gj3447.github.io/orbital_motion_cloud/workload-mobility/v1/"
MP = "https://gj3447.github.io/orbital_motion_cloud/memory-plan/v1/"
RESEARCH = "research:work:omc-workload-mobility-20261110:HOW_TO"
EXPECTED_CONTEXT = json.loads(r'''{"@version":1.1,"@vocab":"https://gj3447.github.io/orbital_motion_cloud/workload-mobility/v1/","wm":"https://gj3447.github.io/orbital_motion_cloud/workload-mobility/v1/","mp":"https://gj3447.github.io/orbital_motion_cloud/memory-plan/v1/","prov":"http://www.w3.org/ns/prov#","rdfs":"http://www.w3.org/2000/01/rdf-schema#","xsd":"http://www.w3.org/2001/XMLSchema#","id":"@id","type":"@type","label":"rdfs:label","recordedAt":{"@type":"xsd:dateTime"},"Plan":"mp:Plan","WorkItem":"mp:WorkItem","SourceArtifact":"mp:SourceArtifact","Owner":"mp:Owner","RuntimePath":"mp:RuntimePath","OutputContract":"mp:OutputContract","AcceptanceCriterion":"mp:AcceptanceCriterion","CompetencyQuestion":"mp:CompetencyQuestion","assignedTo":{"@id":"mp:assignedTo","@type":"@id"},"maintainedBy":{"@id":"mp:maintainedBy","@type":"@id"},"dependsOn":{"@id":"mp:dependsOn","@type":"@id"},"acceptance":{"@id":"mp:acceptance","@type":"@id"},"targets":{"@id":"mp:targets","@type":"@id"},"evidence":{"@id":"mp:evidence","@type":"@id"},"expectsOutput":{"@id":"mp:expectsOutput","@type":"@id"},"requiresOutput":{"@id":"mp:requiresOutput","@type":"@id"},"expectedProducer":{"@id":"mp:expectedProducer","@type":"@id"},"workItems":{"@id":"wm:workItems","@type":"@id"},"nextWork":{"@id":"wm:nextWork","@type":"@id"},"derivedFrom":{"@id":"prov:wasDerivedFrom","@type":"@id"},"attributedTo":{"@id":"prov:wasAttributedTo","@type":"@id"}}''')
COMMON = {"id", "type", "label", "authority"}
FIELDS = {
 "prov:SoftwareAgent": set(),
 "Owner": {"repository"},
 "SourceArtifact": {"sourceKind","sourceStatus","sha256","bytes","revision","path","repository","recordedAt","url","accessScope"},
 "RuntimePath": {"maintainedBy","path","baselineSha256","baselineScope"},
 "WorkItem": {"status","relationshipStatus","ordinal","assignedTo","dependsOn","targets","evidence","derivedFrom","attributedTo","inputContract","expectsOutput","requiresOutput","acceptance","executionClass","budget","onFailure","rollback","authorization"},
 "OutputContract": {"status","expectedProducer","assignedTo","requiredFields","consumerIntent","format"},
 "AcceptanceCriterion": {"status","successCondition","negativeCases","verificationMethod"},
 "FailurePolicy": {"condition","action","nextWork","status","automaticExecution"},
 "CompetencyQuestion": {"sparql","expectedIds"},
 "Plan": {"status","executionStatus","runtimeEffects","recordedAt","workItems","derivedFrom","attributedTo","scope","description","relatedPlan"},
}
REFS = {"assignedTo":"Owner","maintainedBy":"Owner","dependsOn":"WorkItem","acceptance":"AcceptanceCriterion",
 "targets":"RuntimePath","evidence":"SourceArtifact","expectsOutput":"OutputContract","requiresOutput":"OutputContract",
 "expectedProducer":"WorkItem","workItems":"WorkItem","nextWork":"WorkItem","derivedFrom":"SourceArtifact","attributedTo":"prov:SoftwareAgent"}
def require(ok, message):
 if not ok: raise ValueError(message)
def many(value):
 return value if isinstance(value,list) else [value]
def unique_object(pairs):
 result={}
 for k,v in pairs:
  require(k not in result, "Duplicate JSON key")
  result[k]=v
 return result
def load(path=ROOT/GRAPH):
 raw=Path(path).read_bytes();require(len(raw)<=1024*1024,"Plan size bound")
 return json.loads(raw,object_pairs_hook=unique_object)
def model_check(model):
 require(set(model)=={"@context","@graph"},"Graph envelope")
 context=model["@context"]
 require(context == EXPECTED_CONTEXT,"Inline owner context required")
 require(context.get("@version")==1.1,"JSON-LD version")
 for k,v in context.items():
  require(not isinstance(v,list),"Context arrays unsupported")
  if isinstance(v,dict):require(set(v)<={"@id","@type"},"Remote/nested context forbidden")
 require(context.get("derivedFrom")=={"@id":"prov:wasDerivedFrom","@type":"@id"},"Provenance mapping drift")
 rows=model["@graph"];require(isinstance(rows,list) and 1<=len(rows)<=150,"Node bound")
 nodes={}
 for row in rows:
  require(isinstance(row,dict),"Node object")
  uid=row.get("id");kind=row.get("type")
  require(isinstance(uid,str) and re.match(r"^(urn:omc:|research:work:|https://)",uid) and uid not in nodes,"Duplicate/invalid identity")
  require(kind in FIELDS and set(row)<=COMMON|FIELDS[kind],"Unknown node type/property")
  require(isinstance(row.get("label"),str) and row["label"].strip(),"Missing label")
  expected="SOURCE_DOCUMENT" if kind=="SourceArtifact" and row.get("sourceStatus")=="REFERENCE_ONLY" else "SECONDARY_AI"
  require(row.get("authority")==expected,"Authority promotion")
  nodes[uid]=row
 for row in rows:
  for prop,target_type in REFS.items():
   if prop not in row:continue
   vals=many(row[prop]);require(len(vals)==len(set(vals)),"Duplicate relation")
   require(all(v in nodes and nodes[v]["type"]==target_type for v in vals),"Dangling or reversed "+prop)
 works=[n for n in rows if n["type"]=="WorkItem"]
 require(len(works)==10,"Work coverage changed; revise plan contract explicitly")
 plans=[n for n in rows if n["type"]=="Plan"]
 require(len(plans)==1,"Exactly one plan")
 plan=plans[0]
 require(plan.get("executionStatus")=="NOT_STARTED" and plan.get("runtimeEffects") is False and plan.get("status")=="PROPOSED","Plan is not runtime evidence")
 require(set(plan["workItems"])=={w["id"] for w in works},"Plan coverage")
 require(len({w["ordinal"] for w in works})==len(works),"Duplicate work order")
 active=set();done=set()
 def visit(uid):
  require(uid not in active,"Dependency cycle")
  if uid in done:return
  active.add(uid)
  for dep in nodes[uid].get("dependsOn",[]):visit(dep)
  active.remove(uid);done.add(uid)
 for w in works:
  require(w.get("status")=="PLANNED" and w.get("relationshipStatus")=="PROPOSED","Unproven completion")
  require(w.get("executionClass") in {"READ_ONLY","LOCAL_IMPLEMENTATION","OWNER_RUNTIME_CHANGE","OWNER_ACCEPTANCE","OWNER_RELEASE"},"Execution class")
  for p in ("inputContract","budget","onFailure","rollback","authorization"):
   require(isinstance(w.get(p),str) and bool(w[p].strip()),"Missing work "+p)
  require(w.get("targets") and w.get("evidence") and RESEARCH in w["evidence"],"Work provenance/target")
  require(all(nodes[t]["maintainedBy"]==w["assignedTo"] for t in w["targets"]),"Writer/target mismatch")
  out=nodes.get(w.get("expectsOutput"),{})
  require(out.get("expectedProducer")==w["id"] and out.get("assignedTo")==w["assignedTo"],"Output producer mismatch")
  require(set(w["requiresOutput"])=={nodes[d]["expectsOutput"] for d in w["dependsOn"]},"Input handoff differs from dependencies")
  visit(w["id"])
 require(len([n for n in rows if n["type"]=="OutputContract"])==len(works),"Output coverage")
 require(len({w["acceptance"] for w in works})==len(works),"Acceptance reuse")
 for n in rows:
  if n["type"]=="OutputContract":
   require(n.get("status")=="EXPECTED" and n.get("requiredFields") and len(n["requiredFields"])==len(set(n["requiredFields"])),"Output contract")
  if n["type"]=="AcceptanceCriterion":
   require(n.get("status")=="NOT_EVALUATED" and n.get("negativeCases") and n.get("successCondition") and n.get("verificationMethod"),"Unmeasured acceptance")
  if n["type"]=="FailurePolicy":
   require(n.get("status")=="PROPOSED" and n.get("automaticExecution") is False,"Policy is not execution authority")
   if n.get("condition")=="EXECUTION_OUTCOME_UNKNOWN":require(n.get("action")=="RECONCILE_SAME_OWNER_RUN" and n.get("nextWork")==NS+"w06","Unknown execution must be reconciled")
   if n.get("condition")=="PRODUCT_ASSERTION_FAILURE":require(n.get("action")=="FIX_PRODUCT_PRESERVE_FAILURE" and n.get("nextWork")==NS+"w02","Product failure must not be retried as infrastructure")
  if n["type"]=="RuntimePath":
   p=Path(n["path"]);require(not p.is_absolute() and ".." not in p.parts and re.fullmatch(r"[a-f0-9]{64}",n["baselineSha256"]),"Runtime path/pin")
  if n["type"]=="CompetencyQuestion":
   q=n.get("sparql","")
   require("SELECT" in q and not re.search(r"\b(SERVICE|FROM|LOAD|INSERT|DELETE|CREATE|CLEAR|DROP|MOVE|COPY|ADD)\b",q,re.I),"Read-only bounded SELECT required")
   require(isinstance(n.get("expectedIds"),list) and set(n["expectedIds"])<=nodes.keys(),"Question answers")
 source=nodes[RESEARCH]
 require(source.get("sourceStatus")=="ARCHIVED_BYTES" and re.fullmatch(r"[a-f0-9]{64}",source.get("sha256","")) and re.fullmatch(r"[a-f0-9]{40}",source.get("revision","")),"Research source pin")
 return nodes

def dataset(model):
 from rdflib import Graph
 model_check(model)
 # No remote contexts, imports or SPARQL SERVICE are accepted by model_check.
 return Graph().parse(data=json.dumps(model),format="json-ld")
def shape_check(model, shapes=ROOT/SHAPES):
 from rdflib import Graph,URIRef,RDF,Namespace
 from pyshacl import validate
 data=dataset(model);schema=Graph().parse(shapes,format="turtle")
 require((URIRef(VOCAB+"WorkShape"),Namespace("http://www.w3.org/ns/shacl#").targetClass,URIRef(MP+"WorkItem")) in schema,"SHACL work target missing")
 targets=len(set(data.subjects(RDF.type,URIRef(MP+"WorkItem"))))
 require(targets==10,"SHACL target coverage")
 conforms,_,report=validate(data,shacl_graph=schema,inference="none",advanced=False,do_owl_imports=False)
 return {"conforms":bool(conforms),"workTargets":targets,"triples":len(data),"report":str(report) if not conforms else None}
def questions(model, name=None):
 data=dataset(model);nodes=model_check(model);answers=[]
 for n in nodes.values():
  if n["type"]!="CompetencyQuestion" or name and n["id"]!=NS+"question:"+name:continue
  result=list(data.query(n["sparql"]));require(len(result)<=150,"Query result bound")
  ids=sorted({str(row.id) for row in result})
  require(ids==sorted(n["expectedIds"]),"Wrong competency answer: "+n["id"])
  answers.append({"id":n["id"],"question":n["label"],"answers":[{"id":i,"label":nodes[i]["label"]} for i in ids]})
 require(answers,"Unknown query")
 return answers
def verify_source(model, path):
 source=model_check(model)[RESEARCH];raw=Path(path).read_bytes()
 require(len(raw)==source["bytes"] and hashlib.sha256(raw).hexdigest()==source["sha256"],"Research bytes changed")
 return {"state":"VERIFIED_BYTES","sha256":source["sha256"],"revision":source["revision"],"revisionCheck":"RECORDED_NOT_GIT_RECHECKED"}
def check(model, source):
 nodes=model_check(model);shapes=shape_check(model)
 require(shapes["conforms"],shapes["report"])
 answer=questions(model)
 return {"status":"PASS","scope":"LOCAL_PLAN_STRUCTURE_RDF_SHACL_AND_EXACT_QUERY_ANSWERS","nodes":len(nodes),"shacl":shapes,"questions":len(answer),"source":verify_source(model,source),"execution":"NOT_STARTED","runtimeEffects":False}
def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument("command",choices=["check","query","show","export"])
 parser.add_argument("name",nargs="?")
 parser.add_argument("--graph",type=Path,default=ROOT/GRAPH)
 parser.add_argument("--research-source",type=Path,default=ROOT.parent/"THE_GREAT_FLOW/data/research-organization/omc-workload-mobility-20261110/HOW_TO.source")
 args=parser.parse_args();model=load(args.graph)
 if args.command=="check":value=check(model,args.research_source)
 elif args.command=="query":value=questions(model,args.name)
 elif args.command=="show":
  nodes=model_check(model);require(NS+str(args.name) in nodes,"Unknown node");value=nodes[NS+args.name]
 else:
  print(dataset(model).serialize(format="turtle"));return 0
 print(json.dumps(value,ensure_ascii=False,indent=2));return 0
if __name__=="__main__":
 try:
  # Reuse the installed owner-pinned graph environment; never installs packages.
  try: import rdflib,pyshacl
  except ImportError:
   python=Path(os.environ.get("OMC_GRAPH_PYTHON",ROOT.parent/"THE_GREAT_FLOW/.cache/graph-engineering/.venv/bin/python"))
   require(python.is_file() and python.absolute()!=Path(sys.executable).absolute(),"Set OMC_GRAPH_PYTHON to the existing pinned graph environment")
   os.execv(str(python),[str(python),str(Path(__file__).resolve()),*sys.argv[1:]])
  raise SystemExit(main())
 except (ValueError,OSError,KeyError,TypeError) as error:
  print(json.dumps({"status":"FAIL","error":str(error)},ensure_ascii=False),file=sys.stderr);raise SystemExit(1)
