# 선택한 HSWM 연구 snapshot 읽기

기존 측정에서 `CACHE_VERIFIED`는 파일 무결성을 뜻했고, 캐시의 현재 사용 여부를 결정하지 않았다. `python3 cli.py snapshot select|revoke|read`는 로컬 연구 질의에 선택 판본·철회·만료 검사를 연결한다. 구현은 [p2p_hswm_receiver.py](../scripts/p2p_hswm_receiver.py), 실제 질의는 [p2p_hswm_read.mjs](../scripts/p2p_hswm_read.mjs)가 담당한다. 기존 전송기와 고정 연구 원문은 변경하지 않았다.

`selection.json`의 독자는 수신기의 `read`다. 전송 영수증은 현재 선택을 표현하지 않으므로, 사용자가 지정한 별도 비공개 디렉터리에 현재 선택 하나만 보관한다. 이 디렉터리는 현재 OS 사용자 소유이며 group/other 권한이 없어야 한다. 파일·부모 심볼릭 링크와 selection 파일의 hard link를 거절한다. 송신 archive에서 selection을 가져오지 않는다.

`select`는 신뢰하는 경로로 받은 archive SHA-256·크기, 정확한 `bundle/content.json` 바이트의 SHA-256, 공급 peer ID를 고정한다. 처음 `--expected-revision 0`으로 생성하면 revision 1이다. 선택 변경과 `revoke`는 현재 revision이 일치할 때만 다음 revision을 기록한다. 같은 파일을 다시 선택해도 revision이 증가하므로 이전 read 요청은 재사용할 수 없다. TTL은 기본 900초, 최대 3,600초다.

`read`는 다음 순서로 동작한다.

1. 현재 선택 revision·SELECTED 상태·만료를 확인한다.
2. 선택한 archive를 새로 받거나 캐시에서 읽고, 동일한 SHA-256·크기를 확인한다.
3. 새 임시 디렉터리에서 선택한 모델·전체 파일 목록을 확인한다. 수신된 source를 대상으로 기존 native journal replay, 출처·역할·authority 검사, SHACL과 원래 질의의 정답 검사를 실행한다.
4. 모델에 등록된 질의 ID의 실제 결과를 계산한다. 임의 SPARQL이나 원격 쿼리를 받지 않는다.
5. 임시 파일 정리를 마친 뒤 현재 선택·revision·만료를 다시 확인한다. 검증 중 철회나 재선택이 발생했으면 결과를 반환하지 않는다.

최종 검사는 짧은 공유 lock 안에서 수행한다. 변경은 배타 lock을 쓰고 충돌은 `BLOCKED`로 끝나므로 같은 expected revision으로 재시도한다. 최종 검사 시점이 read의 순서상 기준점이다. 그 이후의 철회는 이미 반환한 자료를 회수하거나 캐시를 지우지 않는다. 캐시 hit는 여전히 `peer_authenticated_this_call: false`이며, 새 native 검증과 현재 선택 검사를 생략하지 않는다.

이 제어는 **로컬 사용자 소유 연구 snapshot 질의에만** 적용된다. 같은 OS 계정의 직접 파일 접근, selection 파일의 수동 되돌리기, 다른 기존 CLI를 차단하는 보안 경계가 아니다. 선택 디렉터리와 로컬 runtime은 신뢰 기반이다. 기존 v1 선택은 `remote_use_authority: NOT_CONNECTED`다. 아래의 owner 연결 v2를 사용해도 `execution_authority: NOT_CONNECTED`를 유지한다. 책임 owner UID·peer ID·해시로 원격 사용 허가를 추정하지 않으며, live HSWM 게시·정본 활성화·작업 실행을 하지 않는다.

사용 예시는 신뢰하는 입력값을 환경 변수로 지정한 뒤 실행한다. 부모 디렉터리는 미리 존재해야 한다. `$OMC_MODEL_SHA`는 예쁘게 정렬한 JSON이나 원본 그래프 파일이 아니라 archive 내부 `bundle/content.json`의 정확한 바이트 해시다.

```sh
python3 cli.py snapshot select --selection-dir .local/receiver-selection \
  --expected-revision 0 --archive-sha256 "$OMC_ARCHIVE_SHA" \
  --size-bytes "$OMC_ARCHIVE_BYTES" --model-sha256 "$OMC_MODEL_SHA" \
  --peer-id "$OMC_PROVIDER_PEER" --ttl-seconds 900

python3 cli.py snapshot read --selection-dir .local/receiver-selection \
  --expected-revision 1 --archive .local/received-snapshot.zip \
  --question "$OMC_QUESTION_ID" --identity .local/receiver.key \
  --address "$OMC_PROVIDER_ADDRESS"

# 완전 수신된 캐시는 identity/address 없이도 동일한 검사를 거쳐 읽는다.
python3 cli.py snapshot read --selection-dir .local/receiver-selection \
  --expected-revision 1 --archive .local/received-snapshot.zip \
  --question "$OMC_QUESTION_ID"

python3 cli.py snapshot revoke --selection-dir .local/receiver-selection \
  --expected-revision 1
```

