#!/usr/bin/env python3
"""Build a bounded CHU network input from the live shared resource ledger.

It records stable registered identities separately from one timed owner
observation.  It never probes bandwidth, runs a remote shell, reserves a
resource, or treats OS headroom as an owner allocation.
"""
import argparse
import hashlib
import json
import copy
import time
from pathlib import Path
from datetime import datetime, timezone

try:
    from .rebalance_broker import owner_call, verify_shared_owner
    from .placement import atomic, load, pin as file_pin
    from .network_transfer import validate_profile, profile_state
except ImportError:
    from rebalance_broker import owner_call, verify_shared_owner
    from placement import atomic, load, pin as file_pin
    from network_transfer import validate_profile, profile_state

SCHEMA = "omc-chu-network-input/1"
OBSERVED_HOSTS = ("host:dev-01", "host:pve", "host:dgx")
USER_CANON_RELATIVE_PATH = "records/2026-10-17/network-metahumo-canon/user-verbatim.txt"
USER_CANON_TEXT = ("싹다 가져와서 표준 그래프 엔지니어링으로 구축해줘봐봐 ㅇㅇ 그리고 이미 그 delltower 의 10G 컴퓨터는 메타휴모 화 됏어 ㅇㅇ "
                   "우리 내부망은 디멘션 워커라고 보면돼고\n")


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def pin(path):
    return file_pin(path)["sha256"]


def semantic_context():
    """Return an attributed interpretation of the immutable user source.

    This is not inventory, admission, a host identity merge, or a throughput
    observation.  The collection is deliberately optional in the CHU contract.
    """
    repository = Path(__file__).resolve().parents[1]
    relative = Path(USER_CANON_RELATIVE_PATH)
    require(not relative.is_absolute() and '..' not in relative.parts, 'unsafe network user source path')
    source_path = repository / relative
    require(not any((repository / Path(*relative.parts[:index])).is_symlink() for index in range(1, len(relative.parts) + 1)) and
            source_path.is_file() and not source_path.is_symlink() and source_path.resolve().is_relative_to(repository.resolve()),
            'network user source is missing or unsafe')
    raw = source_path.read_bytes()
    require(raw.decode("utf-8") == USER_CANON_TEXT, "network user source bytes changed")
    source = {"path": USER_CANON_RELATIVE_PATH, "sha256": hashlib.sha256(raw).hexdigest(),
              "authority": "USER_PRIMARY"}
    return [{"schema": "omc-network-semantic-context/1", "authority": "SECONDARY_AI",
             "user_source": source,
             "claims": [
                 {"uid": "omc:claim:2026-10-17:delltower-metahumo-role", "kind": "USER_DECLARED_ROLE_BINDING",
                  "authority": "SECONDARY_AI", "source_authority": "USER_PRIMARY", "evidence": source,
                  "user_excerpt": USER_CANON_TEXT.rstrip("\n"), "subject_alias": "delltower 10G 컴퓨터",
                  "candidate_subject_uids": ["host:delltower-precision-7960"],
                  "identity_resolution": "LEGACY_ALIAS_MATCH_NOT_HARDWARE_IDENTITY_CONFIRMED",
                  "asserted_value": "METAHUMO_ENABLED", "measurement_status": "NOT_MEASURED"},
                 {"uid": "omc:claim:2026-10-17:internal-network-dimension-walker", "kind": "USER_DECLARED_NETWORK_CONTEXT",
                  "authority": "SECONDARY_AI", "source_authority": "USER_PRIMARY", "evidence": source,
                  "user_excerpt": USER_CANON_TEXT.rstrip("\n"), "subject_uid": "omc:network:personal",
                  "identity_resolution": "CONTEXT_LABEL_NOT_ENTITY_BINDING",
                  "asserted_value": "DIMENSION_WALKER", "measurement_status": "NOT_MEASURED"}
             ]}]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def bounded_owner_status(root):
    """Read only the owner fields that this observation contract consumes.

    ``resource_broker.py status`` deliberately includes up to 100 full job
    payloads for its UI.  Network CHU never consumes those payloads or grants a
    reservation, so this view reads only policy and bounded observation bytes.
    It makes no ledger or dispatch-readiness claim.
    """
    root = Path(root).resolve()

    def regular(relative, limit):
        path = root / relative
        require(not any(item.is_symlink() for item in (path, *path.parents) if item == root or root in item.parents),
                "owner status path contains symlink")
        require(path.is_file() and path.stat().st_size <= limit, "owner status source exceeds bound")
        return path

    policy_path = regular(Path("graph/resource-policy.json"), 256 * 1024)
    policy_raw = policy_path.read_bytes()
    policy = json.loads(policy_raw)
    require(policy.get("schema") == "resource-policy/1" and isinstance(policy.get("remote_gpu"), dict),
            "owner resource policy is invalid")
    snapshot_path = regular(Path(".cache/resource-broker/observations.json"), 2 * 1024 * 1024)
    snapshot_raw = snapshot_path.read_bytes()
    snapshot = json.loads(snapshot_raw)
    require(isinstance(snapshot, dict) and isinstance(snapshot.get("hosts"), list) and
            isinstance(snapshot.get("parent_constraints", []), list) and isinstance(snapshot.get("collected_at"), str),
            "owner observation snapshot is invalid")
    return {"schema": "omc-owner-observation-view/1", "policy": policy, "ledger_state": "NOT_READ",
            "dispatch_readiness": "UNKNOWN", "resources": snapshot["hosts"],
            "parent_constraints": snapshot.get("parent_constraints", []), "observation_at": snapshot["collected_at"],
            "observation_fresh": "NOT_DERIVED_FROM_SNAPSHOT_TIMESTAMP", "execution_authority": False,
            "status_scope": "BOUNDED_OWNER_POLICY_AND_OBSERVATION; LEDGER_AND_JOB_PAYLOADS_NOT_READ",
            "consumed_source_pins": {"graph/resource-policy.json": hashlib.sha256(policy_raw).hexdigest(),
                                     ".cache/resource-broker/observations.json": hashlib.sha256(snapshot_raw).hexdigest()}}


