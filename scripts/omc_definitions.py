#!/usr/bin/env python3
"""Validate and query the portable OMC definition graph.

The graph is a local evidence index.  It preserves user wording, archived
source wording, and AI synthesis as different records and does not publish to
the shared KG.
"""
import argparse
from collections import Counter
from datetime import date
import hashlib
import json
from pathlib import Path
import re

from .resource_judgment import verdict
from .graph_checks import local_path, require, source_bytes

ROOT = Path(__file__).resolve().parents[1]
MODEL = "graph/omc-definitions.jsonld"
SUBJECT = "sym:Character:입체운행구름"
CONCEPT = "omc:continuous:omc"
PERSONA_ALIASES = {"입운구", "OMC", "Orbital Motion Cloud"}
CONCEPT_ALIASES = {"OMC", "입체운행구름", "Orbital Motion Cloud"}
AUTHORITIES = {"USER_PRIMARY", "SOURCE_DOCUMENT", "SECONDARY_AI"}
STATUSES = {"DOCUMENTED", "DIRECTION", "INTERPRETATION", "OPEN", "HISTORICAL"}
LOCATOR = re.compile(r"L([1-9][0-9]*)(?:-L?([1-9][0-9]*))?$")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}$")
IDENTIFIER = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*:[^\s]+")


def load(root=ROOT):
    return json.loads(local_path(root, MODEL).read_bytes())


def _source_raw(root, source):
    """Use the shared safe local source reader without treating upstream metadata as a local revision."""
    checked = {key: value for key, value in source.items() if key not in {"upstream", "revision"}}
    return source_bytes(root, checked)


def _expected_source_authority(path):
    decision = verdict('knowledge', {
        'source_document': path == "왜 입운구 아키텍쳐인가.txt" or path.startswith(("sources/SYMPOSIUM/", "records/2026-10-10/mind-omc-perspectives/mind/")),
        'user_record': re.fullmatch(r"records/[^/]+/[^/]+/(?:user(?:-[a-z-]+)*|premise-verbatim)\.txt", path) is not None,
        'interpretation': path.startswith("docs/") or re.fullmatch(r"records/[^/]+/[^/]+/README\.md", path) is not None,
    })
    if decision != 'UNKNOWN':
        return decision
    raise ValueError("Unsupported source classification path: " + path)


def excerpt_window(lines, locator):
    match = LOCATOR.fullmatch(locator)
    require(match is not None, f"Invalid locator: {locator}")
    start = int(match[1]) - 1
    stop = int(match[2] or match[1])
    require(0 <= start < stop <= len(lines), f"Out-of-range locator: {locator}")
    return start, lines[start:stop]


def user_quotation(path, lines, start, selected, quote):
    if path == "docs/ORBITAL_MOTION_CLOUD_ARCHITECTURE.md":
        # The guide puts the speaker label outside typographic quotation marks.
        match = re.fullmatch(r"(?:사용자 강조점|2026-10-14 사용자 [^:]+ 원문): “(.+)”", selected[0])
        return len(selected) == 1 and match is not None and quote in match[1]
    if not (path.startswith("records/") and path.endswith("/README.md")):
        return False
    heading = next((line for line in reversed(lines[:start]) if line.startswith("#")), "")
    return (heading.endswith("USER_PRIMARY") and all(line.startswith("> ") for line in selected)
            and quote in "\n".join(line[2:] for line in selected))


