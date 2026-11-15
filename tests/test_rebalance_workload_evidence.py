import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import rebalance_workload_evidence as evidence
from placement import canonical, digest


class WorkloadEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "owner"
        (self.root / "graph").mkdir(parents=True)
        (self.root / "scripts").mkdir()
        (self.root / ".cache/resource-broker/observations").mkdir(parents=True)
        (self.root / ".cache/resource-broker/runner").mkdir(parents=True)
        for name in ("resource_runner.py", "resource_workloads.py"):
            (self.root / "scripts" / name).write_text("# " + name + "\n")
        self.input = Path(self.tmp.name) / "corpus.jsonl"
        text = "hello"
        sha = hashlib.sha256(text.encode()).hexdigest()
        self.docs = [{"uid": "source:a", "source_uri": "omc:/a", "sha256": sha, "size_bytes": 5}]
        self.input.write_bytes(canonical({"uid": "source:a", "source_uri": "omc:/a", "text": text, "sha256": sha}) + b"\n")
        coverage = hashlib.sha256(json.dumps(["source:a", "omc:/a", sha], ensure_ascii=False, separators=(",", ":")).encode() + b"\n").hexdigest()
        self.expected = {"schema": "research-corpus-audit/1", "documents_verified": 1, "unique_source_digests": 1,
                         "characters": 5, "text_bytes": 5, "coverage_sha256": coverage,
                         "scope": "Pinned source byte integrity and corpus coverage, not semantic truth"}
        self.context = {"usl_graph": {"schema": "usl-resource-graph/v1", "resources": []}, "hswm_read_set": {"pin": "x"}}
        self.bundle = {"schema": "omc-rebalance-workload-bundle/1", "workload_uid": "work:corpus", "template": evidence.TEMPLATE,
                       "data_mode": "stream", "input": {"path": str(self.input), "sha256": hashlib.sha256(self.input.read_bytes()).hexdigest(), "size_bytes": self.input.stat().st_size},
                       "semantic_context": self.context, "semantic_context_digest": digest(self.context), "expected_result": self.expected,
                       "source_documents": self.docs}
        self.bundle["bundle_digest"] = digest(self.bundle)
        self.policy = {"schema": "resource-policy/1", "templates": [evidence.TEMPLATE],
                       "limits": {"memory_max_bytes": 10, "memory_high_bytes": 9, "memory_swap_max_bytes": 0,
                                  "cpu_quota_percent": 100, "tasks_max": 16, "runtime_max_seconds": 120}}
        (self.root / "graph/resource-policy.json").write_bytes(canonical(self.policy))
        observation = {"collected_at": "2026-10-16T00:00:00+00:00", "hosts": [
            {"host_uid": "host:dev-01", "observation": {"boot_id": "boot-dev"}},
            {"host_uid": "host:pve", "observation": {"boot_id": "boot-pve"}}],
            "parent_constraints": [{"target_host_uid": "host:dev-01", "owner_host_uid": "host:pve", "target_id": "307",
                                    "source": {"cgroup_path": "/lxc/307", "owner_boot_id": "boot-pve"}}]}
        obs_path = self.root / ".cache/resource-broker/observations/obs.json"
        obs_path.write_bytes(canonical(observation))
        self.observation = observation
        artifact_raw = canonical(self.expected) + b"\n"
        self.artifact = self.root / ".cache/resource-broker/runner/run-a.artifact.json"
        self.artifact.write_bytes(artifact_raw)
        modules = {"resource_workloads.py": hashlib.sha256((self.root / "scripts/resource_workloads.py").read_bytes()).hexdigest()}
        code = hashlib.sha256((self.root / "scripts/resource_runner.py").read_bytes()).hexdigest()
        spec = {"template": evidence.TEMPLATE, "data_mode": "stream", "input": copy.deepcopy(self.bundle["input"]),
                "code_sha256": code, "module_sha256": modules, "limits": copy.deepcopy(self.policy["limits"])}
        spec_sha = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        result = {"template": evidence.TEMPLATE, "validated": True, "result": copy.deepcopy(self.expected), "staging": None,
                  "artifact": {"path": str(self.artifact), "sha256": hashlib.sha256(artifact_raw).hexdigest(), "size_bytes": len(artifact_raw)},
                  "timings_seconds": {"stage": 0.0, "run": 0.1, "total": 0.1}}
        receipt = {"run_id": "run-a", "boot_id": "boot-dev", "code_sha256": code, "spec_sha256": spec_sha, "input": copy.deepcopy(spec["input"]),
                   "sha256": spec["input"]["sha256"], "size_bytes": spec["input"]["size_bytes"], "limits_verified": True,
                   "outcome": "SUCCEEDED", "module_sha256": modules, "invocation_id": "invoke-a", "elapsed_seconds": 0.2,
                   "phase_scope": "Worker gate wait, input integrity, staging and payload; excludes external queue",
                   "phase_seconds": {"wait": 0.01, "stage": 0.0, "run": 0.1, "verify": 0.01}, "workload": result}
        allocation = {"schema": "resource-plan/1", "eligible": True, "uid": "allocation-a", "host_uid": "host:dev-01", "profile_uid": "profile:a",
                      "allocation_scope": "Registered personal CPU template only", "observation_uri": str(obs_path),
                      "observation_uid": "resource-observation:" + hashlib.sha256(canonical(observation)).hexdigest(),
                      "observation_file_sha256": hashlib.sha256(obs_path.read_bytes()).hexdigest(), "observed_at": observation["collected_at"],
                      "domains": [
                          {"uid": "resource:memory:host:dev-01", "host_uid": "host:dev-01", "kind": "os-visible-memory", "requested_memory_bytes": 10, "reserved_bytes": 0, "protected_bytes": 1, "headroom_bytes": 100},
                          {"uid": "resource:memory:host:pve", "host_uid": "host:pve", "kind": "physical-memory", "requested_memory_bytes": 10, "reserved_bytes": 0, "protected_bytes": 1, "headroom_bytes": 100},
                          {"uid": "resource:cgroup:host:dev-01", "host_uid": "host:dev-01", "kind": "cgroup-memory", "requested_memory_bytes": 10, "reserved_bytes": 0, "protected_bytes": 1, "headroom_bytes": 100}]}
        self.job = {"state": "SUCCEEDED", "reservation_active": False, "job_id": "job-a", "run_id": "run-a", "reservation_id": "reservation-a",
                    "policy_sha256": hashlib.sha256(canonical(self.policy)).hexdigest(), "spec": spec, "allocation": allocation,
                    "runner": {"run_id": "run-a", "spec": spec, "spec_sha256": spec_sha, "status": "SUCCEEDED", "termination_confirmed": True,
                               "execution_confirmed": True, "boot_id": "boot-dev", "invocation_id": "invoke-a", "receipt": receipt, "unit": "audit.service",
                               "limit_readback": {"MemoryMax": "10", "MemoryHigh": "9", "MemorySwapMax": "0", "TasksMax": "16", "CPUQuotaPerSecUSec": "1s",
                                                  "RuntimeMaxUSec": "2min", "KillMode": "control-group", "InvocationID": "invoke-a",
                                                  "Description": "resource-runner:run-a:" + spec_sha, "ControlGroup": "/app.slice/audit.service"}}}

    def tearDown(self): self.tmp.cleanup()

    def test_consumes_exact_released_owner_run(self):
        row = evidence.consume(self.bundle, self.job, self.root)
        self.assertEqual(row["status"], "VERIFIED")
        self.assertFalse(row["placement_executed"])
        self.assertEqual(row["allocation"]["host_uid"], "host:dev-01")

    def test_rejects_spoofed_receipt_or_unreleased_job(self):
        job = copy.deepcopy(self.job); job["reservation_active"] = True
        with self.assertRaisesRegex(evidence.Refused, "released"):
            evidence.consume(self.bundle, job, self.root)
        job = copy.deepcopy(self.job); job["runner"]["receipt"]["run_id"] = "run-other"
        with self.assertRaisesRegex(evidence.Refused, "receipt"):
            evidence.consume(self.bundle, job, self.root)

    def test_rejects_input_mode_artifact_and_domain_tampering(self):
        job = copy.deepcopy(self.job); job["spec"]["data_mode"] = "local"
        with self.assertRaisesRegex(evidence.Refused, "template/mode"):
            evidence.consume(self.bundle, job, self.root)
        job = copy.deepcopy(self.job); job["allocation"]["domains"].append(copy.deepcopy(job["allocation"]["domains"][0]))
        with self.assertRaisesRegex(evidence.Refused, "Duplicate"):
            evidence.consume(self.bundle, job, self.root)
        self.artifact.write_text("{}")
        with self.assertRaisesRegex(evidence.Refused, "artifact"):
            evidence.consume(self.bundle, self.job, self.root)

    def test_rejects_semantic_or_bundle_mutation(self):
        bundle = copy.deepcopy(self.bundle); bundle["semantic_context"]["hswm_read_set"]["pin"] = "changed"
        with self.assertRaisesRegex(evidence.Refused, "Semantic"):
            evidence.validate_bundle(bundle)
        bundle = copy.deepcopy(self.bundle); bundle["source_documents"].append(copy.deepcopy(bundle["source_documents"][0])); bundle["bundle_digest"] = digest({k:v for k,v in bundle.items() if k != "bundle_digest"})
        with self.assertRaisesRegex(evidence.Refused, "Duplicate"):
            evidence.validate_bundle(bundle)

    def test_rejects_forged_coverage_boot_spec_and_domain_alias(self):
        bundle = copy.deepcopy(self.bundle)
        bundle['expected_result']['characters'] += 1
        bundle['bundle_digest'] = digest({k:v for k,v in bundle.items() if k != 'bundle_digest'})
        with self.assertRaisesRegex(evidence.Refused, 'coverage'):
            evidence.validate_bundle(bundle)
        for field in ('boot_id', 'spec_sha256'):
            job = copy.deepcopy(self.job); job['runner']['receipt'][field] = 'different'
            with self.subTest(field=field), self.assertRaises(evidence.Refused):
                evidence.consume(self.bundle, job, self.root)
        job = copy.deepcopy(self.job)
        domain = copy.deepcopy(job['allocation']['domains'][0]); domain['kind'] = 'another-kind'
        job['allocation']['domains'].append(domain)
        with self.assertRaisesRegex(evidence.Refused, 'Duplicate'):
            evidence.consume(self.bundle, job, self.root)

    def test_rejects_fifo_input_without_blocking(self):
        import os
        self.input.unlink(); os.mkfifo(self.input)
        with self.assertRaisesRegex(evidence.Refused, 'regular'):
            evidence.validate_bundle(self.bundle)

    def test_local_staged_copy_is_rechecked_and_corruption_rejected(self):
        self.bundle['data_mode'] = 'local'
        self.bundle['bundle_digest'] = digest({k:v for k,v in self.bundle.items() if k != 'bundle_digest'})
        spec = self.job['spec']; spec['data_mode'] = 'local'
        for name in ('resource_staging.py', 'shared_storage.py', 'fleet.py', 'fleet_probe.py'):
            path = self.root / 'scripts' / name; path.write_text('# fixture\n')
            spec['module_sha256'][name] = hashlib.sha256(path.read_bytes()).hexdigest()
        runner = self.job['runner']; receipt = runner['receipt']
        sha = hashlib.sha256(json.dumps(spec, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        runner['spec_sha256'] = receipt['spec_sha256'] = sha
        runner['limit_readback']['Description'] = 'resource-runner:run-a:' + sha
        stage = self.root / '.cache/resource-broker/staging'
        (stage / 'objects').mkdir(parents=True); (stage / 'manifests').mkdir()
        source = spec['input']; target = stage / 'objects' / source['sha256']
        target.write_bytes(self.input.read_bytes())
        manifest_path = stage / 'manifests' / (source['sha256'] + '.json')
        manifest = {'schema': 'resource-staging/1', 'state': 'COMPLETE', 'path': str(target),
                    'sha256': source['sha256'], 'size_bytes': source['size_bytes'], 'volume_uid': 'volume:a', 'pin_ids': ['run-a']}
        manifest_path.write_bytes(canonical(manifest))
        receipt['workload']['staging'] = {**manifest, 'manifest_path': str(manifest_path)}
        result = evidence.consume(self.bundle, self.job, self.root)
        self.assertEqual(result['staging']['sha256'], source['sha256'])
        target.write_bytes(b'changed')
        with self.assertRaisesRegex(evidence.Refused, 'Staged input bytes'):
            evidence.consume(self.bundle, self.job, self.root)


if __name__ == "__main__": unittest.main()
