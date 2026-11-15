//! Data-only outbound corpus boundary; source snapshots stay on DW loopback.
use anyhow::{ensure,Context,Result};
use serde_json::Value;
use sha2::{Digest,Sha256};
use std::collections::HashSet;

pub fn document_uri(uri:&str)->bool{
    let name=uri.to_ascii_lowercase();
    if !["omc-source:/","urn:","https://","http://"].iter().any(|p|name.starts_with(p)){return false;}
    let path=name.split(['?','#']).next().unwrap_or("");
    let denied_dirs=[".git",".ssh","keys","scripts","native","deploy","tests","node_modules","target","__pycache__"];
    if path.split('/').any(|p|p==".."||denied_dirs.contains(&p)){return false;}
    let base=path.rsplit('/').next().unwrap_or("");
    if ["cargo.toml","cargo.lock","package.json","package-lock.json","dockerfile","makefile"].contains(&base)||base.starts_with(".env"){return false;}
    ![".py",".pyc",".rs",".js",".mjs",".cjs",".ts",".tsx",".jsx",".c",".h",".cpp",".hpp",".go",".java",".sh",".bash",".ps1",".pem",".key",".der",".zip",".tar",".gz",".tgz",".7z",".ipynb"].iter().any(|s|base.ends_with(s))
}
pub fn corpus(raw:&[u8])->Result<()>{
    ensure!(!raw.is_empty()&&raw.len()<=4*1024*1024,"Outbound corpus size bound");
    let text=std::str::from_utf8(raw)?;let mut seen=HashSet::new();let mut count=0;
    for line in text.lines(){
        count+=1;ensure!(count<=128&&!line.is_empty(),"Outbound corpus row bound");
        let row:Value=serde_json::from_str(line)?;let o=row.as_object().context("Outbound corpus row")?;
        ensure!(o.len()==4&&["uid","source_uri","text","sha256"].iter().all(|k|o.contains_key(*k)),"Only explicit document corpus may leave DW");
        let uid=row["uid"].as_str().context("Corpus UID")?;let uri=row["source_uri"].as_str().context("Corpus document URI")?;
        let body=row["text"].as_str().context("Corpus document text")?;
        ensure!(!uid.is_empty()&&uid.len()<=2048&&seen.insert(uid.to_string())&&uri.len()<=4096&&document_uri(uri),"Project source/build/key/archive URI is DW-only");
        ensure!(row["sha256"]==hex::encode(Sha256::digest(body.as_bytes())),"Outbound document digest differs");
    }
    ensure!(count>0,"Outbound corpus empty");Ok(())
}
#[cfg(test)]mod tests{
    use super::*;
    #[test]fn archives_code_keys_and_build_context_are_not_document_data(){
        for uri in ["omc-source:/scripts/a.txt","omc-source:/a.py","https://host/a.rs?download=1","omc-source:/.git/config","urn:key.pem","omc-source:/Cargo.lock","omc-source:/snapshot.zip"]{assert!(!document_uri(uri),"{uri}");}
        assert!(document_uri("omc-source:/docs/research.md"));assert!(document_uri("urn:native:canary"));
        assert!(corpus(b"PK\x03\x04source archive").is_err());assert!(corpus(b"print('private source')").is_err());
        let good=serde_json::json!({"uid":"paper","source_uri":"https://example.org/paper","text":"data","sha256":hex::encode(Sha256::digest(b"data"))});
        assert!(corpus(good.to_string().as_bytes()).is_ok());
    }
}
