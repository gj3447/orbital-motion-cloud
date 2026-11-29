# Agent 시대의 cloud: 입운구·HSWM·HOH와 지속적 도구 증가

2026-10-17 · 사용자 원문을 형식화한 `SECONDARY_AI` 공학 모델.

**입운구는 agent 시대의 cloud다.** 이것이 사용자가 명시한 상위 프로젝트 정의다.
HSWM·HOH·기존 연구들이 그 cloud의 지속 상태, 이용·참여, 도구와 실제 실행·자원으로
연결된다는 방향을 함께 보존한다. 작업 중 도구가 계속 생기고 이후 작업의 능력으로 편입되는
것은 이 cloud의 핵심 동작이다. 아래 로컬 질의 도구 구현은 그 동작 일부의 실행 근거다.

**최적화 리밸런싱도 핵심 동작이다.** [사용자 정정](../records/2026-10-17/agent-cloud-research/user-rebalancing.txt)을
[후속 인터넷 조사·56개 원자의 native HSWM 연구](AGENT_CLOUD_RESEARCH.md)에 반영했다.
도구 증가로 달라진 자원 수요와 실제 장비 조건을 함께 보고 프로그램·데이터·배치를 최적화한다.

[처음 작성한 글](../왜%20입운구%20아키텍쳐인가.txt)과
[도구 증가 정정](../records/2026-10-17/continuous-tool-growth/user-correction.txt),
[agent cloud 정의](../records/2026-10-17/continuous-tool-growth/user-agent-cloud.txt)를 출처로 사용한다.
그래프의 `USER_ASSERTION.quote/text`만 실제 사용자 발췌다. 원문 레코드의 제목·설명,
개념 분할, 관계와 아래 순환은 AI가 작성한 해석이다. 사용자 원문과 AI 해석은 각각 다른
원자이며, 출처 파일의 실제 바이트 해시와 발췌 일치를 읽기 경계에서 검사한다.

```mermaid
flowchart LR
    Q[요청과 문맥] --> G[작업 중 도구 생성]
    G --> I[도구의 의미·출처·판본을 HSWM에 연결]
    I --> C[사용 가능한 능력 집합 확장]
    C --> N[다음 요청에서 발견·선택]
    N --> E[적합한 자원에서 실행]
    E --> F[결과를 이후 연결과 선택에 반영]
    F --> Q
```

이 그림은 목표 구조의 해석이다. 아래 구현은 새 그래프 질의를 도구로 편입·재사용하는
로컬 순환을 실행한다. 자동 코드 생성이나 지능 향상을 실측한 기록은 아니다.
단계는 HSWM의 고정 구성요소 분해가 아니며, Semantic Weight와 보상·자원 수치를 합치지 않는다.

## 철학·HOH·플라이휠·삼단 구조

철학적으로는 원리·지식·도구가 실제 활동이 되도록 연산·기억·관계를 제공하고, 활동의
결과가 다음 활동의 능력과 조건으로 남는 구조로 읽는다. 이는
[기존 철학 논증](OMC_LOGICAL_FOUNDATIONS.md)을 이번 도구 증가 설명과 연결한 AI 해석이다.
자유·경제·합의, 개인의 자원 기여와 코인, 공동 지능에 대한 지식 요청은
[사용자 발언](../records/2026-10-10/bhgman-contribution-knowledge/user-verbatim.txt)으로 구별한다.
비행기맨은 그 발언에서 초거대 통합 CHU에서 동작하는 인지능력체의 이름이다.
입운구·HOH·비행기맨을 같은 개체로 병합하지 않는다.

**HOH는 대화·콘텐츠·결과 평가의 접점이고, 입운구는 요청이 도구와 실제 자원의 활동으로
실현되는 구조다.** HSWM은 그 과정의 지속적인 의미·관계·프로그램·경험 상태를 맡는 방향이다.
HOH가 장기적으로 기기를 OMC/Foundation의 참여 노드로 연결하는 창구가 된다는
[방향](../records/2026-10-11/hoh-chat-flywheel/user-direction.txt)도 함께 보존한다.

플라이휠은 두 순환을 연결한다. 요청 → 새 도구 → 축적·발견 → 실행 → 결과·평가 → 다음 요청의
능력이라는 순환과, 유용성 → 재이용·기여 → 자원·보상 → 공동 지능 이용이라는 순환이다.
[같은 모델·총토큰 대비 유용성이 높아야 한다는 전제](FLYWHEEL.md)는 실험으로 검증할 가설이다.
도구 수나 그래프 크기의 증가만으로 그 전제가 성립하지 않는다.

