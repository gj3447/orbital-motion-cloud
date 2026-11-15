#!/usr/bin/env python3
"""Bounded resource-selection and real local EVM fault/load acceptance.

Run through proxmox-scratch. All financial state is private disposable ALPHA;
the execution provider in the fault phase is explicitly a test double.
Production native execution is checked separately by the rollout canary.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import math
import multiprocessing
import os
from pathlib import Path
import random
import resource
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
MHC = ROOT.parent / "metahumocoin"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(MHC / "tools"))
from scripts import resource_selection as selection


from scripts.resource_stress_cases import fuzz_worker


CHILD = r"""
import json,os,signal,sys
from pathlib import Path
sys.path.insert(0,sys.argv[1]+'/tools')
from market_alpha import Market
from omc_bridge import OMCAdapter
from test_omc_bridge import FakeOwner
import market_data
root=Path(sys.argv[2]); mode=sys.argv[3]
market_data.POLICY_PATH=root/'policy.json'
adapter=OMCAdapter(root/'unused')
owner=FakeOwner(adapter.validate); owner.omc_root=root/'omc'
m=Market(root/'state',adapter=owner,input_root=root/'input')
native=m._chain
def chain(request):
 value=native(request)
 if mode=='kill' and request['action']=='fund':
  (root/'durable-fund-boundary').write_text(request['id'])
  os.kill(os.getpid(),signal.SIGKILL)
 return value
m.call_chain=chain
try:
 with m.locked():
  m.buy('killed' if mode=='kill' else 'race','auto',sources=['a.md'],cap=20,task='research-corpus-audit/v1')
except ValueError as e:
 if 'Another market command' in str(e):sys.exit(75)
 raise
"""


def evm_faults():
    from test_market_selection import MarketSelectionTests
    from scripts import rebalance_cost
    t = MarketSelectionTests()
    t.setUp()
    try:
        t.configure()
        t.market.clock = rebalance_cost.snapshot
        t.market.call_chain = t.market._chain
        t.market.refresh("init")
        t.lock.__exit__(None, None, None)
        killed = subprocess.run([sys.executable, "-B", "-c", CHILD, str(MHC), str(t.root), "kill"],
                                capture_output=True, text=True, timeout=65)
        assert killed.returncode == -signal.SIGKILL, killed.stderr[-1500:]
        assert (t.root / "durable-fund-boundary").exists()
        with t.market.locked():
            t.buy_auto("killed")
            t.market.advance("killed")
            assert t.market.data["jobs"]["killed"]["chain"]["state"] == "COMPLETED"
            before = len(t.market.data["chain"]["receipts"])
            t.market.advance("killed")
            assert len(t.market.data["chain"]["receipts"]) == before
        children = [subprocess.Popen([sys.executable, "-B", "-c", CHILD, str(MHC), str(t.root), "race"],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                    for _ in range(8)]
        codes = []
        try:
            for child in children:
                out, err = child.communicate(timeout=65)
                assert child.returncode in (0, 75), err[-1500:]
                codes.append(child.returncode)
        finally:
            for child in children:
                if child.poll() is None:
                    child.terminate()
                    try: child.wait(timeout=5)
                    except subprocess.TimeoutExpired: child.kill(); child.wait()
        assert 0 in codes
        with t.market.locked():
            t.market.advance("race")
            assert t.market.data["jobs"]["race"]["chain"]["state"] == "COMPLETED"
            t.owner.proof_mutation = lambda proof: proof["evidence"].update(result={})
            t.buy_auto("invalid-result")
            t.market.advance("invalid-result")
            assert t.market.data["jobs"]["invalid-result"]["chain"]["state"] == "REFUNDED"
            assert t.market.data["jobs"]["invalid-result"]["resource_observation"]["outcome"] == "VERIFICATION_REJECTED"
            t.market.refresh()
            balances = t.market.data["chain"]["balances"]
            paid = sum(j["contract"]["price"] for j in t.market.data["jobs"].values() if j["chain"]["state"] == "COMPLETED")
            assert int(balances["requester"]) == 100-paid
            assert sum(map(int, balances.values())) == 100 and balances["escrow"] == "0"
            assert all(j["cleanup_state"] == "CONFIRMED" for j in t.market.data["jobs"].values())
            graph = t.market.graph()
            assert graph["status"] == "PASS"
            return {"hard_kill_after_durable_fund": "RECOVERED_SAME_JOB",
                    "concurrent_callers": len(codes), "lock_rejections": codes.count(75),
                    "duplicate_settlement": "NO_NEW_TRANSACTION", "invalid_result": "REFUNDED",
                    "balances": balances, "supply": 100, "escrow": 0, "graph": graph["status"],
                    "owner_scope": "EXECUTION_FAULT_FIXTURE; REAL_LOCAL_EVM"}
    finally:
        # No default operational state is touched; the owner-provided tmpfs is disposable.
        t.policy.stop()
        t.temp.cleanup()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--cases-per-worker", type=int, default=2000)
    ap.add_argument("--pressure-mib", type=int, default=64)
    a = ap.parse_args()
    assert 1 <= a.workers <= 4 and 1 <= a.cases_per_worker <= 10000 and 1 <= a.pressure_mib <= 128
    artifact = os.environ.get("STORAGE_ARTIFACT_DIR")
    scratch = os.environ.get("STORAGE_MEMORY_TMPDIR")
    cgroup = Path("/proc/self/cgroup").read_text()
    assert artifact and scratch and "omc-managed-" in cgroup, "Run through proxmox-scratch with --memory-bytes"
    tempfile.tempdir = scratch
    allowed = sorted(os.sched_getaffinity(0))
    os.sched_setaffinity(0, allowed[:2])
    started = time.time()
    with ProcessPoolExecutor(max_workers=a.workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        rows = list(pool.map(fuzz_worker, [(20261110+i, a.cases_per_worker, a.pressure_mib) for i in range(a.workers)]))
    result = {"schema": "omc-resource-stress/1", "status": "PASS", "started_at_epoch": started,
              "fuzz": rows, "cases": sum(r["cases"] for r in rows),
              "mutations_rejected": sum(r["mutations_rejected"] for r in rows),
              "evm": evm_faults(), "cgroup": cgroup.strip(), "cpu_affinity": sorted(os.sched_getaffinity(0)),
              "elapsed_seconds": time.time()-started, "source_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "limitations": "Native device execution is a separate operational canary; no public MHC or host-wide saturation"}
    output = Path(artifact) / "resource-stress.json"
    output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n")
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
