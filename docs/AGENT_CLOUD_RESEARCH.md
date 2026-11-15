# 입운구 agent cloud: 인터넷 조사와 HSWM 구축

2026-10-17 · SECONDARY_AI · 연구 내용 구축과 효과 실험을 구별한다.

**입운구는 agent 시대의 cloud이며, 사용 중 도구의 지속적 증가와 최적화 리밸런싱이
함께 핵심 동작이다.** 새 도구가 작업과 자원 수요를 바꾸고, 하드웨어·데이터·망의 상태가
실행 변형과 배치를 바꾼다. HSWM은 그 의미·관계·판본·경험을 지속하고, HOH는 요청과
참여·결과·평가를 연결한다. 이 설명은 사용자 원문과 기존 연구를 잇는 AI 해석이다.

이번에는 외부 1차 문서 11개의 본문을 읽고, 바이트 14,380,503개를 확보해 SHA-256으로
고정했다. 각 문헌의 주장·적용 조건·입운구 적용 제안·미실행 평가를 실제 HSWM
canonical atom v2로 구성했다. 문헌 조사만으로 전체 cloud의 효용이 검증되지는 않는다.

## 읽을 결과

후속 [오픈소스 검증 연구](OPENSOURCE_VALIDATION.md)는 공식 구현 다섯 개와 대조 실험,
실제 소규모 관측을 별도 native 그래프로 연결한다. 아래 56원자 원문 판본은 유지한다.

- [WHAT_IS: 선행 구조·원리·한계 비교](../../THE_GREAT_FLOW/data/research-organization/omc-agent-cloud-20261017/WHAT_IS.md)
- [HOW_TO: 입운구 공동 최적화와 HSWM 설계](../../THE_GREAT_FLOW/data/research-organization/omc-agent-cloud-20261017/HOW_TO.md)
- [그래프 정본](../graph/agent-cloud-research.json): 출처·판본·읽은 절·바이트 해시·주장·적용·평가
- [SHACL](../graph/agent-cloud-research.shacl.ttl), [native compiler와 질의·재생 CLI](../scripts/agent_cloud_research.mjs)
- [리밸런싱 사용자 원문](../records/2026-10-17/agent-cloud-research/user-rebalancing.txt)

