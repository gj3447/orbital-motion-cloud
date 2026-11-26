# HOH 검증 작업 이동 계획

2026-11-10 · SECONDARY_AI 설계. 독자: OMC 실행기 담당자와 HOH 검증·배포 담당자.
**계획 그래프와 검사·조회는 구현했다. W01–W10의 실행 상태는 모두 PLANNED이며 원격 검증·배포 완료를 뜻하지 않는다.**

사용자의 요청은 “해당 내용 표준그래프 엔지니어링으로 구축해서 작업 계획좀 세워줘봐봐 ㅇㅇ”다.
[선행 연구 원문](../../THE_GREAT_FLOW/data/research-organization/omc-workload-mobility-20261110/HOW_TO.source)의
SHA-256 `6be0249b91ea2611418f2febb6c6ebc26645d93b2b2ee6e3d42aefb2d19ce437`,
연구 모듈 commit `da22a10d3472ce861a0b55a7b8eb4a4a02300423`을 그래프에 결속했다.
기존 [프로그램 실행](PROGRAM_LAUNCH.md), [비용·신뢰도 선택](RESOURCE_SELECTION.md),
[메모리 계획](../graph/memory-recovery-plan.jsonld)을 이어 쓰며 해당 실행기를 복제하지 않는다.

## 목표와 범위

첫 수용 목표는 **dev-01이 입장 불가일 때 다른 허용 물리 호스트에서 같은 HOH 합성 검증을 실행하고
지정 검사 전체의 결과·스크린샷·trace를 회수하는 것**이다. 같은 물리 호스트의 다른 VM만 사용한 결과를
물리 장애 분산으로 확대하지 않는다. 후보가 실제로 이 조건을 만족하는지는 W01/W03에서 확인한다.

현재 개인 Windows에 Python/CUDA 작업 경로가 있지만, Node·Playwright 실행 준비를 확인한 것은 아니다.
W01은 기존 owner·소스 공개 범위 안에서 개인 Windows native 환경 또는 준비 가능한 Linux worker를
비교하고 플랫폼별 실행물을 정한다. 이미지 이름만으로 Windows/Linux/ARM 호환성을 가정하지 않는다.
환경 준비가 안 된 후보는 대기열에 무한히 넣지 않고 필요한 runtime과 owner 연결을 명시한다.

첫 범위는 합성 프로필과 테스트용 저장소다. 실제 계정·인증·운영 데이터 쓰기와 공개 배포는 W10의
기존 HOH release 경로에 둔다. 일반 작업 선택에 MHC 비용 모델을 재사용하더라도 결제를 자동 발생시키지 않는다.

## 순서와 완료 조건

| ID | 담당 | 작업 | 선행 | 다음 단계에 넘길 핵심 결과 |
|---|---|---|---|---|
| W01 | OMC | 실행 요구·대체 노드 준비 확인 | 없음 | 물리 호스트·owner·판본·지원 능력·관측 시각·탈락 이유 |
| W02 | HOH | 검증 묶음 고정 | W01 | source/lock/vendor/runtime/verifier digest와 검사 ID 목록 |
| W03 | OMC | 제한된 worker 환경 준비 | W01 | 검증한 runtime·플랫폼·한도·취소·프로세스 반환 계약 |
| W04 | OMC | 입력 전달·결과 회수 | W02, W03 | 전달 digest와 report/screenshot/trace manifest |
| W05 | OMC | 준비·비용 기반 배정과 owner admission 연결 | W03, W04 | 후보별 이유·정책 판·선택 노드·실제 예약 |
| W06 | OMC | 상태·재조회·재시도·반납 | W05 | job/attempt/owner-run, 실행 세대, 기한과 누적 예산 |
| W07 | HOH | 다른 물리 노드에서 실제 브라우저 검증 | W02, W04, W06 | 모든 지정 검사 결과와 회수된 증거 |
| W08 | OMC | 장애·단절·취소 수용 | W06, W07 | 자기 합성 작업의 중복 효과·잔류 프로세스·반납 결과 |
| W09 | OMC | 실측을 다음 배정에 반영 | W07, W08 | 근거 job ID와 다음 선택에 실제 사용된 값 |
| W10 | HOH | 기존 릴리스·공개 되읽기 | W07, W08 | 검증한 exact commit, canary, 공개 readback, rollback |

```mermaid
flowchart LR
  W01[W01 실행 계약] --> W02[W02 HOH 묶음]
  W01 --> W03[W03 worker 준비]
  W02 --> W04[W04 입력·결과 전달]
  W03 --> W04
  W03 --> W05[W05 배정·예약]
  W04 --> W05
  W05 --> W06[W06 복구·반납]
  W02 --> W07[W07 원격 브라우저 수용]
  W04 --> W07
  W06 --> W07
  W06 --> W08[W08 장애 수용]
  W07 --> W08
  W07 --> W09[W09 실측 피드백]
  W08 --> W09
  W07 --> W10[W10 운영 배포]
  W08 --> W10
```

W02와 W03은 W01 이후 독립적으로 진행할 수 있다. W09는 다음 배정의 개선 단계이며 W10의 필수
선행 조건으로 넣지 않았다. 이 도식은 준비된 단계의 계획 순서이며 에이전트를 자동 생성하지 않는다.