| 삼단의 자리 | 원문으로 확인한 내용 | 아직 확정하지 않은 내용 |
|---|---|---|
| 디멘션 워커 | 첫 자리. 현재 내부망에 대한 사용자 지정 | 전체 캐릭터 정체성·권한을 네트워크로 환원하지 않음 |
| METAHUMO | 가운데 자리. DellTower 10G 컴퓨터가 메타휴모화됐다는 사용자 선언 | 별칭만으로 서로 다른 호스트를 같은 하드웨어로 병합하지 않음 |
| 오퍼레이터 | 셋째 자리 | 사람·단말·프로그램 중 무엇을 가리키는지, 세부 역할·권한은 미확인 |

근거는 [삼단 순서](../records/2026-10-16/dimension-walker-metahumo-operator/user-verbatim.txt)와
[네트워크 지정](../records/2026-10-17/network-metahumo-canon/user-verbatim.txt)이다.
세 자리의 순서를 제어 방향이나 권한 위임으로 바꾸지 않는다. 오퍼레이터 정의는 확인되면
새 사용자 근거로 반영한다.

## 기존 연구들이 agent cloud에서 만나는 지점

아래는 이미 존재하는 연구·설계를 상위 정의에 연결한 AI 설명이다. 기존 연구의 소유·판본을
유지하며, 관계가 있다는 사실을 운영 통합 완료나 성능 입증으로 바꾸지 않는다.

| 기존 연구·구현 | agent cloud에서 이어지는 문제 |
|---|---|
| [HSWM·CHU·CHU_OS 구분](HSWM_GRAPH_CHU_OS_BOUNDARY.md) | 의미·관계·프로그램·경험의 지속 상태와 컴퓨터상의 저장·실행을 어떻게 결합하는가 |
| [HOH 대화 플라이휠](HOH_CHAT_FLYWHEEL_PLAN.md) | 사람의 요청·결과·평가와 장기적인 기기 참여를 어떻게 지속 활동으로 연결하는가 |
| [K01–K12 연구 계획](POST_CLIENT_SERVER_KNOWLEDGE_PLAN.md), [기존 지식 그래프](../graph/post-client-server-knowledge.json) | 작업 의미, 안정된 ID·판본, 동시성, 복구, 권한, 관측과 정산 계약을 어떻게 보존하는가 |
| [하드웨어·소프트웨어 결합](HARDWARE_SOFTWARE_FIT_PLAN.md), [리밸런서 연구 그래프](../graph/rebalance-knowledge.json) | 계속 생기는 프로그램·데이터·작업을 실제 CPU·메모리·GPU·네트워크 조건에 어떻게 배치하는가 |
| [지속적 도구 편입](../scripts/continuous_tools.mjs) | 작업에서 생긴 프로그램을 다음 요청이 발견·사용하고 결과 평가를 반영하게 하는가 |
| [자원 기여·공동 지능](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md), [플라이휠](FLYWHEEL.md) | 이용의 유용성과 자유·경제·합의에 따른 기여·보상이 다음 활동을 지지하는가 |

이 연결에서 기존 연구는 agent가 사용할 지식·도구·평가 기준으로 이어지고, 실행 경험은
후속 연구와 다음 요청의 입력으로 돌아간다. 별도 제품들의 목록으로만 취급하지 않는다.
이번 변경은 사용자의 프로젝트 정의와 연결 방향을 기존 그래프·설명에 반영한 것이며
새로운 연구 성과나 모든 연구 저장소의 실서비스 연결을 발행한 것은 아니다.

## 그래프가 답하는 질문

입력은 [continuous-tool-growth.json](../graph/continuous-tool-growth.json) 한 곳에 있다.
9개 원문, 15개 사용자 발췌, 22개 개념, 4개 AI 해석과 10개 다자 관계, 총 60개 원자로 구성된다.
각 관계는 식별자, 의미, 방향, 참여 역할, 대상 종류, 역할별 정확히 한 참여자라는 기수와
순서를 선언한다. HSWM 원자 스키마는 이 선언에서 만들어진다.

| 질의 | 확인하는 답 |
|---|---|
| `core-difference` | 미리 만든 API 기능 호출과 지속적인 도구 증가에 관한 실제 정정 발언·출처 |
| `agent-cloud` | agent 시대의 cloud라는 상위 정의, HSWM·HOH·기존 연구 연결 방향의 실제 발언·출처 |
| `growth-cycle` | 요청·생성·편입·발견·실행·피드백 및 HSWM 문맥·발언 근거의 역할과 순서 |
| `reuse` | 새 도구, 능력 집합, 후속 요청, AI 해석, 사용자 근거의 구분 |
| `source-authority` | 사용자 주장과 AI 해석, 지능 증가 목표와 미검증 조건의 구분 |
| `hardware-economy` | 물리 배치·자원 보상·초기 결제 접점을 구별한 관계 |
| `hoh-omc` | HOH 요청·HSWM 문맥·입운구 실현·결과·다음 요청의 관계와 원문 근거 |
| `flywheel` | 유용성·기여·자원·능력·경험·재이용과 검증할 전제 |
| `triad` | 디멘션 워커·METAHUMO·오퍼레이터의 순서, 삼단 원문과 네트워크 지정 |
| `philosophy-realization` | 철학의 AI 해석, 입운구의 실현, 능력·참여와 사용자 근거 |

