import copy
import json
from pathlib import Path
import tempfile
import unittest

from rdflib import Graph, Namespace, URIRef
from pyshacl import validate
from scripts import workload_plan as p

class WorkloadPlanTests(unittest.TestCase):
 def setUp(self):
  self.model=p.load()
 def node(self, suffix):
  return next(n for n in self.model["@graph"] if n["id"]==p.NS+suffix)
 def test_real_plan_has_exact_answers_and_is_not_execution(self):
  result=p.check(self.model,p.ROOT.parent/"THE_GREAT_FLOW/data/research-organization/omc-workload-mobility-20261110/HOW_TO.source")
  self.assertEqual(result["status"],"PASS")
  self.assertEqual(result["shacl"]["workTargets"],10)
  self.assertEqual(result["questions"],9)
  self.assertEqual(result["execution"],"NOT_STARTED")
  self.assertFalse(result["runtimeEffects"])
  self.assertEqual([x["id"] for x in p.questions(self.model,"next")[0]["answers"]],[p.NS+"w01"])
 def test_duplicate_identity_and_reversed_owner_rejected(self):
  self.model["@graph"].append(copy.deepcopy(self.node("w01")))
  with self.assertRaisesRegex(ValueError,"identity"):p.model_check(self.model)
  self.model=p.load();self.node("w01")["assignedTo"]=p.NS+"w02"
  with self.assertRaisesRegex(ValueError,"reversed"):p.model_check(self.model)
 def test_dependency_cycle_and_missing_endpoint_rejected(self):
  self.node("w01")["dependsOn"]=[p.NS+"w07"];self.node("w01")["requiresOutput"]=[p.NS+"output:w07"]
  with self.assertRaisesRegex(ValueError,"cycle"):p.model_check(self.model)
  self.model=p.load();self.node("w01")["targets"]=["urn:omc:absent"]
  with self.assertRaisesRegex(ValueError,"Dangling"):p.model_check(self.model)
 def test_handoff_cannot_omit_predecessor_output(self):
  self.node("w07")["requiresOutput"].pop()
  with self.assertRaisesRegex(ValueError,"handoff"):p.model_check(self.model)
 def test_completion_and_authority_cannot_be_promoted(self):
  for field,value in [("status","VERIFIED"),("authority","USER_PRIMARY")]:
   with self.subTest(field=field):
    model=copy.deepcopy(self.model)
    next(n for n in model["@graph"] if n["id"]==p.NS+"w07")[field]=value
    with self.assertRaises(ValueError):p.model_check(model)
 def test_runtime_effect_and_unknown_replay_rejected(self):
  self.node("plan:20261110")["runtimeEffects"]=True
  with self.assertRaisesRegex(ValueError,"runtime evidence"):p.model_check(self.model)
  self.model=p.load();self.node("failure:unknown")["action"]="RUN_AGAIN_WITH_NEW_ID"
  with self.assertRaisesRegex(ValueError,"reconciled"):p.model_check(self.model)
 def test_product_failure_cannot_trigger_worker_retry(self):
  self.node("failure:product")["nextWork"]=p.NS+"w06"
  with self.assertRaisesRegex(ValueError,"Product failure"):p.model_check(self.model)
 def test_query_must_return_correct_identity_not_just_count(self):
  self.node("question:next")["expectedIds"]=[p.NS+"w02"]
  with self.assertRaisesRegex(ValueError,"Wrong competency answer"):p.questions(self.model,"next")
 def test_source_bytes_not_replaced_with_new_digest(self):
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/"changed.source";path.write_text("changed evidence")
   with self.assertRaisesRegex(ValueError,"bytes changed"):p.verify_source(self.model,path)
 def test_real_shacl_detects_missing_work_owner(self):
  data=p.dataset(self.model)
  data.remove((URIRef(p.NS+"w01"),URIRef(p.MP+"assignedTo"),None))
  ok,_,_=validate(data,shacl_graph=Graph().parse(p.ROOT/p.SHAPES,format="turtle"),inference="none")
  self.assertFalse(ok)
 def test_vacuous_shape_targets_rejected(self):
  shapes=Graph().parse(p.ROOT/p.SHAPES,format="turtle")
  shapes.remove((URIRef(p.VOCAB+"WorkShape"),Namespace("http://www.w3.org/ns/shacl#").targetClass,None))
  with tempfile.TemporaryDirectory() as directory:
   path=Path(directory)/"shapes.ttl";shapes.serialize(path,format="turtle")
   with self.assertRaisesRegex(ValueError,"target missing"):p.shape_check(self.model,path)
 def test_remote_context_and_network_query_rejected(self):
  self.model["@context"]["evil"]="https://example.invalid/context"
  with self.assertRaisesRegex(ValueError,"context"):p.model_check(self.model)
  self.model=p.load();self.node("question:next")["sparql"]="SELECT ?id WHERE { SERVICE <https://example.invalid/> { ?id ?p ?o } }"
  with self.assertRaisesRegex(ValueError,"SELECT"):p.model_check(self.model)
 def test_jsonld_turtle_roundtrip_isomorphic(self):
  from rdflib.compare import isomorphic
  data=p.dataset(self.model)
  self.assertTrue(isomorphic(data,Graph().parse(data=data.serialize(format="turtle"),format="turtle")))

if __name__=="__main__":unittest.main()
