#!/usr/bin/env python3
"""Read-only HSWM workspace binding for an OMC rebalance decision.

This bridge validates one registered HSWM workspace bundle and binds its
byte-level evidence to a caller supplied semantic context.  It never treats a
workspace bundle, SHACL conformance, or USL projection as an execution permit:
there is no HSWM write, resource reservation, dispatch, GPU handoff, service
move, checkpoint restore, or rollback operation in this module.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess

try:
    from .placement import Refused, digest, pin, safe_path
except ImportError:
    from placement import Refused, digest, pin, safe_path


SCHEMA = "omc-rebalance-hswm-binding/1"
WORKSPACE_SCHEMA = "hswm-workspace-observation/v1"
MANIFEST = "ontology/workspace/HSWM_WORKSPACE.v1.json"
LAUNCHER = "src/hswm/effect-runtime/bin/hswm-workspace"
RUNTIME = "src/hswm/effect-runtime/src/workspace-cli.ts"
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 30
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_BOUND_FILES = 4096
MAX_BOUND_BYTES = 16 * 1024 * 1024
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA = re.compile(r"^[a-f0-9]{64}$")


def _require(value, message):
    if not value:
        raise Refused(message)


def _relative(value):
    _require(isinstance(value, str) and value and "\\" not in value and not value.startswith("/") and
             all(part not in ("", ".", "..") for part in value.split("/")), "Invalid HSWM relative path")
    return value


def _regular(root, relative):
    return safe_path(root, _relative(relative))


def _pin(root, relative):
    path = _regular(root, relative)
    value = pin(path, MAX_FILE_BYTES)
    return {"path": _relative(relative), "sha256": value["sha256"], "size_bytes": value["bytes"]}


def _root(checkout):
    root = Path(checkout)
    _require(root.is_absolute() and root.exists() and not root.is_symlink(), "HSWM checkout must be a direct absolute directory")
    _require(root.resolve() == root and root.is_dir(), "HSWM checkout is not a direct directory")
    return root


def _json_input(value, label):
    """Read a bounded direct regular JSON input; CLI inputs are never followed through links."""
    path = Path(value)
    _require(path.is_absolute() and not path.is_symlink(), label + " must be a direct absolute file")
    current = path.parent
    while current != current.parent:
        _require(not current.is_symlink(), label + " parent contains a symlink")
        current = current.parent
    _require(path.is_file(), label + " is not a regular file")
    _require(path.stat().st_size <= MAX_FILE_BYTES, label + " exceeds bound")
    try:
        return json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise Refused(label + " is not JSON") from error


def _run(root, args, runner):
    result = runner([str(_regular(root, LAUNCHER)), *args, "--checkout", str(root)], cwd=root,
                    capture_output=True, text=True, timeout=TIMEOUT_SECONDS)
    stdout, stderr = result.stdout or "", result.stderr or ""
    _require(len(stdout.encode()) <= MAX_OUTPUT_BYTES and len(stderr.encode()) <= 65536,
             "HSWM workspace output exceeds bound")
    _require(result.returncode == 0, "HSWM workspace rejected binding: " + stderr[-500:])
    try:
        value = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise Refused("HSWM workspace returned invalid JSON") from error
    _require(isinstance(value, dict) and value.get("schema_version") == WORKSPACE_SCHEMA and
             value.get("scope") == "READ_ONLY_WORKTREE_OBSERVATION", "Unexpected HSWM workspace scope")
    return value


def _checked_rows(rows, root):
    _require(isinstance(rows, list) and rows and len(rows) <= 4096, "Invalid HSWM binding rows")
    total, result, seen = 0, [], set()
    for row in rows:
        _require(isinstance(row, dict) and row.get("status") == "MATCH" and
                 _SHA.fullmatch(str(row.get("sha256", ""))) is not None and
                 row.get("actualSha256") == row.get("sha256"), "HSWM worktree binding does not match")
        pin = _pin(root, row.get("path"))
        _require(pin["path"] not in seen and pin["sha256"] == row["sha256"], "HSWM binding source changed")
        seen.add(pin["path"]); total += pin["size_bytes"]
        _require(total <= MAX_BOUND_BYTES, "HSWM binding source budget exceeded")
        result.append(pin)
    return sorted(result, key=lambda row: row["path"])


def _within_budget(*groups):
    total = sum(row["size_bytes"] for group in groups for row in group)
    _require(total <= MAX_BOUND_BYTES, "HSWM binding byte budget exceeded")


def _strict_validation(value, bundle_id, bundle_sha256, binding_count):
    fields = {"schema_version", "scope", "claim_ceiling", "manifest", "id", "selectedSources", "conforms",
              "structuralIssues", "shapes", "bindingSummary", "worktreeBindingsMatch", "interpretation"}
    _require(set(value) == fields and value.get("id") == bundle_id and value.get("conforms") is True and
             value.get("worktreeBindingsMatch") is True and value.get("structuralIssues") == [] and
             value.get("bindingSummary") == {"MATCH": binding_count}, "Invalid HSWM validation report")
    sources = value.get("selectedSources")
    _require(isinstance(sources, list) and any(isinstance(row, dict) and row.get("id") == bundle_id and
             row.get("binding") == "CURRENT_OBSERVED" and row.get("sha256") == bundle_sha256 for row in sources),
             "HSWM validation did not select captured bundle")
    shapes = value.get("shapes")
    _require(isinstance(shapes, list) and shapes and all(isinstance(row, dict) and row.get("conforms") is True and
             row.get("results") == [] for row in shapes), "HSWM SHACL validation did not conform")


def capture(checkout, bundle_id, semantic_context, *, runner=subprocess.run):
    """Capture one validated read-only bundle binding outside planner hot paths."""
    _require(isinstance(bundle_id, str) and _ID.fullmatch(bundle_id) is not None, "Invalid HSWM bundle ID")
    root = _root(checkout)
    # The bundle path is learned from ``show``.  Pin the fixed native entrypoints
    # first, then the selected bundle and its exact source rows as they appear.
    before_fixed = {key: _pin(root, key) for key in (MANIFEST, LAUNCHER, RUNTIME)}
    show = _run(root, ["show", bundle_id], runner)
    bindings = _run(root, ["bindings", bundle_id], runner)
    validation = _run(root, ["validate", bundle_id], runner)
    entry, bundle = show.get("entry"), show.get("bundle")
    _require(show.get("manifest") == MANIFEST and isinstance(entry, dict) and isinstance(bundle, dict) and
             entry.get("id") == bundle_id and isinstance(entry.get("bundle"), str) and
             bundle.get("path") == entry["bundle"] and _SHA.fullmatch(str(bundle.get("sha256", ""))) is not None,
             "HSWM workspace show result does not bind the requested bundle")
    initial = {**before_fixed, entry["bundle"]: _pin(root, entry["bundle"])}
    _require(initial[entry["bundle"]]["sha256"] == bundle["sha256"], "HSWM bundle changed during capture")
    _require(bindings.get("id") == bundle_id and bindings.get("worktreeBindingsMatch") is not False,
             "HSWM binding result identity mismatch")
    rows = _checked_rows(bindings.get("rows"), root)
    _within_budget(list(initial.values()), rows)
    _strict_validation(validation, bundle_id, bundle["sha256"], len(rows))
    final = {key: _pin(root, key) for key in initial}
    _require(final == initial and _checked_rows(bindings.get("rows"), root) == rows,
             "HSWM workspace changed during capture")
    value = {
        "schema": SCHEMA,
        "status": "VERIFIED_READ_ONLY",
        "execution_authority": "NOT_CONNECTED",
        "scope": "READ_ONLY_HSWM_WORKSPACE_BUNDLE_BINDING; NOT_EXECUTION_PERMIT_OR_USL_READSET",
        "semantic_context_digest": digest(semantic_context),
        "workspace": {"manifest": initial[MANIFEST], "launcher": initial[LAUNCHER], "runtime": initial[RUNTIME],
                      "provenance_scope": "DIRECT_LAUNCHER_AND_WORKSPACE_CLI_SOURCE_ONLY; NOT_FULL_NODE_DEPENDENCY_CLOSURE"},
        "bundle": {"id": bundle_id, "path": entry["bundle"], "sha256": bundle["sha256"],
                   "byte_length": bundle.get("byteLength"), "bundle_uid": bundle.get("bundleUid")},
        "validation": {"conforms": True, "binding_rows": rows,
                       "bindings_digest": digest(bindings), "validation_digest": digest(validation)},
    }
    return value


def validate_binding(binding, semantic_context, checkout):
    """Fast local pin check; use ``capture`` again before an owner effect."""
    _require(isinstance(binding, dict) and binding.get("schema") == SCHEMA and
             binding.get("status") == "VERIFIED_READ_ONLY" and binding.get("execution_authority") == "NOT_CONNECTED",
             "Unknown HSWM binding")
    _require(binding.get("semantic_context_digest") == digest(semantic_context), "HSWM semantic context changed")
    root, workspace, bundle, validation = _root(checkout), binding.get("workspace"), binding.get("bundle"), binding.get("validation")
    _require(isinstance(workspace, dict) and isinstance(bundle, dict), "Invalid HSWM binding fields")
    _require(workspace.get("provenance_scope") == "DIRECT_LAUNCHER_AND_WORKSPACE_CLI_SOURCE_ONLY; NOT_FULL_NODE_DEPENDENCY_CLOSURE",
             "Unknown HSWM provenance scope")
    fixed_pins = []
    for field in ("manifest", "launcher", "runtime"):
        expected = {"path": {"manifest": MANIFEST, "launcher": LAUNCHER, "runtime": RUNTIME}[field]}
        pin = workspace.get(field)
        _require(isinstance(pin, dict) and pin.get("path") == expected["path"] and
                 _SHA.fullmatch(str(pin.get("sha256", ""))) is not None and type(pin.get("size_bytes")) is int and
                 _pin(root, pin["path"]) == pin, "HSWM workspace implementation changed")
        fixed_pins.append(pin)
    path, pinned = bundle.get("path"), bundle.get("sha256")
    _require(isinstance(bundle.get("id"), str) and isinstance(path, str) and isinstance(pinned, str) and
             _SHA.fullmatch(pinned) is not None and _pin(root, path)["sha256"] == pinned,
             "HSWM bundle changed")
    bundle_pin = _pin(root, path)
    _require(isinstance(validation, dict) and validation.get("conforms") is True and
             isinstance(validation.get("binding_rows"), list) and 0 < len(validation["binding_rows"]) <= MAX_BOUND_FILES,
             "Invalid HSWM binding validation")
    total, seen = 0, set()
    for row in validation["binding_rows"]:
        _require(isinstance(row, dict) and isinstance(row.get("path"), str) and row["path"] not in seen,
                 "Invalid HSWM binding source row")
        current = _pin(root, row["path"])
        _require(current == row, "HSWM binding source changed")
        total += current["size_bytes"]; seen.add(row["path"])
        _require(total <= MAX_BOUND_BYTES, "HSWM binding source budget exceeded")
    _within_budget(fixed_pins, [bundle_pin], validation["binding_rows"])
    return {"schema": "omc-rebalance-hswm-binding-check/1", "status": "VERIFIED_READ_ONLY",
            "execution_authority": "NOT_CONNECTED", "semantic_context_digest": binding["semantic_context_digest"],
            "bundle_id": bundle["id"], "bundle_sha256": pinned}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("capture", "check"):
        item = commands.add_parser(name)
        item.add_argument("--checkout", required=True)
        item.add_argument("--semantic-context", required=True)
        if name == "capture": item.add_argument("--bundle-id", required=True)
        else: item.add_argument("--binding", required=True)
    args = parser.parse_args(argv)
    try:
        context = _json_input(args.semantic_context, "semantic context")
        if args.command == "capture": result = capture(args.checkout, args.bundle_id, context)
        else: result = validate_binding(_json_input(args.binding, "binding"), context, args.checkout)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False)); return 0
    except (Refused, OSError, ValueError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error)}, ensure_ascii=False)); return 2


if __name__ == "__main__":
    raise SystemExit(main())
