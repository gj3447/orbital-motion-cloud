# 입운구 연구 그래프와 오픈소스 검증

2026-10-17 · SECONDARY_AI

입운구의 핵심 질문은 **사용 중 축적되는 도구와 자원 리밸런싱이 서로를 개선하고,
그 결과가 HSWM과 HOH를 통해 다음 요청에 도움이 되는가**다. 기존
[agent cloud 연구](AGENT_CLOUD_RESEARCH.md)에 오픈소스 구현, 실험 대조군,
반증 조건과 실제 관측을 연결했다. 각 구현은 이 질문의 일부를 시험할 재료다.

## 검증에 사용할 구현

| 구현과 고정 판본 | 확인한 메커니즘 | 실행 조건과 검증 범위 |
|---|---|---|
| [Voyager 55e45a8](https://github.com/MineDojo/Voyager/tree/55e45a880755d0c8c66ca7fb5fe7962ac8974f89) | 성공 프로그램의 저장·검색·재사용, skill 코드 판본 | MIT. Minecraft/Fabric, Java, Node, Python, 모델·임베딩 API가 필요하다. 도구 성장의 비교체이며 전체 실행은 NOT_RUN. |
| [Pollux AdaptDL c793c70](https://github.com/petuum/adaptdl/tree/c793c7089bd307462686339d29707925c461f9a9) | 할당 자원에 맞춘 batch·accumulation 최적화와 CPU cluster simulator | 사용한 goodput.py는 Apache-2.0 헤더가 있다. 이 commit의 저장소 전체 공통 LICENSE는 확인하지 못했다. 전체 artifact는 Python 3.8 및 오래된 NumPy/PyMOO 환경을 요구한다. |
| [Gavel c4fa400](https://github.com/stanford-futuredata/gavel/tree/c4fa40097339e9608ab71fd64c8bdea96a5e4a4c) | 작업·GPU 유형별 처리량을 고려한 공정 배분 | MIT. CPU simulator와 CVXPY solver로 시작할 수 있다. 실제 이기종 배치 효과에는 장비별 성능 profile이 필요하다. 전체 실행 NOT_RUN. |
| [MCP Python SDK v1.26.0](https://github.com/modelcontextprotocol/python-sdk/tree/3d9d34552a9ab8988acf8d06e4a705bd799fc32b) | 실행 중 도구 목록 변경 알림·재발견·호출 | MIT. Python >=3.10, 메모리 스트림으로 key·GPU·상주 서비스 없이 검사 가능하다. 도구 자체는 시험 코드가 등록한다. |
| [Petals 22afba6](https://github.com/bigscience-workshop/petals/tree/22afba627a7eb4fcfe9418c49472c6a51334b8ac) | 약한 블록 구간에 자원 배치, 노드 변화와 balance quality에 따른 재배치 | MIT. PyTorch·모델 weight·참여 장비가 필요하다. 모델별 메모리와 전송량을 산정한 통제 swarm에서 시험한다. 전체 실행 NOT_RUN. |

구체적인 코드 근거는 Voyager의 `voyager/agents/skill.py`, AdaptDL의
`adaptdl/adaptdl/goodput.py`와 `simulator/README.md`, Gavel의
`scheduler/policies/max_min_fairness.py`, MCP의 `src/mcp/shared/memory.py`,
Petals의 `src/petals/server/block_selection.py`다. 원문 URL·commit·SHA-256과
관련 라이선스·의존성 파일은 [그래프](../graph/opensource-validation.json)에 고정했다.
캐시 재취득 시 같은 바이트만 수용한다.

## 전체 소스 가져오기

`scripts/opensource_checkouts.py`는 위 그래프의 다섯 repository/commit을 직접 읽어
각 판본의 전체 작업 트리를 가져온다. 소스·테스트·예제·라이선스와 Git이 선언한
submodule을 포함하고, Git 이력은 해당 commit의 shallow checkout으로 보관한다.
모델 weight, 외부 데이터셋, 런타임 의존성 설치와 프로그램 실행은 별도 단계다.

```sh
proxmox-scratch run omc-upstream-checkouts --timeout 1200 --max-bytes 2147483648 -- \
  bash -c 'python3 scripts/opensource_checkouts.py fetch --root "$STORAGE_ARTIFACT_DIR/checkouts" --link'

python3 scripts/opensource_checkouts.py check
```

대용량 소스는 managed bulk artifact 경로에 보존하고, 다섯 저장소가 모두 검증된 뒤
`.local/opensource-validation/checkouts/`에 연결한다. `voyager`, `adaptdl`, `gavel`,
`mcp`, `petals` 하위 경로로 접근한다. 각 출력의 `sourceUid`가 기존 연구 그래프의
SOURCE 원자에 대응하며 새 revision lock을 중복 작성하지 않는다.

검사는 HEAD·origin·전체 Git object·작업 트리 변경·submodule 판본과 연구 원문 23개의
SHA-256을 대조한다. 누락된 Git LFS content는 실패로 표시한다. 기존 checkout에
수정이 있으면 덮어쓰지 않고 거절한다. 깨끗한 fixture 수용과 변경 파일 거절·보존을 확인했다.
managed NFS의 UID 매핑 때문에 필요한 Git `safe.directory`는 명령마다 선택한 checkout
경로 하나에만 지정한다. 전역 설정은 변경하지 않으며, 다른 경로의 소유권 거절이 유지되는지 검사했다.

2026-10-18 05:11 UTC에 기존 storage guard를 통과한 bulk 작업으로 **전체 수집 PASS**를
확인했다. 다섯 저장소의 추적 파일 총 2,048개와 연구 원문 23개의 pin을 검증하고
위 로컬 경로를 연결했다. 모두 submodule이 없는 고정 판본이다. 실행 환경 설치와
모델·데이터셋 수집 또는 효과 실험 완료를 뜻하지 않는다. 호스트 SSD의 높은 점유율은
남아 있으며 저장소 진단·TRIM 결과와 다음 조치는 [소유 운영 상태](../../ORCA_SETTING/STATUS.md)에 있다.

## 효과를 구분하는 실험

| 조건 | 도구 | 자원 배치 | 비교 목적 |
|---|---|---|---|
| A | 고정 | 고정 | 기준선 |
| B | 생성·검증·축적·재사용 | 고정 | 성장 효과 B−A |
| C | 고정 | 최적화 리밸런싱 | 리밸런싱 효과 C−A |
| D | 생성·검증·축적·재사용 | 최적화 리밸런싱 | 전체 효과 D−A, 결합 효과 (D−C)−(B−A) |

모델·입력 trace·숨긴 평가 과제·장비·총예산을 맞추고 seed를 짝지어 실행한다.
각 조건의 도구와 기억 snapshot을 격리해 다른 조건에서 배운 정답이 새지 않게 한다.
품질과 SLO를 만족한 성공 작업 수, 지연, 퇴행, 선택·검색 비용을 관측한다.
생성·검증·실패 호출의 토큰과 이동·재시작·warmup·컴파일·탐색 비용도 포함한다.
구축 비용은 cold 비용과 실제 재사용 횟수에 따른 상각을 함께 보고한다.

효용 U를 하나로 비교하려면 단위 변환과 가중치를 사전에 정한다. 근거가 없으면
성공률·지연·비용의 Pareto 비교를 유지한다. pilot 분산으로 표본 수와 실용 개선폭을
정하고, 짝지은 표본의 bootstrap 신뢰구간을 보고한다. 결합 효과의 구간이 0을
포함하면 상승적 결합을 주장할 수 없다. D의 절대 개선과 상승적 결합은 다른 주장이다.

HSWM의 추가 기여는 동일 원문·도구·모델·예산의 flat retrieval 대조군을 추가해
검사한다. HSWM 판본과 실제 read-set, HOH 요청, 사용한 도구 digest, 실행,
독립 평가, 다음 요청의 선택을 이어야 한다. 과제 정답을 미리 기억에 넣거나
추가 토큰으로 얻은 차이를 조직 효과로 계산하지 않는다.

## 리밸런싱과 참여의 단계별 검증

Pollux의 가장 작은 공식 재현 경로는 고정 commit의 `simulator/`에서 다음 명령을
같은 trace에 적용하는 것이다. 별도 Python 3.8 환경과 해당 requirements를 먼저
맞춘다. 저자 안내상 한 workload도 최대 약 30분 걸릴 수 있어 이번 짧은 검사와 구분한다.

```sh
python3 simulator.py --policy pollux workloads/workload-6.csv
python3 simulator.py --policy optimus workloads/workload-6.csv
python3 simulator.py --policy tiresias workloads/workload-6.csv
```

[공식 simulator 안내](https://github.com/petuum/adaptdl/blob/c793c7089bd307462686339d29707925c461f9a9/simulator/README.md)의
JCT 수치는 저자 보고값이다. 실제 재현값을 얻은 뒤 오차와 seed 영향을 비교해야 한다.
학습용 goodput을 OMC의 모든 과제 효용으로 사용하지 않는다. 다음 단계에서는 OMC의
관측된 workload로 keep/배치만/실행 변형과 배치를 비교하고 전환 비용 회수 여부를 잰다.

Gavel은 같은 throughput matrix에서 성능 비인지/인지 정책을 비교해 평균·p95 JCT와
최소 서비스·starvation을 함께 검사한다. Petals는 통제 swarm에서 join/leave와 링크
지연을 주입해 재배치 유무의 성공률·복구시간·전송 비용을 비교한다. 장비 부하와
성능 profile을 실측하지 않은 시뮬레이션은 실제 클라우드 성능 결과로 승격하지 않는다.

플라이휠은 검증된 실행·기여 이후의 재이용, 유효 자원시간, 참여 유지와 이탈·복구를
기간별로 봐야 한다. 노드 수·발행량·receipt 해시 일치만으로 자생적 성장이나 정산의
타당성이 검증되지는 않는다. 이 평가는 그래프에 NOT_RUN으로 남아 있다.

## HSWM 연구 그래프

48개 원자는 SOURCE 11, REQUIREMENT 4, FINDING 5, COMPONENT 8, EVALUATION 8,
OBSERVATION 3, RELATION 9개다. 외부 공식 파일 23개, 총 216,110바이트를 고정했다.

```mermaid
flowchart LR
  U[사용자 요구] --> R[역할이 있는 검증 관계]
  S[공식 소스와 commit] --> F[코드 분석과 적용 한계]
  F --> R
  I[오픈소스 구현] --> R
  R --> E[대조 실험과 반증 조건]
  O[실제 실행 관측과 환경] --> C[검사 범위 연결]
  I --> C
  E --> C
  H[기존 HSWM와 HOH와 플라이휠] --> E
```

원문 SOURCE, 사용자 REQUIREMENT, 출처 기반 FINDING, 적용 COMPONENT,
미실행 EVALUATION, 실행 OBSERVATION, 역할 관계를 분리한다. 관측값은 원본 JSON의
check ID·내용 digest·결과·범위와 일치해야 한다. 호출 성공을 전체 효과 성공으로
바꾸면 검사에 실패한다. Dimension Walker → METAHUMO → Operator 순서와 기존
식별자를 보존하며, Operator의 구체적인 역할은 UNKNOWN으로 유지한다.

기존 HSWM canonical atom v2의 schema/admission/journal/RDF를 사용한다.
RDF와 PROV-O, SHACL, 로컬 SPARQL로 관계를 확인하고 저장 번들을 별도 프로세스에서
재생한다. `writeBack: FORBIDDEN`인 로컬 연구 내용이며 공유 live HSWM 게시가 아니다.

## 실행 관측과 재현

2026-10-17 13:24 UTC의 [실행 원자료](../records/2026-10-17/opensource-validation/observation.json)는
Python 3.13.5, NumPy 2.2.6, SciPy 1.16.1, autograd 1.8.0, MCP 1.26.0 환경을 기록한다.

| 검사 | 실제 결과 | 판정 범위 |
|---|---|---|
| Pollux goodput | 합성 입력 4개 배치에서 제약 충족, 고정 atomic batch 16 기준 이상의 계산값 | accumulation=True의 원문 함수. 유한 격자 열거를 넘지 않는지 확인했으며 전역 최적성이나 GPU 실측 성능 검증은 아니다. |
| Pollux 호환성 | accumulation=False에서 제거된 `np.int` 때문에 AttributeError 재현 | 최신 NumPy 경로의 호환성 실패. 원문 artifact 권장 환경의 실패로 일반화하지 않는다. |
| MCP 동적 발견 | 목록 1→2, 변경 알림 수신, 새 `square(4)` 호출 결과 16, 미등록 도구·잘못된 인자 거절 | 서버 재시작 없는 메모리 스트림 검사. 미등록 도구는 시험 서버의 핸들러가 거절한다. 시험 함수는 미리 작성했으며 자율 LLM 도구 생성은 아니다. |

효과 평가 8개는 모두 NOT_RUN이다. 위 두 메커니즘 통과와 호환성 실패를 그래프에
별도 관측으로 연결했으며, 설치·대기 시간은 클라우드 성능 지표로 사용하지 않는다.

기존 연구 그래프의 회귀 검사를 포함한 테스트 10개가 통과했다. 출처 코드 변조,
관측 결과·범위 확대, 계획의 성공 승격, 잘못된 역할 대상과 저장 journal 변조를 거절한다.
일곱 SPARQL 질문의 답, SHACL, native admission과 별도 프로세스 재생을 검사했다.
실제 저장 번들 `.local/opensource-validation/native-v1/`의 native RDF는 462,423바이트이며
새 프로세스 재생을 통과했다. 기존 56원자 번들의 재생도 통과해 이전 판본을 보존했다.

```sh
python3 scripts/hydrate_agent_cloud_research.py --model graph/opensource-validation.json
node scripts/agent_cloud_research.mjs check --model graph/opensource-validation.json
node scripts/agent_cloud_research.mjs query verification-paths --model graph/opensource-validation.json
node scripts/agent_cloud_research.mjs query actual-observations --model graph/opensource-validation.json
node scripts/agent_cloud_research.mjs query unrun-evaluations --model graph/opensource-validation.json

proxmox-scratch run omc-oss --timeout 600 --max-bytes 1073741824 -- \
  bash scripts/run_opensource_probe.sh .local/opensource-validation/new-observation.json

proxmox-scratch run omc-research-check --max-bytes 67108864 -- \
  node --max-old-space-size=512 --test tests/test_agent_cloud_research.mjs tests/test_opensource_validation.mjs

node scripts/agent_cloud_research.mjs export --model graph/opensource-validation.json \
  --output-dir .local/opensource-validation/native-v1
node scripts/agent_cloud_research.mjs replay --output-dir .local/opensource-validation/native-v1
```

출력은 새 경로에만 쓴다. 후속 관측은 이전 관측과 그래프 판본을 보존한 채 별도로
검토·연결한다. 재현은 hash가 고정된 wheel 의존성을 임시 bulk 영역에 설치하며
관측 JSON에 환경을 남긴다. 전체 GPU/Minecraft 실험과 상주 서비스 설치를 시작하지 않는다.

기존 `infrastructure-orchestration` 연구 쌍을 재사용하며, 후속 소유 작업은
`omc-opensource-validation-20261017`이다. 상세 기존 분석과 발전 제안은 각각
[WHAT_IS](../../THE_GREAT_FLOW/data/research-organization/omc-opensource-validation-20261017/WHAT_IS.md)와
[HOW_TO](../../THE_GREAT_FLOW/data/research-organization/omc-opensource-validation-20261017/HOW_TO.md)에 둔다.

소유 원장은 2026-10-17 13:28:15 UTC **COMPLETE**를 기록했고, 전체 apply 명령은
13:29:31 UTC 종료 코드 0으로 끝났다. WHAT_IS 커밋은
`fb8d0c3814394681f44bdb70f4e14eea4c134349`, HOW_TO 커밋은
`f1688939f70a4cd456351535fada9cd236208a13`이다. 원본 바이트 검증과 소유 그래프·USL·
대시보드 갱신을 완료했다. 이 상태는 연구 정리 완료이며 미실행 효과 평가의 성공이 아니다.
