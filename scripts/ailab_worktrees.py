"""Read-only census of the owner's explicit mani projects and registered worktrees."""
import json
import re
from pathlib import PurePosixPath
from scripts.ailab_import import atomic, now, read

CENSUS = r'''
import json,os,pathlib,subprocess,sys,time
projects=json.load(sys.stdin); seen=set(); end=time.monotonic()+240

def git(root,*args):
 return subprocess.run(['git','-c','filter.lfs.process=','-c','filter.lfs.clean=cat','-c','filter.lfs.required=false','-C',root,*args],env={**os.environ,'GIT_OPTIONAL_LOCKS':'0'},capture_output=True,check=True,timeout=120).stdout
for project in projects:
 try:
  if time.monotonic()>end: raise TimeoutError('CENSUS_DEADLINE')
  raw=git(project['path'],'worktree','list','--porcelain','-z')
  roots=[x[9:].decode() for x in raw.split(b'\0') if x.startswith(b'worktree ')]
  for root in roots:
   if root in seen: continue
   seen.add(root); row={'repository':project['repository'],'path':root}
   try:
    if not pathlib.Path(root).is_dir(): row['status']='ABSENT';print(json.dumps(row),flush=True);continue
    if time.monotonic()>end: raise TimeoutError('CENSUS_DEADLINE')
    row['head']=git(root,'rev-parse','HEAD').decode().strip()
    row['branch']=git(root,'rev-parse','--abbrev-ref','HEAD').decode().strip()
    entries=git(root,'status','--porcelain=v1','-z','--untracked-files=all').split(b'\0'); changes=[]; n=0
    while n<len(entries):
     entry=entries[n];n+=1
     if not entry:continue
     code=entry[:2].decode();name=entry[3:].decode();item={'status':code,'file':name}
     if 'R' in code or 'C' in code: item['original']=entries[n].decode();n+=1
     p=pathlib.Path(root)/name
     try:
      st=p.lstat();item['bytes']=st.st_size;item['mtime_ns']=st.st_mtime_ns;item['symlink']=p.is_symlink();item['regular']=p.is_file() and not p.is_symlink()
     except FileNotFoundError:item['deleted']=True
     changes.append(item)
    row.update(status='OBSERVED',changes=changes)
   except Exception as e:row.update(status='ERROR',error=type(e).__name__)
   print(json.dumps(row),flush=True)
 except Exception as e:print(json.dumps({'repository':project['repository'],'path':project['path'],'status':'ERROR','error':type(e).__name__}),flush=True)
'''


def census(importer):
    hub='/data/kjra/PROJECT/AILAB_DASHBOARD'
    raw=importer.remote.run(['cat',hub+'/workspace.mani.yaml']).decode()
    projects=[]; path=None
    for line in raw.splitlines():
        match=re.fullmatch(r'    path: (".*")',line)
        if match:path=str(PurePosixPath(hub)/json.loads(match[1]))
        match=re.fullmatch(r'    url: "git@github.com:(airobotics-ailab/[^" ]+)\.git"',line)
        if match and path:projects.append({'repository':match[1],'path':path});path=None
    if not projects:raise ValueError('OWNER_WORKSPACE_PROJECTS_NOT_FOUND')
    raw=importer.remote.run(['python3','-c',CENSUS],input=json.dumps(projects).encode(),timeout=300)
    rows=[json.loads(line) for line in raw.splitlines()]
    result={'schema':'omc-ailab-worktree-census/1','observed_at':now(),'source':hub+'/workspace.mani.yaml',
            'authority':'SYSTEM_OBSERVATION','projects':len(projects),'worktrees':rows,
            'observed':sum(r['status']=='OBSERVED' for r in rows),'absent':sum(r['status']=='ABSENT' for r in rows),
            'errors':sum(r['status']=='ERROR' for r in rows),
            'changed_worktrees':sum(bool(r.get('changes')) for r in rows),
            'changed_files':sum(len(r.get('changes',[])) for r in rows),
            'changed_bytes':sum(f.get('bytes',0) for r in rows for f in r.get('changes',[]))}
    atomic(importer.root/'worktrees/census.json',result)
    return {k:v for k,v in result.items() if k!='worktrees'}

