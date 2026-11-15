//! Durable intent -> systemd identity/limits -> gate -> receipt -> termination.
use super::{common::*,policy::Policy,capabilities,spec};
use anyhow::{ensure,Context,Result};
use serde_json::{json,Value};
use std::{collections::BTreeMap,path::PathBuf};

pub type Properties=BTreeMap<String,String>;
const PROPS:&[&str]=&["Description","LoadState","ActiveState","SubState","ControlGroup","InvocationID","ExecMainCode","ExecMainStatus","Result","MemoryMax","MemoryHigh","MemorySwapMax","CPUQuotaPerSecUSec","TasksMax","RuntimeMaxUSec","KillMode"];
pub trait Backend {
    fn show(&self,unit:&str)->Result<(i32,Properties)>;
    fn launch(&self,args:&[String])->Result<i32>;
    fn kill(&self,unit:&str)->Result<i32>;
    fn boot(&self)->Result<String>{boot()}
    fn capabilities(&self,p:&Policy)->Result<Value>{capabilities::capabilities(p)}
    fn verify_service(&self,p:&Policy,s:&Value)->Result<()>{
        if kv_template(&s["template"]){super::kv::verify_ready(p,&s["service"],&super::kv::NativeService).map(|_|())}
        else{super::proposal::verify_service(p,&s["service"])}
    }
}
pub struct Systemd;
impl Backend for Systemd {
    fn show(&self,unit:&str)->Result<(i32,Properties)>{capabilities::systemctl(PROPS,Some(unit))}
    fn launch(&self,args:&[String])->Result<i32>{Ok(command(args,10,None)?.0)}
    fn kill(&self,unit:&str)->Result<i32>{Ok(call(&["/usr/bin/systemctl","--user","kill","--kill-whom=all","--signal=SIGTERM",unit],8)?.0)}
}
pub fn unit(id:&str)->String{format!("resource-runner-{}.service",&sha(id.as_bytes())[..24])}
pub fn path(p:&Policy,id:&str,suffix:&str)->Result<PathBuf>{ensure!(run_id(id),"Invalid run ID");Ok(p.state()?.join(format!("{id}{suffix}")))}
fn save(p:&Policy,id:&str,r:&Value)->Result<()>{atomic(&path(p,id,".json")?,r)}
fn record(p:&Policy,id:&str)->Result<Option<Value>>{
    let file=path(p,id,".json")?;if file.symlink_metadata().is_err(){return Ok(None);}
    let r=load(&file)?;ensure!(r["schema"]=="metahumotonic-resource-run/2"&&r["run_id"]==id&&r["unit"]==unit(id),"Run record identity mismatch");Ok(Some(r))
}
fn optional(p:&Policy,id:&str,suffix:&str)->Option<Value>{load(&path(p,id,suffix).ok()?).ok()}
fn value<'a>(v:&'a Properties,k:&str)->&'a str{v.get(k).map(String::as_str).unwrap_or("")}
pub fn limits_match(v:&Properties)->bool{
    limits_match_for(v,DELL)
}
pub fn limits_match_for(v:&Properties,template:&str)->bool{
    let expected=limits_for(template);
    [("MemorySwapMax","0"),("TasksMax","16"),("KillMode","control-group")]
        .iter().all(|(k,w)|value(v,k)==*w)&&(if [KV,KV_DOCUMENT].contains(&template){["1min 30s","90s","90000000us"].contains(&value(v,"RuntimeMaxUSec"))}else{["30s","30000000us"].contains(&value(v,"RuntimeMaxUSec"))})
        &&value(v,"MemoryMax")==expected["memory_max_bytes"].to_string()&&value(v,"MemoryHigh")==expected["memory_high_bytes"].to_string()
        &&["1s","1000ms","1000000us"].contains(&value(v,"CPUQuotaPerSecUSec"))
}
pub fn terminated(v:&Properties)->bool{
    let inactive=["inactive","failed"].contains(&value(v,"ActiveState"))||value(v,"SubState")=="exited";
    let group=value(v,"ControlGroup");
    inactive&&(group.is_empty()||text(cgroup(group,"cgroup.events")).is_some_and(|s|s.lines().any(|l|l=="populated 0")))
}
fn update(r:&mut Value,status:&str)->Result<()>{r["status"]=json!(status);r["state"]=json!(status);r["updated_at"]=json!(timestamp()?);Ok(())}
fn unknown(p:&Policy,id:&str,r:&mut Value,why:&str,props:Option<&Properties>)->Result<Value>{
    update(r,"UNKNOWN")?;r["error"]=json!(why);if let Some(v)=props{r["readback"]=json!(v);}
    save(p,id,r)?;Ok(r.clone())
}
pub fn valid_result(r:&Value,v:&Value)->bool{
    v.is_object()&&v["run_id"]==r["run_id"]&&v["boot_id"]==r["boot_id"]&&v["invocation_id"]==r["invocation_id"]
        &&v["spec_sha256"]==r["spec_sha256"]&&v["input"]==r["spec"]["input"]&&v["limits_verified"]==true
        &&v["sha256"]==r["spec"]["input"]["sha256"]&&v["size_bytes"]==r["spec"]["input"]["size_bytes"]
        &&v["code_sha256"]==r["spec"]["code_sha256"]
}
fn success(v:&Properties)->bool{value(v,"Result")=="success"&&["exited","1"].contains(&value(v,"ExecMainCode"))&&value(v,"ExecMainStatus")=="0"}
fn termination_receipt(r:&Value,v:&Properties)->Result<Value>{Ok(json!({"kind":"CONTROLLER_TERMINATION","run_id":r["run_id"],"boot_id":r["boot_id"],"invocation_id":r["invocation_id"],"code_sha256":r["spec"]["code_sha256"],"spec_sha256":r["spec_sha256"],"finished_at":timestamp()?,"readback":v}))}
pub fn start(p:&Policy,id:&str,request:&Value,backend:&dyn Backend)->Result<Value>{
    let s=spec::validate(p,request)?;let hash=digest(&s)?;
    let _lock=lock(&path(p,id,".lock")?)?;
    if let Some(old)=record(p,id)?{ensure!(old["spec_sha256"]==hash,"Run ID already belongs to different spec");return Ok(old);}
    ensure!(p.value["enabled"]==true,"Owner revoked new work");
    let cap=backend.capabilities(p)?;
    let cpu=s["template"]==CORPUS;
    ensure!(cap[if cpu{"cpu_enforcement_available"}else{"enforcement_available"}]==true&&cap["admission"]["eligible"]==true,"Owner enforcement or admission unavailable");
    if s["template"]==PROPOSAL||kv_template(&s["template"]){backend.verify_service(p,&s)?;}
    let description=format!("resource-runner:{id}:{hash}");
    let mut r=json!({"schema":"metahumotonic-resource-run/2","run_id":id,"unit":unit(id),"template":s["template"],"spec":s,"spec_sha256":hash,
        "status":"STARTING","state":"STARTING","execution_confirmed":false,"termination_confirmed":false,"boot_id":backend.boot()?,
        "parent_cgroup":cap["parent_cgroup"],"created_at":timestamp()?,"unit_description":description,
        "owner_policy_sha256":p.raw_sha,"owner_policy_revision":p.value["revision"]});
    save(p,id,&r)?;p.unchanged()?;
    let mut args=vec!["/usr/bin/systemd-run".into(),"--user".into(),"--no-ask-password".into(),format!("--description={description}"),
        "--slice=app.slice".into(),format!("--unit={}",unit(id)),"--no-block".into(),"--quiet".into()];
    for property in ["Type=exec","RemainAfterExit=yes","KillMode=control-group","MemorySwapMax=0",
        "CPUQuota=100%","TasksMax=16","NoNewPrivileges=yes","ProtectHome=yes","ProtectSystem=strict","PrivateTmp=yes",
        "RestrictSUIDSGID=yes","InaccessiblePaths=-/mnt -/media -/data -/srv -/opt"]{args.push(format!("--property={property}"));}
    args.push(format!("--property=ReadWritePaths={}",p.state()?.display()));
    let requested_limits=limits_for(string(&s,"template")?);
    args.push(format!("--property=MemoryMax={}",requested_limits["memory_max_bytes"]));
    args.push(format!("--property=MemoryHigh={}",requested_limits["memory_high_bytes"]));
    args.push(format!("--property=RuntimeMaxSec={}s",limits_for(string(&s,"template")?)["runtime_max_seconds"]));
    args.extend([exe()?.to_string_lossy().to_string(),"worker".into(),"--directory".into(),p.directory.to_string_lossy().to_string(),
        "--owner-uid".into(),p.owner.to_string(),"--policy-sha256".into(),p.raw_sha.clone(),"--run-id".into(),id.into()]);
    let launched=backend.launch(&args);
    if !matches!(launched,Ok(0)){return unknown(p,id,&mut r,"Start transport/acceptance unknown",None);}
    let shown=backend.show(&unit(id));
    let (code,v)=match shown{Ok(v)=>v,Err(_)=>return unknown(p,id,&mut r,"Limit readback unavailable",None)};
    if code!=0||value(&v,"LoadState")!="loaded"||!limits_match_for(&v,string(&s,"template")?)||value(&v,"InvocationID").is_empty(){return unknown(p,id,&mut r,"Limit or invocation readback failed",Some(&v));}
    if p.unchanged().is_err(){return unknown(p,id,&mut r,"Owner policy changed; worker gate withheld",Some(&v));}
    update(&mut r,"GATED")?;r["invocation_id"]=json!(value(&v,"InvocationID"));r["limit_readback"]=json!(v);save(p,id,&r)?;
    atomic(&path(p,id,".gate.json")?,&json!({"run_id":id,"unit":unit(id),"invocation_id":r["invocation_id"],"boot_id":r["boot_id"],
        "spec_sha256":hash,"limits":limits_for(string(&s,"template")?),"owner_policy_sha256":p.raw_sha,"service_verified":s["service"]}))?;Ok(r)
}
pub fn status(p:&Policy,id:&str,backend:&dyn Backend)->Result<Value>{
    let _lock=lock(&path(p,id,".lock")?)?;let mut r=record(p,id)?.context("Unknown run")?;
    if r["termination_confirmed"]==true&&[json!("SUCCEEDED"),json!("FAILED"),json!("CANCELLED")].contains(&r["status"]){return Ok(r);}
    let (code,v)=match backend.show(&unit(id)){Ok(v)=>v,Err(_)=>return unknown(p,id,&mut r,"Unit identity unavailable",None)};
    if json!(backend.boot()?)!=r["boot_id"]{return unknown(p,id,&mut r,"Host boot changed",Some(&v));}
    if r["invocation_id"].is_null()&&code==0&&value(&v,"LoadState")=="loaded"&&json!(value(&v,"Description"))==r["unit_description"]
        &&!value(&v,"InvocationID").is_empty()&&limits_match_for(&v,string(&r["spec"],"template")?){r["invocation_id"]=json!(value(&v,"InvocationID"));save(p,id,&r)?;}
    if code!=0||value(&v,"LoadState")!="loaded"||json!(value(&v,"InvocationID"))!=r["invocation_id"]{return unknown(p,id,&mut r,"Unit identity unavailable",Some(&v));}
    if let Some(started)=optional(p,id,".started.json"){
        if started["limits_verified"]==true&&["run_id","boot_id","invocation_id","spec_sha256"].iter().all(|k|started[*k]==r[*k]){r["execution_confirmed"]=json!(true);}
    }
    if ["active","activating"].contains(&value(&v,"ActiveState"))&&value(&v,"SubState")!="exited"{
        let state=if r["status"]=="CANCEL_REQUESTED"{"CANCEL_REQUESTED"}else{"RUNNING"};update(&mut r,state)?;r["readback"]=json!(v);save(p,id,&r)?;return Ok(r);
    }
    let result=optional(p,id,".result.json");
    if !result.as_ref().is_some_and(|v|valid_result(&r,v)){
        if terminated(&v)&&(r["status"]=="CANCEL_REQUESTED"||value(&v,"ActiveState")=="failed"){
            let state=if r["status"]=="CANCEL_REQUESTED"{"CANCELLED"}else{"FAILED"};update(&mut r,state)?;
            r["termination_confirmed"]=json!(true);r["receipt"]=termination_receipt(&r,&v)?;save(p,id,&r)?;return Ok(r);
        }
        return unknown(p,id,&mut r,"Missing or invalid worker receipt",Some(&v));
    }
    if !terminated(&v){return unknown(p,id,&mut r,"Worker termination not confirmed",Some(&v));}
    let mut result=result.unwrap();
    if r["spec"]["template"]==PROPOSAL&&r["status"]!="CANCEL_REQUESTED"&&result["outcome"]=="SUCCEEDED" {
        if backend.verify_service(p,&r["spec"]).is_err(){return unknown(p,id,&mut r,"Model service identity after execution unverified",Some(&v));}
        result["workload"]["verified"]=json!(true);
    }
    let state=if r["status"]=="CANCEL_REQUESTED"{"CANCELLED"}else if success(&v)&&result["outcome"]=="SUCCEEDED"{"SUCCEEDED"}else{"FAILED"};
    update(&mut r,state)?;r["termination_confirmed"]=json!(true);r["execution_confirmed"]=json!(true);r["receipt"]=result;r["readback"]=json!(v);save(p,id,&r)?;Ok(r)
}
pub fn cancel(p:&Policy,id:&str,backend:&dyn Backend)->Result<Value>{
    let _lock=lock(&path(p,id,".lock")?)?;let mut r=record(p,id)?.context("Unknown run")?;
    if [json!("SUCCEEDED"),json!("FAILED"),json!("CANCELLED")].contains(&r["status"]){return Ok(r);}
    let(code,v)=backend.show(&unit(id))?;
    if json!(backend.boot()?)!=r["boot_id"]||code!=0||value(&v,"LoadState")!="loaded"||json!(value(&v,"InvocationID"))!=r["invocation_id"]{
        return unknown(p,id,&mut r,"Refusing unverified unit cancellation",Some(&v));
    }
    if let Some(mut result)=optional(p,id,".result.json"){
        let service_ok=r["spec"]["template"]!=PROPOSAL||backend.verify_service(p,&r["spec"]).is_ok();
        if valid_result(&r,&result)&&terminated(&v)&&success(&v)&&result["outcome"]=="SUCCEEDED"&&service_ok{
            if r["spec"]["template"]==PROPOSAL{result["workload"]["verified"]=json!(true);}
            update(&mut r,"SUCCEEDED")?;r["execution_confirmed"]=json!(true);r["termination_confirmed"]=json!(true);r["receipt"]=result;save(p,id,&r)?;return Ok(r);
        }
    }
    if !matches!(backend.kill(&unit(id)),Ok(0)){return unknown(p,id,&mut r,"Cancellation transport unknown",None);}
    update(&mut r,"CANCEL_REQUESTED")?;r["error"]=Value::Null;save(p,id,&r)?;Ok(r)
}