def validate(graph, root=ROOT):
    require(isinstance(graph, dict), "Definition graph must be an object")
    context = graph.get("@context")
    expected_context = {"@version": 1.1, "@vocab": "urn:omc:definition:", "id": "@id", "type": "@type",
                        "about": {"@type": "@id"}, "derivedFrom": {"@type": "@id"},
                        "relatedUid": {"@type": "@id"}, "aspectOf": {"@type": "@id"},
                        "supersedes": {"@type": "@id"}}
    require(set(graph) == {"@context", "@graph"} and context == expected_context, "Invalid JSON-LD context")
    rows = graph.get("@graph")
    require(isinstance(rows, list) and rows, "Missing @graph rows")
    nodes = {}
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("id"), str) and IDENTIFIER.fullmatch(row["id"]),
                "Expected an absolute graph identifier")
        require(row["id"] not in nodes, "Duplicate graph id: " + row["id"])
        require(row.get("type") in {"Subject", "Source", "Claim", "Excerpt"}, "Invalid row type: " + row["id"])
        nodes[row["id"]] = row

    subjects = {row["id"]: row for row in rows if row["type"] == "Subject"}
    require(set(subjects) == {SUBJECT, CONCEPT}, "The persona and project concept Subjects are both required")
    for subject_id, label, aliases in ((SUBJECT, "입체운행구름", PERSONA_ALIASES),
                                       (CONCEPT, "입운구", CONCEPT_ALIASES)):
        subject = subjects[subject_id]
        require(set(subject) == {"id", "type", "label", "aliases"}, "Invalid Subject fields")
        require(subject.get("label") == label and set(subject.get("aliases", [])) == aliases and
                len(subject.get("aliases", [])) == len(aliases), "Subject identity or aliases differ: " + subject_id)

    sources = {row["id"]: row for row in rows if row["type"] == "Source"}
    excerpts = {row["id"]: row for row in rows if row["type"] == "Excerpt"}
    claims = {row["id"]: row for row in rows if row["type"] == "Claim"}
    require(sources and excerpts and claims, "Sources, excerpts, and claims are all required")
    source_uses, excerpt_uses, source_lines = Counter(), Counter(), {}
    for source_id, source in sources.items():
        require(set(source) <= {"id", "type", "path", "sha256", "authority", "upstream", "revision"},
                "Unknown Source field: " + source_id)
        require(isinstance(source.get("path"), str) and isinstance(source.get("sha256"), str) and
                re.fullmatch(r"[0-9a-f]{64}", source["sha256"]) is not None and
                source.get("authority") in AUTHORITIES, "Invalid source: " + source_id)
        require(source["authority"] == _expected_source_authority(source["path"]), "Source authority classification: " + source_id)
        raw = _source_raw(root, source)
        source_lines[source_id] = raw.decode("utf-8").splitlines()
        if "upstream" in source:
            require(isinstance(source["upstream"], str) and source["upstream"], "Invalid source upstream: " + source_id)
        if "revision" in source:
            require(isinstance(source["revision"], str) and re.fullmatch(r"[0-9a-f]{40}", source["revision"]) is not None,
                    "Invalid source revision: " + source_id)
    for excerpt_id, excerpt in excerpts.items():
        require(set(excerpt) <= {"id", "type", "quote", "authority", "derivedFrom", "locator", "date", "attribution"},
                "Unknown Excerpt field: " + excerpt_id)
        source_id = excerpt.get("derivedFrom")
        require(source_id in sources and isinstance(excerpt.get("quote"), str) and excerpt["quote"] and
                isinstance(excerpt.get("locator"), str), "Invalid excerpt provenance: " + excerpt_id)
        if "date" in excerpt:
            require(isinstance(excerpt["date"], str) and DATE.fullmatch(excerpt["date"]) is not None,
                    "Invalid excerpt date: " + excerpt_id)
            date.fromisoformat(excerpt["date"])
        lines = source_lines[source_id]
        start, selected = excerpt_window(lines, excerpt["locator"])
        require(excerpt["quote"] in "\n".join(selected), "Excerpt quote does not match locator: " + excerpt_id)
        if "attribution" in excerpt:
            require(excerpt["attribution"] in {"USER_QUOTED", "ARCHIVE_USER_QUOTATION"}, "Unsupported excerpt attribution: " + excerpt_id)
        quoted_user = excerpt.get("attribution") == "USER_QUOTED"
        if quoted_user:
            require(excerpt.get("authority") == "USER_PRIMARY" and sources[source_id]["authority"] == "SECONDARY_AI",
                    "USER_QUOTED authority/source mismatch: " + excerpt_id)
            require(user_quotation(sources[source_id]["path"], lines, start, selected, excerpt["quote"]),
                    "USER_QUOTED locator is not a declared user quotation: " + excerpt_id)
        elif excerpt.get("attribution") == "ARCHIVE_USER_QUOTATION":
            require(excerpt.get("authority") == "SOURCE_DOCUMENT" and sources[source_id]["authority"] == "SOURCE_DOCUMENT",
                    "Archive quotation authority/source mismatch: " + excerpt_id)
        else:
            require(excerpt.get("authority") == sources[source_id]["authority"], "Excerpt authority/source mismatch: " + excerpt_id)
        source_uses[source_id] += 1
    for claim_id, claim in claims.items():
        require(set(claim) <= {"id", "type", "label", "authority", "about", "facet", "status", "derivedFrom", "relatedUid", "aspectOf", "supersedes"},
                "Unknown Claim field: " + claim_id)
        evidence = claim.get("derivedFrom")
        require(isinstance(claim.get("label"), str) and claim["label"] and claim.get("authority") == "SECONDARY_AI" and
                claim.get("about") in subjects and isinstance(claim.get("facet"), str) and claim["facet"] and
                claim.get("status") in STATUSES and isinstance(evidence, list) and evidence and
                len(evidence) == len(set(evidence)) and all(item in excerpts for item in evidence),
                "Invalid claim: " + claim_id)
        if "relatedUid" in claim:
            require(isinstance(claim["relatedUid"], list) and claim["relatedUid"] and
                    all(isinstance(item, str) and IDENTIFIER.fullmatch(item) for item in claim["relatedUid"]),
                    "Invalid relatedUid: " + claim_id)
        for excerpt_id in evidence:
            excerpt_uses[excerpt_id] += 1
    for predicate in ("aspectOf", "supersedes"):
        links = {}
        for claim_id, claim in claims.items():
            if predicate not in claim:
                continue
            target = claim[predicate]
            require(isinstance(target, str) and target in claims and target != claim_id,
                    "Invalid " + predicate + " endpoint: " + claim_id)
            require(claim["about"] == claims[target]["about"], "Cross-subject " + predicate + ": " + claim_id)
            if predicate == "supersedes":
                require(claims[target]["status"] == "HISTORICAL", "Supersedes target must be historical: " + claim_id)
            links[claim_id] = target
        for claim_id in links:
            seen = set()
            current = claim_id
            while current in links:
                require(current not in seen, "Cyclic " + predicate + " relation: " + claim_id)
                seen.add(current)
                current = links[current]
    require(set(source_uses) == set(sources), "Orphan source")
    require(set(excerpt_uses) == set(excerpts), "Orphan excerpt")
    return {"ok": True, "status": "PASS", "subjects": sorted(subjects), "nodes": len(nodes),
            "sources": len(sources), "excerpts": len(excerpts), "claims": len(claims),
            "scope": "portable local definition evidence and AI synthesis, not shared-KG publication or runtime proof"}