- M1: W01–W07에서 실제 다른 물리 호스트의 검증과 결과 회수.
- M2: W08에서 응답 유실·중단·취소 이후 중복 효과 방지와 반납.
- M3: W09에서 다음 소비자가 실제 이전 결과를 사용하는지 확인. 속도 개선은 같은 기준선과 별도 비교.
- M4: W10에서 사용자에게 해당 코드가 실제로 제공되는지 확인.

각 작업의 구체적 inputContract, output requiredFields, negativeCases, onFailure, rollback은
[JSON-LD 정본](../graph/workload-mobility-plan.jsonld)에 있다.
계획 기본 예산은 로컬 계약 검사 60초·256MiB, 실물 시험은 job당 최대 3 attempts·전체 30분으로 제안했다.
선택 owner의 더 작은 한도가 우선하며, 실제 RAM/디스크 요구량과 기존 배포 예산은 착수 때 고정한다.
이 수치를 운영 설정에 적용하거나 기존 누적 예산을 초기화하지 않았다.

## 실패 처리

| 관측 | 다음 행동 |
|---|---|
| 시작 전 메모리/예약 거절 | W05에서 다른 적격 후보 선택 |
| 실행 환경 미준비 | W03에서 정확한 환경 준비 |
| 제품 assertion 실패 | W02에서 제품·검증 입력 수정; 실패를 남김 |
| 확인된 worker 장애 | W06에서 같은 job의 제한된 새 attempt |
| 실행 여부 불명확 | W06에서 같은 owner run 조회; 무조건 재제출 금지 |
| 결과 누락·hash 불일치 | W04에서 회수 복구·검증; PASS 금지 |
| 부모 시간·횟수·비용 소진 | 중지하고 W01에서 필요한 조건 변경을 확인 |

노드 선택은 실행 권한과 다르며 실제 owner가 최종 admission한다. 기존 사용자 승인 범위는 유지한다.
작업마다 다시 승인을 요구하는 절차를 추가한 것이 아니다. 이번 계획 자체로 다른 회사 노드에 개인 소스를
전송하거나 공유 한도를 바꾸지는 않는다.

## 그래프 계약

기존 memory-plan/v1의 Plan, WorkItem, Owner, RuntimePath, SourceArtifact, OutputContract,
AcceptanceCriterion, CompetencyQuestion을 재사용한다. OMC/HOH/인역강 owner와 Codex agent UID도
기존 값을 재사용했다. 새 workload-mobility/v1 어휘는 이 계획의 속성과 FailurePolicy에 한정한다.
`relatedPlan`은 앞선 메모리 계획 UID를 가리키는 문자 참조이며 sameAs/상속 관계가 아니다.

| 관계 | 방향·출발점별 기수 | 의미 |
|---|---|---|
| assignedTo | WorkItem/OutputContract → Owner, 1 | 구현 책임; 실제 실행 권한 발급이 아님 |
| maintainedBy | RuntimePath → Owner, 1 | 코드 소유자 |
| dependsOn | WorkItem → WorkItem, 0..N | 후속 → 선행. 이 관계만 DAG |
| targets | WorkItem → RuntimePath, 1..N | 해당 owner가 수정할 코드 접점 |
| evidence | WorkItem → SourceArtifact, 1..N | 설계 근거이며 완료 증거가 아님 |
| expectsOutput | WorkItem → OutputContract, 1 | 생성할 산출물 계약 |
| expectedProducer | OutputContract → WorkItem, 1 | 산출물의 예정 생산자 |
| requiresOutput | WorkItem → OutputContract, 0..N | 직접 선행 작업의 산출물과 정확히 일치 |
| acceptance | WorkItem → AcceptanceCriterion, 1 | 작업별 독립 수용 기준 |
| workItems | Plan → WorkItem, 현재 10 | 계획 범위. 범위 변경은 검사 계약도 명시적으로 변경 |
| nextWork | FailurePolicy → WorkItem, 1 | 실패 후 돌아갈 계획 단위; 자동 실행 아님 |
| prov:wasDerivedFrom | Plan/WorkItem → SourceArtifact, 1..N | 선행 연구에서 도출한 설계 |
| prov:wasAttributedTo | Plan/WorkItem → prov:SoftwareAgent, 1 | AI 작성 귀속 |

작업의 relationshipStatus는 PROPOSED이고 연결의 의미는 해당 작업의 inputContract/onFailure/담당 코드와
함께 읽는다. 연구 원문과 공공 문서의 authority는 별도로 유지한다. 외부 URL은 REFERENCE_ONLY이며
현재 바이트·설치·실행의 검증 증거로 사용하지 않는다. runtime baseline SHA는 당시 작업 사본 식별자이고
배포 commit 또는 최신 실행물 인증이 아니다. 변경 착수 시 기존 변경과의 차이를 다시 확인한다.

JSON-LD→RDF는 inline context만 사용하고 외부 context/import·네트워크 SPARQL을 금지한다.
RDF의 다중 값은 집합이다. 배열 순서가 중요한 작업 순서는 ordinal과 dependsOn으로 명시했다.
JSON key 순서와 중복 표현은 RDF 변환에서 보존하지 않으므로 변환 전 중복 key/ID/relation을 거절한다.
Mermaid는 작업 의존성만 투영하므로 출처·권위·실패 정책·산출물 필드는 정본과 질의에서 읽어야 한다.