임시 해제는 `$TMPDIR`을 따른다. 반복 실행 시 앞선 측정에서 확인한 NFS 파일 비용을 피하려면 관리 실행기의 bounded memory scratch를 사용한다. 영속 archive와 selection은 scratch 밖에 보관한다.

검증 명령은 아래와 같다. 기본 실행은 선택/철회 경계 테스트를 수행하며, 실제 전송 테스트는 수화된 연구 원문·빌드된 libp2p 바이너리·기존 HSWM native runtime이 필요하다. 이를 켠 실행은 의존성이 없을 때 성공으로 건너뛰지 않고 실패한다.

```sh
python3 -m unittest tests.test_p2p_hswm_receiver -v
proxmox-scratch run omc-snapshot-receiver-check --timeout 180 \
  --max-bytes 67108864 --memory-bytes 33554432 -- sh -c \
  'test -n "$STORAGE_MEMORY_TMPDIR" && exec env TMPDIR="$STORAGE_MEMORY_TMPDIR" OMC_SNAPSHOT_INTEGRATION=1 python3 -m unittest tests.test_p2p_hswm_receiver -v'
```

2026-10-18 최종 실행에서 **16개 테스트가 모두 통과**했다(14개 경계 테스트 + 2개 실제 native 통합 테스트). 실제 libp2p loopback 전송, 35원자 native replay와 질의, 서버 종료 후 CLI 캐시 읽기, 철회 후 차단, archive 해시를 새로 고정한 내부 출처 변조 거절을 확인했다. 관리 실행 `4880f6ff42144a5e809f506192dfec6f`는 exit 0으로 종료했고 임시 메모리 공간은 제거됐다. 이는 회귀 검증이며 WAN 성능·원격 권한 철회·학습 효능 실험이 아니다.

## 디멘션 워커와 METAHUMO의 배포·질의 권한 — 2026-10-19

사용자 원문은 “일단 소스코드는 디멘션 워커만 가지고 있어야하는데”다. 아래 표는 이 요청에 대한 **OMC 구현 설계(SECONDARY_AI)**이며, 캐릭터 정체성이나 전역 KG 권한을 새로 확정하지 않는다.

| 자산·동작 | 디멘션 워커 | METAHUMO |
|---|---|---|
| OMC 소스, Git 이력, 빌드 문맥, 서명 개인키 | 보관·수정·빌드·서명 | 배포 대상에서 제외 |
| 배포물 | 검증한 네이티브 바이너리·명세 서명 | 미리 신뢰한 공개키로 검증 |
| 질의 요청 | 정확한 snapshot·질의·nonce·기한에 서명 | 로컬 허가와 일치해야 승인 |
| 로컬 자원·정책 | 요청 가능 | owner가 허가·거절·철회 |
| 관리자 권한·임의 코드 실행 | 역할 이름으로 부여되지 않음 | 이 endpoint에서 제공하지 않음 |
| 원문 포함 HSWM 연구 archive | 내부 검증·질의 | 새 배포 경로로 전달 불가 |

현재 구현 범위는 **snapshot 질의 판정기와 해당 배포 경로**다. 실행 조건은 `유효한 DW 서명 AND 현재 METAHUMO 로컬 허가`다. GPU 작업 실행은 기존 broker 계약으로 남아 있으며 이 질의 허가로 실행 권한을 얻지 않는다.

### 소스를 보내지 않는 실행 경로

원격 판정기는 [Rust 바이너리](../native/p2p-transfer/src/bin/omc-snapshot-owner.rs)다. Python owner는 DW 내부의 참조 구현으로만 남긴다. [SSH adapter](../scripts/p2p_snapshot_authority.py)는 `python -c`, 스크립트 전송, 원격 compile/exec를 사용하지 않고 설치된 네이티브 파일의 `check`만 호출한다. 바이너리는 자기 SHA-256·소유자·파일 권한을 확인한다.

