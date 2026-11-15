"""Validate and query the local presentation argument; never publish user canon.

Queries follow QUOTED_FROM/DERIVED_FROM/TESTS for evidence. REQUIRES describes
argument prerequisites, not additional direct citations; feedback is MAY_ENABLE.
"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .graph_checks import local_path, require, source_bytes
else:
    from graph_checks import local_path, require, source_bytes

ROOT = Path(__file__).resolve().parents[1]
MODEL = "graph/omc-presentation.json"
EVIDENCE = {"QUOTED_FROM", "DERIVED_FROM", "TESTS"}
PREDICATES = {
    "QUOTED_FROM": {"domain": ["Statement"], "range": ["Source"], "out_min": 1, "out_max": 1, "acyclic": False},
    "DERIVED_FROM": {"domain": ["Claim"], "range": ["Statement", "Source"], "out_min": 1, "out_max": None, "acyclic": False},
    "REQUIRES": {"domain": ["Claim"], "range": ["Claim"], "out_min": 0, "out_max": None, "acyclic": True},
    "QUALIFIES": {"domain": ["Claim"], "range": ["Statement", "Claim"], "out_min": 0, "out_max": None, "acyclic": False},
    "TESTS": {"domain": ["Experiment"], "range": ["Claim"], "out_min": 1, "out_max": None, "acyclic": False},
    "REFERS_TO": {"domain": ["Statement", "Claim"], "range": ["Reference"], "out_min": 0, "out_max": None, "acyclic": False},
    "MAY_ENABLE": {"domain": ["Claim"], "range": ["Claim"], "out_min": 0, "out_max": None, "acyclic": False},
}
USER_SOURCES = {"omc:source:economy", "omc:source:perspectives", "omc:source:hswm-identity"}
ORIGINS = {
    "seminar:2026-10": ("AGENT_UNIVERSE", "gj3447/HOW_TO_AGENT_UNIVERSE", "source/seminar-20261021.slides.json"),
    "omc:source:hswm-identity": ("HSWM", "gj3447/HSWM", "docs/canon/sources/USER_PRIMARY_HSWM_HYPERGRAPH_NEURAL_AI_2026-09-14.txt"),
}


def load(root=ROOT):
    return json.loads(local_path(root, MODEL).read_bytes())


def source_metadata(source):
    uid, mode = source["uid"], source["mode"]
    expected = "USER_PRIMARY" if uid in USER_SOURCES else (
        "SECONDARY_AI" if uid == "omc:source:foundations" else "SOURCE_DOCUMENT")
    require(source["authority"] == expected, f"Source authority mismatch: {uid}")
    require(source.get("owner") and mode in {"local", "hydrated", "reference"}, f"Source owner/mode: {uid}")
    if mode != "reference" or source.get("verification") == "HISTORICAL_DOWNLOAD_BYTES_MATCH":
        require(isinstance(source.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", source["sha256"]), f"Source digest: {uid}")
        require(type(source.get("bytes")) is int and source["bytes"] > 0, f"Source size: {uid}")
    if mode == "reference":
        require(source["uri"].startswith("https://") and source.get("read_scope") and source.get("retrieved_at"), f"Reference scope: {uid}")
        require(source["verification"] in {"SECTION_READ_NO_LOCAL_BYTE_PIN", "HISTORICAL_DOWNLOAD_BYTES_MATCH"}, f"Reference verification: {uid}")
        if source["verification"] == "SECTION_READ_NO_LOCAL_BYTE_PIN":
            require("sha256" not in source and "bytes" not in source, f"Unpinned reference claims byte verification: {uid}")
    else:
        require("revision" not in source, f"Byte source must use local/hydrated bytes: {uid}")
    if mode == "hydrated":
        origin = source["origin"]
        require((origin["checkout"], origin["repository"], origin["path"]) == ORIGINS.get(uid), f"Unknown hydration origin: {uid}")
        require(re.fullmatch(r"[0-9a-f]{40}", origin["revision"]) is not None, f"Exact origin revision required: {uid}")
        require(source["owner"] == origin["repository"], f"Origin owner mismatch: {uid}")
        require(source["path"] == ".local/philosophy-sources/" + source["sha256"] + Path(origin["path"]).suffix, f"Hydration cache path: {uid}")


def hydrate(graph, root=ROOT):
    restored = []
    # Validate all metadata before writing any cache file. No network or HEAD fallback.
    sources = [n for n in graph["nodes"] if n["type"] == "Source"]
    for source in sources:
        source_metadata(source)
    for source in sources:
        if source["mode"] != "hydrated":
            continue
        target = local_path(root, source["path"])
        if target.exists():
            source_bytes(root, source)
            continue
        origin = source["origin"]
        checkout = local_path(root.parent, origin["checkout"])
        result = subprocess.run(["git", "show", origin["revision"] + ":" + origin["path"]],
                                cwd=checkout, capture_output=True, timeout=20, check=False)
        require(result.returncode == 0, f"Pinned origin unavailable: {source['uid']}")
        require(len(result.stdout) == source["bytes"] and hashlib.sha256(result.stdout).hexdigest() == source["sha256"],
                f"Origin bytes mismatch: {source['uid']}")
        target.parent.mkdir(parents=True, exist_ok=True)
        # Exclusive creation preserves an existing cache written by another caller.
        try:
            with target.open("xb") as stream:
                stream.write(result.stdout)
        except FileExistsError:
            source_bytes(root, source)
        restored.append(source["uid"])
    return {"ok": True, "status": "HYDRATED", "restored": restored, "network_used": False}


def evidence(graph, subjects):
    nodes = {n["uid"]: n for n in graph["nodes"]}
    adjacency = defaultdict(list)
    for edge in graph["edges"]:
        if edge["predicate"] in EVIDENCE:
            adjacency[edge["source"]].append(edge["target"])
    visited, pending = set(), list(subjects)
    while pending:
        uid = pending.pop()
        if uid not in visited:
            visited.add(uid)
            pending.extend(adjacency[uid])
    return {"subjects": [nodes[uid] for uid in sorted(subjects)],
            "statements": [nodes[uid] for uid in sorted(visited) if nodes[uid]["type"] == "Statement"],
            "sources": [nodes[uid] for uid in sorted(visited) if nodes[uid]["type"] == "Source"],
            "relations": [e for e in graph["edges"] if e["source"] in visited],
            "evidence_scope": "QUOTED_FROM/DERIVED_FROM/TESTS; REQUIRES is a prerequisite, not a direct citation"}


def query(graph, question):
    require(bool(question.get("select")) and set(question["select"]) <= {"uid", "type", "category", "epistemic_state"}, "Unsupported question selector")
    subjects = [n["uid"] for n in graph["nodes"] if all(n.get(k) == v for k, v in question["select"].items())]
    return {"question": question["question"], "uid": question["uid"], **evidence(graph, subjects)}


def validate(graph, root=ROOT):
    require(graph["schema"] == "omc-presentation-analysis/1", "Presentation schema")
    require(graph["scope"] == "OMC_LOCAL_ANALYSIS" and graph["authority"] == "SECONDARY_AI"
            and graph["live_kg_published"] is False, "Analysis authority/scope promoted")
    require(graph["predicates"] == PREDICATES, "Predicate contract changed")
    nodes, raw_sources, pages = {}, {}, {}
    for node in graph["nodes"]:
        uid, kind = node["uid"], node["type"]
        require(isinstance(uid, str) and uid and uid not in nodes, f"Duplicate/empty node UID: {uid}")
        require(kind in {"Source", "Statement", "Claim", "Experiment", "Reference"} and node.get("label"), f"Node type/label: {uid}")
        nodes[uid] = node
        if kind == "Source":
            source_metadata(node)
            if node["mode"] != "reference":
                target = local_path(root, node["path"])
                require(target.is_file(), f"NOT_HYDRATED: {uid}; run philosophy hydrate")
                raw_sources[uid] = source_bytes(root, node)
        elif kind in {"Claim", "Experiment"}:
            require(node["authority"] == "SECONDARY_AI", f"AI interpretation promoted: {uid}")
            expected = "PROPOSED_ANALYSIS" if kind == "Claim" else "NOT_EXECUTED"
            require(node["epistemic_state"] == expected, f"Unproved state promoted: {uid}")
            fields = ("text", "category") if kind == "Claim" else ("baseline", "metrics", "falsifier")
            require(all(isinstance(node.get(k), str) and node[k].strip() for k in fields), f"Incomplete analysis: {uid}")
        elif kind == "Reference":
            require(node["authority"] == "SOURCE_REFERENCE" and node["identity_merge"] is False
                    and node.get("owner") and node.get("external_uid"), f"Reference identity/owner: {uid}")
    require(set(ORIGINS) <= raw_sources.keys(), "Missing required primary source bytes")
    transcript = json.loads(raw_sources["seminar:2026-10"])
    require(transcript["schema"] == "how-to-agent-universe/transcript@1", "Transcript schema")
    for slide in transcript["slides"]:
        require(type(slide["n"]) is int and slide["n"] not in pages and isinstance(slide["text"], str), "Transcript page identity")
        pages[slide["n"]] = slide["text"]
    require(set(pages) == set(range(1, 41)) and transcript["source"]["presentedAt"] == graph["presentation_date"], "Presentation date/pages")
    pdf = nodes["omc:source:pdf"]
    require(pdf["verification"] == "HISTORICAL_DOWNLOAD_BYTES_MATCH" and all(pdf[k] == transcript["source"][k] for k in ("sha256", "bytes")), "PDF/transcript binding")
    require(pdf["viewed_pages"] and set(pdf["viewed_pages"]) <= pages.keys(), "PDF inspection page range")
    for uid, node in nodes.items():
        if node["type"] == "Statement":
            ref = node["source_ref"]
            require(ref in raw_sources and node["authority"] == nodes[ref]["authority"], f"Statement authority/source: {uid}")
            require(node["epistemic_state"] == "SOURCE_ASSERTED" and node.get("category"), f"Statement state/category: {uid}")
            if ref == "seminar:2026-10":
                require(type(node["slide"]) is int and node["slide"] in pages, f"Statement slide: {uid}")
                original = pages[node["slide"]]
            else:
                require(node["slide"] is None, f"Non-presentation slide: {uid}")
                original = raw_sources[ref].decode("utf-8")
            require(isinstance(node["quote"], str) and node["quote"].strip() and node["quote"] in original, f"Quote mismatch: {uid}")
        if node["type"] == "Reference" and node.get("source_ref"):
            basis = json.loads(raw_sources[node["source_ref"]])
            require(any(n["uid"] == node["external_uid"] for n in basis["nodes"]), f"Reference UID absent from source: {uid}")
    edge_ids, triples, outgoing, adjacency = set(), set(), Counter(), defaultdict(set)
    for edge in graph["edges"]:
        uid, predicate, start, end = (edge[k] for k in ("uid", "predicate", "source", "target"))
        require(uid and uid not in edge_ids and uid not in nodes, "Duplicate/empty edge UID")
        edge_ids.add(uid)
        require((start, predicate, end) not in triples, "Duplicate edge triple")
        triples.add((start, predicate, end))
        require(predicate in PREDICATES and start in nodes and end in nodes, "Unknown predicate or missing endpoint")
        spec = PREDICATES[predicate]
        require(nodes[start]["type"] in spec["domain"] and nodes[end]["type"] in spec["range"], "Edge domain/range")
        require(edge["authority"] == "SECONDARY_AI" and edge["relationship_status"] == "ANALYTIC_LINK", "Edge authority promoted")
        outgoing[start, predicate] += 1
        adjacency[start, predicate].add(end)
    for uid, node in nodes.items():
        for predicate, spec in PREDICATES.items():
            if node["type"] in spec["domain"]:
                count = outgoing[uid, predicate]
                require(count >= spec["out_min"] and (spec["out_max"] is None or count <= spec["out_max"]), f"Edge cardinality: {uid} {predicate}")
        if node["type"] == "Statement":
            require(adjacency[uid, "QUOTED_FROM"] == {node["source_ref"]}, f"Quote attribution mismatch: {uid}")
    visiting, visited = set(), set()

    def visit(uid):
        require(uid not in visiting, "REQUIRES dependency cycle")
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
    for question in graph["competency_questions"]:
        uid = question["uid"]
        require(uid and uid not in questions and question["question"], "Duplicate/empty question")
        questions.add(uid)
        result = query(graph, question)
        for key, expected in (("subjects", "expected_subjects"), ("sources", "expected_sources")):
            actual = [n["uid"] for n in result[key]]
            require(actual and actual == question[expected], f"Question {uid} {key} mismatch")
    require(questions == {f"Q{i:02}" for i in range(1, 9)}, "Question coverage")
    return {"ok": True, "status": "PASS", "nodes": len(nodes), "edges": len(edge_ids),
            "node_types": dict(Counter(n["type"] for n in nodes.values())),
            "byte_checked_sources": len(raw_sources), "reference_sources_not_rechecked": sum(n["type"] == "Source" and n["mode"] == "reference" for n in nodes.values()),
            "questions": len(questions), "scope": "source bytes, exact excerpts, typed argument, executable queries; not philosophical or performance proof"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("hydrate")
    sub.add_parser("query").add_argument("--question", required=True)
    sub.add_parser("show").add_argument("uid")
    args = parser.parse_args(argv)
    try:
        graph = load()
        if args.command == "hydrate":
            result = hydrate(graph)
        else:
            result = validate(graph)
            if args.command == "query":
                question = next((q for q in graph["competency_questions"] if q["uid"] == args.question), None)
                require(question is not None, f"Unknown question: {args.question}")
                result = {"ok": True, "status": "PASS", **query(graph, question)}
            elif args.command == "show":
                require(any(n["uid"] == args.uid for n in graph["nodes"]), f"Unknown node: {args.uid}")
                result = {"ok": True, "status": "PASS", **evidence(graph, [args.uid])}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"ok": False, "status": "NOT_HYDRATED" if "NOT_HYDRATED:" in str(exc) else "FAIL", "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
