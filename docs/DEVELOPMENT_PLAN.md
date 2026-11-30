# 입운구 개발 순서 계획

2026-11-10 · SECONDARY_AI 설계(Claude). 독자: 사용자와 OMC 작업을 시작하는 담당자.
**D08의 로컬 변경안은 산출물 검증을 통과했다.** 정의 관계와 공유 KG 발행 결정은 열려 있다. D01–D07의 전체 수용 기준도 미판정이다. 구현한 기능과 남은 개발은 `python3 cli.py development`에서, 장비에서 확인한 결과와 막힌 조건은 `python3 cli.py development status`에서 조회한다.

## 남은 작업 조회

`python3 cli.py development remaining`은 D01–D08의 활성 경로에 남은 단계를 작업 ID별로 한 번씩 보여준다. 예를 들어 `python3 cli.py development remaining d02`는 WSL의 보관 공간과 실행기 교체를 각각 어떤 경로로 해결할 수 있는지 보여준다.

`python3 cli.py development acceptance d08`은 전달한 변경안의 고정 바이트를 확인하고 원문, 모듈 선언과 결정 기록에서 변경안을 다시 만들어 일치 여부를 검사한다. 두 결정은 각각 사용자 원문을 기다린다. [D08 검토용 변경안](../records/2026-11-29/d08-definition-proposal/proposal.json)

| 항목 | 먼저 필요한 것 | 완료 판정에 쓰는 증거 |
|---|---|---|
| D01 · 메모리 | HOH가 마감 시간 수정판을 채택하고 새 고정 ID 두 개의 예산을 승인받는다. OMC가 입력과 실행 프로필을 대조한다. | 같은 HOH 작업의 전후 입장 결과, 최고 메모리·OOM·PSI와 예약 반납 |
| D02 · 배치 | 정상 운영 중 나온 새 보관량 표본으로 공간을 확인할 수 있다. 직접 정리할 경우에는 회수 범위를 먼저 정한다. 실행기 교체는 별도로 대기 요청의 처리 경로를 선택한다. | 같은 정책의 5분 이내 표본과 2 GiB 요청에 대한 `FITS`, 원래 요청별 종료·회수·반납 |
| D03 · 시간 예측 | CHU의 DGX 후속 계획은 두 실측을 읽었다. 남은 고정 HOH dev-01 경로에서는 새로 승인된 두 시도의 전달·검증·회수와 반납을 확인한다. | 같은 HOH 판본·입력·경로의 다음 배치 계획에서 두 실행 ID와 예상 시간 확인 |
| D04 · 시험 정산 | WSL 설치 작업기와 견적의 판본을 맞추고 1회·1,200초·10 TEST_CREDIT 허용 범위를 확정한다. | 같은 작업에 대한 HOH 성공 영수증, MHC 단일 시험 지급과 반납, 재호출 시 중복 지급 0건 |
| D05 · 경로 비교 | dev-01에서 D01과 같은 승인·실행 기록을 재사용한다. 비교할 다른 물리 경로의 입장 조건과 예산도 충족해야 한다. | 동일 작업·예산의 실측 비교와 사전 문턱에 따른 선택 또는 기준선 유지 |
| D06 · 도구 효과 | HOH가 비공개 과제, 호환 모델·작업기, 토큰 예산과 독립 평가자를 제공한다. | 도구 사용 유무 × 재배치 유무 네 조건의 실행·모델·채점 영수증 |
| D07 · 외부 참여 | METAHUMO 합성 예시의 공개·보류, 참여자의 신뢰·위임·철회 범위를 정한다. | 사용자 원문과 적용 범위를 기록한다. 실제 참여의 수용 판정에는 허용된 기기의 기여·정산·철회 증거가 필요하다. |
| D08 · 정의 반영 | 두 정의의 관계와 공유 KG 발행 여부를 각각 선택한다. | 대상 주장·판본과 두 결정의 원문이 연결된 로컬 변경안 |

`groups`에서 `WAITING_DEPENDENCY`인 단계는 `unmet`에 있는 선행 작업부터 확인한다. 같은 조건의 `pathIds`는 선택지다. 상위 항목의 `acceptance`는 그 항목 전체의 수용 기준이다. 인역강 본류의 연구 판본 통합은 `repositoryHandoffs`에서 소유자·근거·완료 조건을 조회할 수 있다. 이 조회에는 저장된 관측이 쓰인다. [JSON-LD 그래프](../graph/development-plan.jsonld) · [SHACL 검사 규칙](../graph/development-plan.shacl.ttl)

## 남은 단계의 재개 루프

`python3 cli.py development loop`는 남은 각 단계의 담당 저장소, 선행 단계, 수용 조건과 출처를 반환한다. `workItems`에는 원래 입력·산출물·예산·실패 처리·중단 조건이 있다. `frontier`는 선행 조건이 충족된 단계 ID를 모으고, `groups.READY`가 현재 담당자가 시작할 수 있는 단계를 가리킨다. D01·D03·D05의 HOH 판본 검토는 한 단계로 공유한다. D02의 용량 회복과 실행기 교체는 각각의 조건에서 선택 가능한 경로를 확인한다.

```sh
mkdir -p .local/ops/development-resume-loop
python3 cli.py development loop --probe > .local/ops/development-resume-loop/first.json
python3 cli.py development loop --probe --wait-seconds 120 \
  --after .local/ops/development-resume-loop/first.json
```

`--probe`는 그래프에 등록된 세 관문을 읽는다. HOH는 로컬 소유자 저장소의 `main` 작업기와 고정 후보의 Git 바이트를 대조한다. 후속 판본을 채택한 경우에는 소유자가 기록한 판본과 계약을 검토한다. D02는 원래 W08 입력 해시로 WSL의 일반 배치 계획을 조회한다. 같은 정책의 5분 이내 완전한 표본에서 보관량과 예약량을 빼고도 2 GiB가 들어갈 때만 `MATCH`다. 측정값이 없으면 `NEEDS_OWNER_MEASUREMENT`로 기다린다. D05는 등록된 동일 HOH 작업으로 평가 VM과 WSL의 3 GiB 입장 가능 여부 및 물리 호스트를 조회한다. `MATCH`가 나오면 `reviewSteps`에 수용 조건을 재확인할 단계 ID가 나타난다. 실제 장비 실행에는 해당 소유자의 입장 판정과 남은 예산을 적용한다.

11월 30일에는 W08 원본 입력의 SHA-256이 일치했고, 현재 WSL 경로는 `READY`, 보관량은 `NEEDS_OWNER_MEASUREMENT`였다. D02 단계는 자원 대기에 머물렀다. 입운구 전용 Mac CI `omc-core-0a8aeefce638bf58`에서 이 판정의 회귀 검사를 포함해 370개 통과, 3개 건너뜀, 실패·오류 0건을 확인했다.

후속 회차는 같은 작업 범위와 관측 옵션으로 이전 JSON을 읽는다. 새 근거나 실행 가능 단계가 생기면 `changes`로 바뀐 ID를 확인한다. `READY_FOR_OWNER_WORK`이면 담당자가 `groups.READY`의 작업을 수행하고 결과 영수증을 단계의 `passCondition`과 대조한다. 충족한 증거를 소유 그래프의 `proof`로 연결한 뒤 다시 조회한다. 결과가 불명확한 실행은 원래 ID로 확인한다. 사용자 결정과 인역강 본류 인계는 각 소유자가 남긴 원문·판본으로 재개한다. D08 결정이 바뀌어 전달된 변경안이 오래됐으면 `REVIEW_REQUIRED`와 현재 원문에서 재생성한 `candidateOutput`을 반환한다. 담당자가 새 로컬 변경안의 바이트와 출처를 확인해 수용 기록을 갱신한다.

`--wait-seconds`의 기본값은 0으로 한 번 조회한다. 대기 모드는 30초 간격으로 확인하며 실물 조회를 시작할 시간 범위는 최대 한 시간이다. 이미 시작한 조회에는 각 도구의 제한 시간이 적용된다. 같은 근거가 누적 세 번 관측되거나 다음 실물 조회가 시간 한도를 넘으면 종료한다. 이전 보고서를 넘기면 전체 관측 횟수와 무진전 횟수를 이어받는다. 변경 신호가 들어오면 무진전 횟수를 새로 센다. 시각만 갱신된 표본은 같은 상태로 취급한다. 물리 작업 제출·승인·정산은 각 소유자의 기존 CLI에서 처리한다.