[배포기](../deploy/install_snapshot_binary.py)는 [release 검증기](../scripts/p2p_release.py)를 통해 다음 **세 파일만** 허용한다: `omc-snapshot-owner`, `release.json`, `release.sig`. ELF64 헤더·지원 아키텍처·정확한 크기·해시·Ed25519 서명을 검사한다. 추가 소스, Git, Dockerfile, 개인키, 임의 archive를 끼워 넣으면 전송 전에 거절한다. METAHUMO에서도 서명과 모든 전송 바이트의 해시를 확인한 후 실행 권한을 준다. 신뢰 공개키는 배포물에서 자동 채택하지 않고 owner가 별도로 선택한 키와 일치해야 한다.

이 검사는 승인된 DW 빌드를 신뢰한다. ELF 안에 자료를 의도적으로 숨기는 악성 빌드를 판별하거나 바이너리 역분석을 막는 보장은 아니다. 알고리즘 자체까지 숨겨야 하면 해당 계산을 DW에 남겨야 한다.

기존 `install_dell_owner.py` 및 `install_dgx_proposer.py`의 Python 원격 전송 진입점은 `SOURCE_TRANSFER_DISABLED`로 차단했다. Dell의 기존 inline Python 검사·관리 설정 경로도 해당 전송 진입점에서 차단된다. 로컬 자료 조회 함수와 과거 시험 자료는 남겨 두었다. 기존 P2P 연구 archive는 원문을 포함하므로 DW 내부 연구 도구로만 사용한다. 범용 SSH·파일 접근 전체를 이 애플리케이션이 통제하는 것은 아니다.

### 두 주체의 허가

DW는 수명이 최대 30초인 `/2` 요청에 Ed25519로 서명한다. 요청 필드는 scope, snapshot 핀, 질의 ID, nonce, 단계, 발행·만료 시각으로 고정한다. 임의 command·source·role·사용자 주장 필드는 거절한다. 공개키는 **METAHUMO 정책 디렉터리의 `dw.pub.der`**로 고정하며, 요청자가 다른 키 경로를 골라 우회할 수 없다.

METAHUMO의 `policy.json`은 별도 owner 소유다. native `admit`는 정확한 정책 JSON을 `--policy-hex`로 받고, `revoke`는 현재 revision과 일치할 때만 다음 revision에 철회를 기록한다. 정책은 정확한 snapshot·질의 ID·인증된 OS requester UID와 최대 1시간 기한을 지정한다. 공유 lock, CAS revision, 일반 파일·소유자·권한·심볼릭 링크·hard link 검사와 atomic rename을 사용한다.

DW 수신기는 원문 읽기 전과 결과 공개 전에 매번 새 서명·nonce로 확인한다. 캐시도 동일하다. 거절, 변경, 시간 초과, 만료, 잘못된 서명은 결과 반환을 막는다. 응답은 여전히 `execution_authority: NOT_GRANTED`이며 임의 작업을 실행하지 않는다. 읽기 요청은 부작용이 없어 별도 nonce 소비 원장을 두지 않는다. 향후 작업 실행에는 재실행 방지와 자원 예약·취소 계약이 추가로 필요하다.

시각은 인증된 각 OS 시계를 신뢰하며 5초 오차만 허용한다. 최종 원격 판정과 DW의 결과 공개는 하나의 분산 트랜잭션이 아니다. 이미 반환한 자료는 회수하지 않는다. 별도 계정·강제 SSH 명령·파일 ACL 없이 공유 관리자 계정을 쓰면 의도적 우회를 막는 독립적인 OS 권한 경계가 아니다.

### 빌드·서명·등록

소스와 개인키를 가진 DW에서 빌드하고 서명한다. 현재 검증 대상은 Linux x86_64 Dell이다. 공개키만 별도 인증 경로로 METAHUMO owner에게 전달하고, owner가 정책 디렉터리의 `dw.pub.der`로 채택한다. 정책 디렉터리는 owner 소유 0755, 공개키는 owner 소유 0644로 두고 group/other 쓰기를 허용하지 않는다.

```sh
proxmox-scratch run omc-native-owner-build --timeout 600 --max-bytes 2147483648 -- \
  sh -c 'cargo build --locked --offline --manifest-path native/p2p-transfer/Cargo.toml --bin omc-snapshot-owner -j 2 && install -D -m 755 "$CARGO_TARGET_DIR/debug/omc-snapshot-owner" .local/bin/omc-snapshot-owner && strip .local/bin/omc-snapshot-owner'

python3 deploy/install_snapshot_binary.py keygen --directory .local/dw-signing
python3 deploy/install_snapshot_binary.py release --binary .local/bin/omc-snapshot-owner \
  --key .local/dw-signing/signing.pem --output .local/native-release

python3 deploy/install_snapshot_binary.py install \
  --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD \
  --alias delltower --host-uid host:delltower-precision-7960 \
  --bundle .local/native-release --public-key .local/dw-signing/signing.pub.der \
  --remote-key "$OMC_MH_POLICY_DIR/dw.pub.der" --remote-parent "$OMC_MH_RELEASE_DIR"
```

