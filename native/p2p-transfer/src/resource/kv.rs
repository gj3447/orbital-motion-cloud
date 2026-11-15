//! Fixed isolated KV comparison. Root-owned units start only frozen containers;
//! the signed controller retains the lease until both service and probe stop.
use super::{common::*, policy::Policy, lifecycle, spec};
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{collections::BTreeMap, io::{BufRead, BufReader, Read, Write},
    path::{Path, PathBuf}, process::{Command, Stdio}, time::Instant};

pub const SERVICE_MEMORY: u64 = 14 << 30;
pub const OWNER_MEMORY: u64 = 16 << 30;
pub const MIN_AVAILABLE: u64 = OWNER_MEMORY + (8 << 30);
pub const MODEL_ROOT: &str = "/models/snapshots/1cfa9a7208912126459214e8b04321603b3df60c";
pub const IMAGE: &str = "sha256:30a38a1d74a17365eca400e83ffd885b250e0c8c0d3c5b508afa8c412d2ddf95";

pub fn registered_services(p:&Policy,operation:&str)->Result<Value>{
    ensure!(operation.len()==32&&operation.bytes().all(|c|c.is_ascii_hexdigit()&&!c.is_ascii_uppercase()),"KV registry operation identity");
    let services=if p.value["schema"]=="omc-resource-owner-policy/3" {
        let directory=p.directory.join("kv-services");owned(&directory,p.owner,true)?;
        let value:Value=serde_json::from_slice(&read(&directory.join(format!("{operation}.json")),p.owner,16384)?)?;
        ensure!(exact(&value,&["schema","operation_id","artifact_sha256","services"])&&value["schema"]=="omc-kv-registration/1"&&
                value["operation_id"]==operation&&value["artifact_sha256"]==p.value["artifact_sha256"],"KV registry release/operation changed");
        value["services"].clone()
    }else{p.value["kv_services"].clone()};
    ensure!(exact(&services,&["baseline","disk"]),"Both registered KV modes required");
    for mode in ["baseline","disk"]{validate_profile(&services[mode],mode)?;ensure!(services[mode]["operation_id"]==operation,"KV registry operation differs");}
    ensure!(services["baseline"]["container_id"]!=services["disk"]["container_id"],"Distinct KV containers required");
    Ok(services)
}

pub fn registered(p:&Policy,profile:&Value)->Result<()> {
    let services=registered_services(p,string(profile,"operation_id")?)?;
    ensure!(services[string(profile,"mode")?]==*profile,"KV owner registration differs");Ok(())
}

pub fn validate_profile(v: &Value, mode: &str) -> Result<()> {
    ensure!(["baseline","disk"].contains(&mode) && exact(v,&["schema","mode","service_uid","container_id","unit","unit_sha256",
        "socket","backend_socket","proxy_unit","proxy_unit_sha256","disk_path","model_id","model_root","plan_sha256","metadata_sha256","operation_id","disk_budget_bytes","entry_sha256"]), "KV profile fields");
    ensure!(v["schema"]=="omc-kv-service/2" && v["mode"]==mode && v["model_id"]=="omc-kv-qwen3-4b" && v["model_root"]==MODEL_ROOT,
        "Fixed KV model profile required");
    let op=string(v,"operation_id")?;
    ensure!(op.len()==32 && op.bytes().all(|c|c.is_ascii_hexdigit()&&!c.is_ascii_uppercase()), "KV operation identity");
    let prefix=format!("/var/lib/omc-kv-tier/{op}/{mode}");
    ensure!(v["unit"]==format!("omc-kv-{op}-{mode}.service") && v["socket"]==format!("{prefix}/run/server.sock") &&
        v["backend_socket"]==format!("{prefix}/run/backend.sock")&&v["proxy_unit"]==format!("omc-kv-{op}-{mode}-proxy.service")&&
        v["disk_path"]==format!("{prefix}/disk") && v["service_uid"]==format!("omc:service:kv:{op}:{mode}") && v["disk_budget_bytes"]==2u64<<30,
        "KV owner paths and budget");
    for k in ["container_id","unit_sha256","proxy_unit_sha256","plan_sha256","metadata_sha256","entry_sha256"] { ensure!(hex_sha(string(v,k)?), "KV profile digest {k}"); }
    Ok(())
}

pub fn metadata(row: &Value) -> Result<Value> {
    let mut config=json!({});
    for k in ["User","Entrypoint","Cmd","WorkingDir"] { config[k]=row["Config"][k].clone(); }
    let names=["HOME","XDG_CACHE_HOME","HF_HOME","HF_HUB_OFFLINE","TRANSFORMERS_OFFLINE","PYTHONDONTWRITEBYTECODE"];
    let mut env:Vec<String>=row["Config"]["Env"].as_array().context("Container environment missing")?.iter()
        .map(|v|v.as_str().context("Container environment type")).collect::<Result<Vec<_>>>()?.into_iter()
        .filter(|s|s.split_once('=').is_some_and(|(k,_)|names.contains(&k)||k.starts_with("LMCACHE_")))
        .map(str::to_string).collect(); env.sort(); config["Env"]=json!(env);
    let mut host=json!({});
    for k in ["Memory","MemorySwap","NanoCpus","PidsLimit","ShmSize","Tmpfs","Privileged","ReadonlyRootfs","NetworkMode",
              "CapAdd","CapDrop","SecurityOpt","RestartPolicy","DeviceRequests","LogConfig","PortBindings"] {host[k]=row["HostConfig"][k].clone();}
    let mut mounts:Vec<Value>=row["Mounts"].as_array().context("Container mounts missing")?.iter().filter(|r|r["Type"]=="bind")
        .map(|r|json!({"Source":r["Source"],"Destination":r["Destination"],"RW":r["RW"]})).collect();
    mounts.sort_by_key(|v|v["Destination"].as_str().unwrap_or("").to_string());
    Ok(json!({"Image":row["Image"],"Config":config,"HostConfig":host,"Mounts":mounts}))
}

pub fn verify_container(profile: &Value, row: &Value) -> Result<()> {
    validate_profile(profile,string(profile,"mode")?)?;
    ensure!(row["Id"]==profile["container_id"] && row["Image"]==IMAGE &&
        row["Config"]["Labels"]["omc.plan"]==profile["plan_sha256"] && row["Config"]["Labels"]["omc.operation"]==profile["operation_id"],
        "KV container identity changed");
    let h=&row["HostConfig"];
    ensure!(h["Memory"]==SERVICE_MEMORY && h["MemorySwap"]==SERVICE_MEMORY && h["NanoCpus"]==4_000_000_000u64 &&
        h["PidsLimit"]==256 && h["ReadonlyRootfs"]==true && h["NetworkMode"]=="none" && h["Privileged"]==false &&
        row["Config"]["User"]=="994:981", "KV container resource or principal drift");
    ensure!(digest(&metadata(row)?)?==profile["metadata_sha256"], "KV container metadata differs from owner pin");
    ensure!(row["Config"]["Entrypoint"]==json!(["/omc/endpoint"]) &&
        row["Config"]["Cmd"]==json!(server_command(string(profile,"mode")?)?), "KV fixed server command differs");
    let entry=format!("/usr/local/lib/omc/kv-entry/{}/omc-kv-entry",string(profile,"entry_sha256")?);
    ensure!(row["Mounts"].as_array().is_some_and(|a|a.iter().any(|v|v["Source"]==entry&&v["Destination"]=="/omc/endpoint"&&v["RW"]==false)),
        "KV native entry mount differs");
    Ok(())
}

