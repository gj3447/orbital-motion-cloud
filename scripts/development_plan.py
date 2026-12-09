"""Read-only development plan checks and queries. Never starts work or grants authority."""
import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import subprocess
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
GRAPH = "graph/development-plan.jsonld"
SHAPES = "graph/development-plan.shacl.ttl"
NS = "urn:omc:development-plan:"
VOCAB = "https://gj3447.github.io/orbital_motion_cloud/development-plan/v1/"
MP = "https://gj3447.github.io/orbital_motion_cloud/memory-plan/v1/"
COMMON = {"id", "type", "label", "authority"}
BINDING_COUNTS = ("comparedRequests", "originalMatches", "runnerChangeMatches", "metadataControlMatches")
RETAINED_CAPACITY_FIELDS = ("retainedBytes", "retainedLimitBytes", "reservedBytes",
                            "requestBytes", "reclaimShortfallBytes")
INTERPRETER_FIELDS = ("runId", "hostUid", "expectedPythonSha256", "observedPythonSha256", "ownerStatusVerified",
                      "ownerStatusObservedAtMs", "ownerStatusCheckedAtMs")
SOURCE_PROJECTION_FIELDS = ("label", "authority", "sourceStatus", "observedOn", "path", "locator",
                            "quote", "command", "result", "sha256", "freshnessSeconds",
                            "registryRepository", "mainModuleRevision", "reviewOwner", "revision", *BINDING_COUNTS, *RETAINED_CAPACITY_FIELDS, *INTERPRETER_FIELDS)
FIELDS = {
 "prov:SoftwareAgent": set(),
 "Owner": {"repository"},
 "SourceArtifact": {"sourceKind","sourceStatus","path","sha256","bytes","locator","quote","command","observedOn","result","freshnessSeconds","registryRepository","mainModuleRevision","reviewOwner","revision",*BINDING_COUNTS,*RETAINED_CAPACITY_FIELDS,*INTERPRETER_FIELDS},
 "DefinitionElement": {"elementKind","developmentScope","derivedFrom"},
 "ExistingWork": {"graphPath","externalPlan","externalIds","identityMerge"},
 "WorkItem": {"status","relationshipStatus","ordinal","assignedTo","dependsOn","realizes","delegatesTo","evidence","derivedFrom","attributedTo","executionClass","targetPaths","inputContract","expectsOutput","requiresOutput","acceptance","budget","onFailure","stopWhen","userDecision","implementationUnits"},
 "ImplementationUnit": {"implementsWork","unitOwner","unitDependsOn","implementationStatus","targetPaths","completion","evidence","attributedTo"},
 "ResolutionPath": {"forWork","addresses","goalStep","evidence","attributedTo","pathState"},
 "ResolutionStep": {"assignedTo","requiresStep","stepKind","stepState","decisionFor","completion","evidence","proof","attributedTo","resumeProbe"},
 "VerificationPlan": {"asOf","status","runtimeEffects","verificationKind","hostUid","subjectKey","subjectSha256","inputSha256","caseName","caseTimeoutMs","preparationId","packageLockSha256","archiveSha256","relatedWork","addresses","relatedSteps","goalCheck","bindingSource","assignedTo","budget","inputContract","successCondition","guidance","evidence","attributedTo"},
 "VerificationCheck": {"forVerification","requiresCheck","assignedTo","nextCheck","requiredFields","completion","onFailure","recheckWhen","guidance","evidence","attributedTo"},
 "ResolutionAssessment": {"assesses","asOf","checkDifficulty","closureDifficulty","nextCheck","reason","recheckWhen","guidance","evidence","attributedTo"},
 "RepositoryHandoff": {"relatedWork","ownerRepository","expectedModuleRevision","stepState","completion","evidence","proof","attributedTo"},
 "OutputContract": {"status","expectedProducer","assignedTo","requiredFields"},
 "AcceptanceCriterion": {"status","successCondition","negativeCases","proof","reviewContractSha256"},
 "CompetencyQuestion": {"sparql","expectedIds"},
 "ContinuationPolicy": {"requiredCriteria","requiredHandoffs","requiredUnits","transitions","budgetRule","uncertainEffectRule","pollSeconds","unchangedLimit","maxWaitSeconds","derivedFrom","attributedTo"},
 "LoopTransition": {"onState","nextAction","resumeWhen"},
 "Plan": {"continuationPolicy","status","executionStatus","runtimeEffects","recordedAt","workItems","terminalOutputs","derivedFrom","attributedTo","scope","description"},
 "RoleBoundary": {"owner","checkout","responsibilities","excludes","ownsPaths","derivedFrom"},
 "StatusObservation": {"observes","progress","observedOn","summary","evidence","blockedBy","verificationGaps","historicalBlockers","attributedTo"},
 "Blocker": {"blockerKind","needsUserDecision","actor","evidence","detail","attributedTo"},
 "BlockerDiagnosis": {"diagnoses","basisKind","timeScope","asOf","affectedOperation","symptom","mechanism","comparisonEvidence","nextCheck","clearWhen","evidence","attributedTo"},
 "RouteOption": {"forWork","optionStatus","host","reason","addresses","conflictsWith","decidedBy","attributedTo"},
}
REFS = {"goalCheck":"VerificationCheck","forVerification":"VerificationPlan","requiresCheck":"VerificationCheck",
 "bindingSource":"SourceArtifact","relatedSteps":"ResolutionStep","continuationPolicy":"ContinuationPolicy","requiredCriteria":"AcceptanceCriterion","requiredHandoffs":"RepositoryHandoff",
 "requiredUnits":"ImplementationUnit","transitions":"LoopTransition","reviewOwner":"Owner","assignedTo":"Owner","dependsOn":"WorkItem","realizes":"DefinitionElement","delegatesTo":"ExistingWork",
 "acceptance":"AcceptanceCriterion","evidence":"SourceArtifact","expectsOutput":"OutputContract","requiresOutput":"OutputContract",
 "expectedProducer":"WorkItem","workItems":"WorkItem","derivedFrom":"SourceArtifact","attributedTo":"prov:SoftwareAgent","owner":"Owner",
 "implementationUnits":"ImplementationUnit","implementsWork":"WorkItem","unitOwner":"Owner","unitDependsOn":"ImplementationUnit",
 "terminalOutputs":"OutputContract","goalStep":"ResolutionStep","requiresStep":"ResolutionStep","proof":"SourceArtifact","decisionFor":"Blocker",
 "relatedWork":"WorkItem",
 "blockedBy":"Blocker","verificationGaps":"Blocker","historicalBlockers":"Blocker","forWork":"WorkItem","addresses":"Blocker","conflictsWith":"SourceArtifact","actor":"Owner","decidedBy":"SourceArtifact",
 "diagnoses":"Blocker","comparisonEvidence":"SourceArtifact"}
# A source keeps the authority of what it is; a label or summary never raises it.
SOURCE_AUTHORITY = {"USER_MESSAGE":"USER_PRIMARY","ARCHIVE_DOCUMENT":"SOURCE_DOCUMENT","RECORD_WITH_USER_QUOTE":"SECONDARY_AI","OWNER_DOCUMENT":"SECONDARY_AI","OWNER_REVIEW":"SECONDARY_AI","LIVE_OBSERVATION":"SECONDARY_AI"}
CLASSES = {"DELEGATED_PLAN","OWNER_RUNTIME_CHANGE","MEASUREMENT","PROPOSAL"}
IMPLEMENTATION_STATUS = {"IMPLEMENTED","IN_PROGRESS","PLANNED"}
# Progress is observed, never accepted: completion needs an evaluated acceptance this plan does not hold.
PROGRESS = {"NOT_STARTED","PREPARED","PARTIAL","BLOCKED"}
BLOCKER_KINDS = {"MEMORY_PRESSURE","HARDWARE_CAPACITY","USER_DECISION","OWNER_BOUNDARY","ROUTE_REACHABILITY","VERIFICATION_PREREQUISITE"}
BASIS_KINDS = {"REPRODUCED","OBSERVED_GATE","CAUSE_UNKNOWN","EVIDENCE_GAP","DECISION_REQUIRED"}
TIME_SCOPES = {"AS_OF_RECORD","HISTORICAL_ONLY"}
RESOLUTION_KINDS = {"TECHNICAL","USER_DECISION"}
RESUME_PROBES = {
 NS+"resolution-step:d04-owner-route": ("d04-owner-route", "urn:omc:memory-plan:owner:omc"),
 NS+"resolution-step:d04-worker-pin": ("d04-feedback-worker", "urn:omc:memory-plan:owner:hoh"),
 NS+"resolution-step:d01-d05-paired-accounting-readiness": ("dev01-storage-canary-admission", "urn:omc:memory-plan:owner:omc"),
 NS+"resolution-step:d02-fresh-capacity-readback": ("wsl-retained-2g", "urn:omc:memory-plan:owner:omc"),
 NS+"resolution-step:d02-parallel-closeout": ("wsl-w08-rollout", "urn:omc:memory-plan:owner:omc"),
 NS+"resolution-step:d05-eval-ready": ("eval-wsl-3g", "urn:omc:memory-plan:owner:omc"),
 NS+"resolution-step:d01-d05-stage-cap-correction": ("hoh-deadline-worker", "urn:omc:memory-plan:owner:hoh"),
}
RESOLUTION_STATES = {"AVAILABLE","WAITING_USER","WAITING_OWNER","WAITING_RESOURCE","VERIFIED","EXHAUSTED"}
HANDOFF_STATES = {"WAITING_OWNER","VERIFIED"}
PATH_STATES = {"ACTIVE","HISTORICAL"}
OPTION_STATUS = {"RECOMMENDED","ALTERNATIVE","NOT_RECOMMENDED","EXCLUDED"}
def require(ok, message):
 if not ok: raise ValueError(message)
