"""Native read-only application exports; credentials stay in their source containers."""
import hashlib
import base64
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import uuid

from scripts.ailab_import import atomic, digest, now, read, safe_error

MC_ENV='export MC_HOST_omc="http://${MINIO_ROOT_USER}:${MINIO_ROOT_PASSWORD}@127.0.0.1:9000"; '
MC=['mc','--config-dir','/var/tmp/omc-mc-readonly']
MONGO_LIST="try { const owned=typeof OMC_OWNER_URI!=='undefined'; const a=owned?new Mongo(OMC_OWNER_URI).getDB('admin'):db.getSiblingDB('admin'); if(!owned && process.env.MONGO_INITDB_ROOT_USERNAME) a.auth(process.env.MONGO_INITDB_ROOT_USERNAME,process.env.MONGO_INITDB_ROOT_PASSWORD); print(JSON.stringify(a.runCommand({listDatabases:1,nameOnly:true,authorizedDatabases:true}))); } catch(e) { print(JSON.stringify({ok:0,code:e.code,codeName:e.codeName})); }"


def native_batch(batch, argv):
    # The owner's systemd-run expands $VARIABLE in its argv. Decode the literal
    # command inside the admitted process so container variables resolve there.
    encoded=base64.b64encode(json.dumps(argv).encode()).decode()
    code="import base64,json,os; a=json.loads(base64.b64decode('"+encoded+"')); os.execvp(a[0],a)"
    return [*batch,'python3','-c',code]

# Resolve the owner's *current* Compose contract entirely on Dell. Running
# containers can retain obsolete environment values. Credentials stay on Dell,
# in anonymous stdin pipes; no config, command argument or log contains them.
OWNER_MONGO = r'''
import json,pathlib,subprocess,sys
container,action=sys.argv[1:3]
info=json.loads(subprocess.check_output(['docker','inspect',container]))[0]
labels=info['Config'].get('Labels',{});root=labels.get('com.docker.compose.project.working_dir','')
files=labels.get('com.docker.compose.project.config_files','').split(',')
contract=json.loads(sys.argv[4]) if len(sys.argv)>4 else {}
if contract:root=contract['directory'];files=contract['files']
if not root.startswith('/data/kjra/PROJECT/') or not all(p.startswith('/data/kjra/PROJECT/') for p in files):raise SystemExit(2)
command=['docker','compose']
for path in files:command+=['-f',path]
p=subprocess.run([*command,'config','--format','json'],cwd=root,capture_output=True)
if p.returncode:raise SystemExit(3)
services=json.loads(p.stdout)['services'];service=services.get(labels.get('com.docker.compose.service'))
if not service:service=next((s for s in services.values() if s.get('container_name')==container),None)
if not service:raise SystemExit(4)
env=service.get('environment',{})
user=env.get('MONGO_INITDB_ROOT_USERNAME');password=env.get('MONGO_INITDB_ROOT_PASSWORD')
if not user or not password:raise SystemExit(5)
prefix='process.env.MONGO_INITDB_ROOT_USERNAME='+json.dumps(user)+';process.env.MONGO_INITDB_ROOT_PASSWORD='+json.dumps(password)+';\n'
script=prefix+sys.argv[3]
p=subprocess.run(['docker','exec','-i',container,'mongosh','--nodb' if action=='dump' else '--quiet','--quiet','--file','/dev/stdin'],
                 input=script.encode(),stdout=sys.stdout.buffer,stderr=subprocess.DEVNULL)
raise SystemExit(p.returncode)
'''

