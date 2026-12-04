# 작업에 비밀 건네기

2026-12-03 · SECONDARY_AI 구현·관측. 사용자의 "되는것은 싹다 되게 해줘봐봐"를 적용했다.
API 키 같은 비밀을 작업에 건넬 때 **명령줄·환경변수·체인에 비밀을 두지 않고**, 지정한 작업자 키로만
풀리는 봉투를 작업 입력(stdin)으로 보낸다. 허가와 철회는 로컬 EVM의 `SecretGrant` 계약에 남긴다.
근거 문헌과 설계 대안은 [인역강 연구 `omc-crypto-secret-delivery`](../../THE_GREAT_FLOW/data/research-organization/omc-crypto-secret-delivery-20261203/HOW_TO.md)에 있다.

## 사용

```sh
# 작업자(비밀을 받을 계정)에서 한 번: 복호 전용 키를 만든다. 개인키는 0600 파일에만 있다.
python3 cli.py secret keygen --key ~/.omc-secret/key

# 관리 세션에서 한 번: 수신자와 권한 영역을 등록하고, 작업자가 고정할 발신자 공개키를 확인한다.
python3 cli.py secret recipient add --name dev-01-a --public-key 04… --authority DW
python3 cli.py secret sender

# 건넬 때: 체인에 허가를 기록한 뒤 봉투를 출력한다. 비밀은 소유자 전용(0600) 파일에서 읽는다.
python3 cli.py secret seal --secret-file /run/user/1000/token --to dev-01-a \
  --job hoh-check-12 --ttl 600 --purpose "HOH 검사에서 API 호출" > envelope.json

# 작업자에서: 검사·복호 후 명령을 실행한다. 비밀은 OMC_SECRET_FD가 가리키는 봉인된 memfd로만 간다.
python3 cli.py secret open --key ~/.omc-secret/key --sender 04… -- program arg < envelope.json

# 체인에 닿지 않는 작업자에게는 봉투에 "방금 ACTIVE였다"는 서명된 상태를 붙여 보낸다(최대 300초 유효).
python3 cli.py secret packet --envelope envelope.json > packet.json
python3 cli.py secret open --key ~/.omc-secret/key --sender 04… --no-chain -- program arg < packet.json

python3 cli.py secret show <grant_id>      # ACTIVE / EXPIRED / REVOKED / MISSING
python3 cli.py secret revoke <grant_id> --reason "작업 취소"
python3 cli.py secret log                  # 허가·철회 사건을 체인 순서로
```

봉투는 암호문이라 기존 실행 경로의 작업 입력으로 그대로 보낼 수 있다. `ailab-batch`처럼 stdin만 넘어가는
경로에서는 `--stdin workload-data`로 등록한 프로그램의 argv를 `secret open … -- <원래 프로그램>`으로 두고
봉투나 패킷을 `--input`으로 준다. 체인에 닿지 않는 호스트의 `open --no-chain`은 발신자가 서명한 상태가
없거나 오래됐으면 거절한다. 철회·만료된 허가에는 관리 세션이 상태를 서명하지 않으므로, 이 경로에서 철회는
이미 발급한 상태의 유효 시간(기본 120초)이 지나면 효력을 갖는다.

비밀 파일의 권한 영역은 옆의 `<파일>.authority`(내용 `DW` 또는 `METAHUMO`, 0600)에서 읽고, 없으면 DW로 본다.
다른 권한 영역의 수신자에게 보내려면 `--decision records/…`가 필요하고, 그 기록은 수신자 이름을 담고 있어야
하며 SHA-256이 봉투 헤더에 들어간다.

작업자 키 교체: 새 키를 `keygen`으로 만들고 `recipient remove` 후 새 공개키로 `recipient add` 한다. 옛 키로
봉인된 봉투는 새 키로 열리지 않으므로 다시 봉인한다. 작업자 키는 백업하지 않는다(잃으면 새로 만든다).
허가자 키 `.local/secret/chain/granter.key`를 잃으면 그 체인의 허가를 더 만들거나 철회할 수 없다.

