# 입운구를 위한 P2P 블록체인 논문과 오픈소스 조사

입운구의 **여러 기기 연결, 데이터 공유, 자원 배치, 계산 기여 확인, 크레딧 정산**에 필요한 기술을 비교한다. 우선순위는 연결과 작업 실행의 신뢰성을 확보하고, 정산의 신뢰 모델에 맞춰 원장 기술을 선택하는 것이다. 블록체인은 이 구성 중 공유 정산 상태를 다루는 선택지이며, 네트워크 연결이나 계산 결과 검증까지 자동으로 해결하지 않는다.

조사일: **2026-10-18**. 분류: **WHAT_IS / SECONDARY_AI**. 논문 15편, 공개 저장소 26개와 관련 공식 사양을 검토했다. 논문 주장, 고정 커밋의 코드 관찰, 입운구 적용 판단을 구분한다. 실제 배포·성능 비교는 이번 조사에 포함하지 않았다. 적용 설계는 [입운구 통합안](P2P_OMC_INTEGRATION.md)에 있다.

## 1. 필요한 기술을 기능별로 보기

| 계층 | 해결할 질문 | 핵심 알고리즘·프로토콜 | 구현 후보 |
|---|---|---|---|
| 연결·발견 | NAT 뒤 기기를 어떻게 찾고 연결할까? | QUIC, Kademlia DHT, DCUtR, relay | libp2p, iroh |
| 상태 전파 | 작업 광고·노드 변화를 어떻게 알릴까? | GossipSub, SWIM, TTL, anti-entropy | libp2p, Hivemind; 서명 이벤트 비교에 Nostr |
| 데이터 전달 | 모델·입력·결과의 동일성을 어떻게 확인할까? | content addressing, Merkle DAG, 검증 가능한 스트리밍 | Kubo, Helia, iroh-blobs |
| 동시 수정 | 연결이 끊긴 동안 생긴 변경을 어떻게 합칠까? | CRDT, causal history, hash graph | Automerge, Yjs, Yrs |
| 자원 배치 | 어느 기기에 데이터·작업을 놓을까? | CRUSH, dominant resource fairness, 비용 기반 경로 선택 | Ceph, Petals, Bacalhau |
| 연산 공유 | 기여자의 CPU·GPU를 어떻게 작업에 연결할까? | task scheduling, model pipeline, decentralized averaging | Golem, Akash, Petals, Hivemind |
| 검증·계량 | 계산·저장·가용성 중 무엇을 증명할까? | 재실행, task verifier, zkVM, PoRep/PoSt | RISC Zero, SP1, Lotus |
| 합의·정산 | 잔고·임대·중복 청구의 최종 상태를 누가 결정할까? | Raft, BFT, 계약 escrow, payment channel | CometBFT, Cosmos SDK, OpenZeppelin, LND |

이 표의 계층 구분과 후보 우선순위는 입운구 목적에 맞춘 분석이다. 각 프로젝트가 이 전체 구조를 제공한다는 뜻은 아니다.

## 2. 먼저 읽을 논문 15편

모든 논문의 정확한 제목·저자·연도·PDF 주소·바이트 해시와 확인한 판본은 [자료 카탈로그](../records/2026-10-18/p2p-blockchain/catalog.json)의 `papers`에 있다. 아래의 적용 포인트는 AI 해석이다.

