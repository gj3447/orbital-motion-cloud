# 물리 자원·데이터 이동·기기 신뢰도·MHC에 관한 사용자 지시

2026-11-10 현재 대화에서 받은 지시다. 다음 OMC 설계·구현 작업자가 아래 원문을 읽고
운영 요구사항의 근거를 확인하도록 이 기록 한 곳에 보존한다.

<a id="user-source"></a>
## 사용자 원문 — USER_PRIMARY

> 입운구의 컴퓨팅 자원과, 그 메모리와 , 디스크와, ai 토큰은 느슨한 결합이면서 하드웨어 현실 우주를 이해하고 있어서 속도가 그 이동속도를 계산해서? 데이터 이동속도라 해야하냐 그리고 그 해당 기기의 신뢰도도 계산해서 그 완전 최적화 되야해 뭔말인지 이해가 되지 ㅇㅇ? 그리고 그 게 그 가상화폐 기반 mhc 기반으로 되야하는거야 메타휴모코인 ㅇㅇ. 해당 내용 박아줘봐

## 적용 — SECONDARY_AI

요구의 핵심은 **컴퓨팅·메모리·디스크·AI 토큰의 느슨한 결합, 물리 하드웨어와 데이터 이동
속도·비용의 인식, 기기 신뢰도 계산, 이를 함께 반영하는 최적화, MHC(메타휴모코인) 기반 경제**다.
사용자의 “완전 최적화”는 달성할 방향으로 보존한다. 아래 문서의 측정 항목과 판단 기준은
이를 구현 작업에서 읽도록 풀어 쓴 AI 해석이며 최적 성능을 달성했다는 관측이 아니다.

