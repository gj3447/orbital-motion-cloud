# 비용·기기 신뢰도·MHC 견적·실측 피드백

2026-11-11 후속 수정: 새 결정은 `omc-resource-selection/2`다. 시간 비교의 프로필 신원에서
관측 시각·TTL·가용성만 분리하여 하트비트 갱신 뒤에도 같은 비용 모델의 실측 보정을
재사용한다. 비용·전송 조건·출처 판본·host/offer/task와 입력·실행 문맥이 달라지면 재사용하지
않는다. 원래 계약에 고정된 프로필과 검증된 결과를 함께 확인하며, digest만 있는 구형 표본을
임의로 새 모델에 연결하지 않는다. 신선도와 가용성 검사는 별도로 계속 적용한다.

과거 v1 결정은 v1 계산으로 검증하여 정산 계약 bytes를 보존한다. MHC는 검증된 원래
프로필을 읽은 사본에만 비교 근거를 추가하며 저장된 과거 job을 수정하지 않는다.
공통 비용 어휘·직렬화는 작업 중립 `execution_contract.py`에 있어 일반 선택기 import에
K01 연구 fixture가 필요하지 않다. [검증 결과와 남은 범위](ADVERSARIAL_HARDCODING_AUDIT.md).

2026-11-10 · 구현 설명 SECONDARY_AI. [사용자 지시와 작업 기록](../records/2026-11-10/physical-resource-mhc/README.md).

기존 OMC의 비용 항목·corpus 입력 생성·owner 실행과 MHC 내부 시장을 연결했다.
[resource_selection.py](../scripts/resource_selection.py)가 후보를 계산하고,
[market_alpha.py](../../metahumocoin/tools/market_alpha.py)의 실제 buy/advance가 선택을 소비한다.
선택·견적은 기존 예치 계약의 terms digest에 포함된다. 이전 작업의 검증된 결과와 전체 시간을
같은 시장 상태에서 읽어 다음 선택을 바꾼다. 별도의 실행기·자원 원장·금융 원장을 만들지 않는다.

## 동작과 범위

| 기능 | 현재 동작 |
|---|---|
| 전체 시간 | 기존 transfer/build/queue/execute/verify/rebind에 recovery를 추가. 전송량은 기존 corpus builder의 실제 JSONL bytes이며 input/output 전송률·setup으로 이동 시간을 계산 |
| 신뢰도 | 같은 실행 host·정확한 작업/입력·실행 판본의 VERIFIED_SUCCESS, OWNER_FAILED, VERIFICATION_REJECTED에서 Wilson 95% 하한 계산. 기간·표본 수·근거 ID를 보존 |
| MHC 견적 | 등록된 offer의 가격·단위·계정·cap을 그대로 사용. 선택 당시 후보·정책 판·근거와 선택값을 계약에 고정하고 기존 EVM 예치·검증·지급/환불 경로 사용 |
| 피드백 | 검증된 성공의 전체 완료 시간에서 원래 전체 예측을 뺀 잔차의 중앙값으로 다음 예측 보정. 같은 입력·실행 판·비용 모델 신원에서만 재사용하며, 과거 v1은 원래 profile digest 계약 유지 |

프로필의 비용·전송률·가용성은 **OWNER_DECLARED_ESTIMATE**다. 신선도 검사는 선언 시각/TTL에 대한 검사이며
허위 입력을 물리 실측으로 인증하지 않는다. 프로필에 URI·판본·basis를 요구하고 운영자는 실제 관측에 근거해 작성한다.
현재 프로필은 native 자원 예약이나 RAM/VRAM 한도를 대체하지 않는다. 실행 직전 실제 owner가 admission한다.

비용은 직렬 모델이다. 전송률이 필요한데 UNKNOWN이면 후보를 제외하고 0으로 채우지 않는다.
재시도 예산의 기대 비용은 recovery 항목에 명시한다. 전송·연산이 겹치는 모델이나 자동 최적화 solver는 아직 없다.
목표는 fastest 또는 cheapest이며 가격 상한·완료시간 상한·신뢰도 조건을 먼저 적용한다.
동률은 다른 비용 축, offer ID 순으로 결정한다.

