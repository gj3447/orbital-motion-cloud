"""Locate the enrolled resource state of a versioned linked checkout."""
import json
import os
from pathlib import Path
import stat


def location(code_root):
    local = Path(code_root)/'.local'
    registration = local/'resource-state.json'
    try:
        info = registration.lstat()
    except FileNotFoundError:
        return local
    def need(ok):
        if not ok:
            raise ValueError('Resource deployment state binding differs')
    need(info.st_nlink==1 and stat.S_ISREG(info.st_mode) and info.st_uid==os.geteuid() and
         not info.st_mode & 0o077 and info.st_size <= 4096 and registration.resolve()==registration)
    value=json.loads(registration.read_bytes())
    # A deployment may share state only with its own primary checkout.
    gitfile=Path(code_root)/'.git'
    need(gitfile.is_file() and not gitfile.is_symlink())
    prefix,sep,name=gitfile.read_text().strip().partition(': ')
    need(prefix=='gitdir' and sep and Path(name).is_absolute())
    worktree_git=Path(name).resolve()
    common=(worktree_git/(worktree_git/'commondir').read_text().strip()).resolve()
    need(common.name=='.git' and worktree_git.parent==common/'worktrees' and
         Path((worktree_git/'gitdir').read_text().strip()).resolve()==gitfile.resolve())
    state=common.parent/'.local'
    s=state.lstat()
    need(stat.S_ISDIR(s.st_mode) and s.st_uid==os.geteuid() and not s.st_mode & 0o022 and
         state.resolve()==state and value=={'schema':'omc-resource-state/1','root':str(state),'identity':[s.st_dev,s.st_ino]})
    return state