| 근거 | 입운구에 연결한 질문 |
|---|---|
| [Voyager](https://arxiv.org/html/2305.16291v2) | 실행·검증한 도구를 다음 과제의 능력으로 축적하는가 |
| [Pollux](https://www.usenix.org/system/files/osdi21-qiao.pdf), [TVM](https://www.usenix.org/system/files/osdi18-chen.pdf) | 작업 설정·코드 변형과 물리 자원을 함께 최적화하는가 |
| [DRF](https://www.usenix.org/events/nsdi11/tech/full_papers/Ghodsi.pdf) | 여러 자원의 공정성과 과제 효용을 구분하는가 |
| [DistServe](https://www.usenix.org/system/files/osdi24-zhong-yinmin.pdf), [TaiChi v1](https://arxiv.org/html/2508.01989v1) | 목표 지연·대역폭·이동 비용에 따라 배치 형태를 바꾸는가 |
| [Ray](https://www.usenix.org/system/files/osdi18-moritz.pdf), [MemGPT](https://arxiv.org/html/2310.08560v2) | 지속 상태·실행 의존·실제 소비한 국소 입력을 추적하는가 |
| [MCP 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) | 검증 후 추가된 도구를 agent가 재발견하는가 |
| [Petals](https://aclanthology.org/2023.acl-demo.54.pdf) | 기기 참여·이탈과 병목에 맞게 실제 작업 경로를 재구성하는가 |
| [Bitcoin whitepaper](https://bitcoin.org/bitcoin.pdf) | 합의·정산과 실제 작업·기여 검증을 구분하는가 |

## 구축한 내용

56개 원자는 SOURCE 18, REQUIREMENT 4, FINDING 11, COMPONENT 5, EVALUATION 5,
RELATION 13개다. SOURCE는 외부 1차 원문 11개, 실제 사용자 원문 4개, 기존 연구 3개로
나뉜다. 외부 원문도 사용자의 발화로 등록하지 않는다. 문헌 요약은 `SOURCE_REPORTED`,
입운구 적용은 `PROPOSED`, 효과 평가는 `NOT_RUN`이다.

각 적용 관계는 **문헌 주장 → 사용자 요구 → 기존 구성요소 → 검증할 효과**를 네 역할로
연결한다. 성장·리밸런싱·HSWM·HOH·플라이휠의 관계와 문헌별 적용 조건 비교도 별도
관계 원자다. HSWM을 검색 DB나 고정 H/W/A/F/Π 분해로 바꾸지 않는다.

HOH·삼단 구조·플라이휠은 기존 60개 원자의 [지속 도구 그래프](CONTINUOUS_TOOL_GROWTH.md)의
식별자와 원문 핀에 연결된다. 디멘션 워커 → METAHUMO → 오퍼레이터 순서를 보존하며
오퍼레이터의 구체적 책임은 UNKNOWN이다. 관측되지 않은 기능이나 권한을 부여하지 않는다.

이전 [리밸런서 연구](../graph/rebalance-knowledge.json)는 인프라 공동 활용 연구의 선행
작업으로 유지한다. 이번 native 연구 그래프를 배치 실행기의 권한이나 성능 증거로 쓰지 않는다.
후속 실제 동작에서는 소비한 그래프 판본·read-set, 선택한 도구·배치, 실행 결과와 독립 평가가
연결되어야 한다.

## 검증과 재현

```sh
node scripts/agent_cloud_research.mjs check
node scripts/agent_cloud_research.mjs query user-core
node scripts/agent_cloud_research.mjs query growth-evidence
node scripts/agent_cloud_research.mjs query rebalance-evidence
node scripts/agent_cloud_research.mjs query limits
node scripts/agent_cloud_research.mjs query unrun-evaluations
node scripts/agent_cloud_research.mjs query research-links
```

기존 sibling `HSWM/src/hswm/effect-runtime/dist`와 그 의존성을 사용한다. 다른 checkout은
`--hswm-checkout PATH`로 지정한다. 별도 graph DB나 원격 질의 endpoint를 추가하지 않았다.

2026-10-17 실행 결과: source bytes MATCH, native schema/admission/journal replay PASS,
RDF 469,812 bytes, SHACL PASS, 여섯 SPARQL 질문의 정확한 답 일치. native projection은
`writeBack: FORBIDDEN`이다. 새 [테스트 6개](../tests/test_agent_cloud_research.mjs)가 통과했다.
출처 변경·발화 변조·권위 상승·역할 오류·가짜 실험 성공·원격 질의·journal 변조·출력 덮어쓰기를
거절하며, 별도 프로세스에서 저장 번들을 재생했다. 이 검사는 과제 효용 실험을 대신하지 않는다.

실제 보존 번들은 `.local/agent-cloud-research/native-v1/`이다. 해당 디렉터리에 대한
새 프로세스의 `replay`도 `persistedReplay: PASS`를 반환했다.

```sh
proxmox-scratch run omc-research-tests --max-bytes 67108864 -- \
  node --max-old-space-size=512 --test tests/test_agent_cloud_research.mjs

# 새 디렉터리만 생성하며 이미 있는 번들은 덮어쓰지 않는다.
node scripts/agent_cloud_research.mjs export --output-dir .local/agent-cloud-research/native-v1
node scripts/agent_cloud_research.mjs replay --output-dir .local/agent-cloud-research/native-v1

# 원문 캐시가 없는 checkout에서 사용한다. 서버 원문이 바뀌면 자동 재핀하지 않고 실패한다.
proxmox-scratch run omc-research-hydrate --max-bytes 67108864 -- \
  python3 scripts/hydrate_agent_cloud_research.py
```

캐시는 `.local/agent-cloud-research/sources/`에 있으며 Git에 원문 PDF/HTML을 넣지 않는다.
graph 정본의 URL·판본·바이트 수·SHA-256이 취득 근거다. 원문 변경 시 기존 핀을 보존한
후속 연구 판본으로 다룬다. native bundle 역시 명령으로 재생성하는 로컬 산출물이다.

## 연구 소유와 현재 범위

기존 `infrastructure-orchestration` WHAT_IS/HOW_TO 쌍을 재사용한다.
[요청 파일](../../THE_GREAT_FLOW/data/research-organization/omc-agent-cloud-20261017/request.json)의
`placement.basis`에 검색·재사용·분리 근거를 기록했다. 소유 워크플로 ID는
`omc-agent-cloud-20261017`이며 아래 명령으로 기록 상태를 조회한다.

2026-10-17 12:47:32 UTC 원장 상태는 **COMPLETE**다. WHAT_IS 소유 모듈 커밋은
`d22fec267e428c313d65caad8e1911716192ea82`, HOW_TO는
`09b7bf3e331c6da531465121d353002ae859c4c4`다. 원본 바이트가 검증됐으며 기존 연구 쌍과
소유 그래프·USL·대시보드를 갱신했다. 외부 remote push나 공유 KG 정전 등록은 수행하지 않았다.

```sh
cd ../THE_GREAT_FLOW
python3 scripts/research_workflow.py report --work-id omc-agent-cloud-20261017
```

현재 구축 범위는 **로컬 native HSWM 연구 내용·출처·역할·질의·저장·재생**이다.
전체 autonomous code-generation cloud, HOH live 연결, 기기 간 자원 이동, 같은 예산에서의
품질 향상, 경제 플라이휠 효과는 이번 연구에서 실행한 실험이 아니다.