표본이 없으면 UNKNOWN이다. allow_unknown=true는 이 상태의 명시적인 첫 작업을 허용한다.
표본이 생겼지만 min_samples보다 작으면 INSUFFICIENT로 제외한다.
현재 학습 표본은 auto 선택으로 기록된 작업에 한정되므로 첫 구축에서는 min_samples=1을 사용하고
충분한 이력 확보 뒤 높인다. 기준을 높인 뒤 표본이 만료되면 새 정책 판에서 bootstrap 조건을 검토해야 한다.
같은 host의 offer 두 개는 각각 독립 장비로 집계하지 않는다. host:dev-01은 guest이고 물리 host는 별도다.
VM/CT·상위 물리 자원 한도는 기존 owner가 검사하며, 서로 다른 guest의 공통 장애 모델은 추가 과제다. 평판은 해당 작업의 관측 통계이며,
독립적인 물리 고장 확률·악성 참여자의 정직성·임의 AI 답변 품질을 보증하지 않는다.

전체 시간의 범위는 **buy 호출 시작 → 금융 종결을 처음 확인한 호출**이다.
계획·준비·금융 RPC·전송·대기·계산·검증·호출 사이 대기를 포함한다.
boot/time namespace/관측 코드 신원이 바뀌면 시간은 UNKNOWN이며 속도 보정에 쓰지 않는다.
worker 시간이나 금융 시간을 전체 관측에 다시 더하지 않는다. ACK 유실 후 다음 조회까지의 대기는
이 시간에 포함되므로 순수 하드웨어 성능으로 해석하지 않는다.

실행 실패는 실제 run과 종료·반납이 확인될 때만 부정 표본이 된다.
auto 작업의 결과 검증 거절은 환불하고 VERIFICATION_REJECTED로 기록한다.
입장 거절·사용자 취소·미확정 통신·기한 만료를 임의로 기기 실패나 성공으로 바꾸지 않는다.
이미 저장한 operation을 재시도할 때는 정책이 달라져도 기존 선택·금액을 유지한다.

## 실행 계약과 표준 그래프

정본은 기존 private market.json의 계약·작업·관측이다. Python이 선택을 재계산하고 경제·입력·owner
결속을 검증한 뒤 효과를 허용한다. 그 정본을 기존 MHC namespace의 JSON-LD/RDF로 투영한다.
실제 [SHACL](../../metahumocoin/graph/market-alpha.shacl.ttl)과
[SPARQL 소비자](../../metahumocoin/tools/market_graph.mjs)가 같은 ID·출처·판본·역할을 검사한다.

| 관계 | 방향·기수·의미 |
|---|---|
| Job.selection / Job.quote | Job → Selection / Quote, 각각 0..1이며 함께 존재. 기존 수동 작업은 없어도 됨 |
| Selection.candidate / selectedCandidate | Selection → Candidate, 1..32 / 정확히 1. 선택값은 고려한 적격 후보 안에 있어야 함 |
| Selection.policy | Selection → Artifact, 정확히 1. 선택한 정책 판본의 canonical JSON digest |
| Candidate.profile / context | Candidate → Artifact, 각각 1. 추정 입력 판본과 정확한 작업·입력·실행 문맥 |
| Candidate.reliability | Candidate → Reliability, 정확히 1 |
| Reliability.outcomeEvidence | Reliability → Feedback, 0..N. 기간 내 실제 표본; 동일 ID 중복 금지 |
| Candidate.timingEvidence | Candidate → Feedback, 0..N. 전체 시간 보정에 실제 사용한 성공 표본 |
| Quote.provider / candidate / selection / terms | 각 역할의 Account / Candidate / Selection / Artifact를 정확히 1개씩 참조 |
| Job.resourceObservation / Feedback.sourceJob | Job → Feedback, 0..1 / Feedback → Job, 정확히 1. 결과와 생성 작업의 방향을 보존 |
| Feedback.resultEvidence | Feedback → Proof 또는 Artifact, 정확히 1. 성공 검증 또는 실패/검증 거절 근거 |

Selection·Candidate·Reliability는 SECONDARY_AI다. Quote·Feedback은 로컬 실행의 기록이다.
프로필 hash는 추정 선언의 내용 식별자이며 측정의 진실성 증명이 아니다.
기존 PROV-O wasDerivedFrom으로 상태 snapshot 출처를 잇고, 금융 계약은 Python canonical bytes를
별도 보존해 언어 간 부동소수점 JSON 표기가 terms digest를 바꾸지 않게 한다.
원본 snapshot의 설정·근거 전체는 정본에 남으며 RDF는 질의에 필요한 선택 필드의 투영이다.
공유 KG 게시·HSWM 정본 학습·공개 MHC 발행을 수행하지 않는다.