pub fn server_command(mode:&str)->Result<Vec<String>>{
    ensure!(["baseline","disk"].contains(&mode),"KV server mode");
    let mut args=vec!["kv-server-entry","--","/usr/bin/timeout","--kill-after=15s","900","vllm","serve",MODEL_ROOT,
        "--served-model-name","omc-kv-qwen3-4b","--uds","/run/omc/backend.sock","--dtype","bfloat16",
        "--max-model-len","2048","--max-num-seqs","1","--max-num-batched-tokens","512","--enforce-eager",
        "--enable-prefix-caching","--kv-cache-memory-bytes","536870912","--gpu-memory-utilization","0.10"].into_iter().map(str::to_string).collect::<Vec<_>>();
    if mode=="disk"{args.extend(["--kv-transfer-config".into(),"{\"kv_connector\":\"LMCacheConnectorV1\",\"kv_role\":\"kv_both\"}".into()]);}
    Ok(args)
}
pub fn server_entry(args:&[String])->Result<Value>{
    use std::os::unix::process::CommandExt;
    ensure!(uid()==994 && unsafe{libc::getgid()}==981 && ["baseline","disk"].iter()
        .any(|m|server_command(m).is_ok_and(|v|v[2..]==*args)),"Fixed unprivileged KV server entry required");
    // The model socket is writable only to its owner and the dedicated query
    // group. No root chmod/chown operation follows a model-created path.
    unsafe{libc::alarm(0);libc::umask(0o007);}
    Err(Command::new(&args[0]).args(&args[1..]).exec().into())
}

pub trait ServiceBackend {
    fn available(&self)->Result<u64>{
        let v=super::capabilities::admission();
        ensure!(v["memory_psi_some_avg10"].as_f64().is_some_and(|n|n.is_finite()&&n<=1.0),"KV memory pressure admission");
        v["mem_available_bytes"].as_u64().context("Host memory unavailable")
    }
    fn inspect(&self, profile:&Value)->Result<Value>;
    fn show(&self, profile:&Value)->Result<BTreeMap<String,String>>;
    fn proxy(&self, profile:&Value)->Result<BTreeMap<String,String>>;
    fn action(&self, profile:&Value, action:&str)->Result<()>;
    fn ready(&self, profile:&Value)->Result<bool>;
    fn logs(&self, profile:&Value)->Result<String>;
    fn allocated(&self, profile:&Value)->Result<u64>;
    fn disk_available(&self,profile:&Value)->Result<u64>{
        use std::os::unix::fs::MetadataExt;
        let disk=Path::new(string(profile,"disk_path")?);let parent=disk.parent().context("KV filesystem parent")?;
        ensure!(disk.symlink_metadata()?.is_dir()&&disk.metadata()?.dev()==parent.metadata()?.dev(),"KV disk must share the pinned parent filesystem");
        let path=std::ffi::CString::new(parent.as_os_str().as_encoded_bytes())?;let mut v:libc::statvfs=unsafe{std::mem::zeroed()};
        ensure!(unsafe{libc::statvfs(path.as_ptr(),&mut v)}==0,"KV filesystem unavailable");
        (v.f_bavail as u64).checked_mul(v.f_frsize as u64).context("KV filesystem byte overflow")
    }
    fn kernel(&self,profile:&Value)->Result<Value>;
}
pub struct NativeService;
impl ServiceBackend for NativeService {
    fn inspect(&self,p:&Value)->Result<Value>{
        let entry=format!("/usr/local/lib/omc/kv-entry/{}/omc-kv-entry",string(p,"entry_sha256")?);
        ensure!(sha(&read(Path::new(&entry),0,2<<20)?)==p["entry_sha256"],"KV root entry artifact changed");
        let(code,out,_)=call(&["/usr/bin/sudo","-n","/usr/bin/docker","inspect",string(p,"container_id")?],5)?;
        ensure!(code==0,"KV container inspection failed");let v:Value=serde_json::from_str(&out)?;
        ensure!(v.as_array().is_some_and(|a|a.len()==1),"KV container inspection ambiguous");Ok(v[0].clone())
    }
    fn show(&self,p:&Value)->Result<BTreeMap<String,String>>{
        let unit=string(p,"unit")?;
        let raw=read(&Path::new("/etc/systemd/system").join(unit),0,65536)?;
        ensure!(sha(&raw)==p["unit_sha256"],"KV root unit changed");
        let(code,out,_)=call(&["/usr/bin/sudo","-n","/usr/bin/systemctl","show",unit],5)?;
        ensure!(code==0,"KV root unit unavailable");
        let v:BTreeMap<String,String>=out.lines().filter_map(|s|s.split_once('=').map(|(k,v)|(k.into(),v.into()))).collect();
        ensure!(property(&v,"FragmentPath")==format!("/etc/systemd/system/{unit}")&&property(&v,"DropInPaths").is_empty()&&
                property(&v,"LoadState")=="loaded"&&["15min","900s"].contains(&property(&v,"RuntimeMaxUSec"))&&
                property(&v,"Restart")=="no"&&property(&v,"MemoryMax")=="134217728"&&property(&v,"MemorySwapMax")=="0"&&
                property(&v,"TasksMax")=="32"&&property(&v,"KillMode")=="control-group","KV root unit limits or loaded source differ");
        Ok(v)
    }
    fn action(&self,p:&Value,action:&str)->Result<()>{
        ensure!(["start","stop"].contains(&action),"KV service action");
        let(code,_,_)=call(&["/usr/bin/sudo","-n","/usr/bin/systemctl",action,"--no-block",string(p,"unit")?],5)?;
        ensure!(code==0,"KV root unit action unacknowledged");
        if action=="stop"{
            let(code,_,_)=call(&["/usr/bin/sudo","-n","/usr/bin/systemctl","stop","--no-block",string(p,"proxy_unit")?],5)?;
            ensure!(code==0,"KV proxy stop unacknowledged");
        }Ok(())
    }
    fn proxy(&self,p:&Value)->Result<BTreeMap<String,String>>{
        let unit=string(p,"proxy_unit")?;let raw=read(&Path::new("/etc/systemd/system").join(unit),0,65536)?;
        ensure!(sha(&raw)==p["proxy_unit_sha256"],"KV proxy unit changed");
        let(code,out,_)=call(&["/usr/bin/sudo","-n","/usr/bin/systemctl","show",unit],5)?;
        ensure!(code==0,"KV proxy unit unavailable");
        let v:BTreeMap<String,String>=out.lines().filter_map(|s|s.split_once('=').map(|(k,v)|(k.into(),v.into()))).collect();
        ensure!(property(&v,"FragmentPath")==format!("/etc/systemd/system/{unit}")&&property(&v,"DropInPaths").is_empty()&&
                property(&v,"LoadState")=="loaded"&&["15min","900s"].contains(&property(&v,"RuntimeMaxUSec"))&&
                property(&v,"Restart")=="no"&&property(&v,"MemoryMax")=="67108864"&&property(&v,"MemorySwapMax")=="0"&&
                property(&v,"TasksMax")=="16"&&property(&v,"KillMode")=="control-group"&&property(&v,"User")=="omc-worker"&&
                property(&v,"Group")=="omc-worker"&&property(&v,"NoNewPrivileges")=="yes"&&
                ["250ms","250000us"].contains(&property(&v,"CPUQuotaPerSecUSec"))&&
                ["PrivateUsers","PrivateTmp","PrivateNetwork","ProtectHome","ProtectSystem"].iter().all(|k|property(&v,k)=="no"),
                "KV proxy bounds or host namespace changed");
        Ok(v)
    }
    fn ready(&self,p:&Value)->Result<bool>{Ok(http(p,"/health",None,2).is_ok())}
    fn logs(&self,p:&Value)->Result<String>{
        let(code,out,err)=call(&["/usr/bin/sudo","-n","/usr/bin/docker","logs","--tail","512",string(p,"container_id")?],5)?;
        ensure!(code==0,"KV logs unavailable");Ok(out+&err)
    }
    fn allocated(&self,p:&Value)->Result<u64>{
        let path=string(p,"disk_path")?;
        let(code,out,err)=call(&["/usr/bin/sudo","-n","/usr/bin/du","-s","-x","-B1","--",path],5)?;
        ensure!(code==0&&err.is_empty(),"KV storage count incomplete");
        let mut fields=out.trim_end().split('\t');let n=fields.next().context("KV storage bytes")?.parse()?;
        ensure!(fields.next()==Some(path)&&fields.next().is_none(),"KV storage count path");Ok(n)
    }
    fn kernel(&self,p:&Value)->Result<Value>{
        let row=self.inspect(p)?;verify_container(p,&row)?;
        let pid=row["State"]["Pid"].as_u64().filter(|n|*n>0).context("KV service PID unavailable")?;
        let raw=text(format!("/proc/{pid}/cgroup")).context("KV service cgroup unavailable")?;
        let path=raw.strip_prefix("0::").context("Unified KV cgroup required")?;
        ensure!(path.starts_with('/')&&path!="/"&&!path.contains("..")&&!path.contains("//")&&!path.contains('\n')&&
                path.contains(string(p,"container_id")?),"KV container cgroup identity");
        let mut value=json!({"cgroup":path});
        for name in ["memory.max","memory.swap.max","memory.current","memory.peak","memory.events","cpu.max","pids.max"] {
            value[name]=json!(text(cgroup(path,name)).with_context(||format!("KV kernel {name} unavailable"))?);
        }
        Ok(value)
    }
}

