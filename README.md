# Orbital Motion Cloud

Copyright (c) 2026 **MetaHumotonic Open Source Foundation Initiative contributors**. [MetaHumotonic License 1.2](LICENSE)를 적용하는 소스 공개형 프로젝트다. 본체와 외부 원문의 적용 범위는 [LICENSE-NOTICE.md](LICENSE-NOTICE.md)를 따른다. [USL 기반 리밸런싱 기준](docs/OMC_OPERATING_MODEL.md#usl-rebalancing)은 의미·주소 연결 보존과 실제 자원 실행을 연결한다.

[LFM 아키텍처](docs/LFM_ARCHITECTURE.md)는 HOH의 경험·피드백·학습과 AI 생산·기여 정산·생활 지원을 연결하는 설계다. 기존 owner별 구현 경로, 데이터·그래프 계약, 단계별 수용 기준을 포함하며 구현·운영 완료와 구분한다.

**우리의 권한은 Dimension Walker, 회사의 권한은 METAHUMO다.** [사용자 원문](records/2026-10-26/omc-authority-operating-model/README.md#user-source)을 보존하고 [OMC 운영 헌법](docs/OMC_CONSTITUTION.md)과 [기술 운영 기준](docs/OMC_OPERATING_MODEL.md)에 적용했다. 회사의 기존 실행·관측 경로를 재사용하면서 목적·원천·결과를 연결하며, 이 문서 적용과 실제 상시 서비스 배포를 구분한다.

[비행기맨 기반 개발 분류](docs/OMC_TRINITY.md)에서 성부(실행 구조), 성자(도메인 지식·판정), 성령(실행·관측 도구)이 맡는 부분을 찾을 수 있다. `omc trinity list --role 성자`는 판정 코드의 위치를, `omc trinity show disk`는 한 작업에 연결된 세 책임을 보여 준다.

[전체 개발 로드맵](docs/DEVELOPMENT_PLAN.md#전체-작업-로드맵)은 `omc development roadmap`으로 조회한다. D01–D08의 의존 순서, 산출물을 넘겨받는 작업, 담당자, 수용 기준, 증거 및 현재 대기 단계를 제공한다.

`omc development continue`는 D01–D08에서 지금 수행하거나 검토할 일과 대기 사유를 보여 주고 체크포인트를 저장한다. `omc development continue --follow`는 입력이 바뀔 때마다 전체 조건을 다시 판정하고 완료되면 종료한다. [재개 명령과 전체 완료 기준](docs/DEVELOPMENT_PLAN.md#전체-완료까지-이어가는-루프)

고정 HOH 작업의 배치·정산을 재개할 때는 `python3 cli.py development bhgman d04 --probe`로 WSL 원장 조회, HOH 검증기, 입장, MHC 단일 지급의 선행 조건을 확인한다. WSL Python이 달라지면 `rollout_impact.operation`은 `INTERPRETER_RENEWAL`이고, `request_review`에서 인터프리터 갱신에 영향받는 원래 요청 ID와 다음 조치를 읽는다. 검증기만 교체하는 경우에는 `FEEDBACK_WORKER_UPDATE`로 표시한다. `python3 cli.py development query d04-owner-recovery`는 [개발 그래프](graph/development-plan.jsonld)에 기록된 소유 단계와 관측 출처를 반환한다.

운영 D04 감시 상태는 `python3 scripts/d04_resume.py --status`로 읽는다. `omc-d04-resume.path`가 등록된 WSL 카탈로그와 두 실행 ID의 로컬 기록 변경을 감지한다. 타이머는 15분마다 누락된 변경을 확인한다. 인터프리터 불일치가 계속될 때는 시간당 최대 한 번 비특권 해시와 로컬 갱신 영향 목록을 확인한다. 인터프리터, 대상 요청 또는 원래 입력의 복구 상태가 달라지면 기존 개발 루프를 재개한다. 일시적인 조회 실패는 같은 조건에서 최대 세 번 다시 확인한다. 원래 요청의 종료는 등록 소유자의 신선한 상태, 요청 해시와 반납 영수증으로 확인한다. 그 뒤 고정 HOH 작업의 검증기·입장 또는 기존 실행 결과를 대조한다. D04 결과와 일치하는 기존 MHC 원장이 `RUNNING` 또는 `VERIFIED`이면 소유 CLI로 10 TEST_CREDIT 단일 지급과 재호출 잔액을 검증한다. 신규 제출과 시험금 예약은 원래 HOH·MHC 실행 절차에서 처리한다.

> 땅 끝 까지 흘러라 입체 운행 구름 이여

사용자 원문과 이어진 시구는 [2026-10-22 기록](records/2026-10-22/flow-to-earths-end/README.md)에 보존한다. [작업 원칙](docs/OMC_OPERATING_PRINCIPLE.md)은 이 뜻을 실제 관측·판단·실행·결과 반영으로 이어가기 위한 지침이며, `AGENTS.md`에서 작업 시작 시 읽도록 연결한다.

Position 8 apostle module. This repository preserves the source-attested identity and English label. The user's 2026-10-10 assignment adds hardware-adaptive data placement as one OMC function; the local implementation is a bounded CLI, with the original identity and source archive preserved.

**입운구 / OMC / 입체운행구름 / Orbital Motion Cloud** resolve to this module. Identity and source pins are in `APOSTLE_MODULE.json`. The research hub owner is [인역강 / THE GREAT FLOW](https://github.com/gj3447/the-great-flow); its `graph/apostles.json` records the aliases and roster selection. Historical Dashboard source pins retain their original owner URLs.

**입운구는 agent 시대의 cloud다.** The user's [project definition](records/2026-10-17/continuous-tool-growth/user-agent-cloud.txt) connects OMC with HSWM, HOH and the existing research. Continuous tool growth, persistent state, execution, resources and participation belong to this wider project. See [their connections](docs/CONTINUOUS_TOOL_GROWTH.md).

**입운구는 전체 컴퓨터가 피어로 참여하는 멀티클러스터 기반 운영체제다.** [사용자 원문](records/2026-11-24/multicluster-p2p-os/user-verbatim.txt)과 [OS 지식 그래프](docs/HSWM_ARCHITECTURE_GRAPH.md#multicluster-p2p-os)에서 정의, DW·METAHUMO 경계, 소유 실행 계약과 인역강 연구의 근거를 조회할 수 있다. `python3 cli.py definition query --facet 멀티클러스터OS` 또는 `python3 cli.py architecture query os-scope`에서 시작한다.

**컴퓨팅·메모리·디스크·AI 토큰은 느슨하게 결합하고, 물리 하드웨어·데이터 이동 속도·기기 신뢰도를 함께 계산해 최적화한다. 그 자원 경제의 기반은 MHC(메타휴모코인)다.** [2026-11-10 사용자 원문](records/2026-11-10/physical-resource-mhc/README.md#user-source)과 [운영 요구사항](docs/OMC_OPERATING_MODEL.md#physical-resource-mhc)에 보존하며, 문서 반영과 런타임 구현 상태를 구분한다.

[물리 자원·신뢰도·MHC 구현 연구](docs/PHYSICAL_RESOURCE_MHC_RESEARCH.md)는 Helix·TENT·Mooncake·Golem·Akash 등 논문·공식 소스와 15개 저장소의 고정 판본을 비교한다. 기존 OMC 실행기와 MHC TEST_CREDIT bridge를 재사용하는 구현 순서와 미실행 비교 실험을 제안한다.

[비용·신뢰도·견적·피드백 구현](docs/RESOURCE_SELECTION.md)은 기존 MHC 내부 시장의 실제 계약·실행 경로에 연결된다. `omc market plan`으로 후보를 비교하고 `buy --offer auto --task ...`로 선택을 계약에 고정한다. 검증된 결과와 전체 완료 시간이 다음 선택에 반영되며 JSON-LD/RDF·SHACL·SPARQL로 근거를 조회한다.

**지속적 도구 증가와 최적화 리밸런싱은 함께 핵심 동작이다.** The [agent-cloud research](docs/AGENT_CLOUD_RESEARCH.md) connects 11 primary publications/specifications, the user's requirements and existing HSWM/HOH/flywheel research in 56 native HSWM atoms. Source bytes, typed roles, journal replay, RDF/SHACL and six exact SPARQL questions are checked; proposed efficacy evaluations remain unrun.

The [open-source verification graph](docs/OPENSOURCE_VALIDATION.md) connects pinned Voyager, Pollux/AdaptDL, Gavel, MCP and Petals code to controlled experiments, falsifiers and separately scoped observations. A four-condition comparison tests tool growth, optimization rebalancing and their interaction under the same task and resource budget.

```sh
python3 cli.py identity
python3 cli.py show
python3 cli.py check
```

`check` runs all registered graph validators, including native HSWM schema/journal,
RDF/SHACL and exact query checks, and verifies the local archive and guide hashes
in `APOSTLE_CONTENT.json`. It also rejects unregistered graph artifacts and stale
USL projections. It requires Node and the existing built HSWM runtime in `../HSWM`;
missing dependencies or unavailable source bytes fail the check. It downloads
nothing and never refreshes source pins or writes live stores. Upstream apostle
identity pins remain metadata-only checks.

For reviewed current-code changes, update the affected graph source pins, render
the placement projection with `python3 scripts/placement_graph.py render`, and
update dependent source manifests together. Historical foundation citations keep
their original hashes: `revision` in their local source manifest selects an exact
OMC Git commit, while `source_revision` describes an upstream snapshot's origin.
The technical flywheel citation retains its 2026-10-10 bytes through this binding.
Run `python3 -m unittest tests.test_graph_checks tests.test_placement_graph` for
regressions that reject source drift and malformed graphs, then `python3 cli.py check`.
These checks establish source and graph integrity, not the truth of philosophical
claims or measured effectiveness of the proposed cloud architecture.

The [graph verification rules](docs/agent-rules/OWNER.md) are selected by the
`graph` task in CD instruction-routing. When enabled, `.githooks/pre-push`
runs the same full check against each distinct revision being pushed.
See the linked rules for local setup and source prerequisites.

Start with [WHAT_IS](docs/WHAT_IS.md) for the conceptual map, then [RESEARCH_MAP](docs/RESEARCH_MAP.md) for source-to-claim relationships and current limits. [HOW_TO](docs/HOW_TO.md) gives a reproducible reading and evidence procedure.

[AILAB 수집](docs/AILAB_IMPORT.md)은 DellTower의 기존 CLI로 Git 브랜치·태그·이력, 문서·GitHub 메타데이터·등록 데이터 파일을 비공개 bulk 보관소에 가져온다. `omc import status --summary`, `omc import search '검색어'`, `omc import read --repo AILAB_DASHBOARD --path README.md`로 확보한 원문을 바로 읽는다. DCAT/PROV 그래프를 SHACL과 SPARQL로 검증하며, systemd timer가 제한된 회차로 수집을 이어간다. Git 원문 확보와 파일 펼치기, Git 밖 데이터의 미수집 범위를 구분한다.

[HSWM 중심 구조·사용 이유 그래프](docs/HSWM_ARCHITECTURE_GRAPH.md)는 기존 플라이휠·발표 분석의 UID와 원문을 재사용해 참여·이용 이유 → 필요한 기능 → 소유 구현 → 평가·남은 공백을 연결한다. `python3 cli.py architecture query why`, `why contribution-return`, `query 333`, `query gaps`로 읽는다. JSON-LD/RDF, SHACL, SPARQL과 원문·연구 판본 검사이며 실행 통합·경제 효과는 별도 상태다.

[내부 계산 시장 알파](../metahumocoin/docs/MARKET_ALPHA.md)는 `python3 cli.py market offers|init|upgrade|buy|advance|show|cancel|status|graph|demo`로 사용한다. 실제 airo Jetson의 문서 압축·검증·10 ALPHA 지급과 그 잔액을 이용한 dev-01 작업 6 ALPHA 재구매·환불·반납을 확인했다. 기존 체인·총량 100을 유지하고 작업·증거·거래를 JSON-LD/SHACL/SPARQL로 조회한다. 동일 운영자의 CPU 작업·로컬 EVM 알파이며 native HSWM 학습과 공개 공급자 시장은 미연결이다.

[DW private 실행 경로](docs/DW_PRIVATE_EXECUTION.md)는 `python3 cli.py private`로 조회한다. 전용 OS 계정·봉인 입력·범위가 제한된 서명 중개기를 설치했고 실물 접근 거절을 확인했다. 정상 작업 전체 수용은 메모리 admission 대기로 미실행이며, 기존 관리 세션 전체의 UID 이관이나 원격 기밀계산 완료로 표시하지 않는다.

[P2P transport](docs/P2P_TRANSPORT.md) connects pinned immutable inputs to the existing workload broker through `python3 cli.py p2p`. A bounded libp2p sidecar authenticates the selected peer and transfers at most 4 MiB; source identities, workload admission and result verification retain their existing contracts. See the [research comparison](docs/P2P_BLOCKCHAIN_RESEARCH.md) for the broader P2P and settlement candidates.

The [HSWM follow-up study](docs/P2P_HSWM_RESEARCH.md) transfers the existing 48-atom research snapshot with its original sources, replays it in an isolated receiver directory, and distinguishes byte delivery from source, journal, authority and role validation. Observations and remaining research questions use the existing native HSWM schema and query path.

The [follow-up measurements](docs/P2P_HSWM_MEASUREMENTS.md) cover repeated snapshot transfers on NFS and bounded memory scratch, actual dev-01/DGX SSH transfers, native journal conflicts, peer allowlist changes, and 32 real model calls with fixed train/holdout W evaluation. Exact-UID context selection reduced observed model tokens; policy promotion remained inconclusive.

Owner filing `omc-p2p-hswm-measure-20261018` is `COMPLETE` (2026-10-18 15:25:35 UTC): WHAT_IS/HOW_TO contributions and the owner graph refresh passed after retrying the unchanged request.

The [snapshot receiver](docs/P2P_HSWM_RECEIVER.md) exposes `snapshot select|revoke|read`: each research query checks the selected revision, expiry, archive/model pins and native replay, including cached reads. Owner-bound v2 selections additionally require fresh SSH owner decisions before reading and releasing results; denial, timeout or policy changes block use. This is exact-snapshot query permission; canonical activation and workload execution remain separate owner contracts. DW signs native-only releases and short-lived query requests; the METAHUMO owner independently admits or revokes the exact query. Source-bearing research snapshots remain on DW loopback. The [native resource migration](docs/NATIVE_RESOURCE_MIGRATION.md) has switched Dell/DGX broker workers to dedicated accounts and signed ELF execution, and retired 30 legacy source/bytecode copies. Remaining verification and complete-transition status are tracked there.

[입체운행구름 아키텍쳐](docs/ORBITAL_MOTION_CLOUD_ARCHITECTURE.md) explains the hardware-native direction: AI composes software variants, data placement and execution around each machine's actual capabilities, while preserving meaning and linking resource contribution to shared intelligence.

The [continuous tool growth graph and local loop](docs/CONTINUOUS_TOOL_GROWTH.md) preserve a central behavior of this agent cloud: tools keep increasing during use, and newly created tools can become capabilities for later requests. The 60-atom HSWM graph connects that definition with OMC philosophy, HOH, the flywheel and the Dimension Walker–METAHUMO–Operator sequence, with native journal replay, RDF, SHACL and ten exact SPARQL checks. `node scripts/continuous_tool_graph.mjs check` validates it. `node scripts/continuous_tools.mjs --help` exposes a persistent catalog of newly admitted graph-query programs, executions and assessments; rejected outcomes change subsequent eligibility. General autonomous code generation and live HOH integration remain separate work.

The current implementation priority is the [OMC rebalancer](docs/REBALANCER.md): a separate program for CPU, RAM, GPU and network-aware workload placement while preserving the existing USL graph and HSWM read-set. The first bounded engine adds resource-vector checks, directed measured link costs, migration budgets, cooldown and contextual duration learning. Owner lifecycle adapters control actual movement; production GPU/service migration remains unregistered. The earlier K01 kernels are scoped experiments, not the rebalancer's central workload.

`python3 cli.py rebalance init|step|show` connects one registered AI proposal to the existing runtime and combined duration/memory feedback. It pins inputs, resumes the same owner job and operation after interruption, and stops at HOLD or the bounded reconciliation limit. Runtime journals retain their feedback-store binding, and rollback requires confirmed reservation release. See the [resumable cycle](docs/REBALANCER.md#중단-후-재개-가능한-ai-실행-사이클) for registered input requirements.

`python3 cli.py canonical connect|check` connects an owner-selected v2 read-set to a new registry with canonical checks required, preserving the original state and graph. It checks the export against the exact atom keys and semantic-context digest in the pinned owner config and rejects later drift. The dedicated NFS path now maps correctly to the container user; eight native tests passed there. A separate local ext4 HSWM store now preserves the exact user source, USL graph projection and their selection relation as three atoms at state revision 1. Actual OMC connect/check and runtime preflight passed without changing the store. The bootstrap/exporter checks passed 15 tests, plus TypeScript, Effect boundary checks and build. NFS canonical durability remains outside this validation.

Peak-memory evidence now raises destination RAM/VRAM/NUMA requirements, with exact runtime/source identity and separate UMA accounting. Registered network contention models enforce both directional links and shared bottlenecks after background traffic. An optional HSWM workspace bridge checks native bundle validation and referenced source drift before owner effects. These paths still require real owner reservations and measurements; local validation does not establish production GPU migration or canonical HSWM execution authority.

Four real CPU corpus jobs now exercise owner reservation, execution, release, post-termination systemd peak/CPU accounting, and the next memory prediction. All completed and released their reservations. The learned profile keeps the owner's 256 MiB floor; this demonstrates the feedback path, without claiming a capacity reduction. A bounded TCP probe records exact-path throughput separately from capacity admission. The registered canonical source read-set rejects state drift before owner effects. Use the new private `registry-canonical.json` and `state-canonical.json` pair under `.local/rebalance-owner-loop/`; earlier registries and their learned history retain their original context.

The execution path now includes a Dell fixed-canary adapter over the existing broker's reserved/staged/verified/commit lifecycle, crash recovery with no duplicate owner effect, an HSWM native read-only canonical exporter with dependency pins, and a bounded bidirectional NIC-counter collector. Serial and paired LAN probes have run successfully. Dell's narrowly scoped cgroup permission is configured, and a real 1MiB GPU canary completed in 332ms with verified limits and reservation release after commit. Lifecycle tests also use the real SQLite broker with fixture hardware and storage admission. HSWM registration currently covers source preservation and read-only binding; HSWM outcome learning and model/VRAM migration remain outside that scope. See [the rebalancer implementation and evidence](docs/REBALANCER.md).

Planning, AI candidate preparation and execution can now share one `--feedback` file. `--finalize-feedback` atomically records verified duration and memory histories after execution; retrying the same operation resumes learning without rerunning owner work. `--proposal-result` preserves the consumed AI candidate's provenance through intent, execution and recovery, while the runtime independently repeats placement validation.

The [rebalancer knowledge graph](graph/rebalance-knowledge.json) connects research findings to CPU, memory, GPU and network design features, implementation paths and remaining gaps. Its [typed contract](graph/rebalance-knowledge-contract.json) checks identity, relationship domains, provenance and query answers. Use `python3 cli.py knowledge check` and `python3 cli.py knowledge query --resource memory`; `knowledge project` emits input for USL's native property-graph adapter. The broker's `prepare --knowledge` adds a bounded advisory summary to the existing AI candidate prompt while preserving placement and semantic-binding checks. The unchanged AI-authored sources have completed the owner's research workflow as `omc-ai-native-design-20261017`; the coordinator-cost research has also been recorded. This is local owner publication, without remote push or shared KG registration.

The [DGX proposer connection](docs/REBALANCER.md#dgx의-실제-ai-판단-작업-연결) now runs a bounded Qwen3-4B candidate-selection job through the live Dashboard's shared reservation ledger. `scripts/rebalance_broker.py` validates the resulting inference and independently checks the selected placement. The first live request succeeded and retained the current placement; it did not migrate an operating model or establish an optimization gain.

The [registered CPU workload connection](docs/REBALANCER.md#등록-cpu-작업과-공통-예약-원장-연결) now executes real OMC source audits through that same owner ledger. Two bounded runs verified the same 25-document corpus using direct NFS reads and a local staged copy, with confirmed reservation release and unchanged semantic/placement state. Their measured times include copying and verification; they provide workload evidence without granting a general placement lease.

The [bounded route feedback loop](docs/REBALANCER.md#제한형-호스트-비교와-피드백-루프) compares that corpus on dev-01 and DGX through the same broker. It verifies native result bytes, source and policy pins, boot identity, resource limits and reservation release before admitting a sample. ABBA comparison and optional BAAB confirmation stop after at most eight runs; failures retain the baseline, and uncertain jobs resume by the same ID. Its explicit worker-phase score excludes SSH transfer and external queue time. Routing policy changes do not migrate running processes or GPU models.

An opt-in [coordinator completion score](docs/REBALANCER.md#조정자-관점의-완료-비용) now includes submission, input transport, owner calls and verified result collection within one monotonic clock domain. It records inter-pass gaps and requires paired gains to exceed their combined margin. Caller timings remain separate from native worker evidence; unavailable timing cannot select a route. Individual network and queue costs remain unresolved within the observed total.

The coordinator score has also completed a four-run live comparison. Both paired gains were negative, so it retained the baseline with no pending job. These measurements establish the comparison path, without demonstrating a placement improvement.

The [network CHU](docs/NETWORK_CHU.md) projects the registered personal hosts and routers, with actual Proxmox, development container and DGX observations, into CHU_OS v0.1 content, ordered role occurrences and immutable snapshots. Native reference-model verification checks bytes, groups, replay, RDF/SHACL and query answers. A bounded directional SSH diagnostic supplies separate exact-payload operation profiles through `--network-chu`; the planner exposes them only for explicitly registered profile references. Physical bandwidth and RTT remain unknown, and native admission, HSWM execution and resource migration remain separate work.

[Hardware-adaptive placement](docs/HARDWARE_ADAPTIVE_PLACEMENT.md) observes storage and memory, checks an AI-selected batch, uses the existing owner transfer CLI, and verifies that USL resource IDs, meanings, roles and provenance survive location changes. Run `python3 scripts/placement_graph.py check` and `python3 scripts/placement.py --help`. Private host registrations stay under ignored `.local/`; the CLI preserves source files.

The [hardware and software fit plan](docs/HARDWARE_SOFTWARE_FIT_PLAN.md) extends that direction toward hardware-specific native program variants, execution settings and data placement under CHU OS. The [verbatim user statement](records/2026-10-10/hardware-software-fit/user-verbatim.txt) is separate from the [proposed graph and runtime contracts](graph/hardware-software-fit.proposal.json). This is a HOW_TO design, with phased acceptance criteria; it does not claim a deployed autonomous runtime. Validate the design with `python3 records/2026-10-10/hardware-software-fit/validate.py`.

The [execution candidate comparison CLI](docs/EXECUTION_PLANNING.md) implements a bounded first step: read local OS-visible capabilities, check the two K01 variants against owner registrations and fresh observations, and compare six components of estimated duration. `python3 scripts/execution_plan.py --help` exposes observation and comparison commands; outputs preserve workload/input identity and remain proposals without execution or resource reservations.

The [local measurement commands](docs/EXECUTION_PLANNING.md#실측으로-후보-재검증) add correctness preflight, isolated workers, randomized order and a separate holdout for the discovery winner. `python3 scripts/execution_measure.py --help` exposes bounded measurement and reassessment; exact sign testing retains the baseline when practical improvement lacks evidence. Execution and verification timings remain separate from estimated transfer, build, queue and rebind costs.

The [native K01 variants](docs/NATIVE_VARIANTS.md) add an exact 128-bit C accumulator with generic and local-CPU GCC builds. The same workload contract and independent Python verifier remain in use. Native measurements pin each compiled artifact and build identity, and report compiler cost and a scoped amortization model separately from warm execution.

[DGX runtime monitoring](docs/DGX_MONITORING.md) implements the bounded observation layer: host memory/CPU/storage, NVIDIA GPU activity, active and stopped model containers, and registered vLLM queues, KV occupancy and token counters. Use `omc-dgx`, `omc-dgx watch`, or `omc-dgx status --json` from the configured gateway. The native DGX collector keeps up to 12 hours of observations with systemd resource limits; it does not change models or perform automatic placement.

The [post-client-server knowledge plan](docs/POST_CLIENT_SERVER_KNOWLEDGE_PLAN.md) turns that direction into twelve knowledge areas, their dependencies, concrete contracts and a first bounded experiment. The [Kubernetes source analysis](docs/KUBERNETES_SOURCE_ANALYSIS.md) follows API updates, observation, controllers, scheduling and node execution at an official pinned commit. [Source records](records/2026-10-10/post-client-server-kubernetes/README.md) distinguish verbatim user input, acquired source bytes, static analysis and proposed OMC design. The [knowledge graph](graph/post-client-server-knowledge.json) is owner-local; validate it with `python3 records/2026-10-10/post-client-server-kubernetes/validate.py`.

The first follow-up study, **K01**, separates [workload semantics, retries and effects](docs/research/K01_WORKLOAD_SEMANTICS.md), then implements a [bounded pure-task contract](docs/research/K01_WORKLOAD_CONTRACT.md). Two local variants pass 20,575 candidate checks across 4,115 inputs; five deliberately incorrect variants are rejected. [Evidence and reproduction](records/2026-10-11/k01-workload-contract/README.md) distinguish actual local computation from a retry state model and unexecuted distributed work. K02 identity/version/location is the next research question; the twelve-area plan remains open.

The [2026-10-10 OMC and MHC purpose note](docs/RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md)
records the user's direction: continuously contribute computing resources, earn credits,
and use the larger HSWM·CHU intelligence through a P2P economy and mutual agreement.
The [verbatim request](records/2026-10-10/resource-credit-shared-intelligence/user-verbatim.txt)
is preserved separately from the explanatory design note and the older source archive.


The [current HSWM graph / CHU_OS boundary](docs/HSWM_GRAPH_CHU_OS_BOUNDARY.md) governs the next work: engineer the HSWM semantic and cognitive graph using its existing canonical schema and standards tooling. In the [latest 2026-10-12 scope correction](records/2026-10-12/chu-computable-scope/README.md), CHU means Computable Hyper Universe: under the user's view that everything consists of hypergraphs, everything computable is CHU. Cognition is not a requirement. CHU_OS is a computer-based operating-system implementation within that scope; OMC adapts physical placement. The [owner concept ontology](../CHU/philosophy/graph/README.md) now includes this computable scope, cognition as a non-requirement, and the attributed hypergraph viewpoint (CHU commit `7d21bc0`). Run `./chu concept query scope` in CHU to retrieve the claims and original source. The [2026-10-12 graph record](records/2026-10-12/chu-concept-graph/README.md) remains historical evidence for its pinned revision. The owner records a separate CHU_OS initial handoff; consumer runtime transitions remain open. See the [dated separation record](../CHU/docs/CHU_CHU_OS_REPOSITORY_SPLIT.md). The earlier CHU storage adapter and implementation-evidence graph do not establish an HSWM graph implementation.

The historical [HOH chat flywheel plan](docs/HOH_CHAT_FLYWHEEL_PLAN.md) connects the user's near-term flywheel priority and long-term device participation direction. It specifies a CHU/HSWM-based conversation path, OMC execution, independently assessed outcomes and revision consumption in the next turn, with eight planned implementation stages. The [source review](docs/HOH_CHAT_FLYWHEEL_SOURCE_REVIEW.md) and [typed plan graph](graph/hoh-chat-flywheel.json) preserve observed source structure, user input and AI design separately. Run `python3 records/2026-10-11/hoh-chat-flywheel/validate.py`; this validates the plan, not a deployed cognitive loop.

The [F0 implementation record](records/2026-10-11/hoh-chat-f0/README.md) now links the bounded HOH host implementation to that plan: durable turns and outcomes, atomic confirmation/cancellation, restart recovery, and authenticated history/assessment APIs. Type checking, build and 110 tests passed locally; CHU admission, HSWM execution and live deployment remain subsequent work.

The [F1 implementation record](records/2026-10-11/hoh-chat-f1/README.md) adds request-time context capture and an authenticated CHU OS storage/exchange projection. The actual pinned CHU reference model verifies bytes, ordered roles and two immutable snapshots; 91 tests, type checking and build passed on a frozen source snapshot. HSWM semantic graph construction and its standards validation remain open; the next priority is that HSWM graph work. Production CHU admission and HSWM execution are separate remaining tasks.

## Content index

The [AI operations CLI](docs/AI_OPERATIONS.md) acquires 16 monitoring, routing and scheduling tools, exposes JSON resource queries, and supports bounded HAProxy weight updates. Use `omc ops catalog`, `omc ops inspect --config .local/ops/config.json` and `omc ops memory status`. Memory placement delegates to the existing owner-aware rebalancer; local cgroup cache reclaim requires an exact registered target. GPU and Kubernetes source readiness is distinct from an operational cluster.

[디스크·메모리 입장과 재배치](docs/RESOURCE_ADMISSION.md)에서 실행 경로별 기본 보호, 여러 이용자가 공유하는 물리 풀 등록, 부족분과 미확정 작업 확인 방법을 설명한다.

The [program launcher](docs/PROGRAM_LAUNCH.md) runs commands through existing node owners. Use `omc run -- PROGRAM ARGS...` for a new local command; an exact registered command reuses its available nodes, and `--replica NODE=/installed/workdir` connects an already prepared remote copy once. Capacity checks include the project's native admission queue. `omc launch plan NAME` and `omc launch run NAME` retain the named-program interface; `omc launch connect NAME` resolves existing service endpoints. Its graph preserves program, host, owner and gateway identities. Remote execution requires an installed workload; it does not pool remote RAM or migrate live Orca sessions.

The [A2A + LangGraph runtime](docs/AGENT_RUNTIME.md) connects two local agents to these read-only CLI adapters, resumes checkpointed workflows, and optionally obtains a proposal from a registered model. Use `omc agents inspect`, `omc agents run --use-model --question 'Review current observations'`, and `omc agents graph check`. Its native HSWM journal, RDF/SHACL checks and USL export preserve tool acquisition, messages, invocations and results separately.

Start with [philosophical and technical-philosophical OMC](docs/OMC_LOGICAL_FOUNDATIONS.md)
for the argument connecting existence, persistence, shared intelligence and the
meaning, learning, resource and agreement loops. The [source review](docs/OMC_FOUNDATION_SOURCE_REVIEW.md)
separates inherited statements from the new reasoning; the [argument graph](graph/omc-foundations.json)
keeps inferential dependencies separate from conditional feedback cycles.

The [OMC perspectives and MIND sources](docs/OMC_PERSPECTIVES_AND_MIND.md) preserve
the user's distinction between technical OMC, actual philosophical OMC, and OMC
as seen by Dimension Walker. Five complete MIND texts, including the airplane-man
CLOUD CONNECT scene, are preserved with their provenance in the
[2026-10-10 source record](records/2026-10-10/mind-omc-perspectives/README.md).

The [2026-10-16 structure correction](records/2026-10-16/dimension-walker-metahumo-operator/README.md)
preserves the user's three-part sequence: **Dimension Walker — METAHUMO — Operator**.
It records the revised sequence separately from inherited descriptions and unspecified roles.

The [2026-10-17 network clarification](records/2026-10-17/network-metahumo-canon/README.md)
records the user's internal network as Dimension Walker and the DellTower 10G computer as already
metahumo-enabled. The network CHU carries these attributed declarations separately from measured
capacity and hardware identity resolution; the legacy DellTower, Proxmox metahumo and Windows
metahumo host records are not merged by this clarification.

The [token-efficiency flywheel](docs/FLYWHEEL.md) starts with a testable premise:
the same base LLM and total token budget should yield more useful answers through HSWM·CHU.
See the [generated cycle diagram](docs/FLYWHEEL_GRAPH.md) and [typed graph](graph/flywheel.json).
Run `python3 scripts/flywheel.py check` for provenance and graph validation, or
`python3 scripts/flywheel.py query` for the premise, accounting rules and evaluation status.
Performance and economic effects remain hypotheses awaiting experiments.

`APOSTLE_CONTENT.json` lists the original SYMPOSIUM archive's files, byte digests, and source revision. That archive begins at `sources/SYMPOSIUM/METAHUMOTONIC/ORBITAL_MOTION_CLOUD/`; it is `SOURCE_DOCUMENT`. The MIND snapshots have their own [source manifest](records/2026-10-10/mind-omc-perspectives/sources.json). This README and `docs/` are `SECONDARY_AI` guides. “OMC” is the canonical abbreviation for Orbital Motion Cloud; “OMD” is a separate shared-source-of-truth / coordination reference, not an alias for this apostle.
