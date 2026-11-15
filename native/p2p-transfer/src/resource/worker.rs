use super::{common::*,policy::Policy,spec,lifecycle};
use anyhow::{ensure,Context,Result};
use serde_json::{json,Value};
use sha2::{Digest,Sha256};
use std::{collections::HashSet,ffi::CString,io::Write,time::{Duration,Instant}};

fn cuda_canary(uuid:&str)->Result<()> {
    unsafe {
        let name=CString::new("libcuda.so.1")?;let library=libc::dlopen(name.as_ptr(),libc::RTLD_NOW|libc::RTLD_LOCAL);
        ensure!(!library.is_null(),"CUDA driver unavailable");
        struct Library(*mut libc::c_void);impl Drop for Library{fn drop(&mut self){unsafe{libc::dlclose(self.0);}}}
        let _library=Library(library);
        let symbol=|name:&str|->Result<*mut libc::c_void>{let n=CString::new(name)?;let p=libc::dlsym(library,n.as_ptr());ensure!(!p.is_null(),"CUDA symbol unavailable: {name}");Ok(p)};
        let init:unsafe extern "C" fn(u32)->i32=std::mem::transmute(symbol("cuInit")?);
        let device_get:unsafe extern "C" fn(*mut i32,i32)->i32=std::mem::transmute(symbol("cuDeviceGet")?);
        let device_uuid:unsafe extern "C" fn(*mut [u8;16],i32)->i32=std::mem::transmute(symbol("cuDeviceGetUuid")?);
        let create:unsafe extern "C" fn(*mut *mut libc::c_void,u32,i32)->i32=std::mem::transmute(symbol("cuCtxCreate_v2")?);
        let destroy:unsafe extern "C" fn(*mut libc::c_void)->i32=std::mem::transmute(symbol("cuCtxDestroy_v2")?);
        let alloc:unsafe extern "C" fn(*mut u64,usize)->i32=std::mem::transmute(symbol("cuMemAlloc_v2")?);
        let free:unsafe extern "C" fn(u64)->i32=std::mem::transmute(symbol("cuMemFree_v2")?);
        let upload:unsafe extern "C" fn(u64,*const u8,usize)->i32=std::mem::transmute(symbol("cuMemcpyHtoD_v2")?);
        let download:unsafe extern "C" fn(*mut u8,u64,usize)->i32=std::mem::transmute(symbol("cuMemcpyDtoH_v2")?);
        let check=|code|->Result<()>{ensure!(code==0,"CUDA error {code}");Ok(())};
        check(init(0))?;let mut device=0;check(device_get(&mut device,0))?;
        let mut observed=[0u8;16];check(device_uuid(&mut observed,device))?;
        let expected=hex::decode(uuid.strip_prefix("GPU-").context("GPU UUID")?.replace('-',""))?;
        ensure!(expected==observed,"CUDA device UUID mismatch");
        let mut context=std::ptr::null_mut();check(create(&mut context,0,device))?;let mut ptr=0u64;
        let result=(||->Result<()>{let host=vec![0x5au8;1048576];let mut copy=vec![0u8;1048576];check(alloc(&mut ptr,host.len()))?;
            check(upload(ptr,host.as_ptr(),host.len()))?;check(download(copy.as_mut_ptr(),ptr,copy.len()))?;ensure!(copy==host,"CUDA copy verification failed");Ok(())})();
        let released=if ptr!=0{check(free(ptr))}else{Ok(())};let destroyed=check(destroy(context));
        result?;released?;destroyed?;Ok(())
    }
}

pub fn audit(data:&[u8])->Result<Value>{
    ensure!(!data.is_empty()&&data.len()<=1<<20,"Corpus size bound");
    let mut seen=HashSet::new();let mut hashes=HashSet::new();let mut coverage=Sha256::new();let mut docs=0;let mut chars=0;let mut bytes=0;
    for row in data.split_inclusive(|b|*b==b'\n'){
        ensure!(row.ends_with(b"\n"),"JSONL newline required");let v:Value=serde_json::from_slice(row)?;
        ensure!(exact(&v,&["uid","source_uri","text","sha256"]),"Invalid corpus record");
        let id=string(&v,"uid")?;let uri=string(&v,"source_uri")?;let source=string(&v,"text")?;let hash=string(&v,"sha256")?;
        ensure!(seen.insert(id.to_string())&&sha(source.as_bytes())==hash,"Duplicate UID or source digest mismatch");hashes.insert(hash.to_string());
        coverage.update(canonical(&json!([id,uri,hash]),false)?);coverage.update(b"\n");docs+=1;chars+=source.chars().count();bytes+=source.len();
    }
    ensure!(docs>0,"Empty corpus");
    Ok(json!({"schema":"research-corpus-audit/1","documents_verified":docs,"unique_source_digests":hashes.len(),"characters":chars,"text_bytes":bytes,
        "coverage_sha256":hex::encode(coverage.finalize()),"scope":"Pinned source byte integrity and corpus coverage, not semantic truth"}))
}

