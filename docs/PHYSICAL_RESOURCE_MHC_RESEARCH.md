# 물리 현실·신뢰도·MHC를 함께 반영하는 OMC 구현 연구

2026-11-10 · HOW_TO · 작성·선택·적용안은 SECONDARY_AI.
근거는 아래 1차 논문·공식 문서·고정 커밋의 선택 소스다. **새 벤치마크·배포·실정산 실험은 수행하지 않았다.**

## 결론과 우선순위

**기존 OMC 실행·전송·예약과 MHC 시험 원장을 유지하고, 그 위에 물리 조건·신뢰도·가격을 함께 비교하는 배치 판단을 추가하는 것이 첫 구현안이다.**
Helix의 GPU·망 공동 최적화, TENT의 전송 의도와 실제 경로 분리, Mooncake/LMCache의 KV 캐시 계층화,
Golem의 작업별 평판과 Akash의 임대·예치 정산을 각각의 소유 경계에 맞춰 참고한다.
이 조합은 본 연구의 제안이며, 어느 한 논문이 OMC 전체 또는 MHC 경제를 검증한 것은 아니다.

첫 번째 구현 목표는 **같은 고정 작업에 대해 현 위치 실행·다른 기기 실행·데이터 이동 후 실행을 비교하고,
이동 비용과 신뢰도 때문에 선택이 달라지는 이유를 설명하며, 실제 결과를 기존 TEST_CREDIT 원장으로 한 번만 정산하는 것**이다.
처음부터 인터넷 전체의 RAM을 한 주소 공간으로 합치거나, 모든 판단을 체인 합의에 기다리게 하지 않는다.

## 질문·기존 연구 재사용

사용자 원문과 이번 조사 요청은 [같은 기록](../records/2026-11-10/physical-resource-mhc/README.md)에 둔다.
이번 질문은 “느슨하게 결합한 컴퓨팅·메모리·디스크·AI 토큰을 물리 조건·신뢰도·MHC와 어떻게 함께 구현할 것인가”다.

기존 [P2P·블록체인 조사](P2P_BLOCKCHAIN_RESEARCH.md), [OMC 통합안](P2P_OMC_INTEGRATION.md),
[오픈소스 검증 설계](OPENSOURCE_VALIDATION.md), [HSWM 중심 구조](HSWM_ARCHITECTURE_GRAPH.md)를 이어 쓴다.
기존 infrastructure-orchestration의 ACTIVE HOW_TO 연구 홈을 확인했다. MHC 구매력 안정화는
mhc-compute-stability의 별도 질문으로 유지하고, 이번에는 자원 사용·검증·정산의 연결까지만 다룬다.
새 연구 저장소를 만들지 않는다. 논문 분석을 포함하되 주된 목적은 OMC 발전 설계이므로 HOW_TO 한 건으로 누적한다.

## 1. 핵심 논문·기술보고서 11편

본문의 적용 판단은 AI 해석이다. 수치 성능을 OMC의 예상 개선율로 옮기지 않는다.
“선택 절”은 본문에서 확인한 범위, “초록/개요”는 해당 저자의 설명 수준을 뜻한다.

