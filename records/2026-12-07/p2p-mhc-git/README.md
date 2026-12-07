# P2P 연구·MHC 시험과 작업 이력 보존

2026-12-07 UTC에 OMC 개발 계획을 인계하며 작성한 `SECONDARY_AI` 기록이다. 12월 6일 시험은 소유자가 남긴 판본에서 읽었고, Git 복구본은 12월 7일 빈 저장소에서 다시 검증했다.

## P2P와 MHC에서 어디까지 확인했는가

| 질문 | 관측과 근거 |
| --- | --- |
| 연구 자료는 어디서 이어 읽는가? | OMC의 10월 카탈로그에는 논문 15편, 오픈소스 26개, 공식 명세 7개가 있다. 인역강의 12월 연구 홈 `WHAT_IS_P2P`에는 논문·소스 판본, 제공자 탐색과 실제 블록 수신 비교, 재현 코드와 RDF 질의가 있다. [OMC 카탈로그](../../2026-10-18/p2p-blockchain/catalog.json) · [인역강 연구 홈의 고정 판본](https://github.com/gj3447/WHAT_IS_P2P/tree/5b75345a1dd2fe28bf69d0b2e6cac21f061eebd4) |
| OMC의 어떤 동작이 P2P인가? | 지정한 libp2p 피어에서 불변 입력을 받아 해시로 검증했다. 32 KiB를 한 번 받은 뒤 송신자를 끄고 캐시에서 네 번 더 읽자 성공 영수증의 크기 합은 160 KiB였다. 기여량에는 새로 수신한 32 KiB만 해당한다. 실행 입장과 예약은 각 자원 소유자가 판단한다. [전송 실험](https://github.com/gj3447/WHAT_IS_P2P/blob/5b75345a1dd2fe28bf69d0b2e6cac21f061eebd4/research/omc-p2p.md) · [캐시 반례](https://github.com/gj3447/WHAT_IS_P2P/blob/5b75345a1dd2fe28bf69d0b2e6cac21f061eebd4/research/mhc-review.md) |
| 양자내성 서명과 정산은 무엇을 통과했는가? | 개발 원장에서 ML-DSA-65로 서명한 송금 두 건을 재제출해 최초 두 건만 반영됨을 확인했다. 별도 dev-01 시험에서 계약 `omc-bhgman-2045de813aae`는 피어 입력 3,510바이트를 검증하고 4 TEST_CREDIT을 한 번 지급했다. 종료·자원 반납을 조회했고 같은 계약 재호출 전후 잔액과 outbox가 일치했다. [송금·서명 검증](https://github.com/gj3447/WHAT_IS_P2P/blob/5b75345a1dd2fe28bf69d0b2e6cac21f061eebd4/research/paid-gzip-pqc.md) · [OMC 실행·정산 기록](../../2026-12-06/bhgman-development/signed-corpus.md) |
| 어떤 수용 조건이 남았는가? | D04 고정 HOH 작업은 별도 ID `d04-test-credit-20261126-01`로 관리한다. 12월 6일 WSL 인터프리터 결속이 달라 제출 0건, 사용 0 TEST_CREDIT이었다. 비행기맨 개발 조회는 같은 작업의 선결 조건과 소유자 증거를 되읽는다. 공개망 MHC 발행·합의·실자산 정산은 위 시험의 검증 범위 밖이다. [D04 제출 판정](../../2026-12-06/d04-test-credit/README.md) · [재개 조건](../../2026-12-06/d04-test-credit/interpreter-recovery.md) |

<a id="git-preservation"></a>

## 무엇을 동기화했고 무엇을 복원했는가

12월 6일 OMC의 `main`은 `4f9bed6`에서 `d74b1db`까지 32개 커밋을 fast-forward로 반영했다. 12월 7일 후속 감사에서 OMC `5e0e666`, 인역강 `4681f318`은 각각 당시의 원격 `main`과 일치했다. 이 수치는 해당 감사 시점에만 적용된다.

OMC의 공개 원격 브랜치 3개에서 도달할 수 없던 로컬 커밋은 **16개 브랜치에 걸친 고유 커밋 33개**였다. 당시 공개 이력과 patch-id가 같은 커밋은 13개였고, 시험 병합에서는 16개 중 14개 브랜치에서 충돌이 났다. 패치가 같아도 원래 커밋 ID의 보존 여부는 Git 도달성으로 판정한다.

로컬 `omc-work-branches.bundle`의 SHA-256은 `d03b286e025ad5b88eb10131606efcaafd981621b91d3182a1710da2aa72eb77`이다. 빈 bare 저장소로 복원해 스냅숏의 브랜치 끝 16개가 각각 같은지, 33개 커밋 모두에 도달하는지 확인했다. `git fsck --full --no-dangling`도 통과했다. **비공개 원격 보관은 승인 대기**다. 공개 기록에는 집계와 번들 해시를 남기며 번들과 브랜치별 명세는 로컬에 보관한다.

## 되읽는 방법

OMC 루트에서 아래 명령을 실행한다. 첫 두 명령은 저장된 근거를 읽는다. 세 번째는 실행 시점의 실제 원격 브랜치로 두 저장소를 다시 감사한다.

```sh
python3 cli.py development query git-preservation-20261207
python3 cli.py development show observation:plan
python3 ../THE_GREAT_FLOW/scripts/integrate.py repo-audit --repo . --repo ../THE_GREAT_FLOW
```
