"""Read an owner's published acceptance decision and the artifacts cited at that revision."""
import hashlib
import json
from pathlib import Path
import re
import subprocess


def read_review(root, nodes, work, criterion, inputs):
    from . import development_plan as plan

    source = nodes[criterion["proof"]]
    owner = nodes[work["assignedTo"]]
    role = next(n for n in nodes.values() if n["type"] == "RoleBoundary" and n["owner"] == owner["id"])
    checkout = (root / role["checkout"]).resolve()
    revision = source["revision"]

    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", str(checkout), *args],
                                       stderr=subprocess.PIPE, timeout=15)

    def repo_name(url):
        for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/"):
            if url.startswith(prefix):
                return url[len(prefix):].removesuffix(".git").lower()
        raise ValueError("Unrecognized owner repository URL")

    def blob(ref, path):
        plan.require(isinstance(path, str) and path and not Path(path).is_absolute()
                     and path == Path(path).as_posix() and Path(path).parts and ".." not in Path(path).parts, "Invalid owner evidence path")
        entry = git("ls-tree", "-z", ref, "--", ":(literal)" + path)
        meta, sep, name = entry.partition(b"\t")
        plan.require(sep and name == path.encode() + b"\0" and meta.startswith((b"100644 blob ", b"100755 blob ")),
                     "Owner evidence must be a tracked regular file")
        return meta.split()[-1].decode("ascii")

    plan.require(Path(git("rev-parse", "--show-toplevel").decode().strip()).resolve() == checkout
                 and repo_name(git("remote", "get-url", "origin").decode().strip()) == repo_name(owner["repository"]),
                 "Review checkout differs from the work owner")
    published = git("rev-parse", "--verify", "refs/remotes/origin/main^{commit}").decode().strip()
    git("merge-base", "--is-ancestor", revision, published)
    decision = blob(revision, source["path"])
    plan.require(decision == blob(published, source["path"]), "Published owner verdict changed")
    plan.require(int(git("cat-file", "-s", decision)) == source["bytes"] <= 1024**2, "Owner review size differs")
    raw = git("cat-file", "blob", decision)
    plan.require(hashlib.sha256(raw).hexdigest() == source["sha256"], "Owner review digest differs")
    packet = json.loads(raw, object_pairs_hook=plan.unique_object)
    bindings = {"schema": "omc-owner-acceptance/1", "verdict": "ACCEPTED", "owner": owner["id"],
                "work": work["id"], "criterion": criterion["id"], "output": work["expectsOutput"],
                "contractSha256": criterion["reviewContractSha256"], "inputs": inputs}
    plan.require(isinstance(packet, dict) and all(packet.get(k) == v for k, v in bindings.items()),
                 "Owner verdict differs from work, output, contract or upstream evidence")
    values = packet.get("values")
    plan.require(isinstance(values, dict) and all(values.get(k) is not None and values[k] != ""
                 for k in nodes[work["expectsOutput"]]["requiredFields"]), "Owner output lacks required values")
    # A checker can use the same native report for several cases. Verify its bytes only once.
    checked = {}
    cases = {criterion["successCondition"]: "MET", **dict.fromkeys(criterion["negativeCases"], "RULED_OUT")}
    checks = packet.get("checks")
    plan.require(isinstance(checks, dict) and checks.keys() == cases.keys(), "Incomplete owner acceptance checks")
    for condition, verdict in cases.items():
        row = checks[condition]
        plan.require(isinstance(row, dict) and row.get("verdict") == verdict, "Owner check verdict differs")
        path, expected = row.get("path"), row.get("sha256")
        plan.require(isinstance(path, str) and path != source["path"] and isinstance(expected, str)
                     and re.fullmatch("[0-9a-f]{64}", expected), "Missing native evidence reference")
        if path not in checked:
            obj = blob(revision, path)
            plan.require(0 < int(git("cat-file", "-s", obj)) <= 8 * 1024**2, "Use a bounded native evidence report")
            checked[path] = hashlib.sha256(git("cat-file", "blob", obj)).hexdigest()
        plan.require(checked[path] == expected, "Native evidence digest differs")
    return {"proof": source["id"], "sha256": source["sha256"], "ownerRevision": revision, "path": source["path"],
            "consumedOutputs": inputs, "checkedEvidence": checked}
