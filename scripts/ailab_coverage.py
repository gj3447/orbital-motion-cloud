"""Report finite collection coverage without equating new observations with old declarations."""
from pathlib import Path
import hashlib
import json
from scripts.ailab_import import read,digest
from scripts.ailab_assets import asset_plan


def coverage(importer):
    repos=importer.inventory['repos'];states=[importer.state(r)['components'] for r in repos]
    assets=asset_plan(importer);drift=[];unresolved=[];snapshots=0;current_ready=0
    for a in assets:
        state=read(importer.root/'asset-state'/(a['key']+'.json'),{})
        captures=state.get('current_captures',{})
        good={n for n,c in captures.items() if Path(c['path']).is_file() and Path(c['path']).stat().st_size==c['bytes'] and digest(c['path'])==c['sha256']}
        snapshots+=len(good)
        changed={m['path'] for m in state.get('mismatches',[])}
        missing=set(state.get('missing_files',[]))
        ready=a['state']=='VERIFIED' or (a['state']=='PARTIAL' and not missing and not a['pending_files'] and changed and changed<=good)
        current_ready+=int(bool(ready))
        if changed:drift.append({'repository':a['repository'],'asset':a['asset_id'],'files':sorted(changed),'current_captured':sorted(changed&good)})
        if not ready:unresolved.append({'repository':a['repository'],'asset':a['asset_id'],'state':a['state'],'pending_files':a['pending_files'],'missing_files':sorted(missing)})
    lfs=read(importer.root/'lfs/index.json',{})
    deps=read(importer.root/'dependencies/index.json',{})
    scopes={
        'git':bool(repos) and all(s.get('history',{}).get('status') in ('VERIFIED','EMPTY') for s in states),
        'git_refresh':all(not s.get('history',{}).get('last_refresh_error') for s in states),
        'github_metadata':bool(repos) and all(s.get('metadata',{}).get('status')=='VERIFIED' for s in states),
        'wiki_discussions_release_assets':bool(repos) and all(s.get('extras',{}).get('status')=='VERIFIED' for s in states),
        'lfs':bool(lfs) and all(x['status']=='VERIFIED' for x in lfs.get('objects',{}).values()),
        'registered_data_current':bool(assets) and current_ready==len(assets),
        'pinned_dependencies':bool(deps) and all(x['status']=='VERIFIED' for x in deps.get('bindings',[]))}
    from scripts.ailab_verify import snapshot_signature
    verification=read(importer.root/'verification.json',{})
    worktrees=read(importer.root/'worktrees/census.json',{})
    worktree_copies=read(importer.root/'worktrees/index.json',{}).get('worktrees',{})
    retained={r['path']:r for r in worktree_copies.values() if r['status']=='VERIFIED'}
    worktree_gaps=[{'path':r['path'],'status':r['status'] if r['status']!='OBSERVED' else 'NOT_CAPTURED'}
                   for r in worktrees.get('worktrees',[]) if r['status']=='ERROR' or r['status']=='OBSERVED' and
                   (r['path'] not in retained or retained[r['path']].get('version')!=hashlib.sha256(json.dumps([r.get('head'),r.get('changes',[])],sort_keys=True).encode()).hexdigest())]
    db_census=read(importer.root/'databases/census.json',{})
    db_copies=read(importer.root/'databases/index.json',{}).get('captures',{})
    db_gaps=[]
    for source in db_census.get('sources',[]):
        if source['status']!='OBSERVED':db_gaps.append({'source':source['container'],'status':source['status'],'error':source.get('error')});continue
        for db in source.get('databases',[{'name':'current-objects'}]):
            key=source['container']+':'+db['name'];captured=db_copies.get(key,{})
            if captured.get('status')!='VERIFIED' or captured.get('census_at')!=db_census['observed_at']:
                db_gaps.append({'source':key,'status':captured.get('status','NOT_CAPTURED'),'error':captured.get('error')})
    extended={'retained_bytes_reverified':verification.get('status')=='VERIFIED' and verification.get('signature')==snapshot_signature(importer),
              'asset_restore_exercised':read(importer.root/'last-restore.json',{}).get('status')=='VERIFIED',
              'registered_worktrees':bool(worktrees) and not worktree_gaps,
              'running_application_stores':bool(db_census) and not db_gaps}
    local_proof=read(importer.root/'local-verification.json',{})
    expected_indexes={name:digest(importer.root/name) for name in ('worktrees/index.json','databases/index.json') if (importer.root/name).is_file()}
    extended['local_capture_bytes_reverified']=bool(expected_indexes) and local_proof.get('status')=='VERIFIED' and local_proof.get('index_signatures')==expected_indexes
    from scripts.ailab_runtime import automation_health
    automation=automation_health(importer.config)
    snapshot_ready=all(scopes.values()) and all(extended.values())
    return {'scope':'ACCESSIBLE_ORGANIZATION_GIT_AND_GITHUB_CONTENT; REGISTERED_DATA_CURRENT_CAPTURES; PINNED_DEPENDENCIES; OWNER_WORKTREES; RUNNING_DELL_APPLICATION_STORES',
            'checks':scopes,'declared_scope_ready':all(scopes.values()),'registered_assets':len(assets),
            'extended_checks':extended,'snapshot_ready':snapshot_ready,
            'operational_ready':snapshot_ready and automation['healthy'],'automation':automation,
            'worktree_gaps':worktree_gaps,'database_gaps':db_gaps,
            'verification':{k:verification.get(k) for k in ('status','finished_at','checks','errors')},
            'declared_hash_matches':sum(a['state']=='VERIFIED' for a in assets),'current_ready_assets':current_ready,
            'current_captured_files':snapshots,'historical_declaration_drift':drift,'unresolved_assets':unresolved,
            'outside_scope':['credentials and authentication/system databases','unreachable upstream Git objects',
                             'external dependency history beyond pinned trees','stopped or unregistered services and versions already permanently deleted at the source']}