def many(value):
 return value if isinstance(value,list) else [value]
def source_projection(source):
 return {field: source[field] for field in SOURCE_PROJECTION_FIELDS if field in source}
def unique_object(pairs):
 result={}
 for k,v in pairs:
  require(k not in result, "Duplicate JSON key")
  result[k]=v
 return result


def review_contract_digest(work, output, criterion):
 """Fingerprint the requirements reviewed, independently of the verdict and its evidence."""
 scope = {key:work[key] for key in ("id","assignedTo","executionClass","targetPaths","inputContract",
                                    "dependsOn","budget","userDecision","stopWhen")}
 if work["executionClass"] != "PROPOSAL":
  scope.update(onFailure=work["onFailure"],requiresOutput=work["requiresOutput"],delegatesTo=work.get("delegatesTo",[]))
 fields = {"work": scope, "output": output, "criterion": criterion["id"], "condition": criterion["successCondition"],
           "negativeCases": criterion["negativeCases"]}
 return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":"),
                                  ensure_ascii=False).encode()).hexdigest()
def load(path=ROOT/GRAPH):
 raw=Path(path).read_bytes();require(len(raw)<=1024*1024,"Plan size bound")
 return json.loads(raw,object_pairs_hook=unique_object)
def kinds(node):
 return set(many(node.get("type")))
def inside(path, checkout):
 """Whether an OMC-relative path lies in an owner checkout, by path arithmetic only."""
 path=os.path.normpath(path);checkout=os.path.normpath(checkout)
 if checkout==".":return not path.startswith("..")
 return path.startswith(checkout+os.sep)