pub fn run(p:&Policy,id:&str)->Result<Value>{
    let overall=Instant::now();let r=load(&lifecycle::path(p,id,".json")?)?;
    ensure!(r["run_id"]==id&&r["schema"]=="metahumotonic-resource-run/2","Worker run identity");
    let s=spec::validate(p,&r["spec"])?;let source=&s["input"];let template=string(&s,"template")?;
    if [KV,KV_DOCUMENT].contains(&template) { unsafe { libc::alarm(100); } }
    let gate_path=lifecycle::path(p,id,".gate.json")?;let wait=Instant::now();
    while !gate_path.exists()&&wait.elapsed()<Duration::from_secs(10){std::thread::sleep(Duration::from_millis(20));}
    let after_gate=overall.elapsed().as_secs_f64();let gate=load(&gate_path)?;
    let invoke=std::env::var("INVOCATION_ID").context("systemd invocation required")?;let own=own_cgroup()?;
    let expected_group=format!("{}/{}",string(&r,"parent_cgroup")?.trim_end_matches('/'),lifecycle::unit(id));
    ensure!(gate["run_id"]==id&&gate["invocation_id"]==invoke&&gate["boot_id"]==boot()?&&gate["boot_id"]==r["boot_id"]
        &&gate["spec_sha256"]==digest(&s)?&&gate["limits"]==limits_for(template)&&own==expected_group
        &&gate["owner_policy_sha256"]==p.raw_sha&&p.value["enabled"]==true,"Worker gate, owner or execution identity mismatch");
    let requested_limits=limits_for(template);
    for(file,key)in[("memory.max","memory_max_bytes"),("memory.high","memory_high_bytes"),("memory.swap.max","memory_swap_max_bytes"),("pids.max","tasks_max")]{ensure!(text(cgroup(&own,file))==Some(requested_limits[key].to_string()),"Worker cgroup limit mismatch: {file}");}
    let cpu=text(cgroup(&own,"cpu.max")).context("CPU quota")?;let parts:Vec<_>=cpu.split_whitespace().collect();
    ensure!(parts.len()==2&&parts[0]!="max"&&parts[0].parse::<u64>()?==parts[1].parse::<u64>()?,"Worker CPU quota mismatch");
    p.unchanged()?;
    atomic(&lifecycle::path(p,id,".started.json")?,&json!({"run_id":id,"boot_id":r["boot_id"],"invocation_id":invoke,"spec_sha256":gate["spec_sha256"],"limits_verified":true}))?;
    let verified=overall.elapsed().as_secs_f64();let start=Instant::now();
    let mut result=json!({"run_id":id,"boot_id":r["boot_id"],"invocation_id":invoke,"spec_sha256":gate["spec_sha256"],"outcome":"SUCCEEDED",
        "input":source,"sha256":source["sha256"],"size_bytes":source["size_bytes"],"code_sha256":s["code_sha256"],"limits_verified":true});
    if [DELL,DGX].contains(&template){
        std::env::set_var("CUDA_VISIBLE_DEVICES",string(&p.value,"gpu_uuid")?);
        cuda_canary(string(&p.value,"gpu_uuid")?)?;let elapsed=start.elapsed().as_secs_f64();
        ensure!(elapsed>0.0&&elapsed<=30.0,"Invalid canary duration");result["allocation_bytes"]=json!(1048576);
        if template==DELL{result["canary_elapsed_seconds"]=json!(elapsed);result["measurement_scope"]=json!("CUDA_INIT_ALLOC_COPY_VERIFY_RELEASE");}
    }else if template==CORPUS{
        let output=audit(string(source,"input_inline")?.as_bytes())?;let mut artifact=canonical(&output,false)?;artifact.push(b'\n');
        let path=lifecycle::path(p,id,".artifact.json")?;
        let mut f=std::fs::OpenOptions::new().write(true).create_new(true).open(&path)?;f.write_all(&artifact)?;f.sync_all()?;
        let run=start.elapsed().as_secs_f64();let total=overall.elapsed().as_secs_f64();
        result["workload"]=json!({"template":CORPUS,"validated":true,"result":output,"artifact":{"path":path,"sha256":sha(&artifact),"size_bytes":artifact.len(),"inline_json":String::from_utf8(artifact)?},"timings_seconds":{"stage":0.0,"run":run,"total":total}});
        result["phase_seconds"]=json!({"wait":after_gate,"stage":0.0,"run":run,"verify":verified-after_gate});
        result["phase_scope"]=json!("Worker gate wait, input integrity, staging and payload; excludes external queue");
        result["transport_scope"]=json!("SSH inline input upload is excluded from worker phase timing and network cost inference");result["elapsed_seconds"]=json!(total);
    }else if template==PROPOSAL{
        ensure!(gate["service_verified"]==s["service"],"Controller service verification gate missing");
        result["workload"]=super::proposal::run(p,&s)?;
    }else if [KV,KV_DOCUMENT].contains(&template){
        ensure!(gate["service_verified"]==s["service"],"KV service gate missing");
        result["workload"]=super::kv::run_probe(p,&s)?;
    }
    else{anyhow::bail!("Unregistered worker template");}
    result["memory_peak_bytes"]=json!(text(cgroup(&own,"memory.peak")));result["memory_events"]=json!(text(cgroup(&own,"memory.events")));
    atomic(&lifecycle::path(p,id,".result.json")?,&result)?;Ok(result)
}

#[cfg(test)]mod tests{
    use super::*;
    #[test]fn corpus_validates_original_bytes_and_unicode(){let text="한글😀";let mut raw=canonical(&json!({"uid":"u","source_uri":"s","text":text,"sha256":sha(text.as_bytes())}),false).unwrap();raw.push(b'\n');let result=audit(&raw).unwrap();assert_eq!(result["characters"],3);assert_eq!(result["text_bytes"],10);let mut doubled=raw.clone();doubled.extend(&raw);assert!(audit(&doubled).is_err());raw.pop();assert!(audit(&raw).is_err());}
}