def _claims(graph, facet=None, subject_ids=None):
    rows = graph["@graph"]
    nodes = {row["id"]: row for row in rows}
    selected = [row for row in rows if row["type"] == "Claim" and (facet is None or row["facet"] == facet) and
                (subject_ids is None or row["about"] in subject_ids)]
    results = []
    for claim in sorted(selected, key=lambda item: item["id"]):
        result = {key: value for key, value in claim.items() if key not in {"type", "derivedFrom"}}
        result["evidence"] = []
        for evidence_id in claim["derivedFrom"]:
            excerpt = nodes[evidence_id]
            source = nodes[excerpt["derivedFrom"]]
            evidence = {key: value for key, value in excerpt.items() if key not in {"type", "derivedFrom"}}
            evidence["source"] = {key: value for key, value in source.items() if key != "type"}
            result["evidence"].append(evidence)
        results.append(result)
    return results


def query(graph, facet=None, name=None):
    subjects = [row for row in graph["@graph"] if row["type"] == "Subject"]
    selected = subjects
    if name is not None:
        selected = [row for row in subjects if name == row["id"] or name == row["label"] or name in row["aliases"]]
        require(selected, "Unknown definition name: " + name)
    facets = {claim["facet"] for claim in graph["@graph"] if claim["type"] == "Claim"}
    require(facet is None or facet in facets, f"Unknown definition facet: {facet}")
    return {"ok": True, "subjects": [{"id": subject["id"], "label": subject["label"], "aliases": subject["aliases"]} for subject in selected],
            "facet": facet, "claims": _claims(graph, facet, {subject["id"] for subject in selected})}


