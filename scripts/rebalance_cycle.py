#!/usr/bin/env python3
"""Bounded, resumable bridge from the registered proposer to one runtime canary.

The cycle has no scheduler or reservation state of its own.  It pins the inputs
used for a single broker job, then delegates every owner effect to the existing
broker and runtime journals.
"""
import argparse
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    from . import rebalance_broker as broker
    from . import rebalance_finalize as finalizer
    from . import rebalance_runtime as runtime
    from .placement import atomic, digest, load, require
    from .rebalance_runtime import locked
except ImportError:
    import rebalance_broker as broker
    import rebalance_finalize as finalizer
    import rebalance_runtime as runtime
    from placement import atomic, digest, load, require
    from rebalance_runtime import locked

MAX_PASSES = 16
MAX_WALL = 900
TERMINAL = {"COMPLETE", "ROLLED_BACK", "HOLD", "FAILED"}


def _absolute(path):
    path = Path(path).absolute()
    require(path.is_absolute() and not path.is_symlink(), "absolute regular path required")
    return path


def _pin(path):
    path = _absolute(path)
    require(path.is_file(), "missing input")
    raw = path.read_bytes()
    return {"path": str(path), "bytes_sha256": hashlib.sha256(raw).hexdigest()}


def _read_pin(pin):
    path = Path(pin["path"])
    require(path.is_file() and not path.is_symlink(), "mutable cycle input missing")
    require(hashlib.sha256(path.read_bytes()).hexdigest() == pin["bytes_sha256"],
            "mutable cycle input drift")
    return load(path)


def _write(path, value):
    atomic(Path(path), value)


def _now(value):
    value = time.time() if value is None else value
    require(type(value) in (int, float) and math.isfinite(value), "finite epoch required")
    return value


def _cycle(path):
    value = load(path)
    require(value.get("schema") == "omc-rebalance-cycle/1", "bad cycle")
    return value


def _runtime_dir(cycle):
    return Path(cycle["runtime_state"]).parent / "operations" / cycle["operation"]


def _runtime_started(cycle):
    directory = _runtime_dir(cycle)
    return any((directory / name).is_file()
               for name in ("intent.json", "prepared-result.json", "result.json"))


def _current_inputs(cycle):
    """Reject changes before an effect; permit only same-operation recovery.

    Runtime commits necessarily change its durable state.  Once the matching
    runtime journal exists, that one file is read live for recovery, while all
    admission/configuration inputs retain their original byte pins.
    """
    values = {}
    runtime_pin = cycle["runtime_state_pin"]
    if _runtime_started(cycle):
        runtime_path = Path(runtime_pin["path"])
        require(runtime_path.is_file() and not runtime_path.is_symlink(), "runtime state missing")
    else:
        _read_pin(runtime_pin)
    runtime_finished = (_runtime_dir(cycle) / "result.json").is_file()
    for name, pin in cycle["inputs"].items():
        if name == "state" and _runtime_started(cycle):
            path = Path(pin["path"])
            require(path.is_file() and not path.is_symlink(), "runtime state missing")
            values[name] = load(path)
        elif name == "feedback" and runtime_finished:
            # Finalizing learning legitimately changes feedback before a crash
            # can persist the cycle receipt. The same result journal is the
            # only authority for allowing this recovery read.
            path = Path(pin["path"])
            require(path.is_file() and not path.is_symlink(), "feedback missing")
            values[name] = load(path)
        else:
            values[name] = _read_pin(pin)
    return values