## 읽기 도구와 실제 검사

`scripts/workload_plan.py`는 check/query/show/export만 제공하며 작업을 제출하지 않는다.
기존 인역강 graph-engineering의 잠긴 Python 환경(RDFLib 7.6.0, pySHACL 0.40.2)을 재사용한다.
시스템 Python에 의존성이 없으면 기존 sibling 환경을 사용한다. 다른 위치에서는 OMC_GRAPH_PYTHON을
그 환경의 Python으로 지정한다. 자동 설치나 새 그래프 DB는 없다.

```sh
python3 scripts/workload_plan.py check
python3 scripts/workload_plan.py query next
python3 scripts/workload_plan.py query remote-proof
python3 scripts/workload_plan.py query release
python3 scripts/workload_plan.py query unknown
python3 scripts/workload_plan.py query product
python3 scripts/workload_plan.py query handoffs
python3 scripts/workload_plan.py show w07
python3 scripts/workload_plan.py export
```

나머지 질의는 hoh, evidence, unverified다. query 인자를 생략하면 9개 질문을 모두 조회한다.
`--research-source`로 같은 고정 원문 파일의 다른 위치를 지정할 수 있다. 해시가 다르면 거절하며
새 핀으로 자동 교체하지 않는다. 입력 판본과 RDF 의미 검사가 통과해도 실행 상태는 NOT_STARTED다.

검사: 64개 노드·742 triples, 실제 SHACL(WorkItem target 10개), SPARQL 9개 질문의 정확한 UID 답,
JSON-LD/Turtle 동형성, 연구 원문 바이트 대조가 통과했다.
13개 회귀에서 순환 의존성·깨진/뒤집힌 참조·산출물 누락·권위 승격·근거 없는 완료,
제품 실패의 worker 재시도 오분류·UNKNOWN 재제출·다른 질문 답·변경된 원문·비어 있는 SHACL target을 거절했다.
테스트는 기존 graph 환경에서 `python -B -m unittest tests.test_workload_plan -v`로 실행한다.
이는 로컬 계획·조회·검사 범위이며 원격 worker·HOH 제품·운영 배포의 성공 검사가 아니다.

기존 `scripts/graph_checks.py`의 inventory/owner checker에도 등록했다. 전체 OMC의 무관한 검사를
이번에 모두 새로 실행한 것은 아니다. 다른 세션의 실행기 수정은 그대로 보존했다.

## 후속 실행 관측 — 2026-11-11

계획 정본의 PLANNED는 당시 설계 상태로 보존한다. 실제 실행 관측은 기존 OMC run과 HOH 검증
artifact가 소유하며, [HOH 작업 기록](../../HOH/backend/docs/FEEDBACK_CONTROLS.md)의 후속 절에서 읽는다.
`feedback-browser-verify-20261111-03`이 개인 WSL의 기존 cluster-job/cgroup 경로에서 성공했다.
분리 후보의 서버 41개·전체 타입·브라우저 46개 검사와 artifact 8개 회수/해시 대조를 확인했다.
이 결과는 W01–W04와 W07의 해당 후보 경로를 실제로 사용한 근거다. W05의 비용 기반 자동 선택,
W08의 전체 fault campaign, W09의 실측 기반 다음 선택, W10의 최신 main 통합·공개 배포는 완료로 올리지 않는다.

`deploy/configure_feedback_task.py`는 기존 idle owner와 task·한도를 보존하는 확장을 적용한다.
`scripts/cluster_job.py`의 stage는 선언한 실제 bytes로 사전 용량을 확인하고 스트림 크기를 강제한다.
`scripts/cluster_owner.py`는 지원 capability를 조회하여 해당 옵션을 보내며 구형 owner 경로를 유지한다.
기존 native의 정확한 판본에 이 좁은 수정만 반영했고 무관한 최신 실행기 변경을 배포하지 않았다.
HOH의 `scripts/feedback-cluster.py`가 고정 입력·압축 전송·native 제출·증거 회수와 부모 retry 예산을 소비한다.
원격 cap·reserve·동시성은 유지했으며 다른 세션의 실패 자료는 삭제하지 않았다.

## D05 비교 준비와 이전 검증의 재확인

같은 프로그램이 **서로 다른 물리 호스트 두 곳**에서 현재 실행 후보가 될 수 있는지 OMC 루트에서 조회한다.
각 실행 프로필의 owner 관측과 실행물 검사를 사용하고, 마지막 프로필까지 조회한 시점에 관측 TTL을 다시 확인한다.
WSL·VM의 물리 호스트는 카탈로그의 `physical_host_uid`로 묶는다. 물리 호스트가 미확인인 후보는 쌍을 이루는 데 쓰지 않는다.

```sh
python3 cli.py launch compare-plan hoh-feedback-browser --memory 3G
```

`TWO_PHYSICAL_ROUTES`이면 입력 판본·작업 예산·HOH 검사 목록을 맞출 단계다. `INSUFFICIENT_PHYSICAL_ROUTES`는 종료 코드 2와 함께 후보별 사유를 돌려준다. 두 결과 모두 조회이며 실제 예약은 각 owner가 실행 시점에 처리한다.

