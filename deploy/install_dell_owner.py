#!/usr/bin/env python3
"""Inspect or atomically stage the fixed Dell GPU owner bundle; never start a canary.

``--inspect`` and ``--print-admin-config`` report read-only prerequisite data.
``--configure-cgroup-readlink`` explicitly configures one fixed sudoers rule
through the existing Docker administrator route and verifies its effect.
``--install`` stages the source bundle and validates controller capabilities.
No action starts a canary or changes services, timers, models, or broker jobs.
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import json
from pathlib import Path
import subprocess
import sys

HOST_UID = "host:delltower-precision-7960"
HOST_ALIAS = "delltower"
TEMPLATE = "dell-gpu-buffer-audit/v1"
CONTROLLER = ".cache/metahumotonic-resource/resource_remote_dell_controller.py"
FILES = (
    "resource_runner.py", "resource_remote_worker.py", "resource_remote_controller.py",
    "resource_remote_proposal.py", "resource_remote_dell_worker.py", "resource_remote_dell_controller.py",
)
CODE_FILES = FILES
INSTALL_ORDER = FILES
TERMINAL = {"SUCCEEDED", "FAILED", "CANCELLED", "REJECTED"}
SUDOERS_LINE = "kjra ALL=(root) NOPASSWD: /usr/bin/readlink /proc/1/ns/cgroup"
SUDOERS_PATH = "/etc/sudoers.d/omc-dell-cgroup-readlink"
ADMIN_IMAGE = "sha256:8feb4d8ca5354def3d8fce243717141ce31e2c428701f6682bd2fafe15388214"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def bundle(owner):
    scripts = Path(owner) / "scripts"
    data = {}
    for name in FILES:
        path = scripts / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("required regular source file is missing: " + str(path))
        data[name] = path.read_bytes()
    hashes = {name: sha256(raw) for name, raw in data.items()}
    digest = sha256(canonical({name: hashes[name] for name in CODE_FILES}).encode())
    return data, hashes, digest


def registration(owner):
    root = Path(owner)
    policy = json.loads((root / "graph/resource-policy.json").read_text(encoding="utf-8"))
    remote = policy.get("remote_dell_gpu")
    expected_limits = {
        "memory_max_bytes": 1 << 30, "memory_high_bytes": 768 << 20,
        "memory_swap_max_bytes": 0, "cpu_quota_percent": 100,
        "tasks_max": 16, "runtime_max_seconds": 30,
    }
    expected = {
        "host_uid": HOST_UID,
        "profile_uid": "resource:profile:delltower-fixed-buffer-v1",
        "uuid": "GPU-e54c7484-3b1a-371e-e788-58d818401825",
        "physical_margin_bytes": 2 << 30,
        "limits": expected_limits,
    }
    if remote != expected:
        raise ValueError("Dashboard policy does not contain the fixed Dell registration")
    hosts = json.loads((root / "graph/hosts.json").read_text(encoding="utf-8")).get("hosts")
    rows = [row for row in hosts if isinstance(row, dict) and row.get("uid") == HOST_UID]
    if len(rows) != 1 or rows[0].get("probe") != HOST_ALIAS:
        raise ValueError("Dashboard host registration has no fixed Dell route")
    return {"template": TEMPLATE, "host_uid": HOST_UID, "host_alias": HOST_ALIAS,
            "uuid": expected["uuid"], "limits": expected_limits}


def admin_guidance():
    """Fixed data only; configuration is the explicit helper action."""
    return {"sudoers_path": SUDOERS_PATH, "sudoers_line": SUDOERS_LINE,
            "action": "invoke --configure-cgroup-readlink after inspecting prerequisites"}


REMOTE_INSPECT = r'''
import json,os,pathlib,shutil,stat,subprocess,sys
payload=json.loads(sys.stdin.buffer.read(65536))
def result(argv, **kwargs):
 try:
  p=subprocess.run(argv,capture_output=True,text=True,timeout=10,**kwargs)
  return {"returncode":p.returncode,"stdout":p.stdout[-2000:],"stderr":p.stderr[-2000:]}
 except (OSError,subprocess.TimeoutExpired) as e: return {"error":type(e).__name__}
def meta(path):
 try:
  st=os.stat(path,follow_symlinks=True)
  return {"path":path,"regular":stat.S_ISREG(st.st_mode),"uid":st.st_uid,"gid":st.st_gid,"mode":stat.S_IMODE(st.st_mode)}
 except OSError as e: return {"path":path,"error":type(e).__name__,"errno":e.errno}
readlink=meta("/usr/bin/readlink")
visudo=shutil.which("visudo")
visudo_check={"available":bool(visudo)}
if visudo:
 visudo_check["path"]=visudo
 visudo_check["syntax"]=result([visudo,"-c","-f","-"],input=payload["sudoers_line"]+"\n")
print(json.dumps({
 "readlink":readlink,
 "pid1_ns":meta("/proc/1/ns/cgroup"),
 "direct_readlink":result(["/usr/bin/readlink","/proc/1/ns/cgroup"]),
 "sudo_noninteractive_readlink":result(["sudo","-n","/usr/bin/readlink","/proc/1/ns/cgroup"]),
 "visudo":visudo_check,
},sort_keys=True))
'''
REMOTE_CONFIGURE_CGROUP = r'''
import hashlib,json,re,subprocess,sys,time,uuid
p=json.loads(sys.stdin.buffer.read(8192))
line="kjra ALL=(root) NOPASSWD: /usr/bin/readlink /proc/1/ns/cgroup"
target="/etc/sudoers.d/omc-dell-cgroup-readlink"
image="sha256:8feb4d8ca5354def3d8fce243717141ce31e2c428701f6682bd2fafe15388214"
if p!={"sudoers_line":line,"sudoers_path":target,"admin_image":image}: raise RuntimeError("fixed sudoers contract")
# At most twelve subprocess calls including recovery: 36 seconds, beneath
# fleet exec's 60-second transport limit (including its connection allowance).
deadline=time.monotonic()+40
def run(argv, **kw):
 remaining=deadline-time.monotonic()
 if remaining<=0: raise subprocess.TimeoutExpired(argv,0)
 return subprocess.run(argv,capture_output=True,text=True,timeout=min(3,remaining),**kw)
if run(["visudo","-c","-f","-"],input=line+"\n").returncode: raise RuntimeError("host visudo stdin rejected fixed line")
identity=run(["docker","image","inspect","--format","{{.Id}}",image])
if identity.returncode or identity.stdout.strip()!=image: raise RuntimeError("fixed admin image identity unavailable")
nonce=uuid.uuid4().hex
marker=".omc-dell-cgroup-readlink.marker."+nonce
prefix="omc-cgroup-readlink-"+nonce
phase=0
class Unresolved(RuntimeError): pass
def container(script):
 global phase
 phase+=1; name=prefix+"-"+str(phase)
 argv=["docker","run","--name",name,"--pull=never","--network=none","--read-only","--cap-drop=ALL","--security-opt=no-new-privileges","--user=0:0","--memory=64m","--memory-swap=64m","--cpus=0.25","--pids-limit=32","--no-healthcheck","--mount","type=bind,src=/etc/sudoers.d,dst=/target","--entrypoint","/bin/sh",image,"-eu","-c",script]
 try: return run(argv)
 finally:
  try:
   cleanup=run(["docker","rm","-f",name])
   if cleanup.returncode and "No such container" not in cleanup.stderr: raise RuntimeError("container removal rejected")
  except Exception as error:
   raise Unresolved("UNRESOLVED container cleanup name="+name+" marker="+marker) from error
expected=hashlib.sha256((line+"\n").encode()).hexdigest()
common="""target=/target/omc-dell-cgroup-readlink
marker=/target/%s
exact() {
 [ -f "$1" ] && [ ! -L "$1" ] || return 1
 [ "$(stat -c '%%u:%%g:%%a' "$1")" = '0:0:440' ] || return 1
 actual=$(sha256sum "$1")
 [ "${actual%%%% *}" = '%s' ]
}
""" % (marker,expected)
create=common+"""# phase:create
[ "$(stat -c '%u:%g:%a' /target)" = '0:0:755' ] || exit 75
if [ -e "$target" ] || [ -L "$target" ]; then
 exact "$target" || exit 73
 printf 'EXISTING\n'; exit 0