def init_cycle(path, *, owner, operation, runtime_state, feedback, registry, state,
               observations, config, service_uid, gpu_uuid, knowledge=False, now=None):
    """Pin one proposer input and create a read-only coordinator record."""
    path = _absolute(path)
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", operation), "bad operation")
    require(not path.exists(), "cycle already exists")
    now = _now(now)
    runtime_state = _absolute(runtime_state)
    owner = _absolute(owner)
    supplied = {name: _absolute(value) for name, value in {
        "runtime_state": runtime_state, "feedback": feedback, "registry": registry,
        "state": state, "observations": observations, "config": config,
    }.items()}
    # Keep the complete filename so cycles with different extensions cannot
    # accidentally share immutable artifacts or a broker operation journal.
    bundle_path = path.with_name(path.name + ".bundle.json")
    config_path = path.with_name(path.name + ".config.json")
    broker_operation_path = path.with_name(path.name + ".broker-operation.json")
    artifacts = [path, bundle_path, config_path, broker_operation_path]
    require(len({str(item) for item in artifacts}) == len(artifacts) and
            not ({str(item) for item in artifacts} & {str(owner), *(str(item) for item in supplied.values())}),
            "cycle artifact/input path collision")
    # Serialize initialization of this cycle. A crash leaving partial
    # artifacts is refused on retry rather than overwriting those artifacts.
    with locked(path):
        require(not any(item.exists() or item.is_symlink() for item in artifacts),
                "cycle or immutable artifact already exists")
        inputs = {name: _pin(value) for name, value in supplied.items() if name != "runtime_state"}
        values = {name: _read_pin(pin) for name, pin in inputs.items()}
        require(digest(values["state"]) == digest(load(runtime_state)),
                "planner state and runtime state differ")
        history, derived = finalizer.planner_inputs(values["registry"], values["feedback"])
        # prepare only builds a bounded input; it never contacts the owner.
        bundle = broker.prepare(derived, values["state"], values["observations"],
                                service_uid, gpu_uuid, history, now, with_knowledge=knowledge)
        _write(bundle_path, bundle)
        # Runtime consumes an immutable configuration artifact, not a mutable
        # path supplied at a later step. Original config pin detects drift.
        _write(config_path, values["config"])
        value = {
            "schema": "omc-rebalance-cycle/1", "operation": operation,
            "owner": str(owner), "runtime_state": str(runtime_state),
            "runtime_state_pin": _pin(runtime_state),
            "created_at_epoch": now, "deadline_epoch": now + MAX_WALL,
            "passes": 0, "status": "READY_TO_INFER", "inputs": inputs,
            "bundle": _pin(bundle_path), "config_artifact": _pin(config_path),
            "broker_operation": str(broker_operation_path),
            "runtime_result": None,
        }
        _write(path, value)
        return value


def advance(path, now=None, broker_run=broker.run, consume=broker.consume,
            apply=runtime.apply_with_feedback):
    """Make one broker *or* one runtime pass, never both in one invocation."""
    path = _absolute(path)
    now = _now(now)
    # Cycle lock is deliberately outermost. Runtime then preserves its required
    # feedback -> state order inside apply_with_feedback.
    with locked(path):
        cycle = _cycle(path)
        if cycle["status"] in TERMINAL or cycle["status"] == "WAITING_OWNER_RECONCILIATION":
            return cycle
        if cycle["passes"] >= MAX_PASSES:
            cycle["status"] = "WAITING_OWNER_RECONCILIATION"
            cycle["reason"] = "cycle pass bound reached"
            _write(path, cycle)
            return cycle
        values = _current_inputs(cycle)
        bundle = _read_pin(cycle["bundle"])
        config = _read_pin(cycle["config_artifact"])
        cycle["passes"] += 1
        # The pass budget is durable before a broker/runtime call: a process
        # death after an external effect cannot produce unlimited retries.
        _write(path, cycle)
        expired = now >= cycle["deadline_epoch"]
        if cycle["status"] in {"READY_TO_INFER", "WAITING_INFERENCE"}:
            # broker.run can dispatch a QUEUED job. After deadline it is not
            # safe to call that combined submit/dispatch API at all; leave the
            # same durable operation for an owner-specific reconciler.
            if expired:
                cycle["status"] = "WAITING_OWNER_RECONCILIATION"
                cycle["reason"] = "deadline forbids broker dispatch"
                _write(path, cycle)
                return cycle
            result = broker_run(cycle["owner"], Path(cycle["broker_operation"]),
                                bundle, cycle["operation"])
            job = result["job"]
            cycle["broker_pass"] = result
            if job.get("state") not in broker.TERMINAL:
                cycle["status"] = "WAITING_INFERENCE"
            elif job.get("state") != "SUCCEEDED":
                cycle["status"] = "FAILED"
                cycle["reason"] = "inference terminal " + str(job.get("state"))
            else:
                proposal = consume(bundle, job, now)
                cycle["proposal"] = proposal
                cycle["status"] = "READY_TO_APPLY" if proposal["plan"].get("status") == "READY" else "HOLD"
            _write(path, cycle)
            return cycle
        if cycle["status"] == "READY_TO_APPLY":
            # Apply is a canary owner effect. Past deadline we leave a durable,
            # explicit state for an operator; we never start it late.
            # An intent/reserve journal is not a receipt: recover=True could
            # still issue owner phases. At deadline only a completed result is
            # safe to feed through feedback replay; all other recovery waits.
            if expired and not (_runtime_dir(cycle) / "result.json").is_file():
                cycle["status"] = "WAITING_OWNER_RECONCILIATION"
                cycle["reason"] = "deadline before runtime completion"
                _write(path, cycle)
                return cycle
            result = apply(Path(cycle["inputs"]["feedback"]["path"]), values["registry"], Path(cycle["runtime_state"]),
                           cycle["proposal"]["plan"], values["observations"], config,
                           cycle["operation"], recover=_runtime_started(cycle),
                           proposal_result=cycle["proposal"], finalize=True)
            cycle["runtime_result"] = result
            cycle["status"] = result["status"]
            _write(path, cycle)
            return cycle
        raise ValueError("unknown cycle state")


