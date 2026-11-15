//! Binary-only query admission. No shell, source evaluator, or job execution API.
use anyhow::{ensure, Context, Result};
use clap::{Parser, Subcommand};
use libp2p::identity::ed25519;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs::{self, File, OpenOptions}, io::{Read, Write}, os::{fd::AsRawFd,
    unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt}}, path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH}};

const LIMIT: usize = 16384;
const SCOPE: &str = "OMC_RESEARCH_SNAPSHOT_QUERY";
#[derive(Parser)]
#[command(name = "omc-snapshot-owner", version, about = "Local owner admission for DW-signed snapshot queries only")]
struct Args { #[command(subcommand)] command: Command }
#[derive(Subcommand)]
enum Command {
    Check {
        #[arg(long)] directory: PathBuf,
        #[arg(long)] owner_uid: u32,
        #[arg(long)] expected_sha256: String,
        #[arg(long)] dw_public_key: PathBuf,
        #[arg(long)] request_hex: String,
        #[arg(long)] signature_hex: String,
    },
    Admit {
        #[arg(long)] directory: PathBuf,
        #[arg(long)] expected_revision: u64,
        #[arg(long)] policy_hex: String,
    },
    Revoke {
        #[arg(long)] directory: PathBuf,
        #[arg(long)] expected_revision: u64,
    },
}
fn hash(raw: &[u8]) -> String { hex::encode(Sha256::digest(raw)) }
fn uid() -> u32 { unsafe { libc::getuid() } }
fn now() -> Result<f64> { Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64()) }
fn exact(v: &Value, fields: &[&str]) -> bool {
    v.as_object().is_some_and(|m| m.len() == fields.len() && fields.iter().all(|k| m.contains_key(*k)))
}
fn sha(v: &Value) -> bool {
    v.as_str().is_some_and(|s| s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
}
fn pins(v: &Value) -> bool {
    exact(v, &["archive_sha256", "size_bytes", "model_sha256", "peer_id"])
        && sha(&v["archive_sha256"]) && sha(&v["model_sha256"])
        && v["size_bytes"].as_u64().is_some_and(|n| (1..=4*1024*1024).contains(&n))
        && v["peer_id"].as_str().is_some_and(|s| !s.is_empty() && s.len() <= 128 && s.bytes().all(|b| b.is_ascii_alphanumeric()))
}
fn revision(v: &Value) -> bool { v.as_u64().is_some_and(|n| n > 0 && n < (1u64 << 53)-1) }
fn question(v: &Value) -> bool { v.as_str().is_some_and(|s| !s.is_empty() && s.chars().count() <= 256) }
fn policy(v: &Value) -> Result<()> {
    ensure!(exact(v, &["schema", "scope", "revision", "enabled", "requester_uid", "snapshot", "questions", "not_before", "expires_at"])
        && v["schema"] == "omc-snapshot-owner-policy/1" && v["scope"] == SCOPE, "Owner policy schema");
    ensure!(revision(&v["revision"]) && v["enabled"].is_boolean() && pins(&v["snapshot"])
        && v["requester_uid"].as_u64().is_some_and(|n| n <= u32::MAX as u64), "Policy state invalid");
    let qs = v["questions"].as_array().context("Explicit question IDs required")?;
    ensure!(!qs.is_empty() && qs.len() <= 32 && qs.iter().all(question)
        && qs.iter().enumerate().all(|(i, q)| !qs[..i].contains(q)), "Unique question IDs required");
    let start = v["not_before"].as_u64().context("Policy time")?;
    let end = v["expires_at"].as_u64().context("Policy time")?;
    ensure!(start > 0 && end > start && end - start <= 3600 && end < (1u64 << 53), "Policy lifetime invalid");
    Ok(())
}
fn direct(path: &Path) -> Result<()> {
    ensure!(path.is_absolute() && fs::canonicalize(path)? == path && !fs::symlink_metadata(path)?.file_type().is_symlink(), "Direct owner path required");
    Ok(())
}
fn metadata(m: &fs::Metadata, owner: u32, directory: bool) -> Result<()> {
    ensure!(m.uid() == owner && m.mode() & 0o022 == 0
        && if directory { m.is_dir() } else { m.is_file() && m.nlink() == 1 }, "Owner path permissions invalid");
    Ok(())
}
fn read(path: &Path, owner: u32, limit: usize) -> Result<Vec<u8>> {
    direct(path)?;
    let mut f = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path)?;
    let before = f.metadata()?;
    metadata(&before, owner, false)?;
    ensure!(before.len() <= limit as u64, "File bound");
    let mut bytes = Vec::new();
    (&mut f).take(limit as u64 + 1).read_to_end(&mut bytes)?;
    for after in [f.metadata()?, fs::symlink_metadata(path)?] {
        ensure!((before.dev(), before.ino(), before.len(), before.mtime(), before.mtime_nsec(), before.ctime(), before.ctime_nsec())
            == (after.dev(), after.ino(), after.len(), after.mtime(), after.mtime_nsec(), after.ctime(), after.ctime_nsec()), "Owner file changed");
        metadata(&after, owner, false)?;
    }
    ensure!(bytes.len() <= limit, "File bound");
    Ok(bytes)
}
fn lock(directory: &Path, owner: u32, write: bool) -> Result<File> {
    direct(directory)?;
    metadata(&fs::metadata(directory)?, owner, true)?;
    let path = directory.join(".lock");
    let f = OpenOptions::new().read(true).write(write).create(write).mode(0o644)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(&path)?;
    direct(&path)?;
    metadata(&f.metadata()?, owner, false)?;
    ensure!(f.metadata()?.ino() == fs::metadata(&path)?.ino(), "Owner lock changed");
    ensure!(unsafe { libc::flock(f.as_raw_fd(), (if write { libc::LOCK_EX } else { libc::LOCK_SH }) | libc::LOCK_NB) } == 0, "Owner policy busy");
    Ok(f)
}
fn publish(directory: &Path, value: &Value) -> Result<()> {
    policy(value)?;
    let path = directory.join(format!(".policy-{}", std::process::id()));
    let mut f = OpenOptions::new().write(true).create_new(true).mode(0o644).open(&path)?;
    let result = (|| -> Result<()> {
        f.write_all(&serde_json::to_vec(value)?)?;
        f.write_all(b"\n")?;
        f.sync_all()?;
        fs::rename(&path, directory.join("policy.json"))?;
        File::open(directory)?.sync_all()?;
        Ok(())
    })();
    let _ = fs::remove_file(path);
    result
}
fn decode(s: &str) -> Result<Vec<u8>> {
    ensure!(s.len() <= LIMIT * 2, "Request bound");
    Ok(hex::decode(s)?)
}
fn run() -> Result<Value> {
    match Args::parse().command {
        Command::Check { directory, owner_uid, expected_sha256, dw_public_key, request_hex, signature_hex } => {
            let exe = fs::canonicalize("/proc/self/exe")?;
            ensure!(hash(&read(&exe, owner_uid, 64*1024*1024)?) == expected_sha256, "Owner binary pin mismatch");
            let raw = decode(&request_hex)?;
            let sig = decode(&signature_hex)?;
            ensure!(dw_public_key == directory.join("dw.pub.der"), "DW trust key must be selected by local policy owner");
            let der = read(&dw_public_key, owner_uid, 44)?;
            ensure!(der.len() == 44 && der[..12] == hex::decode("302a300506032b6570032100")?, "Ed25519 SPKI key required");
            let key = ed25519::PublicKey::try_from_bytes(&der[12..])?;
            ensure!(sig.len() == 64 && key.verify(&raw, &sig), "DW signature invalid");
            let req: Value = serde_json::from_slice(&raw)?;
            ensure!(exact(&req, &["schema", "scope", "snapshot", "question", "nonce", "phase", "issued_at", "expires_at"])
                && req["schema"] == "omc-snapshot-use-request/2" && req["scope"] == SCOPE && pins(&req["snapshot"])
                && question(&req["question"]) && sha(&req["nonce"])
                && [json!("BEFORE_READ"), json!("BEFORE_RELEASE")].contains(&req["phase"]), "Use request schema");
            let start = req["issued_at"].as_u64().context("Request time")?;
            let end = req["expires_at"].as_u64().context("Request time")?;
            let _lock = lock(&directory, owner_uid, false)?;
            let policy_raw = read(&directory.join("policy.json"), owner_uid, LIMIT)?;
            let p: Value = serde_json::from_slice(&policy_raw)?;
            policy(&p)?;
            let time = now()?;
            ensure!(end > start && end-start <= 30 && start as f64 <= time+5.0 && time < end as f64, "DW request expired or invalid time");
            let reason = if p["enabled"] == false { Some("REVOKED") }
                else if p["requester_uid"] != uid() { Some("PRINCIPAL_MISMATCH") }
                else if time < p["not_before"].as_f64().unwrap() || time >= p["expires_at"].as_f64().unwrap() { Some("NOT_CURRENT") }
                else if p["snapshot"] != req["snapshot"] { Some("SNAPSHOT_MISMATCH") }
                else if !p["questions"].as_array().unwrap().contains(&req["question"]) { Some("QUESTION_DENIED") }
                else { None };
            Ok(json!({"schema":"omc-snapshot-use-decision/1", "scope":SCOPE,
                "status":if reason.is_some(){"DENY"}else{"ALLOW"}, "reason":reason,
                "request_sha256":hash(&raw), "nonce":req["nonce"], "phase":req["phase"],
                "policy_sha256":hash(&policy_raw), "policy_revision":p["revision"],
                "owner_uid":owner_uid, "requester_uid":uid(), "checked_at":time,
                "expires_at":p["expires_at"], "execution_authority":"NOT_GRANTED"}))
        },
        Command::Admit { directory, expected_revision, policy_hex } => {
            let p: Value = serde_json::from_slice(&decode(&policy_hex)?)?;
            policy(&p)?;
            ensure!(p["revision"].as_u64() == expected_revision.checked_add(1), "Owner policy revision changed");
            if !directory.exists() { fs::create_dir(&directory)?; fs::set_permissions(&directory, fs::Permissions::from_mode(0o755))?; }
            let _lock = lock(&directory, uid(), true)?;
            let path = directory.join("policy.json");
            let current = if path.symlink_metadata().is_ok() {
                let old: Value = serde_json::from_slice(&read(&path, uid(), LIMIT)?)?;
                policy(&old)?; old["revision"].as_u64().unwrap()
            } else { 0 };
            ensure!(current == expected_revision, "Owner policy revision changed");
            publish(&directory, &p)?;
            Ok(p)
        },
        Command::Revoke { directory, expected_revision } => {
            let _lock = lock(&directory, uid(), true)?;
            let mut p: Value = serde_json::from_slice(&read(&directory.join("policy.json"), uid(), LIMIT)?)?;
            policy(&p)?;
            ensure!(p["revision"] == expected_revision, "Owner policy revision changed");
            p["enabled"] = json!(false); p["revision"] = json!(expected_revision+1);
            publish(&directory, &p)?;
            Ok(p)
        }
    }
}
fn main() {
    match run() {
        Ok(v) => println!("{}", v),
        Err(e) => { println!("{}", json!({"status":"DENY", "reason":e.to_string()})); std::process::exit(2); }
    }
}
