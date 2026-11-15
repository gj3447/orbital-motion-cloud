//! One explicit immutable blob, one allowlisted peer, one bounded process.
//! stdout is JSON for identity/serve and raw verified bytes for fetch.
use anyhow::{bail, ensure, Context, Result};
use async_trait::async_trait;
use clap::{Parser, Subcommand};
use futures::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, StreamExt};
use libp2p::{
    allow_block_list, connection_limits, identity, multiaddr::Protocol, noise,
    request_response::{self, Codec, Message, ProtocolSupport},
    swarm::{NetworkBehaviour, SwarmEvent},
    tcp, yamux, Multiaddr, PeerId, StreamProtocol, SwarmBuilder,
};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    time::Duration,
};

const MAX_BYTES: usize = 4 * 1024 * 1024;
mod data_boundary;
const PROTOCOL: StreamProtocol = StreamProtocol::new("/omc/immutable-blob/1");

#[derive(Parser)]
#[command(about = "Bounded OMC libp2p blob transport (TCP + Noise + yamux)")]
struct Args {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    Keygen { #[arg(long)] identity: PathBuf },
    PeerId { #[arg(long)] identity: PathBuf },
    Serve {
        #[arg(long)] identity: PathBuf,
        #[arg(long)] allow_peer: PeerId,
        #[arg(long, default_value = "/ip4/127.0.0.1/tcp/0")] listen: Multiaddr,
        #[arg(long)] sha256: String,
        #[arg(long)] size: usize,
        #[arg(long, default_value = "60", value_parser = clap::value_parser!(u64).range(1..=3600))] timeout: u64,
        #[arg(long, default_value = "1", value_parser = clap::value_parser!(u32).range(1..=32))] max_transfers: u32,
    },
    Fetch {
        #[arg(long)] identity: PathBuf,
        #[arg(long)] peer: PeerId,
        #[arg(long)] address: Multiaddr,
        #[arg(long)] sha256: String,
        #[arg(long)] size: usize,
        #[arg(long, default_value = "30", value_parser = clap::value_parser!(u64).range(1..=300))] timeout: u64,
    },
}

#[derive(Clone, Default)]
struct BlobCodec;

fn invalid(message: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, message)
}

// Require EOF as well as the fixed frame size; appended and truncated bytes fail.
async fn eof<T: AsyncRead + Unpin>(io: &mut T) -> io::Result<()> {
    let mut extra = [0; 1];
    if io.read(&mut extra).await? != 0 {
        return Err(invalid("trailing frame bytes"));
    }
    Ok(())
}

#[async_trait]
impl Codec for BlobCodec {
    type Protocol = StreamProtocol;
    type Request = [u8; 32];
    type Response = Vec<u8>;

    async fn read_request<T>(&mut self, _: &StreamProtocol, io: &mut T) -> io::Result<[u8; 32]>
    where T: AsyncRead + Unpin + Send {
        let mut hash = [0; 32];
        io.read_exact(&mut hash).await?;
        eof(io).await?;
        Ok(hash)
    }

    async fn read_response<T>(&mut self, _: &StreamProtocol, io: &mut T) -> io::Result<Vec<u8>>
    where T: AsyncRead + Unpin + Send {
        let mut prefix = [0; 4];
        io.read_exact(&mut prefix).await?;
        let size = u32::from_be_bytes(prefix) as usize;
        if size == 0 || size > MAX_BYTES {
            return Err(invalid("response outside 1..4 MiB bound"));
        }
        let mut data = vec![0; size];
        io.read_exact(&mut data).await?;
        eof(io).await?;
        Ok(data)
    }

    async fn write_request<T>(&mut self, _: &StreamProtocol, io: &mut T, hash: [u8; 32]) -> io::Result<()>
    where T: AsyncWrite + Unpin + Send {
        io.write_all(&hash).await?;
        io.close().await
    }

