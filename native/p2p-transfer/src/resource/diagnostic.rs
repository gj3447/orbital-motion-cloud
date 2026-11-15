//! Source-free equivalents of the bounded DW network diagnostics.
//! A separate root-owned grant fixes the local interface and exact LAN peer.
use super::{common::*,policy::Policy};
use anyhow::{ensure,Context,Result};
use serde_json::{json,Value};
use std::{fs,io::{Read,Write},net::{IpAddr,Ipv4Addr,TcpListener,TcpStream,Shutdown},
    os::fd::FromRawFd,process::{Command,Stdio},time::{Duration,Instant}};

const MAX_BYTES:usize=8*1024*1024;
const SSH_BYTES:usize=1024*1024;

fn grant(p:&Policy)->Result<Value>{
    let v:Value=serde_json::from_slice(&read(&p.directory.join("diagnostics.json"),p.owner,4096)?)?;
    ensure!(exact(&v,&["schema","enabled","host_uid","interface","local_address","peer_address"])
        &&v["schema"]=="omc-native-diagnostics-grant/1"&&v["enabled"]==true
        &&v["host_uid"]==p.value["host_uid"],"Owner diagnostic grant unavailable");
    let interface=string(&v,"interface")?;
    ensure!(!interface.is_empty()&&interface.len()<=32&&interface.bytes().all(|c|c.is_ascii_alphanumeric()||b"_.:-".contains(&c)),"Interface grant invalid");
    for field in ["local_address","peer_address"]{
        let ip:IpAddr=string(&v,field)?.parse()?;
        ensure!(!ip.is_unspecified()&&!ip.is_multicast(),"Exact diagnostic address required");
    }
    ensure!(v["local_address"]!=v["peer_address"],"Distinct diagnostic endpoints required");
    Ok(v)
}
fn bytes(v:&Value)->Result<usize>{let n=v["bytes"].as_u64().context("Payload byte count")?;ensure!(n>0&&n<=MAX_BYTES as u64,"Diagnostic payload bound");Ok(n as usize)}
fn seed(v:&Value)->Result<&str>{let s=string(v,"challenge")?;ensure!(!s.is_empty()&&s.len()<=128&&s.is_ascii(),"Diagnostic challenge bound");Ok(s)}
fn generated(seed:&str,n:usize)->Result<Vec<u8>>{
    // SHAKE-256 matches the previous Python hashlib definition exactly.
    let mut child=Command::new("/usr/bin/openssl").args(["dgst","-shake256","-xoflen",&n.to_string(),"-binary"])
        .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()?;
    child.stdin.take().unwrap().write_all(seed.as_bytes())?;
    let mut raw=Vec::new();child.stdout.take().unwrap().take(n as u64+1).read_to_end(&mut raw)?;
    let status=child.wait()?;ensure!(status.success()&&raw.len()==n,"Native SHAKE-256 generator failed");Ok(raw)
}
fn remaining(deadline:Instant)->Result<Duration>{let t=deadline.checked_duration_since(Instant::now()).context("Diagnostic deadline expired")?;ensure!(!t.is_zero(),"Diagnostic deadline expired");Ok(t)}
fn timeout(s:&TcpStream,deadline:Instant)->Result<()>{let t=remaining(deadline)?;s.set_read_timeout(Some(t))?;s.set_write_timeout(Some(t))?;Ok(())}
fn route(g:&Value)->Result<Value>{
    let ip=if std::path::Path::new("/usr/sbin/ip").exists(){"/usr/sbin/ip"}else{"/usr/bin/ip"};
    let (code,out,_)=call(&[ip,"-j","route","get",string(g,"peer_address")?],2)?;
    ensure!(code==0&&out.len()<=8192,"Diagnostic route unavailable");
    let v:Value=serde_json::from_str(&out)?;let a=v.as_array().context("Diagnostic route rows")?;
    ensure!(a.len()==1&&a[0]["dev"]==g["interface"]&&a[0]["prefsrc"]==g["local_address"],"Owner diagnostic route drift");
    Ok(json!({"interface":a[0]["dev"],"source_address":a[0]["prefsrc"]}))
}
fn sender_socket(local:&str,peer:&str,port:u16,deadline:Instant)->Result<TcpStream>{
    // Exact IPv4 LAN grant only; never choose a wildcard bind or resolve DNS.
    let local:Ipv4Addr=local.parse()?;let peer:Ipv4Addr=peer.parse()?;
    let fd=unsafe{libc::socket(libc::AF_INET,libc::SOCK_STREAM|libc::SOCK_CLOEXEC,0)};
    ensure!(fd>=0,"Diagnostic socket unavailable");let stream=unsafe{TcpStream::from_raw_fd(fd)};
    let address=|ip:Ipv4Addr,port:u16|libc::sockaddr_in{sin_family:libc::AF_INET as u16,sin_port:port.to_be(),sin_addr:libc::in_addr{s_addr:u32::from_ne_bytes(ip.octets())},sin_zero:[0;8]};
    let bind=address(local,0);ensure!(unsafe{libc::bind(fd,&bind as *const _ as *const libc::sockaddr,std::mem::size_of_val(&bind) as u32)}==0,"Diagnostic source bind failed");
    stream.set_nonblocking(true)?;let target=address(peer,port);
    let code=unsafe{libc::connect(fd,&target as *const _ as *const libc::sockaddr,std::mem::size_of_val(&target) as u32)};
    if code!=0{
        ensure!(std::io::Error::last_os_error().raw_os_error()==Some(libc::EINPROGRESS),"Diagnostic connect failed");
        let mut poll=libc::pollfd{fd,events:libc::POLLOUT,revents:0};
        ensure!(unsafe{libc::poll(&mut poll,1,remaining(deadline)?.as_millis().min(i32::MAX as u128) as i32)}>0,"Diagnostic connect deadline");
        ensure!(stream.take_error()?.is_none(),"Diagnostic connect refused");
    }
    stream.set_nonblocking(false)?;timeout(&stream,deadline)?;Ok(stream)
}
pub fn run(p:&Policy,v:&Value,request_sha:&str,nonce:&Value)->Result<Value>{
    let g=grant(p)?;let kind=string(v,"kind")?;
    // RPC process and its native children inherit finite CPU/address-space
    // limits. The owner user slice also bounds aggregate memory/CPU/processes.
    unsafe{
        let memory=libc::rlimit{rlim_cur:128*1024*1024,rlim_max:128*1024*1024};
        let cpu=libc::rlimit{rlim_cur:2,rlim_max:2};
        ensure!(libc::setrlimit(libc::RLIMIT_AS,&memory)==0&&libc::setrlimit(libc::RLIMIT_CPU,&cpu)==0,"Diagnostic resource limits failed");
        libc::alarm(12);
    }
    let before=boot()?;let started=Instant::now();let deadline=started+Duration::from_secs(10);
    let mut result=match kind{
        "counter"=>{
            ensure!(exact(v,&["kind","interface"])&&v["interface"]==g["interface"],"Registered counter interface required");
            let base=format!("/sys/class/net/{}/statistics",string(&g,"interface")?);
            let counter=|name:&str|->Result<u64>{let raw=fs::read(format!("{base}/{name}"))?;ensure!(raw.len()<64&&raw.ends_with(b"\n"),"Counter read bound");Ok(std::str::from_utf8(&raw)?.trim().parse()?)};
            json!({"rx_bytes":counter("rx_bytes")?,"tx_bytes":counter("tx_bytes")?})
        },
        "route"=>{ensure!(exact(v,&["kind","peer_address"])&&v["peer_address"]==g["peer_address"],"Registered route peer required");route(&g)?},
        "ssh_transfer"=>{
            ensure!(exact(v,&["kind","direction","payload_hex"]),"SSH diagnostic fields");
            let d=string(v,"direction")?;ensure!(["dev_to_dgx","dgx_to_dev"].contains(&d),"SSH diagnostic direction");
            let expected=generated(d,SSH_BYTES)?;let encoded=string(v,"payload_hex")?;
            ensure!(encoded.len()==if d=="dev_to_dgx"{SSH_BYTES*2}else{0},"SSH diagnostic payload bound");
            if d=="dev_to_dgx"{ensure!(hex::decode(encoded)?==expected,"SSH diagnostic payload differs");}
            json!({"direction":d,"bytes":SSH_BYTES,"sha256":sha(&expected),"payload_hex":if d=="dgx_to_dev"{hex::encode(&expected)}else{String::new()}})
        },
        "tcp_receive"=>{
            ensure!(exact(v,&["kind","bytes","bind_address","peer_address","challenge"])
                &&v["bind_address"]==g["local_address"]&&v["peer_address"]==g["peer_address"],"Registered listener pair required");
            let n=bytes(v)?;seed(v)?;route(&g)?;
            let listener=TcpListener::bind((string(&g,"local_address")?,0))?;listener.set_nonblocking(true)?;
            println!("{}",json!({"schema":"omc-diagnostic-ready/1","request_sha256":request_sha,"nonce":nonce,
                "port":listener.local_addr()?.port(),"artifact_sha256":code_sha()?}));std::io::stdout().flush()?;
            let (mut stream,peer)=loop{match listener.accept(){Ok(s)=>break s,Err(e) if e.kind()==std::io::ErrorKind::WouldBlock=>{remaining(deadline)?;std::thread::sleep(Duration::from_millis(5));},Err(e)=>return Err(e.into())}};
            ensure!(peer.ip()==string(&g,"peer_address")?.parse::<IpAddr>()?,"Unexpected diagnostic peer");
            let received=Instant::now();let mut raw=vec![0;n];let mut position=0;
            while position<n{timeout(&stream,deadline)?;let read=stream.read(&mut raw[position..])?;ensure!(read>0,"Short diagnostic payload");position+=read;}
            timeout(&stream,deadline)?;let mut extra=[0];ensure!(stream.read(&mut extra)?==0,"Diagnostic payload exceeds bound");
            let elapsed=received.elapsed().as_secs_f64()*1000.0;
            let receipt=json!({"bytes":n,"sha256":sha(&raw)});let ack=format!("{receipt}\n");timeout(&stream,deadline)?;stream.write_all(ack.as_bytes())?;stream.shutdown(Shutdown::Write)?;
            json!({"bytes":n,"sha256":receipt["sha256"],"receiver_stream_elapsed_ms":elapsed})
        },
        "tcp_send"=>{
            ensure!(exact(v,&["kind","bytes","bind_address","peer_address","port","challenge"])
                &&v["bind_address"]==g["local_address"]&&v["peer_address"]==g["peer_address"],"Registered sender pair required");
            let n=bytes(v)?;let challenge=seed(v)?;let port=v["port"].as_u64().context("Diagnostic port")?;
            ensure!((1024..=65535).contains(&port),"Diagnostic ephemeral port required");route(&g)?;
            let sent=Instant::now();let mut stream=sender_socket(string(&g,"local_address")?,string(&g,"peer_address")?,port as u16,deadline)?;
            let raw=generated(challenge,n)?;timeout(&stream,deadline)?;stream.write_all(&raw)?;stream.shutdown(Shutdown::Write)?;
            let mut ack=Vec::new();loop{timeout(&stream,deadline)?;let mut b=[0;4097];let read=stream.read(&mut b)?;if read==0{break;}ack.extend_from_slice(&b[..read]);ensure!(ack.len()<=4096,"Diagnostic ack bound");}
            let ack:Value=serde_json::from_slice(&ack)?;ensure!(ack==json!({"bytes":n,"sha256":sha(&raw)}),"Diagnostic byte/hash receipt differs");
            json!({"bytes":n,"sha256":sha(&raw),"confirmed_completion_elapsed_ms":sent.elapsed().as_secs_f64()*1000.0,"challenge":challenge})
        },
        _=>anyhow::bail!("Unregistered diagnostic kind"),
    };
    remaining(deadline)?;ensure!(boot()?==before,"Diagnostic boot changed");p.unchanged()?;
    ensure!(grant(p)?==g,"Owner diagnostic grant changed");
    result["boot_id"]=json!(before);result["boot_id_after"]=json!(before);result["elapsed_ms"]=json!(started.elapsed().as_secs_f64()*1000.0);
    result["artifact_sha256"]=json!(code_sha()?);Ok(result)
}

#[cfg(test)]mod tests{
    use super::*;
    #[test]fn shake_matches_original_python(){assert_eq!(sha(&generated("dev_to_dgx",SSH_BYTES).unwrap()),"73a61c4c6bd4528e1eaee75e22406c1fd3c904b4b8b7f48ec8aed449364d1c97");}
    #[test]fn bounds_refuse_unknown_sizes_and_challenges(){for n in [0,MAX_BYTES+1]{assert!(bytes(&json!({"bytes":n})).is_err());}assert!(seed(&json!({"challenge":""})).is_err());assert!(seed(&json!({"challenge":"한글"})).is_err());}
}