기존 market graph의 jobs/paid/refunds/contributions/boundaries와 함께 다음 질문을 검사한다.

- selection: 어떤 정책 판과 예산으로 어느 offer를 선택했는가?
- costs: 각 후보의 전체 시간·이동 시간·가격과 탈락 이유는 무엇인가?
- reliability: 기기별 표본 수·미확인 상태·성공률 하한은 무엇인가?
- feedback: 어떤 작업의 실제 결과·전체 시간이 관측됐는가?
- feedback_use: 다음 후보의 시간 보정에 어느 이전 작업을 사용했는가?

## 사용

OMC의 기존 위임 명령을 사용한다. private 상태와 데이터 공개 allowlist는 MHC owner의
[시장 운영 계약](../../metahumocoin/docs/MARKET_ALPHA.md)을 따른다.

~~~sh
python3 cli.py market --state /PRIVATE/MARKET configure-selection --policy /PRIVATE/resource-policy.json
python3 cli.py market --state /PRIVATE/MARKET plan --task research-corpus-audit/v1 --source docs/OMC_OPERATING_PRINCIPLE.md --cap 20
python3 cli.py market --state /PRIVATE/MARKET buy physical-1 --offer auto --task research-corpus-audit/v1 --source docs/OMC_OPERATING_PRINCIPLE.md --cap 20
python3 cli.py market --state /PRIVATE/MARKET advance physical-1
python3 cli.py market --state /PRIVATE/MARKET graph
~~~

plan은 자금·계산 효과가 없다. buy부터 기존 ALPHA_LOCAL_ONLY 예치가 발생하며 advance는 한 단계만 진행한다.
새 state는 기존 init을 먼저 사용한다. 기존 state는 모든 금융 종결·자원 반납 후 owner의 upgrade가 필요하다.
초기 구현에서는 활성 state를 변경하지 않았다. 후속 사용자 지시로 아래 운영 적용을 수행했다.
등록된 source bytes가 바뀌면 기존 데이터 allowlist가 계속 거절한다.

아래는 **합성 형식 예시**다. observed_at_epoch=0은 의도적으로 오래되어 plan에서 제외된다.
실제 관측·추정 근거와 시각·비용을 넣어야 한다. AI 토큰의 공급자별 서비스나 새 GPU 작업은
해당 owner에 실행 계약·offer를 등록한 뒤 같은 선택 구조로 연결할 후속 범위다.

~~~json
{
  "schema": "omc-resource-policy/1",
  "uid": "omc:policy:physical-resource",
  "revision": 1,
  "objective": "fastest",
  "allow_unknown": true,
  "min_samples": 1,
  "min_success_lower_bound": 0.1,
  "history_ttl_seconds": 3600,
  "history_limit": 32,
  "max_total_ms": 60000,
  "profiles": [{
    "offer": "docs-a",
    "host": "host:dev-01",
    "task": "research-corpus-audit/v1",
    "observed_at_epoch": 0,
    "ttl_seconds": 300,
    "available": true,
    "costs_ms": {"build": 0, "queue": 1000, "execute": 1000, "verify": 100, "rebind": 2000, "recovery": 0},
    "transfer": {"input_local": true, "input_bytes_per_second": null, "output_bytes": 4096, "output_bytes_per_second": 1000000, "setup_ms": 10},
    "source": {"authority": "OWNER_DECLARED_ESTIMATE", "uri": "owner:measurement-reference", "revision": "replace-with-observed-revision", "basis": "Replace synthetic values with scoped evidence"}
  }]
}
~~~

## 검증과 남은 범위

~~~sh
# OMC
python3 -B -m unittest tests.test_resource_selection -v
# MHC
python3 -B -m unittest discover -s tools -p test_market_selection.py -v
python3 -B -m unittest discover -s tools -p test_market_alpha.py -v
node --test --test-concurrency=1 tools/test_market_graph.mjs tools/test_market_resource_graph.mjs
~~~

