# 입체운행구름(OMC): 연구 지형과 경계

이 저장소는 8번 사도 **입체운행구름 / Orbital Motion Cloud (OMC)**의 고정 원문 아카이브와 읽기 지도다. OMC는 연구·조직·기술 설계가 만나는 상위 이름으로 기록되지만, 이 안내문은 새 능력·런타임·정전을 만들지 않는다. 원문은 `SOURCE_DOCUMENT`, 여기의 연결·질문·순서는 `SECONDARY_AI`다.

## 정의 색인

여러 문서에 흩어진 “입운구는 무엇인가”를 한곳에 모은다. 각 행의 문장은 연결된 원문을 줄인 것이며,
묶음의 배치와 아래 한 문단 요약은 `SECONDARY_AI`다. 사용자가 구분한 세 관점을 묶는 축으로 쓴다.
KG의 `sym:Character:입체운행구름` 판정 이력에는 약칭 정정(2026-08-30)만 있고 정의를 대체한다는
사용자 판정은 확인되지 않았다. 따라서 아래 정의들은 **대체가 아닌 공존**으로 배치하며,
사용자가 대체를 선언하면 이 표를 고친다.

**한 문단 요약.** 입운구는 agent 시대의 cloud다. 철학적으로는 원리(프로그램)를 실제로 동작하게 하는
에너지이자 존재의 자리이고, 기술적으로는 자유·경제·합의 아래 각자의 토큰·컴퓨팅을 기여해 MHC를 얻고
그것으로 거대 HSWM·CHU의 지능을 이용하는 구조다. 그 구조는 하드웨어 네이티브이며, 의미와 연결은
그대로 두고 작업·데이터·도구의 물리 배치를 실제 장비 조건에 맞춰 계속 리밸런싱한다.

사용자가 11월 11일에 직접 지정한 기술적 중심은 **“컴퓨터 클러스터 인터넷 자원 리밸런싱”**이다.
10월의 하드웨어 적응형 데이터 배치는 이 중심을 구체화하는 기능 중 하나다. [11월 11일 원문](../records/2026-11-11/core-resource-rebalancing/user-verbatim.txt) · [10월 10일 원문](../records/2026-10-10/hardware-adaptive-placement/user-verbatim.txt)

### 정의 그래프 읽기

[정의 그래프](../graph/omc-definitions.jsonld)는 사도와 프로젝트의 기존 식별자를 각각 유지한다.
아래 표는 빠른 색인이다. 그래프에서는 각 요약에서 정확한 발췌, 원본 파일과 행, 권위, 바이트 해시까지 따라갈 수 있다.

```sh
python3 cli.py definition list
python3 cli.py definition query --name 입운구 --facet 리밸런싱
python3 cli.py definition query --facet 철학
python3 cli.py definition query --facet 관점
python3 cli.py definition check
```

조회 이름은 입운구·입체운행구름·OMC·Orbital Motion Cloud다. 공유 KG의 축약어 조회 지시
(`sym:Note:omc-shortname-routing-2026-10-15`)는 사도와 프로젝트를 같은 이름으로 찾도록 연결한다. 이름으로 조회하면 두 대상이 함께 나오고, 각 설명의 `about`에 해당 대상의 ID가 표시된다. 사도만 찾으려면 `--name sym:Character:입체운행구름`, 프로젝트만 찾으려면 `--name omc:continuous:omc`를 쓴다.
영문 약칭을 OMC로 고친 8월 30일 판정은 `sym:UserVerdict:omc-canonical-abbreviation-2026-08-30`에 있다.
5월 20일 KG 기록 `sym:AbstractNode:omc-dim-optimization-orchestration-2026-05-20`의 `body`에는
“*다양한 것을 하나의 수치로* 환원 + 최대화 (single metric optimization)”와 “**컴퓨팅 파워 관리** + **data 규격화/구조화 정도 판단**”이 있다.
2026-11-19 조회에서 이 기록의 권위는 `UNSPECIFIED`, 수명 상태는 `UNKNOWN`이었다. 정의 그래프는 이 조회 메모를 인용한다.

그래프의 `about`은 요약(Claim)에서 대상(Subject) 하나를, `derivedFrom`은 요약에서 발췌(Excerpt) 하나 이상을,
발췌에서 원천(Source) 하나를 가리킨다. `aspectOf`를 따라가면 특정 기능이 어느 넓은 설명에 속하는지,
`supersedes`를 따라가면 정정된 약칭이나 교체된 명단이 무엇이었는지 알 수 있다.
두 관계는 각각 같은 대상에 대한 요약에서 다른 요약으로 향하며, 각 요약에서 최대 한 건씩 연결한다.
요약·주제 분류는 AI가 작성했다. `DOCUMENTED`는 출처에 기록된 설명,
`DIRECTION`은 목표·요구, `INTERPRETATION`은 해석, `HISTORICAL`은 역사적 설명, `OPEN`은 원문에 세부 답이 없는 질문이다.
혼합 문서에서는 인용한 행과 그 행의 권위를 따로 읽는다. 날짜는 원문이나 보존 기록에서 확인되는 날이며,
날짜를 알 수 없는 창작물에는 수집일을 발화일로 넣지 않았다. `relatedUid`는 다른 그래프에서 찾아볼 식별자다.

