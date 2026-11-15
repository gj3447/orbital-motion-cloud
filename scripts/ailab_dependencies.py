"""Capture pinned external Git trees without executing repository bootstrap scripts."""
import configparser
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
from urllib.parse import urlsplit,urljoin
from scripts.ailab_import import atomic,digest,now,read,safe_error
from scripts.ailab_history import history_command,read_blob


def github_name(url):
    if url.startswith('git@github.com:'):
        value=url.split(':',1)[1]
    else:
        parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname!='github.com' or parsed.username or parsed.password:
            raise ValueError('UNSUPPORTED_DEPENDENCY_ORIGIN')
        value=parsed.path.lstrip('/')
    value=value.removesuffix('.git')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+',value):raise ValueError('INVALID_DEPENDENCY_ORIGIN')
    return value


def public_origin(url, parent_url=None):
    if url.startswith(('./','../')) and parent_url:
        url=urljoin(parent_url.rstrip('/')+'/',url)
    if url.startswith('git@github.com:'):url='https://github.com/'+url.split(':',1)[1]
    p=urlsplit(url)
    if p.scheme!='https' or p.hostname not in ('github.com','gitlab.com') or p.username or p.password or p.query or p.fragment:
        raise ValueError('UNSUPPORTED_DEPENDENCY_ORIGIN')
    name=p.path.strip('/').removesuffix('.git')
    if not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+',name):raise ValueError('INVALID_DEPENDENCY_ORIGIN')
    return 'https://'+p.hostname+'/'+name+'.git',name,p.hostname


def nested_links(binding):
    h={'git_directory':binding['git_directory']};pin=binding['commit']
    raw=subprocess.run([*history_command(h),'ls-tree','-r','-z',pin],capture_output=True,check=True,timeout=60).stdout
    links={row.split(b'\t',1)[1].decode():row.split(b'\t',1)[0].split()[2].decode() for row in raw.split(b'\0') if row.startswith(b'160000 commit ')}
    if not links:return []
    urls={};content=read_blob(h,pin,'.gitmodules')
    if content:
        config=configparser.ConfigParser(interpolation=None);config.read_string(content.decode())
        for section in config.sections():
            if config.has_option(section,'path') and config.has_option(section,'url'):urls[config[section]['path']]=config[section]['url']
    result=[]
    for path,commit in links.items():
        url=urls.get(path)
        if url:url=public_origin(url,binding['canonical_url'])[0]
        result.append({'parent_repository':binding['origin'],'parent_commit':pin,'path':path,'commit':commit,'url':url,
                       'depth':binding.get('depth',0)+1,'status':'PENDING' if url else 'ORIGIN_UNRESOLVED'})
    return result


def discover(importer):
    bindings=[]
    for repo in importer.inventory['repos']:
        h=importer.state(repo)['components'].get('history',{})
        if h.get('status')!='VERIFIED':continue
        commit=read(h['manifest'])['refs'].get('refs/heads/'+repo['default_branch'])
        if not commit:continue
        raw=subprocess.run([*history_command(h),'ls-tree','-r','-z',commit],capture_output=True,check=True,timeout=60).stdout
        links={row.split(b'\t',1)[1].decode():row.split(b'\t',1)[0].split()[2].decode() for row in raw.split(b'\0') if row.startswith(b'160000 commit ')}
        if not links:continue
        urls={}
        content=read_blob(h,commit,'.gitmodules')
        if content:
            config=configparser.ConfigParser(interpolation=None);config.read_string(content.decode())
            for section in config.sections():
                if config.has_option(section,'path') and config.has_option(section,'url'):
                    urls[config[section]['path']]=config[section]['url']
        # Legacy archive committed nested repositories as gitlinks. The pinned
        # clone manifest supplies their URLs; its shell code is never executed.
        script=read_blob(h,commit,'BPC/git/_clone.sh')
        if script:
            for line in script.decode().splitlines():
                if line.startswith('clone '):
                    parts=shlex.split(line)
                    if len(parts)==3:urls['BPC/git/'+parts[2]]=parts[1]
        for path,pin in links.items():
            bindings.append({'parent_repository':repo['full_name'],'parent_repo_id':repo['id'],'parent_commit':commit,
                             'path':path,'commit':pin,'url':urls.get(path),'status':'PENDING' if path in urls else 'ORIGIN_UNRESOLVED'})
    return bindings