def model_check(model):
 require(set(model)=={"@context","@graph"},"Graph envelope")
 context=model["@context"]
 require(context.get("@version")==1.1 and context.get("@vocab")==VOCAB and context.get("mp")==MP,"Inline owner context required")
 for k,v in context.items():
  require(not isinstance(v,list),"Context arrays unsupported")
  if isinstance(v,dict):require(set(v)<={"@id","@type"},"Remote/nested context forbidden")
 rows=model["@graph"];require(isinstance(rows,list) and 1<=len(rows)<=512,"Node bound")
 nodes={}
 for row in rows:
  require(isinstance(row,dict),"Node object")
  uid=row.get("id");kind=row.get("type")
  require(isinstance(uid,str) and uid.startswith("urn:omc:") and uid not in nodes,"Duplicate/invalid identity")
  require(kind in FIELDS and set(row)<=COMMON|FIELDS[kind],"Unknown node type/property")
  require(isinstance(row.get("label"),str) and row["label"].strip(),"Missing label")
  expected=SOURCE_AUTHORITY.get(row.get("sourceKind")) if kind=="SourceArtifact" else "SECONDARY_AI"
  require(row.get("authority")==expected,"Authority promotion")
  nodes[uid]=row
 for row in rows:
  for prop,target_type in REFS.items():
   if prop not in row:continue
   vals=many(row[prop]);require(len(vals)==len(set(vals)),"Duplicate relation")
   require(all(v in nodes and nodes[v]["type"]==target_type for v in vals),"Dangling or reversed "+prop)
 works=[n for n in rows if n["type"]=="WorkItem"]
 plans=[n for n in rows if n["type"]=="Plan"]
 require(len(plans)==1,"Exactly one plan")
 plan=plans[0]
 require(plan.get("executionStatus")=="NOT_STARTED" and plan.get("runtimeEffects") is False and plan.get("status")=="PROPOSED","Plan is not runtime evidence")
 require(works and set(plan["workItems"])=={w["id"] for w in works},"Plan coverage")
 require(len({w["ordinal"] for w in works})==len(works),"Duplicate work order")
 active=set();done=set()
 def visit(uid):
  require(uid not in active,"Dependency cycle")
  if uid in done:return
  active.add(uid)
  for dep in nodes[uid].get("dependsOn",[]):visit(dep)
  active.remove(uid);done.add(uid)
 realized=set()
 for w in works:
  require(w.get("status")=="PLANNED" and w.get("relationshipStatus")=="PROPOSED","Unproven completion")
  require(w.get("executionClass") in CLASSES,"Execution class")
  for p in ("inputContract","budget","onFailure","userDecision"):
   require(isinstance(w.get(p),str) and bool(w[p].strip()),"Missing work "+p)
  require(w.get("realizes") and w.get("evidence") and w.get("targetPaths") and w.get("stopWhen"),"Work definition/evidence/target")
  # Delegation and the class that says "do not redo this here" must agree.
  require((w["executionClass"]=="DELEGATED_PLAN")==bool(w.get("delegatesTo")),"Delegation mismatch")
  for e in w["realizes"]:
   require(nodes[e]["developmentScope"]=="IN_PLAN","Work realizes an element outside development scope")
   realized.add(e)
  out=nodes[w["expectsOutput"]]
  require(out.get("expectedProducer")==w["id"] and out.get("assignedTo")==w["assignedTo"],"Output producer mismatch")
  require(set(w["requiresOutput"])=={nodes[d]["expectsOutput"] for d in w["dependsOn"]},"Input handoff differs from dependencies")
  visit(w["id"])
 if "continuationPolicy" in context or "continuationPolicy" in plan or any(n["type"] in {"ContinuationPolicy","LoopTransition"} for n in rows):
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts.development_continuation import validate_policy
  validate_policy(plan, nodes, context)
 if "terminalOutputs" in context or "terminalOutputs" in plan:
  require(context.get("terminalOutputs")=={"@id":"dp:terminalOutputs","@type":"@id"},
          "Terminal outputs must be IRI references")
  produced={w["expectsOutput"] for w in works}
  consumed={uid for w in works for uid in w["requiresOutput"]}
  require(isinstance(plan.get("terminalOutputs"),list) and plan["terminalOutputs"]
          and set(plan["terminalOutputs"])==produced-consumed,"Plan terminal output coverage")
 require(len([n for n in rows if n["type"]=="OutputContract"])==len(works),"Output coverage")
 require(len({w["acceptance"] for w in works})==len(works),"Acceptance reuse")
 # One role per owner. Its checkout is where its writer works; nothing else does.
 roles={n["owner"]:n for n in rows if n["type"]=="RoleBoundary"}
 owners={n["id"] for n in rows if n["type"]=="Owner"}
 require(len(roles)==len([n for n in rows if n["type"]=="RoleBoundary"]) and set(roles)==owners,"Role per owner")
 checkouts=[os.path.normpath(r.get("checkout","")) for r in roles.values()]
 require(len(set(checkouts))==len(checkouts) and all(c=="." or re.fullmatch(r"\.\./[A-Za-z0-9_.-]+",c) for c in checkouts),"Role checkout")
 owned=[p for r in roles.values() for p in r.get("ownsPaths",[])]
 require(len(owned)==len(set(owned)) and all(isinstance(p,str) and p.startswith("urn:omc:") for p in owned),"Path owned by more than one role")
 for r in roles.values():
  resp,excl=r.get("responsibilities"),r.get("excludes")
  require(isinstance(resp,list) and resp and isinstance(excl,list) and excl and not set(resp)&set(excl),"Role responsibilities")
  require(any(nodes[s]["authority"]=="USER_PRIMARY" for s in r.get("derivedFrom",[])),"Role boundary without the user's decision")
 units=[n for n in rows if n["type"]=="ImplementationUnit"]
 unit_by_work={}
 unit_active=set();unit_done=set()
 def visit_unit(uid):
  require(uid not in unit_active,"Implementation dependency cycle")
  if uid in unit_done:return
  unit_active.add(uid)
  for dep in nodes[uid].get("unitDependsOn",[]):visit_unit(dep)
  unit_active.remove(uid);unit_done.add(uid)
 for unit in units:
  work=unit.get("implementsWork")
  require(work in nodes and nodes[work]["type"]=="WorkItem","Implementation work relation")
  owner=unit.get("unitOwner")
  require(owner==nodes[work]["assignedTo"],"Implementation owner differs from work")
  require(unit.get("implementationStatus") in IMPLEMENTATION_STATUS,"Implementation status")
  require(unit.get("targetPaths") and unit.get("completion") and unit.get("evidence") and unit.get("attributedTo"),
          "Implementation contract")
  for path in unit["targetPaths"]:
   require(inside(path,roles[owner]["checkout"]),"Implementation target outside owner checkout")
  unit_by_work.setdefault(work,[]).append(unit["id"])
  visit_unit(unit["id"])
 for work in works:
  require(set(work.get("implementationUnits",[]))==set(unit_by_work.get(work["id"],[])),
          "Implementation unit coverage differs")
 for w in works:
  for path in w["targetPaths"]:
   require(inside(path,roles[w["assignedTo"]]["checkout"]),"Role boundary: "+w["id"]+" targets "+path+" outside its owner's checkout")
 used_sources=set()
 for n in rows:
  kind=n["type"]
  if kind=="DefinitionElement":
   # Every in-scope definition needs a work; out-of-scope ones stay visibly unassigned.
   require((n["developmentScope"]=="IN_PLAN")==(n["id"] in realized),"Definition coverage: "+n["id"])
   require(n.get("derivedFrom"),"Definition without source")
   used_sources.update(n["derivedFrom"])
  if kind in {"WorkItem","Plan","RoleBoundary","ImplementationUnit","ContinuationPolicy"}:
   used_sources.update(n.get("evidence",[]));used_sources.update(n.get("derivedFrom",[]))
  if kind=="OutputContract":
   require(n.get("status")=="EXPECTED" and n.get("requiredFields") and len(n["requiredFields"])==len(set(n["requiredFields"])),"Output contract")
  if kind=="AcceptanceCriterion":
   require(n.get("negativeCases") and n.get("successCondition"),"Missing acceptance condition")
   if n.get("status")=="LOCAL_PROPOSAL_VERIFIED":
    work=nodes.get(NS+"d08",{})
    require(work.get("acceptance")==n["id"] and work.get("executionClass")=="PROPOSAL",
            "No local proposal reviewer for this acceptance criterion")
    source=nodes.get(n.get("proof"),{})
    require(source.get("sourceKind")=="OWNER_DOCUMENT" and source.get("sourceStatus")=="PINNED_BYTES",
            "Proposal acceptance requires a pinned owner output")
    require(n.get("reviewContractSha256")==review_contract_digest(work,nodes[work["expectsOutput"]],n),
            "Reviewed proposal requirements changed")
    used_sources.add(source["id"])
   elif n.get("status")=="OWNER_ACCEPTED":
    owners=[w for w in works if w["acceptance"]==n["id"]]
    source=nodes.get(n.get("proof"),{})
    require(len(owners)==1 and owners[0]["id"]!=NS+"d08" and source.get("sourceKind")=="OWNER_REVIEW"
            and source.get("reviewOwner")==owners[0]["assignedTo"],"Acceptance needs its own published owner verdict")
    require(isinstance(n.get("reviewContractSha256"),str) and re.fullmatch("[0-9a-f]{64}",n["reviewContractSha256"]),
            "Missing owner review contract digest")
    used_sources.add(source["id"])
   else:
    require(n.get("status")=="NOT_EVALUATED" and "proof" not in n and "reviewContractSha256" not in n,
            "Unmeasured acceptance")
  if kind=="ExistingWork":
   ids=n.get("externalIds")
   require(n.get("identityMerge") is False and isinstance(ids,list) and ids and all(isinstance(uid,str) for uid in ids)
           and len(ids)==len(set(ids)) and isinstance(n.get("externalPlan"),str),"Existing work reference")
  if kind=="RepositoryHandoff":
   related=n.get("relatedWork")
   require(isinstance(related,list) and related,"Repository handoff related work")
   require(isinstance(n.get("ownerRepository"),str) and re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~!$&'()*+,;=:@%/-]+",n["ownerRepository"]),
           "Repository handoff owner repository")
   require(isinstance(n.get("expectedModuleRevision"),str) and re.fullmatch(r"[a-f0-9]{40}",n["expectedModuleRevision"]),
           "Repository handoff expected module revision")
   require(n.get("stepState") in HANDOFF_STATES and isinstance(n.get("completion"),str) and n["completion"].strip(),
           "Repository handoff state or completion")
   require(isinstance(n.get("evidence"),list) and len(n["evidence"]) >= 2 and n.get("attributedTo"),
           "Repository handoff evidence")
   if n["stepState"] == "VERIFIED":
    proof=n.get("proof")
    require(proof in n["evidence"] and nodes[proof]["authority"] != "USER_PRIMARY" and
            nodes[proof]["sourceKind"] == "LIVE_OBSERVATION" and nodes[proof]["sourceStatus"] == "POINT_IN_TIME" and
            nodes[proof].get("registryRepository") == n["ownerRepository"] and
            nodes[proof].get("mainModuleRevision") == n["expectedModuleRevision"],
            "Verified repository handoff proof")
   else:
    require("proof" not in n,"Pending repository handoff proof")
   used_sources.update(n["evidence"])
  if kind=="SourceArtifact":
   status=n.get("sourceStatus")
   if n["sourceKind"]=="OWNER_REVIEW" or "reviewOwner" in n or "revision" in n:
    require(n["sourceKind"]=="OWNER_REVIEW" and status=="PINNED_BYTES" and n.get("reviewOwner") in nodes
            and isinstance(n.get("revision"),str) and re.fullmatch("[0-9a-f]{40}",n["revision"])
            and isinstance(n.get("sha256"),str) and re.fullmatch("[0-9a-f]{64}",n["sha256"])
            and type(n.get("bytes")) is int and 0<n["bytes"]<=1024**2,"Invalid published owner review reference")
    require(any(c.get("status")=="OWNER_ACCEPTED" and c.get("proof")==n["id"] for c in rows if c["type"]=="AcceptanceCriterion"),
            "Owner review has no acceptance criterion")
   if any(key in n for key in INTERPRETER_FIELDS):
    require(n.get("sourceKind")=="LIVE_OBSERVATION" and status=="POINT_IN_TIME"
            and n.get("runId")=="d04-test-credit-20261126-01" and n.get("hostUid")=="host:windows-metahumo-wsl"
            and all(isinstance(n.get(k),str) and re.fullmatch(r"[0-9a-f]{64}",n[k]) for k in ("expectedPythonSha256", "observedPythonSha256"))
            and type(n.get("ownerStatusVerified")) is bool
            and (not n["ownerStatusVerified"] or n["expectedPythonSha256"]==n["observedPythonSha256"]),
            "Invalid D04 interpreter observation")
    if n["ownerStatusVerified"] or any(k in n for k in ("ownerStatusObservedAtMs", "ownerStatusCheckedAtMs")):
     seen,checked=n.get("ownerStatusObservedAtMs"),n.get("ownerStatusCheckedAtMs")
     require(type(seen) is int and type(checked) is int and seen>0 and 0<=checked-seen<=30000,
             "D04 native status needs fresh owner observation and readback times")
   if any(key in n for key in BINDING_COUNTS):
    require(n.get("sourceKind")=="LIVE_OBSERVATION" and all(type(n.get(k)) is int for k in BINDING_COUNTS)
            and all(0 <= n[k] <= n["comparedRequests"] for k in BINDING_COUNTS), "Invalid binding comparison counts")
   require(status in {"PINNED_BYTES","LIVE_PATH","INLINE_QUOTE","POINT_IN_TIME"},"Source status")
   if status=="INLINE_QUOTE":require(n.get("quote") and "path" not in n,"Inline quote")
   elif status!="POINT_IN_TIME":
    p=Path(n.get("path",""));require(p.parts and not p.is_absolute() and ".." not in p.parts,"Source path")
    require((status=="PINNED_BYTES")==("sha256" in n),"Only pinned sources carry a digest")
   # A user's words are pinned or quoted, never read from a document that can change.
   require(n["authority"]!="USER_PRIMARY" or status!="LIVE_PATH","User source must be immutable")
   if "freshnessSeconds" in n:
    require(n["sourceKind"]=="LIVE_OBSERVATION" and n["sourceStatus"]=="POINT_IN_TIME" and
            type(n["freshnessSeconds"]) is int and n["freshnessSeconds"]>0,
            "Freshness applies only to a point-in-time observation")
   registry_fields = {field for field in ("registryRepository", "mainModuleRevision") if field in n}
   if registry_fields:
    require(registry_fields == {"registryRepository", "mainModuleRevision"} and
            n.get("sourceKind") == "LIVE_OBSERVATION" and n.get("sourceStatus") == "POINT_IN_TIME" and
            isinstance(n["registryRepository"],str) and re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~!$&'()*+,;=:@%/-]+",n["registryRepository"]) and
            isinstance(n["mainModuleRevision"],str) and re.fullmatch(r"[a-f0-9]{40}",n["mainModuleRevision"]),
            "Repository pin observation contract")
   retained_present = [field for field in RETAINED_CAPACITY_FIELDS if field in n]
   if retained_present:
    require(set(retained_present) == set(RETAINED_CAPACITY_FIELDS),
            "Retained capacity fields require one complete retained-capacity observation")
    require(n.get("sourceKind") == "LIVE_OBSERVATION" and n.get("sourceStatus") == "POINT_IN_TIME" and
            n.get("freshnessSeconds") == 300, "Retained capacity needs the five-minute live census TTL")
    require(all(type(n[field]) is int and n[field] >= 0 for field in RETAINED_CAPACITY_FIELDS),
            "Retained capacity values must be nonnegative integers")
    used = n["retainedBytes"] + n["reservedBytes"] + n["requestBytes"]
    require(n["reclaimShortfallBytes"] == max(0, used - n["retainedLimitBytes"]),
            "Retained capacity reclaim shortfall differs")
  if kind=="CompetencyQuestion":
   q=n.get("sparql","")
   require("SELECT" in q and not re.search(r"\b(SERVICE|FROM|LOAD|INSERT|DELETE|CREATE|CLEAR|DROP|MOVE|COPY|ADD)\b",q,re.I),"Read-only bounded SELECT required")
   require(isinstance(n.get("expectedIds"),list) and set(n["expectedIds"])<=nodes.keys(),"Question answers")
 diagnosis_profile="BlockerDiagnosis" in context
 resolution_profile={"ResolutionPath","ResolutionStep"} <= set(context)
 handoff_profile="RepositoryHandoff" in context
 require(("ResolutionPath" in context)==("ResolutionStep" in context),"Resolution context is incomplete")
 require(handoff_profile or not any(n["type"]=="RepositoryHandoff" for n in rows),"Repository handoff context missing")
 if not diagnosis_profile:
  require(not any(n["type"]=="BlockerDiagnosis" or "verificationGaps" in n or "historicalBlockers" in n for n in rows),
          "Diagnosis context missing")
 observed=status_check(rows,nodes,plan,used_sources,diagnosis_profile)
 if resolution_profile:
  resolution_check(rows,nodes,observed,used_sources)
 else:
  require(not any(n["type"] in {"ResolutionPath","ResolutionStep"} for n in rows),"Resolution context missing")
 assessment_check(rows,nodes,context,used_sources)
 if not __package__ and str(ROOT) not in sys.path:sys.path.insert(0,str(ROOT))
 from scripts import development_focus
 development_focus.validate(nodes,context,used_sources)
 require({n["id"] for n in rows if n["type"]=="SourceArtifact"}==used_sources,"Unused source")
 return nodes

