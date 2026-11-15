# 입운구 P2P 입력 전송

후속 [HSWM 상태 전달 연구](P2P_HSWM_RESEARCH.md)는 이 전송 경로로 기존 연구 그래프와 출처를 옮기고, 수신 측의 native replay 및 의미 계약 검사를 수행한다.

2026-10-18 구현. [적용안](P2P_OMC_INTEGRATION.md)의 첫 전송 경로를 기존 CPU corpus workload에 연결한다. `python3 cli.py p2p run`은 입력을 수신하고 검증한 뒤 기존 `rebalance_workload.run`을 호출한다. 예약·실행·재시도·결과 수락의 owner는 기존 broker다.

```mermaid
flowchart LR
    A[신뢰한 workload 선언과 Peer ID] --> C[P2P 수신]
    B[허용한 peer의 불변 파일] -->|TCP / Noise / yamux| C
    C --> D[크기·SHA-256·출처·맥락 검증]
    D --> E[로컬 경로에 작업 묶음 연결]
    E --> F[기존 owner 예약·실행]
    F --> G[기존 consume 결과 검증]
```

## 구현 범위

- [Rust sidecar](../native/p2p-transfer/src/main.rs): `libp2p = 0.56.0`, 전이 의존성은 [Cargo.lock](../native/p2p-transfer/Cargo.lock)에 고정. [해당 버전 API](https://docs.rs/libp2p/0.56.0/libp2p/struct.SwarmBuilder.html)와 [request-response codec 계약](https://raw.githubusercontent.com/libp2p/rust-libp2p/libp2p-v0.56.0/protocols/request-response/src/codec.rs)을 사용한다.
- [Python adapter](../scripts/p2p_transfer.py): 안전한 파일 읽기, 수신 바이트 재검증, 충돌 없는 파일 게시, 원래 workload 선언 검증과 로컬 경로 연결.
- TCP + Noise 인증·암호화 + yamux. 송신자는 명시한 Peer ID 하나만 허용하고, 수신자는 지정한 서버 Peer ID를 확인한다. 개인키는 별도 0600 파일에 저장한다.
- `/omc/immutable-blob/1` 요청은 SHA-256 32바이트, 응답은 big-endian u32 크기와 원문 바이트다. 0바이트, 4 MiB 초과, 잘린 프레임, 추가 바이트를 거부한다. 별도 서명 형식이나 CID 호환 프로토콜은 아니다.
- 기본 listener는 loopback이다. IP/TCP 주소를 명시해 LAN에서 사용할 수 있다. 서버 수명 기본 60초·최대 3600초, 성공 전송 기본 1회·최대 32회, 수신 제한 기본 30초·최대 300초. 연결은 확립 1개, 대기 inbound 2개/outbound 1개, 요청 스트림 1개로 제한한다.
- 전송 전체를 4 MiB 이하 메모리에 받은 뒤 검증하고, 0600 임시 파일을 fsync한 다음 hard link로 최종 경로에 게시한다. 출력 디렉터리는 미리 존재해야 한다. 충돌한 기존 파일은 보존한다. 임시 파일과 최종 경로가 같은 파일시스템에 있어야 한다.
- 같은 바이트가 이미 있으면 `CACHE_VERIFIED`로 재사용한다. 이 경우 이번 호출에서 peer 인증을 수행했다는 주장은 하지 않는다. 부분 전송 재개는 지원하지 않는다.

## 빌드

Linux/Unix, Rust/Cargo와 Python 3가 필요하다. dev-01에서는 관리되는 bulk 작업 공간을 사용한다. 아래 명령은 저장된 lockfile을 바꾸지 않고 빌드하고, 실행 파일만 무시되는 `.local/bin`에 설치한다.

```sh
proxmox-scratch run omc-p2p-build --timeout 900 --max-bytes 4294967296 -- \
  sh -c 'cargo build --locked --manifest-path native/p2p-transfer/Cargo.toml -j 2 && install -D -m 755 "$CARGO_TARGET_DIR/debug/omc-p2p" .local/bin/omc-p2p'
python3 cli.py p2p --help
```

다른 바이너리는 `python3 cli.py p2p --binary /absolute/path/omc-p2p …`로 지정한다. 로컬 실행 파일과 workload 선언은 신뢰하는 운영자가 관리해야 한다. 공개 peer가 건넨 해시나 작업 선언을 신뢰할 근거는 이 전송 계층에서 만들지 않는다.

## 두 기기 사이 파일 전송

각 기기에서 private 디렉터리와 키를 한 번 만든다. 기존 키 파일을 덮어쓰지 않는다. 출력되는 `peer_id`만 상대에게 전달한다.

```sh
mkdir -m 700 -p .local/p2p
python3 cli.py p2p keygen --identity .local/p2p/node.key
python3 cli.py p2p peer-id --identity .local/p2p/node.key
```

송신 기기에서 전송할 파일과 수신자의 Peer ID를 지정한다. `SENDER_LAN_IP`, `RECEIVER_PEER_ID`와 경로는 해당 환경의 실제 값으로 바꾼다.

```sh
python3 cli.py p2p serve --identity .local/p2p/node.key \
  --allow-peer RECEIVER_PEER_ID --input /absolute/path/input.jsonl \
  --listen /ip4/SENDER_LAN_IP/tcp/4001 --timeout 120
```

`LISTENING` JSON의 address·sha256·size_bytes와 서버 Peer ID를 확인한다. 수신 기기에서는 신뢰한 선언의 해시·크기를 입력한다. 출력 경로는 현재 기기의 경로다.

```sh
python3 cli.py p2p fetch --identity .local/p2p/node.key \
  --peer SENDER_PEER_ID --address /ip4/SENDER_LAN_IP/tcp/4001/p2p/SENDER_PEER_ID \
  --sha256 EXPECTED_SHA256 --size EXPECTED_BYTES --out .local/p2p/received.jsonl
```

불변 결과 artifact도 `serve`/`fetch`로 옮길 수 있다. 전송 성공은 작업 결과 수락을 뜻하지 않는다. 결과의 정확성과 owner 실행 증거는 기존 `consume`으로 확인해야 한다.

## 기존 workload와 연결

기존 `scripts.rebalance_corpus prepare`가 만든 선언을 사용한다. 송신 측 input 경로가 수신 기기에 없어도 된다. 선언을 신뢰한 경로로 전달한 후 아래처럼 수신과 작업 제출을 이어 실행한다.

```sh
python3 cli.py p2p run --identity .local/p2p/node.key \
  --peer SENDER_PEER_ID --address /ip4/SENDER_LAN_IP/tcp/4001/p2p/SENDER_PEER_ID \
  --bundle /absolute/path/original-bundle.json \
  --input-out .local/p2p/corpus.jsonl --bundle-out .local/p2p/bound-bundle.json \
  --owner /absolute/path/shared-owner \
  --operation .local/p2p/workload-operation.json --key p2p-corpus-001
```

`stage`는 위 명령에서 `--owner`, `--operation`, `--key`를 제외하고 로컬 묶음 생성까지 실행한다. `run`은 기존 데이터 모드와 등록 template을 그대로 사용한다. 원격 inline template의 1 MiB 제한도 유지한다. source UID/URI, 문서 SHA-256, expected result와 semantic context는 원래 선언과 같은 값이어야 한다. 수신 파일 경로와 그에 따른 bundle digest만 새로 계산한다.

재시도에는 같은 original bundle·출력 경로·operation·key를 사용한다. 완전히 받은 로컬 사본이 있으면 서버가 꺼져도 기존 owner의 동일 작업 조회·재조정 경로로 진행한다. 작업 결과를 검증할 때는 **bound-bundle.json**과 owner가 반환한 작업 JSON을 `scripts/rebalance_workload.py consume`에 전달한다. 원래 송신 경로의 bundle을 사용하지 않는다.

## 검증과 한계

2026-10-18 dev-01에서 Rust 1.97.1로 빌드하고 Rust codec/integrity 테스트 **3개**, 아래 Python 통합·회귀 테스트 **93개**를 모두 통과했다. Python 93개에는 실제 libp2p 프로세스 테스트 8개와 staging 테스트 9개가 포함된다. 실행 바이너리는 `.local/bin/omc-p2p`에 설치했다. 빌드·테스트는 4 GiB bulk 예산의 관리 작업 안에서 완료했고 테스트 provider는 모두 종료했다.

재현 명령:

```sh
proxmox-scratch run omc-p2p-check --timeout 300 --max-bytes 4294967296 -- \
  cargo test --locked --manifest-path native/p2p-transfer/Cargo.toml -j 2
OMC_P2P_BINARY="$PWD/.local/bin/omc-p2p" PYTHONPATH=tests:. python3 -m unittest \
  test_p2p_transfer test_rebalance_corpus test_rebalance_workload_run \
  test_rebalance_workload_evidence test_rebalance_remote_corpus_evidence \
  test_rebalance_broker test_rebalance_runtime
```

`OMC_P2P_BINARY`가 없으면 실제 네트워크 프로세스 테스트는 명시적으로 skip된다. 테스트는 loopback 두 프로세스에서 일반 파일·4 MiB 경계, 허용하지 않은 client, 잘못된 server ID·hash·size, provider 종료, 사본 재사용, 원래 경로 없는 bundle 연결을 확인한다. owner 실행 호출은 이 통합 테스트에서 mock이며 기존 broker/runtime 회귀 테스트로 예약·재시도 계약을 확인한다.

WAN/NAT hole punching, relay, DHT·gossip 발견, 여러 기기의 성능 비교, iroh 비교, 실제 owner 자원 예약을 동반한 작업 실행은 이번 검증 범위 밖이다. 토큰·블록체인 정산, 공개 자원 광고, GPU 분산 실행은 아직 구현하지 않았다. 이 구현으로 성능 우위나 공개 네트워크 운영 준비를 주장하지 않는다.
