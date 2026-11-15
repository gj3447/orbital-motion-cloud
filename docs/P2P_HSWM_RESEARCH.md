# P2P로 옮긴 HSWM 연구 상태의 보존과 검증

2026-10-18 · SECONDARY_AI · 기존 HSWM에 기반한 입운구 후속 연구.

이후 [실측 연구](P2P_HSWM_MEASUREMENTS.md)에서 실제 개인망 전송, NFS/tmpfs의 반복 비용, native 분기 충돌, peer 교체, LLM 32회와 W holdout을 측정했다. 아래 미실행 상태는 이 최초 판본의 기록이며 후속 결과와 구분한다.

질문은 **“전송이 끝난 연구 상태가, 수신 측에서도 같은 원문·판본·관계 역할과 질의 결과를 가지는가?”**다. 앞선 [P2P 전송](P2P_TRANSPORT.md)을 기존 [오픈소스 검증 HSWM](OPENSOURCE_VALIDATION.md)에 연결한다. 다음 단계의 여러 작성자 병합이나 학습 효과와 구분해, 검증 가능한 상태 전달부터 시험한다.

## 기존 구조와 문헌에서 확인한 것 — WHAT_IS

HSWM 정본의 목표는 지속적인 token-native living harness/world model과 outcome에 결속된 다음 행동의 변화다. 각 승인 원자는 schema에 상대적인 책임 owner를 갖는다. 이 owner는 저장 위치·저자·실행 허가와 같은 역할이 아니다. 이 연구는 **상태의 출처·판본·역할을 보존해 다음 수신 검증에 사용**하는 좁은 경로를 다룬다. HSWM을 단순 파일 저장소로 정의하거나 전체 인지·학습 효과를 주장하지 않는다. 기준은 [HSWM 헌법](../../HSWM/docs/canon/HSWM_CONSTITUTION_2026-08-20.md) §2–4이며, 혼합 권위 문서의 AI 형식화를 사용자 직접 발화로 등록하지 않는다.