| ID | 논문과 저자·발표연도 | 원문에서 볼 곳과 핵심 내용 | 입운구에 연결할 질문 |
|---|---|---|---|
| P01 | [Kademlia][P01] — Maymounkov·Mazières, 2002 | §2.1–2.3. XOR 거리, k-bucket, 병렬 노드 조회 | 작업·데이터 제공자 찾기. DHT 자체는 전문 검색이나 최적 기기 선택기가 아니다. |
| P02 | [SWIM][P02] — Das·Gupta·Motivala, 2002 | failure detection와 dissemination, suspicion 절. 무작위 직접·간접 탐침과 전파 분리 | 일시적 지연과 노드 이탈 구분. 탐침 실패를 곧바로 부정 기여 판정으로 사용하지 않기. |
| P03 | [GossipSub][P03] — Vyzovitis 외, 2020 | mesh, lazy gossip, peer scoring. 전체 메시지 전달과 메시지 ID 교환을 결합 | 자원 광고·작업 이벤트 전파. 논문의 공격 실험 결과는 해당 설정에 한정된다. |
| P04 | [IPFS Content Addressed Versioned P2P File System][P04] — Benet, 2014 | §3. content addressing, Merkle DAG, routing, block exchange | 모델·입력·결과를 위치와 분리해 식별. 당시 설계와 현재 Kubo 구현은 구별해야 한다. |
| P05 | [Conflict-free Replicated Data Types][P05] — Preguiça·Baquero·Shapiro, 2018 | state-based / operation-based synchronization | 문서·도구 목록의 병합 규칙 선택. 수렴과 잔고 보존은 다른 성질이다. |
| P06 | [Byzantine Eventual Consistency][P06] — Kleppmann·Howard, 2020 | Theorem 3.1, Byzantine causal broadcast와 복제 알고리즘 | 임의 수 악성 노드에서도 보존 가능한 불변식의 범위. I-confluence가 핵심 조건이다. |
| P07 | [Making CRDTs Byzantine Fault Tolerant][P07] — Kleppmann, 2022 | §2.3–2.4, §3.1–3.4. hash graph, update ID, 유효성 검사 | 일반 CRDT를 공개 비신뢰망에 노출하기 전에 필요한 강화 사항. |
| P08 | [Bitcoin A Peer-to-Peer Electronic Cash System][P08] — Nakamoto, 2008 | §2–6, §11. 이중지불, PoW, 누적 작업과 공격 확률 | 불신 참여자 사이 공유 지출 이력의 문제를 이해. 해시 퍼즐은 유용한 AI 계산의 증명이 아니다. |
| P09 | [In Search of an Understandable Consensus Algorithm][P09] — Ongaro·Ousterhout, 2014 | §5–6. leader election, log replication, safety, membership | 신뢰하는 운영자 집단의 예약·크레딧 원장. 임의로 거짓말하는 노드까지 견디는 BFT가 아니다. |
| P10 | [HotStuff BFT Consensus in the Lens of Blockchain][P10] — Yin 외, 2019 | system model, Basic/Chained HotStuff. quorum certificate와 리더 전환 | 독립 운영자 검증망의 합의 비용. 최초 arXiv는 2018, 학회 발표는 2019. |
| P11 | [The Consensus Number of a Cryptocurrency][P11] — Guerraoui 외, 2019 | §2–5와 §6. 단일 소유자 자산 이전, secure broadcast, 다중 소유자 확장 | 전역 총순서를 줄일 수 있는 조건. 일반 스마트계약까지 무합의로 해결한다는 결과가 아니다. |
| P12 | [CRUSH][P12] — Weil·Brandt·Miller·Maltzahn, 2006 | §3.1–3.4, Figure 1. 가중 계층·장애 도메인·배치 규칙 | 동일 입력과 맵으로 복제 위치 계산. 실행 중 GPU 모델 이전의 안전성은 별도 문제다. |
| P13 | [Dominant Resource Fairness][P13] — Ghodsi 외, 2011 | dominant share 정의와 할당 알고리즘 | CPU·RAM 등 여러 자원의 공정 배분. 공정 할당을 코인 가격이나 보상 공식으로 바로 쓰지 않기. |
| P14 | [Distributed Inference and Fine-tuning of Large Language Models Over The Internet][P14] — Borzunov 외, 2023 | §3.2–3.3, §4, Appendix D. 장애 복구형 pipeline와 블록 배치 | Petals의 계층 분산·경로 선택·이탈 복구. 논문 속 offloading 대비 이득을 모든 GPU 환경에 일반화하지 않기. |
| P15 | [Moshpit SGD][P15] — Ryabinin 외, NeurIPS 2021 | §3, Algorithm 1. 변하는 기기 집단의 분산 평균 | 불안정한 기여자 환경에서 학습 동기화. 악성 gradient와 공모 방어는 별도 검토 대상이다. |

추천 읽기 순서: **P01 → P03 → P04 → P05 → P06·P07 → P14 → P12·P13 → P08·P10·P11**. 학습 기여까지 확장할 때 P15를 추가하고, 생존성 관찰·내부 원장을 설계할 때 P02·P09를 함께 읽는다.

## 3. 알고리즘을 구현 관점에서 이해하기

### Kademlia와 NAT 연결

Kademlia는 `d(a,b) = a XOR b`로 키 공간의 거리를 계산한다. 알고 있는 가까운 노드에 병렬 질의하고, 응답으로 얻은 더 가까운 후보를 반복 조회한다. 원 논문의 통상적인 로그 규모 탐색 논의를 실제 WAN 지연·악성 노드가 있는 환경의 보장으로 읽으면 안 된다. DHT 결과는 “그 데이터를 가진다고 광고하는 제공자”이므로 연결 후 실제 데이터와 권한을 확인해야 한다. [P01]