메모리와 물리 배치는 증가하는 도구를 실제로 사용할 수 있게 하는 조건으로 연결한다.
보상과 MHC는 원문의 경제·제품 방향으로 연결한다. 블록체인의 필요성이나 참여 증가의 지능
효과를 이 구조 검사로 입증하지 않는다. 실행·비교 평가는 별도 관측이 필요하다.

## HSWM과 표준 그래프 구현

[얇은 내용 어댑터](../scripts/continuous_tool_graph.mjs)는 기존 HSWM 체크아웃의 빌드된
`canonical-atom-v2` 스키마·상태 전이·저널·RDF projection을 직접 사용한다.
원자 스키마 검증, 역할별 대상 종류·기수 검사, 저널 재생, projection 재검증을 수행한다.
기본 의존 경로는 형제 `HSWM` 체크아웃이며
`--hswm-checkout PATH`로 선택할 수 있다. 의존 패키지는 HSWM의 기존 lockfile과 설치본을 쓴다.

논리 UID는 `omc:continuous:*`로 고정한다. 외부 OMC 저장소 UID `github:repo:1403344489`와
HSWM 개념 UID `sym:Concept:hswm`은 별도 참조 필드로 보존하며 정체성을 병합하지 않는다.
각 입력 판본은 전체 모델의 SHA-256으로 구별되는 독립적인 import lineage를 갖는다.
동일 입력은 동일 원자 키와 RDF를 만들고, 변경된 입력은 이전 immutable key를 재사용하지 않는다.
이는 지속 실행 상태의 학습 revision을 수행했다는 뜻이 아니다.

HSWM 기본 RDF view는 원문 payload를 생략하므로, 검증한 payload를 읽기용 named graph에
추가한다. native 원자의 content digest와 일치하는 경우에만 제목·원문·권위·상태를 투영한다.
원본 native named graph와 `referenceType / role / ordinal / targetAtom`을 그대로 보존한다.
관계 참여 순서는 선언된 역할 순서이며 실제 실행 시각이나 인과 입증이 아니다.
주출처는 native `provenance.sourceRef`, 추가 출처는 typed reference에 담는다.
전체 출처는 PROV-O view에도 유지한다. import lineage에는 전체 SHA-256의 base64url 표현을
사용해 같은 정보를 반복하는 RDF의 크기를 줄인다. native 1 MiB artifact 제한을 유지한다.

- RDF 1.1 N-Quads로 교환한다. `native.nq`와 payload를 결합한 `content-view.nq`를 구별한다.
- [SHACL shapes](../graph/continuous-tool-growth.shacl.ttl)는 내용·출처·권위·역할 참조를 검사한다.
- SPARQL 1.1 질의 10개의 실제 답을 예상 UID·역할·출처·문장과 비교한다. 개수만 비교하지 않는다.
- PROV-O의 `Entity`, `wasDerivedFrom`, `wasAttributedTo`로 출처와 귀속을 표현한다.
- native projection의 `writeBack: FORBIDDEN`을 유지한다. `ADMITTED`는 이 로컬 내용 스키마의
  수용 상태이며 사용자 비준이나 공유 canonical 저장소의 수용 상태를 뜻하지 않는다.