- [운영 헌법 제3조·제6조](../../../docs/OMC_CONSTITUTION.md): 물리 조건·신뢰도를 반영한 자원 배치와 MHC 경제 원칙.
- [기술 운영 기준 10절](../../../docs/OMC_OPERATING_MODEL.md#physical-resource-mhc): 배치·이동·신뢰도·자원 계량·정산 연결에서 읽을 요구사항.
- [자원 기여와 공동 지능](../../../docs/RESOURCE_CREDIT_AND_SHARED_INTELLIGENCE.md#physical-resource-mhc): 기존 기여→코인→지식 이용 흐름과 이번 지시의 연결.

이번 작업은 사용자 지시의 보존과 기존 운영 문구의 보강이다. 새 연구 성과나 런타임 배포,
신뢰도 계산기의 구현, MHC 발행·결제 실행으로 집계하지 않는다. 후속 구현에서는 같은 작업의
시간·비용·품질·실패 및 복구 결과로 배치 판단을 검증하고 다음 선택에 반영한다.

<a id="research-request"></a>
## 후속 조사 요청 — USER_PRIMARY

> 해당 내용 어케구현하면 좋을지 인터넷 전방위적으로 논문이나 그 오픈소스 내용좀 찾아줘봐봐 ㄱㄱ

## 조사 결과 — SECONDARY_AI

[구현 연구](../../../docs/PHYSICAL_RESOURCE_MHC_RESEARCH.md)에 1차 논문·기술보고서 11편과
관련 오픈소스 15개의 고정 commit, 공식 문서, 기존 OMC/MHC 코드 연결과 단계별 비교 실험을 정리했다.
새 벤치마크·배포·실제 MHC 지급은 수행하지 않았다. 원문·설계·이전 구현 보고를 구별한다.
기존 infrastructure-orchestration HOW_TO 홈과 MHC 안정화 주제를 조회해 재사용/경계를 확인했다.
연구 허브의 boot는 registry 크기가 1 MiB 문맥 상한을 넘어 PARTIAL이었다. 소유 CLI의
list/show와 전문 저장소 원문 조회로 조사·배치 판단을 이어갔으며 이 부분을 정상 boot로 보고하지 않는다.

조사 문서의 로컬 링크 131개, 저장소 판본 15개, 변경한 guide 해시, 사용자 요청 원문과 diff를 확인했다.
허브에는 [고정할 HOW_TO 원문](../../../../THE_GREAT_FLOW/data/research-organization/omc-physical-resource-mhc-20261110/HOW_TO.md)과
[기존 홈에 누적할 요청](../../../../THE_GREAT_FLOW/data/research-organization/omc-physical-resource-mhc-20261110/request.json)을 준비했다.
관리형 apply는 선행 대기열 때문에 30초 admission 대기 후 exit 125로 종료됐고 **명령은 시작되지 않았다**.
후속 blockers 조회에도 memory-reserve가 남아 있었다. 원장 등록·분류·owner graph 갱신은 미완료다.
다른 작업의 예약이나 자원 정책을 변경하지 않았으며 아래 같은 요청으로 재개할 수 있다.

```sh
cd /home/lagyeongjun/CD/THE_GREAT_FLOW
proxmox-scratch run omc-physical-resource-research --timeout 600 --wait-seconds 30 \
  --max-bytes 268435456 --ram-bytes 1073741824 -- \
  python3 scripts/research_workflow.py apply \
  --request data/research-organization/omc-physical-resource-mhc-20261110/request.json
```

apply가 COMPLETE로 끝나면 기존 RESEARCH_CLASSIFICATION 규약대로 design/system/method 주석과
execution/effect NOT_EVALUATED를 추가하고 render/check와 해당 work-id의 report를 확인한다.

<a id="implementation-request"></a>
## 네 가지 연결의 구현 요청 — USER_PRIMARY

> ㅇㅇ 네가지 붙여서 표준그래프 엔지니어링으로 구축좀 해줘봐 일단 ㅇㅇ

## 구현 연결 — SECONDARY_AI

[구현·실행 계약](../../../docs/RESOURCE_SELECTION.md)에 비용·신뢰도·MHC 견적·실측 피드백의
코드·CLI·관계·출처·검사 범위를 연결했다. 조사 당시의 TEST_CREDIT bridge보다 후속인
MHC 내부 시장의 기존 offer/owner/로컬 EVM 계약/JSON-LD 그래프를 확인하고 그 경로를 확장했다.
OMC가 배치 판단을, MHC가 계약·자금·검증·정산을 계속 소유한다. 실행·정산 fault fixture와
실제 RDF/SHACL/SPARQL 검증을 구분하며, 운용 state·회사 장비·공개 MHC 정책은 바꾸지 않는다.

검증: OMC 선택기 12개, MHC 선택·기존 시장·launch 36개, 기존/확장 RDF 그래프 32개로
총 80개 검사가 통과했다. 통제된 예시에서 첫 선택 docs-a의 완료 시간 10,000ms를 저장하고,
새 소비자가 재로딩한 다음 선택이 docs-b로 바뀌며 이전 작업 ID를 근거로 반환하는 것을 확인했다.
시간·실행·정산은 fault fixture이고 실제 성능 개선을 뜻하지 않는다. 실제 RDF 엔진의
SHACL·SPARQL 결과, 기존 아키텍처 9개 질의와 source pin 32개, content/graph inventory도 통과했다.
실측 프로필 교정·실운영 수용과 새 AI 토큰 서비스 offer는 후속 범위다.

<a id="operational-request"></a>
## 운영 적용·스트레스 요청 — USER_PRIMARY

> 운영 적용좀 해줘봐봐 ㅇㅇ 그리고 하드 스트레스 테스트 진행해줘봐

## 운영 적용 결과 — SECONDARY_AI

기본 MHC 내부 시장을 현재 코드로 upgrade하고 승인된 헌법 파일의 최신 bytes를 같은 목적지 범위에 등록했다.
기존 잔액·과거 계약·원장을 보존했다. 현재 모델은 실제 11,699-byte 입력의 조정기 전체 왕복 관측에 근거한
OWNER_DECLARED_ESTIMATE이며 순수 NIC 대역폭·분리된 모든 phase의 실측으로 확대하지 않는다.
정책 UID는 omc:policy:operational-resource-20261110, 현재 revision 3, 기한·신뢰도 조건 안의 비용 우선이다.
TTL은 3,600초이며 이번 관측 판의 만료는 2026-11-10 11:25:12 UTC다. 자동 연장 daemon은 없다.
명시적 refresh-selection은 만료된 정책의 역사적 예측을 실행 허가로 사용하지 않고,
검증된 피드백을 새 baseline에 보존한 뒤 실제 owner 가용성을 재관측한다. resource-policy3-live-20261110은
갱신된 판을 실제로 소비해 실행·지급·반납됐다.

실제 auto 작업 resource-auto-local-20261110 / resource-auto-edge-20261110은
COMPLETED·SUCCEEDED·반납 CONFIRMED였다. resource-auto-followup-20261110은
이전 로컬 작업을 timing_evidence로 계약에 고정한 뒤 실제 실행·정산했다.
resource-auto-reuse-20261110은 추가 발행 없이 provider-a가 적립 잔액으로 provider-b 작업을 구매했다.
기존 실제 owner는 resource-observe.service의 WorkingDirectory인 METAHUMOTONIC_DASHBOARD checkout이다.
별도 THE_GREAT_FLOW 진단 cache를 실제 실행 원장이나 최신 운영 관측으로 사용하지 않았다.

Orca PTY와 worker app.slice가 다른 데서 생긴 RUNNER_ANCESTRY_UNOBSERVED는
제한된 MHC coordinator로 해결했다. 실제 unit의 1GiB/swap 0/CPU 100%/96 tasks/5분과
worker 조상 경로를 확인했으며 admission 검사·호스트 예산은 바꾸지 않았다.
초기 로컬 시도는 취소·환불했고, 수동 조회가 늦어진 두 번째 시도의 deadline 환불과 실제 종료도 보존했다.
완료한 이 작업의 Jetson unit 3개는 기존 retire로 반환했고 자료·증거는 남겼다.

Windows native run resource-hard-stress-20261110: 4 worker, 512MiB 메모리 부하,
80,000 결정 사례 및 80,000 변조 거절, 총 22개 검사 PASS.
Job Object 1GiB/CPU 50%, 113.515초, peak 609,275,904 bytes, active_processes_after=0.
메모리 초과 거절·시간 제한·정확한 취소·임시 파일 경합도 같은 실행에서 확인했다.
첫 resource-stress-20261110은 계약 JSON의 CRLF 변환으로 실패했다. 기대 hash를 바꾸지 않고
write_bytes로 원본 bytes를 보존한 후 8,000-case pilot과 위 80,000-case 실행이 통과했다.

작은 금융 장애 회귀는 실제 로컬 EVM에서 예치 checkpoint 후 SIGKILL·동일 ID 복구,
동시 호출 8개(잠금 거절 7개), 중복 지급 추가 거래 0, 위조 결과 환불을 확인했다.
이 단계의 계산 owner는 fault fixture다. 실제 장비 실행은 위 live 작업들이 근거다.
Proxmox 전체 부하는 memory-reserve/FIFO admission 대기 종료(exit 125)로 시작되지 않았다.
해당 원장·한도·다른 대기 작업을 바꾸지 않고, 등록된 개인 Windows owner에 계산 부하를 배치했다.
후속 관측에서 여유가 회복되자 같은 Proxmox managed 경로로 run f79b3dd878f54e2683de1bec9ccb3334가
admission됐다. 8,000 결정·8,000 변조와 실제 EVM 강제종료·재시작·동시성·환불 검사가 PASS,
작업 35.509초·최종 exit 0·RAM 1GiB/swap 0·CPU affinity [0,1]·자기 tmpfs 반환을 확인했다.
근거는 managed artifact의 resource-stress.json과 같은 run의 native receipt다.

실제 다중 이력 그래프에서 feedback_use 행 순서가 예상과 달라 검사가 실패한 것도 고쳤다.
값이나 근거를 제거하지 않고 명시적인 질의별 출력 순서를 적용했으며, 시간순과 이름순이 다른
여러 이전 작업을 포함한 회귀를 추가했다. 거래·결과·자원 반납에는 변화가 없다.

재현 소스는 scripts/resource_stress.py, scripts/resource_stress_cases.py,
scripts/resource_stress_bundle.py와 MHC tools/test_market_service.py다.
OMC의 ignored .local/resource-rollout-20261110/에는 calibration.json, resource-policy-v2.json,
operational-canary.json, followup.json, reuse.json, financial-faults.json을 유지한다.
native Windows 입력·stdout·stderr·반납 근거는 .local/launch/runs/resource-hard-stress-20261110/에 있다.
운영 입력·기록을 새 Git 스냅샷으로 중복 커밋하지 않는다.

최종 재조회: 기본 시장 총량 100, requester 12 / provider-a 40 / provider-b 48 / escrow 0,
미완료 작업 0, revision 3 프로필 FRESH였다. 실제 auto 계약은 6건이며 갱신된 판의 실행도 포함한다.
운영 그래프의 10개 질문과 6개 feedback_use 행이 전체 기대값과 일치했다.
현재 코드의 회귀 90개(OMC 12, MHC Python 43, Node/RDF/EVM 35), source pin·문서·graph inventory 검사가 통과했다.
자기 managed lease·대기 요청과 실행 중 MHC coordinator는 남지 않았고 Windows native 잔여 프로세스도 0이다.

## 2026-11-11 후속 검증 요청 — USER_PRIMARY

> 미검증인거 검증좀 해줘봐봐

## 후속 관측 — SECONDARY_AI

GPU allocator 한도와 60분 연속 부하, 별도 ALPHA 원장의 장시간 반복을 검사했다.
시장 무중단 시험은 1,806.455초에 다른 Chromium 서비스 OOM을 관측한 공통 admission으로
중단됐다. 6건의 실제 계산과 환불이 완료된 상태였고 새 예치는 없었다.
기존 보호 조건이 회복된 뒤 같은 원장에서 1건의 계산·정산·반납 복구를 확인했다.
무중단 FAIL과 복구 PASS는 별도 결과다. [최신 검증 결과](../../../docs/RESOURCE_SELECTION.md#followup-20261111)에
원본 근거·재현 소스·GPU 종료 판정·남은 범위를 모아 둔다.