pub fn capabilities(p:&Policy)->Value{
    let operation=p.value["kv_services"]["baseline"]["operation_id"].as_str();
    operation.map(|op|capabilities_for(p,op)).unwrap_or_else(||json!({}))
}
pub fn capabilities_for(p:&Policy,operation:&str)->Value{
    let mut profiles=json!({});
    let registered=match registered_services(p,operation){Ok(v)=>v,Err(e)=>return json!({"error":format!("{e:#}")})};
    if let Some(services)=registered.as_object(){for(mode,profile)in services{
        let checked=(||->Result<Value>{let b=NativeService;let row=b.inspect(profile)?;verify_container(profile,&row)?;
            let unit=b.show(profile)?;let proxy=b.proxy(profile)?;let state=p.state()?;
            let fresh=row["State"]["Status"]=="created"&&row["State"]["Running"]==false&&
                ["inactive","failed"].contains(&property(&unit,"ActiveState"))&&property(&unit,"NeedDaemonReload")=="no"&&
                lifecycle::terminated(&proxy)&&property(&proxy,"NeedDaemonReload")=="no"&&
                !state.join(format!("kv-claim-{}.json",string(profile,"container_id")?)).exists();
            Ok(json!({"profile":profile,"ready_to_start":fresh,"disk_available_bytes":b.disk_available(profile)?}))})();
        profiles[mode]=match checked{Ok(v)=>v,Err(e)=>json!({"profile":profile,"ready_to_start":false,"error":e.to_string()})};
    }}profiles
}

fn http(p:&Value,path:&str,body:Option<&[u8]>,seconds:u64)->Result<String>{
    ensure!(["/health","/v1/models","/metrics"].contains(&path),"Fixed KV read API");
    let mut argv=vec!["/usr/bin/curl".into(),"--noproxy".into(),"*".into(),"--unix-socket".into(),string(p,"socket")?.into(),
        "--proto".into(),"=http".into(),"--max-time".into(),seconds.to_string(),"--max-filesize".into(),"1048576".into(),
        "--silent".into(),"--show-error".into(),"--fail".into()];
    if body.is_some(){argv.extend(["--header".into(),"Content-Type: application/json".into(),"--data-binary".into(),"@-".into()]);}
    argv.push(format!("http://localhost{path}"));let(code,out,err)=command(&argv,seconds+1,body)?;
    ensure!(code==0&&out.len()<=1<<20,"KV HTTP {path} unavailable: status {code}; {}",err.chars().take(320).collect::<String>());Ok(out)
}

fn verify_api(p:&Value)->Result<()> {
    let v:Value=serde_json::from_str(&http(p,"/v1/models",None,2)?)?;
    ensure!(v["data"].as_array().is_some_and(|a|a.iter().any(|r|r["id"]==p["model_id"]&&r["root"]==p["model_root"])),"KV served model differs");Ok(())
}
fn property<'a>(p:&'a BTreeMap<String,String>,key:&str)->&'a str{p.get(key).map(String::as_str).unwrap_or("")}
pub fn verify_ready(p:&Policy,profile:&Value,b:&dyn ServiceBackend)->Result<Value>{
    registered(p,profile)?;
    let row=b.inspect(profile)?;verify_container(profile,&row)?;let unit=b.show(profile)?;let proxy=b.proxy(profile)?;
    ensure!(row["State"]["Running"]==true&&row["State"]["Paused"]==false&&row["State"]["Restarting"]==false &&
        property(&unit,"ActiveState")=="active"&&!property(&unit,"InvocationID").is_empty()&&property(&unit,"NeedDaemonReload")=="no",
        "KV service not running with verified unit");
    ensure!(property(&proxy,"ActiveState")=="active"&&!property(&proxy,"InvocationID").is_empty()&&property(&proxy,"NeedDaemonReload")=="no","KV host proxy not active");
    ensure!(b.allocated(profile)?<=profile["disk_budget_bytes"].as_u64().unwrap(),"KV disk budget exceeded");
    let kernel=b.kernel(profile)?;
    ensure!(kernel["memory.max"]==SERVICE_MEMORY.to_string()&&kernel["memory.swap.max"]=="0"&&kernel["pids.max"]=="256"&&
            kernel["cpu.max"].as_str().is_some_and(|s|s.split_whitespace().collect::<Vec<_>>()==vec!["400000","100000"]),"KV kernel limits differ");
    ensure!(b.ready(profile)?,"KV service not ready");
    Ok(json!({"container_id":row["Id"],"container_started_at":row["State"]["StartedAt"],"unit_invocation_id":property(&unit,"InvocationID"),"proxy_invocation_id":property(&proxy,"InvocationID"),"boot_id":boot()?,"container_cgroup":kernel["cgroup"]}))
}