이미 회수한 HOH 합성 브라우저 실행은 OMC 영수증과 HOH의 결과 파일을 함께 읽어 재검증할 수 있다. 아래 경로는 두 저장소가 같은 상위 디렉터리에 있는 경우다.

```sh
run_id=feedback-browser-verify-20261111-03
artifact_dir="$(cd "../HOH/.usl/local/feedback-20261110/remote/$run_id" && pwd -P)"
python3 cli.py launch verify-feedback "$run_id" --artifacts "$artifact_dir"
```

2026-11-21 조회에서는 3 GiB의 `hoh-feedback-browser`에 개인 Windows WSL 한 곳만 등록·적격이었다. 11월 11일의 원본 후보를 대조해 브라우저 검사 46개와 보고서·스크린샷 6개·trace 등 8개 파일(4,316,827 bytes)을 확인했다. 당시 성공 실행의 native 경과 시간은 28.231초다. 입력 준비부터 산출물 회수까지 동일 시계로 측정한 두 번째 장비의 관측이 없어 이 값으로 배치 이득을 계산할 수 없다. [인역강 후속 연구 기록](../../THE_GREAT_FLOW/data/research-organization/omc-feedback-route-preflight-20261121/HOW_TO.md)

**다음 실장비 비교에 필요한 소유자별 입력**