# The research queue owns this protected URI reference. Resolve and use it on
# the source host, and bind its loopback port to the exact selected container.
OWNER_SETTINGS_MONGO = r'''
import json,os,pathlib,stat,subprocess,sys,urllib.parse
container,action,script=sys.argv[1:4];contract=json.loads(sys.argv[4])
if action not in ('list','dump') or set(contract)!={'settings_file'}:raise SystemExit(2)
settings=pathlib.Path(contract['settings_file'])
expected=pathlib.Path.home()/'.config/urazi-research/settings.json'
if settings!=expected:raise SystemExit(2)
def protected_read(path,limit,secret=False):
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
 with os.fdopen(fd) as stream:
  info=os.fstat(stream.fileno());mode=stat.S_IMODE(info.st_mode)
  if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or (mode!=0o600 if secret else mode&0o022):raise SystemExit(3)
  value=stream.read(limit+1)
 if len(value)>limit:raise SystemExit(3)
 return value
config=json.loads(protected_read(settings,1024*1024));secret=pathlib.Path(config['mongo_uri_file'])
if not secret.is_absolute() or '..' in secret.parts or secret.parent.resolve()!=settings.parent.resolve():raise SystemExit(3)
uri=urllib.parse.urlsplit(protected_read(secret,16384,True).strip())
ports=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .NetworkSettings.Ports}}',container]))
bound=ports.get('27017/tcp') or []
if uri.scheme!='mongodb' or uri.hostname not in ('localhost','127.0.0.1') or not uri.username or not uri.password:raise SystemExit(4)
if not any(x['HostIp'] in ('127.0.0.1','0.0.0.0') and x['HostPort']==str(uri.port) for x in bound):raise SystemExit(4)
if urllib.parse.unquote(uri.path.lstrip('/'))!=config['database'] or config['database'] in ('admin','config','local'):raise SystemExit(4)
netloc=uri.netloc.rsplit('@',1)[0]+'@127.0.0.1:27017'
value=urllib.parse.urlunsplit(('mongodb',netloc,uri.path,uri.query,''))
payload='const OMC_OWNER_URI='+json.dumps(value)+';\n'+script
p=subprocess.run(['docker','exec','-i',container,'mongosh','--nodb','--quiet','--file','/dev/stdin'],
                 input=payload.encode(),stdout=sys.stdout.buffer,stderr=subprocess.DEVNULL)
raise SystemExit(p.returncode)
'''


def mc(importer, container, args, timeout=300):
    raw=importer.remote.run(['docker','exec',container,'sh','-c',MC_ENV+'exec '+shlex.join([*MC,*args])],timeout=timeout)
    rows=[json.loads(x) for x in raw.splitlines() if x]
    if any(x.get('status')=='error' for x in rows):raise ValueError('NATIVE_OBJECT_STORE_ERROR')
    return rows


def census(importer):
    running=importer.remote.run(['docker','ps','--format','{{json .}}']).decode().splitlines()
    sources=[]
    for line in running:
        entry=json.loads(line);container=entry['Names'];image=entry['Image']
        kind='postgres' if 'postgres' in image or 'pgvector' in image else 'mongo' if image.startswith('mongo:') else 'minio' if image.startswith('minio/minio') else None
        if not kind:continue
        record={'container':container,'image':image,'kind':kind,'authority':'SYSTEM_OBSERVATION'}
        try:
            if kind=='postgres':
                sql='SELECT datname,pg_database_size(oid) FROM pg_database WHERE NOT datistemplate'
                command='exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc '+shlex.quote(sql)
                raw=importer.remote.run(['docker','exec',container,'sh','-c',command],timeout=30).decode()
                record['databases']=[{'name':n,'bytes_on_disk':int(size)} for n,size in (x.rsplit('|',1) for x in raw.splitlines())]
            elif kind=='mongo':
                result=json.loads(importer.remote.run(['docker','exec',container,'mongosh','--quiet','--eval',MONGO_LIST],timeout=30))
                contract=importer.config.get('database_owners',{}).get(container,{})
                if not result.get('ok') and result.get('code') in (13,18) and contract.get('settings_file'):
                    result=json.loads(importer.remote.run(['python3','-c',OWNER_SETTINGS_MONGO,container,'list',MONGO_LIST,json.dumps(contract)],timeout=60))
                    if result.get('ok'):
                        record.update(authentication_source='OWNER_PROTECTED_SETTINGS_URI_ON_SOURCE_HOST',
                                      settings_contract=contract,database_scope='AUTHORIZED_APPLICATION_DATABASES')
                elif not result.get('ok') and result.get('code')==18:
                    result=json.loads(importer.remote.run(['python3','-c',OWNER_MONGO,container,'list',MONGO_LIST,json.dumps(contract)],timeout=60))
                    if result.get('ok'):record['authentication_source']='OWNER_COMPOSE_CURRENT_CONFIG_ON_SOURCE_HOST'
                    if contract:record['compose_contract']=contract
                if not result.get('ok'):raise ValueError('SOURCE_AUTHENTICATION_FAILED' if result.get('code')==18 else 'NATIVE_DATABASE_LIST_REJECTED')
                record['databases']=[x for x in result['databases'] if x['name'] not in ('admin','config','local')]
            else:
                record['objects']=mc(importer,container,['ls','--recursive','--json','omc'])
                record['versions']=mc(importer,container,['ls','--versions','--recursive','--json','omc'])
                record['bytes']=sum(x.get('size',0) for x in record['objects'])
                record['object_count']=len(record['objects'])
            record['status']='OBSERVED'
        except (ValueError,OSError,subprocess.SubprocessError) as exc:
            record.update(status='UNAVAILABLE',error=safe_error(exc))
        sources.append(record)
    result={'schema':'omc-ailab-database-census/1','observed_at':now(),'sources':sources,
            'scope':'RUNNING_DELL_DOCKER_APPLICATION_DATABASES_AND_CURRENT_MINIO_OBJECTS; excludes authentication/system databases'}
    atomic(importer.root/'databases/census.json',result)
    return {'sources':len(sources),'available':sum(x['status']=='OBSERVED' for x in sources),
            'unavailable':[{'container':x['container'],'error':x['error']} for x in sources if x['status']!='OBSERVED'],
            'databases':sum(len(x.get('databases',[])) for x in sources),'objects':sum(x.get('object_count',0) for x in sources)}