def collect(importer):
    bindings=discover(importer);roots={};expanded=set()
    signature=hashlib.sha256(json.dumps(bindings,sort_keys=True).encode()).hexdigest()
    cached=read(importer.root/'dependencies/index.json',{})
    if cached.get('source_signature')==signature and all(b['status']=='VERIFIED' and Path(b['git_directory']).is_dir() for b in cached.get('bindings',[])):
        return {'bindings':len(cached['bindings']),'verified':len(cached['bindings']),'unresolved':[],'reused':True}
    for binding in bindings:
        if not binding['url']:continue
        try:
            url,name,host=public_origin(binding['url']);pin=binding['commit'];key=url+'@'+pin
            if key in roots:
                binding.update(roots[key]);continue
            known=next((r for r in importer.inventory['repos'] if r['full_name'].lower()==name.lower()),None)
            h=importer.state(known)['components'].get('history',{}) if known else {}
            if h.get('status')=='VERIFIED':
                check=subprocess.run([*history_command(h),'cat-file','-e',pin+'^{commit}'],capture_output=True)
                if check.returncode==0:
                    result={'status':'VERIFIED','git_directory':h['git_directory'],'origin':name,'canonical_url':url,'scope':'PINNED_TREE_REUSED_FROM_ORGANIZATION_CAPTURE'}
                    roots[key]=result;binding.update(result)
                    if key not in expanded and binding.get('depth',0)<4:
                        expanded.add(key)
                        children=nested_links(binding)
                        if len(bindings)+len(children)>100:binding.update(status='LIMIT_EXCEEDED',error='DEPENDENCY_COUNT_BUDGET')
                        else:bindings.extend(children)
                    continue
            metadata=importer.remote.api('repos/'+name) if host=='github.com' else {}
            if metadata.get('private'):raise ValueError('PRIVATE_DEPENDENCY_REQUIRES_OWNER_GATEWAY_CAPTURE')
            repo_key=str(metadata['id']) if metadata else 'url-'+hashlib.sha256(url.encode()).hexdigest()[:20]
            directory=importer.root/'dependencies'/repo_key/pin
            bare=directory/'repository.git';directory.mkdir(parents=True,exist_ok=True,mode=0o700)
            if not bare.exists():subprocess.run(['git','init','--bare','--quiet','--template=',str(bare)],check=True)
            base=['git','-c','safe.directory='+str(bare.resolve()),'-c','credential.helper=','-c','gc.auto=0','-c','fetch.unpackLimit=1','-C',str(bare)]
            env={**os.environ,'GIT_TERMINAL_PROMPT':'0'}
            exists=subprocess.run([*base,'cat-file','-e',pin+'^{commit}'],capture_output=True)
            if exists.returncode:
                subprocess.run([*base,'fetch','--quiet','--depth=1','--no-tags','--no-auto-maintenance',url,pin+':refs/omc/pinned'],
                               env=env,capture_output=True,check=True,timeout=900)
            subprocess.run([*base,'fsck','--full','--no-dangling'],capture_output=True,check=True,timeout=300)
            subprocess.run([*base,'cat-file','-e',pin+'^{commit}'],capture_output=True,check=True)
            result={'status':'VERIFIED','git_directory':str(bare),'origin':name,'canonical_url':url,'scope':'PINNED_SUBMODULE_TREE; EXTERNAL_HISTORY_NOT_REQUESTED'}
            atomic(directory/'manifest.json',{'schema':'omc-ailab-dependency/1',**binding,**result,'observed_at':now(),'verification':'EXACT_GITLINK_COMMIT_AND_GIT_FSCK_FULL'})
            result['manifest']=str(directory/'manifest.json');result['manifest_sha256']=digest(directory/'manifest.json')
            roots[key]=result;binding.update(result)
            if key not in expanded and binding.get('depth',0)<4:
                expanded.add(key)
                children=nested_links(binding)
                if len(bindings)+len(children)>100:binding.update(status='LIMIT_EXCEEDED',error='DEPENDENCY_COUNT_BUDGET')
                else:bindings.extend(children)
        except (ValueError,OSError,subprocess.SubprocessError) as exc:
            binding.update(status='UNAVAILABLE',error=safe_error(exc))
        print(json.dumps({k:binding.get(k) for k in ('parent_repository','path','status','origin','error')}),flush=True)
    for binding in bindings:
        if binding.get('depth',0)>=4 and binding['status']=='VERIFIED' and nested_links(binding):
            binding.update(status='LIMIT_EXCEEDED',error='DEPENDENCY_DEPTH_BUDGET')
    output={'schema':'omc-ailab-dependencies/1','observed_at':now(),'scope':'RECURSIVE_PINNED_GITLINKS; MAXIMUM_DEPTH_4','source_signature':signature,'bindings':bindings}
    atomic(importer.root/'dependencies/index.json',output)
    return {'bindings':len(bindings),'verified':sum(x['status']=='VERIFIED' for x in bindings),
            'unresolved':[x for x in bindings if x['status']!='VERIFIED']}