## 무엇을 검사하나

| 단계 | 거절하는 경우 |
|---|---|
| `seal` | 목적 없음. 다른 권한 영역의 수신자에게 보내는데 `records/` 아래 결정 기록이 없거나 그 기록이 수신자를 명시하지 않음([헌법 제1조](OMC_CONSTITUTION.md#authority)). 체인 허가 기록 실패 |
| `open` | 다른 수신자 키. 고정한 발신자가 아니거나 서명 불일치. 헤더·암호문 변조. 만료. 체인의 허가가 ACTIVE가 아니거나 조건(허가자·수신자·작업·만료·커밋)이 봉투와 다름. `--no-chain`인데 서명된 상태가 없거나 오래됨. 같은 작업자에서 두 번째 개봉. 실행할 명령이 없음(허가를 쓰기 전에 확인) |
| `packet` | 봉투가 이 허가자의 서명이 아님. 체인의 허가가 ACTIVE가 아니거나 조건이 봉투와 다름 |
| 체인 | 허가자 키가 아닌 철회, 같은 ID의 다른 조건 재허가, 24시간 초과 만료 |

체인에는 허가자·수신자 주소, 작업 ID 해시, 만료 시각, 솔트를 섞은 비밀 커밋만 올라간다. 비밀과 암호문은
올라가지 않는다. 수신자 키는 EVM 주소를 갖지만 복호에만 쓰고 서명하지 않는다(한 키 한 용도).

## 확인한 것과 남은 것

`python3 -m unittest tests.test_secret_envelope`의 18개가 통과한다. 그중 3개는 실제 로컬 EVM(Anvil)에서
허가→개봉→철회→거절, 만료, 허가자 키 불일치를 확인한다. 2026-12-03 dev-01에서 합성 값으로 실제 CLI를
한 번 돌려 개봉, 재개봉 거절, 철회 후 거절, 결정 없는 METAHUMO 수신자 거절을 관측했다.

같은 날 DW 권한의 개인 장비(`windows-metahumo`의 WSL `OMC-CI`, Python 3.12.3, cryptography 41.0.7)로
합성 값을 SSH stdin으로 실제 원격 전달했다. 키는 원격에서 만들었다. 관측한 것:

| 원격에 보낸 것 | 결과 |
|---|---|
| 패킷(봉투 + 서명된 ACTIVE 상태) | 개봉. 자식이 읽은 값의 SHA-256이 보낸 값과 일치 (`ACTIVE_BY_SIGNED_STATUS`) |
| 상태 없는 봉투 | 거절 (`A signed grant status is required`) |
| 철회 뒤, 철회 전에 받아 둔 5초짜리 상태의 패킷 | 거절 (`Grant status is stale`). 관리 세션은 철회된 허가의 상태 서명을 거절 (`Grant is REVOKED`) |
| 만료된 봉투 + 일부러 새로 서명한 상태 | 거절 (`Envelope expired`) |
| 같은 봉투 재개봉, 헤더를 바꾼 봉투 (첫 실험) | 거절. 원격의 어떤 프로세스 명령줄에도 값이 없었다 |

실험 뒤 원격 키·파일과 수신자 등록을 지웠다. 각 한 번씩의 실행이고 SSH를 직접 썼다.

`launch` 등록 프로그램 경로: dev-01에 등록한 `secret-open-sha256`에 패킷을 `--input`으로 주어 실행했다
(`launch-secret-003-6`, SUCCEEDED). scratch 소유자의 관리 슬롯 안에서 개봉기가 `ACTIVE_BY_SIGNED_STATUS`로
열었고 자식이 출력한 SHA-256이 보낸 합성 값과 같았다. 그 전 세 번의 실행(`launch-secret-001`, `-002`, 기존
`sha256-stdin` 대조 실행)은 소유자의 입장 단계에서 끝났다: NFS 전체 계수(`du`)가 90초를 넘긴
`INVENTORY_TIMEOUT`, 이어서 다른 작업이 RAM 예산을 다 쓴 `ram-reserve` 대기였다. 둘 다 이 기능과 무관한
소유자 입장 조건이며, 풀릴 때까지 `launch plan`을 다시 조회한 뒤 실행했다.

원격 cluster 노드(`windows-metahumo-wsl` 등)는 설치된 `cluster_job.py`의 고정 작업만 실행한다
(`launch register`가 `Installed cluster profile`로 거절). 거기서 `launch`로 비밀을 건네려면 개봉 작업을 넣은
실행기 판본을 릴리스해야 하며 아직 하지 않았다.

2026-12-03에 구현자와 독립된 검토 에이전트가 코드를 읽고 반례를 실행했다. 수신자 한정 복호, 발신자 고정,
변조·만료·재생 거절을 깨는 결함은 찾지 못했고, 권한 영역 자기 신고, 체인 없는 경로의 조건 미대조, 명령 오타의
허가 소진, 필드 타입 미검사를 지적해 모두 고쳤다. 이것은 외부 전문가의 보안 감사가 아니다.

- **호스트 관리자는 막지 못한다.** 복호된 비밀은 그 호스트의 root와 같은 UID 프로세스가 읽을 수 있다.
  회사 장비·공개 참여자에게 건네는 일은 이 기능만으로 안전해지지 않으며 격리 실행(TEE)이 필요하다.
- **철회는 이미 풀린 비밀을 되돌리지 못한다.** 철회와 만료는 아직 안 열린 봉투만 막는다. 유출이 의심되면
  비밀 자체를 교체해야 한다.
- **체인은 dev-01 한 곳의 단일 운영자 개발용 EVM이다.** 상태는 `.local/secret/chain/`에 있고 명령마다
  떴다가 내려간다. 여러 당사자가 서로를 검증하는 효과는 아직 없고, 지금은 서명된 허가 기록부 역할이다.
  MHC 체인으로 옮기는 일은 MHC 소유 작업이다.
- 암호화는 표준 부품(secp256k1 ECDH, HKDF-SHA256, ChaCha20-Poly1305, ECDSA)의 조합이며 RFC 9180의 등록된
  suite가 아니다. 외부 전문가의 보안 감사는 받지 않았다.
- 권한 영역 표식과 수신자의 권한 영역은 여전히 관리 세션이 적는 값이다. 실수를 막는 장치이고, 관리 세션
  자체가 속이려 들면 막지 못한다.
- DW `private` 실행 경로(root가 설치한 격리 작업자)에는 연결하지 않았다. 그 작업자는 네트워크와 외부
  라이브러리가 없어 개봉기를 돌릴 수 없고, 설치 판본 교체는 root 작업이다. dev-01 안에서는 `private run`이
  이미 입력을 봉인된 memfd로 넘기므로 같은 장비의 격리 작업에는 그 경로를 쓰면 된다.
- 실제 자격(진짜 API 키)으로는 돌리지 않았다. 회사(METAHUMO) 장비로는 보내지 않았다.

## 남은 문제 조회

남은 문제는 [문제 그래프](../graph/secret-delivery-problems.jsonld)에 막힘·진단·해결 경로·단계로 들어 있다.
개발 계획 그래프의 어휘와 SHACL 규칙을 그대로 쓰고, 소유자·에이전트·정의 요소는 그 그래프의 UID를 참조한다.

```sh
python3 cli.py secret problems             # 열린 막힘마다: 다음에 움직일 주체, 단계 상태, 해소 조건
python3 cli.py secret problems query user  # 사용자 결정을 기다리는 단계 (other-owner, now, resolved, mhc-owned, undecided)
python3 cli.py secret problems check       # 구조·SHACL·질의 정답·원문 바이트. cli.py check에도 포함된다
```

그래프의 상태는 기록한 날의 값이다. 단계가 풀리면 그 근거를 `SourceArtifact`로 추가하고 단계의
`stepState`와 `proof`, 질의의 `expectedIds`를 함께 고친다. 검사는 기록의 일관성을 볼 뿐 현재 상태를 다시
읽지 않는다. 2026-12-04 기준 열린 막힘은 셋이다: 원격 노드의 `launch` 전달(D02 실행기 교체 대기), 실제 자격
(사용자 결정 대기), 호스트 관리자(조회한 DW 장비 세 대에 격리 실행 하드웨어 없음). 같은 날 둘을 풀었다.
공유 체크아웃 뒤처짐은 다른 세션의 미커밋 작업을 `.local/checkout-leveling-20261204/`에 보존한 뒤 파일별 3자
병합으로 로컬 추가분을 남기고 원격에 맞췄다. MHC 체인 이전은 아래와 같다.

### MHC 시장 체인 위의 허가 기록 (2026-12-04)

`OMC_SECRET_CHAIN=mhc`이면 `secret`의 봉인·개봉·철회가 metahumocoin의 `tools/secret_grant.mjs`를 쓴다. 그 도구는
이 저장소의 `contracts/SecretGrant.sol`을 시장 알파 체인(`AlphaCompute`와 같은 상태, chain id 31337)에 배치하고
원문 해시를 고정한다. 허가의 작업 ID는 작업 이름의 SHA-256이고 시장의 예치 작업 ID와 같은 값이라, 허가 조회가
그 작업의 예치 상태(`escrow_job`)를 함께 돌려준다. 예치가 없으면 `MISSING`으로 나온다.

관측: 합성 값을 `mhc-joint-001` 작업으로 봉인하고 같은 ID로 시장 예치를 넣은 뒤 개봉했다. 자식이 읽은 해시가
보낸 값과 같았고, 조회는 허가 `ACTIVE`와 예치 `FUNDED`를 함께 돌려줬으며, 철회 뒤 재개봉은 거절됐다.
`tests/test_secret_envelope.py`의 `MhcChainTests`가 기존 체인 테스트 전부를 이 체인에서 다시 실행한다.

한계: 기본값은 입운구 체인(`local`)이다. 상태 디렉터리는 입운구의 `.local/secret/mhc-chain`이고 MHC 조정기
(`market_alpha.py`)가 관리하는 시장 상태에는 연결하지 않았다. 두 체인 모두 로컬 개발 체인이며 발행된 MHC가 아니다.
예치가 없는 작업에도 허가는 기록된다. 예치를 허가의 조건으로 삼을지는 정하지 않았다.

## 결정 (2026-12-03)

사용자가 "정해줄거 정해줘봐봐"로 맡겼고 아래는 Claude가 정한 운영 기본값이다(SECONDARY_AI). 사용자가 바꿀 수 있다.

- **DW 비밀은 DTD의 Vaultwarden에 두지 않는다.** DTD는 METAHUMO 권한 호스트이고 헌법 제1조는 DW의 키가
  결정 없이 METAHUMO로 가지 않는다고 정한다. 거기 올리는 Vaultwarden에는 회사 작업의 비밀만 둔다.
  Vaultwarden은 사람용 보관소이고 작업 전달 API가 없으므로 작업에는 이 문서의 `secret` 경로를 쓴다.
- **연구 저장소는 GitHub 비공개 저장소로 둔다.** 기존 연구 홈들과 같은 방식이다.
- **다음 전달 대상은 DW 장비부터.** 회사 장비·공개 참여자는 격리 실행과 D07 결정 뒤로 미룬다.
- EVM 도구(Anvil·solc·ethers)는 형제 `metahumocoin`의 설치본을 쓴다. 없으면 체인 테스트는
  `NOT_HYDRATED`로 건너뛴다.