def load_registry(root):
    raw = json.loads((root / "graph/hosts.json").read_text())
    by_uid = {row["uid"]: row for row in raw["hosts"]}
    selected = [row for row in raw["hosts"] if row.get("scope") == "personal" and
                (str(row.get("uid", "")).startswith("host:") or str(row.get("uid", "")).startswith("router:"))]
    host_uids = tuple(row["uid"] for row in selected if row["uid"].startswith("host:"))
    router_uids = tuple(row["uid"] for row in selected if row["uid"].startswith("router:"))
    require(set(OBSERVED_HOSTS) <= set(host_uids), "observed host is absent from personal owner registry")
    return by_uid, host_uids, router_uids


def load_entities(by_uid, host_uids, router_uids, gpu):
    entities = [{"uid": uid, "kind": "Router" if uid.startswith("router:") else "Host",
                 "label": by_uid[uid]["label"], "role": by_uid[uid]["role"], "scope": by_uid[uid]["scope"],
                 "observation_status": "OBSERVED_IN_CURRENT_OWNER_LEDGER" if uid in OBSERVED_HOSTS else
                                       "UNOBSERVED_IN_CURRENT_OWNER_LEDGER"}
                for uid in host_uids + router_uids]
    entities.append({"uid": "device:" + gpu["uuid"], "kind": "GPU", "host_uid": "host:dgx",
                     "label": gpu["name"], "memory_kind": gpu["memory_kind"]})
    return entities


def admission(host_uids):
    return {uid: {"cpu": "UNKNOWN", "memory": "UNKNOWN", "gpu": "UNKNOWN",
                  "basis": "OWNER_LEASE_REQUIRED"} for uid in host_uids}