| 1차 근거 | 확인한 메커니즘 | 이 연구에 적용할 때의 한계 |
|---|---|---|
| Sanjuán·Pöyhtäri·Teixeira·Psaras, [Merkle-CRDTs](https://arxiv.org/html/2004.00107v1), 2020, arXiv:2004.00107v1 §III–VI | content-addressed DAG와 전파를 분리하고, 누락된 인과 이력을 회수한다. payload의 수렴에는 해당 CRDT의 조건이 필요하다. | 이번 실험은 불변 snapshot 전달이다. Merkle-CRDT 병합이나 악의적 다중 작성자 수렴을 재현한 것은 아니다. |
| Kleppmann, [Making CRDTs Byzantine Fault Tolerant](https://martin.kleppmann.com/papers/bft-crdt-papoc22.pdf), PaPoC 2022, DOI 10.1145/3517209.3524042, §2.3–3.4 | sequence/version vector만으로는 equivocation을 막지 못한다. hash graph에 더해 결정적인 update 유효성 판단과 올바른 replica 사이 통신 가정이 필요하다. | hash가 맞는 새 데이터도 적용 계약을 위반할 수 있다. 이 논문의 SEC 결과를 권한·잔고·자원 예약의 안전성으로 확대하지 않는다. |
| [IPFS Content Identifiers](https://docs.ipfs.tech/concepts/content-addressing/), “CIDs are not file hashes” | CID는 codec·블록 구조를 포함하며 통상 파일 전체 SHA-256과 같지 않다. | 현재 입운구는 파일 바이트의 SHA-256을 pin한다. 이를 IPFS CID나 의미적 ID로 부르지 않는다. |

원문 URL·판본·읽은 절·SHA-256은 [연구 그래프](../graph/p2p-hswm-research.json)에 고정한다. Merkle-CRDTs/IPFS는 이번에 읽고 고정한 원문이고, Kleppmann PDF는 앞선 P2P 자료 카탈로그의 동일 바이트를 재사용한다.

현재 HSWM 연구 exporter는 content/schema/state/genesis/tail/envelopes/RDF를 저장한다. 기존 replay는 원문을 원래 OMC checkout에서 읽었다. 따라서 export 파일만 다른 기기에 복사하면 원문이 없는 환경에서는 검증을 끝낼 수 없다. 이번에는 `replay --source-root`를 추가해 **수신된 원문 묶음만 읽도록** 지정한다. native kernel은 로컬의 신뢰하는 기존 runtime을 사용한다.

## 실험과 수신 경로 — HOW_TO

입력은 새 장난감 그래프가 아니라 기존 `graph/opensource-validation.json`의 **48개 원자, 원문 파일 32개, 정확한 답이 선언된 SPARQL 질의 7개**다. 원래 모델과 이전 연구 결과를 변경하지 않는다.

1. 기존 native kernel로 원본을 admit하고 journal/RDF와 원문 목록을 export한다.
2. 표준 ZIP 하나에 native bundle 9개 파일과 원문 32개 파일을 담는다. 원문 UID와 상대 경로는 그대로 유지한다.
3. 별도 libp2p 프로세스가 허용한 수신자에게 전달한다. 새 수신 경로에서 크기·SHA-256과 peer ID를 검사한다.
4. 선택한 **content model digest**를 별도로 확인한다. 전체 파일 목록과 크기를 확인한 후 새 디렉터리에만 해제한다.
5. 수신 원문만으로 native journal replay, 원문 pin, OMC 권위·관계 역할 규칙, RDF, SHACL과 7개 질의의 정확한 답을 다시 검사한다.

ZIP은 4 MiB, 압축 해제 합계는 8 MiB, 멤버는 128개로 제한한다. 중복 파일명·상위 경로 탈출·symlink·누락·추가 파일을 거부한다. 받은 스크립트 원문을 실행하지 않으며, receiver는 설치된 로컬 validator를 사용한다. 이 코드는 [연구용 harness](../scripts/p2p_hswm_probe.py)이며 자동 live 게시 도구가 아니다.

실험마다 정상 또는 변형한 archive의 hash를 새로 pin한다. 그러므로 **잘못된 내용도 바이트 전송 검사를 통과하도록** 하여 상위 검사의 필요성을 분리한다. 권위·역할 변형 사례는 변경된 content digest도 시험 입력으로 지정한다. 반대로 `unselected-model` 사례는 원래 content digest를 유지한다. 공격자가 신뢰된 hash를 몰래 바꿀 수 있다는 가정이나 암호 해독 실험이 아니다.

## 관측 결과

실행 결과는 [관측 원자료](../records/2026-10-18/p2p-hswm/observation.json)를 직접 읽는 HSWM OBSERVATION 원자로 연결한다. `result=PASS`는 미리 정한 검사 기대와 일치했다는 뜻이며, 실제 수신 판단은 `observedOutcome`으로 따로 기록한다. 각 사례는 1회이며 지연 수치는 진단 관측일 뿐 성능 비교나 신뢰구간이 아니다.

<!-- measured-results -->
| 입력 사례 | 전송 바이트 검증 | 수신 상태 판단 | 실제 판정 위치 |
|---|---|---|---|
| 정상 snapshot | 통과 | 수용 | 48원자 journal replay, 원문 32파일, SHACL과 정확한 질의 답 7개 |
| 원문 1바이트 변형, 크기 유지 | 통과 | 거부 | 원문 SHA-256 pin 검증 |
| 원문 하나 누락 | 통과 | 거부 | ZIP의 예상 원문 목록 검사 |
| journal envelope의 owner 변형 | 통과 | 거부 | native journal binding의 `ENVELOPE_INVALID` |
| AI FINDING을 USER_PRIMARY로 변경 | 통과 | 거부 | OMC 연구 내용의 권위 검사 |
| 관계 참여자 역할 순서 교환 | 통과 | 거부 | OMC 역할 계약 검사 |
| 선택하지 않은 content model | 통과 | 거부 | 수신 전에 정한 model digest |

정상 archive는 **188,833바이트**였고, 포함한 원문은 **334,821바이트**다. 압축된 41개 파일을 한 blob으로 옮겼다. 이 압축률을 큰 실제 workload의 대역폭 절감으로 일반화하지 않는다. 정상 수신의 native RDF는 462,423바이트이며 journal replay는 원래 revision 1과 동일했다.

이 결과는 단순 파일 체크섬만 확인하는 기준에서는 일곱 입력이 모두 “전달 완료”지만, 선택·출처·journal·권위·역할을 확인하면 유효한 연구 상태 하나만 받아들였다는 차이를 보여준다. archive 목록·모델 선택은 Python harness, 출처·권위·역할은 기존 OMC validator, envelope binding은 HSWM native kernel이 담당했다. 모든 거부를 native kernel의 단독 성과로 세지 않는다.

## HSWM에 반영하는 피드백

후속 연구 그래프는 **35원자**다: SOURCE 8, REQUIREMENT 1, FINDING 3, COMPONENT 3, EVALUATION 3, OBSERVATION 7, RELATION 10. 실제 전송한 이전 48원자 상태와, 그 실험에서 배운 내용을 담은 이 후속 35원자 상태는 별도 판본이다. 2026-10-18 10:33:30 UTC 원관측을 소비해 native admission·journal·416,614바이트 RDF·SHACL·정확한 질의 답 6개와 새 프로세스 재생을 확인했다. 기존 연구 회귀를 포함한 Node 테스트 13개, archive 및 staging Python 테스트 14개가 통과했다.

이번 연구의 출처·사용자 요구·문헌 해석·구현 경계·실제 관측·미실행 후속 평가를 기존 canonical atom v2와 역할 관계로 분리한다. shared live HSWM/Neo4j에 게시하지 않으며 native projection은 `writeBack: FORBIDDEN`이다. 국소 연구 상태가 다음 질의의 문맥으로 실제 사용되는지를 exact-answer 검사와 새 프로세스 replay로 확인한다.

다음 설계에서 유지할 조건은 **전송 hash와 선택한 의미 모델 판본을 함께 지정하고, 수신된 출처와 native journal을 검증한 뒤에만 활용**하는 것이다. 다음 연구는 다중 작성자·fork·중복/역전 전달·권한 철회 시 어느 판본을 활성화할지로 좁힌다. 전송 계층이 병합 정책이나 실행 권한을 결정하도록 하지 않는다.

이 연구는 동일 예산에서의 LLM 답변 품질, learned W/disposition, outcome 기반 학습, WAN/NAT, Byzantine 다중 작성자 수렴을 측정하지 않았다. 그 효과 평가는 `NOT_RUN`으로 유지한다. 해당 실험을 시작할 때는 같은 원문·과제·모델·예산의 기준선과 실제 read-set, 독립 평가, 다음 행동의 변화를 연결해야 한다.

## 재현

```sh
python3 -m unittest tests.test_p2p_hswm_probe
proxmox-scratch run omc-p2p-hswm-probe --timeout 300 --max-bytes 67108864 -- \
  python3 scripts/p2p_hswm_probe.py --out .local/p2p-hswm/new-observation.json
node scripts/agent_cloud_research.mjs check --model graph/p2p-hswm-research.json
node scripts/agent_cloud_research.mjs query observed-outcomes --model graph/p2p-hswm-research.json
node scripts/agent_cloud_research.mjs query remaining-work --model graph/p2p-hswm-research.json
```

재현 출력은 새 파일에 쓰며 고정된 원관측을 덮어쓰지 않는다. 관측에는 native runtime의 checkout commit과 실제 로드한 모듈 hash, Node/Python 버전, 전송 바이너리 hash, 원본 모델과 runner hash를 남긴다. 기존 runtime과 수신 입력이 실행 중 바뀌면 결과를 거부한다. 원문 cache가 없으면 기존 [hydrator](../scripts/hydrate_agent_cloud_research.py)에 `--model graph/p2p-hswm-research.json`을 넘겨 공개 URL 원문을 동일 hash로 복구한다. sibling HSWM 헌법은 기록된 원소유 판본에서만 복원한다.

기존 `infrastructure-orchestration` WHAT_IS/HOW_TO 쌍에 후속 작업으로 누적한다. 이름이 유사한 `hswm-state-abstraction`·`hswm-incremental-computation`은 각각 상태 충분성·증분 계산을 다루므로, 이번 입운구 전송 및 수신 admission 연구와 합치지 않는다.

소유 연구 workflow `omc-p2p-hswm-20261018`는 **2026-10-18 10:39:59 UTC에 COMPLETE**로 등록됐으며 소유 그래프 갱신을 마쳤다. [등록 요청](../../THE_GREAT_FLOW/data/research-organization/omc-p2p-hswm-20261018/request.json)에 재사용·분리 근거를 보존한다. [WHAT_IS 원문](../../THE_GREAT_FLOW/data/research-organization/omc-p2p-hswm-20261018/WHAT_IS.md)의 소유 모듈 commit은 `ea01d4ddcddd324cdeb71ef9c44f5d54f133c725`, [HOW_TO 원문](../../THE_GREAT_FLOW/data/research-organization/omc-p2p-hswm-20261018/HOW_TO.md)은 `ab16b7781760a3a771a4e8a3914f7357d33ea547`이다. 두 해석 기록의 권위는 `SECONDARY_AI`다. 등록 완료는 연구 정리 상태이며, 미실행 학습·분산 효과 평가의 통과를 뜻하지 않는다.
