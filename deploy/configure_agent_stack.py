#!/usr/bin/env python3
"""Configure two loopback A2A user services using the installed SDKs; tasks stay bounded."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.request

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.agents import runtime
from scripts.agent_store import read,write,require


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--start',action='store_true')
    p.add_argument('--service-mode',choices=('bounded','persistent'),
                   help='Read-only servers persist at login; omitted: preserve current mode')
    p.add_argument('--model-url');p.add_argument('--model-id')
    a=p.parse_args()
    install=runtime()
    base=ROOT/'.local/agents';base.mkdir(parents=True,exist_ok=True,mode=0o700)
    stack_path=base/'stack.json'
    previous=read(stack_path) if stack_path.exists() else {}
    service_mode=a.service_mode or previous.get('service_mode','bounded')
    persistent=service_mode=='persistent'
    token=base/'gateway.token'
    if not token.exists():
        fd=os.open(token,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as f:f.write(secrets.token_urlsafe(48)+'\n')
    config_path=base/'config.json'
    if config_path.exists():
        c=read(config_path)
    else:
        c={'schema':'omc-agent-config/1','agents':{'observer':'http://127.0.0.1:19210','reviewer':'http://127.0.0.1:19211'},
           'token_file':str(token),'state_dir':str(Path(install['artifact_root'])/'state'),
           'ops_config':str(ROOT/'.local/ops/config.json'),'model':None}
    if a.model_url:
        from urllib.parse import urlsplit
        u=urlsplit(a.model_url)
        require(u.scheme=='http' and u.hostname=='127.0.0.1' and u.port and u.path in ('','/') and not u.username and not u.query and not u.fragment,'Loopback model URL required')
        with urllib.request.urlopen(a.model_url.rstrip('/')+'/v1/models',timeout=5) as response:
            raw=response.read(65537);require(len(raw)<=65536,'Model identity response too large');models=json.loads(raw)['data']
        selected=[m for m in models if m['id']==a.model_id] if a.model_id else models
        require(len(selected)==1 and selected[0].get('root'),'Specify one exact model ID')
        c['model']={'url':a.model_url.rstrip('/'),'id':selected[0]['id'],'root':selected[0]['root']}
    Path(c['state_dir']).mkdir(parents=True,exist_ok=True,mode=0o700)
    write(config_path,c)
    units=Path.home()/'.config/systemd/user';units.mkdir(parents=True,exist_ok=True)
    services=[]
    for role in ['observer','reviewer']:
        service='omc-agent-'+role+'.service';services.append(service)
        text=f'''[Unit]
Description=OMC A2A {role} (read-only gateway)
StartLimitIntervalSec=300
StartLimitBurst=3

[Service]
Type=simple
WorkingDirectory={ROOT}
ExecStart={install['python']} -m scripts.agent_runtime --config {config_path} serve --role {role}
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=LANGSMITH_TRACING=false
Environment=LANGCHAIN_TRACING_V2=false
Environment=GIT_TERMINAL_PROMPT=0
MemoryMax=384M
MemorySwapMax=0
CPUQuota=50%
TasksMax=64
RuntimeMaxSec={'infinity' if persistent else '3600'}
TimeoutStopSec=10
KillMode=control-group
Restart={'on-failure' if persistent else 'no'}
RestartSec=10s
NoNewPrivileges=yes
UMask=0077

[Install]
WantedBy=default.target
'''
        dest=units/service
        if dest.exists(): require('OMC A2A' in dest.read_text(),'Unit is owned by another installer')
        dest.write_text(text)
    subprocess.run(['systemd-analyze','--user','verify',*[str(units/s) for s in services]],check=True,timeout=30)
    subprocess.run(['systemctl','--user','daemon-reload'],check=True,timeout=30)
    subprocess.run(['systemctl','--user','enable' if persistent else 'disable',*services],check=True,timeout=30)
    if a.start:
        subprocess.run(['systemctl','--user','start',*services],check=True,timeout=60)
        ready=False
        for attempt in range(3):
            try:
                for role,url in c['agents'].items():
                    with urllib.request.urlopen(url+'/health',timeout=3) as response:
                        health=json.loads(response.read(4096))
                    require(health.get('status')=='ok' and health.get('agent')=='omca:agent:'+role,'Agent health identity mismatch')
                ready=True;break
            except (OSError,ValueError):
                if attempt<2:time.sleep(30)
        require(ready,'Agent startup health failed; inspect the two service journals')
    write(base/'stack.json',{'schema':'omc-agent-stack/1','services':services,'config':str(config_path),
         'state_dir':c['state_dir'],'service_mode':service_mode,'runtime_max_seconds':None if persistent else 3600,
         'login_enabled':persistent,'model_registered':bool(c['model'])})
    print(json.dumps({'services':services,'started':a.start,'model':c['model']},ensure_ascii=False))


if __name__=='__main__':main()