fn lease_path(p:&Policy,id:&str)->Result<PathBuf>{lifecycle::path(p,id,".kv.json")}
pub fn is_run(p:&Policy,id:&str)->Result<bool>{
    if lease_path(p,id)?.symlink_metadata().is_ok(){return Ok(true);}
    let file=lifecycle::path(p,id,".json")?;
    Ok(file.exists()&&kv_template(&load(&file)?["spec"]["template"]))
}
fn save(p:&Policy,id:&str,lease:&Value)->Result<()>{atomic(&lease_path(p,id)?,lease)}
fn view(lease:&Value,status:&str)->Value{
    json!({"schema":"metahumotonic-resource-run/2","run_id":lease["run_id"],"spec":lease["spec"],"status":status,"state":status,
        "execution_confirmed":false,"termination_confirmed":false,"kv_service":lease})
}
pub fn start(p:&Policy,id:&str,s:&Value,b:&dyn ServiceBackend)->Result<Value>{
    let s=spec::validate(p,s)?;ensure!(kv_template(&s["template"]),"KV template required");
    let _lock=lock(&p.state()?.join("kv-owner.lock"))?;let file=lease_path(p,id)?;
    if file.exists(){let old=load(&file)?;ensure!(old["spec_sha256"]==digest(&s)?,"KV run identity conflict");return Ok(if old["termination_confirmed"]==true{old["final"].clone()}else{view(&old,"STARTING")});}
    ensure!(p.value["enabled"]==true,"Owner revoked new KV work");
    let available=b.available()?;
    ensure!(available>=MIN_AVAILABLE,"KV service plus query and host margin unavailable");
    let service=&s["service"];let claim=p.state()?.join(format!("kv-claim-{}.json",string(service,"container_id")?));
    ensure!(b.disk_available(service)? >= 68u64<<30,"KV filesystem protected reserve unavailable");
    if claim.exists(){let prior=load(&claim)?;ensure!(prior["run_id"]==id&&prior["spec_sha256"]==digest(&s)?,"KV container already claimed by a different run");}
    // A separate immutable registration is not another service slot. Keep
    // every unresolved KV lease charged before admitting a new operation.
    let mut entries=0;
    for entry in std::fs::read_dir(p.state()?)?{
        let file=entry?.path();entries+=1;ensure!(entries<=4096,"KV state inspection bound");
        if file.file_name().and_then(|s|s.to_str()).is_some_and(|s|s.ends_with(".kv.json")){
            let prior=load(&file)?;ensure!(prior["schema"]=="omc-kv-lease/1"&&prior["termination_confirmed"]==true,"Another KV lease awaits reconciliation");
        }
    }
    let services=registered_services(p,string(service,"operation_id")?)?;
    for profile in services.as_object().context("KV profiles")?.values(){
        let row=b.inspect(profile)?;verify_container(profile,&row)?;
        let unit=b.show(profile)?;
        let proxy=b.proxy(profile)?;
        ensure!(row["State"]["Running"]==false&&row["State"]["Paused"]==false&&
                ["inactive","failed"].contains(&property(&unit,"ActiveState"))&&property(&unit,"NeedDaemonReload")=="no",
                "Another comparison service is live or unit configuration is stale");
        ensure!(lifecycle::terminated(&proxy)&&property(&proxy,"NeedDaemonReload")=="no","Comparison proxy is still live");
    }
    let row=b.inspect(service)?;ensure!(row["State"]["Status"]=="created","KV container is single-use; reconcile an existing run");
    atomic(&claim,&json!({"run_id":id,"spec_sha256":digest(&s)?}))?;
    let mut lease=json!({"schema":"omc-kv-lease/1","run_id":id,"spec":s,"spec_sha256":digest(&s)?,"service":service,
        "boot_id":boot()?,"created_epoch":epoch()?,"host_available_before_bytes":available,"owner_memory_bytes":OWNER_MEMORY,"status":"START_INTENT","termination_confirmed":false});
    save(p,id,&lease)?;p.unchanged()?;
    b.action(service,"start")?;
    lease["status"]=json!("STARTING");save(p,id,&lease)?;Ok(view(&lease,"STARTING"))
}