def assessment_check(rows, nodes, context, used_sources):
 """Validate advice after the underlying owner states and proofs have been checked."""
 assessed=set()
 for n in (row for row in rows if row["type"]=="ResolutionAssessment"):
  target=n.get("assesses")
  require(isinstance(target,str) and target in nodes and nodes[target]["type"] in {"Blocker","RepositoryHandoff"},
          "Assessment needs a blocker or repository handoff")
  require(context.get("ResolutionAssessment")=="dp:ResolutionAssessment" and
          context.get("assesses")=={"@id":"dp:assesses","@type":"@id"} and
          context.get("guidance")=={"@id":"rdfs:seeAlso","@type":"@id"}, "Assessment IRI context")
  require(target not in assessed,"Duplicate assessment of one target");assessed.add(target)
  levels={"EASY","MODERATE","HARD"}
  require(n.get("checkDifficulty") in levels and n.get("closureDifficulty") in levels|{"USER_DECISION"},
          "Invalid assessment difficulty")
  require(n["closureDifficulty"]!="USER_DECISION" or nodes[target].get("needsUserDecision") is True,
          "Decision-only rating requires a user decision")
  require(isinstance(n.get("asOf"),str) and date.fromisoformat(n["asOf"]).isoformat()==n["asOf"] and
          isinstance(n.get("attributedTo"),str) and isinstance(n.get("evidence"),list) and n["evidence"] and
          all(isinstance(n.get(k),str) and n[k].strip() for k in ("nextCheck","reason","recheckWhen")), "Assessment provenance or rationale")
  require(all(nodes[uid].get("observedOn",n["asOf"])<=n["asOf"] for uid in n["evidence"]),
          "Assessment cites evidence from after its date")
  urls=n.get("guidance")
  require(isinstance(urls,list) and urls and all(isinstance(u,str) and urlsplit(u).scheme=="https" and
          urlsplit(u).hostname and not any(c.isspace() for c in u) for u in urls) and len(set(urls))==len(urls),
          "Assessment needs distinct HTTPS guidance sources")
  used_sources.update(n["evidence"])

def status_check(rows, nodes, plan, used_sources, diagnosis_profile):
 """Observed state stays beside the plan: it never edits a work's PLANNED status or its acceptance."""
 observed={}
 for n in rows:
  kind=n["type"]
  if kind=="SourceArtifact" and n["sourceKind"]=="LIVE_OBSERVATION":
   # A point-in-time reading names its command and day; it is not re-readable bytes.
   require(n["sourceStatus"]=="POINT_IN_TIME" and "path" not in n and all(isinstance(n.get(p),str) and n[p].strip() for p in ("command","result")),"Point-in-time observation")
   require(re.fullmatch(r"\d{4}-\d{2}-\d{2}",n.get("observedOn","")),"Observation day")
  elif kind=="SourceArtifact":
   require(not {"command","result","observedOn"}&set(n) and n["sourceStatus"]!="POINT_IN_TIME","Only a live observation is point-in-time")
  if kind in {"StatusObservation","Blocker","BlockerDiagnosis","RouteOption"}:
   require(n.get("attributedTo"),"Unattributed "+kind)
  if kind=="StatusObservation":
   target=n.get("observes")
   require(target in nodes and nodes[target]["type"] in {"WorkItem","Plan"},"Dangling or reversed observes")
   require(target not in observed,"More than one current observation: "+target);observed[target]=n
   require(n.get("progress") in PROGRESS,"Unproven completion: "+n["id"])
   require(re.fullmatch(r"\d{4}-\d{2}-\d{2}",n.get("observedOn","")) and n.get("summary") and n.get("evidence"),"Observation day/summary/evidence")
   for field in ("blockedBy","verificationGaps","historicalBlockers"):
    require(isinstance(n.get(field,[]),list),"Observation blockers")
   current=set(n["blockedBy"]);gaps=set(n.get("verificationGaps",[]));historical=set(n.get("historicalBlockers",[]))
   require(not (current&gaps or current&historical or gaps&historical),"Observation blocker scope overlaps")
   require((n["progress"]=="BLOCKED")<=bool(n["blockedBy"]),"Blocked without a blocker: "+n["id"])
   used_sources.update(n["evidence"])
  if kind=="Blocker":
   require(n.get("blockerKind") in BLOCKER_KINDS and isinstance(n.get("needsUserDecision"),bool),"Blocker kind")
   require(n["blockerKind"]!="USER_DECISION" or n["needsUserDecision"],"User decision blocker must wait for the user")
   require(n.get("actor") and n.get("evidence") and n.get("detail"),"Blocker actor/evidence/detail")
   used_sources.update(n["evidence"])
  if kind=="BlockerDiagnosis":
   blocker=n.get("diagnoses")
   require(isinstance(blocker,str) and blocker in nodes and nodes[blocker]["type"]=="Blocker","Diagnosis blocker")
   basis=n.get("basisKind");scope=n.get("timeScope")
   require(basis in BASIS_KINDS and scope in TIME_SCOPES,"Diagnosis basis or time scope")
   require(re.fullmatch(r"\d{4}-\d{2}-\d{2}",n.get("asOf","")),"Diagnosis day")
   as_of=date.fromisoformat(n["asOf"])
   for field in ("affectedOperation","symptom","nextCheck","clearWhen"):
    require(isinstance(n.get(field),str) and n[field].strip(),"Diagnosis "+field)
   require(isinstance(n.get("evidence"),list) and n["evidence"],"Diagnosis evidence")
   require(set(n["evidence"])<=set(nodes[blocker]["evidence"]),"Diagnosis evidence must be blocker evidence")
   require(all(date.fromisoformat(nodes[k]["observedOn"])<=as_of for k in n["evidence"] if "observedOn" in nodes[k]),
           "Diagnosis cites a later observation")
   mechanism=n.get("mechanism");comparison=n.get("comparisonEvidence")
   if basis=="REPRODUCED":
    require(isinstance(mechanism,str) and mechanism.strip() and comparison in n["evidence"],"Reproduced diagnosis needs mechanism and comparison")
    sample=nodes[comparison]
    if "comparedRequests" in sample:
     require(sample["originalMatches"]==sample["metadataControlMatches"]==sample["comparedRequests"]
             and sample["runnerChangeMatches"]<sample["originalMatches"],"Binding comparison does not isolate runner change")
   else:
    require("mechanism" not in n and "comparisonEvidence" not in n,"Only reproduced diagnosis carries mechanism")
   require((basis=="DECISION_REQUIRED")==nodes[blocker]["needsUserDecision"],"Decision diagnosis must match blocker")
   used_sources.update(n["evidence"])
  if kind=="RouteOption":
   require(n.get("optionStatus") in OPTION_STATUS and n.get("forWork") and n.get("addresses") and n.get("reason") and n.get("host"),"Route option")
   conflicts=n.get("conflictsWith",[])
   for s in conflicts:
    require(nodes[s]["authority"]=="USER_PRIMARY" or nodes[s]["sourceKind"]=="RECORD_WITH_USER_QUOTE","Conflict must point at a user decision")
   # Recommending what undoes the user's own decision is the mistake this check exists for.
   require(not (conflicts and n["optionStatus"]=="RECOMMENDED"),"Recommended option conflicts with a user decision: "+n["id"])
   decided=n.get("decidedBy",[])
   # Only the user's own words choose a route; an AI record cannot.
   require(all(nodes[s]["authority"]=="USER_PRIMARY" for s in decided),"Route decided without the user's words: "+n["id"])
   used_sources.update(conflicts);used_sources.update(decided)
 works={n["id"] for n in rows if n["type"]=="WorkItem"}
 require(set(observed)==works|{plan["id"]},"Status coverage")
 blockers={n["id"] for n in rows if n["type"]=="Blocker"}
 diagnosis_rows=[n for n in rows if n["type"]=="BlockerDiagnosis"]
 diagnoses={n["diagnoses"]:n for n in diagnosis_rows}
 if diagnosis_profile:
  require(set(diagnoses)==blockers and len(diagnosis_rows)==len(blockers),"Every blocker needs one diagnosis")
 cited={b for n in observed.values() for field in ("blockedBy","verificationGaps","historicalBlockers") for b in n.get(field,[])}|{b for n in rows if n["type"]=="RouteOption" for b in n["addresses"]}
 require(blockers==cited,"Unused blocker")
 for option in (n for n in rows if n["type"]=="RouteOption"):
  scope=observed[option["forWork"]]
  known={uid for field in ("blockedBy","verificationGaps","historicalBlockers") for uid in scope.get(field,[])}
  require(set(option["addresses"])<=known,"Option addresses a blocker its work does not have: "+option["id"])
 for observation in (observed.values() if diagnosis_profile else ()):
  for blocker in observation["blockedBy"]:
   require(diagnoses[blocker]["timeScope"]=="AS_OF_RECORD","Current blocker must have current diagnosis")
  for blocker in observation.get("verificationGaps",[]):
   require(diagnoses[blocker]["basisKind"]=="EVIDENCE_GAP" and diagnoses[blocker]["timeScope"]=="AS_OF_RECORD","Verification gap diagnosis")
  for blocker in observation.get("historicalBlockers",[]):
   require(diagnoses[blocker]["timeScope"]=="HISTORICAL_ONLY","Historical blocker diagnosis")
 for work in works:
  recommended=[n for n in rows if n["type"]=="RouteOption" and n["forWork"]==work and n["optionStatus"]=="RECOMMENDED"]
  require(len(recommended)<=1,"More than one recommended option: "+work)
  require(len([n for n in rows if n["type"]=="RouteOption" and n["forWork"]==work and n.get("decidedBy")])<=1,"More than one decided option: "+work)
 return observed