## 11월 29일 WSL 보관량과 실제 입장 판정

**16시대 재조회.** `d05-r2-wsl-01`에서 성공한 입력 원본으로 3 GiB RAM·2 GiB 디스크 계획을 다시 읽었다. 입력 해시 `c6651030…`가 새 계획과 일치했다. 경로는 WSL을 선택했고 보관량은 미측정이어서 디스크 판정은 `RECHECK_REQUIRED`였다. 아래 07시대 수치는 그때의 관측값이다.

Proxmox 원장에서는 dev-01(CT307)과 평가 VM(309)이 모두 `metahumo` 노드에 있었다. 이 결속을 추가한 독립 카탈로그 `58a9943b…`에서 16:42 UTC의 3 GiB 비교 계획은 dev-01과 WSL을 두 물리 경로로 반환했다. 평가 VM은 메모리 예비량 조건에서 대기했다. 이때 사용한 dev-01 프로필의 HOH 작업기는 기존 판본이며, 새 마감 시간 후보의 실측과 두 경로의 성능 비교가 남아 있다.

dev-01용 HOH 후보 `83818a9`는 브라우저 사전 검사까지 같은 마감을 적용한다. OMC 후보 `a758b90`는 채택된 HOH Git 객체의 SHA-256을 확인한 뒤 예약별 작업 디렉터리에 놓는다. 기존 공유 작업기를 유지하면서 두 판본을 사용하는 경로를 로컬에서 검증했다. 실물 재개 조건은 소유자의 판본 채택과 새 두 회차 예산이다.

D03 시간 예측기는 이제 수집 파일의 바이트·크기·해시를 verifier 선언과 대조한다. D08의 `python3 cli.py definition proposal`은 KG와 모듈 선언의 검토안, 원문 두 건, 독립된 두 미결 결정을 JSON으로 출력한다.

후속 후보 `39f9ebbd…`에는 dev-01용 새 어댑터를 기존 작업기와 다른 고정 경로에 등록했다. 실제 HOH 체크아웃에서 기대 Git 객체와 SHA-256이 일치했고 이 후보로도 `TWO_PHYSICAL_ROUTES`를 읽었다. 새 캠페인의 소유자 예산 규칙은 미등록 상태다. 17:03 UTC에는 일반 WSL 계측기를 한 번 실행했다. 4.654초에 20만 항목 한도에 도달해 완전 표본을 발행하지 않았고, 같은 입력의 디스크 입장은 계속 `RECHECK_REQUIRED`였다.

새 요청의 카탈로그 보존을 추가한 뒤, 기존 미결 120건 중 32건에 해당하는 원본 카탈로그 22개를 로컬 보관본에서 복구했다. 해당 32건의 프로그램 해시가 일치했다. 나머지 88건은 조사한 체크아웃의 JSON 자료에서 원본을 찾지 못했다. 원본이 확인된 32건 중 `toolchain-mac-operator-bbaa817a`의 전송 요청·응답을 소유자의 종료 영수증과 대조했다. 추가 실행 없이 기존 원장 한 건을 `START_INTENT`에서 `SUCCEEDED`로 복구했다. MacBook 건은 SSH 연결을 기다린다. 당시 전용 Mac CI `omc-core-154ac0ebd5430e3a`는 322건 중 320건 통과·2건 건너뜀이었다.

07:51 UTC에 WSL 소유자의 완전한 표본을 일반 HOH 배치 계획이 읽었다. 사용량은 **35,020,446,837바이트**, 보관 한도는 **34,359,738,368바이트**, 예약은 0이었다. 2 GiB를 요청한 계획은 `BLOCKED`를 반환했다. 같은 조건으로 입장하려면 측정 시점 기준 **2,808,192,117바이트**의 여유를 더 확보해야 한다. 이 값의 유효기간은 5분이다.

07:52 UTC에 승인된 단발 계측도 한 번 실행했다. 두 소유자 잠금 아래에서 17.388초 뒤 100만 항목 상한에 도달해 `INCOMPLETE / ENTRY_LIMIT`으로 끝났다. 같은 승인 ID의 재조회 결과가 일치했고, 07:53 UTC 계획은 앞선 완전 표본을 읽어 다시 `BLOCKED`로 판정했다. 기존 작업기·카탈로그의 결속을 유지했고, 별도 계측기는 Mac CI 스냅샷 `cc1323959b20f16ce204b2dc70754c12a5756c62`로 검증했다.

직전의 ‘WSL 유휴 시 1회, 최대 60초·100만 항목’ 질문에 이어진 응답을 그 한 회에 대한 승인으로 해석했다. D04 정산, D07 외부 공개, D08 정의 관계·공유 발행은 각각의 별도 결정에 묶인다. [사용자 응답 원문](../records/2026-11-29/wsl-retained-census/user-verbatim.txt)

### dev-01의 HOH 실행 준비

첫 준비 예약에서 Node·Playwright·Chromium·npm을 설치했다. dev-01의 Debian 13 환경에서 Ubuntu 패키지 목록 갱신이 실패해 종료 코드 2를 받았다. 이후 별도 예약에서 작업 전용 서명 목록을 갱신하고 Debian 패키지 16개를 검증해 프로젝트 캐시에 설치했다. 오프라인 HOH 브라우저 검사는 3 GiB·swap 0 예약에서 종료 코드 0을 반환했다. Node 해시는 `7fde7b8a…`, Chromium은 `8c599d43…`, 한국어로 선택된 Noto CJK 폰트는 `b76b0433…`, Playwright lock은 `290aa1ce…`였다. 해당 예약 `101ef043d28340a3832b6e05322cb23f`는 반납됐다.

