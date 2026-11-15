use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs::{self, File, OpenOptions}, io::{Read, Write}, os::{fd::AsRawFd,
    unix::fs::{MetadataExt, OpenOptionsExt}}, path::{Path, PathBuf}, process::{Command, Stdio},
    time::{SystemTime, UNIX_EPOCH}};

// Records contain both the pinned spec and its receipt, including escaped JSONL.
pub const LIMIT: usize = 8 * 1024 * 1024;
pub const RPC_LIMIT: usize = 4 * 1024 * 1024;
pub const DELL: &str = "dell-gpu-buffer-audit/v1";
pub const DGX: &str = "gpu-buffer-audit/v1";
pub const CORPUS: &str = "dgx-research-corpus-audit/v1";
pub const PROPOSAL: &str = "omc-placement-proposal/v1";
pub const KV: &str = "omc-kv-cache-audit/v1";
pub const KV_DOCUMENT: &str = "omc-kv-document-review/v1";
pub fn kv_template(value:&Value)->bool {value.as_str().is_some_and(|s|[KV,KV_DOCUMENT].contains(&s))}
pub const DELL_UUID: &str = "GPU-e54c7484-3b1a-371e-e788-58d818401825";
pub fn uid() -> u32 { unsafe { libc::getuid() } }
pub fn epoch() -> Result<f64> { Ok(SystemTime::now().duration_since(UNIX_EPOCH)?.as_secs_f64()) }
pub fn timestamp() -> Result<String> {
    let seconds = epoch()? as libc::time_t;
    let mut tm: libc::tm = unsafe { std::mem::zeroed() };
    ensure!(!unsafe { libc::gmtime_r(&seconds, &mut tm) }.is_null(), "UTC clock unavailable");
    Ok(format!("{:04}-{:02}-{:02}T{:02}:{:02}:{:02}+00:00", tm.tm_year+1900, tm.tm_mon+1, tm.tm_mday, tm.tm_hour, tm.tm_min, tm.tm_sec))
}
pub fn sha(raw: &[u8]) -> String { hex::encode(Sha256::digest(raw)) }
pub fn canonical(v: &Value, ascii: bool) -> Result<Vec<u8>> {
    let text = serde_json::to_string(v)?;
    if !ascii { return Ok(text.into_bytes()); }
    let mut result = String::new();
    for c in text.chars() {
        if c.is_ascii() { result.push(c); }
        else { for u in c.encode_utf16(&mut [0;2]).iter() { result.push_str(&format!("\\u{:04x}", u)); } }
    }
    Ok(result.into_bytes())
}
pub fn digest(v: &Value) -> Result<String> { Ok(sha(&canonical(v, true)?)) }
pub fn string<'a>(v: &'a Value, key: &str) -> Result<&'a str> { v[key].as_str().with_context(|| format!("Missing string {key}")) }
pub fn exact(v: &Value, keys: &[&str]) -> bool {
    v.as_object().is_some_and(|m| m.len() == keys.len() && keys.iter().all(|k| m.contains_key(*k)))
}
pub fn hex_sha(s: &str) -> bool { s.len()==64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)) }
pub fn run_id(s: &str) -> bool {
    !s.is_empty() && s.len()<=64 && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b"_.-".contains(&b))
}
pub fn limits() -> Value { json!({"memory_max_bytes":1073741824u64,"memory_high_bytes":805306368,
    "memory_swap_max_bytes":0,"cpu_quota_percent":100,"tasks_max":16,"runtime_max_seconds":30}) }