def resolution_check(rows, nodes, observed, used_sources):
 """Every current obstacle has an owner-scoped, evidence-backed route to a bounded next action."""
 paths=[n for n in rows if n["type"]=="ResolutionPath"]
 steps={n["id"]:n for n in rows if n["type"]=="ResolutionStep"}
 require(paths and steps,"Resolution profile needs paths and steps")
 current={}
 for work, observation in observed.items():
  if nodes[work]["type"]!="WorkItem":continue
  current[work]=set(observation.get("blockedBy",[]))|set(observation.get("verificationGaps",[]))
 path_by_pair=set()
 goal_steps=set()
 for path in paths:
  work=path.get("forWork")
  addresses=path.get("addresses")
  path_state=path.get("pathState","ACTIVE")
  require(isinstance(work,str) and work in current and isinstance(addresses,list) and addresses,
          "Resolution path scope")
  require(path_state in PATH_STATES,"Resolution path state")
  known=current[work]|set(observed[work].get("historicalBlockers",[]))
  require(set(addresses)<=known,"Resolution path addresses unrelated blocker")
  require(isinstance(path.get("goalStep"),str) and path["goalStep"] in steps and
          isinstance(path.get("evidence"),list) and path["evidence"] and
          isinstance(path.get("attributedTo"),str),"Resolution path contract")
  if path_state=="ACTIVE":
   require(set(addresses)<=current[work],"Active resolution path addresses historical blocker")
   require(steps[path["goalStep"]]["stepState"]!="EXHAUSTED","Active resolution path targets an exhausted step")
   for blocker in addresses:
    path_by_pair.add((work,blocker))
  else:
   require(set(addresses)<=set(observed[work].get("historicalBlockers",[])) and
           steps[path["goalStep"]]["stepState"] in {"VERIFIED","EXHAUSTED"},
           "Historical path needs a historical blocker and a recorded terminal outcome")
  goal_steps.add(path["goalStep"]);used_sources.update(path["evidence"])
 for work, blockers in current.items():
  require(all((work,blocker) in path_by_pair for blocker in blockers),"Current blocker lacks resolution path")
 active=set()
 decisions_in_scope={}
 def visit_step(uid):
  require(uid not in active,"Resolution dependency cycle")
  if uid in decisions_in_scope:return
  active.add(uid);step=steps[uid]
  owner=step.get("assignedTo")
  kind,state=step.get("stepKind"),step.get("stepState")
  if "resumeProbe" in step:
   require(kind=="TECHNICAL" and RESUME_PROBES.get(uid)==(step["resumeProbe"], owner),
           "Unexpected resolution resume probe")
  require(isinstance(owner,str) and owner in nodes and nodes[owner]["type"]=="Owner","Resolution step owner")
  require(kind in RESOLUTION_KINDS and state in RESOLUTION_STATES,"Resolution step kind or state")
  require(isinstance(step.get("requiresStep",[]),list) and
          isinstance(step.get("completion"),str) and step["completion"].strip() and
          isinstance(step.get("evidence"),list) and step["evidence"] and
          isinstance(step.get("attributedTo"),str),"Resolution step contract")
  require(not (kind=="TECHNICAL" and state=="WAITING_USER"),"Technical resolution step waits for user")
  require(kind!="USER_DECISION" or state in {"WAITING_USER","VERIFIED"},"User decision resolution state")
  require(not (kind=="USER_DECISION" and state=="EXHAUSTED"),"User decision cannot be exhausted")
  if kind=="USER_DECISION":
   require(isinstance(step.get("decisionFor"),list) and step["decisionFor"],"Missing decision scope")
  else: require("decisionFor" not in step,"Technical step cannot grant a decision")
  proof=step.get("proof")
  if state in {"VERIFIED","EXHAUSTED"}:
   require(proof in step["evidence"],"Verified resolution step proof")
   source=nodes[proof]
   if uid==NS+"resolution-step:d04-owner-route" and state=="VERIFIED":
    require(source.get("ownerStatusVerified") is True and source.get("runId")=="d04-test-credit-20261126-01",
            "D04 owner recovery needs verified native status for its campaign")
   if kind=="USER_DECISION":
    require(source["authority"]=="USER_PRIMARY","Verified user decision lacks user proof")
   else:
    require(source["authority"]!="USER_PRIMARY" and
            (source["sourceKind"]=="LIVE_OBSERVATION" or source["sourceStatus"]=="PINNED_BYTES"),
            "Verified technical step lacks observation or fixed proof")
  else: require("proof" not in step,"Unverified resolution step proof")
  dependencies=step.get("requiresStep",[])
  for dependency in dependencies:
   require(dependency in steps,"Resolution step dependency")
   if state=="VERIFIED":require(steps[dependency].get("stepState")=="VERIFIED","Verified resolution predecessor")
   visit_step(dependency)
  active.remove(uid)
  decisions_in_scope[uid]=set(step.get("decisionFor",[])).union(*(decisions_in_scope[dep] for dep in dependencies))
  used_sources.update(step["evidence"])
 for goal in goal_steps:visit_step(goal)
 require(set(decisions_in_scope)==set(steps),"Unreachable resolution step")
 for path in paths:
  needed={b for b in path["addresses"] if nodes[b]["needsUserDecision"]}
  require(needed <= decisions_in_scope[path["goalStep"]],"Decision blocker lacks a decision for its scope")

def verify_sources(model, root=ROOT):
 """Compare pinned bytes and live paths with the working tree."""
 nodes=model_check(model)
 from scripts import development_focus
 bindings=development_focus.binding_groups(nodes)
 pinned=live=0
 for n in nodes.values():
  if n["type"]=="SourceArtifact" and n["sourceKind"]!="OWNER_REVIEW" and n["sourceStatus"] not in {"INLINE_QUOTE","POINT_IN_TIME"}:
   target=root/n["path"]
   if n["sourceStatus"]=="PINNED_BYTES":
    raw=target.read_bytes()
    require(len(raw)==n["bytes"] and hashlib.sha256(raw).hexdigest()==n["sha256"],"Source bytes changed: "+n["path"])
    if n["id"] in bindings:development_focus.match_bindings(raw,bindings[n["id"]])
    pinned+=1
   else:
    require(target.is_file(),"Source missing: "+n["path"]);live+=1
  if n["type"]=="WorkItem":
   for path in n["targetPaths"]:
    require(not Path(path).is_absolute() and (root/path).is_file(),"Target missing: "+path)
 return {"pinned":pinned,"live":live}
def delegated_work(nodes, root):
 """Resolve each delegation in its owner graph. Retain original IDs, owners and file revision."""
 graphs = {}
 result = {}
 for ref in (n for n in nodes.values() if n["type"] == "ExistingWork"):
  path = Path(ref["graphPath"])
  require(not path.is_absolute() and ".." not in path.parts, "Delegated graph path")
  if path not in graphs:
   raw = (root / path).read_bytes()
   external = json.loads(raw, object_pairs_hook=unique_object)["@graph"]
   index = {row["id"]:row for row in external}
   require(len(index) == len(external), "Duplicate delegated graph identity")
   graphs[path] = index, hashlib.sha256(raw).hexdigest()
  other, revision = graphs[path]
  owner_plan = other.get(ref["externalPlan"], {})
  require("Plan" in kinds(owner_plan), "Delegated plan missing: " + ref["externalPlan"])
  # The mobility plan enumerates members. The memory plan scopes its work to a
  # single plan document; multiple plans without explicit membership are ambiguous.
  members = owner_plan.get("workItems")
  if members is None:
   require(sum("Plan" in kinds(n) for n in other.values()) == 1, "Ambiguous delegated plan membership")
  else:
   require(isinstance(members, list) and all(isinstance(uid, str) for uid in members), "Delegated plan membership list")
  works = []
  for uid in ref["externalIds"]:
   work = other.get(uid, {})
   require("WorkItem" in kinds(work) and (members is None or uid in members), "Delegated work missing: " + uid)
   works.append({key:work[key] for key in ("id", "label", "assignedTo", "dependsOn")})
  result[ref["id"]] = {"label":ref["label"], "graphPath":ref["graphPath"], "graphSha256":revision,
                       "externalPlan":ref["externalPlan"], "identityMerge":ref["identityMerge"], "workItems":works}
 return result


def verify_delegations(model, root=ROOT):
 return sum(len(ref["workItems"]) for ref in delegated_work(model_check(model), root).values())

def verify_roles(model, root=ROOT):
 """Every work in a referenced plan edits only paths of its own owner's role.

 Collaborators are consulted, not writers, so they never widen a work's paths.
 """
 nodes=model_check(model)
 roles={n["owner"]:n for n in nodes.values() if n["type"]=="RoleBoundary"}
 path_role={p:r for r in roles.values() for p in r.get("ownsPaths",[])}
 for r in roles.values():require((root/r["checkout"]).is_dir(),"Role checkout missing: "+r["checkout"])
 works=paths=0
 for graph in sorted({n["graphPath"] for n in nodes.values() if n["type"]=="ExistingWork"}):
  other=[row for row in json.loads((root/graph).read_bytes())["@graph"] if isinstance(row,dict) and "id" in row]
  for row in other:
   if "RuntimePath" not in kinds(row):continue
   role=path_role.get(row["id"]);require(role is not None,"Path without a role: "+row["id"])
   require((root/role["checkout"]/row["path"]).is_file(),"Owned path missing: "+row["id"]);paths+=1
  for row in other:
   if "WorkItem" not in kinds(row):continue
   owner=row.get("assignedTo");require(owner in roles,"Work without a role: "+row["id"])
   for target in row.get("targets",[]):
    require(target in path_role,"Path without a role: "+target)
    require(path_role[target]["owner"]==owner,"Role boundary: "+row["id"]+" ("+roles[owner]["label"]+") targets "+target+" ("+path_role[target]["label"]+")")
   works+=1
 return {"roles":len(roles),"externalWorks":works,"externalPaths":paths,"hohCounterpart":hoh_counterpart(nodes,root)}
