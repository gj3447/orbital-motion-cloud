# Apostle module

Read [OMC constitution](docs/OMC_CONSTITUTION.md) at the start of OMC work. Preserve the user's authority distinction: our workspace acts with Dimension Walker authority; company work acts with METAHUMO authority. For operating design or actions, follow [the operating model](docs/OMC_OPERATING_MODEL.md) and the actual owner's CLI contract. Importing company practices does not merge those authorities or replace either owner's rules.

At the start of OMC work, read [OMC operating principle](docs/OMC_OPERATING_PRINCIPLE.md) and apply it to the authorized task. It preserves the user's words separately from the AI-written operating guidance.

입운구 기본 폴더에서 새 작업을 시작할 때와 보조 워크트리에서 원격 `main`을 푸시한 직후에는 [Git 게시·기본 폴더 동기화](docs/agent-rules/OWNER.md#git-handoff)를 적용한다.

OMC 전체 개발에는 사용자가 지정한 비행기맨(`bhgman`) 방식을 적용한다. 먼저 해당 기능의 소유자와 수용 기준을 확인하고, 필요한 군단장 역할을 선택해 구현·관측·다음 판단을 잇는다. `python3 cli.py development bhgman`은 D01–D08 전체를, `python3 cli.py development bhgman d04`는 해당 작업을 조회한다. [적용 방법과 원문](docs/agent-rules/OWNER.md#비행기맨-개발)

Select the `graph` task in instruction-routing when work changes or validates OMC graph models, schemas, queries, source pins, projections, or graph validators. The [OMC route graph](docs/agent-rules/routes.json) supplies the scoped verification rules.

Read `APOSTLE_MODULE.json` before changing this module. Preserve the user canon, source documents, and AI interpretations as separate records; this module does not ratify new identity or role claims.

Find the owner checkout from the owner repository URL in the manifest, then read `docs/RESEARCH_WORKFLOW.md` there when accessible. Substantive research follows that workflow: search existing topics, record reuse/separation evidence, classify WHAT_IS/HOW_TO, and refresh the owner graph. Respect detached modules and their owners.

For resource monitoring, load balancing, tool acquisition or memory operations, read `docs/AI_OPERATIONS.md` and discover the current CLI state with `python3 cli.py ops catalog`. Use its bounded operations and preserve the existing native owner/admission boundaries.

HOH–OMC roles (user decision 2026-11-11, commit limit removed 2026-11-22): the roles say who owns which work and decision — OMC places, runs and retrieves; HOH fixes check bundles, acceptance criteria, releases and personal surfaces. They are the `RoleBoundary` nodes in `graph/development-plan.jsonld`. A session is no longer limited to committing in its own repository; when it changes another repository, follow that repository's own instructions and tell the owning session what changed.