    async fn write_response<T>(&mut self, _: &StreamProtocol, io: &mut T, data: Vec<u8>) -> io::Result<()>
    where T: AsyncWrite + Unpin + Send {
        if data.is_empty() || data.len() > MAX_BYTES {
            return Err(invalid("response outside 1..4 MiB bound"));
        }
        io.write_all(&(data.len() as u32).to_be_bytes()).await?;
        io.write_all(&data).await?;
        io.close().await
    }
}

#[derive(NetworkBehaviour)]
struct Behaviour {
    allow: allow_block_list::Behaviour<allow_block_list::AllowedPeers>,
    limits: connection_limits::Behaviour,
    blobs: request_response::Behaviour<BlobCodec>,
}

fn swarm(key: identity::Keypair, peer: PeerId, support: ProtocolSupport, timeout: u64) -> Result<libp2p::Swarm<Behaviour>> {
    let mut allow = allow_block_list::Behaviour::default();
    allow.allow_peer(peer);
    let limits = connection_limits::ConnectionLimits::default()
        .with_max_pending_incoming(Some(2))
        .with_max_pending_outgoing(Some(1))
        .with_max_established(Some(1))
        .with_max_established_per_peer(Some(1));
    Ok(SwarmBuilder::with_existing_identity(key)
        .with_tokio()
        .with_tcp(tcp::Config::default().nodelay(true), noise::Config::new, yamux::Config::default)?
        .with_behaviour(|_| Behaviour {
            allow,
            limits: connection_limits::Behaviour::new(limits),
            blobs: request_response::Behaviour::with_codec(BlobCodec, [(PROTOCOL, support)],
                request_response::Config::default()
                    .with_request_timeout(Duration::from_secs(timeout))
                    .with_max_concurrent_streams(1)),
        })?
        .with_swarm_config(|c| c.with_idle_connection_timeout(Duration::from_secs(timeout)))
        .build())
}

fn direct_path(path: &Path) -> Result<()> {
    ensure!(path.is_absolute(), "identity path must be absolute");
    let parent = path.parent().context("identity needs parent directory")?;
    ensure!(parent.canonicalize()? == parent, "identity parent must be direct, without symlinks");
    ensure!(path.file_name().is_some(), "identity filename required");
    Ok(())
}

fn read_key(path: &Path) -> Result<identity::Keypair> {
    direct_path(path)?;
    let file = OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(path)?;
    let info = file.metadata()?;
    ensure!(info.is_file() && info.len() <= 4096, "invalid identity file");
    ensure!(info.permissions().mode() & 0o077 == 0, "identity file must be private (0600)");
    let mut data = Vec::new();
    file.take(4097).read_to_end(&mut data)?;
    ensure!(data.len() <= 4096, "identity exceeds bound");
    Ok(identity::Keypair::from_protobuf_encoding(&data)?)
}

fn check_blob(data: &[u8], hash: &[u8; 32], size: usize) -> Result<()> {
    ensure!(size > 0 && size <= MAX_BYTES && data.len() == size, "blob size mismatch or outside bound");
    ensure!(Sha256::digest(data).as_slice() == hash, "blob SHA-256 mismatch");
    Ok(())
}

fn hash_pin(value: &str, size: usize) -> Result<[u8; 32]> {
    ensure!(size > 0 && size <= MAX_BYTES, "blob must be 1..4 MiB");
    ensure!(value.len() == 64 && value.bytes().all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c)), "SHA-256 must be lowercase hex");
    Ok(hex::decode(value)?.try_into().map_err(|_| anyhow::anyhow!("invalid SHA-256"))?)
}

fn address_pin(address: &Multiaddr, peer: Option<PeerId>) -> Result<()> {
    let parts: Vec<_> = address.iter().collect();
    ensure!(matches!(parts.first(), Some(Protocol::Ip4(_)) | Some(Protocol::Ip6(_))) &&
        matches!(parts.get(1), Some(Protocol::Tcp(_))), "explicit IP/TCP address required");
    match (parts.get(2), peer) {
        (None, _) => ensure!(parts.len() == 2, "unexpected address parts"),
        (Some(Protocol::P2p(found)), Some(expected)) => ensure!(parts.len() == 3 && *found == expected, "address/peer mismatch"),
        _ => bail!("unexpected address parts"),
    }
    Ok(())
}

fn json(value: serde_json::Value) -> Result<()> {
    println!("{value}");
    io::stdout().flush()?;
    Ok(())
}

