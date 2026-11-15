# A2A·LangGraph 운영 에이전트

`SECONDARY_AI` 구현 안내. 앱의 coordinator/observer/reviewer는 실행 역할이며,
사용자의 정체성·세계관·권한을 새로 정의하지 않는다. 사용자 원문, 공개 도구 출처,
관측 receipt, 모델의 해석을 분리한다.

## 구성과 CLI

선택한 조합은 A2A SDK 1.2.3, LangGraph 1.2.16, 기존 OMC CLI다.
정확한 전이 의존성과 SHA-256은 `deploy/agent-requirements.lock`에 고정한다.
공식 [A2A Python SDK](https://github.com/a2aproject/a2a-python)의 HTTP+JSON
Agent Card·SendMessage·GetTask·CancelTask와
[LangGraph checkpoint](https://docs.langchain.com/oss/python/langgraph/persistence)를 사용한다.
SDK 1.2의 protobuf API를 사용하므로 구형 Pydantic 예제를 그대로 섞지 않는다.

```mermaid
flowchart LR
    C[omc agents / LangGraph coordinator] -->|A2A request| O[observer]
    O -->|allowlisted CLI| T[OMC ops]
    T -->|현재 관측| O
    O -->|receipt / task ID| C
    C -->|관측 receipt / 질문| R[reviewer]
    R --> M[등록된 Qwen 모델 또는 규칙 검토]
    M --> R
    R -->|제안 receipt| C
    C --> S[atomic checkpoint / run]
    S --> G[HSWM atoms / journal / RDF / SHACL / USL]
```

```bash
omc agents catalog
omc agents inspect
omc agents run --run-id my-inspect-1 --question '현재 운영 상태를 점검해줘'
omc agents run --run-id my-review-1 --use-model --question '현재 관측으로 확인되는 문제와 다음 점검을 설명해줘'
omc agents run --run-id my-memory-1 --operation memory-status --use-model --question '관측된 메모리와 판단할 수 없는 항목을 구분해줘'
omc agents show my-review-1
omc agents task observer TASK_ID
omc agents cancel observer ACTIVE_TASK_ID
```

저장소에서는 `python3 cli.py agents`도 동일하다. `--config PATH`는 `agents`와
하위 명령 사이에 놓는다. `catalog`에는 기존 16개 도구의 경로·확보 상태도 나온다.
observer가 실행할 수 있는 명령은 `inspect`, `catalog`, `memory-status`,
`query-up` 네 가지다. 마지막 명령의 PromQL은 `up`으로 고정되어 있다.
모델이 임의 shell/CLI를 생성해 실행하는 기능은 없다. reviewer는 기본적으로
규칙 검토이며, `--use-model`일 때만 등록된 기존 serving endpoint를 호출한다.
모델에는 질문과 제한된 관측 항목을 전달하며 소스 파일·전체 catalog는 전달하지 않는다.

2026-10-22 등록 대상은 기존 loopback 터널 `127.0.0.1:18801`의
`qwen3-4b-real` / root `Qwen/Qwen3-4B`다. 호출마다 `/v1/models`의 ID와 root를
재확인한다. 이는 weight 파일의 hash나 학습 revision을 증명하지는 않는다.
`PROPOSAL_ONLY` 결과는 실행 승인이나 성능 개선 증거가 아니다.
모델 문장에는 `model_output_status=UNVERIFIED_PROPOSAL`과 코드가 지정한
`evidence_limits`를 붙인다. 이 문장이 health 판정이나 변경 권한으로 변환되지는 않는다.

## 재개·중복·취소

```bash
omc agents run --run-id resume-demo --question '현재 상태 점검' --pause-after-observe
omc agents run --run-id resume-demo --question '현재 상태 점검' --resume
```

두 번째 CLI 프로세스가 실제 LangGraph checkpoint를 읽고 review 단계부터
진행한다. 원래 질문·operation·model 옵션·config·구현 hash가 같아야 한다.
관측은 90초 이내만 검토하므로 오래 멈췄으면 새 run ID로 시작한다.
완료된 run의 `--resume`은 저장 결과를 반환한다. 같은 request ID와 같은 입력의
완료된 도구 실행은 캐시를 재사용하고, 다른 입력을 같은 ID로 보내면 거부한다.
중간 장애로 완료 여부가 남지 않은 읽기 호출은 재실행될 수 있다. exactly-once
실행이나 임의 변경 작업의 안전한 재시도를 주장하지 않는다.

취소는 실제 A2A task ID로 요청하며 진행 중인 작업에 적용한다. 완료된 작업은
취소 대상이 아니다. 취소된 request를 재사용하려면 새 run ID가 필요하다.
동일 run에는 하나의 coordinator만 허용하고, effect에도 별도 비차단 flock을 건다.
이 잠금은 한 gateway host의 실행 경계이며 분산 합의 구현이 아니다.

상태는 설치 artifact의 `state/`에 atomic rename과 fsync로 저장한다.
SQLite/NFS 조합을 사용하지 않는다. 파일당 1 MiB, admission 시 전체 64 MiB /
4,096파일, 최대 128 runs, run당 32 checkpoints를 제한한다. 이는 sampled
admission이며 파일시스템 hard quota가 아니다. 기록을 자동 삭제하지 않는다.
bulk 장애 시 로컬 SSD로 우회하지 않으며 복구 후 같은 입력으로 재개한다.

## HSWM 및 표준 그래프

`graph/agent-runtime-contract.json`은 SOURCE, TOOL, OBSERVATION, AGENT, RUN,
MESSAGE, INVOCATION, RESULT와 관계의 domain/range/cardinality를 정의한다.
도구 정체성과 확보 관측을 분리하고, 실행의 request/response를 실제 A2A message,
task, context ID에 연결한다. reviewer RESULT의 `BASED_ON`은 observer RESULT를
가리킨다. 모델 문장은 receipt의 내용이며 독립적으로 사실 검증된 명제가 아니다.

```bash
omc agents graph check
omc agents graph query acquisition
omc agents graph check --run my-review-1
omc agents graph query messages --run my-review-1
omc agents graph query invocations --run my-review-1
omc agents graph query provenance --run my-review-1
omc agents graph export --run my-review-1 --output-dir .local/agents/my-review-1-bundle
omc agents graph replay --output-dir .local/agents/my-review-1-bundle
```

새 디렉터리에만 export한다. 도구 inventory와 실행 bundle을 각각 보관하여
native RDF의 크기 제한을 지킨다. 현재 구현 bytes와 run pin이 일치해야 최초
export가 가능하다. 이후 replay는 bundle의 고정 source bytes를 사용한다.
기본 native 구현은 기존 `continuous_tool_graph.mjs`가 찾는 HSWM checkout이며
`--hswm-checkout PATH`로 명시할 수 있다.

실제 HSWM canonical admission → journal commit/replay → RDF projection 순서로
진행한다. 로컬 RDF view는 PROV-O의 Agent/Activity/Entity 및 provenance를
붙이고 `graph/agent-runtime.shacl.ttl`로 검사한다. SPARQL 질의 5종은 도구,
확보 상태, 메시지 송수신자, 실행 agent/tool, 검토 근거의 **정확한 행**을 비교한다.
원본 내용·schema·state·journal·envelope·RDF·SHACL·USL view를 hash manifest와
함께 저장한다. `property-graph/v2` USL view도 별도로 내보낸다.
이는 owner가 제한된 local operational evidence lineage다. live HSWM/KG에
게시하지 않으며 RDF writeBack은 `FORBIDDEN`이다.

## 설치·서비스·한계

```bash
proxmox-scratch run omc-agent-sdk --timeout 1200 --max-bytes 1073741824 -- python3 deploy/install_agent_tools.py
proxmox-scratch run omc-agent-stack --timeout 180 --max-bytes 134217728 -- python3 deploy/configure_agent_stack.py --model-url http://127.0.0.1:18801 --model-id qwen3-4b-real --start
systemctl --user status omc-agent-observer.service omc-agent-reviewer.service
systemctl --user restart omc-agent-observer.service omc-agent-reviewer.service
```

observer/reviewer는 각각 loopback 19210/19211, bearer token 인증이다.
token은 `.local/agents/gateway.token`(0600)에만 두고 명령 인자에 넣지 않는다.
Agent Card와 `/health`만 공개한다. 원격 agent, streaming, push notification,
task pagination은 현재 지원하지 않는다. LangSmith tracing은 비활성화한다.

서비스별 MemoryMax 384 MiB, swap 0, CPUQuota 50%, TasksMax 64를 적용한다.
기본 `bounded` 모드는 RuntimeMaxSec 3,600, Restart=no이며 로그인 자동 실행을 설정하지 않는다.
코드·config를 바꾸면 두 서비스를 재시작하고 새 run을 사용한다. 설치 스크립트의
`--start`는 이미 실행 중인 서비스를 재시작하지 않는다. 서비스는 한 시간 뒤
종료하므로 필요할 때 원인을 확인하고 다시 시작한다.

2026-10-26 내부망 복구에서 확인한 1시간 시한 종료를 막으려면
`configure_agent_stack.py --service-mode persistent --start`로 두 읽기 전용 서버를 운영한다.
이 모드는 종료 시한 없이 사용자 서비스 시작 시 켜고, 실패 때 10초 뒤 재시작하되
5분 안에 3회로 제한한다. 개별 A2A 요청·도구 timeout·checkpoint 용량·실행 권한은 그대로다.
옵션을 생략한 재구성은 저장한 모드를 유지하며, `--service-mode bounded`는 자동 시작을 해제한다.
이는 상주 HTTP 서버의 수명 설정이며 무한 coordinator 작업이나 자동 모델 실행 설정이 아니다.
systemd의 `active` 직후에는 Python import 중일 수 있다. 설치 스크립트는 실제
health를 최대 세 번, 30초 간격으로 확인한다. 직접 restart한 경우에도
`omc agents inspect`에서 두 agent가 `ok`인지 확인한 뒤 작업을 보낸다.

RAM/VRAM 재배치와 reclaim은 기존 [운영 CLI](AI_OPERATIONS.md)의 owner adapter와
정책 계약을 사용한다. 이 대화 runtime에는 메모리 변경·라우팅 변경 권한을
연결하지 않았다. 다른 장비의 RAM을 투명하게 합치거나 실행 중인 임의 프로세스와
KV cache를 자동 이전하는 기능은 아니다.

## 검증 기록

2026-10-22 UTC 검증 결과:

- Python runtime 테스트 12개 통과: 실제 SDK 요청, 중복 캐시, task 영속성,
  진행 중 취소, 실패 후 checkpoint 재개, stale/code drift·인증·용량 경계.
- Node 그래프 테스트 9개 통과: UID·관계·기수·출처·권위 반례 및 실제 native
  admission, RDF/SHACL, 질의, export/replay와 변조 거부.
- `agent-live-20261022`: 실제 observer 완료 후 두 서비스 재시작, task 조회,
  별도 CLI 프로세스의 review 재개, 관측 receipt 동일성, 완료 run 재조회 확인.
  `memory-status`, `query-up`, `catalog`도 각각 실제 왕복 완료.
- inventory 48 nodes / 20 relations / 68 atoms와 모델 실행 24 nodes /
  29 relations / 53 atoms를 각각 두 native commit으로 저장하고 새 프로세스에서
  replay했다. SPARQL에서 메시지 4개, 실행 2개, 검토 근거 1개를 정확히 확인했다.
- 초기 Qwen 응답이 전체 시스템 정상으로 과장한 사례를 확인했다. 이를 검증된
  판단으로 승격하지 않고 미검증 제안 상태·관측 한계를 코드로 분리했다.
  최종 `agent-model-bounded-20261022`는 Qwen3-4B 실제 호출(입력 450 / 출력 75 tokens,
  finish_reason=stop)과 수정된 결과 구조, native export/replay를 통과했다.
  이 한 사례가 모델의 전반적인 정확성을 입증하지는 않는다.

초기 atomic 임시 파일 교체 경합, SDK terminal event 처리, checkpoint의
비직렬화 runtime 객체 저장 문제를 재현하여 수정했다. native write 64개 및
projection 직렬화 1 MiB 경계에 맞게 entity/relation commit을 나누고 근거 없는
중복 source reference를 제거했다. native 한도를 높이지 않았다.

현재 증거 위치는 `.local/agents/verification.json`의 bundle 경로로 조회한다.
초기 run은 당시 구현 pin을 유지하며, 코드 변경 후에는 이미 내보낸 bundle을
replay한다. 최종 run의 새 export는 현재 구현 pin으로 가능하다.

```bash
omc agents show agent-model-bounded-20261022
omc agents graph query provenance --run agent-model-bounded-20261022
python3 -m json.tool .local/agents/verification.json
```

2026-10-22 당시 전체 `cli.py check`의 무관한 P2P source pin 두 건은 이 작업에서 갱신하지
않았다. 새 agent 검사와 content/inventory 검사는 별도로 확인한다.
2026-10-27에는 별도 후속 작업으로 문서 해시와 검사기의 SHACL `PASS` 반환값
처리를 정리했다. P2P의 현행 구현·과거 관측 연결은
[측정 문서](P2P_HSWM_MEASUREMENTS.md)의 고정 입력 계약으로 구분한다.

## 공용 작업 슬롯과 자동 대기

에이전트의 무거운 로컬 작업은 ORCA_SETTING 소유의 managed runner를 사용한다.
현재 동시 실행 한도는 실행기의 `jobs`에서 읽는다. 2026-10-27 확인한 전역 슬롯은
4개이며, 일반 작업은 프로젝트별 1개다. 한도에 도달하면 명시한 시간 동안 대기한 뒤
빈 슬롯에 진입하도록 실행한다. linked worktree도 같은 프로젝트로 센다.

```bash
storage-guard jobs --query blockers
storage-guard jobs --graph
storage-guard jobs --check
proxmox-scratch run omc-work --wait-seconds 900 --timeout 420 --max-bytes 536870912 -- python3 task.py
```

`task.py`는 실행할 실제 명령으로 바꾼다. `--wait-seconds`는 최대 3,600초이며,
기본값 0은 기존 즉시 거부 동작을 유지한다. 대기 중에는 작업 자식이나 실행용
저장소 예약을 만들지 않는다. 먼저 기다린 실행 가능 요청부터 진입하고, 같은
프로젝트의 실행 중인 작업 때문에 기다리는 요청은 다른 프로젝트를 막지 않는다.
각 실행 직전 용량·마운트·관측 신선도를 다시 검사한다.

그래프는 Policy–Lease–Project–WaitRequest–ProcessObservation을 분리하고,
`BLOCKED_BY`와 `QUEUED_BEHIND`로 실제 점유 원인과 대기 순서를 답한다. 파일
근거 해시·관측 시각·프로세스 incarnation을 포함하며, 실행 자식의 진행이나
사용자 정전을 추정하지 않는다. 로컬 property graph 검증이고, 앞 절의 native
HSWM export/replay 또는 RDF/SHACL 검증과는 별도 계약이다.

구현·관계 cardinality·롤백은
[storage guard 계약](../../ORCA_SETTING/docs/STORAGE_GUARD.md), 현재 배포·시험 결과는
[소유자 상태](../../ORCA_SETTING/STATUS.md)를 따른다. 사용자 CLI와 기존 시스템
CLI는 같은 전역 슬롯 상태를 공유한다. 구버전 절대 경로를 직접 실행하면 대기열
순서를 인식하지 못하므로 에이전트는 PATH의 갱신된 CLI를 사용한다.

후속 HOW_TO 원문과 요청은 owner의
[등록 상태](../../THE_GREAT_FLOW/data/research-organization/omc-agent-runtime-20261022/README.md)에
남겼다. 후속 연구는 2026-10-22T03:14:31Z `COMPLETE`로 등록했고, HOW_TO
커밋 `a3b7d0174dfab45ebffed26106026c316b49e743`와 owner graph render/check를
완료했다. 위 OMC native 운영 그래프 검증과 연구 등록은 각각의 근거로 확인한다.
