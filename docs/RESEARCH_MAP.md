# OMC 연구 지도

이 표는 source archive의 주제·관계를 조회하기 위한 `SECONDARY_AI` 지도다. 관계의 evidence는 고정 원문이며, `PRELIMINARY`·OPEN·설계 제안은 배포 또는 재현 완료가 아니다.

## 원문 inventory

- 상위: `SOURCES.md`, `PROM_16_FAMILY_VERIFICATION_REPORT.md`, `KUBERNETES_BORG_ABSORPTION_2026-07-15.md`
- 333: `333/SOURCES.md`, `333/PROM_16_REPORT.md`
- feasibility: `OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/{A,B,C,D,INDEX,PROM_16_REPORT,SOURCES}.md`
- engineboy: FSM, binding, measurement, caching, report, semantic hypergraph, SOURCES
- 보조: `ORRR/SOURCES.md`

### 정확한 archive links (20)

- [333 report](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/333/PROM_16_REPORT.md) · [333 sources](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/333/SOURCES.md) · [Kubernetes/Borg](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/KUBERNETES_BORG_ABSORPTION_2026-07-15.md) · [family report](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/PROM_16_FAMILY_VERIFICATION_REPORT.md) · [root sources](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md) · [ORRR](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/ORRR/SOURCES.md)
- [A substrate](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/A_p2p_substrate.md) · [B token](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/B_token_primitives.md) · [C cold start](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/C_cold_start_sustainability.md) · [D cases](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/D_real_world_cases.md) · [feasibility index](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/INDEX.md) · [feasibility report](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/PROM_16_REPORT.md) · [feasibility sources](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/SOURCES.md)
- engineboy: [FSM](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/EMERGENCE_ENGINE_FSM_DESIGN_PRELIMINARY_2026-07-13.md), [binding](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/ENGINEBOY_333_BINDING_DESIGN_PRELIMINARY_2026-07-12.md), [measurement](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/MEASUREMENT_PLAYBOOK_2026-07-12.md), [traffic](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/PROM_16_CACHING_TRAFFIC_HIERARCHY_2026-07-13.md), [report](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/PROM_16_REPORT.md), [hypergraph](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/PROM_16_SEMANTIC_HYPERGRAPH_NN_2026-07-12.md), [sources](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/SOURCES.md).

## typed relationship table

| Subject | Predicate | Object | Evidence | Status |
|---|---|---|---|---|
| OMC | HAS_COMMANDER_CONTEXT | 333 | `333/SOURCES.md:1-18` | source-declared |
| 333 | PAIRED_WITH | ORRR paid axis | `333/SOURCES.md:1-18` | source-declared |
| 333 design | REJECTS_AS_CARGO_CULT | PoW/global total-order for owned-object+CRDT framing | `333/PROM_16_REPORT.md:1-12, 24-49` | report finding; not rerun |
| 333 design | PRIORITIZES | content addressing + BFT-CRDT hardening | `333/PROM_16_REPORT.md:50-78` | proposed build order |
| Kubernetes | CONTRASTS_WITH | consensusless 333 framing via etcd/Raft | `KUBERNETES_BORG_ABSORPTION_2026-07-15.md:1-18` | archived analysis |
| Omega OCC | PARTIAL_MIRROR_OF | local conflict detection / scheduling framing | `333/SOURCES.md:35-52` | archived analysis |
| feasibility family | DECOMPOSES | substrate, token, cold-start, cases | `.../INDEX.md:1-36` | source inventory |
| engineboy | PROPOSES_MEASUREMENT_FOR | FSM/binding/traffic/hypergraph components | `engineboy/MEASUREMENT_PLAYBOOK_2026-07-12.md:1-12` | preliminary |
| OMD | IS_NOT_ALIAS_OF | OMC | `KUBERNETES_BORG_ABSORPTION_2026-07-15.md:11-24` | interpretation boundary |

## 2026-10-10 자원 기여와 공동 지능 이용

[OMC와 MHC의 목적 정리](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md)는 사용자가 설명한
지속적인 자원 제공 → 크레딧 획득 → 거대한 HSWM·CHU의 답변 이용을 연결한다.
사용자 원문은 `records/2026-10-10/resource-credit-shared-intelligence/`에 별도로 보존한다.
기존 구조와 목적의 분석은 WHAT_IS로, 구현을 발전시킬 질문은 후속 HOW_TO 연구의 입력으로 다룬다.
과거 source archive의 바이트나 당시 주장·판본을 이번 정리로 바꾸지 않는다.

## 2026-10-10 토큰당 지능을 출발점으로 하는 플라이휠

[플라이휠 설계](FLYWHEEL.md)는 동일 모델·동일 총토큰에서의 효용 향상을 먼저 요구한다.
[기계 판독 그래프](../graph/flywheel.json)는 사용자 원문, AI 가설, 조건부 순환,
토큰 회계, 미실행 평가를 연결한다. 후속 발전 방향과 실험 설계이므로 HOW_TO로 기록한다.
기존 `infrastructure-orchestration` 연구 쌍과 OMC 소유를 유지하며 이전 WHAT_IS 기록을 덮어쓰지 않는다.