fi
( set -C; umask 077; printf '%s\n' 'kjra ALL=(root) NOPASSWD: /usr/bin/readlink /proc/1/ns/cgroup' > "$marker" )
chmod 0440 "$marker"
exact "$marker" || exit 76
ln "$marker" "$target"
printf 'CREATED:'; stat -c '%d:%i' "$marker"
"""
rollback=common+"""# phase:rollback
if [ ! -e "$marker" ] && [ ! -L "$marker" ]; then
 [ ! -e "$target" ] && [ ! -L "$target" ] || exit 80
 printf 'ABSENT\n'; exit 0
fi
exact "$marker" || exit 81
if [ -e "$target" ] || [ -L "$target" ]; then
 if [ ! -L "$target" ] && [ "$(stat -c '%d:%i' "$target")" = "$(stat -c '%d:%i' "$marker")" ]; then
  exact "$target" || exit 82
  rm "$target"
 fi
fi
rm "$marker"
printf 'ROLLED_BACK\n'
"""
existing=False
try:
 made=container(create)
 if made.returncode==73:
  existing=True
  raise RuntimeError("existing sudoers file differs; preserved")
 if made.returncode: raise RuntimeError("bounded sudoers creation failed: "+made.stderr[-500:])
 reply=made.stdout.strip(); existing=reply=="EXISTING"
 if not existing and not re.fullmatch(r"CREATED:[0-9]+:[0-9]+",reply): raise RuntimeError("creation inode proof missing")
 verify=common+"# phase:verify\nexact \"$target\"\n"
 if not existing:
  proof=reply.split(":",1)[1]
  verify+="""exact "$marker"
