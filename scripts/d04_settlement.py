"""Consume an existing owner's D04 TEST_CREDIT contract after the native HOH audit."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import closing

from scripts.memory_tier import read_regular
from scripts.program_launch import require
from scripts.development_d04_probe import HOST, RUN

STATE = Path.home() / ".local/state/metahumocoin"
ROOT = Path(__file__).resolve().parents[1]


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def reserved_job(root=STATE):
    """Read only already-created D04 contracts. Never create, fund or choose between wallets."""
    paths = list(root.glob("*/" + RUN + ".contract.json"))
    if not paths:
        return None
    require(len(paths) == 1, "Multiple D04 settlement contracts need owner reconciliation")
    path, = paths
    state = path.parent
    db = state / "ledger.sqlite3"
    require(state.stat().st_uid == os.getuid() and state.stat().st_mode & 0o077 == 0
            and path.resolve() == path and db.resolve() == db and db.is_file(),
            "Expected original private MHC contract and ledger")
    contract = json.loads(read_regular(path, 65536))
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        conn.execute("PRAGMA query_only=ON")
        conn.row_factory = sqlite3.Row
        row = conn.execute("SELECT job_id, status, requester, provider, price, cap, terms_digest, task_digest, evidence_digest, "
                           "receipt_id, reserved_amount FROM jobs WHERE job_id=?", (RUN,)).fetchone()
    return state, contract, dict(row) if row else None


def owner_call(state, command, *options):
    script = ROOT.parent / "metahumocoin/tools/hoh_feedback_test_credit.py"
    args = [sys.executable, "-B", str(script), "--state", str(state), "--omc-root", str(ROOT),
            command, RUN, *map(str, options)]
    reply = subprocess.run(args, capture_output=True, timeout=60, check=True)
    require(len(reply.stdout) <= 65536, "Unexpected MHC readback size")
    return json.loads(reply.stdout)


def balances(state, contract):
    with closing(sqlite3.connect((state / "ledger.sqlite3").as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        return db.execute("SELECT account, available, reserved FROM balances WHERE account IN (?, ?) ORDER BY account",
                          (contract["requester"], contract["provider"])).fetchall()


def finish(proof, run_directory, artifacts):
    wallet = reserved_job()
    if wallet is None:
        return "D04_AWAITING_MHC_CONTRACT"
    state, contract, job = wallet
    binding = proof["settlement_binding"]
    terms = digest({k: v for k, v in contract.items() if k != "not_before_epoch"})
    require(contract.get("schema") == "mhc-hoh-feedback-contract/1" and contract.get("asset") == "TEST_CREDIT"
            and contract.get("run_id") == RUN and contract.get("provider_host") == HOST
            and contract.get("revision") == proof["revision"] and contract.get("candidate_digest") == proof["candidate_digest"]
            and contract.get("archive_sha256") == proof["archive_sha256"]
            and all(type(contract.get(k)) is int and contract[k] == 10 for k in ("price", "cap"))
            and binding == {"schema": "mhc-hoh-test-credit-binding/1", "job_id": RUN, "terms_digest": terms},
            "MHC contract differs from the approved 10 TEST_CREDIT campaign")
    if job is None:
        return "D04_AWAITING_MHC_RESERVATION"
    require(job["job_id"] == RUN and job["terms_digest"] == terms and job["task_digest"] == proof["archive_sha256"]
            and job["requester"] == contract["requester"] and job["provider"] == contract["provider"]
            and job["price"] == job["cap"] == 10, "MHC ledger differs from its fixed quote")
    if job["status"] not in {"RUNNING", "VERIFIED", "SETTLED"}:
        return "D04_MHC_" + job["status"]
    proof_hash = digest(proof)
    if job["status"] != "SETTLED":
        verified = owner_call(state, "verify", "--run-dir", run_directory, "--artifacts", artifacts)
        require(verified["status"] == "VERIFIED" and verified["evidence_digest"] == proof_hash,
                "MHC did not verify this native result")
    else:
        require(job["evidence_digest"] == proof_hash, "Payment refers to a different native result")
    first = owner_call(state, "settle")
    paid = balances(state, contract)
    again = owner_call(state, "settle")
    require(first == again == owner_call(state, "show") and first["status"] == "SETTLED"
            and first["unit"] == "TEST_CREDIT" and first["evidence_digest"] == proof_hash
            and first["receipt_id"] == "hoh-feedback:" + RUN + ":" + digest(contract)[:24]
            and first["reserved_amount"] == 0 and len(paid) == 2 and paid == balances(state, contract), "Single D04 payment and reservation release unconfirmed")
    return "D04_SETTLED"