#[cfg(test)] mod tests{
    use super::*;
    use std::{cell::{Cell,RefCell},fs,os::unix::fs::PermissionsExt};
    struct Fixture{root:PathBuf,p:Policy,s:Value}
    impl Fixture{
        fn new()->Self{
            let root=std::env::temp_dir().join(format!("omc-native-lifecycle-{}-{}",std::process::id(),std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
            fs::create_dir(&root).unwrap();fs::set_permissions(&root,fs::Permissions::from_mode(0o700)).unwrap();
            let cfg=root.join("policy");let state=root.join("state");fs::create_dir(&cfg).unwrap();fs::create_dir(&state).unwrap();
            fs::set_permissions(&cfg,fs::Permissions::from_mode(0o700)).unwrap();fs::set_permissions(&state,fs::Permissions::from_mode(0o700)).unwrap();
            let v=json!({"schema":"omc-resource-owner-policy/1","revision":1,"enabled":true,"host_uid":"host:delltower-precision-7960","runtime_uid":uid(),"state_directory":state,"artifact_sha256":code_sha().unwrap(),"templates":[DELL],"gpu_uuid":DELL_UUID,"service":null});
            atomic(&cfg.join("policy.json"),&v).unwrap();let mut public=hex::decode("302a300506032b6570032100").unwrap();public.extend([0u8;32]);fs::write(cfg.join("dw.pub.der"),public).unwrap();
            let p=Policy::load(&cfg,uid()).unwrap();let inline=format!("{{\"uuid\":\"{DELL_UUID}\",\"buffer_bytes\":1048576}}");
            let s=json!({"template":DELL,"code_sha256":v["artifact_sha256"],"limits":limits(),"input":{"path":"/dw/input.json","sha256":sha(inline.as_bytes()),"size_bytes":inline.len(),"input_inline":inline}});
            Self{root,p,s}
        }
    }
    impl Drop for Fixture{fn drop(&mut self){fs::remove_dir_all(&self.root).unwrap();}}
    struct Fake{launches:Cell<u32>,kills:Cell<u32>,service_valid:Cell<bool>,lose_ack:bool,v:RefCell<Properties>}
    impl Fake{
        fn new()->Self{Self{launches:Cell::new(0),kills:Cell::new(0),service_valid:Cell::new(true),lose_ack:false,v:RefCell::new([("LoadState","loaded"),("ActiveState","active"),("SubState","running"),("InvocationID","invocation"),("MemoryMax","1073741824"),("MemoryHigh","805306368"),("MemorySwapMax","0"),("TasksMax","16"),("KillMode","control-group"),("RuntimeMaxUSec","30s"),("CPUQuotaPerSecUSec","1s")].iter().map(|(k,v)|(k.to_string(),v.to_string())).collect())}}
    }
    impl Backend for Fake{
        fn show(&self,_:&str)->Result<(i32,Properties)>{Ok((0,self.v.borrow().clone()))}
        fn launch(&self,args:&[String])->Result<i32>{self.launches.set(self.launches.get()+1);let desc=args.iter().find_map(|a|a.strip_prefix("--description=")).unwrap();self.v.borrow_mut().insert("Description".into(),desc.into());if self.lose_ack{anyhow::bail!("Lost ACK")};Ok(0)}
        fn kill(&self,_:&str)->Result<i32>{self.kills.set(self.kills.get()+1);Ok(0)}
        fn boot(&self)->Result<String>{Ok("boot".into())}
        fn verify_service(&self,_:&Policy,_:&Value)->Result<()>{ensure!(self.service_valid.get(),"Model identity changed");Ok(())}
        fn capabilities(&self,_:&Policy)->Result<Value>{Ok(json!({"enforcement_available":true,"cpu_enforcement_available":true,"admission":{"eligible":true},"parent_cgroup":"/user.slice/test/app.slice"}))}
    }
    #[test]fn retry_same_id_never_launches_twice_and_changed_spec_refused(){let f=Fixture::new();let b=Fake::new();assert_eq!(start(&f.p,"retry",&f.s,&b).unwrap()["status"],"GATED");start(&f.p,"retry",&f.s,&b).unwrap();let mut changed=f.s.clone();changed["input"]["path"]=json!("/dw/other");assert!(start(&f.p,"retry",&changed,&b).is_err());assert_eq!(b.launches.get(),1);}
    #[test]fn lost_ack_recovers_only_identity_and_never_recreates_gate(){let f=Fixture::new();let mut b=Fake::new();b.lose_ack=true;assert_eq!(start(&f.p,"lost-ack",&f.s,&b).unwrap()["status"],"UNKNOWN");let r=status(&f.p,"lost-ack",&b).unwrap();assert_eq!(r["invocation_id"],"invocation");assert!(!path(&f.p,"lost-ack",".gate.json").unwrap().exists());assert_eq!(b.launches.get(),1);}
    #[test]fn cancel_never_kills_a_different_invocation(){let f=Fixture::new();let b=Fake::new();start(&f.p,"cancel-other",&f.s,&b).unwrap();b.v.borrow_mut().insert("InvocationID".into(),"other".into());assert_eq!(cancel(&f.p,"cancel-other",&b).unwrap()["status"],"UNKNOWN");assert_eq!(b.kills.get(),0);}
    #[test]fn revocation_blocks_launch_but_still_allows_cancel(){let mut f=Fixture::new();let b=Fake::new();start(&f.p,"before-revoke",&f.s,&b).unwrap();f.p.value["enabled"]=json!(false);assert!(start(&f.p,"after-revoke",&f.s,&b).is_err());assert_eq!(cancel(&f.p,"before-revoke",&b).unwrap()["status"],"CANCEL_REQUESTED");assert_eq!(b.launches.get(),1);assert_eq!(b.kills.get(),1);}
    #[test]fn exact_systemd_limit_readback(){let mut v:Properties=[("MemoryMax","1073741824"),("MemoryHigh","805306368"),("MemorySwapMax","0"),("TasksMax","16"),("KillMode","control-group"),("RuntimeMaxUSec","30s"),("CPUQuotaPerSecUSec","1s")].iter().map(|(k,v)|(k.to_string(),v.to_string())).collect();assert!(limits_match(&v));v.insert("KillMode".into(),"process".into());assert!(!limits_match(&v));}
    #[test]fn query_budget_does_not_change_existing_gpu_template_limits(){let v:Properties=[("MemoryMax","268435456"),("MemoryHigh","201326592"),("MemorySwapMax","0"),("TasksMax","16"),("KillMode","control-group"),("RuntimeMaxUSec","1min 30s"),("CPUQuotaPerSecUSec","1s")].iter().map(|(k,v)|(k.to_string(),v.to_string())).collect();assert!(limits_match_for(&v,KV));assert!(!limits_match(&v));}
    #[test]fn exited_is_not_proof_of_empty_live_cgroup(){let v:Properties=[("ActiveState","active"),("SubState","exited"),("ControlGroup","/missing-unverified-cgroup")].iter().map(|(k,v)|(k.to_string(),v.to_string())).collect();assert!(!terminated(&v));}
    #[test]fn proposal_success_requires_controller_identity_checks_before_and_after(){
        let mut f=Fixture::new();let b=Fake::new();
        f.p.value["templates"]=json!([PROPOSAL]);f.p.value["host_uid"]=json!("host:dgx");
        f.p.value["service"]=json!({"service_uid":"test:service"});
        atomic(&f.p.directory.join("policy.json"),&f.p.value).unwrap();f.p=Policy::load(&f.p.directory,uid()).unwrap();
        let inline=String::from_utf8(canonical(&json!({"schema":"omc-placement-proposal-input/1","uuid":DELL_UUID,"service_uid":"test:service",
            "context_digest":format!("sha256:{}","a".repeat(64)),"hardware_summary":{},"candidates":[{"id":"candidate:a","summary":{}}]}),false).unwrap()).unwrap();
        f.s["template"]=json!(PROPOSAL);f.s["service"]=f.p.value["service"].clone();
        f.s["input"]=json!({"path":"/dw/proposal.json","sha256":sha(inline.as_bytes()),"size_bytes":inline.len(),"input_inline":inline});
        b.service_valid.set(false);assert!(start(&f.p,"model",&f.s,&b).is_err());assert_eq!(b.launches.get(),0);
        b.service_valid.set(true);let r=start(&f.p,"model",&f.s,&b).unwrap();
        for(k,v)in[("SubState","exited"),("Result","success"),("ExecMainCode","exited"),("ExecMainStatus","0")]{b.v.borrow_mut().insert(k.into(),v.into());}
        atomic(&path(&f.p,"model",".result.json").unwrap(),&json!({"run_id":"model","boot_id":"boot","invocation_id":"invocation",
            "spec_sha256":r["spec_sha256"],"input":f.s["input"],"sha256":f.s["input"]["sha256"],"size_bytes":f.s["input"]["size_bytes"],
            "code_sha256":f.s["code_sha256"],"limits_verified":true,"outcome":"SUCCEEDED","workload":{"verified":false}})).unwrap();
        b.service_valid.set(false);let denied=status(&f.p,"model",&b).unwrap();assert_eq!(denied["status"],"UNKNOWN");assert_ne!(denied["termination_confirmed"],true);
        b.service_valid.set(true);let accepted=status(&f.p,"model",&b).unwrap();assert_eq!(accepted["status"],"SUCCEEDED");assert_eq!(accepted["receipt"]["workload"]["verified"],true);
    }
}
