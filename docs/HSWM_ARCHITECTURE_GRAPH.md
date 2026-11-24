# HSWM 중심 입운구 구조와 사용하는 이유의 표준 그래프

<a id="multicluster-p2p-os"></a>
## 전체 컴퓨터 P2P 기반 멀티클러스터 OS

**입운구는 전체 컴퓨터가 피어로 참여하는 멀티클러스터 기반 운영체제다.** [2026-11-24 사용자 원문](../records/2026-11-24/multicluster-p2p-os/user-verbatim.txt)은
`USER_PRIMARY`인 `Statement`에 그대로 결속한다. `SystemScope`와 아래 운영 구조는 그 발화를 조회할 수 있게 만든
`SECONDARY_AI` 해석이다. 기존 OMC 저장소 UID를 참조하며, 사도 인격과 저장소의 식별자는 각 소유 기록을 따른다.

| 운영 층 | 다루는 범위 |
|---|---|
| 호스트 OS | 한 컴퓨터의 커널·드라이버·프로세스 실행과 물리 자원 관측 |
| 컴퓨터 피어 | 컴퓨터의 지속 신원·참여 조건, 작업마다 바뀌는 요청·실행·저장·검증 역할 |
| 클러스터 | 같은 운영 범위에서의 관측·입장·예약·작업 배치와 결과 검증 |
| 클러스터 간 P2P 연합 | 컴퓨터와 클러스터를 잇는 탐색·전송·경로 선택, 단절·응답 유실·재연결 처리 |

