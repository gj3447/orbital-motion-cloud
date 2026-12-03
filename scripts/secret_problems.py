"""Problems of the secret-delivery work as a graph: blockers, diagnoses, resolution steps.

Read-only. The model reuses the development-plan vocabulary and is validated
together with that graph by its SHACL shapes; owners, agents and definition
elements are referenced there by UID and never copied. Nothing here starts
work, changes a step state or grants authority.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
GRAPH = "graph/secret-delivery-problems.jsonld"
BASE = "graph/development-plan.jsonld"
SHAPES = "graph/development-plan.shacl.ttl"
NS = "urn:omc:secret-delivery:"
VOCAB = "https://gj3447.github.io/orbital_motion_cloud/development-plan/v1/"
MP = "https://gj3447.github.io/orbital_motion_cloud/memory-plan/v1/"
REFERENCES = ("assignedTo", "dependsOn", "acceptance", "evidence", "expectsOutput", "expectedProducer", "realizes",
              "derivedFrom", "attributedTo", "observes", "blockedBy", "historicalBlockers", "verificationGaps",
              "goalStep", "requiresStep", "proof", "diagnoses", "forWork", "addresses", "actor", "decisionFor")
TARGETS = {"work": MP + "WorkItem", "observation": VOCAB + "StatusObservation", "blocker": VOCAB + "Blocker",
           "diagnosis": VOCAB + "BlockerDiagnosis", "resolutionPath": VOCAB + "ResolutionPath",
           "resolutionStep": VOCAB + "ResolutionStep", "source": MP + "SourceArtifact"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def load(root=ROOT, graph=GRAPH):
    model = json.loads((root / graph).read_text())
    base = json.loads((root / BASE).read_text())
    require(set(model) == {"@context", "@graph"}, "Model keys")
    # The vocabulary is the base graph's: a term may not be redefined here.
    require(all(base["@context"].get(key) == value for key, value in model["@context"].items()),
            "Context term differs from the development-plan vocabulary")
    nodes = {}
    for node in model["@graph"]:
        require(isinstance(node.get("id"), str) and node["id"].startswith(NS) and node["id"] not in nodes,
                "Node id must be unique and in the secret-delivery namespace: " + str(node.get("id")))
        nodes[node["id"]] = node
    known = {node["id"]: node for node in base["@graph"]}
    require(not set(nodes) & set(known), "Node id collides with the development plan")
    for node in nodes.values():
        for key in REFERENCES:
            value = node.get(key, [])
            for target in value if isinstance(value, list) else [value]:
                require(target in nodes or target in known, f"{node['id']} {key} -> unknown {target}")
    return model, base, nodes


def dataset(model, base):
    from rdflib import Graph
    data = Graph()
    for part in (base, model):
        data.parse(data=json.dumps(part), format="json-ld")
    return data


def verify_sources(nodes, root=ROOT):
    counts = {}
    for node in nodes.values():
        if node["type"] != "SourceArtifact":
            continue
        status = node["sourceStatus"]
        if status in ("PINNED_BYTES", "LIVE_PATH"):
            target = (root / node["path"]).resolve()
            require(target.is_relative_to(root.resolve()) and target.is_file(), "Source file missing: " + node["path"])
            if status == "PINNED_BYTES":
                raw = target.read_bytes()
                require(hashlib.sha256(raw).hexdigest() == node["sha256"] and len(raw) == node["bytes"],
                        "Pinned source changed: " + node["path"])
        counts[status] = counts.get(status, 0) + 1
    return counts


def questions(model, base, nodes, name=None):
    data = dataset(model, base)
    answers = []
    for node in nodes.values():
        if node["type"] != "CompetencyQuestion" or name and node["id"] != NS + "question:" + name:
            continue
        ids = sorted({str(row.id) for row in data.query(node["sparql"])})
        require(ids == sorted(node["expectedIds"]), f"Wrong competency answer: {node['id']} -> {ids}")
        answers.append({"id": node["id"], "question": node["label"],
                        "answers": [{"id": i, "label": nodes[i]["label"]} for i in ids]})
    require(answers, "Unknown query")
    return answers


def check(root=ROOT, graph=GRAPH):
    from rdflib import Graph, RDF, URIRef
    from pyshacl import validate
    model, base, nodes = load(root, graph)
    data = dataset(model, base)
    own = {name: sum(1 for subject in data.subjects(RDF.type, URIRef(iri)) if str(subject).startswith(NS))
           for name, iri in TARGETS.items()}
    require(all(own.values()), "SHACL target coverage: " + json.dumps(own))
    conforms, _, report = validate(data, shacl_graph=Graph().parse(root / SHAPES, format="turtle"),
                                   inference="none", advanced=False, do_owl_imports=False)
    require(conforms, str(report))
    return {"status": "PASS", "scope": "STRUCTURE_RDF_SHACL_WITH_DEVELOPMENT_PLAN_SHAPES_EXACT_QUERY_ANSWERS_AND_SOURCE_FILES; "
            "observations and step states are recorded, not re-read live", "nodes": len(nodes), "targets": own,
            "questions": len(questions(model, base, nodes)), "sources": verify_sources(nodes, root)}


def remaining(root=ROOT, graph=GRAPH):
    """Each open blocker with who acts next, in dependency order, and the condition that clears it."""
    model, base, nodes = load(root, graph)
    owners = {node["id"]: node["label"] for node in base["@graph"] if node.get("type") == "Owner"}
    diagnosis = {node["diagnoses"]: node for node in nodes.values() if node["type"] == "BlockerDiagnosis"}
    rows, done = [], []
    for path in (node for node in nodes.values() if node["type"] == "ResolutionPath"):
        ordered, seen = [], set()

        def visit(step):
            if step in seen:
                return
            seen.add(step)
            for previous in nodes[step]["requiresStep"]:
                visit(previous)
            ordered.append(step)
        visit(path["goalStep"])
        for blocker in path["addresses"]:
            if path["pathState"] == "HISTORICAL":
                done.append({"blocker": nodes[blocker]["label"], "proof": nodes[nodes[path["goalStep"]]["proof"]]["result"]})
                continue
            steps = [{"step": nodes[s]["label"], "state": nodes[s]["stepState"], "owner": owners[nodes[s]["assignedTo"]],
                      "completion": nodes[s]["completion"]} for s in ordered if nodes[s]["stepState"] != "VERIFIED"]
            rows.append({"blocker": nodes[blocker]["label"], "kind": nodes[blocker]["blockerKind"],
                         "needsUserDecision": nodes[blocker]["needsUserDecision"], "detail": nodes[blocker]["detail"],
                         "next": steps[0], "then": steps[1:], "clearWhen": diagnosis[blocker]["clearWhen"],
                         "asOf": diagnosis[blocker]["asOf"]})
    return {"scope": "RECORDED_STATE; rerun each diagnosis nextCheck for a current reading", "open": rows, "resolved": done}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="cli.py secret problems", description=__doc__.split("\n")[0])
    parser.add_argument("command", choices=["check", "remaining", "query"])
    parser.add_argument("name", nargs="?")
    args = parser.parse_args(argv)
    if args.command != "remaining":
        try:
            import pyshacl  # noqa: F401
        except ImportError:
            python = Path(os.environ.get("OMC_GRAPH_PYTHON", ROOT.parent / "THE_GREAT_FLOW/.cache/graph-engineering/.venv/bin/python"))
            require(python.is_file() and python.absolute() != Path(sys.executable).absolute(),
                    "Set OMC_GRAPH_PYTHON to the existing pinned graph environment")
            os.execv(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
    if args.command == "check":
        value = check()
    elif args.command == "remaining":
        value = remaining()
    else:
        model, base, nodes = load()
        value = questions(model, base, nodes, args.name)
    print(json.dumps(value, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        raise SystemExit("secret problems: " + str(error)[:3000])