## 2026-10-18 P2P와 블록체인 기술 조사

[P2P·블록체인 조사](P2P_BLOCKCHAIN_RESEARCH.md)는 논문 15편과 공개 저장소 26개를
연결·전파·저장·동기화·연산·검증·정산으로 비교한다. 원문 PDF와 고정 커밋의 README 및
선택 소스의 위치·해시는 [카탈로그](../records/2026-10-18/p2p-blockchain/catalog.json)에 있다.
기존 기술 분석은 WHAT_IS이며, [입운구 통합안](P2P_OMC_INTEGRATION.md)의 단계별 비교와
실패 조건은 HOW_TO 제안이다. 기존 333 연구의 무전역합의 결론은 그 전제를 유지해 읽으며,
새 조사 자체는 런타임 성능·정산 안전성의 실험 결과가 아니다.

## 2026-10-18 HSWM 상태의 P2P 전달과 수신 검증

[후속 연구](P2P_HSWM_RESEARCH.md)는 기존 48원자 연구 상태와 원문 32파일을 실제 libp2p로
전달하고 수신 디렉터리에서 native journal·출처·권위·역할·질의 결과를 검증한다.
[HSWM 연구 그래프](../graph/p2p-hswm-research.json)는 문헌 근거와 사용자 요청, 실제 관측,
분산 병합·효용의 미실행 평가를 연결한다. 바이트 전달 성공을 학습·정산·live 권한으로 승격하지 않는다.

## 2026-11-10 물리 자원·신뢰도·MHC 공동 최적화

[구현 연구](PHYSICAL_RESOURCE_MHC_RESEARCH.md)는 논문·기술보고서 11편, 오픈소스 15개 고정 판본과
공식 문서를 바탕으로 물리 topology·전송 비용·기기 신뢰도·AI 토큰 계량·MHC 정산을 연결한다.
기존 infrastructure-orchestration의 HOW_TO 홈을 재사용한다. 기존 실행·전송·예약·시험 원장을
이어 쓰는 설계와 비교 실험 제안이며 새 성능 실측·실정산·런타임 배포는 수행하지 않았다.

## 2026-11-11 브라우저 회수·작업 RAM 예약 자동화

[후속 HOW_TO 연구](../../THE_GREAT_FLOW/data/research-organization/omc-memory-lifecycle-20261111/HOW_TO.md)는
기존 infrastructure-orchestration 연구 홈에서 Borg·Autopilot 논문, 고정 Crawlee·Playwright·VPA 소스와
현재 owner 코드를 비교한다. 이미 있는 model cleanup 경로를 재사용하고 회수 실패·실제 target 소멸을
검증하는 설계, 기존 native admission lock/lease에 RAM 예약을 연결하는 설계와 반례를 정리했다.
새 자동화의 배포·효과 검증은 미실행이며, DW 격리 17개 PASS와 별개다.

## 2026-11-21 작업을 옮길 때의 손익분기점

[인역강 HOW_TO 연구](../../THE_GREAT_FLOW/data/research-organization/omc-rebalancing-evaluation-20261121/HOW_TO.md)는 D05에서 기준 배치를 유지할지 후보 경로를 채택할지 판별하는 방법을 다룬다.
같은 입력·예산·기대 결과에서 조정기가 확인한 완료 시간과 재조회 공백을 비교한다. 첫 실장비 비교의 선행 조건, 실행 순서와 중단 기준을 담았다. 합성 시간 예시와 회귀 29개를 실행했고, HOH 작업의 장비 간 성능 차이는 미측정이다.
인역강의 단일 HOW_TO 주제는 `omc-rebalancing-evaluation`이며, 첫 작업은 `omc-rebalancing-evaluation-20261121`이다.