기준: [RDF 1.1](https://www.w3.org/TR/rdf11-concepts/),
[SHACL](https://www.w3.org/TR/shacl/), [SPARQL 1.1](https://www.w3.org/TR/sparql11-query/),
[PROV-O](https://www.w3.org/TR/prov-o/). 이번 검사는 선택한 그래프·shape·query에 대한 검사이며
표준 처리기 전체의 새 인증이나 HSWM 효능 검증이 아니다.

## 사용과 검증

저장소 루트에서 실행한다. 기존 HSWM의 빌드와 의존 패키지가 준비되어 있어야 한다.
설치·빌드가 필요하면 해당 저장소의 현재 `docs/agent-rules/CLI.md`와 연구 작업환경을 따른다.

```sh
node scripts/continuous_tool_graph.mjs check
node scripts/continuous_tool_graph.mjs query core-difference
node scripts/continuous_tool_graph.mjs query growth-cycle
node scripts/continuous_tool_graph.mjs query agent-cloud
node scripts/continuous_tool_graph.mjs query triad
node --test tests/test_continuous_tool_graph.mjs
```

검증 산출물은 커밋하지 않는다. 필요할 때 새 출력 디렉터리에 생성한다.

```sh
node scripts/continuous_tool_graph.mjs export --output-dir .local/continuous-tools-v1
```

export는 원자 스키마·상태·payload 입력과 저널 genesis/tail/envelope, native projection과
RDF view를 함께 만든다. 기존 디렉터리는 덮어쓰지 않는다. 테스트는 내보낸 파일을 읽어
native 저널을 재생하고 상태를 대조한다. 원문 변경, 발췌 변조, 역할·기수 오류, 미등록 owner,
중복 키, 출처 누락, 권위 혼동, 오래된 상태와 변조된 projection을 거절하는 반례를 포함한다.

## 실제로 증가하고 재사용되는 로컬 도구

[continuous_tools.mjs](../scripts/continuous_tools.mjs)는 새 SELECT 프로그램을 실행 중인
서버 코드 변경 없이 편입한다. 이번 대화에서 AI가 작성한 두 프로그램이
[삼단 이름 조회](../examples/continuous-tools/triad-roles.json)와
[HOH 원문 조회](../examples/continuous-tools/hoh-evidence.json)다. 질의, 목적, 정확한 태그,
출처 해시와 예상 답을 입력으로 받으며, 예상 답과 실제 조회가 일치해야 편입한다.
예상 답도 AI가 작성한 예제이므로 일반적인 정답성·효능의 독립 검증으로 계산하지 않는다.

프로그램 해석은 기존 SPARQL 엔진이 담당한다. native HSWM 스키마와 상태 전이·저널이
`tool → run → assessment`를 각각 원자로 저장한다. run의 `program` 역할은 정확히 하나의
tool 판본, assessment의 `outcome` 역할은 정확히 하나의 run 판본을 가리킨다.
`inspect`와 다음 명령의 재생기가 이 기록을 소비하므로 별도 보고서 사본은 만들지 않는다.
공유 HSWM 저장소가 아닌, 명시한 로컬 디렉터리의 파일 어댑터다.

```sh
node scripts/continuous_tools.mjs discover --store .local/continuous-tools
node scripts/continuous_tools.mjs admit --store .local/continuous-tools --input examples/continuous-tools/triad-roles.json
node scripts/continuous_tools.mjs admit --store .local/continuous-tools --input examples/continuous-tools/hoh-evidence.json
node scripts/continuous_tools.mjs discover --store .local/continuous-tools --tag triad
node scripts/continuous_tools.mjs run --store .local/continuous-tools --input examples/continuous-tools/request.json
node scripts/continuous_tools.mjs assess --store .local/continuous-tools --input examples/continuous-tools/assessment.json
node scripts/continuous_tools.mjs inspect --store .local/continuous-tools
node --test tests/test_continuous_tools.mjs
```

각 명령은 독립 프로세스다. 같은 도구·요청·평가를 재시도하면 기존 결과를 돌려주고,
같은 ID에 다른 내용을 넣으면 거절한다. 프로그램 변경은 새 도구 ID로 편입한다.
실행은 실제 소비한 그래프 모델·native state의 해시와 프로그램 판본, 결과 또는 실패를 남긴다.
평가는 `CALLER_REPORTED`로 보존한다. 한 번이라도 `REJECT` 평가가 생긴 도구는 이후 발견에서
`eligible: false`이며 새로운 실행을 거절한다. 과거 요청 ID의 결과 재조회는 허용한다.
이는 명시적인 가용성 규칙이며 Semantic Weight 학습이나 성능 최적화 알고리즘이 아니다.

### 직접 질의와 승인 도구 실행의 제한된 비교

2026-11-23에 `hoh-evidence`의 고정 SPARQL, 원문 digest와 기대 답을 A/B 모두에 사용했다.
A는 evaluator로 직접 질의했고, B는 깨끗한 임시 store에 같은 도구를 편입한 뒤 별도 CLI
프로세스가 도구 ID로 실행했다. 각 조건은 세 번 실행했고 답과 source/query digest가 모두 일치했다.
두 조건의 프로세스·저널 경로가 달라 이 수치는 순수 query time이 아닌 각 경로의 총 실행 시간이다.

| 측정 범위 | 중앙값 |
| --- | ---: |
| A. 직접 evaluator 질의 | 1,733.068 ms |
| B. 승인 도구 CLI 실행 | 2,514.444 ms |
| B−A | +781.376 ms |
| B의 최초 tool admission | 2,624.981 ms |

B에는 별도 Node 프로세스, local store 저널 재생과 immutable run 기록이 포함된다. 모델 호출과
네트워크 호출은 0회였고 토큰은 계량하지 않았다. 따라서 이 결과는 이 고정 그래프 질의에서
도구 카탈로그가 지연을 줄인다는 근거가 아니라, 재사용 경로의 정확한 비용 관측이다. HOH 작업
품질, 사용자 효과, 자동 도구 생성, 리밸런싱 결합과 D06의 네 조건 효능은 평가하지 않았다.

```sh
cd /home/lagyeongjun/CD/orbital_motion_cloud
node scripts/continuous_tool_reuse_experiment.mjs compare \
  --candidate "$PWD/examples/continuous-tools/hoh-evidence.json" \
  --request "$PWD/examples/continuous-tools/hoh-evidence-request.json" \
  --repetitions 3
node --test tests/test_continuous_tool_reuse_experiment.mjs
```

파일 기록은 writer lock, 임시 파일의 fsync·rename과 native 저널 재생을 사용한다.
비정상 종료 후 lock이 남으면 자동 삭제하지 않는다. 해당 디렉터리를 쓰는 프로세스가 끝났는지
확인한 뒤 `.lock`만 제거하고 `inspect`로 재생한다. `.pending-*`는 미완료 기록이며 재생에서 제외한다.
로컬 저장소는 최대 256건, 건당 128 KiB다. 질의는 별도 프로세스에서 12초·256 MiB V8 heap,
256행·64 KiB 결과로 제한한다. 네트워크 조회·업데이트·임의 코드 실행은 허용하지 않는다.

## 확인한 결과와 남은 연결

### D06 제공자·평가자 callback 계약

`tool-evaluation evaluate`에 `--catalog-root .local/launch/catalogs`를 주면, 물리 경로를 확인할 때 각 run의 원본 카탈로그와 선택된 프로필을 다시 읽는다. `registeredPhysicalHostUid`는 카탈로그에 등록된 부모이고, `physicalHostUid`는 실행 영수증과 그 시점의 관측까지 일치했을 때 표시된다. 같은 물리 호스트의 CT와 VM은 한 부모로 집계한다. 도구 재사용 근거에는 실제 실행 전에 도구가 등록된 저널 파일과 해당 실행 파일이 함께 표시된다.

과제 소유자는 결과를 보기 전에 `tool-evaluation holdout-commit --fixture PRIVATE_TASK --salt PRIVATE_SALT`로 공개용 commitment를 만들고 그 값을 계획의 `workload.hiddenEvaluationCommitment`에 넣는다. salt에는 소유자가 보관하는 예측 불가능한 16바이트 이상의 값을 쓴다. 공개 파일에는 salt 없이 계산한 과제 해시나 답안을 포함하지 않는다. 평가는 소유자 환경에서 `holdout-reveal`로 같은 계획·원문·salt를 재검증하거나, 실제 모델·평가자 영수증을 `evaluate`로 읽을 때 세 입력을 함께 주어 `holdoutCommitmentVerified`를 확인한다. 원문 검증과 실제 모델 효과 판정은 따로 조회한다.

executeTrial(plan, { execution, sequence }, { invokeModel, evaluateHidden })는 준비한 D06 v2 계획의 한 회차를 제공자와 평가자에게 전달한다. 제공자는 고정된 모델·과제·배치·도구 목록·토큰 상한을 받고, 실제 출력 바이트와 자기 원시 모델 사용 영수증을 돌려준다. 평가자는 그 출력 바이트와 모델 영수증을 읽어 자기 원시 평가 영수증을 돌려준다. 어댑터는 두 영수증의 원시 JSON 바이트, run ID, 계획 해시, 회차, 모델·과제·도구 목록, 실행 owner 영수증, 토큰 수와 출력 해시를 대조해 materialize()가 소비할 trial을 만든다.

두 callback이 다르다는 사실은 별도 호출 경계만 뜻한다. 독립 기관의 평가나 모델 실행 실측은 owner가 발행한 native run·모델 사용·hidden evaluator 영수증을 materialize()가 다시 확인할 때만 성립한다. 현재 OMC에는 그 D06 원시 영수증을 발행하는 등록 제공자가 없어 실제 네 조건 효과는 INCOMPLETE다.

평가 metric이 HIDDEN_EVALUATOR_VERDICT이면 조건별 성공 표본의 PASS와 FAIL 수를 보존한다. HIDDEN_EVALUATOR_SCORE이면 evaluator가 발행한 유한 숫자를 조건별 scoreCount, scoreSum, scoreMean으로만 요약한다. 점수의 단위·범위·합격 문턱은 이 계약이 정하지 않으며, UNKNOWN과 실패 실행은 수치 요약에 넣지 않는다. holdout reveal은 소유자가 private fixture·salt를 제공할 수 있을 때 commitment를 추가 검증하는 경로다. materialized cohort의 모델·평가 영수증 자체는 reveal 없이도 준비 상태를 판정할 수 있다.

paired v3 계획은 prepare 단계에서 각 round에 공통인 서로 다른 seed를 고정한다. 네 조건 A, B, C, D는 같은 round의 seed를 각각 한 번 사용한다. worker input과 model usage receipt는 plan hash, sequence, run ID, seed를 함께 기록한다. materialize는 원시 영수증을 다시 읽고, 네 셀이 모두 성공하고 평가값이 알려진 seed에만 B−A, C−A, D−A, (D−C)−(B−A)를 descriptive paired contrast로 출력한다. VERDICT는 PASS=1, FAIL=0의 indicator 차이고 SCORE는 evaluator가 발행한 원 점수 차이다. 누락·실패·UNKNOWN·수치 연산 overflow는 제외 이유와 개수로 보고한다. finite score들의 집계가 overflow하면 summary status를 NONFINITE_SUM으로 두고 sum과 mean을 null로 남겨 미관측과 구분한다. 이 출력은 효과의 승인, 인과 채택, 임계값 판정을 수행하지 않는다.

60개 원자의 native 수용·저널 재생·RDF·SHACL·10개 정확한 답을 확인한다.
도구 카탈로그가 0 → 1 → 2로 증가하고, 다른 프로세스에서 재발견·실행·평가되는 경로를 검증한다.
부정 평가 이후 다음 실행의 거절, 실패 보존, 중복 요청, 출처·payload 변조, 원격 질의,
과다 결과, 동시 writer와 저널 누락을 포함한 반례도 검사한다.
2026-10-17에는 위 명령을 `.local/continuous-tools`에서 실행해 도구 수 0 → 1 → 2,
삼단 이름 조회 성공과 native state revision 4의 재생을 확인했다. 저장된 긍정 평가는
AI가 원문과 대조한 예제 평가이며 사용자 피드백이나 독립 효능 평가가 아니다.
내용 그래프 11개와 도구 순환 5개, 총 16개 테스트 및 모듈 `cli.py check`가 통과했다.

HOH 소스의 현재 대화 경로는 `Planner.ts → Chat.ts → ChatTurns.ts`의 기존 선언 도구와
영속 대화를 사용한다. 이번 로컬 카탈로그를 그 실서비스에 연결하거나 배포하지 않았다.
입력의 `HOH_CHAT_EXPORT` 값은 호출자가 붙인 출처 표시이며, HOH 인증이나 실제 대화 수집의
증거가 아니다. 기존 추천용 HSWM 접근 허가도 새 도구 생성·채팅 실행의 허가로 재사용하지 않는다.

따라서 이번 완료 범위는 **철학·관계·플라이휠·삼단 원문의 통합 그래프와 지속 편입·실행·평가·
다음 선택의 로컬 질의 도구 순환**이다. 자율적인 일반 코드 생성, HOH 운영 연결, 기기 자원·코인
경제 및 같은 모델·토큰 대비 효능은 미완료다. 다음 운영 연결에서는 HOH가 수락한 요청 판본과
인증된 사용자 범위를 이 경로에 결속하고, 별도 대조 과제로 유용성을 판정해야 한다.

## 요청 비용을 제한하는 HSWM 연결 — 2026-10-20

`scripts/request_hoh.mjs`는 기존 HOH의 session·turn 저장소와 HSWM의
`adaptive-runtime`을 연결하는 실험용 어댑터다. `cli.py request`로 호출한다.
HOH의 작은 기본 예제 카탈로그를 별도 비공개 디렉터리에서 사용하며 운영 HOH에 배포하지 않는다.
등록한 정확한 그래프 질의만 실행한다. 자연어에서 일반 도구를 선택하거나 코드를 생성하는
모델 호출은 이 어댑터에 없다. 사용자 원문·정체성·역할을 새로 확정하지 않는다.

실행할 도구는 기존 HSWM canonical 도구 저널을 재생해 읽는다. 설정 파일의 allowlist와
원자 내용이 다르거나 저널의 payload가 변조됐으면 실행을 거절한다. 카탈로그만 읽는
경로는 `loadCanonical`을 사용해 SPARQL·SHACL 엔진의 불필요한 로딩을 피한다.
별도 도구 ID로 새 질의를 admit하면 다음 요청이 그 원자를 읽고 실행한다.

| 지속 상태 | 실제 결속 |
|---|---|
| canonical 도구 원자 | schema·lineage·UID·revision, 책임 owner, content digest |
| HOH 수락 turn | 인증 principal, request fingerprint, 관측된 content·state 판본 |
| native adaptive episode | 위 도구 원자·HOH turn, 입력/구현 pin, 문맥, 실행 예산 |
| trajectory | 선택 당시 relation revision·digest, 실제 leaf 실행 결과·비용 |
| outcome | 해당 episode·trajectory·선택 relation과 정확한 출력 digest |
| 갱신된 relation | 변경된 모델 값·revision 및 `last_outcome` 참조 |
| 다음 요청 | 별도 프로세스에서 저장된 relation revision·digest를 읽고 선택 |

`request inspect`는 이 기존 native 기록을 읽어 도구·요청·선택·outcome·갱신 모델의
결속을 다시 검사한다. 별도 학습 영수증 저장소를 만들지 않는다. canonical 도구 카탈로그와
native adaptive 학습 저장소의 계약은 각각 유지하며, adaptive 원자를 canonical Semantic
Weight 원자로 이름만 바꾸지 않는다.

| 작업 | 실행 조건 |
|---|---|
| 로컬 허가·session·출처 바이트 확인 | 매 요청 및 결과 반환 전 |
| 전체 질의·SHACL 검증 | 새 도구 편입, 캐시 없음·만료·유효한 입력 판본 변경 |
| 결과 재사용 | 같은 사용자·도구·입력·구현 판본, 5분 이내 |
| HSWM 선택·결과 피드백 | 새 요청의 실제 질의 결과가 선언된 답과 일치할 때 |
| 리밸런싱 계획 계산 | 최초 확인, 변경 후 60초 쿨다운 경과, 5분 재확인 |
| 중복 요청 | HOH가 저장한 응답 재조회; 추가 실행·피드백 없음 |

변경 없는 리밸런싱 입력은 Python 프로세스를 띄우지 않는다. 캐시가 출처·권한 검사를
생략하지는 않는다. 직접 제어 경로의 `request_rebalance.py --pressure`는 새 압박 신호를
쿨다운보다 먼저 처리하며, 이 채팅 어댑터가 압박을 자동 관측하는 것은 아니다.
계획 결과는 실행 허가가 아니다. 실제 배치 변경은 기존 owner runtime에서 최신 자원 관측,
admission, fencing 및 검증을 다시 거쳐야 한다. 이 연결은 물리적 이동을 자동 수행하지 않는다.
배치 계산 또는 생략 결과는 HSWM leaf의 실제 출력에 포함되므로 episode에서 다시 읽을 수
있고 그 실행 비용도 관측된다. 질의 답 일치 피드백은 배치 최적화 성공 판정으로 사용하지 않는다.

HSWM은 질의와 결과 재사용 중 경로를 선택하고, 측정 비용과 정확한 답 일치 피드백을
로컬 adaptive 관계 판본에 남기도록 연결했다. 구현 판본이 바뀌면 학습 저장소를 분리한다.
이 피드백은 사용자 만족 평가·독립 인과 기여·canonical Semantic Weight 학습이 아니다.
불확실한 실행 결과는 성공 피드백으로 바꾸지 않는다. store는 도구·구현별 256개 episode와
16 MiB 기존 SQLite 파일 크기로 제한하며, 도구 저널은 기존 256개 레코드 한도를 따른다.
용량 한도에 도달하면 거절한다. 자동 압축·세션 갱신·무기한 운영은 구현하지 않았다.

검증 상태: 경량 검사 7개, 기존 canonical 질의·내용 검사 16개와 실제 통합 검사 1개 통과.
통합 검사는 별도 프로세스에서 저장된 relation revision 2를 선택하고, 피드백 후 revision 3의
모델 값과 `last_outcome`이 변했음을 읽어 확인했다. 같은 피드백을 다시 전달해도 모델·event가
추가 갱신되지 않았다. 미편입 도구, 설정/저널 변조, 만료·취소된 접근, 중복 ID의 입력 변경과
HOH 콘텐츠 쓰기 명령은 거절했다. 새 도구를 등록해 두 번째 능력을 실행하는 경로도 통과했다.

최종 코드의 유한 표본에서 독립 프로세스의 첫 요청은 3.91초, 캐시 재사용 요청은 1.92–1.95초
(프로세스 시작 포함)였다. 같은 프로세스의 후속 요청은 190ms였다. native leaf 실행만 보면
최초 2.042초, 재사용 81–84ms였다. 프로세스/HOH 로딩·전체 요청 비용과 leaf 비용을
합산하거나 같은 측정으로 취급하지 않는다. 2개 도구와 6개 실행의 adaptive 상태는 약
419 kB였다. 모델 호출은 0회이며, 이 측정은 일반화·학습 효능·최적성의 증거가 아니다.

실제 등록된 배치 입력을 사용한 최초 계획은 `Stale/future host observation`으로 BLOCKED였고,
후속 요청 두 번은 planner·Python subprocess 호출 0회였다. 오래된 관측을 갱신한 척하지
않았으며 이동은 수행하지 않았다. 성공한 것은 정본 도구에 결속된 로컬 실행·관측·adaptive
학습·다음 사용이다. 운영 HOH 배포, 자동 자원 이동, canonical 의미 관계 학습은 별도 미완료다.
2026-10-19의 실행 슬롯 차단 기록과 2026-10-20 검사 중 측정 소요시간까지 동일성 비교에
포함해 생긴 테스트 오류는 과거 실패로 구별한다. 후자는 저장 상태만 비교하도록 수정했다.

전체 저장소 감사는 현재 13개 그래프 중 11개와 원문 20개·안내 19개의 해시 검사를 통과한다.
별도 P2P 연구/측정 그래프 두 개는 기존에 고정한 `native/p2p-transfer/src/main.rs`
(13,533 → 현재 13,842 bytes)와 `scripts/p2p_hswm_llm_worker.py`(3,759 → 현재 4,047 bytes)의
출처 불일치로 실패한다. 이 작업에서 그 두 실행 파일이나 과거 측정의 해시를 바꾸지 않았다.
공용 `continuous_tool_graph.mjs`는 기존 연구가 고정한 원래 바이트를 유지하며 경량 import는
새 요청 어댑터 안에 둔다. 기존 3원자 canonical read set도 원래 state digest 그대로 검증됐다.

`.local/request-host`에는 두 도구와 실제 요청의 native 지속 상태를 남겼다. `next-request.json`은
별도 프로세스에서 재사용을 확인한 요청이며 아래 inspect로 읽는다. 로컬 허가와 HOH session은
생성 후 1시간에 만료된다. 만료는 자동 연장하지 않는다. 새 구현 판본은 별도 adaptive
저장소를 사용하고 이전 판본의 기록을 보존한다.

```sh
python3 cli.py request inspect --directory .local/request-host --input .local/request-host/next-request.json
```

```sh
# 경량 회귀 검사: 기존 runtime의 순수 스키마 검증을 포함한다.
python3 -m unittest tests.test_request_rebalance
node --test tests/test_request_runtime.mjs

# 실행 슬롯이 비었을 때 명시적으로 수행하는 실제 통합 검사.
# scratch는 관리자가 정한 위치를 사용하고 SQLite는 제공된 memory scratch에서 검사한다.
proxmox-scratch run omc-request-integration --max-bytes 67108864 --memory-bytes 67108864 --timeout 180 -- bash -c 'export TMPDIR="$STORAGE_MEMORY_TMPDIR"; export TSX_DISABLE_CACHE=1 OMC_REQUEST_INTEGRATION=1; node --test tests/test_request_integration.mjs'

# 별도 로컬 host 생성과 질의 도구 증가. 아래 submit 입력에는
# requestId, toolId, message 세 필드만 넣는다.
python3 cli.py request init --directory .local/request-host --input examples/continuous-tools/triad-roles.json
python3 cli.py request admit --directory .local/request-host --input examples/continuous-tools/hoh-evidence.json
python3 cli.py request submit --directory .local/request-host --input examples/continuous-tools/hoh-request.json
python3 cli.py request inspect --directory .local/request-host --input examples/continuous-tools/hoh-request.json
# batch 입력은 같은 세 필드의 요청 객체 배열이며 1..8개를 순서대로 실행한다.
# 매 요청마다 인증·출처·canonical 카탈로그를 다시 확인한다.
python3 cli.py request batch --directory .local/request-host --input /absolute/selected-requests.json
python3 cli.py request revoke --directory .local/request-host
```

배치 계산까지 연결하려면 `registry`, `state`, `observations`의 등록된 로컬 JSON 절대 경로를
담은 설정 파일을 init의 `--rebalance-config`로 지정한다. 통합 검사에서는 그 파일을
`OMC_REQUEST_REBALANCE_CONFIG` 환경 변수로 전달하면 최초 계산과 후속 요청의 계산 생략도
확인한다. 오래된 관측의 시각을 바꾸거나 canonical store를 재생성해서 검사를 통과시키지 않는다.
통합 검사가 성공한 경우에만 `OMC_REQUEST_EVIDENCE`로 지정한 파일에 실제 측정치를 쓴다.