DCUtR은 먼저 relay 연결을 만든 뒤 주소 정보를 교환하고 직접 연결 시점을 조율한다. 직접 연결이 실패하면 relay 비용이 남는다. NAT·방화벽 유형, UDP 허용 여부, relay 위치를 포함해 성공률을 측정해야 한다. 과거 자료의 단일 성공률을 입운구 네트워크의 보장값으로 쓰지 않는다. [libp2p DCUtR](https://libp2p.io/docs/dcutr/)

### GossipSub와 SWIM

GossipSub는 작은 mesh에 본문을 보내고, 다른 연결에는 메시지 ID를 알려 필요한 데이터를 요청하게 한다. scoring과 mesh 교체는 전파 방해를 줄이는 장치다. 메시지 schema·크기·유효기간·발행 권한 검사가 여전히 필요하다. GossipSub 수신은 합의 확정이나 영구 저장을 뜻하지 않는다. [P03], [GossipSub v1.1 사양](https://github.com/libp2p/specs/blob/master/pubsub/gossipsub/gossipsub-v1.1.md)

SWIM은 직접 ping이 실패하면 다른 노드를 통한 간접 확인과 suspicion 단계를 사용한다. 그 결과는 생존성 추정이며 자원 예약의 원자성을 제공하지 않는다. 입운구에서는 오래된 광고를 제외하는 입력으로 사용할 수 있다. [P02]

### Content addressing와 Merkle 구조

바이트·인코딩·해시 방식을 고정한 뒤 콘텐츠 ID를 계산하고 수신한 데이터와 대조한다. Merkle DAG는 하위 콘텐츠 ID를 부모에 포함해 부분 변경과 공유를 추적한다. **해시 일치는 전달된 바이트의 동일성을 확인한다. 그 바이트의 내용이 참인지, 누가 만들었는지, 미래에도 내려받을 수 있는지는 추가 조건이다.** IPFS의 pinning·복제 정책은 가용성을 위한 별도 운영이다. [P04], [IPFS pinning](https://docs.ipfs.tech/how-to/pin-files/)

iroh-blobs는 BLAKE3 기반 검증 스트림과 byte-range 요청을 제공한다. IPFS CID 체계와 같은 식별자로 취급하지 말고 타입·코덱·해시 알고리즘을 보존해야 한다. 근거는 아래 고정 커밋의 README다.

### CRDT와 Byzantine CRDT

State-based CRDT는 부분순서 위 상태와 join 연산을 사용한다. 병합은 교환·결합·멱등 성질을 만족하고 상태 변화는 해당 모델의 단조 조건을 따라야 한다. Operation-based CRDT는 다른 전달·순서·연산 조건을 사용한다. 어느 방식을 골라도 애플리케이션 불변식은 따로 검사해야 한다. [P05]

예를 들어 두 복제본이 각각 “잔고 10에서 7 지출”을 허용하면, 두 지출을 병합한 뒤 총지출은 14다. 이벤트가 완벽하게 수렴해도 초과 지출을 막은 것이 아니다. BEC의 I-confluence 조건은 이런 불변식 충돌을 판별하는 기준을 준다. 악성 노드 수에 대한 강한 결과도 원문의 연결·전달·암호 가정 아래 성립하며, 네트워크 격리·서비스 거부·부정 보상까지 해소하는 말은 아니다. [P06]

BFT-CRDT는 변경을 hash graph로 식별하고 선행 변경·연산 ID·유효성 규칙을 검사한다. **일반 Yjs/Yrs를 사용하거나 이벤트에 서명만 붙였다고 BFT-CRDT 전체 조건을 만족하지 않는다.** 인증과 문서 접근 정책도 따로 필요하다. [P07]

### CRUSH와 자원 공정성

CRUSH는 객체 ID, 배치 규칙, 가중 계층 맵으로 저장 위치를 계산한다. 여러 복제본이 같은 장비나 같은 장애 도메인에 몰리지 않도록 표현할 수 있다. 모든 참여자가 같은 맵 판본을 사용해야 하며, 맵 변경 때 필요한 실제 전송은 별도다. [P12]

DRF의 핵심량은 `dominant_share(i) = max_r(allocation(i,r) / capacity(r))`다. 기본 모델은 지배 자원 점유율을 기준으로 공정성을 맞춘다. GPU 종류별 호환성, 작업별 성능, 네트워크 병목, 이주 비용을 이 식 하나로 해결할 수 없다. 입운구의 이기종 배치에는 공정성 목표와 실행 가능성 검사를 함께 둬야 한다. [P13]

### Petals와 Moshpit

Petals는 연속된 Transformer 블록을 서버에 배치하고 클라이언트가 이를 통과하는 경로를 고른다. 관찰한 `RemoteSequenceManager`는 최소 지연 모드에서 그래프를 만든 뒤 `dijkstar.find_path`를 호출한다. 블록 부재를 검사하며, 지연·처리량 관련 비용을 사용한다. 이는 소스의 정적 관찰이고 입운구 장비에서의 속도 측정이 아니다. [P14], 아래 코드 진입점

Moshpit은 고정된 전역 통신 토폴로지 대신 참여자를 그룹화해 평균을 반복하는 접근이다. 데이터·모델·optimizer 조건과 통신 비용을 맞춰 평가해야 한다. 정직하지만 느리거나 이탈하는 기기와, 의도적으로 잘못된 학습값을 보내는 기기는 다른 위협 모델이다. [P15]

### PoW와 BFT와 자산 이전

Bitcoin식 PoW는 해시 작업을 통해 이력 선택과 참여 가중치를 구성한다. 장부의 유효한 거래 규칙과 충분한 정직 작업량이라는 조건이 함께 필요하다. 유용한 LLM 연산량을 계량하는 알고리즘은 아니다. [P08]

HotStuff의 기본 모델은 `n = 3f + 1`에서 최대 `f` Byzantine 노드를 가정한다. 안전성과 진행성의 조건을 구분하며, 진행성에는 부분 동기성과 올바른 리더 등의 조건이 있다. CometBFT는 별도의 Tendermint 계열 구현으로, HotStuff 구현이라고 부르면 안 된다. CometBFT의 결정은 validator voting power의 **2/3 초과** 서명과 lock/round 규칙을 사용한다. [P10], 아래 CometBFT 고정 사양

단일 소유자 자산 이전에서 전역 consensus를 줄일 수 있다는 P11의 결과는 중요하다. 그러나 Byzantine 구현은 secure broadcast를 전제하며, 그 구현의 참여자·fault 가정이 사라지지 않는다. 다중 소유자 계정·공유 상태·일반 계약은 별도로 분석해야 한다. 단일 writer라는 이름만으로 위조·동일 순번의 상충 지출 문제가 해결되지는 않는다. [P11]

## 4. 오픈소스 26개 비교

아래 이름은 조사 시점의 **정확한 커밋**을 가리킨다. 라이선스는 해당 README·LICENSE 또는 GitHub의 식별 결과를 기록한 것이며, 복수 라이선스·예외 파일·별도 모듈이 있는 경우를 표시했다. 기본 브랜치 커밋은 연구 재현용 핀이고 운영용 안정 릴리스 선정은 별도다.

| 저장소와 고정 판본 | 계층·용도 | 적용 판단 | 라이선스 관찰 |
|---|---|---|---|
| [libp2p/go-libp2p](https://github.com/libp2p/go-libp2p/blob/3c2c902122cb6fae3897f729a3dbb9d4665ae90d/README.md) `3c2c9021` | 연결 · Go 노드의 transport·discovery 조합 | 우선 실험 | MIT |
| [libp2p/rust-libp2p](https://github.com/libp2p/rust-libp2p/blob/2fed78f074af91e0c7440eedd08b8f898ad4a3fe/README.md) `2fed78f0` | 연결 · Rust 네이티브 기여 노드; 필요한 protocol 조합 선택 | 우선 실험 | MIT |
| [libp2p/js-libp2p](https://github.com/libp2p/js-libp2p/blob/9f08ba198a231200813037b602f07a16ac486a95/README.md) `9f08ba19` | 연결 · 브라우저·Node.js 참여; transport별 환경 제약 확인 | 우선 실험 | Apache-2.0 OR MIT |
| [n0-computer/iroh](https://github.com/n0-computer/iroh/blob/c6fba1b1423aa22d827cf54e73495e53fdc29275/README.md) `c6fba1b1` | 연결 · 공개키 기반 QUIC·hole punching·relay; libp2p 대안 | 우선 실험 | Apache-2.0 OR MIT |
| [n0-computer/iroh-blobs](https://github.com/n0-computer/iroh-blobs/blob/a8f5b65d3e4ae0be7d9be7907458b9f1fd56aefa/README.md) `a8f5b65d` | 데이터 · 검증 스트리밍·range fetch; 개발 브랜치 안정성 주의 | 버전 선정 후 실험 | Apache-2.0 OR MIT |
| [ipfs/kubo](https://github.com/ipfs/kubo/blob/833e04a240d8c533509ddaaa3c202b39b0bb3024/README.md) `833e04a2` | 데이터 · Go IPFS daemon; pin·복제·접근 정책은 별도 | 우선 실험 | Apache-2.0 OR MIT |
| [ipfs/helia](https://github.com/ipfs/helia/blob/cba1ed69b4369924790d9eccdb8c9089435f4f20/README.md) `cba1ed69` | 데이터 · TypeScript IPFS 구현; 브라우저·JS 경로 | 우선 실험 | Apache-2.0 OR MIT |
| [automerge/automerge](https://github.com/automerge/automerge/blob/f4b14f0f05c6d39cbf648788a1bed108947792e4/README.md) `f4b14f0f` | 동기화 · JSON 유사 문서·변경 이력·동기화; 자금 원장 대체 아님 | 우선 실험 | MIT |
| [yjs/yjs](https://github.com/yjs/yjs/blob/943d6dd6dcbd0a7bcdc5ea6924cc18402fbf3005/README.md) `943d6dd6` | 동기화 · 공유 데이터·협업 편집; 공개망 인증·검증은 별도 | 우선 실험 | MIT |
| [y-crdt/y-crdt](https://github.com/y-crdt/y-crdt/blob/ac339600c712642e556895426113c3f9c117de39/README.md) `ac339600` | 동기화 · Yjs 계열 Rust 구현 Yrs; 기존 333 연구와 비교 | 우선 실험 | MIT |
| [holochain/holochain](https://github.com/holochain/holochain/blob/81c76e6c9008c7edcc4d3e4a45cbce823e90866e/README.md) `81c76e6c` | 동기화 · agent 중심 P2P 앱 구조 비교; 제한적 production/beta 표기 | 구조 참고 | CAL-1.0 |
| [ceph/ceph](https://github.com/ceph/ceph/blob/ba66a75b7c6421a4fd6d856d63d436603c6a5bfe/README.md) `ba66a75b` | 배치 · CRUSH와 장애 도메인 배치 참고; 전체 Ceph 운영은 큰 범위 | 알고리즘 참고 | 주로 LGPL-2.1/3.0; 파일별 예외 |
| [learning-at-home/hivemind](https://github.com/learning-at-home/hivemind/blob/4bd43b77895019b20d18d81d0d0c1a5ab9a10847/README.md) `4bd43b77` | 연산 · DHT·분산 averaging·MoE; 정산과 악성 학습값 검증은 별도 | 후속 연구 | MIT |
| [bigscience-workshop/petals](https://github.com/bigscience-workshop/petals/blob/22afba627a7eb4fcfe9418c49472c6a51334b8ac/README.md) `22afba62` | 연산 · Transformer 블록 분산·경로 선택; 현재 환경 호환성 재검증 | 알고리즘 참고 | MIT |
| [golemfactory/yagna](https://github.com/golemfactory/yagna/blob/c256fce68c50c141a51d4bd2ca18292e4b006f15/README.md) `c256fce6` | 연산 시장 · requestor/provider·agreement·GLM payment 구조 | 구조 참고 | GPL-3.0 |
| [akash-network/node](https://github.com/akash-network/node/blob/5193e54672e49ef328f67758ef5c91e24990c09a/README.md) `5193e546` | 연산 시장 · 자원 거래·임대의 chain 측 구현 | 구조 참고 | Apache-2.0 |
| [akash-network/provider](https://github.com/akash-network/provider/blob/43ca0b9ac977fe572a344ffb4d9af79096e467d7/README.md) `43ca0b9a` | 연산 시장 · 입찰·배포 lifecycle; Kubernetes 기반 provider | 구조 참고 | Apache-2.0 |
| [bacalhau-project/bacalhau](https://github.com/bacalhau-project/bacalhau/blob/081be5932d3b2326f99380ec8fc0e5c3ad5092e1/README.md) `081be593` | 연산 · 데이터 위치 중심 실행·Docker/WASM interface | 작업 실행 비교 | Apache-2.0; 명시된 예외 확인 |
| [cometbft/cometbft](https://github.com/cometbft/cometbft/blob/882888fc0e6c56a830f1477a0bf9eaaa63e8b3bb/README.md) `882888fc` | 합의 · Tendermint 계열 BFT 상태기계 복제; validator 집합 필요 | 정산 분기 후보 | Apache-2.0 |
| [cosmos/cosmos-sdk](https://github.com/cosmos/cosmos-sdk/blob/7c4de16daec335bc0a2d5970d368d7511f0424aa/README.md) `7c4de16d` | 합의·원장 · app-chain 모듈; enterprise PoA는 별도 source-available 조건 | 정산 분기 후보 | core Apache-2.0; enterprise 별도 |
| [OpenZeppelin/openzeppelin-contracts](https://github.com/OpenZeppelin/openzeppelin-contracts/blob/b04d141ba4fec9b0f970ce4c7746b0a02e50000b/README.md) `b04d141b` | 정산 · 토큰·권한·계약 구성요소; 운영에는 릴리스 태그 선정 | 정산 분기 후보 | MIT |
| [filecoin-project/lotus](https://github.com/filecoin-project/lotus/blob/769e705a658e01754da75112edb72e61bed2c999/README.md) `769e705a` | 저장 증명 · Filecoin node 구현; GPU 계산 증명으로 전용 불가 | 후속 연구 | MIT / Apache-2.0 dual |
| [risc0/risc0](https://github.com/risc0/risc0/blob/3bbcd44d6459b9ef6ac0df3846dc9215514934e8/README.md) `3bbcd44d` | 계산 검증 · zkVM 실행 증명·receipt; 작은 커널부터 비용 측정 | 후속 연구 | Apache-2.0 OR MIT |
| [succinctlabs/sp1](https://github.com/succinctlabs/sp1/blob/02fa30185ecd658174b211d56128b14867ab8e81/README.md) `02fa3018` | 계산 검증 · Rust/RISC-V 프로그램 증명; prover 자원·명제 binding 확인 | 후속 연구 | MIT 및 Apache-2.0 파일 제공 |
| [lightningnetwork/lnd](https://github.com/lightningnetwork/lnd/blob/8f950521bce4132562ab10fb8419acbd69aecc04/README.md) `8f950521` | 정산 · Bitcoin Lightning 채널·결제 구현; MHC 전용이 아님 | 구조 참고 | MIT |
| [nostr-protocol/nips](https://github.com/nostr-protocol/nips/blob/37db639582d857e12468dcccd99b2c7f1d657da9/README.md) `37db6395` | 이벤트 사양 · 서명 이벤트·relay 사양; 계산 실행기 아님, NIP-90 현재 비권장 | 사양 참고 | Public domain 선언 |

### 현재 판본에서 확인된 선택 조건

- **Petals:** GitHub API로 관찰한 기본 브랜치 마지막 커밋은 `2024-08-25`다. 저장소가 archived 상태라는 뜻은 아니며, 현재 모델·PyTorch·CUDA 조합의 호환성은 직접 검증해야 한다. 논문 알고리즘과 routing 소스는 입운구 연구에 유용하다.
- **iroh-blobs:** 조사한 README는 현재 개발 브랜치를 production quality로 보지 않으며 `0.35`를 별도로 안내한다. 이 문구가 모든 최신 릴리스 상태를 대신하지는 않는다. iroh와 blobs의 호환 버전을 함께 선택해야 한다.
- **Holochain:** 조사한 README는 initial beta, limited production use와 진행 중인 보안·프로토콜 강화를 명시한다. 과거 입운구 아카이브의 alpha 표현을 그대로 현재 상태로 재사용하지 않는다.
- **Cosmos SDK:** core의 Apache-2.0과 `enterprise/` 모듈의 별도 조건을 구분한다. 관찰한 enterprise README의 PoA 모듈은 Source Available Evaluation License로 표시되어 있으므로 전체 트리를 하나의 오픈소스 라이선스로 집계하지 않는다.
- **Nostr NIPs:** 프로토콜 문서 저장소이며 실행 가능한 계산망이 아니다. 조사한 목록은 NIP-90 Data Vending Machines를 unrecommended로 표시한다. 이를 신규 작업 시장의 표준으로 바로 채택하지 않는다.
- **OpenZeppelin:** README는 개발 브랜치보다 릴리스 태그 사용을 안내한다. 제공하는 토큰·권한 구성요소를 가져와도 계산 검증·정산 조건 설계는 남는다.

이 항목들은 `catalog.json`의 각 `commit`, `readme_sha256`, `inspected_files`로 판본을 확인할 수 있다. API 호출 제한 때문에 뒤의 6개 저장소는 `git ls-remote`로 커밋과 기본 브랜치를 확인했으며, 확인하지 못한 commit date·archived 메타데이터는 `null`로 남겼다.

## 5. 논문에서 실제 코드로 들어가는 위치

| 대상 | 확인한 파일·기호 | 읽을 이유 |
|---|---|---|
| libp2p | `p2p/protocol/holepunch/holepuncher.go` / `DirectConnect`, `initiateHolePunch` | relay 연결에서 직접 연결을 시도하는 흐름 |
| Automerge | `rust/automerge/src/sync.rs` / `SyncDoc`, `generate_sync_message` | 문서 heads·동기화 상태·왕복 메시지. 파일은 BEC 논문과 reliable in-order stream 가정을 명시한다. |
| Petals | `src/petals/client/routing/sequence_manager.py` / `_make_sequence_with_min_latency` | 블록 서버를 연결하는 비용 그래프와 최단 경로 선택 |
| Petals | `src/petals/server/block_selection.py` / `choose_best_blocks`, `should_choose_other_blocks` | 공급이 부족한 블록 구간과 재배치 판단 |
| Ceph | `src/crush/mapper.c` / `crush_do_rule` | 배치 규칙을 실행하는 CRUSH 구현 진입점 |
| CometBFT | `spec/consensus/consensus.md` / Propose, Prevote, Precommit, Commit | 투표·lock·round 전환의 정확한 조건 |

각 파일의 전체 SHA-256·크기·고정 raw URL은 카탈로그에 있다. 파일 확보와 해당 기호 확인은 완료했으며, 전체 프로젝트 코드 감사나 빌드는 수행하지 않았다.

## 6. 계산 기여를 어떻게 검증할 것인가

| 방식 | 확인 가능한 것 | 해결하지 않는 것 | 입운구의 우선 적용 |
|---|---|---|---|
| 서명된 결과·사용량 기록 | 특정 키가 특정 메시지에 서명했음 | 내용의 진실성, 실제 CPU/GPU 사용량 | 출처·책임 추적의 공통 기반 |
| 콘텐츠 해시·Merkle 증명 | 데이터 동일성·포함 관계 | 계산의 정답·의미·미래 가용성 | 모델·입력·결과 고정 |
| 독립 재실행·task verifier | 정의된 계약에 대한 결과 일치·정답 조건 | 모든 기기의 공모, 검증기 자체의 오류 | 작은 결정론적 작업부터 |
| 표본 검사 | 표본 설계와 가정 아래 오류 탐지 | 검사하지 않은 모든 결과의 정확성 | 검증 비용과 부정 적발률 비교 |
| zkVM | 특정 프로그램·공개 출력에 대한 유효 실행 증명 | 입력 자료의 진실성, 답변의 유용성, 약속한 GPU 사용 | 작은 검증 가능 커널부터 비용 측정 |
| Filecoin PoRep/PoSt | 해당 프로토콜의 복제·지속 저장 증명 | 임의 GPU 계산, 요청마다의 저지연 데이터 제공 | 장기 저장 기여 연구 |

zkVM의 프로그램 ID·입출력 binding을 잘못 설정하면 원하지 않는 명제를 증명할 수 있다. “일부 입력을 비공개로 검증”하는 성질도 외부 계산자가 입력을 보지 못하게 만드는 원격 실행 기밀성과 같지 않다. [RISC Zero 개요](https://dev.risczero.com/api/zkvm/), [SP1 문서](https://docs.succinct.xyz/docs/sp1/introduction)

Filecoin의 PoRep는 초기 복제, PoSt는 지속 저장을 다룬다. 사용자에게 필요한 다운로드 지연·대역폭을 검증하려면 retrieval 측정이 추가로 필요하다. [Filecoin proofs](https://docs.filecoin.io/core-concepts/filecoin-virtual-machine/proofs.md)

## 7. 블록체인 선택은 신뢰 모델에서 시작한다

| 조건 | 비교할 설계 | 비용·가정 |
|---|---|---|
| 동일 운영자 또는 상호 신뢰하는 내부 기기 | transactional ledger, 필요 시 Raft 복제 | 운영자·키 관리 신뢰. 악성 관리자 내성은 별도 |
| 독립된 소수 운영자가 공동 원장 유지 | CometBFT 등 BFT와 명시적 validator 집합 | fault threshold, 키 관리, membership 변경, 장애 중 진행성 |
| 누구나 기여하며 외부에 이전 가능한 크레딧 | 기존 체인 계약·escrow·정산 모듈 | 체인 최종성·수수료·계약·오라클의 가정 |
| 반복되는 소액 관계 | payment/state channel, 배치 정산 | 담보·유동성·분쟁 기간·온라인 감시·해제 절차 |
| 소유자별 객체·병합 가능한 지식 | CRDT / 검증 가능한 per-owner 이력 | 객체별 불변식과 악성 변경 검증. 일반 잔고까지 자동 확장하지 않음 |

State channel은 온체인 계약과 참여자 간 서명된 상태 갱신을 결합한다. 계산 결과가 가치 있다는 판단을 chain이 저절로 수행하지 않으므로, 지급 조건을 검증 가능한 계약으로 만들어야 한다. LND는 Bitcoin Lightning 구현이며 MHC 토큰용 채널 구현으로 바로 대체할 수 없다. [Ethereum state channels](https://ethereum.org/developers/docs/scaling/state-channels/), [LND](https://github.com/lightningnetwork/lnd)

## 8. 기존 입운구 연구와 연결

기존 [자원 기여·공동 지능](RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md), [리밸런서](REBALANCER.md), [네트워크 CHU](NETWORK_CHU.md), [오픈소스 검증 연구](OPENSOURCE_VALIDATION.md)를 재사용한다. 현재 사용자 요청은 P2P·블록체인 관련 자료 수집이며 특정 체인이나 토큰 구현을 확정한 발화로 해석하지 않는다.

과거 `333/PROM_16_REPORT.md`의 무전역합의 방향은 당시 owned-object·single-writer·CRDT 맥락의 분석이다. 이를 입운구 전체의 자원 예약·이중지출 방지에 적용하려면 각 불변식과 fault 모델을 다시 확인해야 한다. 특히 **writer의 신원을 안다는 사실만으로 Byzantine fault나 동시 지출 문제가 없어지지 않는다.** 과거 아카이브는 수정하지 않고 이번 비교를 별도 연구로 둔다.

이번 결과는 **기술별 해결 범위와 실패 조건을 확인한 문헌·소스 조사**다. 다음 결정은 작은 작업을 이용해 libp2p와 iroh의 연결·전송·복구 비용을 비교하는 것이다. 검증·정산·실제 자원 측정은 [후속 통합안](P2P_OMC_INTEGRATION.md)의 단계별 판정 기준으로 이어간다.

## 9. 자료 위치와 재현

- 사람이 읽는 비교: 이 문서와 `P2P_OMC_INTEGRATION.md`.
- 후속 구현자가 판본을 다시 가져올 때 읽는 목록: `records/2026-10-18/p2p-blockchain/catalog.json`.
- 로컬 원문: `.local/p2p-research/` 아래 저장소별 README·선택 파일과 `papers/P01.pdf` 등의 논문. 외부 소스 바이트는 Git에 포함하지 않는다.
- 원문 재확보: 카탈로그 `papers[].url`, 저장소의 `url`·`commit`·`readme_path`, `inspected_files[].url`로 내려받고 기록한 SHA-256과 비교한다. 다른 바이트라면 동일 판본으로 취급하지 않는다.
- 조회 범위: 공개 원논문·공식 사양·공식 저장소. 유료 서비스 신청, 체인 연결, 토큰 거래, 노드 설치는 수행하지 않았다.

원문 확인에는 `research-evidence` 기준과 PDF 텍스트 추출을 사용했다. 출처 수집·해시 검사는 연구의 재현성을 확인하며 성능이나 설계 효능의 증명이 아니다.

[P01]: https://www.scs.stanford.edu/~dm/home/papers/kpos.pdf
[P02]: https://www.cs.cornell.edu/projects/Quicksilver/public_pdfs/SWIM.pdf
[P03]: https://research.protocol.ai/publications/gossipsub-attack-resilient-message-propagation-in-the-filecoin-and-eth2.0-networks/vyzovitis2020a.pdf
[P04]: https://arxiv.org/abs/1407.3561
[P05]: https://arxiv.org/abs/1805.06358
[P06]: https://arxiv.org/abs/2012.00472
[P07]: https://martin.kleppmann.com/papers/bft-crdt-papoc22.pdf
[P08]: https://bitcoin.org/bitcoin.pdf
[P09]: https://raft.github.io/raft.pdf
[P10]: https://arxiv.org/abs/1803.05069
[P11]: https://arxiv.org/abs/1906.05574
[P12]: https://ethanmiller.org/files/pubs/sc06.pdf
[P13]: https://www.usenix.org/events/nsdi11/tech/full_papers/Ghodsi.pdf
[P14]: https://arxiv.org/abs/2312.08361
[P15]: https://arxiv.org/abs/2103.03239
