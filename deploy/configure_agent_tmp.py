#!/usr/bin/env python3
"""Bind inherited agent temp files to an independently capped POSIX volume."""
import argparse
import json
import os
from pathlib import Path
import shlex
import site
import stat
import sys
import tempfile


def require(test, message):
    if not test:
        raise ValueError(message)


def atomic(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


def check(policy):
    mount, directory = Path(policy['mount']), Path(policy['directory'])
    require(mount.is_absolute() and mount.resolve()==mount and os.path.ismount(mount), 'Temp volume missing')
    rows=Path('/proc/self/mountinfo').read_text().splitlines()
    require(any(line.split()[4]==str(mount).replace('\\',r'\134').replace(' ',r'\040') and
                line.split(' - ',1)[1].split()[0] in {'ext4','xfs','btrfs'} for line in rows),
            'A registered local POSIX disk filesystem is required')
    require(directory.is_relative_to(mount) and directory != mount and directory.resolve()==directory,
            'Temp directory no longer belongs to its mount')
    info = directory.stat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid==os.getuid() and stat.S_IMODE(info.st_mode)==0o700,
            'Private temp owner or permissions changed')
    require(info.st_dev==mount.stat().st_dev and info.st_dev!=Path('/').stat().st_dev,
            'Temp volume aliases the system root or moved')
    volume = os.statvfs(directory)
    require(volume.f_fsid == policy['fsid'] and 0 < volume.f_blocks*volume.f_frsize <= policy['max_bytes'],
            'Temp filesystem identity or size differs')
    with tempfile.TemporaryFile(dir=directory) as opened:
        opened.write(b'omc');opened.flush()
        require(os.fstat(opened.fileno()).st_dev==info.st_dev, 'Temp writer landed on another device')
    return {'status':'VERIFIED','capacity_bytes':volume.f_blocks*volume.f_frsize,
            'available_bytes':volume.f_bavail*volume.f_frsize,'fsid':volume.f_fsid}


def bind_legacy_agent():
    # Only activated for this user's explicitly enrolled agent environment.
    try:
        policy=json.loads((Path.home()/'.config/omc/agent-temp.json').read_bytes())
        check(policy)
        for key in ('TMPDIR','TMP','TEMP','SQLITE_TMPDIR'):
            if os.environ.get(key) in (None,'',policy['legacy']):
                os.environ[key]=policy['directory']
        tempfile.tempdir=policy['directory']  # Propagate ENOSPC instead of probing the root.
    except (OSError,KeyError,ValueError) as error:
        raise SystemExit('Registered agent temp unavailable: '+str(error)) from error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='action',required=True)
    enroll=sub.add_parser('install')
    enroll.add_argument('--mount',type=Path,required=True)
    enroll.add_argument('--directory',type=Path,required=True)
    enroll.add_argument('--legacy',type=Path,required=True)
    enroll.add_argument('--fsid',type=int,required=True)
    enroll.add_argument('--max-bytes',type=int,required=True)
    enroll.add_argument('--bridge-running-python',action='store_true',
                        help='Route new Python children of existing agent sessions still using the legacy environment')
    for name in ('check','systemd'):
        sub.add_parser(name)
    args=parser.parse_args()
    home=Path.home()
    config=home/'.config/omc/agent-temp.json'
    helper=home/'.local/lib/omc/agent-temp-check.py'
    if args.action=='install':
        require(args.legacy.is_absolute() and args.legacy!=args.directory, 'Invalid legacy directory')
        policy={'mount':str(args.mount),'directory':str(args.directory),'legacy':str(args.legacy),
                'fsid':args.fsid,'max_bytes':args.max_bytes}
        result=check(policy)
        body=Path(__file__).read_bytes()
        atomic(helper,body,0o500)
        atomic(config,(json.dumps(policy)+'\n').encode(),0o600)
        script=home/'.config/omc/agent-temp.sh'
        old=shlex.quote(str(args.legacy)); new=shlex.quote(str(args.directory))
        cmd=shlex.join([sys.executable,'-B',str(helper),'check'])
        # Preserve an existing owner-selected managed job TMPDIR.
        lines=[f'if [ "${{TMPDIR-}}" = {old} ]; then',
               f'    {cmd} >/dev/null || {{ echo "OMC temp volume unavailable" >&2; return 75; }}',
               f'    export TMPDIR={new}']
        for k in ('TMP','TEMP','SQLITE_TMPDIR'):
            lines.append(f'    if [ -z "${{{k}-}}" ] || [ "${{{k}-}}" = {old} ]; then export {k}={new}; fi')
        lines+=['fi','return 0','']
        atomic(script,'\n'.join(lines).encode(),0o600)
        bash_env=home/'.config/omc/agent-bash-env.sh'
        binding=b'# OMC managed guarded Bash startup\n'+('. '+shlex.quote(str(script))+' || exit 75\n').encode()
        require(not bash_env.is_symlink() and (not bash_env.exists() or bash_env.read_bytes()==binding),
                'Existing Bash environment hook belongs to another owner')
        atomic(bash_env,binding,0o600)
        result['nonlogin_bash_env']=str(bash_env)
        entry=f'. {shlex.quote(str(script))} || exit 75 # OMC agent temp\n'.encode()
        # Bash can skip .profile when a higher-priority login file exists.
        login=next((home/n for n in ('.bash_profile','.bash_login','.profile') if (home/n).exists()),home/'.profile')
        for path in {login,home/'.bashrc'}:
            require(not path.is_symlink() and (not path.exists() or path.is_file() and path.stat().st_uid==os.getuid()),'Shell startup owner differs')
            raw=path.read_bytes() if path.exists() else b''
            if entry not in raw:
                mode=stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o600
                atomic(path,entry+raw,mode)
        if args.bridge_running_python:
            require(site.ENABLE_USER_SITE is True, 'Python user site is disabled')
            user_site=Path(site.getusersitepackages())
            path=user_site/'omc_agent_temp.pth'
            marker=b'# Installed by OMC configure_agent_tmp.py\n'
            require(not path.is_symlink() and (not path.exists() or path.read_bytes().startswith(marker)),
                    'Unowned Python temp bridge')
            line=("import os; (os.environ.get('CODEX_SESSION_ID') or os.environ.get('ORCA_AGENT_HOOK_ENV')) and "
                  f"os.environ.get('TMPDIR') in {tuple((policy['legacy'],policy['directory']))!r} and "
                  f"__import__('runpy').run_path({str(helper)!r})['bind_legacy_agent']()\n")
            atomic(path,marker+line.encode(),0o600)
            result['legacy_python_bridge']=str(path)
        print(json.dumps(result));return
    policy=json.loads(config.read_bytes())
    result=check(policy)
    if args.action=='check':
        print(json.dumps(result));return
    def word(s):
        require(all(c not in s for c in '\r\n\x00'),'Invalid systemd word')
        return '"'+s.replace('\\','\\\\').replace('"','\\"').replace('%','%%')+'"'
    print('[Service]')
    for key in ('TMPDIR','TMP','TEMP','SQLITE_TMPDIR'):
        print('Environment='+word(key+'='+policy['directory']))
    print('ExecStartPre='+ ' '.join(word(x).replace('$','$$') for x in (sys.executable,'-B',str(helper),'check')))


if __name__=='__main__':
    main()