fn stopped(profile:&Value,b:&dyn ServiceBackend)->Result<bool>{
    let row=b.inspect(profile)?;verify_container(profile,&row)?;let unit=b.show(profile)?;
    Ok(row["State"]["Running"]==false&&row["State"]["Paused"]==false&&row["State"]["Restarting"]==false&&row["State"]["Pid"]==0 &&
       lifecycle::terminated(&unit)&&lifecycle::terminated(&b.proxy(profile)?))
}
fn same_incarnation(lease:&Value,profile:&Value,b:&dyn ServiceBackend)->Result<()> {
    let row=b.inspect(profile)?;verify_container(profile,&row)?;
    if let Some(runtime)=lease.get("runtime"){
        let unit=b.show(profile)?;
        let retired=property(&unit,"InvocationID").is_empty()&&["inactive","failed"].contains(&property(&unit,"ActiveState"))&&
            row["State"]["Running"]==false&&row["State"]["Pid"]==0;
        ensure!(row["State"]["StartedAt"]==runtime["container_started_at"]&&
                (property(&unit,"InvocationID")==runtime["unit_invocation_id"].as_str().unwrap_or("")||retired),"KV service incarnation changed");
        let proxy=b.proxy(profile)?;
        ensure!(property(&proxy,"InvocationID")==runtime["proxy_invocation_id"].as_str().unwrap_or("")||
                property(&proxy,"InvocationID").is_empty()&&lifecycle::terminated(&proxy),"KV proxy incarnation changed");
    }
    Ok(())
}
pub fn status(p:&Policy,id:&str,b:&dyn ServiceBackend,cancel:bool)->Result<Value>{
    status_with_worker(p,id,b,cancel,&lifecycle::Systemd)
}
fn status_with_worker(p:&Policy,id:&str,b:&dyn ServiceBackend,cancel:bool,w:&dyn lifecycle::Backend)->Result<Value>{
    let _lock=lock(&p.state()?.join("kv-owner.lock"))?;let mut lease=load(&lease_path(p,id)?)?;
    ensure!(lease["schema"]=="omc-kv-lease/1"&&lease["run_id"]==id,"KV lease identity changed");
    ensure!(digest(&lease["spec"])?==lease["spec_sha256"]&&lease["spec"]["service"]==lease["service"],"KV lease spec identity changed");
    if lease["termination_confirmed"]==true{return Ok(lease["final"].clone());}
    ensure!(lease["boot_id"]==boot()?,"KV lease boot changed; explicit restart reconciliation required");
    let service=lease["service"].clone();validate_profile(&service,string(&service,"mode")?)?;
    registered(p,&service)?;
    same_incarnation(&lease,&service,b)?;
    let worker_path=lifecycle::path(p,id,".json")?;
    if cancel||p.value["enabled"]!=true{lease["cancel_requested"]=json!(true);save(p,id,&lease)?;}
    if !worker_path.exists() && lease["cancel_requested"]!=true {
        let row=b.inspect(&service)?;
        if row["State"]["Running"]==true&&b.ready(&service)? {
            lease["runtime"]=verify_ready(p,&service,b)?;lease["status"]=json!("WORKER_START_INTENT");save(p,id,&lease)?;
            // Creation of the ordinary worker record fences a lost launch ACK.
            let result=lifecycle::start(p,id,&lease["spec"],w)?;
            let mut result=result;result["termination_confirmed"]=json!(false);return Ok(result);
        }
        if row["State"]["Status"]=="created" && epoch()?-lease["created_epoch"].as_f64().unwrap_or(0.0)<120.0 {
            return Ok(view(&lease,"STARTING"));
        }
        if row["State"]["Running"]==true && epoch()?-lease["created_epoch"].as_f64().unwrap_or(0.0)<180.0 {
            return Ok(view(&lease,"STARTING"));
        }
        lease["failure"]=json!("KV service did not become ready");lease["cancel_requested"]=json!(true);save(p,id,&lease)?;
    }
    let mut inner=if worker_path.exists(){
        if lease["cancel_requested"]==true{lifecycle::cancel(p,id,w)?;} 
        lifecycle::status(p,id,w)?
    }else{view(&lease,"CANCELLED")};
    let worker_done=!worker_path.exists()||inner["termination_confirmed"]==true;
    if worker_done {
        if inner["status"]=="SUCCEEDED"&&lease["cancel_requested"]!=true&&lease.get("post_verified").is_none(){
            let runtime=verify_ready(p,&service,b)?;ensure!(lease["runtime"]==runtime,"KV runtime changed during probe");
            let logs=b.logs(&service)?;
            let reads:Vec<&str>=logs.lines().filter(|s|s.contains("Disk read size:")).collect();
            let writes:Vec<&str>=logs.lines().filter(|s|s.contains("Disk write size:")).collect();
            lease["post_verified"]=json!({"runtime":runtime,"disk_read_log_lines":reads,"disk_write_log_lines":writes,
                "disk_allocated_bytes":b.allocated(&service)?,"kernel":b.kernel(&service)?,"host_available_before_bytes":lease["host_available_before_bytes"],
                "host_memory_after_probe":super::capabilities::admission(),"scope":"Disk backend reads, not proof of physical-device IO; container cgroup and host UMA observations have distinct scopes"});save(p,id,&lease)?;
            if service["mode"]=="disk" && (reads.is_empty()||writes.is_empty()) {
                lease["failure"]=json!("External KV disk read/write evidence missing");
                lease["cancel_requested"]=json!(true);save(p,id,&lease)?;
            }
        }
        if !stopped(&service,b)? {b.action(&service,"stop")?;lease["status"]=json!("STOPPING");save(p,id,&lease)?;
            inner["status"]=json!("UNKNOWN");inner["termination_confirmed"]=json!(false);inner["kv_service"]=lease;return Ok(inner);}
        let success=inner["status"]=="SUCCEEDED"&&lease["cancel_requested"]!=true&&lease.get("post_verified").is_some();
        let state=if success{"SUCCEEDED"}else if cancel||lease["cancel_requested"]==true&&lease.get("failure").is_none(){"CANCELLED"}else{"FAILED"};
        inner["status"]=json!(state);inner["state"]=json!(state);inner["termination_confirmed"]=json!(true);inner["spec"]=lease["spec"].clone();
        if success {inner["receipt"]["workload"]["service_evidence"]=lease["post_verified"].clone();inner["receipt"]["workload"]["verified"]=json!(true);}
        inner["service_termination"]=json!({"confirmed":true,"container_id":service["container_id"],"proxy_unit":service["proxy_unit"],"proxy_confirmed":true,"runtime":lease["runtime"]});
        lease["status"]=json!(state);lease["termination_confirmed"]=json!(true);lease["final"]=inner.clone();save(p,id,&lease)?;return Ok(inner);
    }
    inner["termination_confirmed"]=json!(false);Ok(inner)
}