- HOH(W02·W07)는 같은 합성 후보·검증기·검사 ID와 기대 산출물을 두 경로에 고정한다. 이전 결과는 기준 커밋 `8767780de623`에 분리 패치를 적용한 후보이며 archive SHA-256은 `4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5`다. 기존 전송 범위는 개인 WSL이고 이전 검증은 3회 예산을 모두 사용했다.
- OMC(W01·W03·W05)는 동일 프로그램의 두 번째 허용 목적지, Linux x64·Node·Playwright·브라우저 판본, 물리 호스트 ID와 예약·취소·반납 경로를 확인한다. `hoh-ci-acceptance`는 검사 계약이 달라 이 후보의 두 번째 표본으로 집계할 수 없다.
- 2026-11-21 OMC 두 번째 목적지 조회(읽기 전용, 설치·예약 없음). 11월 11일 실행의 cgroup peak는 3 GiB 한도 중 2,700,804,096 bytes라 요청량을 줄일 수 없다.
  `inspect-eval-01`(DW, `host:proxmox`)은 owner가 유휴이지만 VM 전체 RAM이 [실행 문서](PROGRAM_LAUNCH.md#hoh-평가-vm-실행-연결--2026-11-10)의 12 GiB가 아니라 7,874 MiB였고 가용 6,883 MiB에서 작업 3 GiB+예비 4 GiB를 입장시킬 수 없다. Node·Playwright 브라우저도 확인되지 않았고 `configure_feedback_task.py`는 개인 WSL owner만 받는다.
  `dev-01`은 Node 24와 Playwright Chromium이 있고 입장 여유도 있으나 swap 8 GiB가 가득 차 있어 D01 전에는 시간 비교에 쓰지 않는다. Mac 두 곳은 작업 한도 1 GiB, DGX·DellTower·DTD·airo는 METAHUMO 권한이라 제외했다.
  따라서 두 번째 경로는 평가 VM RAM 복원, 그 VM의 예비량 변경, D01 뒤 `dev-01` 사용 중 하나에 대한 사용자 결정이 필요하다.
- D05의 새 비교는 두 경로에 대한 소유자 조건과 비교 예산이 갖춰진 뒤 시작한다. 조정기의 동일 시계로 결과 회수까지 측정하고, 실패·재시도·회수 공백도 같은 실행 ID에 남긴다. W09의 소비 근거는 다음 배정이 실제로 읽은 판본과 이전 실행 ID다. [인역강 비교 연구](../../THE_GREAT_FLOW/data/research-organization/omc-rebalancing-evaluation-20261121/HOW_TO.md)

### D05 두 경로 비교 — 2026-11-22

사용자 지시: “할만한거 다 해줘봐 너무 지엽적인거에 허락 맡지말고 알아서좀 해줘봐봐”. dev-01은 cluster-job owner 설치에 root가 필요해 지금 쓸 수 없고,
HOH 실행기는 WSL을 고정한 채 HOH main에 미커밋이라 OMC가 고치지 않는다. 그래서 sudo가 열린 평가 VM을 두 번째 경로로 썼다.

- `deploy/configure_cluster_reserve.py`로 `inspect-eval-01` owner 예비량을 4 GiB → 3.5 GiB로 낮췄다(비교 동안만, 끝나면 같은 명령으로 4096 MiB 복원). 이전 정책은 owner 옆 `owner.before-reserve-<sha>.json`에 있다.
- `deploy/configure_feedback_task.py --node inspect-eval-01`로 WSL과 같은 worker(`b3ac9757…`)를 설치했다. 이 설치기는 이제 노드를 받으며 기존 프로필을 지우지 않는다.
- `launch compare-plan`이 `TWO_PHYSICAL_ROUTES`(host:proxmox, host:windows-metahumo)를 돌려줬다.
- `scripts/mobility_compare.py`가 실행한다. HOH의 `package()`는 읽기만 하고 archive가 고정값 `4f6aea7a…`와 다르면 거절한다. 올리기·배치·실행·회수는 OMC 몫이라 여기서 한다. 회수는 owner 권한 경로(`owner_command`)로 한다.

**사전 등록(결과를 읽기 전에 커밋).** 인역강 HOW_TO 4단계 규칙을 그대로 쓴다. A = WSL(현 배치), B = 평가 VM.
순서는 A1(`d05-wsl-20261122-01`) → B 준비 실행(`d05-eval-20261122-01`, 도구 설치가 섞여 판정 제외) → B1(`-02`) → B2(`-03`) → A2(`d05-wsl-20261122-02`).
지표는 출력 PASS인 실행의 조정기 총시간(올리기부터 회수 검증까지)이고, 동기 호출이라 재조회 공백은 0이다.
두 쌍(A1·B1, A2·B2) 모두 보수적 이득 ≥ 5 ms이면서 기준의 ≥ 10%면 B 채택, 아니면 기준 유지다. 음수 이득도 남긴다.
예산은 5회·회당 1,200초·합계 1,800초다. 준비 실행의 추가 시간은 이동 손익분기점 계산에 따로 쓴다.

```sh
python3 scripts/mobility_compare.py run --id d05-eval-20261122-02 --on inspect-eval-01
python3 scripts/mobility_compare.py ledger
python3 scripts/mobility_compare.py decide
```

**결과(2026-11-22).** 사전 규칙대로 **HOLD_BASELINE**(WSL 유지)이다. 후보 경로가 한 번도 출력 검사를 통과하지 못해 예산 5회 중 4회 안에 A-B-B-A 쌍을 만들지 못했다. 결과를 본 뒤 예산을 늘리지 않았다.

| 실행 | 경로 | 결과 | 조정기 총시간 | native | 원인 |
|---|---|---|---|---|---|
| `d05-wsl-20261122-01` (A1) | WSL | PASS, 브라우저 검사 46 | 145.3초 | 29.4초 | — |
| `d05-eval-20261122-01` (준비, 제외) | 평가 VM | FAIL | 147.2초 | 114.6초 | Chromium이 `libatk-1.0.so.0` 없음 |
| `d05-eval-20261122-02` (B1) | 평가 VM | FAIL | 27.9초 | 2.7초 | Playwright 의존성과 함께 설치된 시스템 CJK 글꼴이 worker의 개인 Noto 검사를 가림 |
| `d05-eval-20261122-diag` (제외) | 평가 VM | FAIL | 235.4초 | 211.7초 | 집중 테스트 28개가 영속성 단계에서 5초 제한 초과 |

- **이식성**: worker는 라이브러리 6개만 개인 폴더에 받는다. WSL에는 나머지가 시스템에 있어 드러나지 않았다. OMC가 평가 VM에 Playwright 공식 Chromium 의존성 74개를 설치했고, 그중 개인 글꼴 검사를 가린 `fonts-wqy-zenhei`·`fonts-unifont`는 제거했다.
- **저장 지연**: 4 KiB 동기 쓰기 200회가 평가 VM 29.2초(146 ms/회), WSL 0.074초(0.37 ms/회), dev-01 0.462초(2.31 ms/회)였다. HOH 영속성 테스트는 이 지연에 민감해 HDD 기반 VM에서 통과하지 못한다. 메모리를 늘려도 해결되지 않는다.
- WSL의 조정기 총시간 145초 중 native 실행은 29초다. 나머지 약 116초는 owner 입장·전송·회수다. 이 오버헤드도 이동 손익에 들어간다.
- 평가 VM 예비량은 4 GiB로 복원했다. feedback 작업과 Chromium 의존성은 남겨 두었고 compare-plan에서는 예비량 때문에 다시 제외된다.

다음 비교는 동기 쓰기가 2.31 ms인 dev-01이다. 같은 cluster-job owner 설치에 root가 필요하고, root 디스크가 97%(여유 7.6 GB)라 보관 경로를 먼저 정해야 한다. 남은 예산 1회는 쓰지 않았다.

**저장 지연 해결(2026-11-22, 사용자 지시 “디스크 동기쓰기 지연 해결할수 있는 방법이 있냐”).** 평가 VM의 원래 디스크는 NFS 저장소 `data20tb-backup`의 qcow2이고, 그 NFS는 data-01 VM을 거쳐 USB 외장 HDD에 쓴다.
작업 공간 전체(실행 보관 16 GB, 캐시 4.1 GB, 디스크 예비 20 GiB)는 호스트 NVMe 여유에 들어가지 않는다. 실패한 HOH 테스트는 모두 `os.tmpdir()`에 쓰므로 job의 `TMPDIR`만 옮겼다.

- Proxmox: 호스트 NVMe root에 VM 디스크 전용 디렉터리 저장소 `omc-fast`(`/var/lib/omc-fast`)를 만들고, 8 GB raw 디스크를 VM309 `scsi1`로 재시작 없이 붙였다.
- VM: 빈 8 GB 디스크만 ext4(`omc-fasttmp`)로 만들어 `/var/lib/omc-hoh-fasttmp`에 `nofail`로 마운트했다. `hoh-ci` 소유, 권한 0700이다. 동기 쓰기는 2.17 ms/회다.
- `scripts/cluster_job.py`: owner 정책의 선택값 `tmp_root`가 있으면 job TMPDIR를 `tmp_root/<run id>`로 둔다. 디스크 사용 집계에 포함하고, 종료가 확인된 실행 뒤에 지운다. 값이 없는 owner의 동작은 그대로다.
- `deploy/install_cluster_runner.py`로 이 실행기(`332643eb…`)와 `tmp_root`를 평가 VM에만 배포했다. 별도 마운트·다른 장치·job 계정 소유·0700이 아니면 설치를 거절하고, 바뀌는 정책 값은 `runner`와 `tmp_root`뿐이다.

검증 실행 `d05-eval-20261122-fasttmp`(판정 제외, 예산 5회째)는 PASS했다. 브라우저 검사 46, 집중 테스트·타입 검사 PASS, 조정기 268.6초, native 240.0초, peak 1.79 GiB였다. 실행 뒤 임시 디렉터리는 비었고 예비량은 4 GiB로 복원했다.
평가 VM은 이제 출력 조건을 만족하지만 단일 실행 기준 WSL(145.3초)보다 느리다. 이 차이를 판정하려면 새 사전 등록과 예산이 필요하다.

되돌리기: owner 옆 `owner.before-tmp-<sha>.json`을 정책으로 복원하고 카탈로그의 `catalog.before-tmp-*.json`과 맞춘다. 그 뒤 VM에서 마운트·fstab 항목을 지우고, `qm set 309 --delete scsi1`, `pvesm remove omc-fast`를 실행한다.

**2회차 사전 등록(2026-11-22, 실행 전에 커밋).** 사용자 지시 “ㅇㅇ 싹다 해줘 내 허락 맡지말고 바로바로 진행해줘봐”. TMPDIR 이전 뒤 같은 규칙으로 다시 비교한다.
순서는 `d05-r2-wsl-01` → `d05-r2-eval-01` → `d05-r2-eval-02` → `d05-r2-wsl-02`(A-B-B-A, 캐시가 차 있어 준비 실행 없음)이고, 예산은 4회·회당 1,200초·합계 1,800초다.
지표와 문턱은 1회차와 같다(두 쌍 모두 보수적 이득 ≥ 5 ms이면서 ≥ 10%면 채택). 비교 동안만 평가 VM 예비량을 3.5 GiB로 낮춘다.
`python3 scripts/mobility_compare.py decide --round 2`가 판정한다.

2회차 판정은 다음 동일 HOH 작업의 읽기 전용 배정 계획으로 소비한다. 이 명령은 고정 ledger의
네 실행 ID·예산·archive, 현재 HOH `package()`의 candidate digest, 두 물리 host, positive duration,
각 cluster owner 영수증과 회수 artifact를 먼저 대조한다. 과거 A-B-B-A의 판정은
`selection.historical_decision`에 남는다. 현재 계획은 아래의 판본 대조 뒤 소유 실행기의
입장 조건을 다시 조회한다. 1회차는 출력 PASS인 고정 A-B-B-A를 완성하지 못해 다음 계획 입력에서 제외한다.

```sh
python3 cli.py launch feedback-plan
```

**2회차 결과(2026-11-22).** 네 실행 모두 PASS(브라우저 검사 46)였다. 사전 규칙대로 **HOLD_BASELINE**이다.

| 쌍 | WSL | 평가 VM | 이득 |
|---|---|---|---|
| A1·B1 (`d05-r2-wsl-01`·`d05-r2-eval-01`) | 141.108초 | 173.926초 | −32.818초 (−23.3%) |
| A2·B2 (`d05-r2-wsl-02`·`d05-r2-eval-02`) | 143.429초 | 196.700초 | −53.271초 (−37.1%) |

A2는 처음 제출 때 WSL owner가 다른 HOH CI 작업으로 입장을 거절해(`WAITING`, 시작 안 함) 같은 ID로 재개했다. 비교 뒤 평가 VM 예비량은 4 GiB로 복원했다.
이 HOH 합성 검증 작업은 WSL에 두는 것이 맞다. 평가 VM은 CPU 2개분 cgroup, NFS 위 작업 공간 때문에 출력 조건을 지켜도 느리다. 이 결론은 이 작업·이 날짜의 두 쌍에 한정한다.

### 같은 판본의 단계별 시간 예측 — 2026-11-23

조정기의 준비·실행·검증 자료 회수·전체 시간을 초 단위로 비교한다. 각 경로의 첫 실행이 끝난 후 시작한 두 번째 실행을 대상으로, 첫 번째 시간만 예측값으로 삼아 실제 시간에서 뺀다. 이 과거 기록 재계산은 예측 오차를 확인하는 용도다. 새 작업에 쓸 예상 시간은 동일 프로필 두 실행의 단계별 중앙값이다.

| 경로 | 첫 실행으로 예상한 전체 시간 | 두 번째 실측 | 전체 오차 | 실행 구간 오차 |
|---|---:|---:|---:|---:|
| WSL | 141.108초 | 143.429초 | +2.321초 | +0.615초 |
| 평가 VM | 173.926초 | 196.700초 | +22.774초 | +23.091초 |

고정 입력·런타임·검증기와 원래 요청의 자원 한도를 대조하기 위해 실행 전에 보존된 요청과 종료 영수증을 함께 읽는다. 두 실행의 프로필 및 현재 프로그램·정책·실행기·자원 한도·장비 연결이 맞아야 `forecast_seconds`에 예상 시간을 넣는다. 과거와 일치하는 카탈로그로는 WSL 142.269초, 평가 VM 185.313초가 나온다. 11월 23일 현재 두 경로 모두 정책과 실행기가 바뀌어 `HOLD_UNCALIBRATED`와 빈 예측값을 반환했다. `plan.status`는 현재 장비 입장 가능 여부이며, `selection.measurement_applicable`이 해당 실측을 배정에 사용할 수 있는지 나타낸다. 같은 날짜의 두 표본에서 다른 날짜의 신뢰구간을 추정하지 않는다.

HOH의 `python3 scripts/feedback-cluster.py plan --mode verify --measured-route`는 이 계획을 읽는다. 같은 모드의 `run`은 일치하는 예측과 검증 예산이 있을 때 해당 실행 ID의 배정 계획에 근거를 남기고 진행한다. 기존 D05 ID를 다시 조회하면 원래 단계별 측정 기록을 반환한다. [검증 조건의 연구 원문](../../THE_GREAT_FLOW/data/research-organization/verification-literature-graph-20261123/HOW_TO.ttl)

### WSL 시간 예측 실물 검증 사전등록 — 2026-11-23

사용자가 다음 실물 검증을 요청했다. 14:32 UTC 조회에서 평가 VM의 SSH 경로가 끊어져 WSL 단일 경로의 예측 소비를 검증한다. OMC 비교 3회차는 같은 archive `4f6aea7a…`의 합성 HOH 작업을 `wsl-cal-20261123-01`, `wsl-cal-20261123-02` 순서로 실행한다. 두 실행이 검증을 통과하고 같은 실행 프로필일 때 단계별 중앙값을 예측으로 고정한다. 별도 HOH verify 예산 `forecast-20261123`은 새 ID `hoh-forecast-validation-20261123-01`을 한 번 실행하는 데 사용한다. 세 실행 모두 WSL, RAM 3 GiB, 실행 기한 1,200초, 동일 입력·검증기를 사용한다. 각 작업의 디스크 상한은 1 GiB다. 이전 동일 작업 두 건의 보존된 workspace 크기는 약 201 MiB였다. 기존 보관 한도와 여유 메모리는 owner가 매번 검사한다.

완료 조건은 보정 영수증 두 건 재검증, 세 번째 실행 시작 전 계획의 예측 보존, 같은 ID의 브라우저 검사 46개·결과물 회수·종료 확인, 실제 단계 시간과 예측 오차의 되읽기다. 정확도는 부호 있는 초 단위 오차로 보고한다. timeout·거절·검증 실패 시 동일 ID의 상태를 확인하며, 실행 전 `WAITING`만 같은 ID로 재시도한다. 다른 호스트와의 성능 우위는 이번 실험 범위 밖이다.

후속 제출 전 두 WSL 보정 작업의 총시간은 70.024초와 70.131초였고, 각각 브라우저 검사 46개·결과물 8개·종료와 빈 cgroup을 확인했다. `hoh-forecast-validation-20261123-01`의 예측은 준비 2.891초, 실행 65.465초, 회수 1.721초, 전체 **70.078초**로 고정했다. 검증 프로필 SHA-256은 `7f66758a89c0e5529d28448e043ea9f152c1766fce8ae0fa3576862ae0a66984`다. 두 과거 ID만 예측에 포함된다.

**후속 실측은 통과했다.** 위 예측을 `84abb64`로 먼저 커밋했다. 새 실행의 `START_INTENT`를 읽었을 때 같은 두 근거 ID와 예측값이 이미 기록돼 있었다. 종료 뒤 동일한 실행 ID와 프로필, 입력 해시, 회수 자료를 다시 대조했다.

| 조정기 기준 | 예측(초) | 실측(초) | 실측 − 예측(초) |
|---|---:|---:|---:|
| 준비 | 2.891 | 2.893 | +0.002 |
| 실행 | 65.465 | 65.397 | −0.068 |
| 회수 | 1.721 | 1.052 | −0.669 |
| 전체 | **70.078** | **69.341** | **−0.737** |

총시간은 예측보다 1.05% 짧았다. 브라우저 검사 46개와 집중 테스트·타입 검사가 통과했고, 결과물 8개(4,361,463 bytes)를 회수해 검증했다. 소유 실행기 내부 시간은 28.240초였고 `termination.confirmed`와 `cgroup_empty`가 모두 참이었다. 최초 호출은 시간 모듈 import 누락으로 전송·예약 전에 중단됐다. HOH `4eed435`에서 고친 뒤 같은 ID로 실행했고 새 부모 원장에는 한 건만 기록됐다. 이후 같은 ID 재호출은 `replayed=true`를 반환했고 원래 실행·예측·타이밍·예산 파일의 해시가 유지됐다.

예측 원본은 OMC `.local/d05/wsl-validation-20261123-prediction.json`, 실측 원본은 HOH `.usl/local/feedback-20261110/remote/hoh-forecast-validation-20261123-01/timing-feedback.json`(SHA-256 `463d285fe4cd17568eef096e12ddfe3f896ad6e3a4e192b9b1d267d970635469`)이다. `python3 scripts/mobility_compare.py next-plan --round 3`은 같은 보정 자료로 현재 입장을 재조회한다. 1.05%는 이 WSL 판본에서 관측한 후속 실행 한 건의 오차다.

### W08 실행 중 취소·동일 ID 재조회 관측 — 2026-11-23

새 DW WSL run `w08-feedback-cancel-20261123-01`로 같은 고정 `feedback-browser` archive를 3 GiB 제한에서 실행했다.
`START_INTENT`를 확인한 뒤 guarded cancel을 요청했지만, 실행 중 cluster owner의 `show` 조회가 `Cluster query failed`로 거절되어
취소 marker는 owner에 전달되지 않았다. 이 결과를 취소 수용 성공으로 표시하지 않는다.

owner가 반환한 실행은 `SUCCEEDED`, native 31.457초였고, 같은 ID의 `launch reconcile`은 종료된 systemd cgroup과
`termination.confirmed=true`를 읽었다. 같은 입력과 ID를 다시 `launch run`으로 제출하면 `replayed=true`로 기존 결과를 돌려주며
새 owner run을 만들지 않았다. 이 범위는 실제 완료·재조회·중복 방지 확인이다. 실행 중 취소 전달이 실패한 원인은 별도 W08 보완 항목으로 남긴다.

후속 진단에서 첫 취소는 로컬 `START_INTENT`가 원격 owner의 `run.json`보다 먼저 생긴 handoff 구간에 `show`를 호출해
원격의 `No such file or directory` 거절을 요약 오류로 잃은 경우임을 확인했다. `cluster_owner.query`는 이제 owner JSON의
거절 사유를 보존하고, `cluster_owner.cancel`과 `launch cancel`은 이 특정 시작 구간에서만 최대 2초 동안 같은 ID를 재조회한다.
회귀 검사는 첫 원격 record 부재 뒤 guarded cancel이 원래 guard로 전달되는 경우를 확인한다.

이 보완 뒤 WSL의 새 W08 ID `w08-feedback-cancel-20261123-02`는 `Retained owner storage budget`으로 입장 전에
`WAITING`이 되었고 실행하지 않았다. 평가 VM도 현재 3 GiB 작업에 `MEMORY_RESERVE`다. 보관 예산·보호 한도·다른 작업을
바꾸지 않았으므로, 보완된 guarded cancel의 두 번째 실물 전달은 이 admission이 풀린 뒤 같은 고정 작업에서 다시 확인해야 한다.

### 평가 VM 경로 재점검과 실행기 교체 대기 보호 — 2026-11-26

개인 WSL은 고정 HOH 작업의 3 GiB 입장 조회에서 `READY`였다. 기존 WSL 결과를 `launch verify-feedback`으로 다시 읽어
브라우저 검사 46개와 회수 자료 8개의 판본·바이트 결속을 확인했다. 이번 회차에는 새 실행을 제출하지 않았다.

Proxmox에서 평가 VM 309는 `running`이며 QEMU guest agent의 NIC 주소와 MAC이 설정에 맞았다. dev-01의
`inspect-eval-01` SSH 별칭은 그 주소와 달랐다. guest agent가 반환한 주소는 VM의 MAC과 일치했고 SSH 배너까지 응답했지만,
엄격한 호스트 키 검증과 로그인에는 이르지 못했다. guest agent의 진단 명령도 기한을 넘겼다. 별칭 수정은
호스트 키와 `cluster-job` owner의 신원이 확인되면 적용한다.

같은 조회에서 Proxmox thin pool 사용량은 100.00%, NFS를 제공하는 데이터 VM 200의 QMP 상태는 `io-error`였다.
기존 운용대로 dev-01 컨테이너 루트만 TRIM을 시도했으나 45초 안에 끝나지 않았고 직후 사용량도 100.00%였다.
저장소 복구 뒤 기존 owner와 같은 입력의 입장·실행·회수를 확인할 때까지 두 번째 실장비 경로는 미수용이다.

실행기 교체 전에는 현재 카탈로그로 다시 시작할 수 있는 요청을 다음 명령으로 확인한다.

```sh
python3 deploy/install_cluster_runner.py --node windows-metahumo-wsl --impact-only
```

현재 로컬 원장에는 WSL 판본 교체로 결속이 달라질 대기 요청이 7건이었다. 이미 현재 판본과 결속이 다른 기록은
`already_mismatched`로 별도 조회된다. 원래 WSL owner의 결과를 아직 모르는 요청도 `unsettled`에 올린다.
설치기는 영향을 받는 대기 요청이나 미확정 요청이 있으면 거절하며, 적용 경로에서 카탈로그 잠금 아래 다시 검사한다.
이 검사는 해당 시점의 로컬 요청을 읽는다. 원격 owner가 확인한 활성 작업, 직전 신원, 경합 및 입장은
기존 실행기와 소유자 잠금에서 계속 검사한다.

같은 날 저장소 여유를 일부 되찾고 데이터·HOH VM을 재개한 뒤, 호스트 키와 owner를 대조해 평가 VM SSH 별칭을 복구했다.
두 실제 경로의 3 GiB 조회에서 평가 VM은 `MEMORY_RESERVE`, WSL은 적격이었다.
복구와 남은 용량의 원문은 [Proxmox 장애 기록](AI_OPERATIONS.md#proxmox-저장소-장애와-입운구-복구--2026-11-26)에 있다.
