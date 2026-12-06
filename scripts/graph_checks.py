"""Read-only checks of all current OMC graphs and the local content archive.

Existing owners validate their models. Historical foundation citations may bind
an exact local Git revision; this checker never downloads or refreshes pins.
"""
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PYTHON = sys.executable
CHECKS = {
    "graph/omc-trinity.jsonld": [PYTHON, "cli.py", "trinity", "check"],
    "graph/hoh-entry.jsonld": [PYTHON, "cli.py", "hoh", "check"],
    "graph/ailab-import.shacl.ttl": [PYTHON, "cli.py", "import", "graph", "schema"],
    "graph/agent-runtime-contract.json": ["node", "scripts/agent_runtime_graph.mjs", "check"],
    "graph/agent-cloud-research.json": ["node", "scripts/agent_cloud_research.mjs", "check"],
    "graph/continuous-tool-growth.json": ["node", "scripts/continuous_tool_graph.mjs", "check"],
    "graph/flywheel.json": [PYTHON, "scripts/flywheel.py", "check"],
    "graph/hardware-software-fit.proposal.json": [PYTHON, "records/2026-10-10/hardware-software-fit/validate.py"],
    "graph/hoh-chat-flywheel.json": [PYTHON, "records/2026-10-11/hoh-chat-flywheel/validate.py"],
    "graph/k01-workload-contract.json": [PYTHON, "records/2026-10-11/k01-workload-contract/validate.py"],
    "graph/omc-foundations.json": None,
    "graph/omc-definitions.jsonld": [PYTHON, "cli.py", "definition", "check"],
    "graph/omc-presentation.json": [PYTHON, "scripts/omc_presentation.py", "check"],
    "graph/opensource-validation.json": ["node", "scripts/agent_cloud_research.mjs", "check", "--model", "graph/opensource-validation.json"],
    "graph/p2p-hswm-measurement.json": ["node", "scripts/p2p_hswm_measure_check.mjs"],
    "graph/p2p-hswm-research.json": ["node", "scripts/agent_cloud_research.mjs", "check", "--model", "graph/p2p-hswm-research.json"],
    "graph/placement.json": [PYTHON, "scripts/placement_graph.py", "check"],
    "graph/post-client-server-knowledge.json": [PYTHON, "records/2026-10-10/post-client-server-kubernetes/validate.py", "--require-hydrated"],
    "graph/rebalance-knowledge.json": [PYTHON, "cli.py", "knowledge", "check"],
    "graph/memory-recovery-plan.jsonld": ["node", "scripts/memory_plan.mjs", "check"],
    "graph/hswm-architecture.jsonld": ["node", "scripts/architecture_graph.mjs", "check"],
    "graph/workload-mobility-plan.jsonld": [PYTHON, "scripts/workload_plan.py", "check"],
    "graph/development-plan.jsonld": [PYTHON, "scripts/development_plan.py", "check"],
    "graph/secret-delivery-problems.jsonld": [PYTHON, "scripts/secret_problems.py", "check"],
}
# Each auxiliary artifact is consumed by the listed model's owner validator.
AUXILIARY = {
    "graph/omc-trinity.shacl.ttl": "graph/omc-trinity.jsonld",
    "graph/hoh-entry.shacl.ttl": "graph/hoh-entry.jsonld",
    "graph/agent-runtime.shacl.ttl": "graph/agent-runtime-contract.json",
    "graph/agent-cloud-research.shacl.ttl": "graph/agent-cloud-research.json",
    "graph/continuous-tool-growth.shacl.ttl": "graph/continuous-tool-growth.json",
    "graph/flywheel-contract.json": "graph/flywheel.json",
    "graph/hoh-chat-flywheel-contract.json": "graph/hoh-chat-flywheel.json",
    "graph/placement-contract.json": "graph/placement.json",
    "graph/placement.usl.json": "graph/placement.json",
    "graph/rebalance-knowledge-contract.json": "graph/rebalance-knowledge.json",
    "graph/memory-recovery-plan.shacl.ttl": "graph/memory-recovery-plan.jsonld",
    "graph/hswm-architecture.shacl.ttl": "graph/hswm-architecture.jsonld",
    "graph/workload-mobility-plan.shacl.ttl": "graph/workload-mobility-plan.jsonld",
    "graph/development-plan.shacl.ttl": "graph/development-plan.jsonld",
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local_path(root, name):
    path = Path(name)
    require(not path.is_absolute() and bool(path.parts) and ".." not in path.parts,
            f"Path escapes repository: {name}")
    target = root / path
    require(target.resolve().is_relative_to(root.resolve()), f"Path escapes repository: {name}")
    require(not any((root / Path(*path.parts[:i])).is_symlink()
                    for i in range(1, len(path.parts) + 1)), f"Symlink source: {name}")
    return target


def source_bytes(root, source):
    path = source.get("path", source.get("repository_path"))
    target = local_path(root, path)
    revision = source.get("revision")
    if revision is None:
        raw = target.read_bytes()
    else:
        require(isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{40}", revision),
                f"Exact local Git revision required: {path}")
        result = subprocess.run(["git", "show", f"{revision}:{path}"], cwd=root,
                                capture_output=True, timeout=15, check=False)
        require(result.returncode == 0, f"Historical source unavailable: {revision}:{path}")
        raw = result.stdout
    require(hashlib.sha256(raw).hexdigest() == source["sha256"], f"Source digest mismatch: {path}")
    if "bytes" in source:
        require(len(raw) == source["bytes"], f"Source size mismatch: {path}")
    return raw


def check_inventory(root):
    expected = set(CHECKS) | set(AUXILIARY)
    actual = {p.relative_to(root).as_posix() for p in (root / "graph").rglob("*")
              if p.suffix in {".json", ".jsonld", ".ttl"}}
    problems = [f"Unregistered graph artifact: {p}" for p in sorted(actual - expected)]
    problems += [f"Missing graph artifact: {p}" for p in sorted(expected - actual)]
    for path in sorted(actual & expected):
        try:
            require(local_path(root, path).is_file(), f"Not a graph file: {path}")
        except ValueError as exc:
            problems.append(str(exc))
    return {"ok": not problems, "models": len(CHECKS), "auxiliary": len(AUXILIARY), "errors": problems}


def check_content(root):
    data = json.loads(local_path(root, "APOSTLE_CONTENT.json").read_bytes())
    require(data["schema"] == "apostle-content/1", "Unsupported content manifest")
    problems, seen, counts = [], set(), {}
    for group, authority in (("documents", "SOURCE_DOCUMENT"), ("guides", "SECONDARY_AI")):
        require(isinstance(data[group], list) and data[group], f"Empty content group: {group}")
        counts[group] = len(data[group])
        for source in data[group]:
            try:
                path = source["repository_path"]
                require(path not in seen, f"Duplicate content path: {path}")
                seen.add(path)
                require(source["authority"] == authority, f"Content authority mismatch: {path}")
                # Archive source_revision describes the upstream origin; these
                # local copies and current guides must match the working tree.
                require("revision" not in source, f"Content requires local bytes: {path}")
                source_bytes(root, source)
            except (OSError, ValueError, TypeError, KeyError) as exc:
                problems.append(str(exc))
    return {"ok": not problems, **counts, "errors": problems}


def check_foundations(root=ROOT, graph=None):
    graph = graph if graph is not None else json.loads(local_path(root, "graph/omc-foundations.json").read_bytes())
    require(graph["schema"] == "omc-foundation-argument/1", "Foundation schema")
    require(graph["scope"] == "OMC_LOCAL_ONLY" and graph["authority"] == "SECONDARY_AI", "Foundation authority/scope")
    sources, external = {}, 0
    manifests = [graph["source_manifest"], *graph.get("supplemental_source_manifests", [])]
    for path in manifests:
        manifest = json.loads(local_path(root, path).read_bytes())
        for source in manifest.get("local_sources", []) + manifest.get("sources", []):
            uid = source.get("uid", source.get("id"))
            require(uid and uid not in sources, "Duplicate/missing foundation source UID")
            source_bytes(root, source)
            sources[uid] = source
        for source in manifest.get("external_sources", []):
            require(source["uid"] not in sources, "Duplicate external source UID")
            require(source["verification"] == "SECTION_READ_NO_LOCAL_BYTE_PIN" and source["uri"].startswith("https://"),
                    "External evidence must retain its unpinned scope")
            sources[source["uid"]] = source
            external += 1
        for snapshot in manifest.get("previous_artifacts", {}).values():
            source_bytes(root, {"path": snapshot["snapshot_path"], "sha256": snapshot["sha256"]})
    nodes = {}
    for node in graph["nodes"]:
        uid = node["uid"]
        require(uid and uid not in nodes, f"Duplicate foundation node: {uid}")
        require(node["type"] in {"Source", "Claim", "Stage"}, f"Unknown foundation type: {uid}")
        nodes[uid] = node
        if node["type"] == "Source":
            ref = node["source_ref"]
            require(uid == "source:" + ref and ref in sources, f"Missing foundation source: {uid}")
            require(node["authority"] == sources[ref]["authority"] and node["authority"] in
                    {"USER_PRIMARY", "SOURCE_DOCUMENT", "SECONDARY_AI"}, f"Source authority mismatch: {uid}")
        else:
            require(node["authority"] == "SECONDARY_AI", f"AI interpretation promoted: {uid}")
            require(node.get("source_refs") and set(node["source_refs"]) <= sources.keys(), f"Missing provenance: {uid}")
            if node["type"] == "Claim":
                require(node["epistemic_state"] == "PROPOSED_ARGUMENT", f"Argument promoted: {uid}")
    require({n["source_ref"] for n in nodes.values() if n["type"] == "Source"} == sources.keys(), "Foundation source coverage")
    predicates = graph["predicates"]
    require(set(predicates) == {"DERIVED_FROM", "REQUIRES", "MAY_ENABLE"}, "Foundation predicate coverage")
    for predicate, domain, range_, minimum in (("DERIVED_FROM", "Claim", "Source", 1),
                                               ("REQUIRES", "Claim", "Claim", 0),
                                               ("MAY_ENABLE", "Stage", "Stage", 1)):
        spec = predicates[predicate]
        require((spec["domain"], spec["range"], spec["out_min"]) == (domain, range_, minimum), "Foundation predicate contract")
        for direction in ("in", "out"):
            low, high = spec[direction + "_min"], spec[direction + "_max"]
            require(type(low) is int and low >= 0 and
                    (high is None or type(high) is int and high >= low), "Invalid cardinality")
    edge_ids, triples, outgoing, incoming, adjacency = set(), set(), Counter(), Counter(), defaultdict(set)
    for edge in graph["edges"]:
        uid, predicate, start, end = edge["uid"], edge["predicate"], edge["source"], edge["target"]
        require(uid not in edge_ids and uid not in nodes, "Duplicate foundation edge UID")
        edge_ids.add(uid)
        require((predicate, start, end) not in triples, "Duplicate foundation edge")
        triples.add((predicate, start, end))
        require(predicate in predicates and start in nodes and end in nodes, "Unknown predicate or missing endpoint")
        spec = predicates[predicate]
        require(nodes[start]["type"] == spec["domain"] and nodes[end]["type"] == spec["range"], "Foundation domain/range")
        require(edge["authority"] == "SECONDARY_AI" and edge["relationship_status"] == "PROPOSED", "Foundation edge promoted")
        outgoing[start, predicate] += 1
        incoming[end, predicate] += 1
        adjacency[start, predicate].add(end)
    for uid, node in nodes.items():
        for predicate, spec in predicates.items():
            for direction, kind, counter in (("out", "domain", outgoing), ("in", "range", incoming)):
                if node["type"] == spec[kind]:
                    count, maximum = counter[uid, predicate], spec[direction + "_max"]
                    require(count >= spec[direction + "_min"] and (maximum is None or count <= maximum),
                            f"Foundation cardinality: {uid} {predicate} {direction}")
        if node["type"] == "Claim":
            require(adjacency[uid, "DERIVED_FROM"] == {"source:" + ref for ref in node["source_refs"]}, f"Claim attribution mismatch: {uid}")
            require(adjacency[uid, "REQUIRES"] == set(node["depends_on"]), f"Claim dependency mismatch: {uid}")
    require(graph["acyclic_predicates"] == ["REQUIRES"], "Foundation cycle policy")
    visiting, visited = set(), set()

    def visit(uid):
        require(uid not in visiting, "Foundation dependency cycle")
        if uid in visited:
            return
        visiting.add(uid)
        for target in adjacency[uid, "REQUIRES"]:
            visit(target)
        visiting.remove(uid)
        visited.add(uid)

    for uid in nodes:
        visit(uid)
    questions = set()
    require(graph["competency_questions"], "Missing foundation questions")
    for question in graph["competency_questions"]:
        require(question["question"] and question["question"] not in questions, "Duplicate/empty foundation question")
        questions.add(question["question"])
        require(question["answers"] and all(nodes.get(uid, {}).get("type") == "Claim" for uid in question["answers"]),
                "Missing foundation answer reference")
    return {"ok": True, "nodes": len(nodes), "edges": len(edge_ids), "sources": len(sources),
            "external_sources_without_byte_pin": external, "competency_questions": len(questions),
            "scope": "SOURCE_BYTES_AND_DECLARED_ARGUMENT_STRUCTURE; answer references only, not semantic proof"}


def check_command(root, command):
    try:
        process = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=60, check=False)
        if process.returncode:
            return {"ok": False, "error": (process.stderr or process.stdout)[-4000:], "exit_code": process.returncode}
        result = json.loads(process.stdout)
        passed = (result.get("ok") is True or result.get("status") == "PASS")
        passed = passed and result.get("ok") is not False and result.get("status", "PASS") == "PASS"
        if not passed:
            return {"ok": False, "error": "Owner validator did not report PASS", "result": result}
        # Retain counts and validation scope without repeating every query answer.
        summary = {key: result[key] for key in ("nodes", "edges", "atoms", "atomVersions", "sourceBytes", "nativeSchema", "journalReplay", "scope") if key in result}
        for key in ("questions", "competency_questions"):
            if key in result:
                summary[key] = len(result[key]) if isinstance(result[key], list) else result[key]
        if "shacl" in result:
            shacl = result["shacl"]
            if type(shacl) is bool:
                conforms = shacl
            elif isinstance(shacl, dict) and type(shacl.get("conforms")) is bool:
                conforms = shacl["conforms"]
            elif isinstance(shacl, str) and shacl in {"PASS", "FAIL"}:
                conforms = shacl == "PASS"
            else:
                return {"ok": False, "error": "Unsupported owner SHACL result", "result": result}
            if not conforms:
                return {"ok": False, "error": "Owner SHACL validation failed", "result": result}
            summary["shacl"] = conforms
        return {"ok": True, **summary}
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}


def checked(function, *args):
    try:
        return function(*args)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}


def check_all(root=ROOT):
    inventory = checked(check_inventory, root)
    content = checked(check_content, root)
    graphs = {path: checked(check_foundations, root) if command is None else check_command(root, command)
              for path, command in CHECKS.items()}
    from scripts.constitution_check import check_constitution
    constitution = check_constitution(root)
    failures = [name for name, result in {"inventory": inventory, "content": content, "constitution": constitution,
                                          **graphs}.items() if not result["ok"]]
    return {"ok": not failures, "errors": failures, "inventory": inventory, "content": content,
            "constitution": constitution, "graphs": graphs,
            "scope": "CURRENT_OMC_GRAPHS_AND_LOCAL_CONTENT; no live store writes, fleet audit or upstream identity revalidation"}


if __name__ == "__main__":
    result = check_all()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result["ok"] else 1)