def observe_disks(catalog_path, registry_path, observations_path, out):
    from scripts import launch_pool, program_launch
    catalog = program_launch.validate(load(catalog_path))
    pools = {}
    for node in catalog["nodes"].values():
        binding = node.get("physical_pool")
        if binding is not None:
            launch_pool.check_binding(binding)
            uid = binding["pool_uuid"]
            require(pools.setdefault(uid, binding) == binding, "Conflicting physical pool bindings")
    registry = load(registry_path)
    observations = load(observations_path)
    bindings = registry.get("disk_pools")
    require(isinstance(bindings, dict) and 0 < len(bindings) <= 64, "Disk pool registration required")
    for uid, owner in bindings.items():
        require(uid in pools, "No registered physical pool " + uid)
        binding = pools[uid]
        view = launch_pool.preview(binding, 0)
        sample = {"pool_uid": uid, "allocation_state": "OWNER_SCHEDULABLE",
                  "available_growth_bytes": 0 if view["reason"] else view["available_growth_bytes"],
                  "observed_at_epoch": view["observed_at"], "ttl_seconds": binding["max_age_seconds"]}
        require(owner in observations and observations[owner].get("host_uid") == owner,
                "Disk observer host identity differs")
        observations[owner].setdefault("disk_pools", {})[uid] = sample
    out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=out.parent) as directory:
        snapshot = Path(directory) / "snapshot"
        atomic(snapshot, observations)
        os.link(snapshot, out)  # Publish complete bytes; never replace an input or a live ledger.
    return {"status": "OBSERVED", "pools": sorted(bindings),
              "observations_digest": digest(observations), "reservation_created": False}


def disk_route(native, pool):
    """Choose a registered owner. A receipt stays with the owner's own scheduler."""
    observation=native['observation']
    uid=observation['pool']['pool_uuid']
    require(not pool or pool.get('pool_uuid')==uid,'Disk observations refer to different pools')
    plan=native['plan']
    require(plan['schema']=='storage-adaptive-plan/v1' and isinstance(plan['decisions'],list)
            and isinstance(native['pending_transactions'],list),'Invalid archive owner observation')
    route=(pool or {}).get('archive_route') or {}
    result={'pool_uuid':uid,'remaining_bytes':(pool or {}).get('reclaim_to_ceiling_bytes'),
            'archive_route':route,'guest_backup_waits':((pool or {}).get('secondary_journal_owner') or {}).get('backup_waits',{}),
            'owner':None,'action':'HOLD','reason':'NO_ELIGIBLE_REGISTERED_WORK'}
    if pool and (pool.get('recovery') or pool.get('reason')=='POOL_METADATA_PRESSURE'
                 or pool.get('status') not in ('OBSERVED','PRESSURE')):
        return {**result,'reason':pool.get('next_action') or 'POOL_OBSERVATION_UNAVAILABLE'}
    if route.get('owner')=='primary_archive':
        return {**result,'owner':'primary_archive','action':'OBSERVE_NATIVE_TIMER','reason':route['owner_status']}
    if route.get('decision')=='HOLD_UNOBSERVED' and route.get('operation'):
        return {**result,'reason':route.get('owner_status') or 'HOLD_UNOBSERVED'}
    if native['pending_transactions']:
        return {**result,'owner':'storage_tier','action':'CHECK_NATIVE','reason':'PENDING_TRANSACTION'}
    if any(r['action']=='DEMOTE' for r in plan['decisions']):
        return {**result,'owner':'storage_tier','action':'CHECK_NATIVE','reason':'ELIGIBLE_REGISTERED_ARCHIVE'}
    if route.get('owner')=='secondary_archive':
        secondary=pool['secondary_journal_owner']
        mode=secondary['status']
        if mode in ('BACKOFF','STALE') or secondary.get('next_inventory_at',0)>time.time():
            return {**result,'owner':'secondary_archive','reason':pool.get('next_action',mode)}
        return {**result,'owner':'secondary_archive','action':'CHECK_NATIVE','reason':mode}
    return {**result,'reason':(pool or {}).get('next_action') or result['reason']}


