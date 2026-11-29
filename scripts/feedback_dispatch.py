"""Byte contract for the personal cluster owner's HOH feedback dispatcher."""


def dispatcher_source(worker, worker_sha256, base_worker, base_sha256):
    """Keep the bytes of previously enrolled dispatchers reproducible."""
    return ('import hashlib,runpy,sys\nfrom pathlib import Path\n'
            'if len(sys.argv)==2 and sys.argv[1]=="feedback-browser":\n'
            '    target=' + repr(worker) + '\n    expected=' + repr(worker_sha256) + '\n'
            'else:\n    target=' + repr(base_worker) + '\n    expected=' + repr(base_sha256) + '\n'
            'assert hashlib.sha256(Path(target).read_bytes()).hexdigest()==expected,"Worker bytes changed"\n'
            'runpy.run_path(target,run_name="__main__")\n')


def feedback_identity(policy):
    """Resolve the native task override, then the enrolled feedback dispatch branch."""
    import hashlib
    from pathlib import Path

    def read_pinned(name, expected):
        path = Path(name)
        if not path.is_absolute() or path.resolve() != path or not path.is_file():
            raise ValueError("Feedback worker path changed")
        with path.open("rb") as source:
            raw = source.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024 or hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("Feedback worker digest changed")
        return raw

    if policy["tasks"].get("feedback-browser") != "feedback-browser":
        raise ValueError("Feedback task argument differs")
    override = (policy.get("task_workers") or {}).get("feedback-browser")
    entry = override if override is not None else {"path": policy["worker"], "sha256": policy["worker_sha256"]}
    raw = read_pinned(entry["path"], entry["sha256"])
    result = {"entrypoint_sha256": entry["sha256"], "worker_sha256": entry["sha256"],
              "dispatch_mode": "DIRECT_TASK_WORKER" if override is not None else "DIRECT_OWNER_WORKER"}
    extension = policy.get("feedback_extension")
    if extension is None or entry["path"] != policy["worker"]:
        return result
    if extension["wrapper_sha256"] != policy["worker_sha256"] or entry["sha256"] != extension["wrapper_sha256"]:
        raise ValueError("Feedback dispatcher pin differs")
    expected = dispatcher_source(extension["worker"], extension["worker_sha256"],
                                 extension["base_worker"], extension["base_sha256"])
    if raw != expected.encode("utf-8"):
        raise ValueError("Feedback dispatcher does not select the declared worker")
    read_pinned(extension["worker"], extension["worker_sha256"])
    return {**result, "worker_sha256": extension["worker_sha256"], "dispatch_mode": "FEEDBACK_EXTENSION"}