HOH 원장에는 고정 verify ID 두 개 중 `d01-feedback-scratch-20261126-01`이 준비 단계에서 먼저 발급됐다. 이 발급과 브라우저 준비 예약은 각각 별도로 조회한다. backend의 첫 온라인 설치에서 고정 lock과 일치하는 패키지 254개를 확인했다. 첫 준비 예약 `4adaebeda06b4b07bf5dac7f9b964b7d`는 뒤따른 오프라인 설치 중 종료 코드 -15로 끝나 반납됐다. 회복 예약 `9e0b5c6a361f430983613968c4c5a7e2`는 기존 영수증·archive·worker·lock을 대조하고 같은 준비 ID로 다운로드 없이 npm 설치를 마쳤다. 514.58초, 종료 코드 0이었다. [준비·검증 명령](PROGRAM_LAUNCH.md#dev-01의-고정-hoh-작업-준비)

별도 후보 카탈로그에 원래 HOH 배치 프로그램과 같은 입력·3 GiB·1,200초·디스크 2 GiB의 dev-01 프로필을 등록했다. 08:59 UTC에 첫 HOH 시도는 입장과 반납까지 확인됐고, 검증기 시작 전에 입력 전달에서 종료 코드 2로 실패했다. OMC가 저장한 378바이트 입력은 요청의 해시와 일치했다. 같은 관리 실행기에 40바이트를 전달한 대조에서도 자식의 표준 입력은 0바이트였다. 실패한 원래 영수증 `93917e74085442af8e04f376d98fde7d`와 실행 ID를 보존한다.

입력 전달 수정 후 dev-01 관리 작업과 OMC 정식 `launch run` 양쪽에서 40바이트 전체와 예상 stdout 해시가 일치했다. HOH는 첫 실패의 7.972055초를 집계한 뒤 원래 두 번째 ID만 발급했다. `d01-feedback-scratch-20261126-02`는 09:27:25~09:38:47 UTC 실제로 입력을 받아 같은 archive·worker·브라우저를 확인했다. 이후 작업기 내부의 `npm ci --offline`가 600초에 도달해 verifier가 실패했다. 메모리 최고치는 1,291,517,952바이트, cgroup의 high·max·oom·oom_kill 증가는 각각 0, PSI의 some·full 누계 증가는 각각 186µs였다. 로그에 남은 npm 자체의 exit 0 문구와 설치된 lock은 참고 자료이며, 이 실행의 판정은 작업기와 소유자가 반환한 실패다.

두 번째 예약 `8dde4194f57e4ccda78e2744100c9683`도 반환됐다. 두 시도는 총 689.313593초를 사용했다. 2,400초 계약의 두 ID를 모두 사용했으며 D03 시간 예측의 적격 표본은 0건이다. dev-01의 실제 HOH 성공 시간과 두 물리 경로 사이의 이득은 열린 항목이다.

### W11 dev-01 terminal 대조 · 2026-11-30

HOH가 `d01-offline-stage-deadline-20261129` 계약으로 별도 두 ID를 발급했다. 두 회 모두 3 GiB·최대 1,200초 안에서 terminal receipt와 lease 반납을 남겼다. 두 회 모두 `focused_vitest`에서 실패해 성공 표본으로 쓰지 않는다. admission 시각은 OMC plan 관측 시각이며, 과거 -01에서 terminal cgroup 측정은 없어 `null`로 남겼다.

| campaign·ID | admission 시각 | native 시간 | peak | PSI some/full | OOM/high/max | 반납 | 결과 |
| --- | ---: | ---: | ---: | ---: | --- | --- | --- |
| 기존 -01 | 1795942764.910 | 7.972055초 | null | null | null | 확인 | JSON input EOF |
| 기존 -02 | 1795944445.632 | 681.341538초 | 1,291,517,952 B | 186/186µs | 0/0/0 | 확인 | npm ci stage cap |
| deadline -01 | 1796024823.472 | 696.360468초 | 1,685,848,064 B | 79,832/79,832µs | 0/0/0 | 확인 | focused Vitest 실패 |
| deadline -02 | 1796026268.236 | 727.511792초 | 1,182,879,744 B | 60,726/60,726µs | 0/0/0 | 확인 | focused Vitest 실패 |

deadline 두 회의 `npm ci`는 각각 508.837초와 576.456초로 통과했다. 같은 `program-feed-chat-turns.test.ts:159` 검증이 실패했고 -02에서는 5,000ms timeout을 확인했다. 실패 로그의 SHA-256만 보존했고 원문은 private managed 영역에 남겼다. 두 새 ID의 합계는 1,423.872260초이며, `after-campaign-timing`은 성공 표본 0/2와 `INSUFFICIENT_SAMPLES`를 반환했다. 이 계약에서 재시도·재발급하지 않는다. 후속 검토는 기존 5초 기준에서 해당 실패 원인을 고치고 검증한 뒤, distinct ID·입력·worker·누적 예산을 별도로 승인한 successor campaign에서 한다.

후속 배치 후보는 2 GiB의 저장 요구를 disk 2,080,374,784 bytes와 tmpfs 67,108,864 bytes로 나눠 dev-01에서 `READY`를 반환했다. 이 결과는 reservation 0건의 read-only placement만 뜻한다. owner budget은 아직 등록·발급되지 않았고 timeout 원인과 성능도 미확인이므로, 이 후보는 실행 또는 성공 근거가 아니다.

입력 수정이 포함된 OMC 전용 Mac CI `omc-core-50fe2f1721ce651f`에서 290건 중 288건이 통과했다. Mac에 HOH 체크아웃이 필요한 2건은 건너뛰었다.

HOH 로컬 후보 `5218e8b`는 오프라인 dev-01 검증에 한해 npm과 후속 단계에 같은 마감 시각을 전달한다. 601초 설치 뒤의 후속 단계, 0.12초가 남거나 시간이 이미 지난 경우, 프로세스 시작 실패를 포함해 21건 중 18건 통과·3건 건너뜀을 확인했다. 설치된 원래 작업기는 `ea097246…`, 새 후보는 `5f48b61f…`다. 후보 채택과 실물 성공 영수증은 별도 조건이다. 설계 근거는 전체 워크플로의 완료 시각을 평가하는 ClusterLess의 §V-B와, 앞 단계의 경과시간을 차감하는 gRPC의 마감 전파 규칙이다. [ClusterLess 원문](https://arxiv.org/html/2605.04310v1#S5.SS2) · [gRPC 마감 전파](https://grpc.io/docs/guides/deadlines/#deadline-propagation)

OMC 쪽 실행 진입점은 로컬 후보 브랜치 `codex/dev01-offline-deadline-adapter-20261129`에 있다. HOH 소유자가 새 캠페인의 고정 ID를 원장에 발급하고 작업기 판본이 일치해야 이 경로에서 실물 검증을 시작할 수 있다. 기존 두 ID의 실패는 D03 예측에서 계속 제외한다.

## 11월 29일 후속 개발 · 실행기 판본 선택

기존 W08 요청은 `python3 cli.py rollout review hoh-feedback-browser --id w08-feedback-cancel-20261123-02 --on windows-metahumo-wsl --probe-owner`로 조회한다. 원래 입력과 카탈로그는 일치했고, WSL에는 원래 정책의 백업과 실행기가 남아 있었다. 원판본의 사전 계획은 현재 정책 해시가 달라 거절됐고 신판본의 디스크 입장은 여전히 `RECHECK_REQUIRED`였다. 고정 HOH 작업에서 실행 중 취소가 전달된 뒤 반납과 동일 ID 재조회를 확인할 실물 기록이 필요하다.

D04에서 예전에 설치 검증기로 표시한 `66dfea…`는 디스패처였다. 18:21 UTC에 설치기가 만든 디스패처와 대상 파일을 읽어 실제 검증기 `51f0f0…`을 확인했다. HOH/MHC의 기대 판본은 `ea0972…`다. 과거 같은 검증기로 성공한 실행에는 `settlementBinding` 필드가 있었고 값은 `null`이었다. D04 전용 계약의 성공·지급 증거는 아직 없다.

D03의 dev-01 비용 계획은 프로필의 작업기와 일치하는 성공 표본만 사용한다. 준비·검증·회수와 단계 밖의 경과시간은 같은 표본 집합에서 각각 구한 중앙값이다. 전체 예측은 실행별 전체 경과시간으로 별도 계산한다. 새 마감 시간 프로필의 HOH 규칙이 미등록이면 `HOLD_WORKER_PIN_UNAVAILABLE`로 시간 예측을 보류한다.

## 11월 29일 CHU 외부 검증의 실측과 다음 배정

입운구 코어는 전용 `omc-core-contract-tests`로 별도로 검사한다. 개인 Mac의 `omc-core-e9024631b548c476`에서 366개 중 363개가 통과했고 3개를 건너뛰었다. 아래 두 건은 CHU 프로그램을 DGX에서 검증한 실측이다.

인역강 연구에서 제시한 실행 ID·시도 ID·산출물 인계를 등록된 DGX의 CHU 고정 커밋 CI에 적용했다. CHU 커밋 `b41c83d0…`, 4 GiB, 검증기 `60b4d1a6…`, 아카이브 `5b3106b9…`를 두 실행에서 고정했다. 두 native 영수증에 기록된 `chu-report.json`과 `chu-evidence.ttl`을 회수해 크기와 SHA-256을 확인했다. [인역강 D03 연구](../../THE_GREAT_FLOW/data/research-organization/omc-resolution-literature-20261128/HOW_TO.md#d03-비동기-실행과-회수를-같은-시도로-묶는-법)

| 실행 ID | 아카이브 | 전송 단계 | 검증 작업 요청부터 응답까지 | 회수 단계 | 전체 경과 |
|---|---|---:|---:|---:|---:|
| `d03-chu-dgx-20261129-01` | 새로 저장 | 0.790초 | 41.859초 | 2.527초 | 45.176초 |
| `d03-chu-dgx-20261129-02` | 기존 파일 재사용 | 0.760초 | 37.794초 | 2.508초 | 41.062초 |

다음 계획은 두 ID를 읽어 전체 중앙값 **43.119초**를 반환했다. 기존 DGX 경로를 유지했고 예약은 0건이었다. 첫 ID를 재조회한 뒤에도 원래 실행 영수증과 단계 기록의 해시가 같았다. 고정 HOH dev-01 경로는 자체 성공 표본 두 건을 기다린다.

```sh
python3 cli.py launch plan chu-ci-check --on dgx --memory 4G \
  --input .local/chu-ci/d03-chu-dgx-20261129-01/input.json \
  --chu-timing-run d03-chu-dgx-20261129-01 --chu-timing-run d03-chu-dgx-20261129-02
```

17:45 UTC에 새 HOH 발급 규약과 OMC 후보 프로필을 대조했다. HOH `49a251b`와 OMC `7ea8c95`는 같은 작업기와 메모리 약정을 원장에서도 확인한다. 격리 시험에서 첫 회차가 미확정이거나 남은 시간이 1,200초보다 짧으면 두 번째 회차의 원장 행을 만들지 않았다. 후보 카탈로그 `020d6773…`의 3 GiB 사전 계획은 dev-01과 WSL 두 물리 경로를 반환했다. 실제 HOH 작업 사본에는 새 예산이 등록되지 않았다. WIP의 원본 `b3d5356f…`에 적용 가능한 검토용 패치는 `.local/ops/dev-loop-20261129/hoh-owner-reviewed/deadline-on-b3d5356f.patch`에 있다.

D05의 2회차 자료를 재조회한 결과, 평가 VM이 WSL보다 각각 32.818초와 53.271초 오래 걸려 당시 판정은 `HOLD_BASELINE`이었다. 현재 다음 배정은 판본이 달라 `HOLD_UNCALIBRATED`로 돌아왔다. D06은 같은 seed를 사전 지정한 네 조건의 점수·비용을 계산할 수 있다. 실제 효과 판정에는 과제 소유자가 발급한 모델·평가 영수증이 필요하다. [D06 실험 설계와 실행 계약](CONTINUOUS_TOOL_GROWTH.md#d06-제공자평가자-callback-계약)

새 실행은 요청을 기록하기 전에 검증한 카탈로그를 `.local/launch/catalogs/<catalog-digest>.json`에 한 번 보관한다. `rollout select`에서 `--previous-catalog`를 생략하면 원래 요청에 적힌 카탈로그 digest와 일치하는 판본만 자동 조회한다. 직접 판본을 지정한 기존 v2 요청은 원래 프로그램과 실행 결속을 대조한다. 설명만 바뀐 경우에도 이 결속은 유지된다. 보관본이 없는 과거 요청에는 원본 미확인을 반환한다.

```sh
python3 cli.py rollout select PROGRAM --id RUN_ID --on NODE --catalog "$CURRENT"
python3 cli.py launch --catalog "$CURRENT" catalog-snapshot
```

`rollout run`은 기존 ID로 재개한다. 독립적인 새 작업의 최초 제출에만 `--new-request`를 지정하면 신판을 선택한다. 잘못 입력한 미등록 ID는 기본 호출에서 거절된다. 기존 `WAITING`은 원래 판본·입력·자원 조건으로 다시 입장을 확인한다. 입력이 저장되기 전에 대기한 요청은 원본 파일을 `--input`으로 전달한다. 이미 시작했는지 불확실한 요청은 원래 작업기의 영수증을 조회한다. 새 기동에는 두 작업기가 보고한 원장·자원 상한의 일치와 실제 입장 잠금 안에서의 재확인이 필요하다. 각 호출은 명시한 ID 한 건만 처리한다. 종료 코드 0은 실행 성공, 3은 입장 대기, 4는 동일 ID를 다시 조회해야 하는 미확정 상태다. 입력·판본 거절은 2, 확인된 작업 실패는 1이다.

07시대 WSL 카탈로그 교체의 로컬 영향은 대기 12건, 미확정 0건이었다. 직접 결속된 9건은 실행기 SHA만 바꾸면 0/9가 원래 결속을 유지했고 설명만 바꾸면 9/9였다. 선택 명령을 후보 판본과 대조했을 때 이 9건은 구판으로 분류됐고 다른 장비를 명시한 3건은 WSL 대상으로 거절됐다. 운영 전환에는 두 등록 판본의 원장 증거와 미결 요청별 종료 확인이 필요하다.

D03의 고정 dev-01 scratch 작업 계획은 `launch plan PROGRAM --on dev-01 --input NEXT.json --scratch-timing-run FIRST_ID --scratch-timing-run SECOND_ID`로 조회한다. 현재 프로그램·실행 결속, archive·worker, owner 영수증, 회수한 바이트가 일치한 표본의 조정자 경과 시간 중앙값을 `estimated_external_phase_seconds`로 기록한다. 표본 부족이나 입장 대기 시 추정치는 미확인으로 남는다. D06은 `tool-evaluation worker-input --plan V2.json --run-id ID --sequence N`으로 해당 회차의 도구 노출·배치 조건과 모델·채점 영수증 형식을 읽을 수 있다.

Mac 전용 CI `omc-core-4165e7a6f3af2b89`에서 255건 중 253건이 통과하고 2건은 건너뛰었다. WSL에 설치된 작업기는 유휴 상태였고 새 원장 검사 기능을 제공하지 않았다. 보관량은 미확인이다.

## 11월 29일 구현과 확인 범위

| 단계 | 확인한 동작 | 실제 작업에 남은 조건 |
|---|---|---|
| D01 고정 반복 계약 | HOH의 두 ID, 입력 archive, dev-01, 각 3 GiB·1,200초와 총 2,400초를 검증했다. OMC는 같은 원장의 다른 ID까지 검사해 중복, 추가 시도, 다른 입력이나 시간을 거절한다. | 같은 HOH 작업의 장비 실행, 압력 측정, 종료·반납을 두 번 관측 |
| D02 실행기 교체 | `launch parallel-rollout-plan`에서 기존 ID의 판본·원장과 새 요청의 입장 조건을 비교한다. `WAITING`은 원래 결속을 보존한다. 29일 `--impact-only`에서 직접 교체의 영향은 대기 9건, 미확정 0건이었다. 현재 WSL 판본에 직접 결속된 7건을 재검사하면 실행기 해시만 바꿀 때 0/7, 무관한 설명만 바꿀 때 7/7이다. | 구판에 남은 각 요청의 실제 재개·종료, 신구 두 작업기의 공유 자원과 효과를 확인한 뒤 교체 |
| D03 비동기 단계 | scratch adapter가 입력·아카이브·검증 결과·회수 목록의 SHA-256과 바이트를 같은 실행·시도에 연결하고 각 구간의 시작·종료를 기록한다. `python3 cli.py async-evidence audit --evidence RESULT.json --require-complete`로 누락·실패·구간 겹침을 확인한다. | 외부 작업기의 영수증과 대조하고, 적격 시도 ID와 시간만 후속 배치 계획에서 소비 |
| D05 실행 환경 | `python3 scripts/feedback_scratch_adapter.py runtime-inventory --cache CACHE`가 파일을 실행하지 않고 HOH 작업기 캐시를 조회한다. dev-01에서 고정 archive `4f6aea7a…`는 일치했고 프로젝트와 공용 도구 경로 모두에 고정 Node가 없었다. Playwright 패키지·lock, Chromium 캐시, 전용 라이브러리, 폰트 도구·캐시, npm 캐시도 없었다. | 같은 cache의 오프라인 설치와 브라우저 실행 검증, 자원 입장 후 두 물리 경로 비교 |
| D04 단일 지급 | MHC의 임시 SQLite 원장에서 정산을 커밋한 프로세스를 응답 전에 종료했다. 별도 프로세스가 원장을 다시 열고 같은 ID를 재조회했을 때 지급·영수증은 하나였고 예약 잔액은 0이었다. [MHC 회귀 검사](../../metahumocoin/tools/test_hoh_feedback_test_credit.py) | 승인된 1회 계약, 설치 작업기와 견적 판본 일치, 실제 HOH 영수증 |
| D06 도구 노출·시행 순서 | `python3 cli.py tool-evaluation prepare --plan V1_PLAN.json --tool-id TOOL`로 네 조건의 순서와 노출 도구 목록을 고정한 v2 계획을 만든다. 기존 `evaluate`에서 모델 영수증의 `planSha256`, `sequence`, `visibleToolIds`를 비교한다. 도구를 끈 회차에 도구가 노출되거나 시행 순서가 바뀌면 거절한다. | 소유자가 사전에 고정한 실제 숨긴 과제, 동일 모델과 독립 평가자의 네 조건 실행 기록 |

Mac 전용 CI `omc-core-f1c419de4579b9ec`에서 242건 중 240건이 통과했고 HOH 작업 사본이 필요한 2건은 건너뛰었다. HOH가 있는 dev-01에서는 해당 계약과 오프라인 작업기 검사를 별도로 실행했다. 같은 날 3 GiB HOH 경로 조회에서 WSL 한 곳만 적격이었고 평가 VM은 `MEMORY_RESERVE`였다. D04는 여전히 설치 작업기와 견적 작업기의 해시가 달라 `WAITING_WORKER_REVISION`이다.

## 11월 29일 공개 범위와 정의 관계 검토안

**D07 공개 검토용 합성 사례.** METAHUMO 참여자에게 보여 줄 후보는 공개 프로토콜의 필드 설명과 아래 가상 예시다. DW 장비의 실제 주소, 입력, 토큰, 원장과 영수증은 보호 대상으로 분류한다. 이 예시는 검토용이며 실제 공개 여부는 미결이다. [11월 22일 사용자 원문](../records/2026-11-22/metahumo-public-p2p-dw-private/user-verbatim.txt)

| 검토할 주체와 요청 | 제안한 적용 범위 |
|---|---|
| 가상 참여자 `peer-example`이 합성 작업 `job-example`의 상태 `COMPLETE`를 조회 | 사용자가 합성 예시 공개를 선택하면 예시의 세 필드만 제공 |
| 같은 참여자가 상태의 원본 DW 작업 입력이나 내부 장비 목록을 조회 | 요청 범위 밖으로 거절 |
| 회사 장비에 부여한 실행 위임을 일반 P2P 참여자가 사용 | 별도 위임을 확인할 때까지 거절 |
| 참여자가 공개 예시 제공을 철회 | 새 조회와 제공을 종료. 이미 전달된 사본의 회수 여부는 별도 확인 |

**D08 정의 판본.** 로컬 정의 그래프에서 `urn:omc:definition:claim:cloud`와 `urn:omc:definition:claim:multicluster-p2p-os`는 모두 프로젝트 `omc:continuous:omc`를 가리킨다. 10월 17일 원문 해시는 `e0856aec…`, 11월 24일 원문 해시는 `5afda07f…`이며 전체 해시는 각 Source에 있다. 두 Claim의 문안은 AI 해석이고 인용문은 사용자 발화다. [10월 원문](../records/2026-10-17/continuous-tool-growth/user-agent-cloud.txt) · [11월 원문](../records/2026-11-24/multicluster-p2p-os/user-verbatim.txt) · [정의 그래프](../graph/omc-definitions.jsonld)

| 사용자가 선택할 사항 | 조회 및 적용에 미치는 영향 |
|---|---|
| 공존 | 같은 프로젝트에서 두 주장을 각 출처와 함께 조회 |
| 대체 | 새 주장을 현재 정의로 선택하고 이전 주장은 과거 판본으로 조회. 대체를 결정한 원문이 필요 |
| 관계 결정 보류 | 현재 로컬 기록에서 두 주장과 출처만 조회 |
| 공유 KG 발행 또는 발행 보류 | 관계 결정과 독립적으로 대상 주장·판본을 지정. 보류 시 로컬 검토안에 유지 |

## 11월 28일 남은 조건을 푸는 순서

`python3 cli.py development resolve d02`는 대기 요청을 보존하는 실행기 전환과 WSL 보관량 측정을 따로 보여준다. 작업 ID를 생략하면 D01–D08 전체를 조회한다.

- **바로 병행할 일**은 `query resolution-frontier`에서 읽는다. 단계가 `AVAILABLE`이고 선행 단계마다 완료 증거가 있는 경우에만 나온다.
- **같은 문제의 대안**은 `resolve` 결과의 `conditions[].paths`에 있다. 이 목록에서는 한 경로를 선택할 수 있다. 경로 안에서 한 단계의 `requires`에 들어간 선행 조건은 모두 충족해야 한다. `goalVerified`는 그 범위의 목표만 평가한다.
- **누가 무엇을 기다리는지**는 `steps`의 담당자·상태·`passCondition`과 `frontier`에서 확인한다. 사용자 결정 단계의 담당자는 결정을 요청하고 기록할 저장소 소유자다. 사용자 결정을 기술 담당자가 대신 확정할 수 없다. `query resolution-decisions`는 준비 작업을 남긴 경우까지 포함해 미결 사용자 결정을 보여준다.

| 범위 | 확인된 조건과 다음 행동 |
|---|---|
| D01·D05 | 27일 dev-01 관리 작업이 완료·반납됐고, 28일 3 GiB 자원 사전 조회가 통과했다. 고정 브라우저 환경을 준비하고 실제 입장을 다시 확인한 뒤 같은 HOH 작업의 PSI·반납을 반복 측정한다. 평가 VM은 고정 요청 3 GiB와 예비 4 GiB를 동시에 감당하는지 확인한 뒤 두 경로 비교에 사용한다. |
| D02 | WSL 보관 한도는 32 GiB이고 사용량은 미확인이다. 유효한 소유자 표본을 받는 경로와 별도 승인된 1회 계측 경로가 있다. 주 실행기 교체에는 기존 요청을 구판에서 마무리하거나, 두 판본을 병행 검증하거나, 소유자가 요청별 대체를 승인하는 경로가 있다. |
| D03·D04 | D03은 외부 전송·비동기 검증·결과 회수를 같은 요청·시도에 묶고 후속 계획의 실제 소비까지 확인한다. D04는 시험 회차 승인, WSL 작업기와 견적의 해시 일치, 자원 입장을 충족한 뒤 성공 영수증·단일 지급·반납을 같은 계약에서 확인한다. |
| D06–D08 | D06은 모델과 숨긴 평가자를 고정하고 네 조건의 도구·실행·채점 영수증을 수집한다. D07은 합성 공개 예시와 철회안을, D08은 정의 매핑과 판본별 영향을 준비할 수 있다. 실제 공개 범위와 공유 KG 발행 여부는 사용자 결정으로 남는다. |

6개 기술·측정 영역(D01–D06)과 두 사용자 결정 영역(D07·D08)에 현재 필요한 조건은 서로 다른 11개다. 과거 SSH 단절과 11월 26일 thin-pool 거절 두 건은 별도 관측으로 보존했다. WSL 확대 측정과 dev-01 root 설치는 각각 그 대안을 선택할 때만 승인 대상이다. 단계별 준비 여부는 새 표본 수집·작업기 설치·시험 크레딧 사용·외부 공개 권한을 부여하지 않는다. [11월 27일 관리 실행 복구 기록](AI_OPERATIONS.md#공유-ssd-여유와-입운구-관리-작업-복구--2026-11-27)

[인역강의 D01–D08 문헌과 재현 실험](../../THE_GREAT_FLOW/data/research-organization/omc-resolution-literature-20261128/HOW_TO.md)에 각 단계의 근거와 판정 방법이 있다. `resolve`의 `steps`에서 해당 단계의 `evidence`를 따라가면 연구 판본을 찾을 수 있다. D02에서는 같은 파일의 두 이름을 세었을 때 논리 크기가 16 MiB였고 로컬 파일시스템의 실제 할당은 4 KiB였다. WSL의 32 GiB 한도 판정에는 그 호스트의 완전한 표본이 필요하다.

## 11월 26일 해제 조건 재검증

| 작업 | 이번 회차의 관측 | 남은 판정 또는 전이 |
|---|---|---|
| D01·D05 | dev-01의 3 GiB 소형 작업은 종료·반납까지 통과했다. 후속 검증 준비 시 thin pool 98.01%에서 입장이 막혔다. 17:19 재조회에서는 RAM 예비량이 막혔으며 프로젝트 cache에는 고정 runtime이 없었다. 평가 VM의 SSH와 owner 신원 확인은 복구됐고, 같은 3 GiB 요청은 `MEMORY_RESERVE`였다. | 평가 VM은 작업 3 GiB와 예비 4 GiB를 함께 충족할 때 두 경로를 다시 조회한다. dev-01은 같은 HOH 작업의 runtime·부모 예산·입장 및 반복 측정이 필요하다. |
| D02 | 구판 WSL과 같은 정책·잠금을 쓰는 계측기만 추가했다. 주 실행기 직접 교체 영향은 대기 7건, 미확정 0건이었다. 설치 전송 오류를 보완한 뒤 실제 계측은 `ENTRY_LIMIT`에서 중단됐다. | 요청 철회나 실행기 교체 없이 기존 결속을 유지했다. 20만 항목 안의 부분 합계로 여유량을 판정하지 않는다. 소유자가 발행한 새 완전한 표본 또는 별도 승인된 계측 예산이 필요하다. |
| D03 | Windows의 고정 출력 batch에서 두 선행 실측의 중앙값 0.885168초를 계획에 고정했다. 후속 실측은 0.791617초였고 출력 해시, 자원 반납, 같은 ID 재조회가 확인됐다. | 같은 장비의 등록 일반 작업에 대한 수용이다. 별도 archive·비동기 검증·회수의 일반화와 두 장비 간 이득은 열려 있다. |
| D04 | 새 고정 시험 회차의 ID·WSL·입력·1회·1,200초·10 TEST_CREDIT 조건을 구현했다. 종전 HOH 예산은 3회 모두 소진됐다. | WSL의 설치 작업기가 정산용 worker 판본과 달라 제출 전에 보류한다. 새 회차 승인과 작업기 일치 후 MHC의 같은 계약으로 단일 지급·재호출을 확인한다. |
| D06 | `python3 cli.py tool-evaluation --help`에서 네 조건과 실행·도구·모델 사용량·숨긴 채점 영수증의 검사를 실행할 수 있다. | 같은 모델과 숨긴 과제를 지원하는 owner가 자료를 내야 실물 효과를 판정할 수 있다. |
| D07·D08 | 공개·실행 신뢰 조건과 정의 관계·공유 발행은 사용자 결정 항목이다. | 실제 결정 원문을 받은 뒤 해당 범위에만 적용한다. |

## 막힘의 원인과 해제 조건

`python3 cli.py development diagnose d02`는 막힌 작업 단계, 관측된 증상, 진단 근거, 책임 소유자, 다음 확인, 해제 조건을 한 번에 보여준다. 작업 ID를 빼면 D01–D08 전체를 읽는다. 결과는 저장된 관측의 시점에 묶인다.

| 질문 | 명령 | 판정 범위 |
|---|---|---|
| 어떤 원인을 대조로 재현했나? | `python3 cli.py development query reproduced-blockers` | D02에서 실행기 해시만 바꾼 경우의 요청 결속 불일치 |
| 어떤 증상의 원인이 아직 불명인가? | `python3 cli.py development query unknown-causes` | 현재 진단만 조회한다. 11월 24일 SSH 단절은 복구 뒤 과거 관측으로 이동했다. |
| 개발하면서 어떤 검증을 준비할 수 있나? | `python3 cli.py development query verification-gaps` | D01 반복 부하, D03 단계 계측, D04 성공 정산, D06 네 조건 대조 |
| 과거에 관측한 제한은 무엇인가? | `python3 cli.py development query historical-blockers` | 당시 입장 거절을 현재 경로의 동작과 독립적으로 조회한다. |

`StatusObservation`은 막힌 단계의 `Blocker`를 가리킨다. `BlockerDiagnosis`는 같은 막힘 ID에 진단 하나를 연결한다. 재현 진단에는 비교 근거와 설명이 필요하다. 원인이 미확인인 진단은 증상과 다음 확인을 반환한다. `clearWhen`은 해소를 판정할 조건이며, 실제 충족 여부는 새 소유자 관측으로 확인한다. 판본 교체의 초기 5건과 13:25 UTC의 6건이 각각의 출처에 남아 있다. 인역강 연구레포는 같은 막힘 ID를 사용해 판본 일관성·네트워크 진단 등 필요한 분야를 연결한다. [연구 분야와 결합하는 SPARQL](../../THE_GREAT_FLOW/data/research-organization/omc-blocker-diagnosis-20261124/HOW_TO.ttl)

## 먼저 진행할 개발

[인역강 판본 전환 연구](../../THE_GREAT_FLOW/data/research-organization/omc-executor-rollout-20261124/HOW_TO.md)에서 대기 요청 5건을 대조했다. 실행기 해시만 바꾸면 0건, 경로와 무관한 출처 설명만 바꾸면 5건이 같은 요청으로 판정됐다. 같은 연구에서 D01–D08에 필요한 연구 분야와 다음 판정 조건을 조회할 수 있다.

| 순서 | 담당 작업 | 구현한 범위와 남은 일 |
|---|---|---|
| 1 | D02 · OMC 배정 | 등록 batch의 `launch plan/run`에 실측 시간으로 경로를 고르는 기능을 연결했다. 클러스터 후보는 기존 보관량 관측에서 여유·부족·재측정 필요를 보여준다. `launch refresh-retained --node`는 owner 결속과 시간·용량 한도 안에서만 표본을 갱신하며, 경합·예산 초과·부분 계측은 기존 표본을 남긴다. Mac 전용 회귀 검사 197건을 통과했다. 11월 26일 계측 전용 릴리스를 병행 등록했다. 주 실행기의 직접 교체가 영향 주는 대기 요청은 7건이다. |
| 2 | D03 · OMC 실측 반영 | 일반 실행 기록에 조정기가 실행을 요청하고 결과를 받을 때까지의 시간을 남긴다. 입력 archive를 미리 올리는 시간과 나중에 검증 자료를 회수하는 시간을 같은 작업으로 묶는 기능이 남았다. |
| 병행 | D01 · OMC 메모리 | 장비의 RAM 입장 조회와 브라우저 회수는 일부 확인했다. 같은 장시간 작업을 반복했을 때의 메모리 안정성을 확인해야 한다. |
| 연계 | D04 · MHC 정산 | 격리 원장의 예산 거절·환불 경로를 확인했다. 새 HOH 성공 영수증에서 시험 크레딧 지급·반납까지 연결한 수용이 남았다. 현재 MHC 변경은 검토할 판본을 정한 뒤 연결한다. |
| 측정 준비 | D05 · OMC 재배치 / D06 · OMC 도구 효과 | 11월 26일 D05는 WSL만 조회 적격이었다. 평가 VM의 SSH는 복구됐고 3 GiB 요청이 메모리 예비량에서 거절됐다. dev-01에는 같은 HOH 실행 프로필이 필요하다. D06은 네 조건의 동일 모델·토큰 예산, 격리 도구 상태, 숨긴 과제, 조건별 실행·회수 기록을 준비한 뒤 측정한다. |
| 사용자 결정 | D07 · 외부 참여 / D08 · 정의 | D07은 METAHUMO 공개 자료와 신뢰 조건, D08은 기존 정의와의 공존·대체 및 공유 KG 발행 여부를 정해야 한다. |

배정 비용을 먼저 연결한 것은 OMC의 개발 우선순위 판단이다. 인역강의 두 경로 비교와 고정 HOH 작업의 후속 실행에서는 실측을 다음 선택에 쓸 수 있음을 확인했다. 일반 실행기의 시간 표본은 측정 구간이 같을 때만 재사용한다. [인역강 재배치 연구](../../THE_GREAT_FLOW/data/research-organization/omc-rebalancing-evaluation-20261121/HOW_TO.md) · [기존 실물 비교](WORKLOAD_MOBILITY_PLAN.md#d05-두-경로-비교--2026-11-22) · [일반 실행기 사용법](PROGRAM_LAUNCH.md#실측-시간으로-실행-경로-선택)

사용자 요청: “파편화 된거 묶어주고 어케 그 개발을 진행해야할지 감좀 잡아줄수 있겟냐 ㅇㅇ?”,
“일단 작업 계획 표준그래프 엔지니어링으로 계획 수립해줘봐봐 ㅇㅇ”.
[정의 색인](WHAT_IS.md#정의-색인)의 기술 요소를 한 바퀴의 순환으로 읽고 순서를 정했다:
**요청 → 자원 선택 → 배치·실행 → 결과 검증 → MHC 정산 → 다음 선택에 반영.**

## 기존 계획을 다시 만들지 않는다

순환의 앞 절반은 이미 계획이 있다. 이 계획은 그 작업 UID를 참조만 하고 세부 단계·담당·예산은 원 계획을 따른다.

| 이 계획 | 맡기는 곳 |
|---|---|
| D01 장비 메모리 안정화 | [메모리 복구 계획](MEMORY_RECOVERY_PLAN.md)의 시작 작업 w01·w02·w16 |
| D02 기준 작업 한 바퀴 | [작업 이동 계획](WORKLOAD_MOBILITY_PLAN.md) W01–W08 |
| D03 실측을 다음 선택에 반영 | 작업 이동 계획 W09 |

기준 작업은 작업 이동 계획이 이미 고른 **HOH 합성 검증**을 기본값으로 둔다. 사용자가 다른 반복 작업을 지정하면 바꾼다.

## 순서

| ID | 담당 | 작업 | 선행 | 옮기는 정의 요소 | 종류 |
|---|---|---|---|---|---|
| D01 | OMC | 장비 메모리 안정화 | 없음 | 운영 기반 | 기존 계획 |
| D02 | OMC | 기준 작업 한 바퀴: 준비→선택→배치·실행→검증·회수 | 없음 | agent cloud, 자원 선택, 배치·실행 | 기존 계획 |
| D03 | OMC | 실측을 다음 선택에 반영 | D02 | 반영, 자원 선택 | 기존 계획 |
| D04 | MHC | 같은 작업의 MHC 정산 연결 | D02 | 정산, 참여 | 새 작업 |
| D05 | OMC | 리밸런싱·하드웨어별 실행 변형의 이득 실증 | D01, D03 | 리밸런싱, 하드웨어 네이티브, 배치·실행 | 새 작업, 측정 |
| D06 | OMC | 도구 증가 효능 4조건 비교 | D02 | 도구 증가 | 새 작업, 측정 |
| D07 | OMC | 외부 참여자의 기여·이용 경로 | D04, D05 | 참여 | 새 작업, 사용자 결정 필요 |
| D08 | OMC | 정의를 KG와 모듈 선언에 반영하는 변경안 | 없음 | 정체성 | 새 작업, 사용자 결정 필요 |

```mermaid
flowchart LR
  D01[D01 메모리 안정화] --> D05[D05 리밸런싱 이득 실증]
  D02[D02 기준 작업 한 바퀴] --> D03[D03 다음 선택에 반영]
  D02 --> D04[D04 MHC 정산]
  D02 --> D06[D06 도구 증가 효능]
  D03 --> D05
  D04 --> D07[D07 외부 참여]
  D05 --> D07
  D08[D08 정의 변경안]
```

D01·D02·D08은 선행이 없어 함께 시작할 수 있다. D05와 D06은 사전에 정한 문턱으로 판정하며,
이득이 없다는 결과도 완료로 남긴다. D04는 시험용 크레딧만 쓰고 실제 결제는 범위 밖이다.

정의 요소 가운데 **철학적 OMC**와 **디멘션 워커가 보는 OMC**는 어떤 작업에도 연결하지 않았다.
앞의 것은 개발 대상이 아니고, 뒤의 것은 사용자가 아직 내용을 밝히지 않았다.

## 사용자 결정이 필요한 곳

- D07: METAHUMO 참여자에게 공개할 자료와 회사 장비·참여 장비에 적용할 신뢰 조건.
- D08: 정의들이 공존인지 대체인지, 변경안을 KG에 올릴지.

**D08 검토안 (2026-11-23, SECONDARY_AI).** 공존안을 선택할 경우 프로젝트 주체 `omc:continuous:omc`에 기존 정의 주장 `urn:omc:definition:claim:cloud`와 그 출처를 연결한다. 사도 주체는 `sym:Character:입체운행구름`이며, KG 판정 `sym:UserVerdict:omc-canonical-abbreviation-2026-08-30`은 약칭 OMC를 확정한다. 모듈 선언에는 프로젝트 주체와 정의 그래프의 주장 ID를 별도 참조로 추가하는 안이다. 하드웨어 배치 기능은 기존 `runtime_role`의 원문을 가리킨다. 공존·대체 선택과 KG 발행 여부는 사용자 판정 항목이다. [10월 17일 사용자 원문](../records/2026-10-17/continuous-tool-growth/user-agent-cloud.txt) · [하드웨어 배치 원문](../records/2026-10-10/hardware-adaptive-placement/user-verbatim.txt) · [기존 정의 그래프](../graph/omc-definitions.jsonld)

## 역할 경계

사용자 결정(2026-11-11): “명확하게 역할구분 드가자”. 아래 표는 **누가 어떤 일과 결정을 맡는지**를 정한다.
사용자 결정(2026-11-22): “각 세션은 자기 저장소에만 커밋한다 이 규칙 제거해줘”. 세션이 다른 저장소를
직접 고치고 커밋할 수 있다. 그때는 그 저장소의 지침을 따르고, 맡은 세션에 무엇을 바꿨는지 알린다.
교차 커밋을 막던 공유 `pre-commit` 훅도 OMC·HOH 양쪽에서 지웠다.

| 역할 | 맡는 일 | 맡지 않는 일 | 저장소 |
|---|---|---|---|
| 입운구(OMC) | 노드 준비·관측, 자원 선택·배정·예약, worker 실행·입력 전달·결과 회수, 상태·재시도·반납, 실측 반영 | HOH 검증 묶음·합격 기준, HOH 릴리스·화면, MHC 지급 규칙 | 이 저장소 |
| HOH | 검증 묶음·테스트 식별자, 합격 기준, 자기 릴리스·공개 되읽기, 개인 관측·기여 화면 | 실행 노드 선택·배정·예약, OMC worker·전달·회수·재시도 경로 | `../HOH` |
| MHC | 검증된 결과의 견적·계약·지급·반납 | OMC 배정·실행 경로, 사용률만으로 지급 | `../metahumocoin` |
| chatgpt-api | 브라우저 탭·요청 수명과 그 API | OMC 운영 주기, HOH 화면 | `../chatgpt-api` |
| ORCA_SETTING | 저장소 가드·캐시 크레딧 | OMC 배정·실행 경로 | `../ORCA_SETTING` |

예를 들어 HOH 검증을 다른 노드에서 돌릴 때 HOH는 검증 묶음과 합격 기준(작업 이동 계획 W02)만 정하고,
어느 노드에서 어떻게 돌릴지(W01·W03–W06)는 입운구가 정한다. D04 정산도 입운구 실행 기록을
D02 산출물로 받으며 입운구 경로를 고치지 않는다.

`check`는 이 경계를 두 군데서 확인한다. 이 계획의 작업은 대상 경로가 담당 저장소 안에 있어야 한다.
위임한 두 계획(메모리·작업 이동)의 작업 29개는 대상 경로 20개가 모두 한 역할에 속하고, 그 역할이
작업 담당자와 같아야 한다. 협력자(collaborator)는 의견을 내는 쪽이라 고칠 수 있는 경로를 넓히지 않는다.
경로 소유 표는 `RoleBoundary` 노드의 `ownsPaths`이며, 각 경로가 그 저장소에 실제로 있는지도 확인한다.

HOH 쪽에도 같은 역할 구분이 그래프로 있다(HOH `graph/omc-boundary.jsonld`). `check`는 HOH의 커밋된 `main`
(없으면 `origin/main`)에서 그 그래프를 읽어 두 역할의 맡는 일·맡지 않는 일이 이 계획과 글자 그대로 같은지 대조하고,
HOH 검사기도 반대로 대조한다. 결과에는 대조한 ref와, 그것이 `origin/main`과 같은지(`SAME_AS_ORIGIN` /
`LOCAL_DIFFERS_FROM_ORIGIN`)를 함께 적는다. 앞의 것이 아니면 일치는 로컬에서만 확인된 것이다.
HOH 체크아웃이 없으면 `NOT_HYDRATED`로 표시하고 통과시킨다.

교차 커밋을 막던 공유 `pre-commit` 훅은 2026-11-22 사용자 결정으로 양쪽에서 지웠다.

## 그래프 계약

정본은 [graph/development-plan.jsonld](../graph/development-plan.jsonld)다. 기존 memory-plan/v1의 Plan, WorkItem, Owner,
SourceArtifact, OutputContract, AcceptanceCriterion, CompetencyQuestion과 OMC·HOH owner UID를 재사용한다.
새 development-plan/v1 어휘는 아래 셋과 그 속성에 한정한다.

| 새 유형·관계 | 방향·기수 | 의미 |
|---|---|---|
| DefinitionElement | — | 정의 색인의 한 요소. 사용자 원문에서 도출한 AI 배치이며 원문 자체가 아님 |
| ExistingWork | — | 다른 계획의 작업 UID를 문자열로 가리키는 참조. sameAs가 아니며 정체성을 합치지 않음 |
| RoleBoundary | Owner당 정확히 1 | 그 담당의 맡는 일·맡지 않는 일·저장소 위치와 소유 경로. 사용자 결정을 근거로 가짐 |
| realizes | WorkItem → DefinitionElement, 1..N | 그 정의를 실제 동작으로 옮기는 데 기여. 완료 증명이 아님 |
| delegatesTo | WorkItem → ExistingWork, 0..N | 이 작업의 수행을 기존 계획에 맡김 |
| dependsOn | WorkItem → WorkItem, 0..N | 후속 → 선행. 이 관계만 DAG |

사용자 원문은 바이트 해시로 고정하거나 인용으로 담고 `USER_PRIMARY`로 둔다. 사용자 인용이 섞인 기록과
설계 문서는 `SECONDARY_AI`이며 문서는 경로만 확인한다. 다른 계획 그래프는 해시로 묶지 않고,
참조한 계획과 작업 UID가 지금도 그 그래프에 있는지만 확인한다. 그래서 원 계획의 단계가 바뀌어도
이 계획은 깨지지 않지만, 참조한 작업이 사라지면 검사가 실패한다.

## 현재 상황 관측 — 2026-11-21

사용자 요청: “그러면 일단 최신 내용을 표준그래프 엔지니어링으로 구축좀 해줘봐 현재 상황을 ㅇㅇ”.
작업 노드의 `PLANNED`와 수용 기준의 `NOT_EVALUATED`는 설계 상태로 그대로 둔다. 실제로 일어난 일은 작업마다
하나의 관측 노드에 따로 두고, 관측은 완료를 주장할 수 없다(`DONE`·`VERIFIED` 같은 값은 거절).

| 새 유형·관계 | 방향·기수 | 의미 |
|---|---|---|
| StatusObservation | 작업·계획당 정확히 1 | 최신 진행 관측. progress는 NOT_STARTED·PREPARED·PARTIAL·BLOCKED 중 하나 |
| observes | StatusObservation → WorkItem 또는 Plan, 1 | 관측 대상 |
| Blocker | — | 진행을 막는 원인. 종류(메모리 압박·장비 용량·사용자 결정·소유 경계), 사용자 결정 필요 여부, 처리할 owner |
| blockedBy | StatusObservation → Blocker, 0..N | BLOCKED이면 1 이상 |
| RouteOption | — | 막힌 작업의 대안. RECOMMENDED는 작업당 최대 1 |
| addresses | RouteOption → Blocker, 1..N | 그 작업의 관측이 가진 막힘만 가리킨다 |
| conflictsWith | RouteOption → SourceArtifact, 0..N | 사용자 결정이 담긴 출처. 이 관계가 있으면 RECOMMENDED가 될 수 없다 |
| decidedBy | RouteOption → SourceArtifact(USER_PRIMARY), 0..N | 사용자가 그 후보를 고른 원문. 작업당 결정된 후보는 최대 1 |

2026-11-22 사용자가 추가 비교 장비로 dev-01을 골랐다. WSL과 평가 VM은 같은 HOH 작업으로 비교를 마쳤다. 두 번째 회차는 네 실행 모두 통과했고 평가 VM의 완료 시간이 23~37% 길어 WSL을 유지했다. 이 결과는 인역강 재배치 연구 홈에도 등록했다. [D05 측정](WORKLOAD_MOBILITY_PLAN.md#d05-두-경로-비교--2026-11-22) · [인역강 연구 기록](../../THE_GREAT_FLOW/data/research-organization/omc-d05-live-comparison-20261122/HOW_TO.md)

2026-11-23 `next-plan --round 2`가 그 네 실행의 영수증과 회수 자료를 다시 검증해 다음 계획에서 WSL을 선택 대상으로 삼았다. 제출 가능 여부는 조회 때마다 WSL 소유자의 현재 조건으로 정한다. dev-01에는 같은 HOH 작업 프로필이 없다. 이날 슬롯·RAM 사전 조회는 통과했지만 02:06 UTC에 물리 thin pool 사용률이 99.16%여서 전체 검사 요청은 scratch 입장 단계에서 거절됐다.

마지막 규칙은 같은 날의 실수에서 나왔다. 평가 VM을 12 GiB로 되돌리자는 추천이 11월 10일 사용자 승인으로
그 VM을 8 GiB로 줄인 결정을 뒤집는다는 것을 확인하지 않고 나왔다. 검사기와 SHACL `RecommendationShape`가 이 경우를 거절한다.

시점 관측(swap·VM 용량·시장 상태 등)은 `LIVE_OBSERVATION` 출처에 실행한 명령·날짜·결과로 남긴다.
파일 바이트가 아니므로 `check`는 다시 측정하지 않는다. 현재 값이 필요하면 출처의 명령을 다시 실행한다.

```sh
python3 scripts/development_plan.py status                    # 작업별 관측·막힘·D05 후보
python3 scripts/development_plan.py query blocked             # 막힌 작업
python3 scripts/development_plan.py query user-decisions      # 사용자 결정을 기다리는 막힘
python3 scripts/development_plan.py query recommended-route   # D05 두 번째 경로 추천
python3 scripts/development_plan.py query decision-conflicts  # 이전 사용자 결정과 충돌하는 후보
```

## 조회와 검사

```sh
python3 scripts/development_plan.py check
python3 scripts/development_plan.py query next        # 지금 시작할 수 있는 작업
python3 scripts/development_plan.py query unrealized  # 작업에 연결하지 않은 정의 요소
python3 scripts/development_plan.py show d05
```

`python3 cli.py development query implementation-focus`는 우선 개발 대상을 반환한다.
`python3 cli.py development check`는 인역강의 고정 Python 환경에서 RDF·SHACL, 질의 결과, 출처와 소유 경계를 검사한다.

2026-11-23 검사는 131개 노드와 1,256개 triple에서 SHACL 대상(작업 8·정의 요소 13·기존 작업 참조 3·역할 5·관측 9·막힘 8·경로 후보 5), SPARQL 14개 질문의 정확한 UID 답,
고정 원문 13개의 바이트, 위임한 작업 UID 12개의 존재, 위임한 계획의 작업 29개·경로 20개의 역할 경계를 확인했다.
관측 회귀 3개는 사용자 원문이 아닌 출처로 내린 경로 결정과 결정된 후보 2개(검사기와 SHACL), 완료 주장, 막힘 없는 BLOCKED, 관측 누락·중복, 뒤집힌 observes, 사용자 결정 없이 풀리는 결정 막힘,
경로를 가진 시점 관측, 사용자 결정과 충돌하는 추천(검사기와 SHACL 양쪽), 사용자 결정이 아닌 충돌 출처, 추천 2개,
작업에 없는 막힘을 가리키는 후보, 쓰이지 않는 막힘을 거절한다. 기존 회귀 12개는
`python -B -m unittest tests.test_development_plan`으로 실행하며 순환·뒤집힌 관계·권위 승격·근거 없는 완료·
정의 누락·없는 위임 대상·바뀐 원문·틀린 질의 답·빈 SHACL 대상, 그리고 HOH가 입운구 경로를 맡거나
입운구가 HOH 경로를 고치는 경우, 주인 없는 경로, 두 역할이 겹치는 경로, 사용자 결정 없는 역할 정의를 거절한다.
이는 계획의 구조와 출처 검사이며 순서가 옳다는 증명이나 실행 결과가 아니다.