async fn execute(command: Command) -> Result<()> {
    match command {
        Command::Keygen { identity: path } => {
            direct_path(&path)?;
            let key = identity::Keypair::generate_ed25519();
            let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&path)?;
            file.write_all(&key.to_protobuf_encoding()?)?;
            file.sync_all()?;
            fs::File::open(path.parent().unwrap())?.sync_all()?;
            json(serde_json::json!({"peer_id": key.public().to_peer_id().to_string()}))
        }
        Command::PeerId { identity } => json(serde_json::json!({"peer_id": read_key(&identity)?.public().to_peer_id().to_string()})),
        Command::Serve { identity, allow_peer, listen, sha256, size, timeout, max_transfers } => {
            let hash = hash_pin(&sha256, size)?;
            address_pin(&listen, None)?;
            let mut data = Vec::new();
            io::stdin().take((MAX_BYTES + 1) as u64).read_to_end(&mut data)?;
            check_blob(&data, &hash, size)?;
            let loopback=match listen.iter().next(){Some(Protocol::Ip4(ip))=>ip.is_loopback(),Some(Protocol::Ip6(ip))=>ip.is_loopback(),_=>false};
            if !loopback {data_boundary::corpus(&data).context("Off-host transport accepts document data only; source archives stay on DW")?;}
            let mut swarm = swarm(read_key(&identity)?, allow_peer, ProtocolSupport::Inbound, timeout)?;
            let peer = *swarm.local_peer_id();
            swarm.listen_on(listen)?;
            tokio::time::timeout(Duration::from_secs(timeout), async {
                let mut sent = 0;
                loop {
                    match swarm.select_next_some().await {
                        SwarmEvent::NewListenAddr { address, .. } => json(serde_json::json!({
                            "status": "LISTENING", "peer_id": peer.to_string(),
                            "address": address.with(Protocol::P2p(peer)).to_string(), "sha256": sha256, "size_bytes": size
                        }))?,
                        SwarmEvent::Behaviour(BehaviourEvent::Blobs(request_response::Event::Message {
                            peer, message: Message::Request { request, channel, .. }, ..
                        })) => {
                            if peer == allow_peer && request == hash {
                                let _ = swarm.behaviour_mut().blobs.send_response(channel, data.clone());
                            } // Dropping a wrong-hash channel fails the request without exposing bytes.
                        }
                        SwarmEvent::Behaviour(BehaviourEvent::Blobs(request_response::Event::ResponseSent { .. })) => {
                            sent += 1;
                            if sent >= max_transfers { return Ok(()); }
                        }
                        SwarmEvent::ListenerError { error, .. } => bail!("listener failed: {error}"),
                        _ => {}
                    }
                }
            }).await.context("provider lifetime exceeded")?
        }
        Command::Fetch { identity, peer, address, sha256, size, timeout } => {
            let hash = hash_pin(&sha256, size)?;
            address_pin(&address, Some(peer))?;
            let mut swarm = swarm(read_key(&identity)?, peer, ProtocolSupport::Outbound, timeout)?;
            swarm.add_peer_address(peer, address);
            let request = swarm.behaviour_mut().blobs.send_request(&peer, hash);
            let bytes = tokio::time::timeout(Duration::from_secs(timeout), async {
                loop {
                    match swarm.select_next_some().await {
                        SwarmEvent::Behaviour(BehaviourEvent::Blobs(request_response::Event::Message {
                            peer: source, message: Message::Response { request_id, response }, ..
                        })) if source == peer && request_id == request => {
                            check_blob(&response, &hash, size)?;
                            return Ok::<_, anyhow::Error>(response);
                        }
                        SwarmEvent::Behaviour(BehaviourEvent::Blobs(request_response::Event::OutboundFailure { request_id, error, .. }))
                            if request_id == request => bail!("transfer failed: {error}"),
                        _ => {}
                    }
                }
            }).await.context("fetch deadline exceeded")??;
            io::stdout().write_all(&bytes)?;
            io::stdout().flush()?;
            Ok(())
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() {
    if let Err(error) = execute(Args::parse().command).await {
        eprintln!("omc-p2p: {error:#}");
        std::process::exit(2);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use futures::io::Cursor;

    #[tokio::test]
    async fn rejects_oversize_truncated_and_appended_frames() {
        let mut codec = BlobCodec;
        for raw in [0u32.to_be_bytes().to_vec(), ((MAX_BYTES + 1) as u32).to_be_bytes().to_vec(),
                    vec![0, 0, 0, 2, 1], vec![0, 0, 0, 1, 1, 2]] {
            assert!(codec.read_response(&PROTOCOL, &mut Cursor::new(raw)).await.is_err());
        }
        for raw in [vec![0; 31], vec![0; 33]] {
            assert!(codec.read_request(&PROTOCOL, &mut Cursor::new(raw)).await.is_err());
        }
    }

    #[tokio::test]
    async fn exact_boundary_frame_round_trips() {
        let mut codec = BlobCodec;
        let data = vec![42; MAX_BYTES];
        let mut encoded = Cursor::new(Vec::new());
        codec.write_response(&PROTOCOL, &mut encoded, data.clone()).await.unwrap();
        encoded.set_position(0);
        assert_eq!(codec.read_response(&PROTOCOL, &mut encoded).await.unwrap(), data);
    }

    #[test]
    fn digest_and_size_are_both_required() {
        let data = b"source bytes";
        let hash: [u8; 32] = Sha256::digest(data).into();
        assert!(check_blob(data, &hash, data.len()).is_ok());
        assert!(check_blob(b"source byteS", &hash, data.len()).is_err());
        assert!(check_blob(data, &hash, data.len() + 1).is_err());
    }
}
