# 입운구 개발 순서 계획

2026-11-10 · SECONDARY_AI 설계(Claude). 독자: 사용자와 OMC 작업을 시작하는 담당자.
**D01–D08의 상위 수용 판정은 열려 있다.** 구현한 기능과 남은 개발은 `python3 cli.py development`에서, 장비에서 확인한 결과와 막힌 조건은 `python3 cli.py development status`에서 조회한다.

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

- D07: 어떤 기기·사람까지 참여시키고 무엇을 밖에 공개할지.
- D08: 정의들이 공존인지 대체인지, 변경안을 KG에 올릴지.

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

2026-11-22 갱신: 사용자가 D05의 dev-01 경로를 골랐고(`decidedBy`), 승인된 유휴 세션 정리로 swap 압박이 줄었다.
남은 막힘은 dev-01에 같은 cluster-job owner를 설치할 root 권한, HOH 실행기의 WSL 고정(그 코드는 HOH main에 미커밋),
새 목적지와 비교 예산에 대한 사용자 승인이다. `query user-decisions`가 사용자 결정이 필요한 것만 돌려준다.
같은 날 사전 등록 비교를 평가 VM으로 실행해 HOLD_BASELINE이 나왔다([결과](WORKLOAD_MOBILITY_PLAN.md#d05-두-경로-비교--2026-11-22)). HOH 노드 고정과 예산 막힘은 풀렸다. 평가 VM 저장 지연은 job TMPDIR를 NVMe로 옮겨 해결했고, 2회차 비교는 네 실행 모두 통과한 뒤 평가 VM이 23~37% 느려 HOLD_BASELINE이 나왔다.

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

검사 범위: 126개 노드·1,208 triples, 실제 SHACL(작업 8·정의 요소 13·기존 작업 참조 3·역할 5·관측 9·막힘 9·경로 후보 5), SPARQL 14개 질문의 정확한 UID 답,
고정 원문 13개의 바이트 대조, 위임한 작업 UID 12개의 존재 확인, 위임한 계획의 작업 29개·경로 20개의 역할 경계.
관측 회귀 3개는 사용자 원문이 아닌 출처로 내린 경로 결정과 결정된 후보 2개(검사기와 SHACL), 완료 주장, 막힘 없는 BLOCKED, 관측 누락·중복, 뒤집힌 observes, 사용자 결정 없이 풀리는 결정 막힘,
경로를 가진 시점 관측, 사용자 결정과 충돌하는 추천(검사기와 SHACL 양쪽), 사용자 결정이 아닌 충돌 출처, 추천 2개,
작업에 없는 막힘을 가리키는 후보, 쓰이지 않는 막힘을 거절한다. 기존 회귀 12개는
`python -B -m unittest tests.test_development_plan`으로 실행하며 순환·뒤집힌 관계·권위 승격·근거 없는 완료·
정의 누락·없는 위임 대상·바뀐 원문·틀린 질의 답·빈 SHACL 대상, 그리고 HOH가 입운구 경로를 맡거나
입운구가 HOH 경로를 고치는 경우, 주인 없는 경로, 두 역할이 겹치는 경로, 사용자 결정 없는 역할 정의를 거절한다.
이는 계획의 구조와 출처 검사이며 순서가 옳다는 증명이나 실행 결과가 아니다.