def mongo_export_script(database):
    # Secrets enter only an anonymous pipe in the same existing container.
    command='cat | exec mongodump --config=/dev/stdin --archive --gzip --db='+shlex.quote(database)
    return """(async function() { const {spawn}=require('child_process'); const e=process.env;
const auth=e.MONGO_INITDB_ROOT_USERNAME?encodeURIComponent(e.MONGO_INITDB_ROOT_USERNAME)+':'+encodeURIComponent(e.MONGO_INITDB_ROOT_PASSWORD)+'@':'';
const uri=typeof OMC_OWNER_URI!=='undefined'?OMC_OWNER_URI:'mongodb://'+auth+'127.0.0.1:27017/'+(auth?'?authSource=admin':'');
const p=spawn('sh',['-c',COMMAND],{stdio:['pipe',1,2]}); p.stdin.end(JSON.stringify({uri}));
const code=await new Promise(resolve=>p.on('close',resolve)); if(code!==0) process.exit(code||1);
})()
""".replace('COMMAND',json.dumps(command))


def verify_minio_archive(path, objects):
    expected={x['key']:x for x in objects if x.get('type')=='file'}; seen={}
    with tarfile.open(path,'r:') as tar:
        for member in tar:
            if member.isdir():continue
            parts=Path(member.name).parts
            name='/'.join(parts[1:]) # docker cp includes its new payload directory
            if name not in expected or name in seen or not member.isfile():raise ValueError('UNEXPECTED_OBJECT_ARCHIVE_MEMBER')
            h=hashlib.sha256();md5=hashlib.md5(usedforsecurity=False)
            with tar.extractfile(member) as stream:
                for chunk in iter(lambda:stream.read(1024*1024),b''):h.update(chunk);md5.update(chunk)
            spec=expected[name]
            if member.size!=spec['size']:raise ValueError('OBJECT_SIZE_MISMATCH')
            etag=spec.get('etag','')
            if re.fullmatch('[0-9a-f]{32}',etag) and md5.hexdigest()!=etag:raise ValueError('OBJECT_ETAG_MISMATCH')
            seen[name]={'sha256':h.hexdigest(),'bytes':member.size,'source_etag':etag,
                        'verification':'SOURCE_ETAG_MD5_AND_SIZE' if re.fullmatch('[0-9a-f]{32}',etag) else 'NATIVE_MC_COPY_AND_LOCAL_SHA256'}
    if set(seen)!=set(expected):raise ValueError('MISSING_OBJECT_ARCHIVE_MEMBERS')
    return seen