HOH_GRAPH="graph/omc-boundary.jsonld"
def committed(checkout, name):
 """The counterpart file on local main and on origin/main ({ref: bytes or None}); None without a checkout."""
 import subprocess
 if not (checkout/".git").exists():return None
 out={}
 for ref in ("main","origin/main"):
  try:out[ref]=subprocess.run(["git","show",ref+":"+name],cwd=checkout,capture_output=True,check=True,timeout=20).stdout
  except (OSError,subprocess.SubprocessError):out[ref]=None
 return out
def published(checkout, name):
 """Local main first (the user does not push every commit), else origin/main; with the ref used."""
 refs=committed(checkout,name)
 if not refs:return None,None
 ref=next((r for r in ("main","origin/main") if refs[r] is not None),None)
 return (ref,refs[ref]) if ref else (None,None)
def compare_counterpart(nodes, hoh_graph):
 """HOH's graph must state both roles exactly as this plan does."""
 hoh={n["@id"]:n for n in json.loads(hoh_graph)["@graph"]}
 for key in ("hoh","omc"):
  theirs=hoh.get("urn:hoh:omc-boundary/role/"+key);ours=nodes[NS+"role:"+key]
  require(theirs is not None and theirs.get("b:counterpart",{}).get("@id")==ours["id"],"HOH role missing: "+key)
  require(theirs["b:responsibilities"]==ours["responsibilities"] and theirs["b:excludes"]==ours["excludes"],"HOH and OMC disagree on role: "+key)
def hoh_counterpart(nodes, root=ROOT):
 checkout=root/nodes[NS+"role:hoh"]["checkout"];result={}
 ref,graph=published(checkout,HOH_GRAPH)
 if graph is None:result["roles"]="NOT_HYDRATED"
 else:
  compare_counterpart(nodes,graph);result.update(roles="MATCH",ref=ref)
  # A match against local main is local only until origin publishes the same graph.
  result["publication"]="SAME_AS_ORIGIN" if committed(checkout,HOH_GRAPH).get("origin/main")==graph else "LOCAL_DIFFERS_FROM_ORIGIN"
 # The shared cross-repository commit hook was removed by the user's decision of 2026-11-22.
 return result
def dataset(model):
 from rdflib import Graph
 model_check(model)
 # No remote contexts, imports or SPARQL SERVICE are accepted by model_check.
 return Graph().parse(data=json.dumps(model),format="json-ld")
def shape_check(data, shapes=ROOT/SHAPES, *, diagnosis_profile=True, resolution_profile=True, handoff_profile=True, terminal_profile=True):
 from rdflib import Graph,URIRef,RDF
 from rdflib.namespace import SH
 from pyshacl import validate
 schema=Graph().parse(shapes,format="turtle")
 targets={name:len(set(data.subjects(RDF.type,URIRef(iri)))) for name,iri in (("work",MP+"WorkItem"),("implementation",VOCAB+"ImplementationUnit"),("definition",VOCAB+"DefinitionElement"),("existing",VOCAB+"ExistingWork"),("role",VOCAB+"RoleBoundary"),
  ("observation",VOCAB+"StatusObservation"),("blocker",VOCAB+"Blocker"),("diagnosis",VOCAB+"BlockerDiagnosis"),("resolutionPath",VOCAB+"ResolutionPath"),("resolutionStep",VOCAB+"ResolutionStep"),("option",VOCAB+"RouteOption"))}
 if terminal_profile:
  targets["terminalPlan"]=len(set(data.subjects(RDF.type,URIRef(MP+"Plan"))))
 else:
  schema.remove((URIRef(VOCAB+"TerminalOutputShape"),SH.targetClass,URIRef(MP+"Plan")))
 for name,kind in (("verificationPlan","VerificationPlan"),("verificationCheck","VerificationCheck")):
  count=len(set(data.subjects(RDF.type,URIRef(VOCAB+kind))))
  if count:targets[name]=count
 assessment_count=len(set(data.subjects(RDF.type,URIRef(VOCAB+"ResolutionAssessment"))))
 if assessment_count:targets["assessment"]=assessment_count
 if not diagnosis_profile:
  # Earlier snapshots had blocker records without a diagnosis contract.
  targets.pop("diagnosis")
  schema.remove((URIRef(VOCAB+"DiagnosisCoverageShape"),SH.targetClass,URIRef(VOCAB+"Blocker")))
 if not resolution_profile:
  targets.pop("resolutionPath");targets.pop("resolutionStep")
  schema.remove((URIRef(VOCAB+"ResolutionCoverageShape"),SH.targetClass,URIRef(MP+"WorkItem")))
 if handoff_profile:
  targets["handoff"]=len(set(data.subjects(RDF.type,URIRef(VOCAB+"RepositoryHandoff"))))
 if any(data.triples((None,URIRef(VOCAB+"continuationPolicy"),None))):
  for key,kind in (("continuationPolicy","ContinuationPolicy"),("loopTransition","LoopTransition")):
   targets[key]=len(set(data.subjects(RDF.type,URIRef(VOCAB+kind))))
 require(all(targets.values()),"SHACL target coverage")
 conforms,_,report=validate(data,shacl_graph=schema,inference="none",advanced=False,do_owl_imports=False)
 return {"conforms":bool(conforms),"targets":targets,"triples":len(data),"report":str(report) if not conforms else None}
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
def acceptance(model, name=None, root=ROOT, *, prepare_updates=False):
 """Recheck delivered outputs against their scoped criteria and current source bytes."""
 if __package__:
  from . import graph_checks, omc_definitions
 else:
  sys.path.insert(0,str(ROOT))
  from scripts import graph_checks, omc_definitions
 nodes=model_check(model)
 works=sorted((row for row in nodes.values() if row["type"]=="WorkItem"), key=lambda w:w["ordinal"])
 if name is not None:
  works=[work for work in works if name in (work["id"],work["id"].removeprefix(NS))]
  require(works,"Unknown work item: "+name)
 if not __package__:sys.path.insert(0,str(ROOT))
 from scripts.development_owner_review import read_review
 evaluated={}
 def evaluate(work):
  if work["id"] in evaluated:return evaluated[work["id"]]
  criterion=nodes[work["acceptance"]]
  row={"work":work["id"],"criterion":criterion["id"],"condition":criterion["successCondition"],
       "state":criterion["status"]}
  if criterion["status"]=="OWNER_ACCEPTED":
   try:
    require(criterion["reviewContractSha256"]==review_contract_digest(work,nodes[work["expectsOutput"]],criterion),
            "Reviewed owner requirements changed")
    inputs={}
    for dep in work["dependsOn"]:
     parent=evaluate(nodes[dep])
     require(parent["state"] in {"OWNER_ACCEPTED","LOCAL_PROPOSAL_VERIFIED"},"Upstream acceptance is pending")
     inputs[nodes[dep]["expectsOutput"]]=parent["sha256"]
    row.update(read_review(root,nodes,work,criterion,inputs))
   except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as error:
    if not prepare_updates:raise ValueError("Unverified owner acceptance: "+str(error)) from error
    row.update(state="REVIEW_REQUIRED",recordedState="OWNER_ACCEPTED",previousProof=criterion["proof"],
               reason="OWNER_REVIEW_UNVERIFIED",detail=str(error)[:240])
  elif criterion["status"]=="LOCAL_PROPOSAL_VERIFIED":
   source=nodes[criterion["proof"]]
   raw=graph_checks.source_bytes(root,source)
   packet=json.loads(raw,object_pairs_hook=unique_object)
   output=nodes[work["expectsOutput"]]
   require(isinstance(packet,dict) and set(output["requiredFields"])<=packet.keys(),
           "Delivered proposal lacks a required output field")
   expected=omc_definitions.proposal(omc_definitions.load(root),root,plan_model=model)
   if packet!=expected and prepare_updates:
    row.update(state="REVIEW_REQUIRED",recordedState=criterion["status"],previousProof=source["id"],
               path=source["path"],reason="DELIVERED_PROPOSAL_CHANGED",candidateOutput=expected)
    evaluated[work["id"]]=row
    return row
   require(packet==expected,"Delivered proposal differs from the validated sources, manifest or decisions")
   row.update(proof=source["id"],path=source["path"],sha256=source["sha256"],
              pendingDecisions=[decision["step"] for decision in packet["unresolved_items"]],
              recordedDecisions=[decision["step"] for decision in packet["recorded_decisions"]])
  evaluated[work["id"]]=row
  return row
 return {"scope":"WORK_OUTPUT_CRITERIA","runtimeEffects":False,"items":[evaluate(w) for w in works]}


def check(model, root=ROOT):
 nodes=model_check(model);shapes=shape_check(
  dataset(model),diagnosis_profile="BlockerDiagnosis" in model["@context"],
  resolution_profile={"ResolutionPath","ResolutionStep"} <= set(model["@context"]),
  handoff_profile="RepositoryHandoff" in model["@context"],terminal_profile="terminalOutputs" in model["@context"])
 require(shapes["conforms"],shapes["report"])
 return {"status":"PASS","scope":"LOCAL_PLAN_STRUCTURE_RDF_SHACL_EXACT_QUERY_ANSWERS_SOURCE_BYTES_DELEGATED_UIDS_ROLE_PATHS_AND_RECORDED_STATUS; observations are not re-read live","nodes":len(nodes),"shacl":shapes,
  "questions":len(questions(model)),"sources":verify_sources(model,root),
  "verifiedOutputs":[row["work"] for row in acceptance(model,root=root)["items"] if row["state"] in {"LOCAL_PROPOSAL_VERIFIED","OWNER_ACCEPTED"}],
  "delegatedWork":verify_delegations(model,root),"roles":verify_roles(model,root),"execution":"NOT_STARTED","runtimeEffects":False}