# The snapshotter runs only against a named registered worktree. It writes stdout,
# never the source index, refs, working tree, credential stores or service state.
SNAPSHOT = r'''
import hashlib,io,json,os,pathlib,stat,subprocess,sys,tarfile
request=json.load(open(sys.argv[1])); root=pathlib.Path(request['path']).resolve(); limit=request['budget']; used=0
base=['git','-c','filter.lfs.process=','-c','filter.lfs.clean=cat','-c','filter.lfs.required=false','-C',str(root)]
env={**os.environ,'GIT_OPTIONAL_LOCKS':'0'}
def git(*args):return subprocess.run([*base,*args],env=env,capture_output=True,check=True,timeout=120).stdout
before=git('status','--porcelain=v1','-z','--untracked-files=all'); head=git('rev-parse','HEAD').decode().strip()
entries=before.split(b'\0');changes=[];n=0
while n<len(entries):
 entry=entries[n];n+=1
 if not entry:continue
 row={'status':entry[:2].decode(),'file':entry[3:].decode()}
 if 'R' in row['status'] or 'C' in row['status']:row['original']=entries[n].decode();n+=1
 changes.append(row)

def safe(name):
 p=pathlib.PurePosixPath(name)
 if p.is_absolute() or '..' in p.parts or '\\' in name:return False
 for part in p.parts:
  low=part.lower()
  if low in {'.git','.ssh','.aws','.gnupg','.venv','node_modules','__pycache__','.mcp.json','.npmrc','.pypirc','.netrc','credentials','hosts.yml','id_rsa','id_ed25519'}:return False
  if low=='.env' or low.startswith('.env.') and not low.endswith(('example','sample','template')):return False
  if low.endswith(('.key','.p12','.pfx')):return False
 return True

class HashReader:
 def __init__(self,stream):self.stream=stream;self.h=hashlib.sha256()
 def read(self,n):
  b=self.stream.read(n);self.h.update(b);return b

files=[];excluded=[];links=[];indexes=[]
with tarfile.open(fileobj=sys.stdout.buffer,mode='w|',format=tarfile.PAX_FORMAT) as tar:
 for row in changes:
  name=row['file'];p=root/name
  if not safe(name):excluded.append({'file':name,'reason':'CREDENTIAL_OR_GENERATED_PATH_POLICY'});continue
  try:
   st=p.lstat()
   if stat.S_ISLNK(st.st_mode):links.append({'file':name,'target':os.readlink(p)});continue
   if not stat.S_ISREG(st.st_mode):continue
   if not p.resolve().is_relative_to(root):excluded.append({'file':name,'reason':'EXTERNAL_PARENT_SYMLINK'});continue
   if used+st.st_size>limit:raise RuntimeError('WORKTREE_BYTE_BUDGET')
   info=tarfile.TarInfo('tree/'+name);info.size=st.st_size;info.mode=stat.S_IMODE(st.st_mode);info.mtime=st.st_mtime
   with p.open('rb') as src:
    reader=HashReader(src);tar.addfile(info,reader);after=os.fstat(src.fileno())
   h=hashlib.sha256()
   with p.open('rb') as src:
    for chunk in iter(lambda:src.read(1024*1024),b''):h.update(chunk)
   if (st.st_size,st.st_mtime_ns,st.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino) or reader.h.hexdigest()!=h.hexdigest():raise RuntimeError('WORKTREE_CHANGED_DURING_CAPTURE')
   files.append({'member':'tree/'+name,'sha256':h.hexdigest(),'bytes':st.st_size,'mode':info.mode});used+=st.st_size
  except FileNotFoundError:
   if 'D' not in row['status']:raise
 staged={r['file'] for r in changes if r['status'][0] not in (' ','?') and safe(r['file'])}
 seen=set()
 for entry in git('ls-files','--stage','-z').split(b'\0'):
  if not entry:continue
  metadata,name=entry.split(b'\t',1);name=name.decode()
  if name not in staged:continue
  mode,oid,stage=metadata.decode().split();indexes.append({'file':name,'mode':mode,'object':oid,'stage':stage})
  if mode=='160000' or oid in seen:continue
  length=int(git('cat-file','-s',oid))
  if used+length>limit:raise RuntimeError('WORKTREE_INDEX_BYTE_BUDGET')
  proc=subprocess.Popen([*base,'cat-file','blob',oid],stdout=subprocess.PIPE,env=env)
  info=tarfile.TarInfo('index/'+oid);info.size=length;info.mode=0o600
  reader=HashReader(proc.stdout);tar.addfile(info,reader);proc.stdout.close()
  if proc.wait()!=0:raise RuntimeError('WORKTREE_INDEX_READ_FAILED')
  files.append({'member':info.name,'sha256':reader.h.hexdigest(),'bytes':length,'mode':info.mode});used+=length;seen.add(oid)
 if git('status','--porcelain=v1','-z','--untracked-files=all')!=before or git('rev-parse','HEAD').decode().strip()!=head:raise RuntimeError('WORKTREE_STATUS_CHANGED_DURING_CAPTURE')
 manifest={'head':head,'changes':changes,'files':files,'index':indexes,'links':links,'excluded':excluded,'bytes':used,'consistency':'SOURCE_SHA256_BEFORE_AFTER_AND_STABLE_HEAD_STATUS','lfs_filter':'DISABLED_FOR_READ_ONLY_OBSERVATION'}
 raw=json.dumps(manifest,sort_keys=True).encode();info=tarfile.TarInfo('manifest.json');info.size=len(raw);info.mode=0o600;tar.addfile(info,io.BytesIO(raw))
'''


