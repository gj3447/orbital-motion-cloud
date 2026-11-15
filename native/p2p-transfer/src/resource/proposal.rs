use super::{common::*,policy::Policy,spec};
use anyhow::{ensure,Context,Result};
use serde_json::{json,Value};
use std::time::Instant;

fn http(path:&str,body:Option<&[u8]>)->Result<Value>{
    ensure!(["/v1/models","/v1/chat/completions"].contains(&path),"Registered loopback API only");
    let mut args=vec!["/usr/bin/curl".into(),"--noproxy".into(),"*".into(),"--proto".into(),"=http".into(),
        "--max-time".into(),"15".into(),"--max-filesize".into(),"65536".into(),"--silent".into(),"--show-error".into(),"--fail".into()];
    if body.is_some(){args.extend(["--header".into(),"Content-Type: application/json".into(),"--data-binary".into(),"@-".into()]);}
    args.push(format!("http://127.0.0.1:8001{path}"));
    let(code,out,_)=command(&args,16,body)?;
    ensure!(code==0&&out.len()<=65536,"Loopback model response unavailable or oversized");Ok(serde_json::from_str(&out)?)
}
fn configured(args:&Value,flag:&str)->Option<String>{
    let items=args.as_array()?;
    for(i,item)in items.iter().enumerate(){if item==flag{return items.get(i+1)?.as_str().map(str::to_string);}
        if let Some(s)=item.as_str().and_then(|s|s.strip_prefix(&format!("{flag}="))){return Some(s.into());}}
    if flag=="--model"{for(i,item)in items.iter().enumerate(){if item=="serve"{return items.get(i+1)?.as_str().filter(|s|!s.starts_with('-')).map(str::to_string);}}}
    if flag=="--port"{Some("8000".into())}else{None}
}
fn service_policy(p:&Policy,service:&Value)->Result<()> {
    ensure!(service==&p.value["service"]&&exact(service,&["service_uid","endpoint","model_id","container_id","container_started_at","boot_id","model_root","vllm_version","registration_digest","max_tokens"])
        && service["endpoint"]=="http://127.0.0.1:8001/v1/chat/completions"&&service["boot_id"]==boot()?
        &&hex_sha(string(service,"container_id")?)&&service["max_tokens"].as_u64().is_some_and(|n|(1..=128).contains(&n)),"Owner model service identity mismatch");
    Ok(())
}
/// Controller-only privileged metadata read, before launch and after completion.
/// The worker keeps NoNewPrivileges and never accesses the Docker socket.
pub fn verify_service(p:&Policy,service:&Value)->Result<()> {
    service_policy(p,service)?;
    let(code,out,_)=call(&["/usr/bin/sudo","-n","/usr/bin/docker","inspect",string(service,"container_id")?],5)?;
    ensure!(code==0,"Owner container observation unavailable");
    let rows:Value=serde_json::from_str(&out)?;let rows=rows.as_array().context("Container inspection shape")?;
    ensure!(rows.len()==1,"Container identity ambiguous");let row=&rows[0];
    ensure!(row["State"]["Running"]==true&&row["Id"]==service["container_id"]&&row["State"]["StartedAt"]==service["container_started_at"],"Model container identity changed");
    ensure!(configured(&row["Config"]["Cmd"],"--model").as_deref()==service["model_root"].as_str()
        &&configured(&row["Config"]["Cmd"],"--port").as_deref()==Some("8000"),"Configured model/port changed");
    ensure!(row["NetworkSettings"]["Ports"]["8000/tcp"].as_array().is_some_and(|a|a.iter().any(|v|v["HostPort"]=="8001")),"Model host port mapping changed");
    let(code,out,_)=call(&["/usr/bin/nvidia-smi","--query-gpu=uuid","--format=csv,noheader"],5)?;
    let gpus:Vec<_>=out.lines().map(str::trim).filter(|s|!s.is_empty()).collect();
    ensure!(code==0&&gpus.contains(&string(&p.value,"gpu_uuid")?),"Registered GPU unavailable");
    if gpus.len()>1{ensure!(row["HostConfig"]["DeviceRequests"].as_array().is_some_and(|a|a.iter().any(|r|r["DeviceIDs"].as_array().is_some_and(|a|a.contains(&p.value["gpu_uuid"])))),"Model container GPU mapping unverified");}
    verify_runtime(p,service)
}
fn verify_runtime(p:&Policy,service:&Value)->Result<()> {
    service_policy(p,service)?;
    let models=http("/v1/models",None)?;
    ensure!(models["data"].as_array().is_some_and(|a|a.iter().any(|v|v["root"]==service["model_root"]&&(v["id"]==service["model_id"]||v["aliases"].as_array().is_some_and(|a|a.contains(&service["model_id"]))))),"Model server identity changed");
    Ok(())
}
pub fn run(p:&Policy,spec:&Value)->Result<Value>{
    let value=spec::proposal_input(&spec["input"])?;let service=&spec["service"];
    ensure!(value["uuid"]==p.value["gpu_uuid"]&&value["service_uid"]==service["service_uid"],"Proposal host/service mismatch");
    verify_runtime(p,service)?;
    let prompt=format!("Choose exactly one candidate id from the JSON data. Reply only JSON {{\"candidate_id\":\"...\"}}.\n{}",
        String::from_utf8(canonical(&json!({"context_digest":value["context_digest"],"hardware_summary":value["hardware_summary"],"candidates":value["candidates"]}),false)?)?);
    let body=canonical(&json!({"model":service["model_id"],"messages":[{"role":"user","content":prompt}],"max_tokens":service["max_tokens"],"temperature":0,"chat_template_kwargs":{"enable_thinking":false}}),false)?;
    let started=Instant::now();let reply=http("/v1/chat/completions",Some(&body))?;
    let selected:Value=serde_json::from_str(string(&reply["choices"][0]["message"],"content")?)?;
    ensure!(exact(&selected,&["candidate_id"])&&selected["candidate_id"].is_string()
        &&value["candidates"].as_array().unwrap().iter().any(|v|v["id"]==selected["candidate_id"]),"Model selected unregistered candidate");
    let tokens=reply["usage"]["completion_tokens"].as_u64().context("Completion token count missing")?;
    ensure!(tokens<=service["max_tokens"].as_u64().unwrap(),"Completion token bound");
    p.unchanged()?;verify_runtime(p,service)?;
    Ok(json!({"schema":"omc-placement-proposal-result/1","candidate_id":selected["candidate_id"],"context_digest":value["context_digest"],
        "duration_ms":started.elapsed().as_secs_f64()*1000.0,"prompt_sha256":sha(prompt.as_bytes()),"completion_tokens":tokens,
        "model_id":service["model_id"],"service_uid":service["service_uid"],"container_id":service["container_id"],
        "container_started_at":service["container_started_at"],"boot_id":boot()?,"registration_digest":service["registration_digest"],"verified":false}))
}

#[cfg(test)]mod tests{
    use super::*;
    #[test]fn fixed_model_command_parsing(){assert_eq!(configured(&json!(["vllm","serve","Qwen/Qwen3-4B","--port=8000"]),"--model"),Some("Qwen/Qwen3-4B".into()));assert_eq!(configured(&json!(["--model","model","--port","8000"]),"--port"),Some("8000".into()));}
}