| 연구·저자·판본 | 확인 근거 | 가져올 원리 | 적용 경계 |
|---|---|---|---|
| **Helix**, Mei et al., ASPLOS 2025, arXiv 2406.01566v2 | [원문 §3–5](https://arxiv.org/html/2406.01566v2), 모델 배치·max-flow·MILP·요청별 pipeline | GPU 처리량·메모리·연결 용량을 함께 모델링하고 배치와 요청 경로를 공동 선택 | LLM serving 모델이다. 임의 CPU 작업·기기 평판·MHC 가격까지 포함한 해법은 아니다. |
| **Gavel**, Narayanan et al., OSDI 2020, arXiv 2008.09213v1 | [원문 §3–4](https://arxiv.org/html/2008.09213v1), effective throughput와 정책별 목적함수 | GPU 개수 대신 작업×장비의 실제 처리량을 배분 기준으로 삼는다 | 학습 클러스터 연구. 현재 실행기 교체보다 비용 모델·공정성 기준 재사용이 우선이다. |
| **Pollux**, Qiao et al., OSDI 2021, arXiv 2008.12260v2 | [원문 §3–4](https://arxiv.org/html/2008.12260v2), goodput·job/cluster 공동 적응; 정책 코드 확인 | 단순 사용률 대신 유용한 진척을 목표로 하고 작업 설정과 자원 배분을 함께 조정 | 학습의 통계적 효율과 추론 답변 품질은 다르다. 개념을 참고하고 지표는 별도로 정의한다. |
| **Petals**, Borzunov et al., ACL 2023, DOI 10.18653/v1/2023.acl-demo.54 | [저자·학회 초록](https://aclanthology.org/2023.acl-demo.54/), 고정 README의 분산 layer·private swarm 설명 | 여러 참여자가 모델의 일부를 제공하는 인터넷 협업 추론 | 단일 기기 적재가 가능한 작업보다 항상 빠르지는 않다. 공개 swarm의 결과·기밀성·경제 보장은 별도다. |
| **DistServe**, Zhong et al., OSDI 2024, arXiv 2401.09670v3 | [원문 §3.3–4](https://arxiv.org/html/2401.09670v3), KV 전송과 망별 배치 제약 | prefill/decode 분리를 TTFT·토큰간 지연과 데이터 전송비로 평가 | 망이 느리면 분리 자체가 손해일 수 있다. 단일 엔진·chunked prefill을 기준선으로 남긴다. |
| **Mooncake**, Qin et al., FAST 2025 계열, arXiv 2407.00079v5 (2026-10-08 개정) | [원문 §3, §5–7](https://arxiv.org/html/2407.00079v5), KV 계층화·전송 겹침·캐시 배치 | GPU·CPU DRAM·SSD의 캐시 위치와 연산 위치를 함께 선택 | 논문 판본과 현재 저장소의 추가 기능을 구분한다. KV 재사용에는 정확한 모델·표현 호환성이 필요하다. |
| **TENT**, Ren et al., 2026 기술보고서, arXiv 2604.00368v1 | [원문 §3–4, §5.3](https://arxiv.org/html/2604.00368v1), segment·pluggable backend·telemetry 기반 slice 전송 | “어떤 데이터를 옮길지”와 “어느 물리 경로로 옮길지”를 분리하고 경로 품질에 적응 | 2026 preprint. 망 장애 복구를 악성 기기의 정직성 검증으로 확대하지 않는다. |
| **Infiniswap**, Gu et al., NSDI 2017 | [저자 프로젝트의 설계 개요](https://infiniswap.github.io/), [논문](https://www.usenix.org/conference/nsdi17/technical-sessions/presentation/gu), 고정 저장소 | 저지연 RDMA 환경의 원격 메모리 paging, 분산 배치·회수 | RDMA와 당시 커널 환경을 전제한다. 일반 WAN에서 투명 RAM 통합을 시작할 근거로 쓰지 않는다. |
| **CRUSH**, Weil et al., SC 2006 | [원문 pp.1–4](https://ceph.io/assets/pdfs/weil-crush-sc06.pdf), [Ceph Squid 계약](https://docs.ceph.com/en/squid/rados/operations/crush-map/) | 디스크 복제본을 물리 호스트·rack·전원 등 서로 다른 장애 영역에 배치 | 용량 배치·복원력과 워크로드별 지연 최적화는 별도다. Ceph 운영 도입은 규모와 owner 조건을 보고 결정한다. |
| **EigenTrust**, Kamvar, Schlosser & Garcia-Molina, WWW 2003 | [원문 초록·도입부](https://www.iw3c2.org/papers/2019-EigenTrust/index.html) | 상대의 과거 거래 경험을 합성해 평판을 구성한다 | 파일공유 평판 연구이며 GPU 계산의 정확성 증명이 아니다. 초기 구현은 직접 관측과 작업 종류별 이력을 우선한다. |
| **Proof of Replication**, Benet, Dalrymple & Greco, 2017 기술보고서 | [저자 공식 개요](https://research.protocol.ai/publications/proof-of-replication/), [Filecoin proofs 설명](https://github.com/filecoin-project/filecoin-docs/blob/main/core-concepts/filecoin-virtual-machine/proofs.md) | 저장 약속을 검증 가능한 주장으로 만들고 기간을 연결한다 | 여기서는 개요 수준 검토다. 저장 증명을 GPU 추론 정확성·빠른 회수·컴퓨팅 구매력 안정성의 증명으로 쓰지 않는다. |

## 2. 실제 오픈소스에서 재사용할 위치

아래는 읽은 README·소스·공식 문서에 근거한 선택이다. 설치·빌드 성공을 주장하지 않는다.
전체 커밋은 뒤의 판본 표에 있다.

| 역할 | 후보와 확인 위치 | OMC 적용 판단 |
|---|---|---|
| 물리 구조 관측 | [hwloc](https://www.open-mpi.org/projects/hwloc/)의 NUMA·cache·PCI/GPU/NIC locality; [DCGM Exporter](https://docs.nvidia.com/datacenter/dcgm/latest/installation/install-dcgm-exporter.html)의 GPU telemetry | 기존 collector의 입력을 보강한다. 장비 모델명·CPU 사용률 하나로 성능을 결정하지 않는다. |
| 배치 후보 비교 | Helix의 **simulator/initial_layout/ilp_layout/ilp_layout.py**, Gavel의 **scheduler/policies**, AdaptDL의 **sched/adaptdl_sched/policy/pollux.py** | Helix 모델/시뮬레이터와 단순 후보 열거를 비교한다. 공개 구현의 Gurobi 의존은 별도 solver 조건이며 상시 경로에 무제한 MILP를 넣지 않는다. |
| 허용된 작업 실행 | Ray의 **doc/source/core/scheduling/resources.md**, [locality 규칙](https://docs.ray.io/en/latest/ray-core/scheduling/index.html) | 신뢰된 도메인 안의 선택 adapter다. 논리 자원 선언은 실제 CPU/RAM 제한이 아니므로 기존 native admission·cgroup·owner 실행 계약을 유지한다. |
| 메모리·KV 캐시 | LMCache README의 계층화·backend 계약, Mooncake Transfer Engine/Store | 우선 한 모델·한 엔진 판본·같은 신뢰 도메인의 KV 캐시에서 실험한다. RAM·SSD 캐시와 장기 원본 보관의 수명을 구분한다. |
| 고속 데이터 전송 | Mooncake **mooncake-transfer-engine**, 그 안의 **tent**, NIXL README/API 문서 진입점 | GPU↔CPU↔NIC 경로에 대한 adapter 후보. 실제 하드웨어·backend 조합별 측정 후 하나씩 연결한다. |
| 인터넷 P2P | 기존 OMC libp2p 구현, iroh README의 QUIC·hole punching·relay | 기존 libp2p를 기준선으로 유지하고 iroh를 동일 payload 비교 후보로 둔다. relay 사용 여부도 비용·지연 관측에 포함한다. |
| 분산 모델 추론 | Petals README의 모델 layer 제공·private swarm | 단일 장비에 안 들어가는 모델이나 가용성 확대 목적의 후속 실험. 일반 작업 배치와 분리한다. |
| 기기 평판 | Golem SDK **src/experimental/reputation/system.ts**의 proposal/ agreement 가중치·filter | 기기별 성공률·가용성 입력의 실제 소비 사례. 원 코드의 고정 가중치를 OMC 정본으로 복사하지 않는다. |
| 자원 시장 | Yagna README의 requestor/provider·ExeUnit 경계; Akash **balance_checker.go**의 예치 잔액·닫힌 lease 처리 | 작업 계약, 예산, 실제 실행, 금융 종결을 별도 상태로 관리하는 참고 구현이다. GLM/AKT를 MHC로 채택하는 결정이 아니다. |
| AI 토큰 계량 | LiteLLM **litellm/litellm_core_utils/llm_cost_calc/cache_tokens.py**, OTel GenAI **model/gen-ai/registry.yaml** | 공급자 원 응답과 정규화 usage·실청구를 보존하고 기존 MHC 계약의 계량 입력으로 연결한다. |

소스에서 확인된 실제 주의점도 남긴다. Golem SDK의 reputation은 **experimental**이며 문서의 성공률은 평판 서비스가 수행한 작업 범위다.
문서가 참조한 reputation-auditor 저장소는 이번 GitHub API 조회에서 404여서 수집기 내부를 검증하지 못했다.
LiteLLM은 확인한 LICENSE에서 enterprise 디렉터리를 별도 조건으로 구분한다. NIXL README는
Python wheel에 NVIDIA 독점 라이선스 모듈이 포함될 수 있음을 명시한다.
이는 사용 후보의 판본 선택 정보이며, 이번에 배포한 의존성 목록이 아니다.

## 3. 제안하는 구현 구조

~~~mermaid
flowchart LR
  I[작업·품질·기한·예산] --> P[OMC 후보 비교]
  H[기존 host·topology·전송 관측] --> P
  R[작업별 기기 신뢰 근거] --> P
  Q[MHC 계약의 견적·이용 조건] --> P
  P --> A[owner admission·자원 예약]
  P --> F[MHC 자금 예약]
  A --> E[기존 실행기·전송 adapter]
  F --> E
  E --> V[결과·계량·종료 검증]
  V --> S[MHC 지급·환불·이의 상태]
  V --> O[실측과 예측 오차]
  O --> P
  O --> R
~~~

이 그림은 구현 제안이다. 자원 예약과 금융 예약은 서로 다른 트랜잭션이다. 같은 operation ID·outbox·조회/복구로 연결한다.
DW의 목적·의미 연결과 회사 METAHUMO의 실제 자원 owner 권한은 기존대로 유지한다.

### A. 물리 자원을 숨기지 않는 공통 입력

기존 UID에 다음 관측을 연결한다. 새로 모든 장비 등록부를 복제하지 않는다.

- 장비: 물리 host·VM/container 관계, CPU/GPU/NUMA, 장치별 메모리, 예약/가용량, boot ID.
- 경로: source/destination·방향·전송 방식·공유 NIC/switch/회선, 데이터 크기별 유효 전송률, RTT·완료 시간 분포, 관측 시각·TTL.
- 데이터: content digest·크기·현재 위치·복제본·보존 수명·접근 범위·검증 상태.
- 작업: 입력/코드/모델 판본, 요구 자원, 품질 검사, 기한, 최대 비용, 재시도·취소 계약.
- AI 호출: 공급자·모델·tokenizer·요청/attempt ID, 입력/출력/캐시/추론 usage, 원 공급자 응답과 실제 청구 근거.

hwloc의 topology는 구조 정보다. 그 구조만으로 현재 대역폭을 알 수 없으므로 별도 bounded probe와 실제 작업 시간을 함께 쓴다.
자기 보고만 있는 값, 오래된 값, 직접 실측한 값을 같은 신뢰 수준으로 합치지 않는다.

### B. 속도 계산은 전체 완료 시간으로 시작한다

첫 버전은 기존 후보 비교기의 비용 항목을 재사용한다. 직렬 실행의 단순 추정 모델은 다음과 같다.

~~~text
T_candidate = T_queue + T_prepare + T_input_transfer + T_execute
              + T_output_transfer + T_verify + T_rebind

T_transfer ≈ T_setup + S_bytes / B_effective_bytes_per_second
~~~

두 번째 식은 해당 크기·방향·경합 상태에서 교정할 근사다. 작은 요청은 지연·왕복 횟수, 큰 전송은 전송률,
경합 중에는 공유 병목이 중요하다. end-to-end 실측 전송률에 이미 포함된 준비·디스크 시간을 다시 더하지 않는다.
계산·전송이 겹치면 DAG의 critical path나 시뮬레이터로 비교하고 위 직렬 합을 그대로 쓰지 않는다.

**설명용 합성 예:** 데이터 2 GiB, 실효 100 MiB/s면 순수 전송항만 20.48초다.
원격 GPU가 계산을 10초 줄여도 다른 조건이 같고 캐시가 없다면 그 이동은 이득이 아니다.
캐시가 이미 있거나 작업이 충분히 길면 선택이 바뀔 수 있다. 이 수치는 장비 벤치마크가 아니다.

실제 배치는 owner 권한·용량·기한·품질·요구 신뢰도·MHC 예산을 먼저 만족시킨다.
그 안에서 완료 시간·금액·실패 복구 위험의 Pareto 후보를 비교한다.
바이트·초·코인을 단위 변환 없이 한 점수로 더하지 않는다. 초기 정책은 사전 지정한
기한/품질/신뢰 조건 아래 비용 최소 또는 시간 최소 중 하나로 설명 가능하게 만든다.

### C. 기기 신뢰도는 근거가 있는 여러 값으로 유지한다

가용성, 기한 내 완료율, 검증 통과율, 전송 무결성, 복구 시간, 관측 신선도를 따로 둔다.
기기 UID뿐 아니라 작업 종류·모델 판본·owner·측정 기간으로 묶는다. 빠른 기기와 정확한 기기는 다른 판단이다.

첫 후보 추정기는 작업 종류별 성공/실패의 Beta-Binomial 모델 또는 빈도 기반 신뢰구간이다.
prior·평가 기간·시간 감쇠를 명시하고 낮은 표본 수의 불확실성을 보존한다.
이는 본 연구의 설계 후보로 아직 적합·교정하지 않았다. 최근 관측 없이 점수만 남으면 UNKNOWN으로 되돌린다.
일관된 작업 분류가 없거나 사건들이 강하게 의존하면 단순 독립 Bernoulli 가정을 쓰지 않는다.

복제본의 실패 확률을 단순 곱하지 않는다. 같은 물리 host·전원·ISP·운영자에 묶인 공통 장애를 별도로 모델링한다.
이 부분은 CRUSH의 failure-domain 개념을 참고한다. 공개 참여 단계에서는 신원 재생성·공모·검증자 편향까지 평가해야 한다.
원본/결과 해시는 바이트 동일성을 확인한다. 임의 GPU 추론의 정답이나 지식 효용을 증명하지는 않는다.

### D. 메모리·디스크와 모델 추론은 경로별로 확장한다

1. **단일 장비:** 기존 OS/cgroup·GPU admission과 캐시를 먼저 최적화한다.
2. **같은 신뢰 도메인·고속망:** LMCache/Mooncake를 이용한 한 모델의 KV offload·reuse부터 비교한다.
3. **인터넷/WAN:** 불변 입력·결과·checkpoint 전송, 데이터 위치에 따른 작업 배치가 첫 대상이다.
4. **모델 분할:** 큰 모델이 한 장비에 들어가지 않거나 서비스 목표상 이득이 있는 경우 Petals/Helix 경로를 평가한다.
5. **장기 디스크 기여:** 복제·회수·수명·복구 비용과 저장 증명은 캐시 계약과 별도로 둔다.

KV cache는 모델 가중치·tokenizer·정밀도·position/attention 설정·엔진 표현이 맞는 범위에서 재사용한다.
“AI의 기억”이나 HSWM 정본 지식과 같은 정체성으로 취급하지 않는다.
prefill/decode 분리도 실측에서 이득이 있을 때만 채택한다.

### E. AI 토큰과 MHC 정산을 연결한다

AI 토큰은 공급자·모델별 계량 단위다. 사용 권한과 가격이 있는 추론 서비스를 계약하며,
서로 다른 모델의 토큰을 같은 품질의 자원으로 간주하지 않는다.
OTel GenAI의 현행 registry는 billed count를 우선하는 경우와 cache/reasoning이 전체 토큰의 부분집합인 조건을 명시한다.
기존 OMC의 동일 총토큰 품질 비교에는 모델이 실제 소비한 토큰도 별도 필요하므로 **청구 계량과 효율 평가 계량을 분리**한다.
현재 OTel GenAI 항목은 development 상태이고 별도 저장소로 이동 중이므로 schema 판본을 고정한다.

MHC 계약은 아래 단계를 기존 원장에서 구분한다.

~~~text
견적/계약 → 자금 예약 → 자원 예약 → 실행·전송 → 계량·결과 검증
          → 지급 또는 환불/이의 처리 → 실제 자원 반환 확인
~~~

고빈도 telemetry·토큰·전송 이벤트는 off-chain의 기존 저장소에 기록하고,
MHC 체인 연결에는 계약·수락된 기여·지급 근거의 digest와 단일 종결을 연결하는 안을 우선 검토한다.
서명은 발행자를 확인할 뿐 계량의 진실성을 자동 보장하지 않으므로 검증 정책이 따로 필요하다.
체인·합의 방식·담보·수수료·challenge 기간은 MHC owner의 기존 계약과 후속 실험에서 정한다.

MHC가 컴퓨팅 구매력을 안정적으로 제공하려면 작업 종류·품질·지역·기한이 정의된
서비스 묶음, 실제 공급·예약 충족률, 환불·철회, 가격 관측을 별도 검증해야 한다.
GPU 사용률이나 코인 발행량의 증가만으로 그 안정성이 성립하지 않는다.
이는 [기존 자원 경제 목적](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md)과 연결할 연구 조건이며
이번에 MHC의 환율·발행 규칙을 확정하는 제안은 아니다.

## 4. 기존 코드에 붙일 자리

아래는 2026-11-10 현재 작업 파일의 정적 확인이다. 현재 서비스의 live 상태를 조회한 것이 아니다.

| 기존 위치 | 확인한 역할 | 이번 요구에서 이어갈 작업 |
|---|---|---|
| [execution_plan.py](../scripts/execution_plan.py)·[실행 후보 계약](EXECUTION_PLANNING.md) | K01의 동일 입력·판본, 관측 freshness, transfer/build/queue/execute/verify/rebind 비교 | 새 범용 scheduler 전에 현재 후보 계약을 따라 전송비·불확실성·요구 신뢰도를 연결 |
| [network_chu.py](../scripts/network_chu.py) | host/link UID, bandwidth/latency UNKNOWN, TTL 있는 topology·profile 투영 | 물리 host·공유 병목·방향별 측정의 의미 유지 |
| [rebalance_network.py](../scripts/rebalance_network.py) | 링크/공유 capacity domain·freshness·admission | 같은 회선의 대역폭을 후보마다 독립 합산하지 않는 조건 재사용 |
| [rebalance_cost.py](../scripts/rebalance_cost.py) | coordinator 완료 시간과 겹치는 진단 subspan 구분 | 비용 모델의 예측값을 실제 전체 완료 시간과 대조; worker 시간을 이중 합산하지 않음 |
| [기존 P2P 연결](P2P_OMC_INTEGRATION.md)·[수신 검증](P2P_HSWM_RECEIVER.md) | 불변 입력·owner·전송·검증 경계 | libp2p 기준선과 iroh 후보를 같은 계약에서 비교 |
| [MHC omc_bridge.py](../../metahumocoin/tools/omc_bridge.py)·[시험 정산 계약](../../metahumocoin/docs/OMC_TEST_CREDIT_BRIDGE.md) | 예약+의도/outbox, 같은 operation의 조회·검증·지급·환불 | 새 원장 대신 같은 bridge에 계량·견적 근거를 연결하고 허용된 원격 작업까지 확장 |

MHC 문서는 2026-11-09 로컬 CPU 작업 두 건의 TEST_CREDIT 지급·재구매와 DGX admission 거절을 보고한다.
이 기록은 재사용할 이전 근거다. 실제 MHC 결제·독립 공급자 경제·원격 성공·HSWM 전체 학습이 완료된 것으로 읽지 않는다.

## 5. 구현 순서와 판별 실험

아래는 **설계 제안·미실행**이다. 처음에는 기존 owner가 허용하는 소수 기기와 고정 작업만 사용한다.
큰 모델 다운로드·새 공개망·실제 코인 지급 없이도 첫 세 단계의 판단과 복구를 검증할 수 있다.

| 단계 | 구현 범위 | 성공/실패를 가르는 비교 |
|---|---|---|
| 1. 관측·비용 | 기존 host/link/data 관측에서 후보별 전체 시간 산출 | 데이터 local/remote, 작은/큰 입력, 빠른/느린 경로에서 선택 이유가 달라지고 예측 오차를 측정할 수 있음 |
| 2. 신뢰도 | 고정 workload의 검증 결과·완료율·표본/기간·불확실성을 후보 입력으로 연결 | 빠르지만 실패하는 기기, 신규 기기, stale 관측, 같은 host의 복제본을 구별; 자기 보고만으로 높은 신뢰를 얻지 못함 |
| 3. MHC 연결 | 기존 TEST_CREDIT bridge의 계약·자금 예약·결과 검증을 같은 operation으로 대조 | ACK 유실·재시도·취소·기한 만료·부분 전송에서 이중 지급 0, 금융 종결과 실제 자원 반환을 구별 |
| 4. 캐시 계층 | 한 모델·한 엔진 판본에서 local-only와 LMCache/Mooncake 후보 비교 | cold/warm, 캐시 hit/miss, 망 경합에서 p50/p95 완료·TTFT·토큰간 지연·peak RAM/VRAM·이동 bytes·총비용 측정 |
| 5. 확장 배치 | Helix식 후보와 단순 heuristic을 같은 입력으로 비교 | 기기 수 확대의 이득이 solver·이동·운영비를 포함해 유지되는지 확인; 동률/무개선 때 기준 배치 유지 |
| 6. 공개 참여 | 독립 owner·기여 증거·분쟁·지속 보관과 실제 MHC 계약 | 작업별 검증 비용과 부정행위·철회·공통 장애를 포함해 경제가 유지되는지 평가 |

기준선은 고정 배치, 연산 시간만 보는 배치, 이동비를 포함한 배치, 신뢰도·비용까지 포함한 배치다.
같은 입력·모델·품질 기준·동시성·총예산과 별도 holdout trace를 사용한다.
장애 시험은 허용된 작업에 주입하고, 호스트 전체 장애나 다른 세션 종료로 대체하지 않는다.
정책 개선 후에는 다음 실행이 정확한 새 판본을 소비했는지 확인한다. HSWM 연결은 실제 owner 실행·평가 계약에서 이어간다.

## 6. 판본 고정과 조사 한계

검색·본문·소스 조회일은 2026-11-10 UTC다. 아래 commit은 조사 시 조회한 기본 branch의 판본이며
검증된 배포 버전 추천이나 최신 보안 보장을 의미하지 않는다. 현재 README, 선택 코드,
공식 문서와 논문 판본을 구별했다. 원문 파일을 대량 복제하거나 실행 환경을 설치하지 않았다.

| 저장소 | 조사 판본 | 읽은 진입점 |
|---|---|---|
| [Thesys-lab/Helix-ASPLOS25](https://github.com/Thesys-lab/Helix-ASPLOS25) | [8639497a4aaf1eb3b7594614cb0bbd376c1342b3](https://github.com/Thesys-lab/Helix-ASPLOS25/tree/8639497a4aaf1eb3b7594614cb0bbd376c1342b3) | readme.md; simulator/initial_layout/ilp_layout/ilp_layout.py |
| [stanford-futuredata/gavel](https://github.com/stanford-futuredata/gavel) | [c4fa40097339e9608ab71fd64c8bdea96a5e4a4c](https://github.com/stanford-futuredata/gavel/tree/c4fa40097339e9608ab71fd64c8bdea96a5e4a4c) | README.md (scheduler/policies·runtime 진입점) |
| [petuum/adaptdl](https://github.com/petuum/adaptdl) | [542e123e50e98e4a7a7132d36c4af06c9437f6e4](https://github.com/petuum/adaptdl/tree/542e123e50e98e4a7a7132d36c4af06c9437f6e4) | sched/adaptdl_sched/policy/pollux.py |
| [bigscience-workshop/petals](https://github.com/bigscience-workshop/petals) | [22afba627a7eb4fcfe9418c49472c6a51334b8ac](https://github.com/bigscience-workshop/petals/tree/22afba627a7eb4fcfe9418c49472c6a51334b8ac) | README.md |
| [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake) | [67bf3ce33794fefa1a57d9d18c890c5425c3c31f](https://github.com/kvcache-ai/Mooncake/tree/67bf3ce33794fefa1a57d9d18c890c5425c3c31f) | README.md; mooncake-transfer-engine/tent 디렉터리 |
| [LMCache/LMCache](https://github.com/LMCache/LMCache) | [aa78f3c51b5caf71c73b891f7e592a8574f5ba15](https://github.com/LMCache/LMCache/tree/aa78f3c51b5caf71c73b891f7e592a8574f5ba15) | README.md |
| [SymbioticLab/Infiniswap](https://github.com/SymbioticLab/Infiniswap) | [da7c14bf749ccadb4ef44953579d55143e8e7182](https://github.com/SymbioticLab/Infiniswap/tree/da7c14bf749ccadb4ef44953579d55143e8e7182) | 공식 저장소 README와 저자 설계 개요 |
| [ray-project/ray](https://github.com/ray-project/ray) | [80ceee083e49b1ae709c149d3a15862fe12ce8cb](https://github.com/ray-project/ray/tree/80ceee083e49b1ae709c149d3a15862fe12ce8cb) | doc/source/core/scheduling/resources.md; scheduling 문서 |
| [BerriAI/litellm](https://github.com/BerriAI/litellm) | [64d84e557ea34477bdf5c27f1402cbb7d6eb0804](https://github.com/BerriAI/litellm/tree/64d84e557ea34477bdf5c27f1402cbb7d6eb0804) | cache_tokens.py; LICENSE; Context7의 budget 문서 |
| [golemfactory/golem-js](https://github.com/golemfactory/golem-js) | [615796669b49de0fba55173052252a32d3e7434f](https://github.com/golemfactory/golem-js/tree/615796669b49de0fba55173052252a32d3e7434f) | src/experimental/reputation/system.ts |
| [golemfactory/yagna](https://github.com/golemfactory/yagna) | [d947d94ff0d3b0e0bac11686c2edf4ecb6aef699](https://github.com/golemfactory/yagna/tree/d947d94ff0d3b0e0bac11686c2edf4ecb6aef699) | README.md |
| [akash-network/provider](https://github.com/akash-network/provider) | [c43dbe34047a1795b9ec1ae42c7d1d77fd562601](https://github.com/akash-network/provider/tree/c43dbe34047a1795b9ec1ae42c7d1d77fd562601) | balance_checker.go; 공식 Providers & Leases |
| [n0-computer/iroh](https://github.com/n0-computer/iroh) | [a5e39c44d3d6dfaaff30b7292126e06ea0ab7a21](https://github.com/n0-computer/iroh/tree/a5e39c44d3d6dfaaff30b7292126e06ea0ab7a21) | README.md |
| [ai-dynamo/nixl](https://github.com/ai-dynamo/nixl) | [ebcca857592c39c9ce281186c3cea490dea224a7](https://github.com/ai-dynamo/nixl/tree/ebcca857592c39c9ce281186c3cea490dea224a7) | README.md |
| [open-telemetry/semantic-conventions-genai](https://github.com/open-telemetry/semantic-conventions-genai) | [e6658f14c9d9ea0760825f029cb82e7673f48fab](https://github.com/open-telemetry/semantic-conventions-genai/tree/e6658f14c9d9ea0760825f029cb82e7673f48fab) | model/gen-ai/registry.yaml |

추가 공식 근거: [Golem reputation](https://docs.golem.network/docs/reputation),
[Akash 임대 모델](https://akash.network/docs/learn/core-concepts/providers-leases/),
[hwloc](https://www.open-mpi.org/projects/hwloc/), [Ceph Squid CRUSH](https://docs.ceph.com/en/squid/rados/operations/crush-map/).
소스의 성능 수치·production 표현은 저자 보고이며 독립 재현하지 않았다.
USENIX 일부 원문 URL의 403은 arXiv 저자 판본과 공식 저장소로 보완했다.
TENT는 preprint, 오래된 Gavel/AdaptDL/Infiniswap 코드는 연구 기준선으로 취급한다.
문헌의 선정은 범위 있는 조사이며 인터넷 전체의 완전한 수집이나 성능 순위 검증은 아니다.

**다음 구현 결정:** 기존 K01 또는 corpus 작업 하나에 대해 “물리 이동 비용 + 근거 있는 신뢰도 + TEST_CREDIT 견적”을
기존 후보 비교·실행·정산 경로에 함께 연결한다. 그 실측 뒤 KV 캐시·모델 분할·공개 참여의 우선순위를 정한다.