비용에 따른 선택 역전, 예산·신뢰도·stale 거절, 잘못된 결과의 환불, 중복/ACK 유실,
재로딩 뒤 피드백 소비, source drift, 시계 변경과 RDF의 잘못된 타입·권위·출처·기수를 검사한다.
정산/owner fault fixture와 실제 RDF 검증을 구별한다. 두 등록 작업의 전체 왕복 계측은 아래에 연결했다.
다양한 입력·장비에 대한 모델 교정, 자동 프로필 갱신, 공개망 독립 운영자, 실제 MHC 자산·전체 최적성·
일반 LLM 토큰 offer는 별도 남은 범위다.

<a id="operational-20261110"></a>
## 2026-11-10 운영 적용과 스트레스 검증

사용자의 운영 적용·하드 스트레스 요청에 따라 기존 기본 state
`~/.local/state/metahumocoin/market-alpha-v2`를 owner upgrade로 갱신했다.
기존 계약·잔액·증거를 보존했고, 원래 허용한 헌법 파일의 최신 검토 bytes만 자료 정책에 반영했다.
허용 문서 종류나 목적지·작업 범위를 넓히지 않았다.

현재 정책은 `omc:policy:operational-resource-20261110`, revision 3이다.
동일 작업의 기한·신뢰도 조건을 충족하는 후보 중 비용을 우선한다.
docs-a/b는 같은 실행 host의 같은 실행 계약이므로 작은 왕복 시간 변동만으로 더 비싼 offer를
선호하는 것을 기본 정책으로 삼지 않았다. fastest 비교·피드백 경로도 실제 후속 작업에서 확인했다.
이 선택 변경이 속도 향상을 입증한 것은 아니다.

운영 프로필은 관측부터 3,600초 동안 유효하며 revision 3의 만료는
**2026-11-10 11:25:12 UTC**다. `market refresh-selection`은 이 배포의 operation-profile family에 한해
기존 검증 결과를 새 baseline에 반영하고 실제 owner 가용성을 재관측해 다음 판을 발행한다.
원본 계측과 갱신 근거는 private state의 resource-profile-sources에 내용 hash로 보존한다.
이 명령은 계산이나 자금을 집행하지 않으며, 자동 갱신 daemon이나 stale 우회 기능은 아니다.
다른 형식의 비용 모델은 명시적인 configure-selection/재계측을 사용한다.

~~~sh
# 이번에 배포한 기본 정책을 현재 장비 관측으로 갱신한다.
python3 cli.py market refresh-selection
~~~

초기 모델의 근거는 같은 11,699-byte 입력에 대한 실제 로컬 corpus 작업 44.904초와
Jetson gzip 작업 48.819초의 전체 조정기 관측이다.
build는 buy/예치 호출 구간, 로컬 execute는 owner 호출·검증·정산 구간을 포함한다.
Jetson의 input rate는 gzip·전송·검증·정산을 포함한 **정확한 payload의 전체 owner 왕복 처리량**이다.
순수 NIC 대역폭은 미측정이며, 별도 항목의 0은 그 비용이 측정한 구간에 이미 포함돼 있어 추가하지 않는다는 뜻이다.
재시도·다른 입력에 대한 추가 회복 비용을 실제 0으로 관측했다는 뜻이 아니다.
이 프로필을 물리 링크 capacity admission이나 임의 크기의 전송 성능으로 일반화하지 않는다.

