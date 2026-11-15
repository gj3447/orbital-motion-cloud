use super::common::*;
use anyhow::{ensure,Context,Result};
use libp2p::identity::ed25519;
use serde_json::{json,Value};
use std::{fs::{self,OpenOptions},io::Write,os::unix::fs::OpenOptionsExt,path::{Path,PathBuf}};

pub struct Policy { pub value: Value, pub directory: PathBuf, pub owner: u32, pub raw_sha: String, pub public: Vec<u8> }
impl Policy {
    /// A per-user systemd mount sandbox maps only the runtime UID. Root-owned
    /// files therefore appear as overflowuid. This worker-only path requires
    /// the policy byte digest admitted by the outer controller; RPC ownership
    /// validation remains strict in the host namespace.
    pub fn worker(directory:&Path,owner:u32,expected_sha:&str)->Result<Self>{
        ensure!(hex_sha(expected_sha)&&std::env::var("INVOCATION_ID").is_ok(),"Controller policy pin and systemd invocation required");
        let map=text("/proc/self/uid_map").context("Worker UID map unavailable")?;
        let overflow=text("/proc/sys/kernel/overflowuid").context("Worker overflow UID unavailable")?.parse::<u32>()?;
        let observed=worker_owner(&map,owner,uid(),overflow)?;
        let p=Self::load(directory,observed)?;
        ensure!(p.raw_sha==expected_sha,"Worker policy differs from controller-admitted bytes");
        Ok(p)
    }
    pub fn load(directory: &Path, owner: u32) -> Result<Self> {
        owned(directory,owner,true)?;
        let raw=read(&directory.join("policy.json"),owner,16384)?;
        let v:Value=serde_json::from_slice(&raw)?;
        let mut fields=vec!["schema","revision","enabled","host_uid","runtime_uid","state_directory","artifact_sha256","templates","gpu_uuid","service"];
        if v["schema"]=="omc-resource-owner-policy/2" { fields.push("kv_services"); }
        if v["schema"]=="omc-resource-owner-policy/3" { fields.push("kv_registry"); }
        ensure!(exact(&v,&fields)
            && [json!("omc-resource-owner-policy/1"),json!("omc-resource-owner-policy/2"),json!("omc-resource-owner-policy/3")].contains(&v["schema"]) && v["enabled"].is_boolean()
            && v["revision"].as_u64().is_some_and(|n|n>0&&n<(1u64<<53)),"Owner policy schema");
        ensure!(uid()>0 && v["runtime_uid"]==uid() && hex_sha(string(&v,"artifact_sha256")?) && string(&v,"artifact_sha256")?==code_sha()?,"Owner runtime/artifact identity mismatch");
        let state=Path::new(string(&v,"state_directory")?); owned(state,uid(),true)?;
        ensure!(state.metadata()?.permissions().readonly()==false,"State unavailable");
        let templates=v["templates"].as_array().context("Owner templates")?;
        ensure!(!templates.is_empty() && templates.len()<=6 && templates.iter().all(|t|[json!(DELL),json!(DGX),json!(CORPUS),json!(PROPOSAL),json!(KV),json!(KV_DOCUMENT)].contains(t)),"Owner template allowlist");
        let host=string(&v,"host_uid")?;
        ensure!(!host.is_empty() && host.len()<=128 && string(&v,"gpu_uuid")?.starts_with("GPU-"),"Owner host/device identity");
        if v["schema"]=="omc-resource-owner-policy/3"{
            ensure!(host=="host:dgx"&&v["kv_registry"]=="kv-services","KV registry owner identity");
            owned(&directory.join("kv-services"),owner,true)?;
        }
        if templates.contains(&json!(DELL)) {ensure!(host=="host:delltower-precision-7960" && v["gpu_uuid"]==DELL_UUID && templates==&vec![json!(DELL)],"Fixed Dell owner identity");}
        if templates.iter().any(kv_template) {
            ensure!(host=="host:dgx" && [json!("omc-resource-owner-policy/2"),json!("omc-resource-owner-policy/3")].contains(&v["schema"]), "KV profile requires its DGX owner policy");
            if v["schema"]=="omc-resource-owner-policy/3" {
                ensure!(v["kv_registry"]=="kv-services","Fixed KV registry required");
                owned(&directory.join("kv-services"),owner,true)?;
            }else{
            let services=v["kv_services"].as_object().context("KV services required")?;
            ensure!(services.len()==2 && services.contains_key("baseline") && services.contains_key("disk"), "Exact comparison profiles required");
            for (mode,service) in services { super::kv::validate_profile(service,mode)?; }
            ensure!(services["baseline"]["container_id"]!=services["disk"]["container_id"], "Separate comparison containers required");
            }
        } else if v["schema"]=="omc-resource-owner-policy/2" {
            ensure!(v["kv_services"].as_object().is_some_and(|s|s.is_empty()), "Unenrolled KV profiles rejected");
        }
        let public=read(&directory.join("dw.pub.der"),owner,44)?;
        ensure!(public.len()==44&&public[..12]==hex::decode("302a300506032b6570032100")?,"Ed25519 owner key required");
        Ok(Self{value:v,directory:directory.to_path_buf(),owner,raw_sha:sha(&raw),public})
    }
    pub fn state(&self)->Result<PathBuf>{Ok(PathBuf::from(string(&self.value,"state_directory")?))}
    pub fn unchanged(&self)->Result<()> {
        let other=Self::load(&self.directory,self.owner)?;
        ensure!(other.raw_sha==self.raw_sha&&other.public==self.public,"Owner policy changed");Ok(())
    }
    pub fn verify(&self, envelope:&Value)->Result<(Value,String)> {
        ensure!(exact(envelope,&["schema","request_hex","signature_hex"])&&envelope["schema"]=="omc-resource-signed-request/1","Signed request schema");
        let encoded=string(envelope,"request_hex")?;
        ensure!(encoded.len()<=RPC_LIMIT*2,"Signed request bound");
        let raw=hex::decode(encoded)?;let sig=hex::decode(string(envelope,"signature_hex")?)?;
        let key=ed25519::PublicKey::try_from_bytes(&self.public[12..])?;
        ensure!(sig.len()==64&&key.verify(&raw,&sig),"DW signature invalid");
        let r:Value=serde_json::from_slice(&raw)?;
        ensure!(exact(&r,&["schema","host_uid","artifact_sha256","action","payload","nonce","issued_at","expires_at"])
            && r["schema"]=="omc-resource-request/1"&&r["host_uid"]==self.value["host_uid"]
            &&r["artifact_sha256"]==self.value["artifact_sha256"]&&r["payload"].is_object()
            &&hex_sha(string(&r,"nonce")?),"Request target/schema mismatch");
        let action=string(&r,"action")?;
        ensure!(["observe","capabilities","start","status","cancel","diagnostic"].contains(&action),"Action is not registered");
        let from=r["issued_at"].as_u64().context("Request issued time")?;
        let until=r["expires_at"].as_u64().context("Request expiry")?;let now=epoch()?;
        ensure!(until>from&&until-from<=30&&from as f64<=now+5.0&&now<until as f64,"Request expired or invalid time");
        // Owner revocation prevents new starts; cancellation/reconciliation stay reachable.
        ensure!(self.value["enabled"]==true||!["start","diagnostic"].contains(&action),"Owner revoked new work");
        self.consume_nonce(string(&r,"nonce")?,until)?;
        Ok((r,sha(&raw)))
    }
    fn consume_nonce(&self,nonce:&str,expires:u64)->Result<()> {
        let root=self.state()?; let _lock=lock(&root.join("rpc.lock"))?;
        let dir=root.join("nonces");
        if !dir.exists(){fs::create_dir(&dir)?;}
        owned(&dir,uid(),true)?;
        let now=epoch()? as u64;let mut count=0;
        for row in fs::read_dir(&dir)?.take(2049) {
            let path=row?.path();count+=1;
            ensure!(count<=2048,"Nonce store capacity exceeded");
            let name=path.file_name().and_then(|s|s.to_str()).context("Nonce name")?;
            let (time,old_nonce)=name.split_once('-').context("Nonce record")?;
            let time:u64=time.parse()?;ensure!(hex_sha(old_nonce),"Nonce record invalid");
            owned(&path,uid(),false)?;
            if old_nonce==nonce {anyhow::bail!("Request nonce already consumed");}
            if time.saturating_add(5)<now{fs::remove_file(path)?;}
        }
        let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).open(dir.join(format!("{expires}-{nonce}")))?;
        file.write_all(b"consumed\n")?;file.sync_all()?;
        fs::File::open(dir)?.sync_all()?;Ok(())
    }
}

