#!/usr/bin/env python3
"""Stage the registered Dashboard OMC proposal worker on DGX; never run it.

The caller must explicitly select the live owner checkout and an ignored receipt
path.  This program only invokes the existing fleet transport; it neither
submits a broker job nor changes models, timers, or the common broker ledger.
"""
import argparse
import base64
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys


FILES = ("resource_runner.py", "resource_remote_controller.py",
         "resource_remote_worker.py", "resource_remote_proposal.py",
         "resource_remote_corpus_worker.py")
# This exact tuple is reported by the controller.  The corpus worker is
# standalone; do not introduce an unused resource_workloads.py remote copy.
CODE_FILES = FILES
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def bundle(root):
    scripts = Path(root) / "scripts"
    data = {}
    for name in FILES:
        path = scripts / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("required regular source file is missing: " + str(path))
        data[name] = path.read_bytes()
    hashes = {name: sha256(raw) for name, raw in data.items()}
    return data, hashes, sha256(canonical({name: hashes[name] for name in CODE_FILES}).encode())


def registration(root):
    policy_path = Path(root) / "graph/resource-policy.json"
    value = json.loads(policy_path.read_text(encoding="utf-8"))
    remote = value.get("remote_omc_proposal")
    if not isinstance(remote, dict) or remote.get("host_uid") != "host:dgx":
        raise ValueError("Dashboard policy has no DGX OMC proposal registration")
    service = remote.get("service")
    required = {"service_uid", "endpoint", "model_id", "container_id", "container_started_at",
                "boot_id", "model_root", "vllm_version", "registration_digest", "max_tokens"}
    if not isinstance(service, dict) or set(service) != required:
        raise ValueError("Dashboard proposal service registration has unexpected fields")
    if service["service_uid"] != "omc:service:dgx-receiver" or service["endpoint"] != "http://127.0.0.1:8001/v1/chat/completions":
        raise ValueError("Dashboard proposal service is not the registered DGX receiver")
    if not isinstance(service["max_tokens"], int) or not 1 <= service["max_tokens"] <= 128:
        raise ValueError("Dashboard proposal token bound is invalid")
    return {"schema": "omc-placement-proposal-registration/1", "service": service}