def status(model):
 """Each work's recorded observation, its blockers and the D05 route options, without re-measuring."""
 nodes=model_check(model);rows=[]
 for n in sorted((n for n in nodes.values() if n["type"]=="StatusObservation"),key=lambda n:nodes[n["observes"]].get("ordinal",99)):
  target=nodes[n["observes"]]
  rows.append({"work":target["id"],"label":target["label"],"progress":n["progress"],"observedOn":n["observedOn"],"summary":n["summary"],
   "blockers":[{"id":b,"label":nodes[b]["label"],"kind":nodes[b]["blockerKind"],"needsUserDecision":nodes[b]["needsUserDecision"]} for b in n["blockedBy"]],
   "verificationGaps":n.get("verificationGaps",[]),"historicalBlockers":n.get("historicalBlockers",[]),
   "options":[{"id":o["id"],"label":o["label"],"status":o["optionStatus"],"decidedByUser":bool(o.get("decidedBy")),"reason":o["reason"]} for o in nodes.values() if o["type"]=="RouteOption" and o["forWork"]==target["id"]]})
 return {"scope":"RECORDED_OBSERVATIONS; rerun the cited commands for a current reading","items":rows}

def diagnose(model, name=None):
 """Resolve each scoped blocker back to its diagnosis, clearance test and source records."""
 nodes = model_check(model)
 require("BlockerDiagnosis" in model["@context"], "This plan revision predates recorded diagnoses; use status")
 works = sorted((n for n in nodes.values() if n["type"] == "WorkItem"), key=lambda n: n["ordinal"])
 if name is not None:
  works = [work for work in works if name in (work["id"], work["id"].removeprefix(NS))]
  require(works, "Unknown work item: " + name)
 observations = {n["observes"]: n for n in nodes.values() if n["type"] == "StatusObservation"}
 findings = {n["diagnoses"]: n for n in nodes.values() if n["type"] == "BlockerDiagnosis"}

 def describe(uid):
  blocker = nodes[uid]
  finding = findings[uid]
  owner = nodes[blocker["actor"]]
  row = {"id": uid, "label": blocker["label"], "diagnosis": finding["id"],
         "owner": {"id": owner["id"], "label": owner["label"]},
         "needsUserDecision": blocker["needsUserDecision"], "authority": finding["authority"]}
  for key in ("basisKind", "timeScope", "asOf", "affectedOperation", "symptom", "mechanism",
              "nextCheck", "clearWhen", "comparisonEvidence"):
   if key in finding:
    row[key] = finding[key]
  row["evidence"] = [{key: nodes[src][key] for key in
                      ("id", "label", "sourceStatus", "authority", "observedOn", "path", "locator",
                       "sha256", "command", "result", "quote", *BINDING_COUNTS,
                       *RETAINED_CAPACITY_FIELDS) if key in nodes[src]}
                     for src in finding["evidence"]]
  return row

 items = []
 for work in works:
  observation = observations[work["id"]]
  item = {"work": work["id"], "label": work["label"], "progress": observation["progress"],
          "observationDate": observation["observedOn"]}
  for output, relation in (("blockers", "blockedBy"), ("verificationGaps", "verificationGaps"),
                           ("historicalBlockers", "historicalBlockers")):
   item[output] = [describe(uid) for uid in observation.get(relation, [])]
  items.append(item)
 return {"schema": "omc-blocker-diagnosis/1", "scope": "RECORDED_DIAGNOSES", "items": items}


def resolutions(model, name=None, nodes=None):
 """Project the proposed AND/OR paths and the next actionable steps in a recorded plan."""
 nodes = model_check(model) if nodes is None else nodes
 require("ResolutionPath" in model["@context"], "This plan revision predates resolution paths; use diagnose")
 works = sorted((n for n in nodes.values() if n["type"] == "WorkItem"), key=lambda n: n["ordinal"])
 if name is not None:
  works = [n for n in works if name in (n["id"], n["id"].removeprefix(NS))]
  require(works, "Unknown work item: " + name)
 by_work = {w["id"]: [] for w in works}
 historical_by_work = {w["id"]: [] for w in works}
 steps = {}
 sources = {}
 observations = {n["observes"]: n for n in nodes.values() if n["type"] == "StatusObservation"}
 diagnoses = {n["diagnoses"]: n for n in nodes.values() if n["type"] == "BlockerDiagnosis"}

 def visit(uid, ordered):
  if uid in ordered:
   return
  step = nodes[uid]
  dependencies = step.get("requiresStep", [])
  for dep in dependencies:
   visit(dep, ordered)
  ordered[uid] = None
  if uid in steps:
   return
  owner = nodes[step["assignedTo"]]
  unmet = [dep for dep in dependencies if nodes[dep]["stepState"] != "VERIFIED"]
  steps[uid] = {"label": step["label"], "state": step["stepState"], "kind": step["stepKind"],
                "owner": {"id": owner["id"], "label": owner["label"]}, "requires": dependencies,
                "unmet": unmet, "passCondition": step["completion"], "evidence": step["evidence"]}
  if "decisionFor" in step:
   steps[uid]["decisionFor"] = step["decisionFor"]
  if "proof" in step:
   steps[uid]["proof"] = step["proof"]

 def collect_sources(ids):
  for uid in ids:
   if uid not in sources:
    sources[uid] = source_projection(nodes[uid])

 for path in sorted((n for n in nodes.values() if n["type"] == "ResolutionPath"), key=lambda n: n["id"]):
  if path["forWork"] not in by_work:
   continue
  ordered = {}
  visit(path["goalStep"], ordered)
  path_state = path.get("pathState","ACTIVE")
  frontier = [s for s in ordered if steps[s]["state"] != "VERIFIED" and not steps[s]["unmet"]]
  ready = [s for s in frontier if steps[s]["state"] == "AVAILABLE"]
  waiting = [s for s in frontier if steps[s]["state"] not in {"AVAILABLE","EXHAUSTED"}]
  exhausted = [s for s in frontier if steps[s]["state"] == "EXHAUSTED"]
  row = {"id": path["id"], "label": path["label"], "addresses": path["addresses"], "pathState": path_state,
    "goal": path["goalStep"], "steps": list(ordered), "availableNow": ready, "waitingOn": waiting,
    "exhausted": exhausted, "goalVerified": steps[path["goalStep"]]["state"] == "VERIFIED",
    "evidence": path["evidence"]}
  (by_work if path_state == "ACTIVE" else historical_by_work)[path["forWork"]].append(row)
  collect_sources(path["evidence"])
 for step in steps.values():
  collect_sources(step["evidence"])
 items = []
 for work in works:
  observation = observations[work["id"]]
  paths = by_work[work["id"]]
  conditions = []
  for relation in ("blockedBy", "verificationGaps"):
   for uid in observation.get(relation, []):
    finding = diagnoses[uid]
    conditions.append({"id": uid, "label": nodes[uid]["label"], "relation": relation,
                       "diagnosis": finding["id"], "basisKind": finding["basisKind"],
                       "asOf": finding["asOf"], "clearWhen": finding["clearWhen"],
                       "paths": [p["id"] for p in paths if uid in p["addresses"]]})
  acceptance = nodes[work["acceptance"]]
  if "proof" in acceptance:
   collect_sources([acceptance["proof"]])
  items.append({"work": work["id"], "label": work["label"], "conditions": conditions, "paths": paths,
                "acceptance": {"id": acceptance["id"], "state": acceptance["status"],
                               "condition": acceptance["successCondition"],
                               **({"proof":acceptance["proof"]} if "proof" in acceptance else {})},
                "historicalBlockers": observation.get("historicalBlockers", []),
                "historicalPaths": historical_by_work[work["id"]]})
 active_steps={uid for paths in by_work.values() for path in paths for uid in path["steps"]}
 frontier = {state: [uid for uid, step in steps.items() if uid in active_steps and step["state"] == state and not step["unmet"]]
             for state in ("AVAILABLE", "WAITING_USER", "WAITING_OWNER", "WAITING_RESOURCE")}
 return {"schema": "omc-resolution-paths/1", "scope": "RECORDED_PLAN", "runtimeEffects": False,
         "latestObservationDate": max((s["observedOn"] for s in sources.values() if "observedOn" in s), default=None),
         "frontier": frontier, "items": items, "steps": steps, "sources": sources}

def repository_handoffs(model, related_work=None, nodes=None):
 """Return pending cross-repository graph registration separately from execution paths."""
 nodes = model_check(model) if nodes is None else nodes
 requested = set(related_work) if related_work is not None else None
 rows = []
 for handoff in sorted((node for node in nodes.values() if node["type"] == "RepositoryHandoff"), key=lambda node: node["id"]):
  if handoff["stepState"] == "VERIFIED" or requested is not None and not requested.intersection(handoff["relatedWork"]):
   continue
  rows.append({"id": handoff["id"], "label": handoff["label"], "state": handoff["stepState"],
               "relatedWork": handoff["relatedWork"], "ownerRepository": handoff["ownerRepository"],
               "expectedModuleRevision": handoff["expectedModuleRevision"],
               "completion": handoff["completion"], "evidence": handoff["evidence"]})
 return rows

