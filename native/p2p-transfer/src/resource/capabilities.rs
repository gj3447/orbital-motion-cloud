use super::{common::*,policy::Policy};
use anyhow::{ensure,Result};
use serde_json::{json,Value};
use std::{collections::BTreeMap,fs,path::Path};

pub fn systemctl(properties:&[&str], unit:Option<&str>)->Result<(i32,BTreeMap<String,String>)>{
    let mut args=vec!["/usr/bin/systemctl".to_string(),"--user".into(),"show".into(),"--no-pager".into()];
    for p in properties{args.push(format!("--property={p}"));}if let Some(u)=unit{args.push(u.into());}
    let (code,out,_)=command(&args,8,None)?;
    Ok((code,out.lines().filter_map(|l|l.split_once('=').map(|(k,v)|(k.into(),v.into()))).collect()))
}
pub fn parent()->Result<String>{
    let(code,v)=systemctl(&["ControlGroup"],None)?;
    let path=v.get("ControlGroup").map(String::as_str).unwrap_or("");
    ensure!(code==0&&path.starts_with('/')&&!path.contains("..")&&!path.contains("//"),"systemd user enforcement unavailable");
    Ok(format!("{}/app.slice",path.trim_end_matches('/')))
}
fn link(p:&str)->Option<String>{fs::read_link(p).ok().map(|s|s.to_string_lossy().to_string()).filter(|s|!s.is_empty())}
pub fn admission()->Value {
    let memory=text("/proc/meminfo").and_then(|s|s.lines().find(|s|s.starts_with("MemAvailable:")).and_then(|s|s.split_whitespace().nth(1)).and_then(|s|s.parse::<u64>().ok())).map(|x|x*1024);
    let psi=text("/proc/pressure/memory").unwrap_or_default();
    let pressure=|kind:&str|->Option<f64>{psi.lines().find(|l|l.starts_with(kind)).and_then(|l|l.split_whitespace().find_map(|p|p.strip_prefix("avg10="))).and_then(|s|s.parse().ok())};
    let some=pressure("some ");let full=pressure("full ");
    json!({"profile":"fixed-1mib-diagnostic-only","mem_available_bytes":memory,"minimum_mem_available_bytes":3u64<<30,
        "memory_psi_some_avg10":some,"memory_psi_full_avg10":full,"max_memory_psi_avg10":10.0,
        "eligible":memory.is_some_and(|n|n>=3u64<<30)&&some.is_some_and(|n|n.is_finite()&&n<=10.0)&&full.is_some_and(|n|n.is_finite()&&n<=10.0)})
}
pub fn capabilities(p:&Policy)->Result<Value>{
    let parent=parent()?;let mut ancestors=Vec::new();let mut path=parent.clone();
    loop {
        let mut row=json!({"path":path,"scope":if path=="/"{"ROOT_NOT_APPLICABLE"}else{"NON_ROOT"}});
        for(name,file)in[("memory_max","memory.max"),("memory_high","memory.high"),("memory_current","memory.current"),("cpu_max","cpu.max"),("cpuset_cpus_effective","cpuset.cpus.effective")]{row[name]=json!(text(cgroup(&path,file)));}
        if path=="/"{row["basis"]=json!("cgroup-v2 root has structural controller-interface exceptions; non-root ancestors carry limit readback");}
        ancestors.push(row);if path=="/"{break;}
        ensure!(ancestors.len()<64,"cgroup ancestry bound");path=Path::new(&path).parent().unwrap().to_string_lossy().to_string();
    }
    let complete=ancestors.iter().filter(|r|r["scope"]=="NON_ROOT").all(|r|["memory_max","memory_high","memory_current","cpu_max"].iter().all(|k|r[*k].is_string()));
    let(_,out,_)=call(&["/usr/bin/nvidia-smi","--query-gpu=uuid,name,driver_version,memory.total,memory.used","--format=csv,noheader,nounits"],8)?;
    let mut gpus=Vec::new();for line in out.lines(){let a:Vec<_>=line.split(',').map(str::trim).collect();if a.len()==5{gpus.push(json!({"uuid":a[0],"name":a[1],"driver_version":a[2],"memory_total_mib":a[3],"memory_used_mib":a[4]}));}}
    let(code,out,err)=call(&["/usr/bin/nvidia-smi","--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory","--format=csv,noheader,nounits"],8)?;
    let process=json!({"ok":code==0,"rows":if code==0{out.lines().collect::<Vec<_>>()}else{vec![]},"error":if code==0{Value::Null}else{json!(err.trim())}});
    let mut pid1=link("/proc/1/ns/cgroup");let mut source=if pid1.is_some(){Some("direct")}else{None};
    if pid1.is_none(){let(code,out,_)=call(&["/usr/bin/sudo","-n","/usr/bin/readlink","/proc/1/ns/cgroup"],3)?;if code==0&&!out.trim().is_empty(){pid1=Some(out.trim().into());source=Some("sudo-n-readlink");}}
    let mount=text("/proc/self/mountinfo").and_then(|s|s.lines().find(|l|l.contains(" - cgroup2 ")).map(str::to_string));
    let mut affinity:libc::cpu_set_t=unsafe{std::mem::zeroed()};
    ensure!(unsafe{libc::sched_getaffinity(0,std::mem::size_of_val(&affinity),&mut affinity)}==0,"CPU affinity unavailable");
    let cpus:Vec<usize>=(0..libc::CPU_SETSIZE as usize).filter(|n|unsafe{libc::CPU_ISSET(*n,&affinity)}).collect();
    let enabled=p.value["enabled"]==true;
    Ok(json!({"schema":"resource-remote-capabilities/2","template":p.value["templates"][0],"templates":p.value["templates"],
        "code_sha256":p.value["artifact_sha256"],"backend":"systemd-user-transient-service","observed_at":timestamp()?,
        "enforcement_available":enabled&&complete&&!gpus.is_empty(),"cpu_enforcement_available":enabled&&complete,
        "parent_cgroup":parent,"cgroup_namespace_id":link("/proc/self/ns/cgroup"),"boot_id":boot()?,"controller_cgroup":own_cgroup()?,
        "cgroup_context":{"cgroup2_mountinfo":mount,"self_cgroup":text("/proc/self/cgroup"),"pid1_cgroup":text("/proc/1/cgroup"),
            "self_cgroup_namespace":link("/proc/self/ns/cgroup"),"pid1_cgroup_namespace":pid1,"pid1_cgroup_namespace_source":source},
        "scheduler_affinity":cpus,"ancestors":ancestors,"gpus":gpus,"gpu_memory_model":if p.value["templates"].as_array().unwrap().contains(&json!(DELL)){"DISCRETE"}else{"UMA"},
        "gpu_compute_processes":process,"admission":admission(),"kv_profiles":super::kv::capabilities(p),"details":if complete{Value::Null}else{json!("required non-root cgroup limit observation unavailable")},
        "native_boundary":{"schema":"omc-resource-native-boundary/1","code_delivery":"NATIVE_EXECUTABLE","owner_policy_revision":p.value["revision"],"owner_policy_sha256":p.raw_sha,"dw_signature_required":true,"runtime_uid":uid()}}))
}