REMOTE = r'''
import base64,fcntl,hashlib,importlib.util,json,os,pathlib,shutil,sys,tempfile,uuid
os.umask(0o077)
raw=sys.stdin.buffer.read(2*1024*1024+1)
if len(raw)>2*1024*1024: raise RuntimeError("installer payload exceeds bound")
payload=json.loads(raw)
state=pathlib.Path.home()/".cache/metahumotonic-resource"
state.mkdir(mode=0o700,parents=True,exist_ok=True)
if state.resolve()!=state: raise RuntimeError("remote controller state must be direct")
lock=state/".omc-proposer-install.lock"
terminal={"SUCCEEDED","FAILED","CANCELLED","REJECTED"}
def canon(v): return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False)
def atomic(path,data):
 path=pathlib.Path(path); tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
 with tmp.open("xb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
 os.chmod(tmp,0o600); os.replace(tmp,path)
 fd=os.open(str(path.parent),os.O_RDONLY|os.O_DIRECTORY)
 try: os.fsync(fd)
 finally: os.close(fd)
def regular(path): return path.is_file() and not path.is_symlink()
with lock.open("a") as h:
 os.chmod(lock,0o600); fcntl.flock(h,fcntl.LOCK_EX)
 active=[]
 for p in state.glob("*.json"):
  if p.is_symlink() or p.stat().st_size>2*1024*1024: continue
  try: row=json.loads(p.read_text())
  except (OSError,json.JSONDecodeError): continue
  if isinstance(row,dict) and row.get("schema")=="metahumotonic-resource-run/2" and (row.get("state") not in terminal or row.get("termination_confirmed") is not True): active.append(row.get("run_id",p.name))
 if active: raise RuntimeError("refusing install while current DGX runs are nonterminal: "+",".join(sorted(active)))
 stage=state/(".omc-proposer-stage-"+uuid.uuid4().hex)
 stage.mkdir(mode=0o700)
 try:
  decoded={n:base64.b64decode(v,validate=True) for n,v in payload["files"].items()}
  if set(decoded)!=set(payload["hashes"]): raise RuntimeError("staged bundle names mismatch")
  code_files=payload.get("code_files")
  if not isinstance(code_files,list) or set(code_files)-set(decoded) or len(code_files)!=len(set(code_files)): raise RuntimeError("staged code file set mismatch")
  for n,b in decoded.items():
   if hashlib.sha256(b).hexdigest()!=payload["hashes"][n]: raise RuntimeError("staged source hash mismatch: "+n)
   q=stage/n; q.write_bytes(b); os.chmod(q,0o600)
  actual=hashlib.sha256(canon({n:hashlib.sha256(decoded[n]).hexdigest() for n in sorted(code_files)}).encode()).hexdigest()
  if actual!=payload["bundle_sha256"]: raise RuntimeError("bundle digest mismatch")
  backup=state/"omc-proposer-backup-latest"
  backup_tmp=state/(".omc-proposer-backup-"+uuid.uuid4().hex)
  backup_tmp.mkdir(mode=0o700)
  previous=[]
  for n in payload["install_order"]:
   current=state/n
   if current.exists() and not regular(current): raise RuntimeError("existing source path is unsafe: "+n)
   if regular(current): shutil.copyfile(current,backup_tmp/n); os.chmod(backup_tmp/n,0o600); previous.append(n)
  previous_registration=state/"omc-proposal-registration.json"
  if previous_registration.exists() and not regular(previous_registration): raise RuntimeError("existing registration path is unsafe")
  if regular(previous_registration): shutil.copyfile(previous_registration,backup_tmp/previous_registration.name); previous.append(previous_registration.name)
  atomic(backup_tmp/"previous.json",json.dumps(sorted(previous)).encode())
  if backup.exists():
   if backup.is_symlink() or not backup.is_dir(): raise RuntimeError("backup path is unsafe")
   if any(not regular(p) or p.name not in set(payload["install_order"]+["omc-proposal-registration.json","previous.json"]) for p in backup.iterdir()): raise RuntimeError("backup contains foreign files")
   shutil.rmtree(backup)
  os.replace(backup_tmp,backup)
  try:
   for n in payload["install_order"]:
    os.replace(stage/n,state/n); os.chmod(state/n,0o600)
   atomic(state/"omc-proposal-registration.json",base64.b64decode(payload["registration"],validate=True))
   controller=state/"resource_remote_controller.py"
   spec=importlib.util.spec_from_file_location("omc_installed_controller",controller); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
   caps=module.capabilities()
   if caps.get("code_sha256")!=payload["bundle_sha256"]: raise RuntimeError("installed capabilities bundle digest mismatch")
   registration=json.loads((state/"omc-proposal-registration.json").read_text())
   if registration!=json.loads(base64.b64decode(payload["registration"],validate=True)): raise RuntimeError("installed registration mismatch")
  except Exception:
   old=set(json.loads((backup/"previous.json").read_text()))
   for n in payload["install_order"]+["omc-proposal-registration.json"]:
    target=state/n; saved=backup/n
    if n in old:
     if not regular(saved): raise RuntimeError("rollback source missing: "+n)
     atomic(target,saved.read_bytes())
    elif target.exists():
     if not regular(target): raise RuntimeError("rollback target unsafe: "+n)
     target.unlink()
   raise
  print(json.dumps({"status":"READY","bundle_sha256":payload["bundle_sha256"],"capabilities":caps,"backup":str(backup)},sort_keys=True))
 finally:
  if stage.exists(): shutil.rmtree(stage)
'''


def live_owner_check(owner):
    result = subprocess.run(["systemctl", "--user", "show", "resource-observe.service",
                             "resource-dispatch.service", "-p", "WorkingDirectory", "--value"], capture_output=True,
                            text=True, timeout=10)
    roots = [row.strip() for row in result.stdout.splitlines() if row.strip()]
    if result.returncode or len(roots) != 2 or any(Path(row).resolve() != Path(owner).resolve() for row in roots):
        raise ValueError("live observe/dispatch services do not share --owner")


def transport_command(owner):
    """Retired: project Python programs stay inside DW."""
    raise ValueError("SOURCE_TRANSFER_DISABLED: use install_resource_native.py; legacy Python remote programs are DW-local only")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True, help="live METAHUMOTONIC_DASHBOARD checkout")
    parser.add_argument("--receipt", type=Path, required=True, help="new ignored local receipt path")
    args = parser.parse_args(argv)
    owner = args.owner.resolve()
    if owner.name != "METAHUMOTONIC_DASHBOARD":
        raise SystemExit("--owner must be the METAHUMOTONIC_DASHBOARD checkout")
    local_root = Path(__file__).resolve().parents[1] / ".local"
    try:
        args.receipt.resolve().relative_to(local_root.resolve())
    except ValueError:
        raise SystemExit("--receipt must be under this OMC checkout's ignored .local/") from None
    raise SystemExit("SOURCE_TRANSFER_DISABLED: use install_resource_native.py for the signed native worker")


if __name__ == "__main__":
    main()
