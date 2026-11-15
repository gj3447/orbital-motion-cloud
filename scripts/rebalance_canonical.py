#!/usr/bin/env python3
"""Pinned, read-only import of an HSWM owner canonical read-set export.

This module stays NOT_READY unless an owner registers a direct, content-pinned exporter rooted in
its checkout.  It never accepts caller JSON as canonical state and never turns
an export into an execution permit.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time

try:
    from .placement import Refused, digest, pin, safe_path
except ImportError:
    from placement import Refused, digest, pin, safe_path

SCHEMA = "omc-hswm-canonical-readset-binding/1"
REGISTRATION_SCHEMA = "omc-hswm-canonical-readset-registration/1"
REGISTRATION_PINNED_SCHEMA = "omc-hswm-canonical-readset-registration/2"
DEPENDENCY_MANIFEST_SCHEMA = "hswm-omc-readset-runtime-closure/1"
EXPORT_SCHEMA = "hswm-canonical-readset-export/1"
SCOPE = "READ_ONLY_CANONICAL_ATOM_V2_READSET"
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_ATOMS = 512
MAX_DEPENDENCIES = 128
MAX_DEPENDENCY_BYTES = 16 * 1024 * 1024
_SHA = re.compile(r"^[a-f0-9]{64}$")
_TEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,255}$")


def _require(value, message):
    if not value:
        raise Refused(message)


def _root(value):
    root = Path(value)
    _require(root.is_absolute() and root.is_dir() and not root.is_symlink() and root.resolve() == root,
             "Canonical owner root must be a direct absolute directory")
    return root


def _relative(value):
    _require(isinstance(value, str) and value and "\\" not in value and not value.startswith("/") and
             all(part not in ("", ".", "..") for part in value.split("/")), "Invalid canonical exporter path")
    return value


def _pin(root, relative):
    relative = _relative(relative)
    value = pin(safe_path(root, relative), MAX_FILE_BYTES)
    return {"path": relative, "sha256": value["sha256"], "size_bytes": value["bytes"]}


def _native_read_set(value):
    """Normalize the owner-selected native Atom-v2 keys from its pinned config."""
    _require(isinstance(value, list) and 1 <= len(value) <= MAX_ATOMS,
             "Canonical exporter config read-set bound")
    rows, identities, schema_version, lineage_id = [], set(), None, None
    for item in value:
        _require(isinstance(item, dict) and set(item) == {"schemaVersion", "lineageId", "atomUid", "revisionId"},
                 "Canonical exporter config read-set key shape")
        row = {"schema_version": _text(item["schemaVersion"], "configured atom schema version"),
               "lineage_id": _text(item["lineageId"], "configured atom lineage"),
               "atom_uid": _text(item["atomUid"], "configured atom UID"),
               "revision_id": item["revisionId"]}
        _require(type(row["revision_id"]) is int and row["revision_id"] >= 0,
                 "Configured atom revision invalid")
        identity = (row["schema_version"], row["lineage_id"], row["atom_uid"], row["revision_id"])
        _require(identity not in identities, "Duplicate configured canonical atom revision")
        identities.add(identity)
        if schema_version is None:
            schema_version, lineage_id = row["schema_version"], row["lineage_id"]
        _require(row["schema_version"] == schema_version and row["lineage_id"] == lineage_id,
                 "Configured canonical read-set schema/lineage mismatch")
        rows.append(row)
    return sorted(rows, key=lambda row: (row["atom_uid"], row["revision_id"]))


def _dependency_manifest(root, relative, expected_sha):
    """Pin the owner's listed exporter files, including config and schema.

    The manifest is deliberately a bounded, explicit list rather than a glob:
    a registration can therefore be reviewed and re-read before and after every
    capture. It does not discover transitive imports or pin the installed Node
    runtime/dependencies unless the owner explicitly includes their files.
    """
    manifest_pin = _pin(root, relative)
    _require(_SHA.fullmatch(str(expected_sha)) is not None and manifest_pin["sha256"] == expected_sha,
             "Canonical exporter dependency manifest bytes changed")
    try:
        manifest = json.loads((root / manifest_pin["path"]).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise Refused("Canonical exporter dependency manifest invalid") from error
    _require(isinstance(manifest, dict) and set(manifest) == {"schema", "config_path", "schema_path", "files"} and
             manifest.get("schema") == DEPENDENCY_MANIFEST_SCHEMA and isinstance(manifest["files"], list) and
             1 <= len(manifest["files"]) <= MAX_DEPENDENCIES, "Canonical exporter dependency manifest schema")
    config_path, schema_path = _relative(manifest["config_path"]), _relative(manifest["schema_path"])
    paths, files, total = set(), [], 0
    for item in manifest["files"]:
        _require(isinstance(item, dict) and set(item) == {"path", "sha256", "size_bytes"},
                 "Canonical exporter dependency pin shape")
        path = _relative(item["path"])
        _require(path not in paths and _SHA.fullmatch(str(item["sha256"])) is not None and
                 type(item["size_bytes"]) is int and 0 <= item["size_bytes"] <= MAX_FILE_BYTES,
                 "Canonical exporter dependency pin invalid")
        actual = _pin(root, path)
        _require(actual["sha256"] == item["sha256"] and actual["size_bytes"] == item["size_bytes"],
                 "Canonical exporter dependency bytes changed")
        paths.add(path); files.append(actual); total += actual["size_bytes"]
    _require(total <= MAX_DEPENDENCY_BYTES, "Canonical exporter dependency closure exceeds bound")
    _require(config_path in paths and schema_path in paths, "Canonical exporter config/schema missing from closure")
    _require(any(path not in {config_path, schema_path} for path in paths),
             "Canonical exporter closure lacks executable runtime")
    try:
        config = json.loads((root / config_path).read_text(encoding="utf-8"))
        configured_schema = config["schemaPath"]
        _require(isinstance(configured_schema, str) and configured_schema and "\\" not in configured_schema and
                 not configured_schema.startswith("/"), "Canonical exporter config schema path invalid")
    except (KeyError, OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError) as error:
        raise Refused("Canonical exporter pinned config invalid") from error
    _require((root / config_path).parent.joinpath(configured_schema).resolve() == (root / schema_path).resolve() and
             (root / schema_path).resolve().is_relative_to(root),
             "Canonical exporter config schema is outside pinned closure")
    return {"manifest": manifest_pin, "files": sorted(files, key=lambda item: item["path"]),
            "read_set": _native_read_set(config.get("readSet")),
            "semantic_context_digest": _sha(config.get("semanticContextDigest"), "configured semantic context digest")}


def _registration(value):
    original_fields = {"schema", "owner_root", "launcher_path", "launcher_sha256", "arguments", "timeout_seconds"}
    pinned_fields = original_fields | {"dependency_manifest_path", "dependency_manifest_sha256"}
    _require(isinstance(value, dict) and set(value) in (original_fields, pinned_fields) and
             value.get("schema") in (REGISTRATION_SCHEMA, REGISTRATION_PINNED_SCHEMA), "Canonical exporter registration schema")
    _require((value["schema"] == REGISTRATION_SCHEMA) == (set(value) == original_fields),
             "Canonical exporter registration version/fields mismatch")
    root = _root(value["owner_root"])
    launcher = _pin(root, value["launcher_path"])
    _require(_SHA.fullmatch(str(value.get("launcher_sha256", ""))) is not None and launcher["sha256"] == value["launcher_sha256"],
             "Canonical exporter bytes changed")
    arguments = value["arguments"]
    # The owner configures its registered store behind this one fixed operation.
    # Accepting queries, selectors, or a caller-supplied store path would turn
    # OMC into a generic canonical-store reader.
    _require(arguments == ["export"], "Canonical exporter supports only fixed export")
    _require(type(value["timeout_seconds"]) is int and 1 <= value["timeout_seconds"] <= 30,
             "Canonical exporter timeout invalid")
    registered = {"owner_root": str(root), "launcher": launcher, "arguments": list(arguments),
                  "timeout_seconds": value["timeout_seconds"]}
    if value["schema"] == REGISTRATION_PINNED_SCHEMA:
        registered["dependency_closure"] = _dependency_manifest(
            root, value["dependency_manifest_path"], value["dependency_manifest_sha256"])
    return registered


def require_pinned_registration(value):
    """Require the v2 explicit dependency closure at an execution-policy boundary.

    v1 remains readable for historical bindings and offline inspection, but it
    cannot satisfy a policy that requires the canonical read-set for planning or
    owner effects.
    """
    _require(isinstance(value, dict) and value.get("schema") == REGISTRATION_PINNED_SCHEMA,
             "Canonical owner read-set requires dependency-pinned registration")
    return _registration(value)


def _bounded_run(argv, *, cwd, timeout, env):
    """Collect child output incrementally; a flooded pipe cannot exhaust OMC memory."""
    process = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ, "stdout")
    selector.register(process.stderr, selectors.EVENT_READ, "stderr")
    limits, parts, deadline = {"stdout": MAX_OUTPUT_BYTES, "stderr": 65536}, {"stdout": [], "stderr": []}, time.monotonic() + timeout
    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            for key, _ in selector.select(remaining):
                chunk = os.read(key.fileobj.fileno(), 65536)
                if not chunk:
                    selector.unregister(key.fileobj); continue
                parts[key.data].append(chunk)
                if sum(map(len, parts[key.data])) > limits[key.data]:
                    raise Refused("Canonical exporter " + key.data + " exceeds bound")
        return type("BoundedResult", (), {"returncode": process.wait(timeout=max(0, deadline - time.monotonic())),
                                            "stdout": b"".join(parts["stdout"]), "stderr": b"".join(parts["stderr"])})()
    except BaseException:
        if process.poll() is None:
            process.kill()
        process.wait()
        raise
    finally:
        selector.close()
        # Closing both pipe endpoints matters when a rejected exporter is a
        # long-lived child: do not leave descriptors behind across retries.
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _sha(value, label):
    _require(isinstance(value, str) and value.startswith("sha256:") and len(value) == 71 and
             _SHA.fullmatch(value[7:]) is not None, label + " must be sha256")
    return value


def _text(value, label):
    _require(isinstance(value, str) and _TEXT.fullmatch(value) is not None, label + " invalid")
    return value


def _export(value, semantic_context, expected_read_set=None):
    fields = {"schema", "status", "scope", "execution_authority", "semantic_context_digest", "canonical", "atoms"}
    _require(isinstance(value, dict) and set(value) == fields and value.get("schema") == EXPORT_SCHEMA and
             value.get("status") == "VERIFIED_READ_ONLY" and value.get("scope") == SCOPE and
             value.get("execution_authority") == "NOT_CONNECTED" and
             value.get("semantic_context_digest") == digest(semantic_context), "Canonical export context/scope mismatch")
    canonical = value["canonical"]
    _require(isinstance(canonical, dict) and set(canonical) == {"schema_version", "lineage_id", "state_revision", "state_digest"},
             "Canonical export state shape")
    normalized = {"schema_version": _text(canonical["schema_version"], "canonical schema version"),
                  "lineage_id": _text(canonical["lineage_id"], "canonical lineage"),
                  "state_revision": canonical["state_revision"],
                  "state_digest": _sha(canonical["state_digest"], "canonical state digest")}
    _require(type(normalized["state_revision"]) is int and normalized["state_revision"] >= 0,
             "Canonical state revision invalid")
    atoms, keys = value["atoms"], set()
    _require(isinstance(atoms, list) and 1 <= len(atoms) <= MAX_ATOMS, "Canonical atom bound")
    rows = []
    for atom in atoms:
        _require(isinstance(atom, dict) and set(atom) == {"schema_version", "lineage_id", "atom_uid", "revision_id", "content_sha256"},
                 "Canonical atom shape")
        row = {"schema_version": _text(atom["schema_version"], "atom schema version"),
               "lineage_id": _text(atom["lineage_id"], "atom lineage"),
               "atom_uid": _text(atom["atom_uid"], "atom UID"), "revision_id": atom["revision_id"],
               "content_sha256": _sha(atom["content_sha256"], "atom content digest")}
        _require(row["schema_version"] == normalized["schema_version"] and row["lineage_id"] == normalized["lineage_id"] and
                 type(row["revision_id"]) is int and 0 <= row["revision_id"] <= normalized["state_revision"],
                 "Canonical atom identity/revision mismatch")
        key = (row["atom_uid"], row["revision_id"])
        _require(key not in keys, "Duplicate canonical atom revision")
        keys.add(key); rows.append(row)
    rows = sorted(rows, key=lambda row: (row["atom_uid"], row["revision_id"]))
    if expected_read_set is not None:
        actual = {(row["schema_version"], row["lineage_id"], row["atom_uid"], row["revision_id"]) for row in rows}
        expected = {(row["schema_version"], row["lineage_id"], row["atom_uid"], row["revision_id"])
                    for row in expected_read_set}
        _require(actual == expected, "Canonical export does not cover pinned config read-set")
    return {"canonical": normalized, "atoms": rows}


def capture(registration, semantic_context, *, runner=subprocess.run):
    """Run only the pinned owner exporter and bind its exact output to context."""
    registered = _registration(registration)
    closure = registered.get("dependency_closure")
    if closure is not None:
        _require(closure["semantic_context_digest"] == digest(semantic_context),
                 "Canonical owner config selects a different semantic context")
    argv = [str(Path(registered["owner_root"]) / registered["launcher"]["path"]), *registered["arguments"],
            "--semantic-context-digest", digest(semantic_context)]
    options = {"PATH": "/usr/bin:/bin", "TSX_DISABLE_CACHE": "1"}
    result = _bounded_run(argv, cwd=registered["owner_root"], timeout=registered["timeout_seconds"], env=options) if runner is subprocess.run else runner(
        argv, cwd=registered["owner_root"], capture_output=True, text=True, timeout=registered["timeout_seconds"], env=options)
    stdout, stderr = result.stdout or "", result.stderr or ""
    try:
        if isinstance(stdout, bytes): stdout = stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError as error:
        raise Refused("Canonical exporter returned invalid UTF-8") from error
    if isinstance(stderr, bytes): stderr = stderr.decode("utf-8", errors="replace")
    _require(len(stdout.encode()) <= MAX_OUTPUT_BYTES and len(stderr.encode()) <= 65536,
             "Canonical exporter output exceeds bound")
    _require(result.returncode == 0, "Canonical exporter rejected read-set: " + stderr[-500:])
    try:
        closure = registered.get("dependency_closure")
        exported = _export(json.loads(stdout), semantic_context,
                           closure["read_set"] if closure is not None else None)
    except json.JSONDecodeError as error:
        raise Refused("Canonical exporter returned invalid JSON") from error
    # v2 checks exact keys from the pinned owner config. The opaque semantic
    # context is associated by digest, never parsed to guess canonical keys.
    # The owner remains responsible for choosing the relevant store/read-set.
    try:
        post_capture = _registration(registration)
    except Refused as error:
        raise Refused("Canonical exporter changed during capture") from error
    _require(post_capture == registered, "Canonical exporter changed during capture")
    return {"schema": SCHEMA, "status": "VERIFIED_READ_ONLY", "execution_authority": "NOT_CONNECTED",
            "scope": SCOPE + "; NOT_EXECUTION_PERMIT", "semantic_context_digest": digest(semantic_context),
            "registration": registered, "export": exported,
            "export_digest": digest({"canonical": exported["canonical"], "atoms": exported["atoms"]})}


def recapture_binding(binding, registration, semantic_context, *, runner=subprocess.run):
    """Require current native export bytes to equal the registered read-only binding."""
    validate_binding(binding, registration, semantic_context)
    current = capture(registration, semantic_context, runner=runner)
    _require(current == binding, "Canonical owner read-set differs from registered binding")
    return current


def validate_binding(binding, registration, semantic_context):
    """No-subprocess fast pin check; call capture again before an owner effect."""
    _require(isinstance(binding, dict) and set(binding) == {"schema", "status", "execution_authority", "scope", "semantic_context_digest", "registration", "export", "export_digest"} and
             binding.get("schema") == SCHEMA and binding.get("status") == "VERIFIED_READ_ONLY" and
             binding.get("execution_authority") == "NOT_CONNECTED" and binding.get("scope") == SCOPE + "; NOT_EXECUTION_PERMIT",
             "Canonical read-set binding schema")
    _require(binding.get("semantic_context_digest") == digest(semantic_context), "Canonical semantic context changed")
    current = _registration(registration)
    closure = current.get("dependency_closure")
    if closure is not None:
        _require(closure["semantic_context_digest"] == digest(semantic_context),
                 "Canonical owner config selects a different semantic context")
    _require(binding.get("registration") == current, "Canonical exporter registration changed")
    exported = _export({"schema": EXPORT_SCHEMA, "status": "VERIFIED_READ_ONLY", "scope": SCOPE,
                        "execution_authority": "NOT_CONNECTED", "semantic_context_digest": binding["semantic_context_digest"],
                        **(binding.get("export") if isinstance(binding.get("export"), dict) else {})}, semantic_context,
                       closure["read_set"] if closure is not None else None)
    value = {"canonical": exported["canonical"], "atoms": exported["atoms"]}
    _require(binding.get("export_digest") == digest(value), "Canonical read-set binding digest mismatch")
    return {"schema": "omc-hswm-canonical-readset-check/1", "status": "VERIFIED_READ_ONLY",
            "execution_authority": "NOT_CONNECTED", "semantic_context_digest": binding["semantic_context_digest"],
            "state_digest": exported["canonical"]["state_digest"], "atom_count": len(exported["atoms"])}


def _input(path):
    """Read an immutable bounded input without following a parent symlink."""
    try:
        from .placement import load
    except ImportError:
        from placement import load
    path = Path(path).absolute()
    _require(path.resolve() == path and not path.is_symlink() and path.is_file(),
             "Canonical input must be an existing direct regular file")
    before = pin(path, MAX_FILE_BYTES)
    value = load(path)
    _require(pin(path, MAX_FILE_BYTES) == before, "Canonical input changed during read")
    return path, before, value


def _unchanged(inputs):
    for path, expected, _ in inputs:
        _require(path.resolve() == path and not path.is_symlink() and pin(path, MAX_FILE_BYTES) == expected,
                 "Canonical connection input changed: " + str(path))


def _context(registry, state):
    _require(isinstance(registry, dict) and registry.get("schema") == "omc-rebalance-registry/1" and
             isinstance(registry.get("policy"), dict), "Canonical connection requires a rebalance registry")
    try:
        from .rebalance_runtime import validate_state
    except ImportError:
        from rebalance_runtime import validate_state
    validate_state(state)
    context = state["semantic_context"]
    _require(isinstance(context.get("usl_graph"), dict) and context["usl_graph"].get("schema") == "usl-resource-graph/v1",
             "Canonical connection requires the native USL context")
    _require(registry.get("semantic_context_digest") == digest(context), "Canonical semantic context changed")
    return context


def _publish_new(path, value):
    """Publish an immutable registry; never replace an existing caller file."""
    import uuid
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode() + b"\n"
    _require(len(payload) <= MAX_FILE_BYTES, "Connected registry exceeds bound")
    temporary = path.with_name("." + path.name + "." + uuid.uuid4().hex)
    try:
        with temporary.open("xb") as stream:
            os.chmod(temporary, 0o600)
            stream.write(payload); stream.flush(); os.fsync(stream.fileno())
        try:
            os.link(temporary, path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try: os.fsync(directory)
            finally: os.close(directory)
            return False
        except FileExistsError:
            existing = _input(path)[2]
            _require(digest(existing) == digest(value), "Connected registry already exists with different content")
            return True
    finally:
        temporary.unlink(missing_ok=True)


def connect(registry_path, state_path, registration_path, output_path, *, runner=subprocess.run):
    """Capture the owner-selected read-set into a new, required-policy registry.

    The state and the source registry remain unchanged. The resulting registry
    is consumed directly by the existing planner/cycle/runtime. No HSWM store,
    atom selector, execution adapter or migration permission is created here.
    """
    inputs = [_input(path) for path in (registry_path, state_path, registration_path)]
    registry, state, registration = (item[2] for item in inputs)
    context = _context(registry, state)
    output = Path(output_path).absolute()
    _require(output.parent.is_dir() and output.parent.resolve() == output.parent and not output.is_symlink(),
             "Connected registry parent must be an existing direct directory")
    _require(output.resolve() == output and output not in {item[0] for item in inputs},
             "Connected registry cannot overwrite an input")
    if output.exists():
        _input(output)  # Refuse non-regular/unbounded destinations before running the exporter.
    require_pinned_registration(registration)
    binding = capture(registration, context, runner=runner)
    # The same check that runtime uses catches store changes across capture.
    recapture_binding(binding, registration, context, runner=runner)
    _unchanged(inputs)
    connected = copy.deepcopy(registry)
    connected["policy"]["require_canonical_readset"] = True
    connected["canonical_readset_registration"] = copy.deepcopy(registration)
    connected["canonical_readset_binding"] = binding
    checked = validate_binding(binding, registration, context)
    _unchanged(inputs)
    reused = _publish_new(output, connected)
    return {**checked, "status": "CONNECTED_READ_ONLY", "registry_path": str(output),
            "registry_digest": digest(connected), "reused": reused, "require_canonical_readset": True}


def check_connection(registry_path, state_path, *, runner=subprocess.run):
    """Read the current pinned exporter and verify its live read-set equality."""
    inputs = [_input(path) for path in (registry_path, state_path)]
    registry, state = (item[2] for item in inputs)
    context = _context(registry, state)
    _require("canonical_readset_registration" in registry and "canonical_readset_binding" in registry,
             "Canonical owner read-set is not registered")
    _require(registry["policy"].get("require_canonical_readset") is True,
             "Canonical connection requires require_canonical_readset=true")
    registration, binding = registry["canonical_readset_registration"], registry["canonical_readset_binding"]
    require_pinned_registration(registration)
    recapture_binding(binding, registration, context, runner=runner)
    _unchanged(inputs)
    return {**validate_binding(binding, registration, context), "registry_path": str(inputs[0][0]),
            "registry_digest": digest(registry), "require_canonical_readset": True}


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description="Connect/check an owner-selected canonical read-set; no store writes or workload execution.")
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("connect", "check"):
        command = commands.add_parser(name, help="publish a new bound registry" if name == "connect" else "read-only live connection check")
        command.add_argument("--registry", type=Path, required=True)
        command.add_argument("--state", type=Path, required=True)
        if name == "connect":
            command.add_argument("--registration", type=Path, required=True, help="owner's dependency-pinned v2 registration JSON")
            command.add_argument("--output", type=Path, required=True, help="new registry path in an existing directory; never overwrites inputs")
    args = parser.parse_args(argv)
    try:
        result = connect(args.registry, args.state, args.registration, args.output) if args.action == "connect" else check_connection(args.registry, args.state)
    except (Refused, OSError, ValueError, TypeError, subprocess.TimeoutExpired) as error:
        print(json.dumps({"status": "NOT_READY", "execution_authority": "NOT_CONNECTED", "error": str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