배포는 하나의 별도 버전 디렉터리를 만들며 서비스나 허가를 자동 활성화하지 않는다. 실제 배포기의 `directory`와 `binary_sha256`으로 아래 등록을 구성한다. 등록 파일은 DW 현재 사용자 소유·mode 0600이어야 한다. `signing_key`만 DW 로컬 경로이고 나머지 파일 경로는 MH 경로다. `/1` 스크립트 등록은 거절하며 자동으로 되돌아가지 않는다. 등록 변경 후에는 선택 revision도 갱신해야 한다.

```json
{
  "schema": "omc-snapshot-owner-ssh/2",
  "ssh_alias": "delltower",
  "binary_path": "/MH_OWNER_RELEASE/omc-snapshot-owner",
  "binary_sha256": "REPLACE_WITH_64_HEX_DIGEST",
  "policy_directory": "/MH_OWNER_POLICY",
  "dw_public_key": "/MH_OWNER_POLICY/dw.pub.der",
  "signing_key": "/DW_PRIVATE/signing.pem",
  "owner_uid": 1001,
  "requester_uid": 1001,
  "timeout_seconds": 10
}
```

```sh
python3 cli.py snapshot select --selection-dir .local/receiver-selection \
  --expected-revision 0 --archive-sha256 "$OMC_ARCHIVE_SHA" \
  --size-bytes "$OMC_ARCHIVE_BYTES" --model-sha256 "$OMC_MODEL_SHA" \
  --peer-id "$OMC_PROVIDER_PEER" --owner-registration .local/owner-registration.json
```

### 적용 범위와 남은 운영 전환

후속 [native resource 전환](NATIVE_RESOURCE_MIGRATION.md)에서 Dell·DGX worker와 production broker를 서명 ELF 및 전용 `omc-worker` 계정으로 전환했다. 실제 GPU·corpus·모델 제안 4종 broker 작업이 성공했고 예약이 해제됐다. 구형 source·backup·bytecode는 DW에 원본을 보존한 후 총 30개 제거했다. 이 실행 경로 전환은 query grant와 독립적이다. 소스를 포함한 snapshot은 DW 내부 loopback 연구 검증용으로 한정하며, 외부 libp2p serving은 검증된 문서 corpus만 받는다. 최신 실행물의 검증과 전체 잔여 경로 상태는 연결된 전환 기록을 따른다.

과거 `/1` 구현의 2026-10-19 DGX 시험은 32개 통과였지만, 임시 Python endpoint를 사용한 역사적 결과다(관리 실행 `e288c87bed024884b11748c5a809a022`). 새 source-only 경계의 근거로 재사용하지 않는다. 새 opt-in 시험은 등록된 Dell METAHUMO에 서명한 바이너리·공개키·정책 데이터만 보내고 실제 35원자 질의, 철회 후 캐시 차단, 질의 중 철회 후 결과 차단을 검사한다. 임시 파일·허가는 정리하며 상시 endpoint를 남기지 않는다.

```sh
proxmox-scratch run omc-native-boundary-check --timeout 240 \
  --max-bytes 67108864 --memory-bytes 33554432 -- sh -c \
  'test -n "$STORAGE_MEMORY_TMPDIR" && exec env TMPDIR="$STORAGE_MEMORY_TMPDIR" OMC_SNAPSHOT_INTEGRATION=1 OMC_SNAPSHOT_REMOTE=1 python3 -m unittest tests.test_p2p_native_release tests.test_p2p_snapshot_authority tests.test_p2p_hswm_receiver tests.test_p2p_snapshot_remote tests.test_install_dell_owner tests.test_install_dgx_proposer -v'
```

2026-10-19 새 경계의 전체 **57개 검사가 통과**했다(관리 실행 `c6a6e5fb16af43bb9ea31731870d6580`, 05:16:53 UTC, exit 0). 실제 Dell에 서명 바이너리만 배포하여 DW 서명·로컬 허가, 35원자 native replay, 철회 후 캐시 차단, 질의 중 철회를 확인했다. 이후 요청자가 공개키 경로를 바꾸는 우회 차단 1개를 추가해 native/crypto 9개와 legacy 배포 차단 17개를 다시 통과했다. 통과한 고유 검사는 총 **58개**다. 원격 시험 디렉터리·테스트 정책·공개키와 로컬 개인 테스트 키는 제거했고, 관리 메모리 scratch도 정리됐다. 운영 상주 endpoint나 영구 허가는 설치하지 않았다.
