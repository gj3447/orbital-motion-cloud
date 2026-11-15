//! Fixed, read-only Linux telemetry. No caller-selected paths or source input.
use super::common::*;
use anyhow::Result;
use serde_json::{json, Value};
use std::{collections::BTreeSet, ffi::CString, fs, path::Path, time::Duration};

fn number(path: impl AsRef<Path>) -> Option<u64> { text(path)?.parse().ok() }
fn pairs(raw: &str) -> Value {
    let mut result = json!({});
    for line in raw.lines().take(64) {
        let a: Vec<_> = line.split_whitespace().collect();
        if a.len() == 2 { if let Ok(n) = a[1].parse::<u64>() { result[a[0].trim_end_matches(':')] = json!(n); } }
    }
    result
}
fn memory() -> (Value, Value) {
    let mut v = json!({});
    for line in text("/proc/meminfo").unwrap_or_default().lines() {
        let a: Vec<_> = line.split_whitespace().collect();
        if a.len() == 3 && a[2] == "kB" { if let Ok(n) = a[1].parse::<u64>() { v[a[0].trim_end_matches(':')] = json!(n.checked_mul(1024)); } }
    }
    (json!({"total_bytes":v["MemTotal"],"available_bytes":v["MemAvailable"]}),
     json!({"total_bytes":v["SwapTotal"],"available_bytes":v["SwapFree"]}))
}
fn sample(raw: &str) -> Option<(u64,u64)> {
    let line = raw.lines().next()?;
    if !line.starts_with("cpu ") { return None; }
    let a: Vec<u64> = line.split_whitespace().skip(1).take(8).map(str::parse).collect::<std::result::Result<_,_>>().ok()?;
    if a.len() < 4 { return None; }
    Some((a.iter().sum(), a[3] + a.get(4).copied().unwrap_or(0)))
}
fn utilization(before: Option<(u64,u64)>, after: Option<(u64,u64)>) -> Option<f64> {
    let (t0,i0) = before?; let (t1,i1) = after?;
    let total = t1.checked_sub(t0)?; let idle = i1.checked_sub(i0)?;
    if total == 0 || idle > total { return None; }
    Some((10000.0 * (total-idle) as f64 / total as f64).round() / 100.0)
}
fn pressure() -> Value {
    let mut v = json!({});
    for name in ["cpu","memory","io"] {
        for line in text(format!("/proc/pressure/{name}")).unwrap_or_default().lines() {
            let mut a = line.split_whitespace(); let kind = a.next().unwrap_or("");
            if !["some","full"].contains(&kind) { continue; }
            let mut row = json!({});
            for field in a {
                if let Some((k,n)) = field.split_once('=') {
                    if ["avg10","avg60","avg300"].contains(&k) {
                        if let Ok(n) = n.parse::<f64>() { if n.is_finite() && (0.0..=100.0).contains(&n) { row[k]=json!(n); } }
                    } else if k == "total" { if let Ok(n)=n.parse::<u64>() {row[k]=json!(n);} }
                }
            }
            if exact(&row,&["avg10","avg60","avg300","total"]) { if v[name].is_null(){v[name]=json!({});} v[name][kind]=row; }
        }
    }
    v
}
fn cpu_max(path: &Path) -> Value {
    let raw=text(path.join("cpu.max")).unwrap_or_default(); let a: Vec<_>=raw.split_whitespace().collect();
    if a.len()!=2 {return Value::Null;}
    let Ok(period)=a[1].parse::<u64>() else{return Value::Null;};
    let quota=if a[0]=="max"{None}else{match a[0].parse::<u64>(){Ok(n) if n>0=>Some(n),_=>return Value::Null}};
    if period==0{return Value::Null;} json!({"quota_us":quota,"period_us":period})
}
fn cgroups() -> Value {
    let namespace=fs::read_link("/proc/self/ns/cgroup").ok().map(|s|s.to_string_lossy().to_string());
    let mut v=json!({"scope":"UNKNOWN","path":null,"namespace_id":namespace,"memory_limit_bytes":null,
        "memory_current_bytes":null,"memory_high_bytes":null,"memory_events":null,"cpu_max":null,"cpuset_cpus":null,
        "ancestors":[],"effective_memory_limit_bytes":null,"effective_memory_headroom_bytes":null,
        "effective_limit_state":"UNKNOWN","unobserved_ancestor_state":"UNKNOWN"});
    let Ok(relative)=own_cgroup() else{return v;};
    if !relative.starts_with('/') || relative.split('/').any(|p|p==".."||p==".") || !cgroup(&relative,"").is_dir(){return v;}
    let mut rows=Vec::new(); let mut path=relative;
    loop {
        let directory=cgroup(&path,""); let raw=text(directory.join("memory.max"));
        let maximum=raw.as_ref().and_then(|s|s.parse::<u64>().ok());let current=number(directory.join("memory.current"));
        let state=if maximum.is_some(){"LIMITED"}else if raw.as_deref()==Some("max"){"EXPLICIT_MAX"}else{"UNKNOWN"};
        let events=text(directory.join("memory.events")).map(|s|pairs(&s));
        rows.push(json!({"path":path,"memory_max_bytes":maximum,"memory_max_state":state,"memory_current_bytes":current,
            "memory_high_bytes":number(directory.join("memory.high")),"memory_events":events,"cpu_max":cpu_max(&directory),
            "cpuset_cpus":text(directory.join("cpuset.cpus.effective")).filter(|s|!s.is_empty()),
            "memory_headroom_bytes":maximum.zip(current).map(|(m,c)|m.saturating_sub(c))}));
        if path=="/" {break;} if rows.len()>=128{return v;}
        path=Path::new(&path).parent().unwrap().to_string_lossy().to_string();
    }
    let own=&rows[0];
    for (dst,src) in [("path","path"),("memory_limit_bytes","memory_max_bytes"),("memory_current_bytes","memory_current_bytes"),
        ("memory_high_bytes","memory_high_bytes"),("memory_events","memory_events"),("cpu_max","cpu_max"),("cpuset_cpus","cpuset_cpus")] {v[dst]=own[src].clone();}
    let effective=rows.iter().filter_map(|r|r["memory_max_bytes"].as_u64()).min();
    v["scope"]=json!("DETECTED");v["effective_memory_limit_bytes"]=json!(effective);
    v["effective_memory_headroom_bytes"]=json!(rows.iter().filter_map(|r|r["memory_headroom_bytes"].as_u64()).min());
    v["effective_limit_state"]=json!(if effective.is_some(){"LIMITED"}else if rows.iter().all(|r|r["memory_max_state"]=="EXPLICIT_MAX"){"EXPLICIT_MAX"}else{"UNKNOWN"});
    v["ancestors"]=json!(rows);v
}
fn unescape(s:&str)->String{s.replace("\\040"," ").replace("\\011","\t").replace("\\012","\n").replace("\\134","\\")}
fn filesystems()->Value {
    let mut rows=Vec::new();let mut seen=BTreeSet::new();
    for line in text("/proc/self/mountinfo").unwrap_or_default().lines() {
        let Some((left,right))=line.split_once(" - ")else{continue;};
        let a:Vec<_>=left.split_whitespace().collect();let b:Vec<_>=right.split_whitespace().collect();
        if a.len()<5||b.len()<2||["proc","sysfs","tmpfs","devtmpfs","cgroup","cgroup2","overlay","squashfs","nsfs"].contains(&b[0]){continue;}
        let mount=unescape(a[4]);if !seen.insert(mount.clone()){continue;}
        let Ok(c)=CString::new(mount.clone())else{continue;};let mut st:libc::statvfs=unsafe{std::mem::zeroed()};
        if unsafe{libc::statvfs(c.as_ptr(),&mut st)}!=0{continue;}
        let Some(total)=(st.f_blocks as u64).checked_mul(st.f_frsize as u64)else{continue;};
        let Some(available)=(st.f_bavail as u64).checked_mul(st.f_frsize as u64)else{continue;};
        let used=total.saturating_sub((st.f_bfree as u64).saturating_mul(st.f_frsize as u64));
        rows.push(json!({"source":unescape(b[1]),"mount_path":mount,"fs_type":b[0],"total_bytes":total,"available_bytes":available,"used_bytes":used}));
        if rows.len()>=64{break;}
    }
    json!(rows)
}
fn gpus()->(&'static str,Value){
    if !Path::new("/usr/bin/nvidia-smi").exists(){return ("UNSUPPORTED",json!([]));}
    let Ok((code,out,_))=call(&["/usr/bin/nvidia-smi","--query-gpu=index,uuid,name,utilization.gpu,memory.total,memory.used","--format=csv,noheader,nounits"],3)else{return ("ERROR",json!([]));};
    if code!=0{return ("ERROR",json!([]));}let mut rows=Vec::new();
    for line in out.lines().take(16){
        let a:Vec<_>=line.split(',').map(str::trim).collect();if a.len()!=6{continue;}
        let Ok(index)=a[0].parse::<u64>()else{continue;};let integer=|i:usize|a[i].parse::<u64>().ok();
        let lower=a[2].to_lowercase();let uma=["gb10","jetson","tegra"].iter().any(|s|lower.contains(s));
        rows.push(json!({"index":index,"uuid":a[1],"name":a[2],"status":"OBSERVED_NVIDIA",
            "memory_kind":if uma{"UMA_SHARED"}else{"UNKNOWN"},"memory_kind_basis":if uma{"NVIDIA product-name UMA heuristic"}else{"No dedicated/UMA topology observation"},
            "utilization_percent":integer(3),"memory_total_bytes":integer(4).and_then(|n|n.checked_mul(1048576)),"memory_used_bytes":integer(5).and_then(|n|n.checked_mul(1048576))}));
    }
    (if rows.is_empty(){"NONE_PRESENT"}else{"OBSERVED"},json!(rows))
}
pub fn observe()->Result<Value>{
    let before=sample(&text("/proc/stat").unwrap_or_default());std::thread::sleep(Duration::from_millis(200));
    let cpu=utilization(before,sample(&text("/proc/stat").unwrap_or_default()));
    let count=unsafe{libc::sysconf(libc::_SC_NPROCESSORS_ONLN)};let (memory,swap)=memory();let (status,gpus)=gpus();
    let oom=text("/proc/vmstat").and_then(|s|s.lines().find_map(|l|l.strip_prefix("oom_kill ").and_then(|v|v.parse::<u64>().ok())));
    Ok(json!({"schema":"fleet-probe-unix/2","observed_at":timestamp()?,"boot_id":boot()?,"platform":"Linux",
        "machine":{"scope":"OS_VISIBLE_NOT_VERIFIED_MACHINE","cpu":{"logical_count":if count>0{Some(count)}else{None},"utilization_percent":cpu,"method":"/proc/stat non-guest counter delta","sample_window_ms":200},"memory":memory,"swap":swap},
        "cgroup":cgroups(),"kernel_vmstat":{"scope":"OS_VISIBLE_NOT_VERIFIED_MACHINE","oom_kill":oom},"pressure":pressure(),
        "filesystems":filesystems(),"gpus_status":status,"gpus":gpus}))
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn guest_counters_are_not_double_counted_and_reset_stays_unknown(){assert_eq!(sample("cpu 100 0 50 200 10 0 0 0 80 0\n"),Some((360,210)));assert_eq!(utilization(Some((100,50)),Some((200,75))),Some(75.0));assert_eq!(utilization(Some((200,75)),Some((100,50))),None);}
    #[test]fn mount_escape_decoded_once(){assert_eq!(unescape(r"/data/a\040b\134040"),r"/data/a b\040");}
}