fn selected_metrics(raw:&str)->Vec<String>{
    let names=["lmcache:num_hit_tokens_total","lmcache:num_retrieve_requests_total","lmcache:local_storage_usage",
               "lmcache:retrieve_hit_rate","vllm:prefix_cache_hits_total","vllm:prefix_cache_queries_total","vllm:kv_cache_usage_perc",
               "vllm:external_prefix_cache_hits_total","vllm:external_prefix_cache_queries_total"];
    raw.lines().filter(|s|names.iter().any(|n|s.strip_prefix(n).is_some_and(|r|r.starts_with('{')||r.starts_with(' '))))
        .take(32).map(str::to_string).collect()
}
fn prompt(case:usize)->String{
    let answer=["31415","27182","16180","14142"][case];
    format!("Case {case}. The secret integer in this document is {answer}.\n{}\nReturn only the five digits of the secret integer from the beginning. Do not explain.","data ".repeat(1536))
}
fn stream_request(profile:&Value,case:usize)->Result<Value>{
    let mut row=stream_completion(profile,&prompt(case),8)?;
    ensure!(row["response"]==["31415","27182","16180","14142"][case],"KV context-specific answer differs");
    ensure!(row["prompt_tokens"].as_u64().is_some_and(|n|(1500..=1900).contains(&n)),"KV fixture token bound");
    row["case"]=json!(case);row["answer"]=row["response"].clone();Ok(row)
}
pub(super) fn stream_completion(profile:&Value,input:&str,max_tokens:u64)->Result<Value>{
    ensure!([8,super::kv_documents::MAX_TOKENS].contains(&max_tokens),"Closed completion budget required");
    let body=canonical(&json!({"model":profile["model_id"],"messages":[{"role":"user","content":input}],
        "max_tokens":max_tokens,"temperature":0,"seed":7,"stream":true,"stream_options":{"include_usage":true},
        "chat_template_kwargs":{"enable_thinking":false}}),false)?;
    let start=Instant::now();
    let mut child=Command::new("/usr/bin/timeout").args(["--kill-after=1","20","/usr/bin/curl","--noproxy","*","--unix-socket",string(profile,"socket")?,
        "--proto","=http","--max-time","18","--silent","--show-error","--fail","--no-buffer","--header","Content-Type: application/json",
        "--data-binary","@-","http://localhost/v1/chat/completions"]).env_clear().env("PATH","/usr/bin:/bin")
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped()).spawn()?;
    child.stdin.take().context("KV request stdin")?.write_all(&body)?;
    let err=child.stderr.take().unwrap();let stderr=std::thread::spawn(move||{let mut bytes=Vec::new();err.take(65537).read_to_end(&mut bytes).map(|_|bytes)});
    let mut reader=BufReader::new(child.stdout.take().unwrap()).take(1_048_577);
    let mut output=String::new();let mut first=None;let mut usage=Value::Null;let mut done=false;let mut consumed=0;
    let parsed=(||->Result<()>{loop{
        let mut line=Vec::new();if reader.read_until(b'\n',&mut line)?==0{break;}consumed+=line.len();ensure!(consumed<=1<<20,"KV SSE response bound");
        let line=std::str::from_utf8(&line)?.trim();if let Some(data)=line.strip_prefix("data: "){
            if data=="[DONE]"{done=true;continue;}let v:Value=serde_json::from_str(data)?;
            if let Some(content)=v["choices"][0]["delta"]["content"].as_str(){if !content.is_empty(){first.get_or_insert(start.elapsed().as_secs_f64()*1000.0);output.push_str(content);}}
            if v["usage"].is_object(){usage=v["usage"].clone();}
        }
    }Ok(())})();
    if parsed.is_err(){let _=child.kill();}let status=child.wait()?;let errors=stderr.join().map_err(|_|anyhow::anyhow!("KV stderr reader"))??;
    parsed?;ensure!(status.success()&&errors.len()<=65536&&done,"KV stream failed or incomplete");
    let tokens=usage["prompt_tokens"].as_u64().context("KV prompt token accounting missing")?;
    ensure!((1..=1900).contains(&tokens)&&usage["completion_tokens"].as_u64().is_some_and(|n|n>0&&n<=max_tokens),"KV token bound");
    Ok(json!({"prompt_sha256":sha(input.as_bytes()),"response_sha256":sha(output.trim().as_bytes()),"response":output.trim(),
        "prompt_tokens":tokens,"completion_tokens":usage["completion_tokens"],"ttft_ms":first.context("No generated content")?,
        "duration_ms":start.elapsed().as_secs_f64()*1000.0}))
}
pub fn run_probe(p:&Policy,s:&Value)->Result<Value>{
    let profile=&s["service"];
    // Preserve the actual OS error at the sandbox boundary instead of turning
    // a socket permission/namespace failure into a generic HTTP failure.
    let socket=string(profile,"socket")?;
    let connection=std::os::unix::net::UnixStream::connect(socket)
        .with_context(||format!("KV socket connection failed for uid {} gid {}",uid(),unsafe{libc::getgid()}))?;
    drop(connection);
    verify_api(profile)?;let mut rounds=Vec::new();
    let before=selected_metrics(&http(profile,"/metrics",None,2)?);
    if s["template"]==KV_DOCUMENT{
        let input=super::kv_documents::input(string(&s["input"],"input_inline")?.as_bytes())?;
        for question in 0..2{for (case,doc) in input["documents"].as_array().unwrap().iter().enumerate(){
            p.unchanged()?;rounds.push(super::kv_documents::request(profile,doc,case,question)?);
        }}
        verify_api(profile)?;let after=selected_metrics(&http(profile,"/metrics",None,2)?);
        let evidence=super::kv_documents::evidence(&rounds);
        return Ok(json!({"schema":"omc-kv-document-result/2","mode":profile["mode"],"service_uid":profile["service_uid"],
            "requests":rounds,"metrics_before":before,"metrics_after":after,"working_set_kv_bytes_estimate":evidence["working_set_kv_bytes_estimate"],
            "gpu_kv_pool_bytes":512u64<<20,"review_evidence":evidence,"verified":false,
            "scope":"Pinned excerpts and verbatim quote linkage; generated review is SECONDARY_AI, semantic truth NOT_EVALUATED"}));
    }
    for cycle in 0..2 {for case in 0..4 {p.unchanged()?;let mut row=stream_request(profile,case)?;row["cycle"]=json!(cycle);rounds.push(row);}}
    verify_api(profile)?;let after=selected_metrics(&http(profile,"/metrics",None,2)?);
    let tokens:u64=rounds.iter().take(4).map(|r|r["prompt_tokens"].as_u64().unwrap()).sum();
    ensure!(tokens*147456>512u64<<20,"Fixture working set does not exceed GPU KV pool");
    Ok(json!({"schema":"omc-kv-cache-result/1","mode":profile["mode"],"service_uid":profile["service_uid"],"fixture":"four-prefix-cycle/v1",
        "requests":rounds,"metrics_before":before,"metrics_after":after,"working_set_kv_bytes_estimate":tokens*147456,
        "layout_basis":"Pinned Qwen3-4B BF16: 36 layers, 8 KV heads, head dim 128, key+value",
        "gpu_kv_pool_bytes":512u64<<20,"verified":false,
        "timing_scope":"Local Unix-socket request to first content; includes server queue; no exclusive GPU claim"}))
}