범위는 이 모듈의 보존 자료와 정의를 직접 다룬 사용자 원문, 발표·논증의 기존 분석, 이름과 이력에 관한 공유 KG 조회다.
기존 `metahumotonic-apostles`와 `infrastructure-orchestration` 연구의 WHAT_IS 자료를 함께 찾는 색인으로 두었다.
논증의 전제는 [철학 논증 그래프](../graph/omc-foundations.json), 발표 쪽별 근거는 [발표 그래프](../graph/omc-presentation.json), 구현 순서와 수용 기준은 [개발 계획](DEVELOPMENT_PLAN.md)에서 이어진다.

| 묶음 | 정의 | 시점·권위 | 원문 | 풀어 쓴 문서 |
|---|---|---|---|---|
| 정체성 | 12사도 8번, 약칭은 OMC만 사용 | 2026-08-30 사용자 판정 | [SOURCES.md](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md) | `APOSTLE_MODULE.json` |
| 상위 프로젝트 | agent 시대의 cloud. HSWM·HOH·기존 연구가 모두 연결됨 | 2026-10-17 사용자 | [원문](../records/2026-10-17/continuous-tool-growth/user-agent-cloud.txt) | [CONTINUOUS_TOOL_GROWTH](CONTINUOUS_TOOL_GROWTH.md) |
| 철학적 OMC | 존재의 사도. 에너지 + 데이터 4위상(CHU·AGENT_CLOUD·OM_MANI_PADME_HUM·RUNTIME) | 2026-04-28, 자료집이 기록한 사용자 정전 | [SOURCES.md](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md) | [OMC_LOGICAL_FOUNDATIONS](OMC_LOGICAL_FOUNDATIONS.md) |
| 철학적 OMC | “에너지야. 다른것들은 원리인데 원리를 동작하게 해주는 그런 개념” | 자료집이 인용한 사용자 발화 | [SOURCES.md](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md) | [OMC_LOGICAL_FOUNDATIONS](OMC_LOGICAL_FOUNDATIONS.md) |
| 기술적 OMC: 목적 | P2P 자유·경제·합의. 자원을 상시 제공해 크레딧을 얻고 거대 HSWM·CHU에서 답을 얻음 | 2026-10-10 사용자 | [원문](../records/2026-10-10/resource-credit-shared-intelligence/user-verbatim.txt) | [RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md) |
| 기술적 OMC: 목적 | 토큰·컴퓨팅 기여 → 코인 → 비행기맨(초거대 통합 CHU의 인지능력체)에게 지식을 구함 | 2026-10-10 사용자 | [원문](../records/2026-10-10/bhgman-contribution-knowledge/user-verbatim.txt) | 위와 같음 |
| 기술적 OMC: 구조 | 하드웨어 네이티브. 소프트웨어가 귀했던 시대의 획일적 서버 구조 다음의 아키텍처 | 2026-10-13~14 사용자 | [문서 말미 인용](ORBITAL_MOTION_CLOUD_ARCHITECTURE.md) | [ORBITAL_MOTION_CLOUD_ARCHITECTURE](ORBITAL_MOTION_CLOUD_ARCHITECTURE.md) |
| 기술적 OMC: 구조 | 컴퓨팅·메모리·디스크·AI 토큰의 느슨한 결합, 데이터 이동 속도와 기기 신뢰도 계산, MHC 기반 | 2026-11-10 사용자 | [원문](../records/2026-11-10/physical-resource-mhc/README.md#user-source) | [OMC_OPERATING_MODEL](OMC_OPERATING_MODEL.md#physical-resource-mhc) |
| 기술적 OMC: 핵심 동작 | 추상 HSWM 구조와 연결성은 그대로 두고 하드웨어 상황에 맞춰 데이터를 분산 배치 (기능 중 하나) | 2026-10-10 사용자 | [원문](../records/2026-10-10/hardware-adaptive-placement/user-verbatim.txt) | [HARDWARE_ADAPTIVE_PLACEMENT](HARDWARE_ADAPTIVE_PLACEMENT.md) |
| 기술적 OMC: 핵심 동작 | 가장 중요한 것은 메모리·CPU·GPU 리밸런싱. 바인딩을 깨지 않고 대역폭·지연을 고려 | 2026-10-16 사용자 | [원문](../records/2026-10-16/rebalancer-priority/user-verbatim.txt) | [REBALANCER](REBALANCER.md) |
| 기술적 OMC: 핵심 동작 | 최적화 리밸런싱과 사용 중 도구의 지속적 증가 | 2026-10-17 사용자 | [리밸런싱 원문](../records/2026-10-17/agent-cloud-research/user-rebalancing.txt) · [도구 증가 원문](../records/2026-10-17/continuous-tool-growth/user-correction.txt) | [AGENT_CLOUD_RESEARCH](AGENT_CLOUD_RESEARCH.md) |
| 기술적 OMC: 코어 | 컴퓨터 클러스터 인터넷 자원 리밸런싱 | 2026-11-11 사용자 | [원문](../records/2026-11-11/core-resource-rebalancing/user-verbatim.txt) | [REBALANCER](REBALANCER.md) |
| 디멘션 워커가 보는 OMC | 다른 두 관점과 다르다는 것만 밝혀짐. 내용은 미정 | 2026-10-10 사용자 | [원문](../records/2026-10-10/mind-omc-perspectives/user-verbatim.txt) | [OMC_PERSPECTIVES_AND_MIND](OMC_PERSPECTIVES_AND_MIND.md) |

[OMC_LOGICAL_FOUNDATIONS](OMC_LOGICAL_FOUNDATIONS.md)의 “기술철학적 OMC”는 철학과 기술 사이를 잇는
AI 논증의 설명 수준이며 사용자가 구분한 네 번째 관점이 아니다. 운영 권한의 구분(Dimension Walker와
METAHUMO)은 정의가 아닌 운영 규칙이므로 [운영 헌법](OMC_CONSTITUTION.md)에서 다룬다.

## 정의에서 개발 순서로

정의의 기술 부분은 한 바퀴의 순환으로 읽힌다: **요청 → 비용·신뢰도·이동 속도를 계산한 자원 선택 →
배치·실행 → 결과 검증 → MHC 정산 → 다음 선택에 반영.** 도구 증가는 이 순환이 돌면서 생긴 도구가
다음 요청의 능력이 되는 것이고, 리밸런싱은 순환 중 배치를 다시 맞추는 것이다. 각 구간의 제한형 구현은
이미 있으므로(README의 구현 목록), 새 구간을 늘리기보다 실제로 반복되는 작업 하나를 이 순환 전체에
통과시키고 같은 작업의 전후를 비교하는 것을 우선한다. 이 순서는 `SECONDARY_AI` 제안이다.
작업 단위·선행 관계·기존 계획과의 연결은 [개발 순서 계획](DEVELOPMENT_PLAN.md)에 있다.

## 사용자가 구분한 세 관점

2026-10-10 사용자는 **기술적인 OMC**, **실제 철학적인 OMC**, **디멘션 워커가 보는 OMC**가 각각 다르다고 밝혔다. 아래의 기술·기존 자료 설명을 이 세 관점 전체의 정의로 읽지 않는다. [세 관점과 MIND 원문](OMC_PERSPECTIVES_AND_MIND.md)에 직접 발화와 비행기맨 관련 원문을 연결했다. 각 관점의 세부 내용과 관계는 열린 상태로 남긴다.

## 이름과 층위

철학적·기술철학적 설명은 [OMC 논리 구성](OMC_LOGICAL_FOUNDATIONS.md), 기존 주장과
보완 가정의 구분은 [원문 검토](OMC_FOUNDATION_SOURCE_REVIEW.md)에서 이어진다.
이 논증은 존재·지속·공동 지능과 네 순환의 관계를 전개한 후속 AI 연구다.

이후 사용자는 **자유·경제·합의**를 핵심으로 강조하고, 토큰·컴퓨팅 기여로 얻은 코인으로
지식을 구하는 상대이자 **초거대 통합 CHU에서 동작하는 인지능력체를 비행기맨**으로 명명했다.
[사용자 명명과 기여·지식 순환](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md)을 현행 설명에 반영한다.

- **OMC**는 Orbital Motion Cloud의 약칭이다. `OM`은 이 모듈의 동의어로 쓰면 안 된다. OMC와 OMD를 같은 대상으로 합치지 않는다.
- **OMD**는 Piper/CitC 비유에서 “한 공유 source of truth와 병렬 write 조정” 쪽으로 놓인 별도 조정·데이터 축이다. 반대로 Borg/Kubernetes 쪽은 compute orchestration 축으로 333·ORRR와 연결된다. [KUBERNETES_BORG_ABSORPTION_2026-07-15.md:11-24](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/KUBERNETES_BORG_ABSORPTION_2026-07-15.md)
- 따라서 OMC는 OMD의 이름 바꾸기가 아니며, 333·ORRR·engineboy·OM_MANI_PADME_HUM을 한 실행 시스템으로 이미 배포했다는 주장도 아니다.

## 연구 갈래

## 핵심 인격/개념: 기술 갈래보다 먼저

원문은 OMC를 “존재의 사도”로 두고 CHU·AGENT_CLOUD·OM_MANI_PADME_HUM·RUNTIME의 네 위상, 정보=에너지=진동=인프라라는 연결을 제시한다. [SOURCES.md:1-18](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md) 같은 원문은 접근불허의 구름과 CLOUD CONNECT의 서사를 기록하고, 비행기맨만 연결 가능하다는 표현을 보존한다. 이는 신화적/사용자 source 표현이며 현재 access-control 구현 명세가 아니다. [SOURCES.md:18-23, 187-225](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md)

구체적으로 AGENT_CLOUD는 agent들이 모이는 분산 compute substrate로, CHU는 순수 데이터 위상으로 놓인다. OM_MANI_PADME_HUM은 진동의 층, RUNTIME은 다른 원리/프로그램을 동작시키는 에너지의 층으로 설명된다. 이 네 층을 실제 서비스·같은 API·동일한 물리 이론으로 동일시하지 않는 것이 중요하다. [SOURCES.md:67-109, 125-133](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/SOURCES.md)

### 333: free P2P substrate와 합의의 국소화

333 자료집은 OMC 휘하의 free/decentralized P2P browser substrate로 설명하고 ORRR의 paid 축과 짝을 이룬다고 적는다. [333/SOURCES.md:1-18](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/333/SOURCES.md) PROM 16은 full blockchain·PoW·전역 total order를 cargo-cult로 분류하고, owned-object broadcast, CRDT, content addressing, BFT-CRDT를 별도 설계 후보로 분리한다. 이는 해당 보고서의 설계 판정이며 외부 실험 재현 결과가 아니다. [333/PROM_16_REPORT.md:1-12](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/333/PROM_16_REPORT.md)

Kubernetes/Borg 문서는 Piper와 Borg를 먼저 분리한다. Kubernetes의 etcd/Raft는 강한 합의 대조군이고, Omega OCC는 낙관적 동시성·충돌 감지 측의 부분 거울로 제시된다. 같은 문서는 333의 durability, browser substrate, dynamic membership를 남은 프론티어로 적는다. [KUBERNETES_BORG_ABSORPTION_2026-07-15.md:1-18](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/KUBERNETES_BORG_ABSORPTION_2026-07-15.md), [333/SOURCES.md:35-52](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/333/SOURCES.md)

### OM MANI PADME HUM: feasibility를 구성요소로 쪼개기

P2P substrate, token primitive, cold-start, real-world cases는 별개 파일이다. 그래서 “기술 가능”이라는 한 단어로 합치지 않는다. `A_p2p_substrate`는 browser/WebRTC·libp2p 등 substrate 질문, `B_token_primitives`는 ledger/token 질문, `C_cold_start_sustainability`는 relay·인센티브·지속성 질문, `D_real_world_cases`는 사례 비교를 담당한다. [INDEX.md:1-36](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/OM_MANI_PADME_HUM/PROM_16_TECH_FEASIBILITY_2026-05-20/INDEX.md)

### engineboy: 측정 가능한 설계 초안

engineboy 묶음은 FSM, 333 binding, measurement playbook, caching/traffic hierarchy, semantic hypergraph NN을 각각 preliminary 문서로 남긴다. 파일명 속 `PRELIMINARY`와 보고서의 상태 표시는 구현 완료나 성능 확인으로 올려 읽지 않는다. [engineboy/EMERGENCE_ENGINE_FSM_DESIGN_PRELIMINARY_2026-07-13.md:1-12](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/engineboy/EMERGENCE_ENGINE_FSM_DESIGN_PRELIMINARY_2026-07-13.md)

## 현재 증거와 한계

`PROM_16_FAMILY_VERIFICATION_REPORT.md`는 family 문서들을 당시의 질문·근거·gap으로 정리한 검증 보고서다. [PROM_16_FAMILY_VERIFICATION_REPORT.md:1-18](../sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/PROM_16_FAMILY_VERIFICATION_REPORT.md) 이 저장소는 그 결과를 재실행하지 않았고, Kubernetes clone·333 테스트·외부 논문을 현재 환경에서 다시 검증하지 않았다. 현 상태는 **원문 byte 보존 + 안내문 갱신**이다.

다음 읽기는 [RESEARCH_MAP](RESEARCH_MAP.md), 재현 가능한 조사 절차는 [HOW_TO](HOW_TO.md)를 따른다.
