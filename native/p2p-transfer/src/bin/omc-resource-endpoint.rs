//! Native signed RPC for existing bounded resource-broker contracts.
#[path = "../resource/mod.rs"] mod resource;
#[path = "../data_boundary.rs"] mod data_boundary;
use anyhow::{ensure,Result};
use clap::{Parser,Subcommand};
use resource::{common::*,policy::Policy,capabilities,lifecycle,worker};
use serde_json::{json,Value};
use std::{io::{self,Read},path::PathBuf};

#[derive(Parser)]
#[command(name="omc-resource-endpoint",version,about="Owner-admitted native resource endpoint; no source interpreter")]
struct Args{#[command(subcommand)]command:Operation}
#[derive(Subcommand)]
enum Operation{
    Rpc{#[arg(long)]directory:PathBuf,#[arg(long,default_value="0")]owner_uid:u32},
    Worker{#[arg(long)]directory:PathBuf,#[arg(long,default_value="0")]owner_uid:u32,#[arg(long)]policy_sha256:String,#[arg(long)]run_id:String},
    KvServerEntry{#[arg(last=true,required=true)]command:Vec<String>},
    KvServerCommand{#[arg(long)]mode:String},
}
fn run()->Result<Value>{
    unsafe{libc::alarm(40);libc::umask(0o077);}
    match Args::parse().command{
        Operation::Rpc{directory,owner_uid}=>{
            let policy=Policy::load(&directory,owner_uid)?;
            let mut raw=Vec::new();io::stdin().take((RPC_LIMIT*2+4096)as u64+1).read_to_end(&mut raw)?;
            ensure!(raw.len()<=RPC_LIMIT*2+4096,"RPC input bound");let envelope:Value=serde_json::from_slice(&raw)?;
            let(req,hash)=policy.verify(&envelope)?;let action=string(&req,"action")?;let payload=&req["payload"];
            let result=match action{
                "observe"=>{ensure!(exact(payload,&[]),"Observation payload fields");resource::observe::observe()?},
                "capabilities"=>{ensure!(exact(payload,&[])||exact(payload,&["kv_operation_id"]),"Capabilities payload fields");
                    let mut value=capabilities::capabilities(&policy)?;
                    if let Some(op)=payload.get("kv_operation_id"){value["kv_profiles"]=resource::kv::capabilities_for(&policy,op.as_str().ok_or_else(||anyhow::anyhow!("KV operation string required"))?);}
                    value},
                "diagnostic"=>resource::diagnostic::run(&policy,payload,&hash,&req["nonce"] )?,
                "start"=>{ensure!(exact(payload,&["run_id","spec"]),"Start payload fields");let id=string(payload,"run_id")?;
                    if kv_template(&payload["spec"]["template"]){resource::kv::start(&policy,id,&payload["spec"],&resource::kv::NativeService)?}
                    else{lifecycle::start(&policy,id,&payload["spec"],&lifecycle::Systemd)?}},
                "status"|"cancel"=>{ensure!(exact(payload,&["run_id"]),"Lifecycle payload fields");let id=string(payload,"run_id")?;
                    if resource::kv::is_run(&policy,id)?{resource::kv::status(&policy,id,&resource::kv::NativeService,action=="cancel")?}
                    else if action=="status"{lifecycle::status(&policy,id,&lifecycle::Systemd)?}else{lifecycle::cancel(&policy,id,&lifecycle::Systemd)?}},
                _=>anyhow::bail!("Unregistered action"),
            };
            Ok(json!({"schema":"omc-resource-response/1","request_sha256":hash,"nonce":req["nonce"],"owner_policy_revision":policy.value["revision"],"result":result}))
        },
        Operation::Worker{directory,owner_uid,policy_sha256,run_id}=>worker::run(&Policy::worker(&directory,owner_uid,&policy_sha256)?,&run_id),
        Operation::KvServerEntry{command}=>resource::kv::server_entry(&command),
        Operation::KvServerCommand{mode}=>Ok(json!(resource::kv::server_command(&mode)?)),
    }
}
fn main(){match run(){Ok(v)=>println!("{v}"),Err(e)=>{println!("{}",json!({"error":format!("{e:#}")}));std::process::exit(2);}}}
