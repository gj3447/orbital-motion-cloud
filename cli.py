#!/usr/bin/env python3
"""Read module declarations and invoke bounded OMC tools."""
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent
REQUIRED = ("README.md", "AGENTS.md", "docs/WHAT_IS.md", "docs/HOW_TO.md", "APOSTLE_MODULE.json")


def errors(data):
    problems = []
    if not isinstance(data, dict) or data.get("schema") != "apostle-module/1":
        return ["Unsupported manifest schema"]
    identity = data.get("identity", {})
    position = identity.get("position")
    if type(position) is not int or not 1 <= position <= 12:
        problems.append("Position must be an integer from 1 to 12")
    elif identity.get("slot_uid") != f"metahumotonic:apostle-slot:{position:02d}":
        problems.append("Slot UID must match position")
    if not isinstance(identity.get("korean_name"), str) or not identity["korean_name"].strip():
        problems.append("Korean name is required")
    pending = identity.get("selection_state") == "CONFLICT_PENDING"
    if pending:
        if identity.get("stable_entity_uid") is not None or identity.get("english_name") is not None:
            problems.append("Pending slot cannot select a persona or English name")
        if not data.get("candidates") or data.get("repository_role", {}).get("state") != "SLOT_WORKSPACE":
            problems.append("Pending slot needs candidates and a neutral workspace role")
    elif any(not isinstance(identity.get(key), str) or not identity[key].strip()
             for key in ("stable_entity_uid", "english_name")):
        problems.append("Selected identity needs an entity UID and English name")
    pins = data.get("source_pins")
    if not isinstance(pins, list) or not pins:
        problems.append("Source pins are required")
    else:
        for pin in pins:
            if not isinstance(pin, dict):
                problems.append("Invalid source pin")
                continue
            snapshot, original = pin.get("dashboard_snapshot", {}), pin.get("original_source", {})
            if not isinstance(snapshot, dict) or not isinstance(original, dict):
                problems.append("Source and snapshot locators are required")
                continue
            digest, revision = snapshot.get("sha256"), original.get("revision")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                problems.append("Snapshot SHA-256 is invalid")
            if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{40}", revision):
                problems.append("Original source Git revision is invalid")
            if any(not isinstance(original.get(key), str) or not original[key] for key in ("owner", "repository", "path")):
                problems.append("Original source locator is incomplete")
    role = data.get("runtime_role", {})
    if role.get("state") == "UNASSIGNED":
        if role.get("authority") != "UNASSIGNED" or role.get("label") is not None:
            problems.append("Unassigned role cannot claim an assignment")
    elif role.get("state") == "USER_ASSIGNED":
        if pending or role.get("authority") != "USER_PRIMARY" or not isinstance(role.get("label"), str) or not role["label"].strip():
            problems.append("Assigned role needs a selected identity and user authority")
    else:
        problems.append("Unknown runtime role state")
    return problems