11월 22일 후속 실험에서는 같은 HOH 검증이 WSL과 평가 VM에서 모두 통과했고 평가 VM의 완료 시간이 두 쌍에서 각각 23.3%, 37.1% 길었다. 두 쌍 모두 사전 채택 기준에 미달해 이 작업은 WSL에 유지했다. 연구 홈에 `omc-d05-live-comparison-20261122`로 등록했다. [입운구 실측](WORKLOAD_MOBILITY_PLAN.md#d05-두-경로-비교--2026-11-22) · [인역강 후속 연구](../../THE_GREAT_FLOW/data/research-organization/omc-d05-live-comparison-20261122/HOW_TO.md)

## 2026-11-23 미해결 항목의 후속 검증

인역강에 단일 HOW_TO 연구 모듈 `cross-project-verification-gaps`를 만들었다. 사례 KG에서 D01–D08 각각의 작업 UID로 들어가면 확인한 동작, 그 근거의 판본, 다음 실험 또는 사용자 결정을 찾을 수 있다. 인역폭과 캐릭터 그래픽 연구에도 같은 질문을 적용했다. [연구 질문](../../THE_GREAT_FLOW/data/research-organization/cross-project-verification-gaps-20261123/HOW_TO.md) · [RDF 사례 원문과 SPARQL 예시](../../THE_GREAT_FLOW/data/research-organization/cross-project-verification-cases-20261123/HOW_TO.ttl)

도구 재사용 실험(D06)에서 같은 질의의 답과 출처가 일치했다. 직접 조회와 편입 도구 CLI를 세 번씩 실행한 첫 측정에서 CLI 경로의 중앙값이 781 ms 더 길었다. 이 비용은 프로세스 시작과 저널 확인·기록을 포함한다. 공개 기여 실험(D07)에서는 로컬 HTTP에서 합성 참여자가 철회한 뒤 보낸 결과가 409로 거절됐고 다른 합성 참여자가 받은 새 작업은 검증을 통과했다. 동일 모델·토큰 예산의 네 조건 비교, 실제 외부 장비에서의 철회·종료와 지급은 후속 검증으로 남는다. [도구 실행 실험](CONTINUOUS_TOOL_GROWTH.md) · [철회 검증](../tests/test_browser_contribution.py)

## 열 가지 검증 공백의 문헌·구현 조사

인역강의 후속 연구는 원 논문 10편과 고정 파일 12개를 선행 사례 KG에 연결한다. 각 사례에서 원문이 확인한 사실, 입운구에 적용할 방법, 전이의 한계와 다음 합격 조건을 조회할 수 있다. 대상은 OMC D01–D08, 캐릭터 그래픽, 인역폭이다. 검색어와 채택·제외 근거도 같은 Turtle 원문에 있다. [문헌·구현 근거 KG](../../THE_GREAT_FLOW/data/research-organization/verification-evidence-synthesis-20261123/HOW_TO.ttl)

기존 D05 네 실행을 단계별로 대조하면 평가 VM은 두 쌍에서 준비가 6.092초와 6.206초 짧았지만 실행 구간이 38.015초와 60.491초 길었다. 후속 실험에서는 작업 크기와 날짜를 독립적으로 바꾸되 같은 블록 안의 두 경로를 짝지어 비교한다. D04는 결과의 정확성·자원 반납과 원장의 중복 지급 방지를 각각 확인하고, D07은 계산 기한 만료와 참여자가 동의를 철회한 경우를 서로 다른 사건으로 시험한다.

기초 근거 10편은 인용한 판본 기준 2013–2025년 자료다. 별도 최신성 점검에서는 2025년 1월부터 2026년 11월 23일까지 공개된 원문 9편을 검토했다. 단계별 배치 예측 오차, 보상 중 장애, 실행 기록으로 확인하는 도구 의존성, 토큰 예산별 성공률을 후속 시험 조건으로 정리했다. [최신성 점검과 9편의 원문 링크](../../THE_GREAT_FLOW/data/research-organization/verification-literature-update-20261123/HOW_TO.md)

후속 [판본 검증 KG](../../THE_GREAT_FLOW/data/research-organization/verification-literature-graph-20261123/HOW_TO.ttl)는 이 9편의 원문과 조회한 PDF·HTML의 위치·해시를 연결한다. `τ²-Bench`는 2025년 초판과 2026년 ICML 논문집을 같은 연구의 두 판본으로 연결했다. 사례별 조회에서 원문의 관측, 입운구에 적용할 제안, 실제로 남은 판정 조건을 볼 수 있다. D07은 제한 검색의 범위와 인접 연구를 직접 근거로 채택하지 않은 이유를 반환한다.

## 기존 실측과 한계

2026-10-18 [후속 실측](P2P_HSWM_MEASUREMENTS.md)은 두 파일시스템의 전송·해제·native replay 반복,
개인망 SSH, native 분기 충돌, peer 교체, 실제 모델 32회와 W 보류 평가를 연결한다.
측정값과 해석은 [새 16원자 판본](../graph/p2p-hswm-measurement.json)에 두고 이전 연구 상태를 보존한다.
W 정책은 기준선 유지이며 WAN/NAT·자동 병합·live 철회·장기 학습 효능은 남아 있다.

The historical archive records reports and prior claims; current bounded measurements are linked above. These do not establish a deployed browser mesh or authorize shared CPU/RAM allocation.

## 미완료 복구를 재개하는 HSWM 절차

[리밸런싱 HOW_TO 원문](https://github.com/gj3447/the-great-flow/blob/main/data/research-organization/omc-hswm-recovery-protocol-20261206/HOW_TO.md)은 ROC·RIFL·파일시스템 지속성 연구와 controller-runtime·restic의 고정 소스를 비교한다. HOH의 원격 회수 의도와 CT307의 경로 전환 영수증이 결정표를 소비한다. 조회는 `omc trinity recovery`, 원문 바이트 대조는 `omc trinity recovery-sources --directory DIR`로 수행한다. [운영 계약](HOH_ADMISSION_RECOVERY.md)