def check_owner_unit(unit,policy,apply):
    details=subprocess.check_output(['systemctl','--user','show',unit,'-p','ExecStart','--value'],text=True,timeout=10)
    commands=re.findall(r'argv\[\]=(.*?) ; ignore_errors=',details)
    require(len(commands)==1,'Unrecognized archive service')
    argv=shlex.split(commands[0])
    suffix=['--policy',str(policy)]+(['--apply'] if apply else [])
    require(argv[-len(suffix):]==suffix,'Installed archive owner policy differs')


def disk_command(action, expected_pool=None):
    from scripts import launch_pool, program_launch
    native=json.loads(subprocess.check_output(['storage-tier','adaptive','status'],timeout=60))
    uid=native['observation']['pool']['pool_uuid']
    if expected_pool is not None:
        require(uid==expected_pool,'Recovery owner observes another physical pool')
    if program_launch.DEFAULT.is_file():
        catalog=program_launch.validate(program_launch.load(program_launch.DEFAULT))
        pool=launch_pool.status(catalog)['pools'].get(uid)
    else:
        pool=None
    if expected_pool is not None:
        require(pool is not None and pool.get('pool_uuid')==expected_pool,'Missing registered recovery pool')
    route=disk_route(native,pool)
    if action=='status':return {**native,'dispatch':route}
    if action=='plan':return {**native['plan'],'dispatch':route}
    output={'status':'HELD','completion_verified':False,'readback':'rebalance disk status','dispatch':route}
    if route['action']=='OBSERVE_NATIVE_TIMER':
        # Revalidation can require an exact prior receipt. The native watcher
        # owns its deadline and checks it under its lock. Do not fire another run.
        policies=[n['archive_watch_policy'] for n in catalog['nodes'].values() if n.get('archive_watch_policy')
                  and (n.get('observed_pool') or {}).get('pool_uuid')==uid]
        require(len(policies)==1,'Expected one registered primary archive policy')
        check_owner_unit('omc-hoh-storage.service',policies[0],False)
        running=subprocess.run(['systemctl','--user','is-active','--quiet','omc-hoh-storage.timer'],timeout=10)
        output['status']='SCHEDULED_BY_OWNER' if running.returncode==0 else 'CHECK_OWNER_TIMER'
    elif route['action']=='CHECK_NATIVE':
        unit={'storage_tier':'storage-tier-adaptive.service','secondary_archive':'omc-journal-archive.service'}[route['owner']]
        if pool and pool.get('secondary_journal_owner'):
            from deploy import guest_backup, journal_archive_cycle
            binding=next(b for n in catalog['nodes'].values() for b in [n.get('physical_pool') or n.get('observed_pool')]
                         if b and b['pool_uuid']==uid)
            registration=launch_pool.read_claims(binding)['journal_owner']
            policy=Path(registration['path'])
            enrolled=journal_archive_cycle.read_policy(policy)
            require(enrolled['pool_uuid']==uid and journal_archive_cycle.fingerprint(enrolled)==registration['sha256'],
                    'Archive enrollment changed')
            if route['owner']=='secondary_archive':
                check_owner_unit(unit,policy,True)
            else:
                local=Path('/etc/machine-id').read_text().strip()
                for guest in enrolled['guests']:
                    if guest['machine']==local:
                        guard=guest_backup.probe(enrolled['pve'],guest['kind'],guest['id'],guest['slot'],guest['volume'])
                        if guard['status']!='CLEAR':
                            return {**output,'dispatch':{**route,'action':'HOLD','reason':guard['status'],'guest_guard':guard}}
        subprocess.run(['systemctl','--user','start','--no-block',unit],check=True,timeout=15)
        output.update(status='REQUEST_ACCEPTED',requested_unit=unit)
    return output


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["plan"]:
        try:
            from . import rebalance
        except ImportError:
            import rebalance
        return rebalance.main(argv[1:])
    if argv[:1] == ["execute"]:
        return runtime.main(argv[1:])
    if argv[:1] == ["feedback"]:
        if __package__:
            from . import rebalance_feedback_loop
        else:
            import rebalance_feedback_loop
        return rebalance_feedback_loop.main(argv[1:])
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog", help="List agent operations and their effect boundaries as JSON")
    sub.add_parser("plan", add_help=False, help="Plan CPU, RAM, GPU, network and shared disk placement")
    sub.add_parser("execute", add_help=False, help="Recheck the plan and execute through its registered owner")
    sub.add_parser("feedback", add_help=False, help="Prepare, advance, or inspect a bounded corpus route comparison")
    review = sub.add_parser("review", help="Replay an archived corpus route decision from its worker receipts")
    review.add_argument("--state", type=Path, required=True, help="Saved corpus feedback loop state")
    observe = sub.add_parser("observe-disks", help="Join registered physical pool budgets to a host observation snapshot")
    for field in ("catalog", "registry", "observations", "out"):
        observe.add_argument("--" + field, type=Path, required=True)
    disk = sub.add_parser("disk", help="Use the installed storage-tier owner for registered archives")
    actions = disk.add_subparsers(dest="action", required=True)
    for action in ("status", "plan"):
        actions.add_parser(action).add_argument("--expected-pool", help="Require this registered physical pool UUID")
    actions.add_parser("context")
    submit = actions.add_parser("submit", help="Submit a ranked proposal for native admission")
    submit.add_argument("--proposal", type=Path, required=True)
    actions.add_parser("start", help="Request the eligible archive owner or report its existing recovery").add_argument(
        "--expected-pool", help="Check the selected physical pool before dispatch")
    init = sub.add_parser("init")
    for name in ("cycle", "owner", "operation", "runtime-state", "feedback", "registry", "state",
                 "observations", "config", "service-uid", "gpu-uuid"):
        init.add_argument("--" + name, required=True)
    init.add_argument("--knowledge", action="store_true")
    step = sub.add_parser("step"); step.add_argument("--cycle", required=True)
    show = sub.add_parser("show"); show.add_argument("--cycle", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "catalog":
            output = {"schema": "omc-balance-catalog/1", "operations": {
                "placement": {"observe_disks": "rebalance observe-disks",
                              "plan": "rebalance plan", "apply": "rebalance execute"},
                "disk": {"observe": "rebalance disk status", "plan": "rebalance disk plan",
                         "context": "rebalance disk context", "submit": "rebalance disk submit",
                         "schedule": "rebalance disk start", "readback": "rebalance disk status"},
                "closed_resource": {"preview": "placement auto", "advance": "placement auto --apply",
                                    "readback": "placement export-current"},
                "memory": {"observe": "ops memory status", "step": "ops memory feedback-step",
                           "apply": "ops memory feedback-step --apply"},
                "batch": {"plan": "launch plan", "dispatch": "launch run", "readback": "launch show",
                          "review_corpus_routes": "rebalance review", "next_comparison":"rebalance feedback follow-up"},
                "service": {"plan": "ops route-plan", "apply": "ops route-apply", "controller": "ops loop"}}}
        elif args.command == "review":
            try:
                from .route_review import review
            except ImportError:
                from route_review import review
            output = review(load(args.state))
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0 if output["status"] == "REPRODUCED" else 1
        elif args.command == "observe-disks":
            output = observe_disks(args.catalog, args.registry, args.observations, args.out)
        elif args.command == "disk":
            if args.action in ("status","plan","start"):
                output=disk_command(args.action, args.expected_pool)
            else:
                command = ["storage-tier", "adaptive", args.action]
                if args.action == "submit":
                    command.extend(["--proposal", str(args.proposal)])
                return subprocess.run(command, timeout=60).returncode
        elif args.command == "init":
            output = init_cycle(args.cycle, owner=args.owner, operation=args.operation,
                runtime_state=args.runtime_state, feedback=args.feedback, registry=args.registry,
                state=args.state, observations=args.observations, config=args.config,
                service_uid=args.service_uid, gpu_uuid=args.gpu_uuid, knowledge=args.knowledge)
        elif args.command == "step":
            output = advance(args.cycle)
        else:
            output = _cycle(_absolute(args.cycle))
        print(json.dumps(output, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:
        print(json.dumps({"status": "BLOCKED", "reason": str(error)}))
        return 2


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