#[cfg(test)] mod tests {
    use super::*;
    use std::{cell::{Cell,RefCell},fs,os::unix::fs::PermissionsExt};
    struct Fixture{root:PathBuf,p:Policy,s:Value,b:Fake}
    struct Fake{rows:RefCell<BTreeMap<String,Value>>,units:RefCell<BTreeMap<String,BTreeMap<String,String>>>,
        starts:Cell<u32>,stops:Cell<u32>,lose_ack:Cell<bool>,ready:Cell<bool>,available:Cell<u64>,allocated:Cell<u64>,logs:RefCell<String>,proxy_live:Cell<bool>}
    impl Fake{
        fn finish_stop(&self,mode:&str){
            let mut rows=self.rows.borrow_mut();rows.get_mut(mode).unwrap()["State"]=json!({"Running":false,"Paused":false,"Restarting":false,"Pid":0,"StartedAt":"started","Status":"exited"});
            let mut units=self.units.borrow_mut();let u=units.get_mut(mode).unwrap();u.insert("ActiveState".into(),"inactive".into());u.insert("InvocationID".into(),"".into());
        }
    }
    impl ServiceBackend for Fake{
        fn available(&self)->Result<u64>{Ok(self.available.get())}
        fn inspect(&self,p:&Value)->Result<Value>{Ok(self.rows.borrow()[string(p,"mode")?].clone())}
        fn show(&self,p:&Value)->Result<BTreeMap<String,String>>{Ok(self.units.borrow()[string(p,"mode")?].clone())}
        fn proxy(&self,p:&Value)->Result<BTreeMap<String,String>>{let mut v=self.show(p)?;if self.proxy_live.get(){v.insert("ActiveState".into(),"active".into());}let running=property(&v,"ActiveState")=="active";v.insert("InvocationID".into(),if running{"proxy-invocation"}else{""}.into());Ok(v)}
        fn action(&self,p:&Value,action:&str)->Result<()>{
            if action=="start"{self.starts.set(self.starts.get()+1);let mode=string(p,"mode")?;
                self.rows.borrow_mut().get_mut(mode).unwrap()["State"]=json!({"Running":true,"Paused":false,"Restarting":false,"Pid":42,"StartedAt":"started","Status":"running"});
                let mut units=self.units.borrow_mut();let u=units.get_mut(mode).unwrap();u.insert("ActiveState".into(),"active".into());u.insert("InvocationID".into(),"invocation".into());
                ensure!(!self.lose_ack.get(),"Lost start ACK");
            }else{self.stops.set(self.stops.get()+1);}Ok(())
        }
        fn ready(&self,_:&Value)->Result<bool>{Ok(self.ready.get())}
        fn logs(&self,_:&Value)->Result<String>{Ok(self.logs.borrow().clone())}
        fn allocated(&self,_:&Value)->Result<u64>{Ok(self.allocated.get())}
        fn disk_available(&self,_:&Value)->Result<u64>{Ok(80u64<<30)}
        fn kernel(&self,_:&Value)->Result<Value>{Ok(json!({"cgroup":"/system.slice/docker-test.scope","memory.max":SERVICE_MEMORY.to_string(),"memory.swap.max":"0","pids.max":"256","cpu.max":"400000 100000"}))}
    }
    struct NoWorker;
    impl lifecycle::Backend for NoWorker{
        fn show(&self,_:&str)->Result<(i32,lifecycle::Properties)>{anyhow::bail!("Unexpected worker lookup")}
        fn launch(&self,_:&[String])->Result<i32>{anyhow::bail!("Unexpected worker launch")}
        fn kill(&self,_:&str)->Result<i32>{anyhow::bail!("Unexpected worker kill")}
    }
    impl Fixture{
        fn new(mode:&str)->Self{
            let root=std::env::temp_dir().join(format!("omc-kv-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
            fs::create_dir(&root).unwrap();fs::set_permissions(&root,fs::Permissions::from_mode(0o700)).unwrap();
            let cfg=root.join("policy");let state=root.join("state");fs::create_dir(&cfg).unwrap();fs::create_dir(&state).unwrap();
            fs::set_permissions(&cfg,fs::Permissions::from_mode(0o700)).unwrap();fs::set_permissions(&state,fs::Permissions::from_mode(0o700)).unwrap();
            let op="a".repeat(32);let code=code_sha().unwrap();let mut profiles=json!({});let mut rows=BTreeMap::new();let mut units=BTreeMap::new();
            for (i,m) in ["baseline","disk"].iter().enumerate(){
                let cid=if i==0{"b".repeat(64)}else{"c".repeat(64)};let prefix=format!("/var/lib/omc-kv-tier/{op}/{m}");
                let row=json!({"Id":cid,"Image":IMAGE,"Config":{"User":"994:981","Entrypoint":["/omc/endpoint"],"Cmd":server_command(m).unwrap(),"WorkingDir":"/tmp","Env":[],"Labels":{"omc.plan":"d".repeat(64),"omc.operation":op}},
                    "HostConfig":{"Memory":SERVICE_MEMORY,"MemorySwap":SERVICE_MEMORY,"NanoCpus":4_000_000_000u64,"PidsLimit":256,"ReadonlyRootfs":true,"NetworkMode":"none","Privileged":false},
                    "Mounts":[{"Type":"bind","Source":format!("/usr/local/lib/omc/kv-entry/{code}/omc-kv-entry"),"Destination":"/omc/endpoint","RW":false}],
                    "State":{"Running":false,"Paused":false,"Restarting":false,"Pid":0,"StartedAt":"","Status":"created"}});
                profiles[*m]=json!({"schema":"omc-kv-service/2","mode":m,"service_uid":format!("omc:service:kv:{op}:{m}"),"container_id":cid,"unit":format!("omc-kv-{op}-{m}.service"),
                    "proxy_unit":format!("omc-kv-{op}-{m}-proxy.service"),"proxy_unit_sha256":"f".repeat(64),"backend_socket":format!("{prefix}/run/backend.sock"),
                    "unit_sha256":"e".repeat(64),"socket":format!("{prefix}/run/server.sock"),"disk_path":format!("{prefix}/disk"),"model_id":"omc-kv-qwen3-4b","model_root":MODEL_ROOT,
                    "plan_sha256":"d".repeat(64),"metadata_sha256":digest(&metadata(&row).unwrap()).unwrap(),"operation_id":op,"disk_budget_bytes":2u64<<30,"entry_sha256":code});
                rows.insert(m.to_string(),row);
                units.insert(m.to_string(),[("ActiveState","inactive"),("InvocationID",""),("NeedDaemonReload","no")].iter().map(|(k,v)|(k.to_string(),v.to_string())).collect());
            }
            let value=json!({"schema":"omc-resource-owner-policy/2","revision":2,"enabled":true,"host_uid":"host:dgx","runtime_uid":uid(),"state_directory":state,
                "artifact_sha256":code,"templates":[KV],"gpu_uuid":"GPU-test","service":null,"kv_services":profiles});
            atomic(&cfg.join("policy.json"),&value).unwrap();let mut public=hex::decode("302a300506032b6570032100").unwrap();public.extend([0u8;32]);fs::write(cfg.join("dw.pub.der"),public).unwrap();
            let p=Policy::load(&cfg,uid()).unwrap();let inline=serde_json::to_string(&json!({"schema":"omc-kv-cache-input/1","fixture":"four-prefix-cycle/v1","mode":mode})).unwrap();
            let s=json!({"template":KV,"code_sha256":code,"limits":limits_for(KV),"service":profiles[mode],"input":{"path":"/dw/kv.json","sha256":sha(inline.as_bytes()),"size_bytes":inline.len(),"input_inline":inline}});
            Self{root,p,s,b:Fake{rows:RefCell::new(rows),units:RefCell::new(units),starts:Cell::new(0),stops:Cell::new(0),lose_ack:Cell::new(false),ready:Cell::new(false),available:Cell::new(MIN_AVAILABLE),allocated:Cell::new(0),logs:RefCell::new(String::new()),proxy_live:Cell::new(false)}}
        }
        fn completed_worker(&self,id:&str){
            self.b.ready.set(true);let mut lease=load(&lease_path(&self.p,id).unwrap()).unwrap();
            lease["runtime"]=verify_ready(&self.p,&self.s["service"],&self.b).unwrap();save(&self.p,id,&lease).unwrap();
            atomic(&lifecycle::path(&self.p,id,".json").unwrap(),&json!({"schema":"metahumotonic-resource-run/2","run_id":id,"unit":lifecycle::unit(id),"status":"SUCCEEDED","termination_confirmed":true,"receipt":{"workload":{"verified":false}}})).unwrap();
        }
    }
    impl Drop for Fixture{fn drop(&mut self){fs::remove_dir_all(&self.root).unwrap();}}
    #[test] fn fixture_cases_are_distinct_and_public(){let a=prompt(0);let b=prompt(1);assert_ne!(sha(a.as_bytes()),sha(b.as_bytes()));assert!(a.len()<16384);assert!(a.contains("31415"));assert!(b.contains("27182"));}
    #[test] fn metrics_do_not_turn_absence_or_creation_time_into_hits(){assert!(selected_metrics("lmcache:num_hit_tokens_created 1000\nother 0").is_empty());assert_eq!(selected_metrics("lmcache:num_hit_tokens_total{rank=\"0\"} 123\n").len(),1);}
    #[test]fn vllm_connector_metrics_are_distinct_from_gpu_prefix_hits(){let v=selected_metrics("vllm:external_prefix_cache_hits_total{engine=\"0\"} 6144\nvllm:prefix_cache_hits_total{engine=\"0\"} 0\nvllm:external_prefix_cache_hits_created 999");assert_eq!(v.len(),2);assert!(v[0].contains("6144"));}
    #[test]fn repeated_start_keeps_one_service_and_rejects_other_run(){let f=Fixture::new("baseline");start(&f.p,"same",&f.s,&f.b).unwrap();start(&f.p,"same",&f.s,&f.b).unwrap();assert_eq!(f.b.starts.get(),1);assert!(start(&f.p,"different",&f.s,&f.b).is_err());assert_eq!(f.b.starts.get(),1);}
    #[test]fn lost_start_ack_retains_lease_until_confirmed_service_stop(){let f=Fixture::new("baseline");f.b.lose_ack.set(true);assert!(start(&f.p,"lost",&f.s,&f.b).is_err());assert_eq!(status_with_worker(&f.p,"lost",&f.b,false,&NoWorker).unwrap()["status"],"STARTING");let r=status_with_worker(&f.p,"lost",&f.b,true,&NoWorker).unwrap();assert_eq!(r["termination_confirmed"],false);f.b.finish_stop("baseline");let r=status_with_worker(&f.p,"lost",&f.b,true,&NoWorker).unwrap();assert_eq!(r["status"],"CANCELLED");assert_eq!(r["termination_confirmed"],true);assert_eq!(f.b.starts.get(),1);}
    #[test]fn model_identity_drift_never_stops_a_replacement(){let f=Fixture::new("baseline");start(&f.p,"drift",&f.s,&f.b).unwrap();f.b.rows.borrow_mut().get_mut("baseline").unwrap()["Image"]=json!("other");assert!(status_with_worker(&f.p,"drift",&f.b,true,&NoWorker).is_err());assert_eq!(f.b.stops.get(),0);}
    #[test]fn completed_probe_retains_reservation_until_model_termination(){let f=Fixture::new("baseline");start(&f.p,"success",&f.s,&f.b).unwrap();f.completed_worker("success");let r=status_with_worker(&f.p,"success",&f.b,false,&NoWorker).unwrap();assert_eq!(r["status"],"UNKNOWN");assert_eq!(r["termination_confirmed"],false);f.b.finish_stop("baseline");let r=status_with_worker(&f.p,"success",&f.b,false,&NoWorker).unwrap();assert_eq!(r["status"],"SUCCEEDED");assert_eq!(r["receipt"]["workload"]["verified"],true);assert_eq!(start(&f.p,"success",&f.s,&f.b).unwrap(),r);assert_eq!(f.b.starts.get(),1);}
    #[test]fn disk_mode_without_external_reads_fails_after_safe_stop(){let f=Fixture::new("disk");start(&f.p,"no-read",&f.s,&f.b).unwrap();f.completed_worker("no-read");status_with_worker(&f.p,"no-read",&f.b,false,&NoWorker).unwrap();f.b.finish_stop("disk");let r=status_with_worker(&f.p,"no-read",&f.b,false,&NoWorker).unwrap();assert_eq!(r["status"],"FAILED");assert_eq!(r["termination_confirmed"],true);}
    #[test]fn changed_incarnation_preserves_unknown_reservation(){let f=Fixture::new("baseline");start(&f.p,"incarnation",&f.s,&f.b).unwrap();f.completed_worker("incarnation");f.b.units.borrow_mut().get_mut("baseline").unwrap().insert("InvocationID".into(),"different".into());assert!(status_with_worker(&f.p,"incarnation",&f.b,true,&NoWorker).is_err());assert_eq!(f.b.stops.get(),0);}
    #[test]fn shared_uma_reserve_covers_service_query_and_margin(){let f=Fixture::new("baseline");f.b.available.set(MIN_AVAILABLE-1);assert!(start(&f.p,"memory",&f.s,&f.b).is_err());assert_eq!(f.b.starts.get(),0);assert!(!lease_path(&f.p,"memory").unwrap().exists());}
    #[test]fn disk_budget_failure_prevents_probe(){let f=Fixture::new("disk");start(&f.p,"disk-limit",&f.s,&f.b).unwrap();f.b.ready.set(true);f.b.allocated.set((2u64<<30)+1);assert!(verify_ready(&f.p,&f.s["service"],&f.b).is_err());}
    #[test]fn model_stop_does_not_release_a_live_proxy(){let f=Fixture::new("baseline");start(&f.p,"proxy-live",&f.s,&f.b).unwrap();f.completed_worker("proxy-live");status_with_worker(&f.p,"proxy-live",&f.b,false,&NoWorker).unwrap();f.b.finish_stop("baseline");f.b.proxy_live.set(true);let r=status_with_worker(&f.p,"proxy-live",&f.b,false,&NoWorker).unwrap();assert_eq!(r["termination_confirmed"],false);f.b.proxy_live.set(false);let r=status_with_worker(&f.p,"proxy-live",&f.b,false,&NoWorker).unwrap();assert_eq!(r["status"],"SUCCEEDED");assert_eq!(r["service_termination"]["proxy_confirmed"],true);}
    #[test]fn operation_registry_does_not_change_shared_policy_and_rejects_substitution(){
        let mut f=Fixture::new("baseline");let profiles=f.p.value["kv_services"].clone();
        let dir=f.p.directory.join("kv-services");fs::create_dir(&dir).unwrap();fs::set_permissions(&dir,fs::Permissions::from_mode(0o700)).unwrap();
        f.p.value["schema"]=json!("omc-resource-owner-policy/3");f.p.value.as_object_mut().unwrap().remove("kv_services");f.p.value["kv_registry"]=json!("kv-services");
        atomic(&f.p.directory.join("policy.json"),&f.p.value).unwrap();f.p=Policy::load(&f.p.directory,uid()).unwrap();
        let policy=f.p.raw_sha.clone();let op=string(&profiles["baseline"],"operation_id").unwrap();
        let file=dir.join(format!("{op}.json"));let mut entry=json!({"schema":"omc-kv-registration/1","operation_id":op,"artifact_sha256":f.p.value["artifact_sha256"],"services":profiles});
        atomic(&file,&entry).unwrap();registered(&f.p,&f.s["service"]).unwrap();assert_eq!(Policy::load(&f.p.directory,uid()).unwrap().raw_sha,policy);
        entry["services"]["baseline"]["container_id"]=json!("0".repeat(64));atomic(&file,&entry).unwrap();assert!(registered(&f.p,&f.s["service"]).is_err());
        entry["artifact_sha256"]=json!("0".repeat(64));atomic(&file,&entry).unwrap();assert!(registered_services(&f.p,op).is_err());
        assert!(registered_services(&f.p,"../escape").is_err());
    }
    #[test]fn another_unresolved_kv_lease_blocks_a_new_operation(){let f=Fixture::new("baseline");atomic(&lease_path(&f.p,"other").unwrap(),&json!({"schema":"omc-kv-lease/1","termination_confirmed":false})).unwrap();assert!(start(&f.p,"new",&f.s,&f.b).is_err());assert_eq!(f.b.starts.get(),0);}
}