def collect(importer,budget=8*1024**3):
    observed=read(importer.root/'databases/census.json')
    if not observed:raise ValueError('RUN_DATABASE_CENSUS_FIRST')
    pressure=json.loads(importer.remote.run(['/data/kjra/.local/bin/ailab-rebalance','status','--json']))
    if pressure['host']['available']<20*1024**3 or pressure['host']['memory']['some']>20:raise ValueError('DELL_OWNER_MEMORY_PRESSURE')
    prior=read(importer.root/'databases/index.json',{});records=prior.get('captures',{});used=0;failed=0;consecutive=0
    batch=['/data/kjra/.local/bin/ailab-batch','--mem','1G','--name','omc-databases','--']
    for source in observed['sources']:
        if source['status']!='OBSERVED':continue
        container=source['container'];kind=source['kind']
        for db in source.get('databases',[{'name':'current-objects'}]):
            name=db['name'];key=container+':'+name
            if records.get(key,{}).get('census_at')==observed['observed_at'] and records[key]['status']=='VERIFIED':continue
            dest=importer.root/'databases'/container/uuid.uuid4().hex;dest.mkdir(parents=True,mode=0o700)
            temporary=dest/'export.partial';record={'container':container,'database':name,'kind':kind,'observed_at':now(),
                    'census_at':observed['observed_at'],'authority':'SYSTEM_OBSERVATION'}
            remote_directory=None
            try:
                if kind=='postgres':
                    command='exec pg_dump -U "$POSTGRES_USER" --format=custom --no-owner --no-acl --dbname='+shlex.quote(name)
                    importer.remote.stream(native_batch(batch,['docker','exec',container,'sh','-c',command]),temporary,limit=budget-used,timeout=1200,rate_limit=20*1024**2)
                    subprocess.run(['pg_restore','--list',str(temporary)],stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,check=True,timeout=60)
                    suffix='.pgdump';record['consistency']='PG_DUMP_TRANSACTION_SNAPSHOT';record['format_check']='PG_RESTORE_LIST'
                elif kind=='mongo':
                    if source.get('settings_contract'):
                        command=['python3','-c',OWNER_SETTINGS_MONGO,container,'dump',mongo_export_script(name),json.dumps(source['settings_contract'])]
                    else:
                        command=['python3','-c',OWNER_MONGO,container,'dump',mongo_export_script(name),json.dumps(source.get('compose_contract',{}))] if source.get('authentication_source') else ['docker','exec',container,'mongosh','--nodb','--quiet','--eval',mongo_export_script(name)]
                    importer.remote.stream(native_batch(batch,command),temporary,limit=budget-used,timeout=600,rate_limit=20*1024**2)
                    record['authentication_source']=source.get('authentication_source','EXISTING_CONTAINER_ENVIRONMENT')
                    import gzip
                    with gzip.open(temporary,'rb') as stream:
                        header=stream.read(4)
                        if header!=bytes.fromhex('6de29981'):raise ValueError('INVALID_MONGO_ARCHIVE_HEADER')
                        while stream.read(1024*1024):pass
                    suffix='.mongodump.gz';record['consistency']='NATIVE_MONGODUMP_READ_ONLY; COLLECTIONS_NOT_ONE_TRANSACTION'
                else:
                    remote_directory='/var/tmp/omc-object-export-'+uuid.uuid4().hex
                    importer.remote.run(['docker','exec',container,'sh','-c','mkdir -p -- '+shlex.quote(remote_directory+'/payload')],timeout=30)
                    buckets=sorted({x['key'].split('/',1)[0] for x in source['objects'] if x.get('type')=='file'})
                    commands=[]
                    if importer.config.get('minio_read_mode',{}).get(container)=='exact_objects':
                        from scripts.ailab_import import allowed_path
                        parents=set()
                        for obj in source['objects']:
                            if obj.get('type')!='file':continue
                            if not allowed_path(obj['key']):raise ValueError('UNSAFE_OBJECT_FILESYSTEM_PATH')
                            target=remote_directory+'/payload/'+obj['key'];parent=str(Path(target).parent)
                            if parent not in parents:
                                commands.append(shlex.join(['mkdir','-p','--',parent]));parents.add(parent)
                            commands.append(shlex.join([*MC,'cat','omc/'+obj['key']])+' > '+shlex.quote(target))
                        record['transfer_method']='NATIVE_MC_EXACT_OBJECT_READS'
                    else:
                        for bucket in buckets:
                            commands.append(shlex.join(['mkdir','-p','--',remote_directory+'/payload/'+bucket]))
                            commands.append(shlex.join([*MC,'mirror','--quiet','omc/'+bucket,remote_directory+'/payload/'+bucket]))
                        record['transfer_method']='NATIVE_MC_BUCKET_MIRRORS'
                    for offset in range(0,len(commands),60):
                        command='set -e; '+MC_ENV+'; '.join(commands[offset:offset+60])
                        importer.remote.run(native_batch(batch,['docker','exec',container,'sh','-c',command]),timeout=900)
                    expected=list(source['objects']);current={x['key']:x for x in expected};versions=[];extra_commands=[]
                    for obj in source.get('versions',[]):
                        if obj.get('type')!='file':
                            versions.append({**obj,'representation':'METADATA_ONLY'});continue
                        latest=current.get(obj['key'],{})
                        if (obj.get('etag'),obj.get('size'))==(latest.get('etag'),latest.get('size')):
                            versions.append({**obj,'member':obj['key'],'representation':'IDENTICAL_CURRENT_OBJECT_BYTES'});continue
                        if not obj.get('versionId'):raise ValueError('OBJECT_VERSION_ID_MISSING')
                        member='.omc-versions/'+hashlib.sha256((obj['key']+':'+obj['versionId']).encode()).hexdigest()
                        expected.append({**obj,'key':member})
                        versions.append({**obj,'member':member,'representation':'EXACT_SOURCE_VERSION'})
                        extra_commands.append(shlex.join([*MC,'cp','--quiet','--version-id',obj['versionId'],'omc/'+obj['key'],remote_directory+'/payload/'+member]))
                    if extra_commands:
                        importer.remote.run(['docker','exec',container,'mkdir','-p',remote_directory+'/payload/.omc-versions'])
                        for offset in range(0,len(extra_commands),40):
                            importer.remote.run(native_batch(batch,['docker','exec',container,'sh','-c','set -e; '+MC_ENV+'; '.join(extra_commands[offset:offset+40])]),timeout=300)
                    after=mc(importer,container,['ls','--recursive','--json','omc'])
                    signature=lambda rows:sorted((x['key'],x.get('etag'),x.get('size')) for x in rows)
                    if signature(after)!=signature(source['objects']):raise ValueError('OBJECT_STORE_CHANGED_DURING_EXPORT')
                    importer.remote.stream(['docker','cp',container+':'+remote_directory+'/payload','-'],temporary,
                                           limit=min(budget-used,sum(x.get('size',0) for x in expected)+len(expected)*8192+16*1024**2),timeout=300)
                    members=verify_minio_archive(temporary,expected)
                    atomic(dest/'versions.json',versions)
                    atomic(dest/'objects.json',members);suffix='.tar';record.update(objects=len(members),
                        manifest=str(dest/'objects.json'),manifest_sha256=digest(dest/'objects.json'),
                        version_manifest=str(dest/'versions.json'),version_manifest_sha256=digest(dest/'versions.json'),
                        object_versions=sum(x.get('type')=='file' for x in versions),
                        consistency='STABLE_CURRENT_OBJECTS_AND_EXACT_HISTORICAL_VERSION_IDS')
                target=dest/('export'+suffix);temporary.chmod(0o400);temporary.replace(target)
                record.update(status='VERIFIED',path=str(target),sha256=digest(target),bytes=target.stat().st_size)
                used+=record['bytes'];consecutive=0
            except (OSError,ValueError,subprocess.SubprocessError,tarfile.TarError) as exc:
                record.update(status='FAILED',error=safe_error(exc));failed+=1;consecutive+=1
            finally:
                if remote_directory:
                    # Only the exact UUID export made by this invocation is removed.
                    importer.remote.run(['docker','exec',container,'sh','-c','rm -rf -- '+shlex.quote(remote_directory)],timeout=60)
            records[key]=record
            atomic(importer.root/'databases/index.json',{'schema':'omc-ailab-databases/1','updated_at':now(),'captures':records})
            print(json.dumps({'database':key,'status':record['status'],'bytes_this_run':used}),flush=True)
            if consecutive>=3 or used>=budget:return {'failed':failed,'bytes':used,'captures':len(records)}
    return {'failed':failed,'bytes':used,'captures':len(records),
            'unavailable':[x['container'] for x in observed['sources'] if x['status']!='OBSERVED']}
