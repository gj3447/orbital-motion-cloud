#!/usr/bin/env python3
"""Create an immutable D05 catalog candidate from Proxmox parent inventory.

The candidate only adds a physical-host identity to dev-01.  It never replaces
the source catalog, starts a run, reserves capacity, or writes an owner ledger.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
MAX_BYTES = 1024 * 1024
HOST_UID = re.compile(r"(?:ailab:)?host:[^\s:]+\Z")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
TARGETS = {
    "dev-01": {"id": "lxc/307", "type": "lxc", "vmid": 307},
    "inspect-eval-01": {"id": "qemu/309", "type": "qemu", "vmid": 309},
}


def require(value, message):
    if not value:
        raise ValueError(message)


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def regular_json(path):
    path = Path(path).absolute()
    require(path.is_file() and not path.is_symlink(), "Inventory and catalog must be regular files")
    raw = path.read_bytes()
    require(len(raw) <= MAX_BYTES, "Inventory or catalog exceeds 1 MiB")
    return json.loads(raw), raw


def live_inventory(host, runner=subprocess.run):
    require(isinstance(host, str) and NAME.fullmatch(host), "Invalid registered Proxmox host alias")
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
               "-o", "ConnectTimeout=8", host,
               "pvesh get /cluster/resources --type vm --output-format json"]
    result = runner(command, capture_output=True, timeout=30)
    require(result.returncode == 0, "Proxmox inventory command failed")
    require(len(result.stdout) <= MAX_BYTES, "Proxmox inventory exceeds 1 MiB")
    return json.loads(result.stdout), command


def target_row(inventory, name):
    target = TARGETS[name]
    require(isinstance(inventory, list), "Proxmox inventory must be an array")
    matches = [row for row in inventory if isinstance(row, dict) and
               all(row.get(key) == value for key, value in target.items()) and row.get("name") == name]
    require(len(matches) == 1, "Proxmox target identity is missing or ambiguous: " + name)
    row = matches[0]
    require(isinstance(row.get("node"), str) and NAME.fullmatch(row["node"]),
            "Proxmox target parent node is invalid: " + name)
    require(row.get("status") == "running", "Proxmox target is not running: " + name)
    return row


def candidate_catalog(catalog, inventory):
    from scripts import program_launch

    program_launch.validate(catalog)
    program = catalog["programs"].get("hoh-feedback-browser")
    require(isinstance(program, dict), "Fixed HOH feedback program is unavailable")
    for name in TARGETS:
        require(name in program.get("profiles", {}), "HOH feedback profile is unavailable: " + name)
    dev = catalog["nodes"].get("dev-01")
    evaluation = catalog["nodes"].get("inspect-eval-01")
    require(isinstance(dev, dict) and dev.get("uid") == "host:dev-01" and
            dev.get("adapter") == "scratch" and dev.get("authority") == "Dimension Walker" and
            "physical_host_uid" not in dev, "Unexpected dev-01 source catalog binding")
    physical = evaluation.get("physical_host_uid") if isinstance(evaluation, dict) else None
    require(isinstance(physical, str) and HOST_UID.fullmatch(physical) and
            evaluation.get("uid") == "host:inspect-eval-01" and
            evaluation.get("adapter") == "cluster-job" and
            evaluation.get("authority") == "Dimension Walker", "Invalid evaluation physical-host binding")
    dev_row, eval_row = target_row(inventory, "dev-01"), target_row(inventory, "inspect-eval-01")
    require(dev_row["node"] == eval_row["node"], "D05 guests do not share one Proxmox parent")

    candidate = copy.deepcopy(catalog)
    candidate["nodes"]["dev-01"]["physical_host_uid"] = physical
    program_launch.validate(candidate)
    return candidate, {"proxmox_parent": dev_row["node"], "physical_host_uid": physical,
                       "targets": {name: {key: row[key] for key in ("id", "type", "vmid", "name", "node", "status")}
                                   for name, row in (("dev-01", dev_row), ("inspect-eval-01", eval_row))}}


def emit(output_directory, candidate):
    output_directory = Path(output_directory).absolute()
    require(output_directory.is_dir() and not output_directory.is_symlink() and
            output_directory.name == "launch" and output_directory.parent.name == ".local",
            "Candidate output must be this checkout's .local/launch directory")
    raw = json.dumps(candidate, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    digest = sha256(raw)
    path = output_directory / ("catalog.feedback-scratch-physical-" + digest[:16] + ".json")
    if path.exists():
        require(path.is_file() and not path.is_symlink() and path.read_bytes() == raw,
                "Existing content-addressed candidate differs")
    else:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
    return path, digest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--inventory", type=Path)
    source.add_argument("--live-proxmox", action="store_true")
    parser.add_argument("--proxmox-host", default="proxmox")
    args = parser.parse_args(argv)
    catalog, raw_catalog = regular_json(args.catalog)
    if args.inventory:
        inventory, raw_inventory = regular_json(args.inventory)
        inventory_source = {"kind": "FILE", "path": str(args.inventory.absolute()), "sha256": sha256(raw_inventory)}
    else:
        inventory, command = live_inventory(args.proxmox_host)
        raw_inventory = json.dumps(inventory, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
        inventory_source = {"kind": "LIVE_PROXMOX", "command": command, "sha256": sha256(raw_inventory)}
    candidate, mapping = candidate_catalog(catalog, inventory)
    path, digest = emit(args.output_dir, candidate)
    print(json.dumps({"schema": "omc-proxmox-parent-catalog/1", "status": "CREATED_OR_REUSED",
                      "source_catalog": {"path": str(args.catalog.absolute()), "sha256": sha256(raw_catalog)},
                      "inventory": inventory_source, "candidate": {"path": str(path), "sha256": digest},
                      "mapping": mapping, "effects": "CANDIDATE_CATALOG_ONLY"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "REJECTED", "reason": str(error)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