fn worker_owner(raw:&str,owner:u32,runtime:u32,overflow:u32)->Result<u32>{
    let rows:Vec<Vec<u64>>=raw.lines().map(|line|line.split_whitespace().map(str::parse).collect()).collect::<std::result::Result<_,_>>()?;
    ensure!(!rows.is_empty()&&rows.iter().all(|r|r.len()==3&&r[2]>0),"Worker UID map invalid");
    for row in &rows{
        let outside=owner as u64;
        if outside>=row[1]&&outside-row[1]<row[2]{return Ok(u32::try_from(row[0]+outside-row[1])?);}
    }
    ensure!(owner==0&&runtime>0&&runtime!=overflow&&rows==vec![vec![runtime as u64,runtime as u64,1]],"Unrecognized worker UID namespace");
    Ok(overflow)
}

#[cfg(test)]mod tests{
    use super::*;
    #[test]fn worker_root_projection_requires_exact_self_namespace(){
        assert_eq!(worker_owner("0 0 4294967295",0,994,65534).unwrap(),0);
        assert_eq!(worker_owner("994 994 1",0,994,65534).unwrap(),65534);
        assert_eq!(worker_owner("1001 1001 1",1001,1001,65534).unwrap(),1001);
        assert!(worker_owner("0 994 1",0,994,65534).is_err());
        assert!(worker_owner("994 994 1\n1001 1001 1",0,994,65534).is_err());
        assert!(worker_owner("994 994 1",1001,994,65534).is_err());
    }
}
