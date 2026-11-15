use super::{common::*,policy::Policy};
use anyhow::{ensure,Context,Result};
use serde_json::{json,Value};
use std::path::Path;

pub fn validate(p:&Policy,s:&Value)->Result<Value>{
    let template=string(s,"template")?;
    ensure!(p.value["templates"].as_array().unwrap().contains(&json!(template))&&s["code_sha256"]==p.value["artifact_sha256"]&&s["limits"]==limits_for(template),"Unregistered template, artifact or limits");
    let expected=if [PROPOSAL,KV,KV_DOCUMENT].contains(&template){vec!["template","code_sha256","input","limits","service"]}else{vec!["template","code_sha256","input","limits"]};
    ensure!(exact(s,&expected),"Spec fields invalid");
    let source=&s["input"];ensure!(exact(source,&["path","sha256","size_bytes","input_inline"]),"Input fields invalid");
    ensure!(Path::new(string(source,"path")?).is_absolute(),"Absolute source locator required");
    let raw=string(source,"input_inline")?.as_bytes();
    let bound=if template==CORPUS{1<<20}else if template==KV_DOCUMENT{32768}else{4096};
    ensure!(!raw.is_empty()&&raw.len()<=bound&&source["size_bytes"].as_u64()==Some(raw.len() as u64)&&source["sha256"]==sha(raw),"Inline input pin mismatch");
    if [DELL,DGX].contains(&template){
        let v:Value=serde_json::from_slice(raw)?;
        ensure!(exact(&v,&["uuid","buffer_bytes"])&&v["uuid"]==p.value["gpu_uuid"]&&v["buffer_bytes"]==1048576,"Fixed GPU input required");
    }else if template==PROPOSAL{
        proposal_input(source)?;ensure!(s["service"]==p.value["service"]&&s["service"].is_object(),"Owner service registration mismatch");
    }else if template==CORPUS{
        crate::data_boundary::corpus(raw)?;
    }else if template==KV_DOCUMENT{
        let v=super::kv_documents::input(raw)?;
        super::kv::validate_profile(&s["service"],string(&v,"mode")?)?;
        ensure!(v["operation_id"]==s["service"]["operation_id"],"Document KV operation differs");
        super::kv::registered(p,&s["service"])?;
    }else if template==KV{
        let v:Value=serde_json::from_slice(raw)?;
        ensure!((exact(&v,&["schema","fixture","mode"]) && v["schema"]=="omc-kv-cache-input/1" ||
                 exact(&v,&["schema","fixture","mode","operation_id"]) && v["schema"]=="omc-kv-cache-input/2")&&
                 v["fixture"]=="four-prefix-cycle/v1", "Fixed KV input required");
        let mode=string(&v,"mode")?;
        super::kv::validate_profile(&s["service"],mode)?;
        if v["schema"]=="omc-kv-cache-input/2"{ensure!(v["operation_id"]==s["service"]["operation_id"],"Input KV operation differs");}
        super::kv::registered(p,&s["service"])?;
    }
    Ok(s.clone())
}
pub fn proposal_input(source:&Value)->Result<Value>{
    let v:Value=serde_json::from_str(string(source,"input_inline")?)?;
    ensure!(exact(&v,&["schema","uuid","service_uid","context_digest","hardware_summary","candidates"])&&v["schema"]=="omc-placement-proposal-input/1","Proposal input schema");
    let id=|s:&str|!s.is_empty()&&s.chars().count()<=96&&s.chars().all(|c|c.is_alphanumeric()||":._-".contains(c));
    ensure!(id(string(&v,"service_uid")?)&&string(&v,"uuid")?.starts_with("GPU-")&&string(&v,"context_digest")?.strip_prefix("sha256:").is_some_and(hex_sha),"Proposal identity");
    let summary=|v:&Value,max,chars| v.as_object().is_some_and(|m|m.len()<=max&&m.iter().all(|(k,v)|k.chars().count()<=chars&&(v.is_string()||v.is_boolean()||v.is_number())));
    ensure!(summary(&v["hardware_summary"],64,96),"Hardware summary shape");
    let rows=v["candidates"].as_array().context("Candidate list")?;
    ensure!(!rows.is_empty()&&rows.len()<=16,"Candidate count");
    let mut ids=std::collections::HashSet::new();
    for r in rows {ensure!(exact(r,&["id","summary"])&&id(string(r,"id")?)&&summary(&r["summary"],16,64)&&ids.insert(string(r,"id")?),"Candidate identity or summary");}
    Ok(v)
}
