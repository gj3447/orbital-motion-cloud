"""Build an immutable, measurement-only retained-storage observer."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import textwrap


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "scripts" / "cluster_job.py"
WHITELIST = (
    "MIB", "RETAINED_REFRESH_MAX_SECONDS", "RETAINED_REFRESH_MAX_ENTRIES",
    "RETAINED_REFRESH_MAX_DEPTH", "RETAINED_REFRESH_MAX_RUN_RECORDS",
    "RETAINED_REFRESH_MAX_RECORD_BYTES", "RETAINED_REFRESH_MAX_CACHE_BYTES",
    "CENSUS_SCHEMA", "CENSUS_APPROVAL_ID", "CENSUS_MAX_SECONDS", "CENSUS_MAX_ENTRIES", "CENSUS_MAX_RECORD_BYTES",
    "TERMINAL", "require", "sha", "identity", "Lock", "storage_paths", "volume_observation",
    "storage_snapshot", "storage_status", "require_storage", "RetainedRefreshIncomplete",
    "retained_roots", "refresh_tick", "descriptor_tree_bytes", "bounded_tree_bytes", "read_accounting_record",
    "refresh_active_runs", "cached_retained_sample", "save_retained_sample", "refresh_retained",
    "census_approval", "census_record_path", "save_census_record", "read_census_record",
    "census_retained", "show_retained_census",
)


def _extract(source: bytes) -> dict[str, str]:
    text = source.decode("utf-8")
    found = {}
    for node in ast.parse(text, filename="cluster_job.py").body:
        name = node.name if isinstance(node, (ast.FunctionDef, ast.ClassDef)) else None
        if isinstance(node, ast.Assign):
            names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            name = next((item for item in names if item in WHITELIST), None)
        if name in WHITELIST:
            fragment = ast.get_source_segment(text, node)
            if fragment is None:
                raise ValueError("Could not extract owner source: " + name)
            found[name] = fragment
    missing = sorted(set(WHITELIST) - set(found))
    if missing:
        raise ValueError("Owner source lacks retained observer symbols: " + ",".join(missing))
    return found


def build_observer(source: bytes) -> bytes:
    """Return deterministic standalone Python bytes from the strict whitelist."""
    extracted = _extract(source)
    copied = "\n\n".join(extracted[name] for name in WHITELIST)
    template = '''#!/usr/bin/env python3
"""Generated retained-storage observer. It permits only one guarded measurement."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time

__COPIED__

def observer_config(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink() and path.resolve() == path,
            "Owner policy path changed")
    raw = path.read_bytes()
    require(0 < len(raw) <= 1024 * 1024, "Owner policy size")
    p = json.loads(raw)
    require(isinstance(p, dict) and p.get("schema") == "omc-cluster-owner/1" and p.get("enabled") is True,
            "Owner disabled")
    require(p.get("authority") == "Dimension Walker" and isinstance(p.get("host_uid"), str),
            "Exact personal owner required")
    for field in ("root", "runner", "python", "python_sha256", "max_retained_bytes"):
        require(field in p, "Owner policy field: " + field)
    root = Path(p["root"])
    require(root.is_absolute() and root.is_dir() and not root.is_symlink() and root.resolve() == root,
            "Owner root changed")
    require(Path(p["runner"]).is_file() and not Path(p["runner"]).is_symlink(),
            "Owner runner changed")
    require(Path(p["python"]).is_file() and sha(p["python"]) == p["python_sha256"],
            "Owner interpreter changed")
    p["_path"] = str(path)
    p["policy_sha256"] = hashlib.sha256(raw).hexdigest()
    return p


def owner_identity(p):
    return {name: p[name] for name in ("host_uid", "policy_sha256", "python_sha256")} | {
        "runner_sha256": sha(p["runner"])
    }


# refresh_retained() came from the owner source above. Its identity lookup is
# rebound to the original runner so the observer cannot replace a launch pin.
identity = owner_identity


def guarded_refresh(p, expected, observer_sha256):
    fields = ("host_uid", "policy_sha256", "runner_sha256", "python_sha256", "observer_sha256")
    require(isinstance(expected, dict) and set(expected) == set(fields), "Observer guard fields")
    original = owner_identity(p)
    require(all(expected[name] == original[name] for name in original) and
            expected["observer_sha256"] == observer_sha256, "Observer or owner identity changed")
    result = refresh_retained(p, original)
    return {**original, "observer_sha256": observer_sha256, **result}


def guarded_census(p, expected, approval, observer_sha256, *, show=False):
    fields = ("host_uid", "policy_sha256", "runner_sha256", "python_sha256", "observer_sha256")
    require(isinstance(expected, dict) and set(expected) == set(fields), "Observer guard fields")
    original = owner_identity(p)
    require(all(expected[name] == original[name] for name in original) and
            expected["observer_sha256"] == observer_sha256, "Observer or owner identity changed")
    result = show_retained_census(p, original, approval) if show else census_retained(p, original, approval)
    return {**original, "observer_sha256": observer_sha256, **result}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    parser.add_argument("action", choices=["refresh-retained", "census-retained", "show-retained-census"])
    parser.add_argument("--expected", required=True)
    parser.add_argument("--approval")
    args = parser.parse_args(argv)
    try:
        require(len(args.expected.encode("utf-8")) <= 2048, "Observer guard size")
        observer = sha(__file__)
        policy = observer_config(args.config)
        expected = json.loads(args.expected)
        if args.action == "refresh-retained":
            require(args.approval is None, "Refresh does not accept census approval")
            result = guarded_refresh(policy, expected, observer)
        else:
            require(isinstance(args.approval, str) and len(args.approval.encode("utf-8")) <= 4096,
                    "Census approval is required")
            result = guarded_census(policy, expected, json.loads(args.approval), observer,
                                    show=args.action == "show-retained-census")
        print(json.dumps(result, sort_keys=True))
        return 0
    except Exception as error:
        print(json.dumps({"schema": "omc-retained-refresh/1", "status": "REJECTED",
                          "reason": str(error)[:300]}, sort_keys=True))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
'''
    return textwrap.dedent(template.replace("__COPIED__", copied)).encode("utf-8")


def generated_sha256(source: bytes) -> str:
    return hashlib.sha256(build_observer(source)).hexdigest()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_bytes(build_observer(SOURCE.read_bytes()))