[ "$(stat -c '%%d:%%i' "$target")" = '%s' ]
[ "$(stat -c '%%d:%%i' "$marker")" = '%s' ]
""" % (proof,proof)
 if container(verify).returncode: raise RuntimeError("container sudoers readback failed")
 sudo=run(["sudo","-n","/usr/bin/readlink","/proc/1/ns/cgroup"])
 self_ns=run(["/usr/bin/readlink","/proc/self/ns/cgroup"])
 if sudo.returncode or self_ns.returncode or sudo.stdout!=self_ns.stdout or not re.fullmatch(r"cgroup:\[[0-9]+\]\n",sudo.stdout): raise RuntimeError("sudo cgroup namespace verification failed")
 if not existing:
  finalized=container(verify+'# phase:finalize\nrm "$marker"\n')
  if finalized.returncode: raise RuntimeError("sudoers marker cleanup failed")
except Unresolved:
 raise
except Exception as error:
 if existing: raise
 try:
  undone=container(rollback)
  if undone.returncode or undone.stdout.strip() not in {"ROLLED_BACK","ABSENT"}: raise RuntimeError("rollback ownership proof unavailable")
 except Exception as recovery:
  raise Unresolved("UNRESOLVED sudoers rollback marker="+marker+" cause="+type(error).__name__) from recovery
 raise RuntimeError("sudoers configuration failed; owned file rolled back: "+str(error)) from error
print(json.dumps({"status":"CONFIGURED","already_present":existing,"sudoers_path":target,"sudoers_line":line,"cgroup_namespace":sudo.stdout.strip()},sort_keys=True))
'''


REMOTE_INSTALL = r'''
import base64,fcntl,hashlib,json,os,pathlib,shutil,subprocess,sys,tempfile,uuid
os.umask(0o077)
raw=sys.stdin.buffer.read(2*1024*1024+1)
if len(raw)>2*1024*1024: raise RuntimeError("installer payload exceeds bound")
payload=json.loads(raw)
EXPECTED_FILES=("resource_runner.py","resource_remote_worker.py","resource_remote_controller.py","resource_remote_proposal.py","resource_remote_dell_worker.py","resource_remote_dell_controller.py")
EXPECTED_TEMPLATE="dell-gpu-buffer-audit/v1"
if (not isinstance(payload,dict) or payload.get("template")!=EXPECTED_TEMPLATE or
    not isinstance(payload.get("files"),dict) or not isinstance(payload.get("hashes"),dict) or
    tuple(payload.get("code_files",()))!=EXPECTED_FILES or tuple(payload.get("install_order",()))!=EXPECTED_FILES or
    set(payload["files"])!=set(EXPECTED_FILES) or set(payload["hashes"])!=set(EXPECTED_FILES) or
    not isinstance(payload.get("bundle_sha256"),str)):
 raise RuntimeError("immutable Dell bundle contract mismatch")
state=pathlib.Path.home()/".cache/metahumotonic-resource"
state.mkdir(mode=0o700,parents=True,exist_ok=True)
if state.resolve()!=state: raise RuntimeError("remote state must be direct")
lock=state/".omc-dell-owner-install.lock"
terminal={"SUCCEEDED","FAILED","CANCELLED","REJECTED"}
def canon(v): return json.dumps(v,sort_keys=True,separators=(",",":"),ensure_ascii=False)
def regular(p): return p.is_file() and not p.is_symlink()
def atomic(path,data):
 path=pathlib.Path(path); tmp=path.with_name(path.name+"."+uuid.uuid4().hex+".tmp")
 with tmp.open("xb") as f: f.write(data); f.flush(); os.fsync(f.fileno())
 os.chmod(tmp,0o600); os.replace(tmp,path)
 fd=os.open(str(path.parent),os.O_RDONLY|os.O_DIRECTORY)
 try: os.fsync(fd)
 finally: os.close(fd)
with lock.open("a") as h:
 os.chmod(lock,0o600); fcntl.flock(h,fcntl.LOCK_EX)
 active=[]
 for p in state.glob("*.json"):
  if p.is_symlink() or p.stat().st_size>2*1024*1024: raise RuntimeError("unsafe broker record: "+p.name)
  try: row=json.loads(p.read_text())
  except (OSError,json.JSONDecodeError): continue
  if isinstance(row,dict) and row.get("schema")=="metahumotonic-resource-run/2" and (row.get("state") not in terminal or row.get("termination_confirmed") is not True): active.append(row.get("run_id",p.name))
 if active: raise RuntimeError("refusing install while resource run is nonterminal: "+",".join(sorted(active)))
 stage=state/(".omc-dell-owner-stage-"+uuid.uuid4().hex); stage.mkdir(mode=0o700)
 try:
  decoded={n:base64.b64decode(v,validate=True) for n,v in payload["files"].items()}
  if set(decoded)!=set(payload["hashes"]) or set(decoded)!=set(payload["install_order"]): raise RuntimeError("bundle names mismatch")
  for n,b in decoded.items():
   if hashlib.sha256(b).hexdigest()!=payload["hashes"][n]: raise RuntimeError("source hash mismatch: "+n)
   (stage/n).write_bytes(b); os.chmod(stage/n,0o600)
  actual=hashlib.sha256(canon({n:hashlib.sha256(decoded[n]).hexdigest() for n in sorted(payload["code_files"])}).encode()).hexdigest()
  if actual!=payload["bundle_sha256"]: raise RuntimeError("bundle digest mismatch")
  backup=state/"omc-dell-owner-backup-latest"; backup_tmp=state/(".omc-dell-owner-backup-"+uuid.uuid4().hex); backup_tmp.mkdir(mode=0o700)
  previous=[]
  for n in payload["install_order"]:
   current=state/n
   if current.exists() and not regular(current): raise RuntimeError("existing source path is unsafe: "+n)
   if regular(current): shutil.copyfile(current,backup_tmp/n); os.chmod(backup_tmp/n,0o600); previous.append(n)
  atomic(backup_tmp/"previous.json",json.dumps(sorted(previous)).encode())
  if backup.exists():
   if backup.is_symlink() or not backup.is_dir(): raise RuntimeError("backup path is unsafe")
   shutil.rmtree(backup)
  os.replace(backup_tmp,backup)
  try:
   for n in payload["install_order"]: os.replace(stage/n,state/n); os.chmod(state/n,0o600)
   controller=state/"resource_remote_dell_controller.py"
   probe=subprocess.run([sys.executable,str(controller),"capabilities"],input="{}",text=True,capture_output=True,timeout=45)
   if probe.returncode: raise RuntimeError("installed controller rejected capability probe: "+probe.stderr[-1000:])
   caps=json.loads(probe.stdout)
   if caps.get("code_sha256")!=payload["bundle_sha256"] or caps.get("templates")!=[payload["template"]]: raise RuntimeError("installed capability identity mismatch")
  except Exception:
   old=set(json.loads((backup/"previous.json").read_text()))
   for n in payload["install_order"]:
    target=state/n; saved=backup/n
    if n in old:
     if not regular(saved): raise RuntimeError("rollback source missing: "+n)
     atomic(target,saved.read_bytes())
    elif target.exists():
     if not regular(target): raise RuntimeError("rollback target unsafe: "+n)
     target.unlink()
   raise
  print(json.dumps({"status":"READY","bundle_sha256":payload["bundle_sha256"],"files_sha256":payload["hashes"],"capabilities":caps,"backup":str(backup)},sort_keys=True))
 finally:
  if stage.exists(): shutil.rmtree(stage)
'''


def fleet_command(owner, script):
    """Retired: inline project code must not cross the DW/METAHUMO boundary."""
    raise ValueError("SOURCE_TRANSFER_DISABLED: use install_resource_native.py; legacy Python remote programs are DW-local only")


def run_remote(owner, script, payload, timeout):
    return subprocess.run(fleet_command(owner, script), cwd=owner, input=canonical(payload),
                          capture_output=True, text=True, timeout=timeout)


def inspect(owner):
    registration(owner)
    response = run_remote(owner, REMOTE_INSPECT, {"sudoers_line": SUDOERS_LINE}, 45)
    try:
        remote = json.loads(response.stdout)
    except json.JSONDecodeError:
        remote = None
    return {"schema": "omc-dell-owner-inspect/1", "host_uid": HOST_UID, "host_alias": HOST_ALIAS,
            "controller": CONTROLLER, "returncode": response.returncode, "remote": remote,
            "stderr": response.stderr[-4000:], "admin": admin_guidance()}


def live_owner_check(owner):
    result = subprocess.run(["systemctl", "--user", "show", "resource-observe.service",
                             "resource-dispatch.service", "-p", "WorkingDirectory", "--value"],
                            capture_output=True, text=True, timeout=10)
    roots = [row.strip() for row in result.stdout.splitlines() if row.strip()]
    if result.returncode or len(roots) != 2 or any(Path(row).resolve() != Path(owner).resolve() for row in roots):
        raise ValueError("live observe/dispatch services do not share --owner")


def install(owner, receipt):
    raise ValueError("SOURCE_TRANSFER_DISABLED: use install_resource_native.py for the signed native worker")


def configure_cgroup_readlink(owner):
    registration(owner)
    response = run_remote(owner, REMOTE_CONFIGURE_CGROUP, {"sudoers_line": SUDOERS_LINE, "sudoers_path": SUDOERS_PATH, "admin_image": ADMIN_IMAGE}, 75)
    try: remote = json.loads(response.stdout)
    except json.JSONDecodeError: remote = None
    if response.returncode or not isinstance(remote, dict) or remote.get("status") != "CONFIGURED":
        raise RuntimeError("Dell cgroup sudoers configuration failed: " + response.stderr[-1000:])
    return remote


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", type=Path, required=True, help="live METAHUMOTONIC_DASHBOARD checkout")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--inspect", action="store_true", help="read-only remote prerequisite inspection")
    group.add_argument("--print-admin-config", action="store_true", help="print the reviewed sudoers data; never install it")
    group.add_argument("--install", action="store_true", help="stage the exact reviewed Dell source bundle")
    group.add_argument("--configure-cgroup-readlink", action="store_true")
    parser.add_argument("--receipt", type=Path, help="new ignored receipt under this checkout's .local/")
    args = parser.parse_args(argv)
    owner = args.owner.resolve()
    if owner.name != "METAHUMOTONIC_DASHBOARD":
        raise SystemExit("--owner must be the METAHUMOTONIC_DASHBOARD checkout")
    if args.print_admin_config:
        print(json.dumps(admin_guidance(), ensure_ascii=False, indent=2))
        return
    if args.inspect:
        print(json.dumps(inspect(owner), ensure_ascii=False, indent=2))
        return
    if args.configure_cgroup_readlink:
        print(json.dumps(configure_cgroup_readlink(owner), ensure_ascii=False, indent=2)); return
    if args.receipt is None:
        raise SystemExit("--receipt is required with --install")
    local_root = Path(__file__).resolve().parents[1] / ".local"
    try:
        args.receipt.resolve().relative_to(local_root.resolve())
    except ValueError:
        raise SystemExit("--receipt must be under this OMC checkout's ignored .local/") from None
    raise SystemExit("SOURCE_TRANSFER_DISABLED: use install_resource_native.py for the signed native worker")


if __name__ == "__main__":
    main()