전체 컴퓨터를 피어 단위로 다루고, 피어가 제공할 자원·기간·작업의 범위는 그 소유자의 정책과 동의에 따른다.
**DW**는 사용자 원천·키·작업이 보호되는 영역이다. **회사 METAHUMO**의 장비·서비스는 회사 소유 정책을 따른다.
**공개 METAHUMO P2P**는 일반 참여자가 허용한 자원을 주고받는 영역이며 공개 범위·신뢰 등급은 D07에 남아 있다.
세 영역의 `permissionState`는 위임을 판정할 조건을 가리킨다. [권한 사용자 원문](../records/2026-11-22/metahumo-public-p2p-dw-private/user-verbatim.txt) · [운영 헌법](OMC_CONSTITUTION.md#authority).

입운구의 여러 컴퓨터에 걸친 배치·실행·회수는 CHU_OS의 내용 주소·그래프 작업환경, HSWM의 의미·선택·학습, HOH의 사람 접점·검사 묶음·합격 조건,
MHC의 자금 예약·정산 계약과 연결된다. 예를 들어 `contract:semantics`에서 실행 결과를 어디까지 보존해야 하는지,
`contract:recovery`에서 단절된 이전 실행이 다시 연결될 때 무엇을 재확인해야 하는지 읽을 수 있다.
조정기·중계·합의 방식은 평가할 설계 선택이며 공개 P2P 가입·철회와 두 클러스터의 통합 복구는 미검증이다.

| 조회 | 반환 내용 |
|---|---|
| `architecture query os-scope` | OMC 정의, 정확한 사용자 발화와 그 원천, 통합 상태 |
| `architecture query os-levels` · `architecture query os-domains` | 네 운영 층과 세 참여 영역의 권한 조건 |
| `architecture query os-contracts` · `architecture why contract:placement` | 계약이 속한 층, 연계 구성요소, 적용 영역, 보호 조건, 검증 계획 |
| `architecture query os-papers` · `architecture query os-observations` | 인역강의 논문 13편과 확인한 페이지·PDF 해시, 로컬 페이지/THP 및 D05 관측이 적용되는 계약 |

`ResearchReference`는 인역강 원장이 고정한 문헌 보고서의 서지·페이지·PDF SHA-256을 그대로 대조한다. PDF를 조회 때마다 내려받는 방식 대신 이미 확인한 판본에 연결한다.
`ReportedObservation`은 보고서의 실제 문구에 결속하고, 로컬 페이지 폴트·THP와 특정 HOH 작업의 D05 비교로 관측 범위를 제한한다.
두 타입 모두 `SOURCE_REPORTED`이며 공개 멀티클러스터 OS의 가동·이득은 평가 계획으로 남겨 둔다.

두 기존 출처는 최신 바이트를 다시 대조했다. 인역강 기록 실행기의 변경은 CHU 원문 수용 검사 추가였고,
MHC의 로컬 시험 정산 문서에는 HOH 예약·환불 사례가 추가됐다. 기존 작업의 판정과 관측 범위는 같으며 이전 핀은 Git 이력에서 조회할 수 있다.

## 기존 HSWM 구조와 이용 이유

2026-11-09 후속에서는 MHC의 [OMC 시험 정산 연결](../../metahumocoin/docs/OMC_TEST_CREDIT_BRIDGE.md)을
자금 예약·정산 capability의 구현 근거로 추가했다. 실제 로컬 작업 두 건의 지급·재구매는 확인했고,
DGX 원격 경로는 기존 메모리 admission 거절을 보존했다. 원격 정산·HSWM 학습의 통합 상태는
여전히 NOT_VERIFIED이며 이 국소 관측으로 전체 효능을 승격하지 않는다.

2026-11-08 · 설계·해석 SECONDARY_AI. [현재 사용자 지시](../records/2026-11-08/hswm-architecture-graph/user-request.txt)는 별도 원문이다.

사용 이유는 이미 [플라이휠](../graph/flywheel.json)과 [발표 분석](../graph/omc-presentation.json)에
원문·가설·관계·평가 조건으로 구축돼 있었다. 각각 자체 JSON/Python 계약을 사용했다.
이번에는 기존 claim UID 8개와 원문 식별자를 유지하면서, 직전 인역강 연구의 HSWM·P2P·MHC·333
판단과 함께 JSON-LD → RDF → SHACL → SPARQL 경로로 연결했다.

정본은 [hswm-architecture.jsonld](../graph/hswm-architecture.jsonld),
형태·타입·기수 계약은 [SHACL](../graph/hswm-architecture.shacl.ttl), 실제 소비자는
[architecture_graph.mjs](../scripts/architecture_graph.mjs)와 `python3 cli.py architecture`다.
기존 그래프를 복제해 새 정본으로 바꾸지 않는다. `ExistingClaim`은 선택한 필드의 투영이며
원래 그래프의 해시·동일 UID·권위·주장 상태·조건을 검사한다. 원 그래프의 모든 간선을 옮긴 무손실 export는 아니다.

## 이미 있던 당위성과 이번 연결

모든 아래 효용은 성립 조건을 가진 가설이다. 사용자 원문에 있는 미래상·규범적 방향과 실제 측정된
성능을 구분한다. ‘참여자가 많아짐’이나 ‘노드가 늘어남’만으로 효용이 입증되지는 않는다.

| 이유 ID | 누구에게 어떤 이유인가 | 성립 조건과 평가 |
| --- | --- | --- |
| `better-answers` | 같은 모델·총토큰에서 더 유용한 답변 | 개인 LLM·일반 검색 증강과 동일 예산, 미노출 과제, 독립 채점으로 비교 |
| `resource-access` | 개인 기기를 넘는 도구·데이터·계산 활용 | 준비·전송·접근·운영비를 포함해 실제 완료 가능한 과제가 늘어나는가 |
| `contribution-return` | 작은 자원 기여의 대가로 공동 지능 재이용 | 합의·기여 비용·단일 지급·철회·환불, 얻은 잔액만으로 실제 다음 작업 구매 |
| `adaptive-cost` | 장비·망 상태에 맞는 실행으로 총비용 개선 | 고정 배치와 같은 품질을 유지하며 전체 지연·비용·실패를 비교 |
| `accumulated-learning` | 이용 경험이 다음 실행의 조직과 선택에 반영 | 결과에 결속된 owner 갱신과 새 프로세스의 판본 사용; 효능은 별도 대조 |
| `easy-entry` | 익숙한 결제와 명확한 조건으로 이용 시작 | 원문의 현금/기존 결제 방향을 보존하고 금액·자산·권한·철회 조건의 이해를 확인 |

`Motivation → basedOn → Statement/ExistingClaim → SourceArtifact`로 근거를,
`Motivation → needs → Capability → realizedBy → SourceArtifact(CODE)`로 구현 위치를,
`Motivation/Capability → evaluatedBy → Evaluation`으로 판별 기준을 찾는다.
명명·요약·역할 배정은 AI 해석이다. `Statement.authority`는 정확한 인용문의 출처 권위이며
AI가 붙인 label을 사용자 발화로 만들지 않는다. `왜 입운구 아키텍쳐인가.txt`는 기존과 같은
SOURCE_DOCUMENT로 유지하고, 대화 원문 파일은 USER_PRIMARY로 구분한다.

## 구조와 현재 상태

```mermaid
flowchart LR
  R[사용 이유와 조건] --> C[필요한 능력]
  C --> H[HSWM 문맥·실행 선택]
  H --> B[MHC 계약·자금 예약]
  B --> P[P2P 입력 전달]
  P --> O[OMC owner 실행]
  O --> V[결과·종료 검증]
  V --> M[MHC 계약별 지급·환불]
  V --> W[HSWM 결과 평가·관계 갱신]
  W --> H
  W --> F[인역강 근거·판본 연결]
  M --> F
  R --> E[비교 기준·반례·미실행 평가]
```

이 흐름은 이번 적용 설계이며 HSWM의 고정 부품 분해가 아니다. HSWM의 의미 실행·학습,
OMC의 실행·전송·자원 반환, MHC의 계약·원장, 인역강의 근거 기록은 기존 owner 계약으로 연결한다.
실행 전 MHC의 자금 예약과 OMC의 자원 예약은 서로 다른 owner의 트랜잭션이며 동일 operation의
조회·복구로 대조한다. 학습 점수를 코인 지급액으로 바꾸지 않고, 지출 총량·단일 종결은 원장이 강제한다.
DW와 회사 METAHUMO의 권한 구분을 유지하며 링크·소유·관측을 접근 승인으로 바꾸지 않는다.

333은 `REFERENCE_ONLY`, 새 판단은 `NOT_REQUIRED_FOR_BASELINE / PROPOSED`다.
libp2p는 기존 구현 기준선, iroh는 비교 후보다. 원문의 블록체인 필요성 주장은 별도 Statement로 보존한다.
333을 필수화하지 않는 AI 제안을 사용자 원문 철회, 특정 체인 채택 또는 333 삭제로 해석하지 않는다.

`EXISTING_CODE/PARTIAL_CODE/PLANNED`는 파일 수준의 구현 상태다. 모든 능력의 이 통합 범위는
`NOT_VERIFIED`, 효과는 `NOT_EVALUATED`이며 평가 계획은 `NOT_EXECUTED`다.
현행 source pin과 인역강 연구의 COMPLETE는 실행 통합·공개 기여 운영·경제 효과를 대신하지 않는다.

## 관계 계약

RDF에서 다자 관계를 잃지 않도록 역할과 흐름을 노드로 표현한다. 모든 관계 끝점은 로컬 모델에
존재해야 하며 역할 상태·근거·이유를 보존한다. 피드백 순환을 허용하며 전체 그래프를 DAG로 강제하지 않는다.

| 관계/필드 | domain → range | 기수·뜻 |
| --- | --- | --- |
| `quotedFrom` | Statement → SourceArtifact | 정확히 1; 인용 바이트의 원천 |
| `projectionOf` | ExistingClaim → SourceArtifact(GRAPH) | 정확히 1; 기존 UID와 원 기록 조회 |
| `basedOn` | Motivation/RoleBinding/Interaction/DesignDecision → SourceArtifact/Statement/ExistingClaim | 1..N; 해당 판단의 근거 |
| `needs` | Motivation → Capability | 1..N; 효용을 실현할 기능 |
| `evaluatedBy` | Motivation/Capability/Gap → Evaluation | 1..N; 독립 비교·반례의 위치 |
| `realizedBy` | Capability → SourceArtifact(CODE) | 구현 상태에는 1..N, PLANNED에는 0; 파일 존재를 운영 성공으로 올리지 않음 |
| `component/capability/owner` | RoleBinding → Component/Capability/Owner | 각각 1; 역할·소유·근거가 결속된 다자 관계 |
| `from/to/guard` | Interaction → Capability/Capability/Invariant | from/to 각각 1, guard 1..N; 흐름·조건·판정 범위 |
| `component/basedOn` | SystemScope → Component/Statement | 각각 1; OMC 저장소와 그 사용자 정의 |
| `system` | OperatingLevel/ParticipationDomain → SystemScope | 정확히 1; 층의 작동 범위와 참여 영역의 권한 경계 |
| `atLevel/appliesTo` | OperatingContract → OperatingLevel/ParticipationDomain | 각각 1, 1..N; 계약을 읽는 층과 적용하는 영역 |
| `interfacesWith` | OperatingContract → Component | 0..N; 접속하는 구성요소와 소유 역할 |
| `needs/guard/evaluatedBy` | OperatingContract → Capability/Invariant/Evaluation | 각각 1..N; 구현 근거, 보호 조건, 반례와 평가 |
| `informs/basedOn` | ResearchReference/ReportedObservation → OperatingContract/SourceArtifact | 각각 1..N, 1; 설계와 실험에 쓰는 근거와 고정 연구 원문 |
| `derivedFrom/attributedTo` | 해석 기록 → SourceArtifact/Agent | PROV-O 근거·귀속; 사용자 원문과 AI 해석을 구분 |

`externalUid`는 다른 정체성을 참조하는 문자열이다. 새 `owl:sameAs`, 인격/저장소 병합,
공유 KG 정전 승격을 만들지 않는다. 사용자 수요는 Motivation, 사용을 가능하게 하는 요소는
Capability, 아직 실패할 수 있는 조건은 Gap/Evaluation로 구별한다.

## 실제 조회와 내보내기

```sh
python3 cli.py architecture --help
python3 cli.py architecture check
python3 cli.py architecture query why
python3 cli.py architecture why contribution-return
python3 cli.py architecture query roles
python3 cli.py architecture query flow
python3 cli.py architecture query 333
python3 cli.py architecture query gaps
python3 cli.py architecture query sources
python3 cli.py architecture query prior
python3 cli.py architecture query research
python3 cli.py architecture query unmeasured
python3 cli.py architecture query os-scope
python3 cli.py architecture query os-domains
python3 cli.py architecture why contract:placement
python3 cli.py architecture export --format turtle --out .local/architecture/graph.ttl
```

질의는 고정된 15개 SELECT를 실행한다. `why`는 선택한 이유나 OS 계약에서 근거·구현·평가로 내려가는
읽기 패킷이다. query/why/export는 먼저 현재 source bytes, 인용, 기존 claim 투영과 인역강 연구 판본을
검사하므로 원문이 바뀌면 실패한다. `show`는 선언 원본을 읽는 명령이며 별도 검증 주장이 아니다.
내보내기는 Turtle·N-Quads·JSON-LD를 지원하며 `.local/` 아래 새 파일만 쓴다.

네트워크·HSWM store·지급 실행은 하지 않는다. JSON-LD 외부 context, SHACL import,
SPARQL SERVICE와 query network 호출을 막는다. 원문 파일은 명시된 OMC/HSWM/MHC/인역강/333
owner root 안에서만 읽고 symlink·상위 경로 이동·파일/전체 바이트 상한 위반을 거절한다.
공통 [RDF loader](../scripts/rdf_runtime.mjs)는 기존 HSWM package의 n3 2.7.2, jsonld 9.0.0,
rdf-validate-shacl 0.6.5, Comunica 5.3.0을 재사용한다. HSWM 프로그램을 호출하는 연결과 구분한다.

## 표준과 검증 범위

[JSON-LD 1.1](https://www.w3.org/TR/json-ld11/)로 원본을 표현하고 RDF로 변환한다.
[SHACL Core](https://www.w3.org/TR/shacl/)로 타입·필수 값·기수를 검사하며,
[SPARQL 1.1](https://www.w3.org/TR/sparql11-query/)로 실제 답을 구한다.
[PROV-O](https://www.w3.org/TR/prov-o/)의 원천·귀속 관계를 사용한다.
공식 권고문을 2026-11-08 확인했으며 이 로컬 어휘가 W3C 인증을 받았다는 뜻은 아니다.

SHA-256·정확한 인용·legacy projection·연구 원장/commit 대조와 owner 일치 검사는 별도 소유 코드가 담당한다.
출력의 노드/트리플 개수와 함께 15개 질문의 전체 결과 행을 정확히 대조한다.
회귀 검사는 실제 RDF roundtrip, 직접 RDF 변조에 대한 SHACL 거절, 위조 인용·출처 drift·잘못된 판본,
잘못된 역할/owner, 가설의 완료 승격, 외부 질의, source symlink와 실제 CLI 조회를 포함한다.

```sh
node --test --test-concurrency=1 tests/test_architecture_graph.mjs tests/test_memory_plan.mjs
python3 -m unittest tests.test_graph_checks
python3 cli.py check
```

OMC 전체 `check` inventory에도 등록했다. 이 검사는 출처·구조·질의 기능을 확인하며,
사람들이 실제로 개인 LLM이나 기존 클라우드보다 입운구를 선호한다는 증명은 아니다.
다음 기술 검증은 `query gaps`, 당위성의 검증 조건은 `why REASON_ID`에서 이어 읽는다.