def main():
    if sys.argv[1:2] == ["placement"]:
        from scripts import placement
        return placement.main(sys.argv[2:])
    if sys.argv[1:2] == ["trinity"]:
        from scripts import omc_trinity
        return omc_trinity.main(sys.argv[2:])
    if len(sys.argv) == 1 or sys.argv[1] in ("-h", "--help"):
        print("OMC roles: cli.py trinity list|show|work|locate|review|graph|check\nHOH membership graph: cli.py hoh policy|live|project|query|check\nClosed-resource placement: cli.py placement --host REGISTRY auto [--apply]", file=sys.stderr)
    if sys.argv[1:2] == ["hoh"]:
        from scripts import hoh_entry
        return hoh_entry.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "private":
        from scripts import dw_private
        try:
            return dw_private.main(sys.argv[2:])
        except (ValueError, OSError) as error:
            print("private: " + str(error)[:600], file=sys.stderr)
            return 1
    if len(sys.argv) >= 2 and sys.argv[1] == "secret":
        from scripts import secret_envelope
        try:
            return secret_envelope.main(sys.argv[2:])
        except (ValueError, OSError) as error:
            print("secret: " + str(error)[:600], file=sys.stderr)
            return 1
    if len(sys.argv) >= 2 and sys.argv[1] == "market":
        import os
        if len(sys.argv) >= 3 and sys.argv[2] in {"hswm", "readiness"}:
            script = "hswm_market.py" if sys.argv[2] == "hswm" else "market_readiness.py"
            os.execv(sys.executable, [sys.executable, str(ROOT.parent / "metahumocoin/tools" / script), *sys.argv[3:]])
        os.execv(sys.executable, [sys.executable, str(ROOT.parent / "metahumocoin/tools/market_service.py"), *sys.argv[2:]])
    if len(sys.argv) >= 2 and sys.argv[1] == "architecture":
        import os
        os.execvp("node", ["node", str(ROOT / "scripts/architecture_graph.mjs"), *sys.argv[2:]])
    if len(sys.argv) >= 2 and sys.argv[1] == "development":
        import os
        args = sys.argv[2:] or ["development"]
        os.execv(sys.executable, [sys.executable, str(ROOT / "scripts/development_plan.py"), *args])
    if len(sys.argv) >= 2 and sys.argv[1] == "tool-evaluation":
        import os
        os.execvp("node", ["node", str(ROOT / "scripts/tool_growth_evaluation.mjs"), *sys.argv[2:]])
    if len(sys.argv) >= 2 and sys.argv[1] == "import":
        from scripts import ailab_import
        return ailab_import.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "run":
        from scripts import program_launch
        return program_launch.main(["exec", *sys.argv[2:]])
    if len(sys.argv) >= 2 and sys.argv[1] == "rollout":
        from scripts import versioned_rollout
        return versioned_rollout.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "launch":
        from scripts import program_launch
        return program_launch.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "async-evidence":
        from scripts import async_phase_evidence
        try:
            return async_phase_evidence.main(sys.argv[2:])
        except (OSError, TypeError, ValueError) as error:
            print(json.dumps({"status": "REJECTED", "reason": str(error)[:200]}, ensure_ascii=False), file=sys.stderr)
            return 2
    if len(sys.argv) >= 2 and sys.argv[1] == "nodes":
        from scripts import fleet_nodes
        return fleet_nodes.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "philosophy":
        from scripts import omc_presentation
        return omc_presentation.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "definition":
        from scripts import omc_definitions
        return omc_definitions.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "agents":
        from scripts import agents
        return agents.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "ops":
        from scripts import ops
        return ops.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "request":
        import os
        os.execvp("node", ["node", str(ROOT / "scripts/request_hoh.mjs"), *sys.argv[2:]])
    if len(sys.argv) >= 2 and sys.argv[1] == "snapshot":
        from scripts import p2p_hswm_receiver
        return p2p_hswm_receiver.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "p2p":
        from scripts import p2p_transfer
        return p2p_transfer.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "canonical":
        from scripts import rebalance_canonical
        return rebalance_canonical.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "rebalance":
        from scripts import rebalance_cycle
        return rebalance_cycle.main(sys.argv[2:])
    if len(sys.argv) >= 2 and sys.argv[1] == "knowledge":
        from scripts import rebalance_knowledge
        return rebalance_knowledge.main(sys.argv[2:])
    command = sys.argv[1] if len(sys.argv) == 2 else ""
    if command not in {"identity", "show", "check"}:
        raise SystemExit("usage: cli.py private status|run|show|revoke|recover | secret keygen|recipient|sender|seal|packet|open|show|revoke|log|problems | market offers|init|upgrade|buy|advance|show|cancel|status|graph|demo | development [roadmap|triage|focus|continue|check|query|show|status|diagnose|resolve|remaining|loop|bhgman|acceptance|export] | tool-evaluation prepare|worker-input|evaluate | architecture check|questions|query|why|show|export | nodes refresh|status|graph | launch list|graph|check|pool-register|pool-status|register|plan|compare-plan|feedback-plan|verify-feedback|run|show|reconcile|cancel|retire|connect | rollout select|review|run | async-evidence record-phase|audit | identity|show|check | philosophy hydrate|check|query|show | definition check|list|query|proposal | agents catalog|inspect|run|show | ops catalog|inspect|query|native|memory|route-plan|route-apply|cycle|loop|serve-metrics")
    try:
        raw = (ROOT / "APOSTLE_MODULE.json").read_bytes()
        data = json.loads(raw)
        if command == "check":
            problems = errors(data) + ["Missing file: " + path for path in REQUIRED if not (ROOT / path).is_file()]
            from scripts.graph_checks import check_all
            graph_checks = check_all(ROOT)
            problems += ["Local graph/content check failed: " + name for name in graph_checks["errors"]]
            value = {"ok": not problems, "errors": problems, "schema": data.get("schema"),
                     "identity": data.get("identity"), "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                     "pin_verification": "PIN_METADATA_ONLY", "graph_checks": graph_checks}
        else:
            value = data["identity"] if command == "identity" else data
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(value, ensure_ascii=False, sort_keys=True))
    return 0 if command != "check" or value["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