def remaining(model, name=None):
 """List each unfinished step once while preserving its active-path alternatives."""
 nodes = model_check(model)
 resolved = resolutions(model, name, nodes)
 works = {node["id"]: node for node in nodes.values() if node["type"] == "WorkItem"}
 remaining_steps = {}
 work_items = []

 for item in resolved["items"]:
  work = works[item["work"]]
  paths = []
  for path in item["paths"]:
   step_ids = [uid for uid in path["steps"]
               if resolved["steps"][uid]["state"] not in {"VERIFIED", "EXHAUSTED"}]
   paths.append({"id": path["id"], "label": path["label"], "addresses": path["addresses"],
                 "goal": path["goal"], "stepIds": step_ids})
   for uid in step_ids:
    step = resolved["steps"][uid]
    row = remaining_steps.setdefault(uid, {"id": uid, "label": step["label"], "state": step["state"],
                                            "kind": step["kind"], "owner": step["owner"],
                                            "requires": step["requires"], "unmet": step["unmet"],
                                            "passCondition": step["passCondition"], "evidence": step["evidence"],
                                            "workItems": [], "paths": []})
    if item["work"] not in {value["id"] for value in row["workItems"]}:
     row["workItems"].append({"id": item["work"], "label": item["label"]})
    if path["id"] not in {value["id"] for value in row["paths"]}:
     row["paths"].append({"id": path["id"], "label": path["label"],
                          "addresses": path["addresses"], "goal": path["goal"]})
  conditions = [{"id": condition["id"], "label": condition["label"], "relation": condition["relation"],
                 "clearWhen": condition["clearWhen"], "pathIds": condition["paths"]}
                for condition in item["conditions"]]
  work_items.append({"id": item["work"], "label": item["label"], "dependsOn": work["dependsOn"],
                     "acceptance": item["acceptance"], "conditions": conditions, "paths": paths})

 def readiness(step):
  if step["unmet"]:
   return "WAITING_DEPENDENCY"
  if step["state"] == "AVAILABLE":
   return "READY"
  return step["state"]

 rows = sorted(remaining_steps.values(), key=lambda value: value["id"])
 for row in rows:
  row["readiness"] = readiness(row)
 groups = {state: [row["id"] for row in rows if row["readiness"] == state]
           for state in ("READY", "WAITING_USER", "WAITING_OWNER", "WAITING_RESOURCE", "WAITING_DEPENDENCY")}
 handoffs = repository_handoffs(model, {item["id"] for item in work_items}, nodes)
 source_ids = {source for row in rows for source in row["evidence"]}
 source_ids.update(item["acceptance"]["proof"] for item in work_items if "proof" in item["acceptance"])
 source_ids.update(source for handoff in handoffs for source in handoff["evidence"])
 sources = {uid: source_projection(nodes[uid]) for uid in sorted(source_ids)}
 return {"schema": "omc-development-remaining/1",
         "scope": "RECORDED_PLAN_AND_ACTIVE_RESOLUTION_PATHS; no live execution or authority",
         "runtimeEffects": False, "latestObservationDate": resolved["latestObservationDate"],
         "groups": groups, "workItems": work_items, "steps": rows, "sources": sources,
         "repositoryHandoffs": handoffs}


def development(model):
 """List owner-scoped implementation, measurement and decision work with its contract."""
 nodes=model_check(model)
 observations={row["observes"]:row for row in nodes.values() if row["type"]=="StatusObservation"}
 def source(uid):
  value=nodes[uid]
  result={"id":uid,"label":value["label"],"authority":value["authority"],"status":value["sourceStatus"]}
  for key in ("path","locator","observedOn"):
   if key in value:result[key]=value[key]
  return result
 items=[]
 for work in sorted((row for row in nodes.values() if row["type"]=="WorkItem"),key=lambda row:row["ordinal"]):
  observation=observations[work["id"]]
  if work["userDecision"]!="NONE":category="USER_DECISION"
  elif work["executionClass"]=="MEASUREMENT":category="MEASUREMENT"
  elif work["executionClass"]=="PROPOSAL":category="PROPOSAL"
  else:category="IMPLEMENTATION"
  output,acceptance=nodes[work["expectsOutput"]],nodes[work["acceptance"]]
  owner=nodes[work["assignedTo"]]
  items.append({"id":work["id"],"ordinal":work["ordinal"],"label":work["label"],"category":category,
    "executionClass":work["executionClass"],"owner":{"id":owner["id"],"label":owner["label"],"repository":owner["repository"]},
    "dependsOn":work["dependsOn"],"targetPaths":work["targetPaths"],
    **({"resolutionPaths":[path["id"] for path in nodes.values()
                          if path["type"]=="ResolutionPath" and path["forWork"]==work["id"]]}
       if "ResolutionPath" in model["@context"] else {}),
    "output":{"id":output["id"],"label":output["label"],"requiredFields":output["requiredFields"]},
    "acceptance":{"id":acceptance["id"],"state":acceptance["status"],"successCondition":acceptance["successCondition"],
                  "negativeCases":acceptance["negativeCases"],**({"proof":acceptance["proof"]} if "proof" in acceptance else {})},
    "observation":{"progress":observation["progress"],"observedOn":observation["observedOn"],"summary":observation["summary"]},
    "blockers":[{"id":uid,"label":nodes[uid]["label"],"needsUserDecision":nodes[uid]["needsUserDecision"]} for uid in observation["blockedBy"]],
    "verificationGaps":observation.get("verificationGaps",[]),"historicalBlockers":observation.get("historicalBlockers",[]),
    "sources":[source(uid) for uid in work["evidence"]],
    "implementationUnits":[{"id":uid,"label":nodes[uid]["label"],"status":nodes[uid]["implementationStatus"],
      "targetPaths":nodes[uid]["targetPaths"],"completion":nodes[uid]["completion"],
      "dependsOn":nodes[uid].get("unitDependsOn",[]),"sources":[source(src) for src in nodes[uid]["evidence"]]}
      for uid in work.get("implementationUnits",[])]})
 focus=questions(model,"implementation-focus")[0]["answers"]
 ready=questions(model,"implementation-ready")[0]["answers"]
 return {"schema":"omc-development-list/1","scope":"PLAN_AND_RECORDED_OBSERVATIONS; see each criterion's scoped acceptance state",
  "firstProductImplementation":focus,"implementationReady":ready,
  "implementationUnits":questions(model,"implementation-units")[0]["answers"],"items":items}

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument("command",choices=["check","query","show","status","development","roadmap","triage","focus","diagnose","resolve","remaining","continue","loop","bhgman","acceptance","export"])
 parser.add_argument("name",nargs="?")
 parser.add_argument("--graph",type=Path,default=ROOT/GRAPH)
 parser.add_argument("--probe",action="store_true",help="Read registered owner evidence for the loop frontier")
 parser.add_argument("--wait-seconds",type=int,default=0,help="Watch the development loop for a bounded interval")
 parser.add_argument("--after",type=Path,help="Compare with a prior loop JSON report of the same scope")
 parser.add_argument("--format",choices=["json","mermaid"],help="Output format for the roadmap (default: json)")
 parser.add_argument("--checkpoint",type=Path,help="Persistent whole-plan cursor for continue")
 parser.add_argument("--max-observations",type=int,help="Explicit cumulative observation limit for continue; retained on resume")
 parser.add_argument("--follow",action="store_true",help="Follow local owner evidence until whole-plan completion")
 args=parser.parse_args()
 require(args.format is None or args.command=="roadmap","--format is available for roadmap")
 if args.command=="continue":
  require(args.name is None and args.after is None,"continue resumes the whole plan via --checkpoint")
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts import development_continuation as controller
  path=args.checkpoint or (controller.DEFAULT.with_name("whole-plan-probed.json") if args.probe else controller.DEFAULT)
  require(args.max_observations is None or args.max_observations>0,"Invalid cumulative observation limit")
  if args.follow:
   require(not (args.wait_seconds or args.probe),"--follow watches local evidence; use a bounded --probe round for devices")
   for packet in controller.follow(args.graph,path,observation_limit=args.max_observations):
    print(json.dumps(packet,ensure_ascii=False),flush=True)
  else:
   report=controller.advance(args.graph,path,probe=args.probe,wait_seconds=args.wait_seconds,observation_limit=args.max_observations)
   print(json.dumps(controller.handoff(report,path),ensure_ascii=False,indent=2))
  return 0
 require(not args.follow and args.checkpoint is None and args.max_observations is None,"Continuation options require development continue")
 if args.command in ("loop","bhgman"):
  if args.command=="bhgman":
   require(not (args.wait_seconds or args.after),"Use development loop to watch or resume a cursor")
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts import development_loop
  value=development_loop.run(args.graph,args.name,probe=args.probe,wait_seconds=args.wait_seconds,after=args.after)
  if args.command=="bhgman":value=development_loop.bhgman_work(value)
  print(json.dumps(value,ensure_ascii=False,indent=2));return 0
 require(not (args.probe or args.wait_seconds or args.after),"Loop options require development loop")
 model=load(args.graph)
 if args.command=="check":value=check(model)
 elif args.command=="query":value=questions(model,args.name)
 elif args.command=="status":value=status(model)
 elif args.command=="diagnose":value=diagnose(model,args.name)
 elif args.command=="focus":
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts.development_focus import focus
  value=focus(model,args.name)
 elif args.command=="triage":
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts.development_triage import triage
  value=triage(model,args.name)
 elif args.command=="resolve":value=resolutions(model,args.name)
 elif args.command=="remaining":value=remaining(model,args.name)
 elif args.command=="acceptance":value=acceptance(model,args.name)
 elif args.command=="roadmap":
  require(args.name is None,"roadmap covers the entire plan; use resolve for an individual work item")
  if not __package__:sys.path.insert(0,str(ROOT))
  from scripts.development_roadmap import roadmap, mermaid
  value=roadmap(model)
  if args.format=="mermaid":
   print(mermaid(value));return 0
 elif args.command=="development":value=development(model)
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