def route_entities_and_relations(root, selected):
    graph = json.loads((Path(root) / "graph/fleet.graph.json").read_text())
    edges = [edge for edge in graph.get("edges", []) if edge.get("type") in {"TARGETS", "VIA"}]
    routes = []
    for node in graph.get("nodes", []):
        if node.get("type") != "AccessRoute":
            continue
        incident = [edge for edge in edges if edge.get("source") == node.get("uid")]
        targets = [edge for edge in incident if edge.get("type") == "TARGETS"]
        if not targets or not any(edge.get("target") in selected for edge in targets):
            continue
        if any(edge.get("target") not in selected for edge in incident):
            continue
        routes.append({"uid": node["uid"], "kind": "AccessRoute", "label": node["uid"],
                       "registration": {"source_authority": node.get("authority", "UNKNOWN"),
                                        "source_state": node.get("state", "UNKNOWN"),
                                        "source_refs": node.get("sources", []),
                                        "transport": node.get("transport", "UNKNOWN"),
                                        "evidence": "REGISTERED_NOT_LIVE_VERIFIED"}})
    route_uids = {row["uid"] for row in routes}
    return routes, route_uids


def registered_relations(root, selected):
    graph = json.loads((Path(root) / "graph/fleet.graph.json").read_text())
    result = []
    for edge in graph.get("edges", []):
        source, target = edge.get("source"), edge.get("target")
        if source not in selected or target not in selected:
            continue
        require(isinstance(edge.get("uid"), str) and isinstance(edge.get("type"), str), "invalid selected graph edge")
        result.append({"uid": edge["uid"], "source_uid": source, "target_uid": target,
                       "original_type": edge["type"], "source_authority": edge.get("authority", "UNKNOWN"),
                       "source_state": edge.get("state", "UNKNOWN"), "source_refs": edge.get("sources", []),
                       "evidence": "REGISTERED_NOT_LIVE_VERIFIED"})
    return sorted(result, key=lambda row: row["uid"])


def documented_parent_constraints(by_uid, selected_hosts):
    result = []
    for uid in selected_hosts:
        row, parent = by_uid[uid], by_uid[uid].get("parent")
        if uid == "host:dev-01" or parent not in selected_hosts:
            continue
        result.append({"relation": "DOCUMENTED_PARENT", "owner_host_uid": parent, "target_host_uid": uid,
                       "source_path": "graph/hosts.json", "source_authority": "DOCUMENTED_REGISTRY",
                       "evidence": "REGISTERED_NOT_LIVE_VERIFIED",
                       "rule": "Parent relation is documented only; do not derive or sum capacity from it."})
    return result


