import copy
import hashlib
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_knowledge as knowledge


class RebalanceKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.graph = json.loads((ROOT / "graph/rebalance-knowledge.json").read_text())
        self.contract = json.loads((ROOT / "graph/rebalance-knowledge-contract.json").read_text())

    def test_checked_graph_answers_resource_and_pipeline_questions(self):
        graph = knowledge.load_checked()
        cpu = knowledge.query(graph, resource="cpu")["result"]
        self.assertEqual(cpu["resource"]["uid"], "omc:knowledge:resource:cpu")
        self.assertIn("omc:knowledge:source:quasar", {row["uid"] for row in cpu["research_sources"]})
        pipeline = knowledge.query(graph, question="ai-native-pipeline")["result"]
        self.assertEqual(len(pipeline["roles"]), 4)
        self.assertEqual({row["role"]["uid"] for row in pipeline["roles"]}, {
            "omc:knowledge:role:cost-learner", "omc:knowledge:role:constraint-planner",
            "omc:knowledge:role:owner-executor", "omc:knowledge:role:outcome-loop"})
        for resource in ("cpu", "memory", "gpu", "network"):
            value = knowledge.query(graph, resource=resource)["result"]
            self.assertEqual(value["resource"]["uid"].rsplit(":", 1)[-1], resource)
            self.assertTrue({"omc:knowledge:path:rebalance-memory", "omc:knowledge:path:rebalance-network",
                             "omc:knowledge:path:rebalance-hswm"} <= {row["uid"] for row in value["runtime_paths"]})

    def test_proposer_context_is_compact_fixed_vocabulary_and_advisory(self):
        value = knowledge.proposer_context(knowledge.load_checked())
        raw = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        self.assertLessEqual(len(raw), knowledge.MAX_CONTEXT_BYTES)
        self.assertTrue(value["advisory_only"])
        self.assertEqual(value["hardware_summary"]["knowledge.status"], "ADVISORY_ONLY_NO_AUTOMATIC_PHYSICAL_PLACEMENT")
        self.assertEqual(len(value["hardware_summary"]), 9)
        self.assertIn("HSWM-NOT-CONNECTED", value["hardware_summary"]["knowledge.gaps"])
        self.assertIn("PEAK-MEMORY-LEARNING", value["hardware_summary"]["knowledge.gaps"])
        self.assertNotIn("http", json.dumps(value, sort_keys=True))
        self.assertEqual(knowledge.validate_context(value), value["hardware_summary"])
        broken = copy.deepcopy(value); broken["hardware_summary"]["knowledge.objective"] = "CLUSTER_MAKESPAN"
        with self.assertRaises(knowledge.Refused): knowledge.validate_context(broken)

    def test_validator_rejects_duplicate_endpoint_and_provenance_tampering(self):
        graph = copy.deepcopy(self.graph)
        graph["edges"].append(copy.deepcopy(graph["edges"][0]))
        self.assertTrue(any("Duplicate" in error for error in knowledge.validate(graph, self.contract)))
        graph = copy.deepcopy(self.graph)
        graph["edges"][0]["source_ref"] = "missing"
        self.assertTrue(any("provenance" in error for error in knowledge.validate(graph, self.contract)))
        graph = copy.deepcopy(self.graph)
        graph["edges"][0]["target"] = "missing"
        self.assertTrue(any("Missing edge endpoint" in error for error in knowledge.validate(graph, self.contract)))

    def test_sibling_source_hash_and_symlink_root_fail_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp) / "orbital_motion_cloud"; base.mkdir()
            scripts = base / "scripts"; scripts.mkdir()
            for name in ("rebalance_learning.py", "rebalance.py", "rebalance_broker.py", "rebalance_feedback_loop.py", "rebalance_workload.py",
                         "rebalance_memory.py", "rebalance_network.py", "rebalance_hswm.py", "rebalance_owner_memory.py", "rebalance_link_probe.py", "rebalance_canonical.py",
                         "rebalance_network_probe.py", "rebalance_gpu_owner.py", "rebalance_runtime.py", "rebalance_finalize.py", "rebalance_cycle.py"):
                (scripts / name).write_text("# source present\n")
            (base / "deploy").mkdir()
            (base / "deploy/install_dell_owner.py").write_text("# source present\n")
            sibling = Path(temp) / "THE_GREAT_FLOW"; source = sibling / "data/research-organization/omc-ai-native-design-20261017"
            source.mkdir(parents=True); file = source / "what-is.md"; file.write_text("trusted")
            ledger = sibling / "graph/research-workflow.json"; ledger.parent.mkdir()
            graph, contract = copy.deepcopy(self.graph), copy.deepcopy(self.contract)
            node = next(row for row in graph["nodes"] if row["type"] == "Source")
            node["sha256"] = hashlib.sha256(b"trusted").hexdigest()
            if node["publication_status"] == "OWNER_WORKFLOW_COMPLETE":
                ledger.write_text(json.dumps({"schema": "research-workflow/1", "runs": [{"id": node["owner_work_id"], "state": "COMPLETE", "artifacts": [{"kind": node["owner_artifact_kind"], "authority": "SECONDARY_AI", "source_path": node["path"], "source_sha256": node["sha256"], "commit": node["owner_commit"]}]}]}))
            self.assertEqual(knowledge.validate(graph, contract, base), [])
            file.write_text("changed")
            self.assertTrue(any("Stale source" in error for error in knowledge.validate(graph, contract, base)))
            file.write_text("trusted")
            sibling.rename(Path(temp) / "real-owner")
            sibling.symlink_to(Path(temp) / "real-owner", target_is_directory=True)
            self.assertTrue(any("escapes approved" in error for error in knowledge.validate(graph, contract, base)))

    def test_owner_workflow_publication_requires_matching_ledger_artifact(self):
        graph = copy.deepcopy(self.graph)
        source = next(node for node in graph["nodes"] if node["type"] == "Source")
        source["owner_commit"] = "0" * 40
        self.assertTrue(any("publication pin mismatch" in error for error in knowledge.validate(graph, self.contract)))

    def test_local_draft_source_remains_valid_without_owner_publication_fields(self):
        graph = copy.deepcopy(self.graph)
        source = next(node for node in graph["nodes"] if node["type"] == "Source")
        source["publication_status"] = "LOCAL_RESEARCH_DRAFT_NOT_OWNER_PUBLISHED"
        for field in ("owner_ledger", "owner_work_id", "owner_artifact_kind", "owner_commit"):
            source.pop(field)
        self.assertEqual(knowledge.validate(graph, self.contract), [])

    def test_malformed_records_paths_and_contract_fail_closed(self):
        graph = copy.deepcopy(self.graph)
        graph["nodes"][0]["path"] = "/etc/passwd"
        self.assertTrue(any("Invalid source path" in error for error in knowledge.validate(graph, self.contract)))
        graph = copy.deepcopy(self.graph); graph["nodes"][1] = "not-a-node"
        self.assertTrue(knowledge.validate(graph, self.contract))
        graph = copy.deepcopy(self.graph); graph["nodes"][13]["authority"] = "SOURCE_DOCUMENT"
        self.assertTrue(any("Invalid node authority" in error for error in knowledge.validate(graph, self.contract)))
        contract = copy.deepcopy(self.contract); contract["schema"] = "wrong"
        self.assertTrue(any("contract schema" in error for error in knowledge.validate(self.graph, contract)))
        contract = copy.deepcopy(self.contract); contract["node_types"] = [["Source"]]
        self.assertTrue(any("Invalid contract node_types" in error for error in knowledge.validate(self.graph, contract)))
        graph = copy.deepcopy(self.graph); graph["nodes"][1]["source_refs"] = [["unhashable"]]
        self.assertTrue(any("Missing provenance" in error for error in knowledge.validate(graph, self.contract)))
        graph = copy.deepcopy(self.graph); graph["edges"][0]["type"] = ["CATALOGS"]
        self.assertTrue(any("Unknown predicate" in error for error in knowledge.validate(graph, self.contract)))

    def test_property_graph_projection_uses_native_relation_shape(self):
        projection = knowledge.project(knowledge.load_checked())
        self.assertIn("nodes", projection); self.assertIn("relations", projection)
        self.assertIn("properties", projection["nodes"][0])
        self.assertIn("from_uid", projection["relations"][0])
        self.assertIn("to_uid", projection["relations"][0])
        self.assertIn("source_ref", projection["relations"][0]["properties"])
        properties = projection["relations"][0]["properties"]
        meaning = json.loads(properties["description"])
        self.assertEqual(meaning["provenance"]["source_ref"], properties["source_ref"])
        self.assertEqual(properties["participants"][-1]["role"], "evidence")

    def test_cli_stdout_is_deterministic_property_graph_or_context(self):
        for argv in (("query", "--question", "cpu-trace"), ("project",), ("proposer-context",)):
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(knowledge.main(list(argv)), 0)
            value = json.loads(out.getvalue())
            if argv[0] == "proposer-context":
                self.assertEqual(value["schema"], knowledge.CONTEXT_SCHEMA)
            elif argv[0] == "query":
                self.assertEqual(value["schema"], knowledge.QUERY_SCHEMA)
            else:
                self.assertIn("relations", value)


    def test_growing_owner_ledger_keeps_exact_publication_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'ledger.json'
            wanted={'id':'wanted','state':'COMPLETE','artifacts':[{'commit':'a'*40}]}
            other=[{'id':'other-'+str(n),'description':'x'*3000} for n in range(220)]
            p.write_text(json.dumps({'schema':'research-workflow/1','runs':[wanted,*other]}))
            self.assertGreater(p.stat().st_size,512*1024)
            self.assertEqual(knowledge._owner_runs(p,'wanted'),[wanted])
            # A second matching record is not silently dropped by selective reading.
            p.write_text(json.dumps({'schema':'research-workflow/1','runs':[wanted,*other,wanted]}))
            self.assertEqual(len(knowledge._owner_runs(p,'wanted')),2)

    def test_streamed_owner_ledger_rejects_record_overflow_and_truncation(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'ledger.json'
            for value in [
                json.dumps({'schema':'research-workflow/1','runs':[{'id':'wanted','text':'x'*(knowledge.MAX_OWNER_RECORD_BYTES+1)}]}),
                json.dumps({'schema':'research-workflow/1','runs':[{}]*4097}),
                '{"schema":"research-workflow/1","runs":[{"id":"wanted"}',
                '{"schema":"research-workflow/1","runs":[],}',
                '{\u00a0"schema":"research-workflow/1","runs":[]}',
                '{"schema":"research-workflow/1","runs":[],"runs":[]}',
            ]:
                p.write_text(value)
                with self.assertRaises(knowledge.Refused):knowledge._owner_runs(p,'wanted')
            with p.open('wb') as stream:stream.truncate(knowledge.MAX_OWNER_LEDGER_SCAN_BYTES+1)
            with self.assertRaises(knowledge.Refused):knowledge._owner_runs(p,'wanted')

    def test_owner_ledger_preserves_values_split_at_read_boundaries(self):
        with tempfile.TemporaryDirectory() as directory:
            p=Path(directory)/'ledger.json'
            suffix=',"schema":"research-workflow/1","runs":[{"id":"wanted"}]}'
            for token in ('1.25e3','true','"한글"'):
                prefix='{"version":'
                for offset in (0,1,2):
                    p.write_text(prefix+' '*(16384-len(prefix)-offset)+token+suffix)
                    self.assertEqual(knowledge._owner_runs(p,'wanted'),[{'id':'wanted'}])


if __name__ == "__main__":
    unittest.main()
