"""Owner repair before a new, explicitly targeted HOH acceptance request is bound."""
import json
import subprocess
import os
import stat

from .resource_judgment import recovery_decision, retained_shortfall
from . import cluster_owner
from . import program_launch as launch
from deploy import archive_eval_cache, renew_eval_python


ENROLLMENT = {'schema':'omc-hoh-admission-recovery/1','program':'hoh-ci-acceptance',
              'node':'inspect-eval-01','authority':'Dimension Walker','enabled':True}


def enrolled(catalog_path, name, on, existing, pinned):
    if (catalog_path.resolve()!=launch.DEFAULT.resolve() or name!=ENROLLMENT['program'] or
            on not in (None,ENROLLMENT['node']) or existing or pinned):
        return False
    policy=catalog_path.parent/'hoh-admission-recovery.json'
    if not policy.exists():return False
    info=policy.lstat()
    launch.require(stat.S_ISREG(info.st_mode) and info.st_uid==os.getuid() and not info.st_mode & 0o077 and
                   launch.load(policy)==ENROLLMENT, 'Invalid private HOH recovery enrollment')
    return True


def candidate(catalog, memory, prefer, on):
    plan=launch.plan(catalog,ENROLLMENT['program'],memory=memory,on=on,prefer=prefer)
    if plan['selected'] is not None:
        # A still-fresh sample may precede the last job's persistent cache growth.
        return plan['selected'] == ENROLLMENT['node']
    for row in plan['candidates']:
        if row['node']!=ENROLLMENT['node']:continue
        diagnostic=row.get('owner_admission',{})
        return (diagnostic.get('code')=='INTERPRETER_CHANGED' or
                diagnostic.get('retained_storage',{}).get('status')=='BLOCKED')
    return False


def prepare(catalog_path, *, name, on, input_path, existing, pinned):
    launch.require(name == 'hoh-ci-acceptance' and on == renew_eval_python.NODE and not existing and not pinned,
                   'Owner recovery requires a fresh unticketed HOH evaluation request')
    launch.require(catalog_path.resolve() == launch.DEFAULT.resolve(), 'Recovery requires the installed owner catalog')
    request = launch.load(input_path)
    launch.require(isinstance(request, dict) and set(request) == {'archive_sha256','revision'} and
                   isinstance(request['archive_sha256'],str) and launch.SHA.fullmatch(request['archive_sha256']) and
                   isinstance(request['revision'],str) and len(request['revision'])==40 and
                   all(c in '0123456789abcdef' for c in request['revision']), 'Expected immutable staged HOH input')
    catalog=launch.validate(launch.load(catalog_path))
    node=catalog['nodes'][on]
    try:
        cluster_owner.query(node)
    except launch.AdmissionBlocked as exc:
        changed=exc.diagnostic.get('code')=='INTERPRETER_CHANGED'
        if recovery_decision(None,interpreter_changed=changed)!='VERIFY_SIGNED_RUNTIME':raise
        renew_eval_python.renew(catalog_path,True)
    current=launch.validate(launch.load(catalog_path))
    node=current['nodes'][on]
    pending=archive_eval_cache.settle_pending(node,False)
    if recovery_decision(None,pending=bool(pending['pending']))=='RECONCILE_SAME_OPERATION':
        archive_eval_cache.settle_pending(node,True)
    measured=json.loads(subprocess.check_output(archive_eval_cache.remote(node,'measure'),timeout=270))
    next_step=recovery_decision(retained_shortfall(measured,current['programs'][name]['max_disk_bytes']))
    if next_step=='TARGET_SATISFIED':return current
    launch.require(next_step=='EVALUATE_OWNER_STEP','Unverified native retained capacity')
    staged=json.loads(subprocess.check_output(archive_eval_cache.remote(node,'staged',**request), timeout=300))
    launch.require(staged=={'verified':True,**request}, 'Staged input readback differs')
    result=archive_eval_cache.archive(catalog_path,True)
    launch.require(result['status']=='CAPACITY_AVAILABLE','Verified cache recovery left insufficient room')
    return launch.validate(launch.load(catalog_path))