실제 auto 로컬 작업은 45,309ms, auto Jetson 작업은 47,916ms로 완료·지급·반납됐다.
새 프로세스의 plan이 그 관측을 읽었고, 이어진 실제 작업의 계약에도 이전 작업 ID가 시간 보정 근거로 고정됐다.
적립한 provider-a 잔액으로 provider-b의 다음 작업을 구매하는 경로도 같은 auto 계약으로 이어 확인했다.
원문 결과·정산·반납·다음 사용은 [작업 기록](../records/2026-11-10/physical-resource-mhc/README.md#operational-request)에서 추적한다.

운영 중 찾은 문제는 다음처럼 처리했다.

- Orca PTY의 cgroup 관측이 worker의 app.slice 조상을 포함하지 않아 로컬 실행이 거절됐다.
  [MHC 조정기](../../metahumocoin/tools/market_service.py)가 필요한 실행 명령을 같은 app.slice의
  별도 transient service에서 호출한다. 실제 1GiB/swap 0/CPU 100%/TasksMax 96/5분/KillMode를 읽어 확인했다.
  기존 app.slice·managed caller는 원래 제한 안에 남으며, broker의 RAM·CPU·조상 검사와 다른 서비스는 그대로다.
- Windows 테스트 bundle의 JSON 계약을 text mode로 만들면 CRLF 때문에 원본 hash가 달라졌다.
  테스트 계약을 정확한 bytes로 복원했다. 원래 hash 검사나 native owner 정책을 바꾸지 않았다.
- 다중 이전 작업의 SPARQL binding이 예상과 다른 순서로 도착하는 경우가 있었다.
  모든 값·근거를 유지한 채 질의별 출력 정렬을 고정하고, 시간순과 이름순이 다른 여러 이력의 회귀를 추가했다.

스트레스 결과는 **4개 worker·512MiB 명시적 메모리 부하에서 80,000개 결정 사례와 80,000개 변조 거절**이다.
개인 Windows native Job Object의 1GiB/CPU 50% 경계에서 113.515초, peak job memory 609,275,904 bytes,
종료 후 남은 프로세스 0개였다. 같은 실행에서 총 22개 검사로 메모리 거절·시간 제한·취소·임시 파일 경합도 확인했다.
별도의 작은 실제 EVM 장애 검사에서는 예치 checkpoint 직후 SIGKILL, 같은 작업 재시작,
8개 동시 호출, 중복 지급 방지, 위조 결과 환불을 통과했다. 이 금융 장애 검사의 계산 제공자는 fixture다.
실제 장비 계산은 위 운영 canary와 구분한다.

Proxmox의 첫 전체 부하 요청은 memory-reserve admission으로 시작되지 않아 개인 Windows owner에서 부하를 검사했다.
이후 자원 여유가 회복된 새 관측에서 같은 관리 실행기가 admission했고,
run f79b3dd878f54e2683de1bec9ccb3334가 Linux 8,000 사례·8,000 변조와 같은 EVM 강제종료·동시성 검사를
35.509초에 통과했다. 실제 managed cgroup·CPU affinity 2개·RAM 1GiB·swap 0과 최종 exit 0,
자기 memory scratch 반환을 확인했다. 호스트 보호 기준이나 다른 작업 예약을 바꾸지 않았다.
호스트 전체 OOM, 모든 GPU·디스크의 한계 부하, 장기간 soak, 공개 코인 네트워크를 검증한 결과는 아니다.

~~~sh
# 등록된 개인 Windows owner용 명시적 소스 bundle 생성; 이 명령 자체는 실행하지 않는다.
python3 scripts/resource_stress_bundle.py --out .local/windows-resource-stress.json
python3 cli.py launch run python-unittest-bundle --on windows-metahumo --memory 1G \
  --input .local/windows-resource-stress.json --id NEW_UNIQUE_STRESS_ID

# 로컬 관리 실행이 admission될 때 사용할 전체 부하·금융 장애 묶음
proxmox-scratch run omc-resource-hard-stress --timeout 600 --wait-seconds 600 \
  --max-bytes 134217728 --ram-bytes 1073741824 --memory-bytes 67108864 -- \
  python3 -B scripts/resource_stress.py --workers 4 --cases-per-worker 2000 --pressure-mib 64
~~~

<a id="followup-20261111"></a>
## 2026-11-11 GPU·장시간 운영 후속 검증

이 검증은 개인 Windows의 RTX 3070 Ti와 별도 내부 시험 원장
`~/.local/state/metahumocoin/soak-20261111`을 사용한다. 기존 운영 지갑은 재초기화하지 않았다.
GPU는 기존 allocator 4GiB·장비 여유 2GiB, Windows Job RAM 8GiB 안에서 실행한다.
60분 요청의 일회용 catalog timeout은 3,900초이며 native owner의 기존 7,200초 최대값 안이다.
기본 catalog·owner 정책·전력·클럭·팬 설정은 바꾸지 않았다.

GPU 시험은 4,096×4,096 FP32 행렬 연산, CPU double 기준과의 부분 결과 대조,
전체 출력의 유한성, GPU buffer 전체의 순환 패턴, CPU/GPU 역전파 결과를 검사한다.
두 종류의 한도 초과 할당 거절과 그 뒤 정상 연산 복구도 요구한다.
`gpu-hour-20261111`은 **PASS**다. 실제 부하 3,600.078초 동안 GEMM 340,624회와
독립 결과·메모리·역전파 검사 60회를 수행했다. 10초 간격 관측의 사용률 중앙값은 100%,
최고 온도는 73°C, 온도에 따른 일시 정지는 0회였다. 단일 초과 할당과 누적 초과 할당을 모두 거절했다.
peak allocated는 4,085,591,040 bytes, peak reserved는 4,211,081,216 bytes로 allocator 4GiB 안이다.
작업 tensor가 모두 해제되고 allocator가 워밍업 baseline 17,039,360 bytes로 정확히 돌아왔다.
native 실행 3,603.344초·최고 Job memory 6,716,170,240 bytes·exit 0·잔여 프로세스 0을 확인했다.
종료 후 owner는 busy=false, GPU 사용률 0%, 장비 사용 메모리 122,683,392 bytes였다.
원본 입력 SHA-256과 stdout SHA-256을 영수증에 대조했고 owner 정책 hash도 시작 전과 같았다.
별도 합성 관측에서는 과열·다른 UUID·VRAM 여유 부족·NaN의 네 반례를 거절했다.

사전 실행에서 RAM 4GiB 요청은 GPU 여유 6.70GiB가 있어도 buffer 할당에 실패했다.
기존 owner가 허용하는 RAM 8GiB 요청에서 동일 GPU 한도 내 부하가 통과했다.
또한 PyTorch 내부 작업 공간 17,039,360 bytes를 누수로 오인하던 검사를 수정했다.
동일 연산을 먼저 워밍업해 baseline을 측정하고, 작업 tensor의 weak reference 해제와
allocator가 그 baseline으로 정확히 복귀하는지를 함께 확인한다. 실패한 두 사전 실행도 보존했다.

**60분 무중단 시장 시험은 미통과다.** 관리형 run
`bc70a8dd0114448bafd7286a0b1719b7`은 1,806.455초에 신규 선택 BLOCKED로 종료했다.
그 전에 실제 계산 6건·적립금 재사용·실행 전 전액 환불·중복 지급 방지·31회 원장 재읽기와
각 완료 시 RDF/SHACL/SPARQL 검증이 통과했다. 프로필 TTL을 이 시험 원장에서만 120초로 두어
실제 만료에 의한 차단을 7회 확인했다. 계산은 5분 간격이며 GPU 연속 부하와 구별한다.

01:35 UTC PVE 커널 로그의 두 OOM은 `CONSTRAINT_MEMCG`,
`browser-tools-playwright.service`의 Chromium이었다. CT307와 PVE의 집계 OOM 카운터 증가로
native owner가 `CT307_OOM_OBSERVED`·`PVE_KERNEL_OOM_OBSERVED`를 반환했다.
새 주문 `soak-06`은 예치 전에 거절됐고, 기존 작업의 자금·반납 상태는 정상으로 보존됐다.
격리된 다른 서비스의 OOM도 이 보수적인 공통 admission에 영향을 주는 경계를 확인했다.
브라우저 서비스나 OOM 보호 정책을 변경하지 않았다.

기존 건강 관측 구간이 회복된 뒤 managed run `df41083d06974ecaa9564207dfa7fcc1`에서
같은 원장·같은 미생성 주문 ID로 계산·지급·중복 거절·그래프 검증을 통과했다.
이는 **1건의 복구 검증 PASS**이며 앞선 무중단 시험의 실패를 대체하지 않는다.
최종 실제 계산 7건 모두 native owner에서 동일 run ID, 예약 해제, 종료 확인을 다시 읽었다.
시험 잔액은 requester 60 / provider-a 4 / provider-b 36 / escrow 0, 총량 100, 체인 영수증 33개다.
두 Linux 실행은 각각 RAM 1GiB/swap 0의 관리 scope를 사용했고 종료됐다.

재현 코드는 [GPU 입력 생성기](../scripts/gpu_soak_bundle.py),
[GPU payload](../scripts/gpu_soak_workload.py), [시장 soak](../../metahumocoin/tools/market_soak.py)다.
시장 시험은 새 private state만 허용하며, 실패 원장을 삭제하거나 초기화해 통과로 바꾸지 않는다.

~~~sh
# 생성만 수행. 정확한 장비 UUID는 등록 owner의 현재 관측으로 확인한다.
python3 scripts/gpu_soak_bundle.py --out .local/gpu-soak-input.json \
  --device-uuid GPU-19153cdd-ee00-c6b3-326e-43dd96755d01 --seconds 3600
# 60분 실행에는 기존 owner 상한 내의 일회용 catalog timeout 3900초를 사용한다.
# 기본 600초 catalog로는 60분 검증을 수행할 수 없다.

# MHC checkout에서 실행. POLICY는 현재 배포 family의 만료된 관측을 보존한 JSON이다.
proxmox-scratch run mhc-operational-soak --timeout 4500 --wait-seconds 600 \
  --max-bytes 134217728 --ram-bytes 1073741824 -- \
  python3 -B tools/market_soak.py --state /PRIVATE/NEW-SOAK-STATE --policy /PRIVATE/POLICY.json
~~~

원본 GPU 입력·출력·영수증은 `.local/gpu-soak-20261111/`에 있다.
시장 결과의 단일 요약은 managed artifact
`052ef1d536472d069f21/runs/mhc-operational-soak-bc70a8dd0114448bafd7286a0b1719b7/artifacts/summary.json`이며,
실패 원인·원본 커널 발췌·별도 복구 결과·native 최종 되읽기를 함께 보존한다.
공개 MHC 발행, 일반 LLM token offer, 장비 전체 VRAM quota, 24시간 무중단 운용은 이 시험의 통과 범위가 아니다.

정적 검사도 아키텍처 SHACL·정확한 9개 질의·원천 39개와 개발 계획의 8개 질의를 통과했다.
이번 기록 변경의 참조 pin을 반영했고, 연구 owner의 `8bbbc02`→`23bfaee` 공통 잠금 함수 전환
차이를 확인한 뒤 해당 코드 참조만 갱신했다. 운영 안내의 오래된 content pin도 현재 bytes에 맞췄다.
이는 파일·구조 검증이며 그 안내에 적힌 모든 과거 운영 사건의 재검증은 아니다.
등록된 운영 health endpoint 8개가 HEALTHY였으며, 두 Linux 시험의 lease와 실행 프로세스는 남지 않았다.

### OOM 원인 수정 후 확인 — 2026-11-11 04:42 UTC

후속 사용자 요청으로 브라우저 도구 owner인 ORCA_SETTING에서 원인을 수정했다.
Chromium 본체의 별도 systemd scope 이동을 막고, 같은 제한 안의 프로세스 그룹·자식 회수,
메모리 압박 사전 종료와 브라우저/context 입장을 연결했다. Playwright는 운영 적용 및
실제 UI·새 Codex 연결 검증을 통과했다. Chrome DevTools도 사용자 승인 후 05:13 UTC 운영 재시작을
완료했다. 운영 endpoint의 클릭·입력·reload·성능 trace와 새 Codex 32개 도구 discovery/read가
run `3dcd483b59324566802e7f143a22a837`에서 통과했다. 기존 대화의 MCP 재접속, 실제 browser
프로세스 9개의 owner cgroup 유지·진단 browser 종료, 적용 후 OOM 0을 확인했다.
[현재 배포 상태와 원본 근거](../../ORCA_SETTING/STATUS.md#browser-guard-20261111),
[설정·재현 방법](../../ORCA_SETTING/docs/BROWSER_TOOLS.md)을 따른다.

압박 시험은 peak 1,093,677,056 bytes에서 해당 브라우저만 정리하고 kernel OOM 증가 0,
같은 client 복구와 12회 열기/닫기를 확인했다. 계산 owner의 OOM 보호는 변경하지 않았다.
managed run `6c28781073454b28b1510f9f17ac612e`에서는 기존 시험 원장의
`soak-guard-fixed-01`이 실제 계산·정산·반납·중복 지급 방지·그래프 검증을 통과했다.
owner job은 `job-250340dc3db545ca805bd2b61ea4fde2`, 관측 잔액은 54/4/42, 예치 0,
총량 100, 영수증 37개다. 이는 수정 후 **1건의 canary**이며 앞선 60분 무중단 FAIL을
새로운 60분 PASS로 바꾸지 않는다.

<a id="postfix-hour-20261111"></a>
### 수정 후 60분 시장 연속성 재시험 — 2026-11-11 09:11 UTC

사용자의 후속 재시험 요청에 따라 기존 실패 원장과 운영 지갑을 보존하고,
별도 `~/.local/state/metahumocoin/soak-fixed-20261111-v3`에서 원래 시장 연속성 기준을 검사했다.
**08:11:53–09:11:57 UTC, 실제 3,603.470초 PASS**이며 관리 실행도 09:11:58 UTC exit 0으로 끝났다.
run은 `b8a83d32e88044b29be1a8992d540663`이다. RAM 1GiB/swap 0, 임시 저장 128MiB,
최대 4,500초의 기존 관리 경로 안에서 실행했고 계산 owner의 admission은 변경하지 않았다.

| 검사 | 실제 결과 |
|---|---|
| native 계산 → 결과 검증 → 정산 → 반납 | 5분 간격 12건, 모두 완료 |
| 만료 관측 차단 → fresh 관측 갱신 | 12회, 실제 TTL 경과 사용 |
| 적립금 재사용·중복 지급 방지 | 통과; 성공 후 중복 advance가 거래를 추가하지 않음 |
| 실행 전 취소·전액 환불 | 통과; 취소 주문은 native 실행 없음 |
| 원장 재읽기 | 새 Python/Anvil 호출 62회, 불일치 없음 |
| 최종 잔액·총량 | requester 30 / provider-a 4 / provider-b 66 / escrow 0, 총량 100 |
| 체인 영수증 | 53개 |
| 최종 그래프 | SHACL·10개 정확한 질의 PASS, 현재 state bytes와 source hash 일치 |
| 브라우저 서비스 관찰 | 두 서비스의 InvocationID·MainPID 유지, 재시작 증가 0 |
| 브라우저 cgroup OOM 관찰 | 두 서비스의 oom·oom_kill·oom_group_kill 증가 모두 0 |
| 종료 후 native 되읽기 | 12개의 서로 다른 owner job 모두 SUCCEEDED·예약 해제·종료 확인 |

이는 **시장 작업의 60분 연속성과 브라우저 서비스 프로세스/OOM 관찰**의 통과다.
최대 처리량 시험이나 모든 브라우저 UI 요청의 무중단 성공을 뜻하지 않는다.
`--browser-monitor-only`는 다른 작업의 브라우저 세션을 열거나 닫지 않고, 실제 실행 판·한도·
프로세스 신원·OOM 카운터를 관찰한다. 다른 서비스나 작업을 종료하지 않았으며 자기 managed lease는 반납됐다.

추가 UI 검사를 함께 실행한 앞선 두 시도의 실패도 보존했다.
`dde87bce23b84e1d95b65a3f97973f9a`는 6.132초에 Playwright의 정상 점유 거절
`BROWSER_CAPACITY_BUSY`로 끝났고 계산은 시작하지 않았다.
`020f6faf827e48cbb445c056c5644c29`는 계산 1건 완료 후 310.032초에 Chrome의
`Protocol error (Target.setDiscoverTargets): Target closed`로 중단됐다.
그 시점에도 관찰한 OOM·서비스 재시작 증가는 없었다. 후자의 직접 원인은 확정하지 않았으며,
이 UI 호출의 실패를 성공으로 집계하지 않는다. 추가 UI 검사와 원래 시장 시험을 분리한 판본이 위 최종 실행이다.

단일 결과 요약은 managed artifact
`052ef1d536472d069f21/runs/mhc-operational-soak-fixed-b8a83d32e88044b29be1a8992d540663/artifacts/summary.json`이다.
실행 중 event log, 입력 source hash·boot/monotonic 시각, 서비스 전후 관찰,
마지막 native 되읽기와 최종 state/graph hash를 연결한다. 과거 FAIL 기록은 그대로 남긴다.

~~~sh
# MHC checkout에서, 기존 원장을 덮지 않는 새 private state와 해당 배포 family의 정책 JSON 사용
proxmox-scratch run mhc-operational-soak-fixed --timeout 4500 --wait-seconds 600 \
  --max-bytes 134217728 --ram-bytes 1073741824 -- \
  python3 -B tools/market_soak.py --state /PRIVATE/NEW-SOAK-STATE \
  --policy /PRIVATE/EXPIRED-POLICY.json --browser-monitor-only
~~~