def proposal(graph, root=ROOT, *, plan_model=None):
    """Build the D08 review packet from validated local sources and the current module."""
    from . import development_plan

    validate(graph, root)
    manifest_name = "APOSTLE_MODULE.json"
    manifest_raw = local_path(root, manifest_name).read_bytes()
    manifest = json.loads(manifest_raw)
    require(manifest["schema"] == "apostle-module/1" and
            manifest["identity"]["stable_entity_uid"] == SUBJECT, "Module persona binding changed")
    ids = ["urn:omc:definition:claim:cloud", "urn:omc:definition:claim:multicluster-p2p-os"]
    claims = {claim["id"]: claim for claim in _claims(graph, subject_ids={CONCEPT})}
    source_refs = []
    candidates = []
    for uid in ids:
        require(uid in claims, "Missing project definition: " + uid)
        claim = claims[uid]
        originals = [e for e in claim["evidence"] if e["authority"] == "USER_PRIMARY"]
        require(originals, "Definition proposal requires the user's source: " + uid)
        candidates.append({"claim_uid": uid, "authority": claim["authority"], "text": claim["label"],
                           "excerpt_uids": [e["id"] for e in originals]})
        for excerpt in originals:
            source_refs.append({"claim_uid": uid, **excerpt})
    if plan_model is None:
        plan_model = development_plan.load(root / development_plan.GRAPH)
    plan = development_plan.resolutions(plan_model, "d08")
    pending, recorded = [], []
    for step, choices in (("d08-user-decision", ["COEXIST", "SUPERSEDE", "DEFER"]),
                          ("d08-publication-decision", ["PUBLISH", "DEFER"])):
        uid = development_plan.NS + "resolution-step:" + step
        decision = plan["steps"][uid]
        require(decision["kind"] == "USER_DECISION", "Definition decision scope changed")
        if decision["state"] == "WAITING_USER":
            pending.append({"step": uid, "choices": choices})
        else:
            proof = decision["proof"]
            recorded.append({"step": uid, "source_uid": proof, "source": plan["sources"][proof]})
    return {
        "schema": "omc-definition-proposal/1", "work": "urn:omc:development-plan:d08",
        "authority": "SECONDARY_AI", "status": "DRAFT", "subject_uid": CONCEPT,
        "proposed_changes": [
            {"target": "shared-kg", "subject_uid": CONCEPT, "candidate_claims": candidates},
            {"target": manifest_name, "base_sha256": hashlib.sha256(manifest_raw).hexdigest(),
             "persona_uid": SUBJECT, "proposed_definition_refs": {
                 "project_subject_uid": CONCEPT, "graph": MODEL, "claim_uids": ids}},
        ],
        "source_refs": source_refs,
        "unresolved_items": pending, "recorded_decisions": recorded,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check")
    commands.add_parser("list")
    commands.add_parser("proposal", help="Print the source-bound D08 review packet")
    query_parser = commands.add_parser("query")
    query_parser.add_argument("--facet")
    query_parser.add_argument("--name")
    args = parser.parse_args(argv)
    try:
        graph = load()
        if args.command == "proposal":
            result = proposal(graph)
        else:
            result = validate(graph)
            if args.command == "list":
                counts = Counter(row["facet"] for row in graph["@graph"] if row["type"] == "Claim")
                result = {"ok": True, "facets": [{"facet": facet, "claims": counts[facet]} for facet in sorted(counts)]}
            elif args.command == "query":
                result = query(graph, args.facet, args.name)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