def epoch(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    require(value.tzinfo is not None and value.utcoffset() is not None, "observed_at must be timezone-aware")
    return value.astimezone(timezone.utc).timestamp()


def host_row(row, admissions, ttl_seconds):
    observation = row["observation"]
    machine = observation["machine"]
    gpu = observation.get("gpus", [])
    base = {"schema": "resource-status/1#host-observation", "authority": "OBSERVED",
            "host_uid": row["host_uid"], "vantage_host_uid": row["vantage_host_uid"],
            "observed_at": observation["observed_at"], "boot_id": observation["boot_id"],
            "observed_at_epoch": epoch(observation["observed_at"]), "ttl_seconds": ttl_seconds,
            "transport": row["transport"], "machine": machine, "cpu": machine["cpu"], "memory": machine["memory"],
            "cgroup": observation.get("cgroup", {}), "pressure": observation.get("pressure", {}),
            "gpu": {"status": observation.get("gpus_status", "UNKNOWN")}, "status": row.get("status", "UNKNOWN"),
            "admission": admissions[row["host_uid"]]}
    if row["host_uid"] == "host:dgx":
        require(len(gpu) == 1 and gpu[0].get("uuid") == "GPU-ffed5bca-3452-8e9e-03fb-b2a4d8f40bc5" and
                gpu[0].get("name") == "NVIDIA GB10" and gpu[0].get("memory_kind") == "UMA_SHARED",
                "unexpected DGX GPU identity")
        base["gpu"] = {"uid": "device:" + gpu[0]["uuid"], "status": gpu[0]["status"],
                       "utilization_percent": gpu[0].get("utilization_percent"),
                       "dedicated_memory_bytes": "UNKNOWN", "shared_memory": True,
                       "allocation_state": "UNKNOWN", "raw": gpu[0]}
    return base


def import_transfers(data, measurements, root, now):
    require(isinstance(measurements, dict) and measurements.get('schema') == 'omc-ssh-transfer-measurements/1',
            'unknown transfer measurement collection')
    require(measurements.get('status') == 'VERIFIED', 'transfer collection failed or incomplete')
    profiles = measurements.get('profiles')
    require(isinstance(profiles, list) and len(profiles) == 2, 'two complete directional profiles required')
    proof = measurements.get('provenance', {})
    require(proof.get('operation_scope') == 'DIAGNOSTIC_NOT_RESOURCE_LEASE' and
            proof.get('total_payload_bytes') == 8 * 1048576, 'bounded transfer provenance required')
    require(proof.get('fleet_sha256') == pin(root / 'scripts/fleet.py') and
            proof.get('hosts_sha256') == pin(root / 'graph/hosts.json'), 'transfer owner source pins changed')
    boots = {o['host_uid']: o['boot_id'] for o in data['observations'] if 'host_uid' in o and
             0 <= now - o['observed_at_epoch'] <= o['ttl_seconds']}
    expected_boots = {uid: boots.get(uid) for uid in ('host:dev-01', 'host:dgx')}
    require(proof.get('source_boots_before') == proof.get('source_boots_after') == expected_boots,
            'transfer before/after boot proof mismatch')
    registered_dgx = [row for row in json.loads((root / 'graph/hosts.json').read_text())['hosts']
                      if row.get('uid') == 'host:dgx']
    require(len(registered_dgx) == 1 and proof.get('route_digest') == 'sha256:' + sha(registered_dgx[0]),
            'transfer registered route changed')
    directions, uids = set(), set()
    for profile in profiles:
        validate_profile(profile)
        state = profile_state(profile, boots, now)
        require(state['status'] == 'VERIFIED', 'transfer measurement not eligible: ' + str(state.get('reason')))
        require(profile['uid'] not in uids, 'duplicate transfer profile UID')
        uids.add(profile['uid'])
        directions.add((profile['from_host_uid'], profile['to_host_uid']))
        require(profile['observer_host_uid'] == 'host:dev-01' and
                profile['definition'].get('route_uid') == proof.get('route_uid') and
                profile['definition'].get('route_digest') == proof.get('route_digest'), 'transfer route proof mismatch')
    require(directions == {('host:dev-01', 'host:dgx'), ('host:dgx', 'host:dev-01')}, 'unexpected transfer directions')
    data['transport_profiles'] = copy.deepcopy(profiles)
    data['owner_runtime']['transfer_measurements_sha256'] = sha(measurements)
    data['owner_runtime']['transfer_measurements_digest_kind'] = 'CANONICAL_JSON'
    return data


def build(root, status, measurements=None, now=None):
    full_status = status.get("schema") == "resource-status/1"
    bounded_view = status.get("schema") == "omc-owner-observation-view/1"
    require((full_status and status.get("ledger_state") == "READY") or
            (bounded_view and status.get("ledger_state") == "NOT_READ" and
             status.get("dispatch_readiness") == "UNKNOWN" and status.get("execution_authority") is False),
            "owner status/view is not valid")
    by_uid, host_uids, router_uids = load_registry(root)
    rows = {row["host_uid"]: row for row in status.get("resources", [])}
    require(set(OBSERVED_HOSTS) <= set(rows), "resource status missing required host")
    parent = [row for row in status.get("parent_constraints", [])
              if row.get("owner_host_uid") == "host:pve" and row.get("target_host_uid") == "host:dev-01"
              and row.get("target_id") == "307"]
    require(len(parent) == 1, "expected one PVE CT307 parent constraint")
    ttl_seconds = status.get("policy", {}).get("observation_ttl_seconds")
    require(type(ttl_seconds) is int and 0 < ttl_seconds <= 300, "owner observation TTL is invalid")
    parent = parent[0]
    parent = {**parent, "observed_at_epoch": epoch(parent["observed_at"]), "ttl_seconds": ttl_seconds}
    actual = admission(host_uids)
    root = Path(root)
    dgx_gpus = rows["host:dgx"]["observation"].get("gpus")
    require(isinstance(dgx_gpus, list) and len(dgx_gpus) == 1 and isinstance(dgx_gpus[0], dict),
            "unexpected DGX GPU identity")
    dgx_gpu = dgx_gpus[0]
    require(status.get("policy", {}).get("remote_gpu", {}).get("uuid") == dgx_gpu["uuid"],
            "owner policy GPU UUID does not match observed DGX GPU")
    entities = load_entities(by_uid, host_uids, router_uids, dgx_gpu)
    routes, route_uids = route_entities_and_relations(root, set(host_uids + router_uids))
    entities += routes
    result = {"schema": SCHEMA, "authority": "OBSERVED_AND_DOCUMENTED",
            "generated_at": status["observation_at"],
            "owner_runtime": {"ledger_root": str(root), "ledger_status_schema": status["schema"],
              "ledger_state": status["ledger_state"], "observation_fresh_at_collection": status.get("observation_fresh"),
              "execution_authority": status.get("execution_authority"), "owner_status_sha256": sha(status),
              "owner_status_digest_kind": "CANONICAL_JSON",
              "owner_status_scope": status.get("status_scope", "FULL_OWNER_STATUS"),
              "consumed_source_pins": status.get("consumed_source_pins", {}),
              "source_pins": {name: pin(root / name) for name in ("graph/hosts.json", "graph/fleet.graph.json",
                              "graph/fleet.usl.json", "graph/resource-policy.json", "scripts/fleet.py", "scripts/resource_broker.py")}},
            "entities": entities,
            "observations": [host_row(rows[uid], actual, ttl_seconds) for uid in OBSERVED_HOSTS] + [parent],
            "admission": actual,
            "non_additivity": [{"relation": "CONTAINS_RESOURCE_CONSTRAINT_TARGET", "container_host_uid": "host:pve",
                                  "contained_host_uid": "host:dev-01", "owner_host_uid": "host:pve",
                                  "target_host_uid": "host:dev-01", "target_kind": "proxmox-lxc", "target_id": "307",
                                  "evidence": "OBSERVED", "rule": "Never sum the container and contained host CPU or memory capacity."}] +
                               documented_parent_constraints(by_uid, set(host_uids)),
            "registered_relations": registered_relations(root, set(host_uids + router_uids) | route_uids),
            "semantic_context": semantic_context(),
            "links": [{"schema": "omc-directed-network-observation/1", "uid": "omc:link:dev-01:dgx",
                         "from_host_uid": "host:dev-01", "to_host_uid": "host:dgx", "bandwidth_bytes_per_second": "UNKNOWN",
                         "latency_us": "UNKNOWN", "status": "UNMEASURED", "reason": "No bandwidth or latency probe was run."},
                      {"schema": "omc-directed-network-observation/1", "uid": "omc:link:dgx:dev-01",
                         "from_host_uid": "host:dgx", "to_host_uid": "host:dev-01", "bandwidth_bytes_per_second": "UNKNOWN",
                         "latency_us": "UNKNOWN", "status": "UNMEASURED", "reason": "No bandwidth or latency probe was run."}],
            "safety_contract": {"scheduler_action": "NONE", "placement_action": "NONE", "reservation_action": "NONE"}}
    return result if measurements is None else import_transfers(result, measurements, root, time.time() if now is None else now)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--refresh", action="store_true", help="run the existing owner observation collector once")
    parser.add_argument("--transfer-measurements", help="import a complete fresh bounded SSH diagnostic collection")
    args = parser.parse_args(argv)
    try:
        root = Path(args.owner).resolve()
        verify_shared_owner(root)
        if args.refresh:
            owner_call(root, "observe")
        value = build(root, bounded_owner_status(root),
                      load(args.transfer_measurements) if args.transfer_measurements else None)
        atomic(args.out, value)
        print(json.dumps({"schema": SCHEMA, "out": str(Path(args.out)), "sha256": pin(args.out)}, ensure_ascii=False))
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