def verify_snapshot(path):
    import hashlib, tarfile
    from scripts.ailab_import import allowed_path
    observed={}; manifest=None
    with tarfile.open(path,'r:') as tar:
        for member in tar:
            if not member.isfile() or not allowed_path(member.name) or member.name in observed:
                raise ValueError('UNSAFE_WORKTREE_ARCHIVE_MEMBER')
            with tar.extractfile(member) as stream:
                if member.name=='manifest.json':
                    if manifest is not None or member.size>32*1024**2:raise ValueError('INVALID_WORKTREE_MANIFEST')
                    manifest=json.load(stream);continue
                h=hashlib.sha256()
                for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk)
            observed[member.name]=(h.hexdigest(),member.size)
    if manifest is None or observed!={x['member']:(x['sha256'],x['bytes']) for x in manifest['files']}:
        raise ValueError('WORKTREE_SNAPSHOT_DIGEST_MISMATCH')
    return manifest


def collect(importer, budget=16*1024**3):
    import hashlib, os, shlex, subprocess, time
    from pathlib import Path
    from scripts.ailab_import import digest, safe_error
    from scripts.ailab_history import history_command
    snapshot=read(importer.root/'worktrees/census.json')
    if not snapshot:raise ValueError('RUN_WORKTREE_CENSUS_FIRST')
    pressure=json.loads(importer.remote.run(['/data/kjra/.local/bin/ailab-rebalance','status','--json']))
    if pressure['host']['available']<20*1024**3 or pressure['host']['memory']['some']>20:raise ValueError('DELL_OWNER_MEMORY_PRESSURE')
    prior=read(importer.root/'worktrees/index.json',{}); records=prior.get('worktrees',{});used=0;failed=0;consecutive=0
    repositories={r['full_name']:r for r in importer.inventory['repos']}
    batch=['/data/kjra/.local/bin/ailab-batch','--mem','1G','--name','omc-worktree','--']
    upload=shlex.join([*batch,'git','-c','uploadpack.allowReachableSHA1InWant=true','upload-pack'])
    for row in snapshot['worktrees']:
        if row['status']!='OBSERVED':continue
        key=hashlib.sha256(row['path'].encode()).hexdigest()
        version=hashlib.sha256(json.dumps([row.get('head'),row.get('changes',[])],sort_keys=True).encode()).hexdigest()
        old=records.get(key,{})
        if old.get('version')==version and old.get('status')=='VERIFIED':continue
        dest=importer.root/'worktrees'/key/version;dest.mkdir(parents=True,exist_ok=True,mode=0o700)
        record={'path':row['path'],'repository':row['repository'],'head':row['head'],'version':version,'observed_at':now(),'authority':'SYSTEM_OBSERVATION'}
        try:
            repo=repositories.get(row['repository'])
            if not repo:
                canonical=importer.remote.api('repos/'+row['repository'])
                repo=next((r for r in importer.inventory['repos'] if r['id']==canonical['id']),None)
                if not repo:raise ValueError('WORKTREE_REPOSITORY_NOT_IN_ORGANIZATION_CATALOG')
                repositories[row['repository']]=repo
                record['repository_id']=repo['id']
                record['canonical_repository']=canonical['full_name']
            history=importer.state(repo)['components']['history'];base=history_command(history)
            check=subprocess.run([*base,'cat-file','-e',row['head']+'^{commit}'],capture_output=True)
            ref='refs/omc-worktrees/'+key+'/'+row['head']
            if check.returncode:
                env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_SSH_COMMAND':'ssh -o BatchMode=yes -o ConnectTimeout=15'}
                subprocess.run([*base,'-c','gc.auto=0','fetch','--quiet','--no-tags','--no-auto-maintenance','--no-write-fetch-head',
                                '--upload-pack='+upload,importer.config['gateway']+':'+row['path'],row['head']+':'+ref],
                               env=env,capture_output=True,check=True,timeout=600)
                subprocess.run([*base,'fsck','--connectivity-only','--no-dangling'],capture_output=True,check=True,timeout=120)
            else:
                subprocess.run([*base,'update-ref',ref,row['head']],capture_output=True,check=True,timeout=30)
            record.update(git_directory=history['git_directory'],git_ref=ref)
            if row.get('changes'):
                remote_dir='/var/tmp/kjra-scratch/omc-ailab-worktrees'
                importer.remote.run(['install','-d','-m','700',remote_dir])
                request=remote_dir+'/'+key+'.json'
                importer.remote.run(['dd','of='+request,'status=none'],input=json.dumps({'path':row['path'],'budget':budget-used}).encode())
                archive=dest/'snapshot.tar';temporary=dest/'snapshot.partial'
                importer.remote.stream([*batch,'python3','-c',SNAPSHOT,request],temporary,limit=budget-used+128*1024**2,timeout=900,rate_limit=20*1024**2)
                manifest=verify_snapshot(temporary);temporary.chmod(0o400);temporary.replace(archive)
                record.update(archive=str(archive),sha256=digest(archive),bytes=archive.stat().st_size,files=len(manifest['files']),
                              excluded=manifest['excluded'],links=manifest['links'],snapshot_head=manifest['head'],consistency=manifest['consistency'])
                if manifest['head']!=row['head']:
                    # Preserve both the census baseline and the stable snapshot
                    # baseline if another owner session committed meanwhile.
                    snapshot_ref='refs/omc-worktrees/'+key+'/'+manifest['head']
                    subprocess.run([*base,'-c','gc.auto=0','fetch','--quiet','--no-tags','--no-auto-maintenance','--no-write-fetch-head',
                                    '--upload-pack='+upload,importer.config['gateway']+':'+row['path'],manifest['head']+':'+snapshot_ref],
                                   env={**os.environ,'GIT_TERMINAL_PROMPT':'0','GIT_SSH_COMMAND':'ssh -o BatchMode=yes -o ConnectTimeout=15'},
                                   capture_output=True,check=True,timeout=600)
                    record['snapshot_git_ref']=snapshot_ref
                used+=record['bytes'];atomic(dest/'manifest.json',manifest)
            record['status']='VERIFIED';consecutive=0
        except (OSError,ValueError,subprocess.SubprocessError) as exc:
            record.update(status='FAILED',error=safe_error(exc));failed+=1;consecutive+=1
        records[key]=record
        result={'schema':'omc-ailab-worktrees/1','census_at':snapshot['observed_at'],'updated_at':now(),'worktrees':records}
        atomic(importer.root/'worktrees/index.json',result)
        print(json.dumps({'worktree':row['path'],'status':record['status'],'bytes_this_run':used}),flush=True)
        if consecutive>=3 or used>=budget:break
    return {'observed':snapshot['observed'],'retained':sum(r['status']=='VERIFIED' for r in records.values()),
            'failed':failed,'bytes_this_run':used,'excluded_files':sum(len(r.get('excluded',[])) for r in records.values())}
