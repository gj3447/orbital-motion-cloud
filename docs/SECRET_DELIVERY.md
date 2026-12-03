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

python3 cli.py secret show <grant_id>      # ACTIVE / EXPIRED / REVOKED / MISSING
python3 cli.py secret revoke <grant_id> --reason "작업 취소"
python3 cli.py secret log                  # 허가·철회 사건을 체인 순서로
```

봉투는 암호문이라 기존 실행 경로의 작업 입력으로 그대로 보낼 수 있다. `ailab-batch`처럼 stdin만 넘어가는
경로에서는 `--stdin workload-data`로 등록한 프로그램의 argv를 `secret open … -- <원래 프로그램>`으로 두고
봉투를 `--input`으로 준다. 체인에 닿지 않는 호스트는 `open --no-chain`을 써야 하고, 이때 결과에
`NOT_CHECKED_AT_OPEN`이 찍힌다. **원격 호스트에는 아직 아무것도 설치하지 않았다.**

## 무엇을 검사하나

| 단계 | 거절하는 경우 |
|---|---|
| `seal` | 목적 없음. DW 비밀을 METAHUMO·P2P 수신자에게 보내는데 `records/` 아래 결정 기록이 없음([헌법 제1조](OMC_CONSTITUTION.md#authority)). 체인 허가 기록 실패 |
| `open` | 다른 수신자 키. 고정한 발신자가 아니거나 서명 불일치. 헤더·암호문 변조. 만료. 체인의 허가가 ACTIVE가 아니거나 조건(수신자·작업·만료·커밋)이 봉투와 다름. 같은 작업자에서 두 번째 개봉 |
| 체인 | 허가자 키가 아닌 철회, 같은 ID의 다른 조건 재허가, 24시간 초과 만료 |

체인에는 허가자·수신자 주소, 작업 ID 해시, 만료 시각, 솔트를 섞은 비밀 커밋만 올라간다. 비밀과 암호문은
올라가지 않는다. 수신자 키는 EVM 주소를 갖지만 복호에만 쓰고 서명하지 않는다(한 키 한 용도).

## 확인한 것과 남은 것

`python3 -m unittest tests.test_secret_envelope`의 15개가 통과한다. 그중 3개는 실제 로컬 EVM(Anvil)에서
허가→개봉→철회→거절, 만료, 허가자 키 불일치를 확인한다. 2026-12-03 dev-01에서 합성 값으로 실제 CLI를
한 번 돌려 개봉, 재개봉 거절, 철회 후 거절, 결정 없는 METAHUMO 수신자 거절을 관측했다.

- **호스트 관리자는 막지 못한다.** 복호된 비밀은 그 호스트의 root와 같은 UID 프로세스가 읽을 수 있다.
  회사 장비·공개 참여자에게 건네는 일은 이 기능만으로 안전해지지 않으며 격리 실행(TEE)이 필요하다.
- **철회는 이미 풀린 비밀을 되돌리지 못한다.** 철회와 만료는 아직 안 열린 봉투만 막는다. 유출이 의심되면
  비밀 자체를 교체해야 한다.
- **체인은 dev-01 한 곳의 단일 운영자 개발용 EVM이다.** 상태는 `.local/secret/chain/`에 있고 명령마다
  떴다가 내려간다. 여러 당사자가 서로를 검증하는 효과는 아직 없고, 지금은 서명된 허가 기록부 역할이다.
  MHC 체인으로 옮기는 일은 MHC 소유 작업이다.
- 암호화는 표준 부품(secp256k1 ECDH, HKDF-SHA256, ChaCha20-Poly1305, ECDSA)의 조합이며 RFC 9180의 등록된
  suite가 아니다. 외부 보안 검토는 받지 않았다.
- DW `private` 실행 경로(root가 설치한 격리 작업자)에는 연결하지 않았다. 그 작업자는 네트워크와 외부
  라이브러리가 없어 개봉기를 돌릴 수 없고, 설치 판본 교체는 root 작업이다.
- 원격 실제 실행, LLM 공급자 자격의 실제 중개, 키 교체·백업 절차는 하지 않았다.
- EVM 도구(Anvil·solc·ethers)는 형제 `metahumocoin`의 설치본을 쓴다. 없으면 체인 테스트는
  `NOT_HYDRATED`로 건너뛴다.