pub fn limits_for(template: &str) -> Value {
    let mut value=limits();
    if [KV,KV_DOCUMENT].contains(&template) { value["runtime_max_seconds"]=json!(90);value["memory_max_bytes"]=json!(268435456);value["memory_high_bytes"]=json!(201326592); }
    value
}
pub fn text(path: impl AsRef<Path>) -> Option<String> { fs::read_to_string(path).ok().map(|x|x.trim().to_string()) }
pub fn boot() -> Result<String> { text("/proc/sys/kernel/random/boot_id").context("Boot identity unavailable") }
pub fn own_cgroup() -> Result<String> {
    text("/proc/self/cgroup").and_then(|s| s.lines().find_map(|l|l.strip_prefix("0::").map(str::to_owned))).context("cgroup v2 unavailable")
}
pub fn cgroup(path: &str, name: &str) -> PathBuf { Path::new("/sys/fs/cgroup").join(path.trim_start_matches('/')).join(name) }
pub fn direct(path: &Path) -> Result<()> {
    ensure!(path.is_absolute() && path.components().all(|x| !matches!(x,std::path::Component::ParentDir))
        && path.canonicalize()? == path && !path.symlink_metadata()?.file_type().is_symlink(), "Direct owner path required"); Ok(())
}
pub fn owned(path: &Path, owner: u32, directory: bool) -> Result<()> {
    direct(path)?;
    let m = path.symlink_metadata()?;
    ensure!(m.uid()==owner && m.mode() & 0o022 == 0
        && if directory {m.is_dir()} else {m.is_file() && m.nlink()==1}, "Owner file permissions invalid"); Ok(())
}
pub fn read(path: &Path, owner: u32, limit: usize) -> Result<Vec<u8>> {
    owned(path, owner, false)?;
    let mut f = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    let before = f.metadata()?;
    ensure!(before.uid()==owner && before.mode() & 0o022==0 && before.is_file() && before.nlink()==1 && before.len()<=limit as u64, "Owner file invalid");
    let mut raw=Vec::new(); (&mut f).take(limit as u64+1).read_to_end(&mut raw)?;
    for after in [f.metadata()?,path.symlink_metadata()?] {
        ensure!((before.dev(),before.ino(),before.len(),before.mtime_nsec(),before.ctime_nsec(),before.mtime(),before.ctime())
            ==(after.dev(),after.ino(),after.len(),after.mtime_nsec(),after.ctime_nsec(),after.mtime(),after.ctime()), "Owner file changed");
    }
    ensure!(raw.len()<=limit,"Owner file bound"); Ok(raw)
}
pub fn lock(path: &Path) -> Result<File> {
    owned(path.parent().context("Lock parent")?,uid(),true)?;
    let f=OpenOptions::new().read(true).write(true).create(true).mode(0o600)
        .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    owned(path,uid(),false)?;
    ensure!(f.metadata()?.ino()==path.metadata()?.ino(),"Lock changed");
    ensure!(unsafe{libc::flock(f.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}==0,"Owner state busy"); Ok(f)
}
pub fn atomic(path: &Path, value: &Value) -> Result<()> {
    owned(path.parent().context("State parent")?,uid(),true)?;
    if path.symlink_metadata().is_ok() { owned(path,uid(),false)?; }
    let tmp=path.with_extension(format!("{}.tmp",std::process::id()));
    let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp)?;
    let result=(||->Result<()> { f.write_all(&canonical(value,true)?)?;f.write_all(b"\n")?;f.sync_all()?;
        fs::rename(&tmp,path)?;File::open(path.parent().unwrap())?.sync_all()?;Ok(()) })();
    let _=fs::remove_file(tmp);result
}
pub fn load(path: &Path) -> Result<Value> { Ok(serde_json::from_slice(&read(path,uid(),LIMIT)?)?) }
pub fn exe() -> Result<PathBuf> { Ok(fs::canonicalize("/proc/self/exe")?) }
pub fn code_sha() -> Result<String> { Ok(sha(&fs::read(exe()?)?)) }

/// Fixed executable/argument calls only. No shell and no caller-provided command.
/// Independent bounded readers drain stdout/stderr; timeout bounds the child group.
pub fn command(args: &[String], seconds: u64, stdin: Option<&[u8]>) -> Result<(i32,String,String)> {
    ensure!(!args.is_empty() && args[0].starts_with('/'),"Fixed absolute executable required");
    let mut c=Command::new("/usr/bin/timeout");
    c.args(["--signal=TERM","--kill-after=1", &seconds.to_string()]).args(args)
        .env_clear().env("PATH","/usr/bin:/bin").env("LANG","C.UTF-8")
        .env("XDG_RUNTIME_DIR",format!("/run/user/{}",uid()))
        .env("DBUS_SESSION_BUS_ADDRESS",format!("unix:path=/run/user/{}/bus",uid()))
        .stdin(if stdin.is_some(){Stdio::piped()}else{Stdio::null()}).stdout(Stdio::piped()).stderr(Stdio::piped());
    let mut child=c.spawn()?;
    // Input is at most 2 MiB. All called programs consume input before responding.
    if let Some(raw)=stdin { child.stdin.take().context("Child stdin")?.write_all(raw)?; }
    let stdout=child.stdout.take().unwrap(); let stderr=child.stderr.take().unwrap();
    let out=std::thread::spawn(move || {let mut b=Vec::new();let r=stdout.take(LIMIT as u64+1).read_to_end(&mut b);(r,b)});
    let err=std::thread::spawn(move || {let mut b=Vec::new();let r=stderr.take(65537).read_to_end(&mut b);(r,b)});
    let status=child.wait()?;
    let (ro,bo)=out.join().map_err(|_|anyhow::anyhow!("Output reader failed"))?;
    let (re,be)=err.join().map_err(|_|anyhow::anyhow!("Error reader failed"))?;ro?;re?;
    ensure!(bo.len()<=LIMIT && be.len()<=65536,"Child output bound");
    Ok((status.code().unwrap_or(255),String::from_utf8(bo)?,String::from_utf8(be)?))
}
pub fn call(args: &[&str], seconds: u64) -> Result<(i32,String,String)> { command(&args.iter().map(|s|s.to_string()).collect::<Vec<_>>(),seconds,None) }

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn python_canonical_unicode() { assert_eq!(String::from_utf8(canonical(&json!({"z":"질의😀","a":1}),true).unwrap()).unwrap(),r#"{"a":1,"z":"\uc9c8\uc758\ud83d\ude00"}"#); }
    #[test] fn reject_path_shaped_ids() { for id in ["../escape","UPPER","a/b","","-a","a\n"] {assert!(!run_id(id));} assert!(run_id("native-canary-01")); }
}
