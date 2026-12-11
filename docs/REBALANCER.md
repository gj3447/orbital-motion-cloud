# OMC 리밸런서

비행기맨 헌법에 따라 배치·판정·도구의 구현 위치를 찾을 때는 [OMC 삼위일체 개발 분류](OMC_TRINITY.md)와 `omc trinity show placement`를 사용한다.

2026-10-16 · SECONDARY_AI · [사용자 원문](../records/2026-10-16/rebalancer-priority/user-verbatim.txt)을
바탕으로 한 설계와 현재 구현 범위. 원문과 이 문서의 해석을 분리한다.

OMC 안에 별도 실행 프로그램을 둔다. CPU·메모리·GPU·통신을 하나의 사용률로
합치지 않고, 각 한계를 지키는 작업 배치를 찾는다. 이동하는 대상은 물리적인
RAM이나 코어가 아니라 작업, 모델, 데이터와 그것들의 실행 할당이다.
표준 그래프와 HSWM의 의미·원문·판본·역할은 소유 프로그램에 남는다.

## 에이전트에서 실행하기

`omc rebalance catalog`는 배치 계획, 실행, 보관, 메모리 회수, 요청 라우팅의 진입점을 JSON으로 반환한다. 체크아웃에서는 `omc` 대신 `python3 cli.py`를 쓴다.

| 에이전트의 요청 | 명령 | 효과 확인 |
|---|---|---|
| 신규 배치 작업을 어디로 보낼까? | `omc launch plan`, `omc launch run` | 등록된 실행기의 가용량과 권한으로 배정하고 작업 ID로 결과를 다시 읽는다. |
| 실행 중인 작업의 배치를 바꿀까? | `omc rebalance plan`, `omc rebalance execute` | CPU·RAM·GPU·통신·등록 디스크를 함께 검사한다. 실행은 등록된 owner adapter의 단일 이동, 예약, 검증, 커밋 또는 롤백으로 진행된다. |
| 등록 자료를 다른 디스크로 옮길 수 있나? | `omc rebalance disk status`, `plan`, `context` | 설치된 storage-tier 소유자가 판단한 대상, 압박, 중단 사유, 마지막 회차와 미완료 거래를 읽는다. |
| 보관 우선순위를 제안하고 실행할까? | `omc rebalance disk submit --proposal FILE`, `omc rebalance disk start` | submit은 일반 보관기의 제안을 저장한다. start는 풀 UUID, 소유자의 미완료 작업과 현재 후보를 대조한다. 일반 보관기와 게스트 보관기에 작업을 요청할 수 있고, 기존 작업은 그 소유자 타이머에서 계속된다. |
| 등록 작업의 메모리를 회수할까? | `omc ops memory status`, `omc ops memory feedback-step` | feedback-step은 기본 관측이며 적용에는 `--apply`와 기존 소유 등록이 필요하다. |
| 서비스의 새 요청을 어느 복제본에 보낼까? | `omc ops route-plan`, `omc ops route-apply`, `omc ops loop` | 동일 서비스·판본의 라이브 신원, 관측 시각과 가중치를 재검사하고 적용한 HAProxy 가중치를 다시 읽는다. |

### 2026년 12월 7일 공유 SSD 리밸런싱 기록

당시 `rebalance disk start`는 항상 일반 보관기를 깨웠다. 04:12 UTC에 일반 보관 자료 73개는 이미 HDD에 있었고, 같은 풀의 HOH 보관기는 기존 작업의 배포 재검증을 기다리고 있었다. 수정한 명령과 타이머는 풀 UUID, 작업 ID, 소유자, 재시도 시각을 기존 HSWM 복구 규칙에 연결한다. 전체 VM의 HDD 이전 시험에서는 동기 쓰기 지연이 허용 범위를 넘었다. 파일별 이전에서는 현재판과 직전 롤백판을 보호하고 완료된 배포 입력을 골랐다. [인역강의 두 이전 시험](https://github.com/gj3447/the-great-flow/blob/6d956d9957676bcefa8b26a23cac067beb81b81a/data/research-organization/omc-cold-deployment-inputs-20261207/HOW_TO.md) · [판단 경로를 적용한 판본](https://github.com/gj3447/orbital-motion-cloud/commit/21dd9f782bcb14cd0a415e6351dbd0c2ef28ea7a)

| 시각 (UTC) | 확인한 사실 |
|---|---|
| 02:08 | VM100에서 네 배치 합계 40개, SSD 원본 할당량 3,387,969,536바이트를 회수했다. 20TB와 4TB에서 각각 복원한 표본 68,329,455바이트의 SHA-256이 일치했다. 마지막 4개는 이 합계에 포함된다. 그 배치 동안 공유 풀은 89.03%에서 89.08%로 올랐고, 후속 표본은 89.16%였다. |
| 04:12 | HSWM 판정은 `RECONCILE_SAME_OPERATION`이었다. 타이머가 별도로 확인한 CT307에는 기존 백업 잠금이 있어 이번 회수는 0건이었다. 배포 식별 해시와 백업 ID가 전후 일치했고 공개 홈페이지는 두 번 모두 HTTP 200을 반환했다. 풀은 90.41%, 80%까지 물리 순회수 부족량은 37.96GiB였다. |
| 05:01 | 04:55 UTC부터 재시도할 수 있었던 같은 HOH 작업은 참조 관계 검증의 읽기 예산을 소진해 `STOPPED_GUARD`로 중단됐다. |
| 07:35 마감 | 배치기는 오래된 소유자 표본을 `STALE`로 보고 `HOLD_UNOBSERVED`를 선택했다. 07:34 물리 표본은 92.87%, 배치기가 보고한 80% 목표까지의 부족량은 50,431,210,712바이트(46.97GiB)였다. CT307의 NFS 백업 임시 경로 소유권 오류도 대기 사유로 남아 있었다. |

그래프의 `recovery_flow.observations`에는 관측 시각, 같은 풀·작업의 식별자, 증거를 읽은 코드 판본, 비공개 원본 영수증의 SHA-256이 있다. 아래 조회는 이 판본에 기록한 이력을 읽는다. 이후 운영 상태는 `omc rebalance disk status`에서 확인한다. 이 회차에서 측정한 회수량의 단위는 SSD 원본 할당 바이트다. RAM 회수량은 측정하지 않았다. [복구 그래프](../graph/omc-trinity.jsonld)

```sh
python3 cli.py trinity show recovery_flow | jq -r '.observations[] | select(.type == "ArchiveObservation") | [.observedAt, .label] | @tsv'
```

### 디스크를 포함한 이동 계획

`disk status`와 `disk plan`의 `dispatch`에서 같은 물리 풀의 부족량, 소유자, 작업 ID와 재시도 시각, 게스트별 백업 대기를 확인한다. `omc trinity recovery`도 같은 `recovery_flow` 판정과 프로그램 SHA-256을 읽는다. 예를 들어 HOH 배포가 바뀌어 진행 중인 보관을 재검증해야 하면 `disk start`는 등록된 소유자 서비스의 정책과 타이머를 확인하고 `SCHEDULED_BY_OWNER`를 반환한다. 완료 여부는 이후의 소유자 영수증과 풀 표본으로 확인한다.

기본 보관기의 후보가 소진되거나 부족량이 남으면 게스트 보관 타이머는 등록된 게스트를 백업 잠금과 볼륨 식별자로 검사한다. 각 게스트에서 나이 순으로 회차 바이트·파일 수 한도에 드는 묶음을 만들고, 물리 목표까지 회수할 수 있는 예상 바이트가 큰 묶음을 먼저 검증한다. 동률이면 전송량이 작은 묶음이 우선이다. 원본 회수량과 물리 풀의 실제 순변화는 따로 기록한다. 진행 중인 영수증, 메모리·I/O 압력, 사본 검증과 원본 잠금 조건이 먼저 적용된다.

HOH가 배포 변경으로 재검증을 예약한 동안에는 물리 풀, 보관 정책 지문, 실행 서버와 저장소 서버의 등록, 두 목적지 UUID를 대조한다. 두 서버가 쓰는 원본 볼륨들을 제외하고 독립적으로 확인된 다른 게스트에서 닫힌 저널 한 개까지 검토한다. 해당 게스트에도 백업 잠금이 있으면 기다린다. 원본 반납 직전에 같은 작업 ID·재시도 시각·정책·게스트·호스트 압력을 다시 읽고, 도중에 조건이 바뀌면 검증된 사본과 미완료 영수증을 보존한다. 이 경우에도 NAS와 물리 호스트의 대역폭은 공유된다.

레지스트리의 `disk_pools`는 물리 풀 UID를 관측을 발행하는 호스트 UID에 연결한다. 작업에는 `disk_growth_bytes`, 각 프로필에는 실제 쓰기 대상 `disk_pool_uid`를 등록한다. 증가량은 다음 결정 구간의 추가 쓰기와 대상 스테이징을 덮는 바이트 상한이다. 기존 점유량이나 예상 삭제량을 더해 여유를 늘리지 않는다. `policy.require_disk_growth: true`이면 모든 작업이 증가량을 명시해야 한다. 쓰기가 없는 작업은 0이다. 같은 풀을 보는 게스트·별칭은 같은 UID를 사용한다. 호스트에 `placement_authority`를 지정할 때는 모든 호스트에 지정한다. DW와 METAHUMO는 서로 다른 값으로 등록하면 이동 후보가 경계를 넘을 수 없다. 이전 단일 소유자 레지스트리는 기존 형식도 지원한다.

```json
{
  "disk_pools": {"shared-ssd": "host:observer", "bulk": "host:observer"},
  "policy": {"require_disk_growth": true},
  "workloads": [{
    "uid": "work:example", "disk_growth_bytes": 1048576,
    "profiles": [{"profile_uid": "profile:bulk", "disk_pool_uid": "bulk"}]
  }]
}
```

위 JSON은 기존 레지스트리에 추가할 필드를 보여 준다. 설치된 실행 카탈로그의 `physical_pool` 등록이 있으면 아래 명령이 기존 호스트 관측에 풀 예산을 결합한다. 기존 예약, 운영 예비량과 메타데이터 압박을 반영하며 원래 표본의 시각·TTL을 보존한다. 다른 저장소 소유자도 같은 의미의 `observations[observer].disk_pools[uid]`에 `pool_uid`, `allocation_state: OWNER_SCHEDULABLE`, `available_growth_bytes`, `observed_at_epoch`, `ttl_seconds`를 발행할 수 있다. 파일시스템 여유만 보고 예약 가능한 바이트를 추정하면 안 된다.

```sh
omc rebalance observe-disks --catalog catalog.json --registry registry.json \
  --observations hosts.json --out observed.json
omc rebalance plan --registry registry.json --state state.json \
  --observations observed.json --out plan.json
omc rebalance execute --registry registry.json --state state.json --plan plan.json \
  --observations observed.json --config owner.json --operation move-001
```

디스크가 필요한 이동에서 소유자는 observe에 `disk_reservation_protocol: 1`을 보고한다. reserve는 대상 물리 풀을 원자적으로 예약하고 원래 writer의 추가 쓰기를 차단한 뒤 `disk_reservation`에 `pool_uid`, `growth_bytes`, `reservation_id`, `source_writes_fenced: true`를 반환한다. verify는 실제 writer가 연 파일을 해당 환경의 마운트와 물리 풀에 대조한 뒤 `disk_write_verification`에 같은 풀·예약 ID와 `verified: true`를 반환한다. SQLite 작업이면 DB와 WAL 등 그 작업이 사용하는 쓰기 경로를 함께 확인한다. 소유자는 rollback에서 원래 상태를 복구해야 한다. 확인이 빠지거나 풀이 다르면 컨트롤러는 commit 전에 중지한다. 이 계약을 지원하는 소유 실행기만 디스크가 포함된 작업 이동을 수락할 수 있다.

### 일반 서비스의 자원 부하에 따른 라우팅

ops 설정의 `routing.mode`를 `resource`로 설정하고 같은 backend의 모든 복제본에 동일한 자원 종류를 등록한다. 아래는 `routing` 값의 예다. 복제본을 추가할 때는 해당 서버의 신원 URL과 시계열 selector를 지정한다.

```json
{
  "mode": "resource", "enabled": false, "backend": "render",
  "socket": "/run/owner/haproxy.sock", "service_uid": "render", "service_revision": "v7",
  "resources": ["cpu", "ram", "disk"],
  "servers": [{
    "id": "worker-a", "identity_url": "http://127.0.0.1:8101/identity",
    "queue_query": "render_queue{worker=\"a\"}",
    "pressure_queries": {
      "cpu": "render_cpu_pressure_ratio{worker=\"a\"}",
      "ram": "render_ram_pressure_ratio{worker=\"a\"}",
      "disk": "render_disk_pressure_ratio{worker=\"a\"}"
    }
  }]
}
```

신원 응답은 등록한 `service_uid`와 `service_revision`을 담는다. 각 자원 지표는 소유자가 정한 한계에 대한 0~1 압박 비율이며 1은 포화다. 큐 길이와 각 시계열의 원본 시각을 확인하고 가장 압박이 큰 자원의 남은 비율로 가중치를 제한한다. 시계열이 없거나 만료되면 가중치 변경을 중지한다. 모든 복제본이 포화면 `HOLD_SATURATED`로 현재 가중치를 유지한다. HAProxy는 기존 1~100 및 회차별 변화 한도를 지키므로 하드 거절과 요청별 자원 예약은 각 서비스 소유자가 집행한다. 모델 큐·KV 캐시를 사용하는 기존 설정은 그대로 읽는다.

## AI가 알아야 하는 것

하드웨어 목록만 읽어서는 최적화할 수 없다. 같은 GPU라도 모델 정밀도, KV 캐시,
배치, 런타임, 메모리 대역폭과 데이터 위치에 따라 결과가 다르다. 입력은 다음
세 가지를 결속해야 한다.

| 입력 | 필요한 내용 | 알 수 없을 때 |
|---|---|---|
| 현재 자원 | 호스트·부팅 ID, 가시 cgroup 한계, CPU 여유, RAM, GPU UUID/MIG, NUMA | 배치 근거로 쓰지 않음 |
| 작업 계약 | UID·판본·owner, CPU/RAM/VRAM 요구량, 호환 런타임, 이동 방식, 데이터 크기 | 해당 이동 제외 |
| 실행·망 관측 | 작업별 실행·대기 시간, 방향별 유효 B/s와 RTT, 시각·TTL·부팅 ID | 0이나 링크 공칭 속도로 대체하지 않음 |

드라이버의 GPU 사용률이나 free VRAM은 owner가 할당을 허가했다는 뜻이 아니다.
GPU 신규 배치는 owner가 `OWNER_ALLOCATABLE`로 제공하는 현재 할당량이 있어야 한다.
CPU와 RAM도 `admission`에 `OWNER_SCHEDULABLE`인 owner 예산이 있어야 신규 배치한다.
짧게 표본화한 CPU idle과 OS의 MemAvailable은 예측·진단 자료이며 스케줄러의 예약 장부를
대체하지 않는다. 기본 관측기만 연결한 상태에서는 이 예산을 임의로 만들어 이동하지 않는다.
UMA에서는 호스트 RAM과 GPU 할당이 같은 물리 메모리를 소비한다. 현재 엔진은
서로 다른 호스트·장치 요구량을 같은 공유 풀에서 차감하며, 겹친 동일 할당의
중복 요구는 owner가 작업 계약에서 제거해야 한다.

## 프로그램 구조

```text
호스트·GPU·망 관측 + owner 작업/하드웨어 등록 + 현재 물리 배치
                              ↓
              자원·호환성·판본·토폴로지 검사
                              ↓
       등록 후보 조합 + 문맥별 실행시간 학습 모델 / AI 후보
                              ↓
           비용 비교·이동 예산·최소 이득·cooldown
                              ↓
           fresh 재검증 → owner 예약·이동·검증
                              ↓
        물리 배치 CAS → 관측 결과 → 다음 예측 갱신
```

AI는 등록된 작업과 실행 프로필을 고른다. 명령, 파일 경로, 자원 한도나 HSWM
수정안을 만들어 실행할 수 없다. 실행 직전 독립 검증기가 새 관측으로 다시 검사하고
owner 실행기가 실제 자원을 예약한다. 관측 숫자를 읽은 것만으로 예약됐다고 하지 않는다.

2026-11-11 [사용자 범위 지시](../records/2026-11-11/core-resource-rebalancing/user-verbatim.txt)는
입운구의 코어를 **컴퓨터 클러스터·인터넷 자원 리밸런싱**으로 지정하고 HOH 제품 작업을
HOH 담당에게 넘긴다. 이 작업의 소비 경로는 자원 관측→배정→소유 실행→검증·회수→다음
선택이다. HOH 검사는 이 경로를 사용하는 작업 사례이며 로그인·게임·화면 기능의 미완료를
OMC 자체의 미완료로 합산하지 않는다. 실행 성공, 장애 복구, 24시간 안정성 수용도 각각 확인한다.

## 연구 근거 그래프와 AI 입력

2026-10-17 추가. [지식 그래프](../graph/rebalance-knowledge.json)는 논문·공식 구현의
근거를 자원 종류 → 설계 기능 → 구현 경로·미구현 공백으로 탐색하게 한다.
[계약](../graph/rebalance-knowledge-contract.json)은 UID, 관계의 domain/range와 개수,
출처, 상태, 실제 질의 답을 검사한다. CPU·메모리·GPU·네트워크별로 필요한 근거를
조회할 수 있다. 코드 파일의 존재는 운영 성능이나 실제 배치 성공의 증거가 아니다.

```bash
python3 cli.py knowledge check
python3 cli.py knowledge query --resource memory
python3 cli.py knowledge query --resource network
python3 cli.py knowledge query --question ai-native-pipeline
python3 cli.py knowledge project
python3 cli.py knowledge proposer-context
```

`knowledge project`의 출력은 USL native adapter의 `nodes` / `relations` 입력이다.
관계 UID·타입과 `from_uid` / `to_uid` 방향을 유지한다. 이미 빌드된 USL checkout으로
다음과 같이 연결을 검사할 수 있다. `omc-owner-local`은 이 로컬 투영의 이름 공간이며
공유 KG에 등록됐다는 뜻이 아니다. 이 명령은 그래프 문맥을 읽으며 locator를 관측하거나
HSWM에 쓰지 않는다.

```bash
umask 077
mkdir -p .local
python3 cli.py knowledge project > .local/rebalance-knowledge-property.json
node ../USL/dist/src/cli.js adapt \
  --graph .local/rebalance-knowledge-property.json \
  --namespace omc.knowledge --kg-source omc-owner-local \
  --operation context --focus omc:knowledge:resource:cpu \
  --target omc:knowledge:feature:conditional-cost --compact
```

출처는 THE_GREAT_FLOW 소유의 WHAT_IS 연구 원문에 SHA-256으로 결속한다. 이 문서는
`SECONDARY_AI` 연구 종합이며, 그래프의 논문·공식 저장소 URI를 통해 원 자료를 구별한다.
2026-10-17 owner workflow `omc-ai-native-design-20261017`가 `COMPLETE`가 됐고,
WHAT_IS `149ba4e4b9b5b6aa9583599510efc8337c3091f5`와 HOW_TO
`94740ad4dfcc8841641d2f706e58ac3c5cf6dab1` managed module commit의 원문 바이트 검증과
native render/check를 마쳤다. coordinator-cost HOW_TO도 별도 기존 요청으로 완료했다.
이 그래프는 OMC 로컬 설계·조회용이며 공유 KG 등록이나 원격 push를 수행하지 않았다.
원문이 바뀌거나 없어지면 검사와 새 AI 입력 생성을 거절하므로, owner 갱신 뒤에는
새 원문을 검토하고 graph의 source pin을 명시적으로 갱신해야 한다.

`scripts/rebalance_broker.py prepare`의 기존 인자에 `--knowledge`를 추가하면,
검사된 그래프에서 최대 1 KiB의 고정 어휘 문맥을 만든다. 그중 평탄한 scalar 요약을
기존 `hardware_summary`로 전달하며, 전체 모델 입력 4 KiB·64-key 한도를 유지한다.
전체 연구 문맥과 출처 pin은 후보 판단의 `context_digest`에 포함된다.
소유 broker의 기존 입력 규격을 사용하므로 별도 owner 배포는 필요하지 않다.

이 연결은 AI에게 설계 제약과 미구현 영역을 알려준다. 실제 학습 데이터는 검증된
작업 결과에서 온다. 그래프 요약만으로 처리량·메모리 피크·통신 혼잡을 학습했다고
하지 않는다. AI가 고를 수 있는 후보, owner admission 검사와 의미 문맥 보존 규칙은
기존 리밸런서가 계속 집행한다. 옵션을 쓰지 않은 호출의 기존 판단 digest도 유지된다.

## 무엇을 최적화하는가

현재 기준은 owner가 지정한 시간 창에서 호출 비용의 합이다. 모든 항의 단위는 ms다.

```text
호출 수 × (작업 실행시간 예측 + 대기시간)
+ 이동 바이트 / 실측 유효 B/s × 1000
+ 이동·통신 메시지 수 × 실측 RTT(us) / 1000
+ 모델 적재·체크포인트 복원 등 warmup
+ 지속 통신 바이트 / 실측 유효 B/s × 1000
```

CPU 코어 수, RAM 바이트와 GPU 사용률을 더한 점수를 쓰지 않는다. 실행시간이
개선돼도 이동비를 회수하지 못하면 현 배치를 유지한다. 공동 목적지의 CPU/RAM/GPU와
NUMA 자원을 누적 차감한다. 아직 실행 중인 출발지의 자원을 먼저 반환받았다고 가정하지
않으므로 목적지 준비 중의 메모리 피크도 심사한다. 방향별 통신·이동량이 설정한 시간 창의
망 예산을 넘는 후보도 거절한다. 동일 프로세스/장치의 내부 통신이 프로필 실행시간에
이미 포함됐다는 등록이 있어야 해당 항을 생략한다.

현재 배치의 CPU/RAM/GPU reserve나 통신 지연·대역폭 예산 위반은 별도로 기록한다.
이동 후 반환량은 source 관측의 `allocations[workload_uid]`에 현재 revision·placement와
실제 반환 가능 자원량이 결속돼 있을 때만 인정한다. 이 정보 없이 출발지 메모리가 해소될
것이라고 계산하지 않는다. `policy.allow_slo_repair=true`는 비용이 늘더라도 제약을 회복하는
이동을 허용하는 명시적 owner 정책이다. 복구 가능한 배치가 없으면 `BLOCKED`로 보고한다.

이 목적함수는 병렬 DAG의 완료시간이나 클러스터 전체 최적해를 의미하지 않는다.
실제 서비스에서는 지연 SLO, 처리량, 에너지, OOM 위험 중 우선순위를 owner 정책으로
추가해야 한다. GPU 메모리 대역폭, PCIe/NVLink 혼잡과 메모리 접근 패턴은 실제 프로필과
관측 경로가 필요하며, 장치 이름만으로 성능을 추정하지 않는다.

## 그래프·HSWM 보존

`state.semantic_context`에는 기존 native `usl-resource-graph/v1`과 owner가 제공한
`hswm_read_set`을 둔다. 등록 시 전체 문맥 digest를 고정한다. 물리 배치는 별도
`placements[workload_uid] = {host_uid, gpu_uuid, profile_uid}`에 기록한다.
리밸런서는 문맥의 UID, 판본, 관계 역할·순서, 예외, payload, provenance와 locator를
변경하지 않는다. RDF projection의 `writeBack: FORBIDDEN`은 그대로다.

이는 **수용된 문맥의 보존 검사**다. 이 Python 프로그램이 HSWM canonical schema,
SHACL/SPARQL 검사나 의미적 동등성 판정을 대신하지 않는다. 유효한 owner export와
현재 실행에 대한 revision 결속은 실제 HSWM owner adapter가 제공해야 한다.
기존 파일 위치 전환은 [placement](HARDWARE_ADAPTIVE_PLACEMENT.md)의 owner 복사·해시·
USL `bind-graph` 경로를 사용한다. 이 런타임의 물리 placement 전환을 USL 재바인딩이나
HSWM canonical 상태 변경으로 바꾸어 보고하지 않는다.

## 구현과 사용할 명령

- `scripts/rebalance_observation.py`: 로컬 가시 자원과 기존 DGX 관측을 정규화한다.
  등록되지 않은 네트워크를 임의로 측정하거나 없는 GPU 여유량을 만들지 않는다.
- `scripts/rebalance.py`: 자원·호환성·토폴로지 제약과 전체 후보 배치의 비용을 심사한다.
  최대 8개 작업·16개 호스트, 기본 탐색 최대 4,096개 조합이다. 더 큰 공간은 등록된
  배치만 담은 AI 제안을 받아 검사할 수 있다. 실행·예약은 하지 않는다.
- `scripts/rebalance_learning.py`: 정확히 같은 작업 판본·호스트·부팅·프로필의 검증된
  실행 결과가 6개 이상이면 4개 문맥 특징의 ridge 회귀로 실행시간 배율을 갱신한다.
  그 전에는 owner 사전 추정치를 쓴다. 잔차 상한은 보수적 여유이며 통계적으로 보장된
  신뢰구간이 아니다. HSWM Semantic Weight나 W 학습과 합치지 않는다.
  `record_result(history, plan, runtime_result)`는 성공한 owner 실행의 검증된 작업 시간과
  계획 판본을 대조해 새 이력을 만든다. 다음 `make_plan(..., history=...)`가 그 이력을 읽는다.
  아래 combined feedback CLI가 실행 이후의 학습 저장과 다음 계획 입력을 연결한다.
- `scripts/rebalance_memory.py`: 검증된 RAM/VRAM/UMA peak 결과를 최대 128개 보관하고,
  정확히 같은 작업·프로필·런타임·하드웨어·의미 문맥·source pin의 완료 결과 4개부터
  관측 최대값으로 owner 최소 요구량을 올린다. 결과 import CLI를 제공한다.
- `scripts/rebalance_finalize.py`: duration·memory 이력을 한 파일에 원자적으로 저장한다.
  plan/result의 판본·의미 문맥·이전 이력을 검증하며, 같은 operation 재시도는 중복 학습하지 않는다.
- `scripts/rebalance_network.py`: 방향별 유효 용량과 명시적으로 등록된 공유 병목을
  함께 심사한다. 배경 트래픽의 의미와 관측 시각·부팅 ID를 검사한다.
- `scripts/rebalance_hswm.py`: 실제 HSWM workspace CLI의 show/bindings/validate를
  읽어 bundle과 참조 source의 변경을 검사한다. canonical 실행 권한은 부여하지 않는다.
- `scripts/rebalance_runtime.py`: 등록된 canary owner adapter만 호출한다. intent,
  operation/fence, 예약·준비·검증·commit·실패 복구와 물리 상태 CAS를 담당한다.
  현재 실행 범위는 operation당 작업 하나이므로 실행용 등록의 `max_moves`는 1로 둔다.
  단계마다 만료를 확인하며, commit 응답 유실은 모호한 상태로 남겨 후속 이동을 차단한다.
  실제 owner의 status·lease 조회가 없으면 이를 자동 복구했다고 하지 않는다.
  운영 서비스의 CPU/RAM/GPU migration adapter가 자동으로 생기는 것은 아니다.

```sh
python3 scripts/rebalance_observation.py --help
python3 scripts/rebalance.py --help
python3 scripts/rebalance_runtime.py --help
python3 scripts/rebalance_finalize.py --help
python3 scripts/rebalance_memory.py record-result --help
python3 scripts/rebalance_hswm.py --help
python3 -m unittest discover -s tests -p 'test_rebalance*.py'

python3 scripts/rebalance_observation.py observe --host-uid host:dev-01
python3 scripts/rebalance_observation.py normalize-runtime --runtime .local/dgx-runtime.json
python3 scripts/rebalance.py --registry .local/rebalance/registry.json \
  --state .local/rebalance/state.json --observations .local/rebalance/observations.json \
  --out .local/rebalance/plan.json
```

등록 JSON은 owner 입력이고 AI 제안과 분리한다. 입력 스키마와 반례는
`tests/test_rebalance.py`의 fixture에서 확인한다. 운영 등록이 없는 CPU/GPU 작업이나
미측정 경로에 대해 자동 이동을 실행했다고 보고하지 않는다.

## 메모리 peak와 공유 망 제약 연결

2026-10-17 추가. 메모리 peak는 현재 사용량 샘플과 구별한다. Linux의
[`memory.peak`](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html)는
cgroup와 그 하위 작업의 최대 사용량이며, reset 뒤 읽기는 같은 FD에 결속된다.
[`nvmlMemory_t`](https://docs.nvidia.com/deploy/nvml-api/latest/api/structnvmlMemory__t.html)는
장치 메모리 할당 정보를 제공한다. 이 장치 전체 수치를 특정 작업의 전체 실행구간
peak로 바꾸어 학습하지 않는다. 작업별 측정 구간과 공유 할당의 중복 제거는 owner의 책임이다.

메모리 학습을 사용할 프로필은 `runtime_identity`와 `memory_source_pins`를 등록한다.
`memory_source_pins`는 1–14개의 SHA-256 pin이며, planner가 전체 등록 프로필과 작업
계약의 digest를 `omc.profile` / `omc.workload`로 추가한다. 작업 판본, GPU UUID,
호스트 boot, 프로필 파라미터, source 또는 의미 문맥이 바뀌면 이전 표본을 재사용하지 않는다.
RAM과 VRAM은 다른 domain으로 학습한다. UMA는 중복 제거된 통합 peak 하나를 host
물리 풀에서 한 번 차감하며, 같은 요구량이 GPU owner 한계 안에도 들어오는지 검사한다.

`registry.memory_history`는 해당 계획에 고정된 이력 snapshot이다. 완료 표본 4개 미만이면
`OWNER_MINIMUM_ONLY`, 이력에 OOM/중단 표본이 있으면 `HOLD_INCOMPLETE_EVIDENCE`다.
이 모델은 관측 최대값에 기반한 요구량 추정이며 미래 peak의 통계적 상한은 아니다.
`policy.require_memory_learning=true`는 데이터 부족 후보도 거절한다. 학습 결과는
목적지 staging의 RAM·VRAM·NUMA debit에 반영한다. 기존 resident 할당의 추가 필요량은
owner가 확인한 domain별 할당 변화량 없이 재추정하지 않으며 `memory_scope`에 표시한다.

구성된 프로필의 runtime 요청에는 `memory_requirement`가 들어간다. reserve 응답은
요청과 결속된 실제 예약을 확인해야 다음 단계로 넘어간다. 응답의 `memory_reservation`은
`reservation_id`, `host_memory_bytes`, `gpu_memory_bytes`, 요청과 같은 `domains`를 포함하며,
예약량은 요구량 이상이어야 한다. commit의 선택적 `memory_peaks`는
계획의 작업·identity·domain과 대조하고 확인된 예약량 이하인지 상태 CAS 전에 검증한다. 시간 측정과 peak 측정은
서로 다른 필드다. 새 이력은 다음과 같이 만들고, 다음 계획의 owner registry snapshot에
`memory_history`로 넣는다. import가 운영 registry를 몰래 갱신하지는 않는다.

```bash
python3 scripts/rebalance_memory.py record-result \
  --history .local/rebalance/memory-history.json \
  --plan .local/rebalance/plan.json --result .local/rebalance/result.json \
  --out .local/rebalance/memory-history-next.json
```

처음에는 `--history` 대신 `--empty-history`를 명시한다. plan·result·입력 history의
digest가 일치해야 한다. 이 digest는 무결성 결속이며 owner의 암호학적 서명이 아니다.
검증된 owner runtime 결과만 입력하고, planner 예상값을 측정값으로 기록하지 않는다.
아래 CPU corpus importer가 종료 후 RAM peak를 수집한다. GPU/UMA 작업별 peak 수집과
운영 서비스의 GPU lifecycle adapter 연결은 남아 있다.

공유 망 모델은 `registry.network_contention`에 `omc-network-contention-model/1`로
등록한다. `links`는 실제 방향별 관측과 endpoint·device·boot·시각·TTL·유효 B/s·RTT가
일치해야 한다. 각 링크는 독립 경로인 경우 `independent_link_uids`에 명시하거나,
`bottleneck_domains[].member_link_uids`에 속해야 한다. 공유 domain에는 별도의
observer host/boot와 fresh capacity 근거가 필요하다. 반대 방향의 경로가 있다는 이유로
full duplex라고 간주하지 않는다.

`TOTAL_EFFECTIVE_CAPACITY`는 명시된 배경 트래픽을 한 번 빼고,
`AVAILABLE_AFTER_BACKGROUND`는 이미 남은 용량이므로 다시 빼지 않는다. 배경 트래픽이
미관측인 total capacity와 공유 관계가 미등록인 링크는 거절한다. 이동 바이트/시간 창과
지속 통신량을 합쳐 **개별 링크와 해당하는 모든 공유 domain**에서 검사한다. 모델이 없으면
기존 방향별 검사와 함께 `UNMODELED_SHARED_CONTENTION`을 표시하고,
`policy.require_network_contention=true`이면 해당 망을 쓰는 후보를 거절한다.
계획 만료는 host뿐 아니라 사용 링크와 등록 domain TTL도 반영한다.
SSH 작업 시간이나 DellTower의 10G 명칭으로 물리 B/s·RTT를 채우지 않는다.

## HSWM workspace 읽기 연결

`registry.hswm_binding`과 절대 경로 `registry.hswm_checkout`을 함께 등록하면 planner가
원래 의미 문맥과 HSWM bundle·manifest·진입 코드·참조 worktree source의 pin을 확인한다.
runtime은 첫 owner 동작 전 native 검증을 다시 실행하고 단계마다 source 변경을 확인한다.
`policy.require_hswm_binding=true`로 누락된 등록을 거절할 수 있다.
commit 요청 이전에 만료·source 변경이 발생한 경우, 기존 intent/operation/fence와 pinned
adapter를 확인해 rollback만 허용한다. 새 배치 admission의 만료 조건이 기존 예약 반환까지
막지는 않는다. commit 요청이 나간 뒤의 모호한 결과에는 이 예외를 적용하지 않는다.

프로세스 중단 뒤에는 원래 registry·config·plan과 같은 operation key로
`rebalance_runtime.py --recover --abort`를 실행해 commit 이전 예약을 회수할 수 있다.
이 경로는 만료된 관측으로 새 배치를 승인하지 않고, 저장된 intent·현재 fence·원래 state·
adapter pin을 대조한 뒤 `rollback`만 호출한다. 예약 요청 자체가 저장되기 전에 중단됐다면
owner 호출 없이 `NO_RESERVATION_REQUESTED`로 종료한다. 예약 요청 없이 이후 단계만
존재하는 손상된 journal은 거절한다. commit 요청이 이미 존재하면 거절한다.
반대로 모든 단계의 성공 receipt가 디스크에 남고 owner commit 뒤 local state 기록만
중단된 경우에는 `--recover`가 원래 plan·관측·학습 이력을 검증해 state CAS를 마친다.
이때는 만료와 무관하게 이미 완료한 효과의 기록만 복원하며 owner 작업을 재실행하지 않는다.
commit 요청만 있고 receipt가 없는 경우는 여전히 owner reconciliation이 필요하다.

```bash
python3 scripts/rebalance_hswm.py capture --checkout /home/lagyeongjun/CD/HSWM \
  --bundle-id chu-being \
  --semantic-context /absolute/path/to/semantic-context.json
python3 scripts/rebalance_hswm.py check --checkout /home/lagyeongjun/CD/HSWM \
  --semantic-context /absolute/path/to/semantic-context.json \
  --binding /absolute/path/to/hswm-binding.json
```

상태는 `VERIFIED_READ_ONLY`, 실행 권한은 `NOT_CONNECTED`다. caller가 제공한 의미 문맥과
workspace 관측을 결속한 것이며, 그 `hswm_read_set`이 canonical export에 대응함을 입증하지
않는다. pin 범위도 직접 launcher/workspace CLI source이며 전체 Node 의존성 closure가 아니다.
원본 `usl_graph`와 `hswm_read_set`은 그대로 보존한다. 운영 서비스 이동에 필요한 GPU
예약·handoff·checkpoint restore·rollback owner 계약과 canonical read-set 검증은 남아 있다.

이 구현에서 실제 HSWM `chu-being` native 읽기 검증은 18개 source binding의 일치와 bundle
검증에 성공했다. 메모리 학습 roundtrip·공유 병목 거절·owner 예약 및 실패 복구는 테스트
fixture로 검증했다. 운영 클러스터에서 성능이 개선되거나 GPU 서비스가 이동했다는 증거와
구별한다. 아래의 실제 CPU peak 수집 이후에도 GPU peak·전체 OOM 계측·공유 망 용량과
운영 서비스 이동의 그래프 gap은 유지한다.

## 실제 CPU 작업의 종료 후 메모리 학습

`scripts/rebalance_owner_memory.py`는 기존 shared Dashboard broker의 성공한 CPU corpus
작업을 `rebalance_workload.consume`으로 다시 검증하고, 종료된 **동일 systemd unit**의
`MemoryPeak`와 `CPUUsageNSec`를 읽는다. boot 전후, invocation, run/spec digest,
종료 상태, exit code, 실제 예약 반환, owner 코드·정책·입력 pin을 대조한다.
systemd는 cgroup 제거 전에 CPU 및 메모리 accounting 값을 보관한다
([systemd 구현](https://github.com/systemd/systemd/blob/main/src/core/cgroup.c)).
사용할 수 없는 peak나 다른 unit의 수치는 학습에 넣지 않는다.

등록 프로필은 실제 allocation의 `owner_profile_uid`, `owner_cpu_quota_percent`,
`runtime_identity`, `memory_source_pins.owner_contract`와 `workload_bundle`을 포함한다.
이번 stream 프로필의 owner UID는 `resource:profile:systemd-user-cpu-v1:stream`이다.
bundle·semantic context·입력 corpus가 달라지면 기존 표본을 재사용하지 않는다.
`bind_profile()`으로 등록을 결속한 후 CLI로 검증된 결과를 이력에 추가한다.

```bash
python3 scripts/rebalance_owner_memory.py \
  --registry .local/rebalance-owner-loop/registry.json \
  --binding .local/rebalance-owner-loop/binding.json \
  --bundle .local/rebalance-workload/stream-bundle.json \
  --job /absolute/path/to/native-owner-job.json \
  --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD \
  --history .local/rebalance-owner-loop/history.json \
  --out-history .local/rebalance-owner-loop/history-next.json
```

2026-10-17 실제 242,871-byte 고정 corpus를 같은 프로필로 4회 실행했다. 각 작업은
owner의 256 MiB / CPU 100% 제한과 host·PVE·cgroup의 예약 검사를 통과했고,
모두 `SUCCEEDED`, `reservation_active=false`로 종료됐다.

| 회차 | 종료 후 MemoryPeak (bytes) | CPUUsageNSec | 결과 |
|---|---:|---:|---|
| 1 | 10,264,576 | 55,974,000 | 성공·예약 반환 |
| 2 | 9,023,488 | 54,160,000 | 성공·예약 반환 |
| 3 | 9,031,680 | 49,731,000 | 성공·예약 반환 |
| 4 | 8,753,152 | 51,065,000 | 성공·예약 반환 |

이력을 다음 registry에 전달해 `OWNER_MINIMUM_ONLY`에서
`EXACT_IDENTITY_VERIFIED_PEAK_MAX`, `samples=4`로 바뀐 것을 확인했다.
owner 최소치가 더 크므로 요구량은 **268,435,456 bytes 그대로**이고 단일 프로필의 다음
plan은 `HOLD`다. 이 결과는 메모리 절약이나 GPU 서비스 이동의 성능 실험이 아니다.
CPU 값은 전체 unit의 실제 누적 CPU 시간이며 wall time·코어 여유량과 구별한다.
worker의 OOM counter는 receipt 작성 전 범위이고 전체 실행구간의 독립 OOM counter는
아직 없다. 성공 종료와 이 지표의 0을 검증하되 전체 OOM 계측으로 확대하지 않는다.
실제 job·binding·이력·다음 plan은 ignored `.local/rebalance-owner-loop/`에 보존한다.

## 실제 LAN 전송 관측

`scripts/rebalance_link_probe.py`는 기존 owner의 dev-01→DGX route를 통해 정확히 등록한
양쪽 IP·NIC·boot를 확인한다. shared execution lock을 잡은 동안 read-only SQLite
projection으로 활성 예약이 없음을 검사한다. 과거 작업의 corpus 본문을 상태 조회에
전부 싣지 않는다. owner DB를 만들거나 변경하지 않고 누락·불명확한 예약은 거절한다.

전송은 단일 연결, 최대 8 MiB, 절대 10초 기한으로 제한한다. 수신한 bytes/hash를
TCP ACK와 SSH 제어 채널 결과 양쪽에서 대조한다. 처리량은 **TCP connect부터 수신 측
검증 응답까지**의 시간으로 계산하므로 소켓 버퍼에 쓰는 시간만 재지 않는다.
listener는 exact bind/peer로 제한되고 작업 종료 후 사라진다. 서비스 설치는 없다.

2026-10-17 dev-01 `eth0`→DGX `enP7s7`의 등록 LAN 주소로 1 MiB 전송에 성공했다.
첫 결과는 수신 확인까지 **10.355310 ms**, **101,259,739.69 bytes/s**(약 810.08 Mbps)였다.
NIC가 보고한 속도는 dev-01 10Gbps, DGX 1Gbps였으며 이 값을 측정 처리량 대신 쓰지 않는다.
단일 작은 전송이므로 포화 용량·지속 성능·반대 방향의 속도를 입증하지 않는다.
제어용 SSH 경로와 실제 TCP 데이터 경로를 구별하며 이번 데이터 경로는 LAN이다.

```bash
python3 scripts/rebalance_link_probe.py \
  --registration .local/link-probe/dev01-dgx-lan-registration.json \
  --boots .local/link-probe/dev01-dgx-boots.json \
  --owner-pins .local/link-probe/dev01-dgx-owner-pins.json \
  --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD \
  --execute --out .local/link-probe/dev01-dgx-lan-observation.json
python3 scripts/rebalance_observation.py observe --host-uid host:dev-01 \
  --controlled-link-profiles .local/link-probe/controlled-link-profiles.json
```

`controlled-link-profiles.json`은 관측 객체의 JSON list다. observation CLI가 fresh TTL과
현재 호스트의 boot를 다시 검사하며 `controlled_link_profiles`에만 연결한다.
측정값을 실제 CLI로 읽어도 topology link는 0개, 자원 admission은 `UNKNOWN`인 것을
확인했다. 공유 병목·배경 부하·반대 방향·일반 서비스 지연은 여전히 미측정이다.
이 관측을 `network_contention`에 자동 승격하지 않는다. local ICMP는 `CAP_NET_RAW`
부재로 실패했으며 권한을 바꾸거나 RTT를 추정값으로 채우지 않았다.

대신 소유한 TCP socket의 `TCP_INFO`를 수신 ACK 검증 뒤 읽도록 추가했다. Linux UAPI의
`tcpi_rtt`·`tcpi_rttvar`는 해당 연결의 평활 왕복시간과 변동값이다
([UAPI 구조](https://github.com/torvalds/linux/blob/master/include/uapi/linux/tcp.h),
[kernel 값 산출](https://github.com/torvalds/linux/blob/master/net/ipv4/tcp.c)).
Linux 이외 플랫폼, 잘린 응답, 0 RTT, 미지원 socket option은 `UNKNOWN`으로 남긴다.
원격 worker를 바꾸지 않고 1 MiB를 한 번 더 전송해 **9.850633 ms**,
**106,447,571.93 bytes/s**(약 851.58 Mbps), **평활 RTT 1,436 μs**, RTT 변동 291 μs,
재전송 0회를 기록했다. 두 관측은 `.local/link-probe/`의 별도 파일로 보존했다.
`tcp_info`는 TCP 계층 진단이며 일반 서비스의 응답 지연·공유 병목 모델을 대신하지 않는다.
이 추가 관측을 실제 observation CLI와 다음 planner에 전달해 `HOLD`를 다시 확인했다.

앞선 단방향 probe 단계에서는 관련 unit test 142개, module manifest 검사,
47-node/67-edge 지식 그래프 검사와
native USL property-graph adaptation이 통과했다. 원본 placement graph·CHU input/snapshot·
기존 feedback semantic state의 SHA-256은 보존됐다.

### 양방향 전송과 NIC 카운터

`rebalance_network_probe.py collect`는 두 방향의 IP·NIC·boot·owner route가 명시된 등록만
받는다. 직렬 실행 또는 하나의 owner execution lock 안에서 최대 두 전송을 병렬 실행한다.
전송당 절대 기한은 10초, 두 payload 합계는 8MiB 이하이며 worker는 종료 후 제거된다.
양방향 모두 TCP 연결부터 수신 확인 응답까지의 실제 시간과 byte/hash를 검증한다.
paired 실행에는 동일한 임의 challenge를 묶는다. SSH는 제어 경로이고 payload는 등록 LAN이다.

카운터는 인터페이스 전체 통계다. Linux의 `tx_bytes`는 장치로 전달한 바이트이며 상대에게
도착한 바이트를 대신하지 않는다([Linux interface statistics](https://docs.kernel.org/networking/statistics.html)).
그래서 byte/hash 수신 확인과 카운터를 별도로 보존하고, payload를 단순히 빼서 배경 부하를
확정하지 않는다. 호스트 간 sysfs 관측은 원자적이지 않다. 중간 샘플은 직렬의 경우
`BETWEEN_SERIAL_FLOWS`, paired의 경우 `POST_PAIRED_FLOWS`로 표시한다. 실제 wire 상의
동시성·스위치 공유 경로·포화 용량은 이 작은 실험만으로 결정하지 않는다.

2026-10-17 실제 dev-01 `eth0` ↔ DGX `enP7s7`에서 다음 결과를 얻었다. 각 행은 방향별
1MiB씩 총 2MiB이며, 처리량은 이 짧은 전송의 완료 시간에 해당한다.

| 실행 | dev-01→DGX | DGX→dev-01 | 카운터 구간 |
|---|---:|---:|---:|
| 직렬 | 10.890ms / 약 770.29Mbps | 12.324ms / 약 680.65Mbps | 약 2.45초 |
| paired | 11.121ms / 약 754.33Mbps | 14.130ms / 약 593.68Mbps | 약 1.56초 |

두 결과는 `dev01-dgx-counter-serial-v2.json`, `dev01-dgx-counter-paired.json`에 보존했다.
현재 schema로 검증한 두 관측을 `rebalance_observation.py --network-counter-domains`로
연결했다. `capacity_semantics=UNKNOWN`, `shared_bottleneck_inference=NOT_ESTABLISHED`를
유지하며 `network_contention` admission으로 자동 승격하지 않는다. 등록과 결과는
ignored `.local/link-probe/`에 있고 원본 CHU/HSWM 문맥은 바꾸지 않는다.

## Canonical read-set exporter 연결 경계

`scripts/rebalance_canonical.py`는 owner checkout의 직접 실행 가능한 exporter와 SHA-256을
등록하고 고정 `export --semantic-context-digest ...` 호출만 허용한다. 출력은
`hswm-canonical-readset-export/1`이며 정확한 semantic context, canonical lineage/state
revision/digest, atom revision/content digest를 결속한다. 이 프로토콜을 실제 canonical
store에 대응시키는 책임은 등록된 owner exporter에 있다.

`canonical_readset_registration`과 `canonical_readset_binding`을 함께 등록하면 planner가
binding과 실행 파일 pin을 검사하고 runtime은 owner effect 전에 native export를 다시
대조한다. `policy.require_canonical_readset=true`는 미등록 입력을 거절한다.
변경된 read-set은 새 효과를 차단하지만, commit 요청 전 실패한 동일 operation/fence의
예약 반환은 허용한다. 이미 commit 요청을 보낸 경우의 불확실성을 임의 rollback으로
처리하지 않는다.

HSWM owner에 `hswm-omc-readset-export`와 고정 launcher, registration 도구를 추가했다.
owner가 명시한 기존 canonical v2 durable root·journal lineage·schema·atom read-set을
읽어 위 프로토콜로 내보낸다. `/2` registration은 launcher 외에 config/schema/runtime
의존성 manifest도 pin하고 호출 전후에 재검사한다. manifest는 owner가 명시한 파일 목록이며
전이 의존성을 자동 발견하지 않는다. 목록 밖의 Node/Effect 설치 환경은 별도 신뢰 경계다.
exporter 자체는 기존 native store를 읽으며 저장소를 초기화하지 않는다.
2026-10-17 후속 작업에서 별도의 공개 graph-loop 초기화 도구로 원문 보존용 운영 저장소를
등록하고 실제 OMC 연결을 확인했다. 저장소 구성과 검증 범위는 아래 운영 등록 절에 기록했다.
기존 workspace의 18개 source binding 검증을 canonical 검증으로 올리지 않는다.

`python3 cli.py canonical connect`는 선택된 owner v2 registration을 받아 두 번 native export를
대조하고 `require_canonical_readset=true` 및 registration/binding을 가진 **새 registry**를 만든다.
원래 registry·runtime state·USL/HSWM semantic context는 수정하지 않는다. 입력이 읽는 도중
바뀌거나 출력 경로가 입력과 같으면 거절하고, 이미 있는 출력은 내용이 동일할 때만 재사용한다.
동일 출력 재사용도 현재 owner 상태를 다시 export해 검사하며 파일은 덮어쓰지 않는다.
이 registry를 기존 planner·`rebalance init`의 `--registry`로 전달한다.

```bash
python3 cli.py canonical connect \
  --registry /absolute/registry.json --state /absolute/state.json \
  --registration /absolute/owner-selected-registration.json \
  --output /absolute/existing-private-directory/registry-canonical.json
python3 cli.py canonical check \
  --registry /absolute/existing-private-directory/registry-canonical.json \
  --state /absolute/state.json
```

v2 검사는 pinned config의 `readSet`을 native 키
`{schemaVersion, lineageId, atomUid, revisionId}`로 읽고 export와 정확히 대조한다.
빈 목록, 누락·추가 atom, 다른 revision·schema·lineage는 거절한다. 같은 owner config의
`semanticContextDigest`에는 선택된 OMC state의 전체 semantic context digest를 명시해야 한다.
다른 작업 문맥에 등록된 config는 exporter 호출 전에 거절한다. closure에는 config/schema
외에 명시적인 runtime 파일이 필요하다. 불투명한 기존 `hswm_read_set` 문자열에서 atom 키를
추측하지 않으며 이 검사가 owner의 read-set 선택이 업무상 적절하다는 것을 대신 증명하지 않는다.
이전 v2 binding은 config의 문맥 선택과 새 `read_set` 결속 필드를 포함하도록 명시적으로 재캡처해야 한다.

2026-10-17 후속 canonical·runtime·cycle 회귀 **69개**가 managed 실행에서 통과했다
(106.234초). 정확한 atom 선택과 문맥 digest, 동일 출력 재사용, 입력 변경·출력 충돌 거절,
실행 직전 drift 및 중단 복구를 포함한다. 이 시점의 미등록 registry는 `NOT_READY`였으며,
후속 운영 등록에서는 원본을 유지하고 별도 registry/state 쌍을 만들었다.
이 결과는 과거 47/378개 통과 결과와 별개다.

같은 날 추가한 `tests/test_rebalance_canonical_native.py`는 HSWM 임시 저장소 → compiled
exporter → OMC connect/check → planner → runtime preflight를 검사한다. 관리용 NFS에서는
fixture 생성 중 `0400` 파일을 digest 이름으로 hard link하는 호출이 `EPERM`으로 실패했다.
NFS의 squash 소유자가 컨테이너 UID 범위 밖에 있어 파일이 `65534`로 보이고,
`protected_hardlinks=1`에서 쓰기 권한 없는 외부 소유 파일의 link가 거절되는 상황이다.
기존 HSWM exporter 사례도 당시 4개 통과·같은 fixture 생성 3개 실패였다.

후속 권한 허용 뒤 개발 컨테이너 루트만 TRIM했고, 관리 실행이 다시 허용된 상태에서
**private user/mount namespace의 32MiB tmpfs**로 검증했다. OMC native 통합 **1개 통과**
(4.362초), HSWM exporter **7개 통과**(7.11초)다. 관리 실행 ID는
`137e369f477c4717a8b29fc0891dc13e`이며 storage-guard의 기존 admission과 시간 제한을 유지했다.
systemd scope에는 RAM 2GiB, CPU 200%, tasks 128 제한을 설정했다. 테스트 종료 후
namespace와 임시 mount는 사라진다. NFS 설정·전역 hard-link 보호·HSWM의 immutable/no-replace
규칙은 변경하지 않았다. 이는 임시 저장소의 통합 검증이며 NFS 운영 내구성이나 전원 손실 복구
시험은 아니다. 테스트용 launcher는 명시한 driver만 고정하며 전체 Node 의존성 고정이나
운영 저장소 등록을 대신하지 않는다. fixture의 이동 비용이 계산 이득보다 커 planner는
`HOLD`를 반환하고 원래 배치와 문맥 digest를 유지한다.

같은 경로를 재현하는 명령은 OMC checkout에서 실행한다. 기존 HSWM checkout의 빌드와
의존성이 필요하며 이 명령이 다운로드하거나 운영 저장소를 만들지는 않는다.

```bash
proxmox-scratch run omc-canonical-native-ram --max-bytes 67108864 --timeout 180 -- \
  systemd-run --user --scope --quiet \
    --property MemoryMax=2G --property TasksMax=128 --property CPUQuota=200% \
  unshare --user --map-root-user --mount --propagation private -- bash -c '
set -euo pipefail
: "${TMPDIR:?managed TMPDIR required}"
mount --make-rprivate /
mkdir -m 700 "$TMPDIR/native-posix"
mount -t tmpfs -o size=32m,mode=0700,nosuid,nodev omc-native-fixture "$TMPDIR/native-posix"
export TMPDIR="$TMPDIR/native-posix"
export TMP="$TMPDIR" TEMP="$TMPDIR" GOTMPDIR="$TMPDIR" PYTHONDONTWRITEBYTECODE=1
python3 -m unittest tests.test_rebalance_canonical_native -q
cd ../HSWM/src/hswm/effect-runtime
HSWM_OMC_VERIFY_DIST=1 ./node_modules/.bin/vitest run \
  test/canonical-atom-v2-omc-readset-export.test.ts --maxWorkers=1
'
```

2026-10-17 운영 경로 후속 수정에서는 기존 공유 export와 별개인 OMC·HSWM 전용
NFS export에 CT307 사용자 UID/GID 매핑을 적용했다. 컨테이너에서 `1000:1000`,
`0700`으로 보이며 `0400` 파일의 hard link가 성공했다. 이 실제 NFS에서 OMC native
**1개**(17.174초), HSWM exporter **7개**(총 실행 43.83초)가 통과했다.
관리 실행 ID는 `fd35b0ddb4e14e0da175fa44822a40c4`다. 전역 hard-link 보호,
기존 공유 export와 storage-guard의 용량·동시 실행 정책은 유지했다.

전용 PVE mount와 CT307의 직접 bind 및 시작 의존성을 설정했다. 컨테이너 재시작은
하지 않았으며 재부팅 검증은 남아 있다. 경로·UID 매핑과 복구 방법은 비공개
`.local/rebalance-owner-loop/ownership-mapping-20261017.json`, 관리 실행 설정은
같은 디렉터리의 `storage-guard-native.json`에 있다.

이 검사는 NFS의 파일 연산 호환성을 확인한 것이다. HSWM native content store의
보장 범위는 network filesystem semantics와 cross-host durability를 제외하므로,
이 결과를 정본 저장소의 NFS 내구성 검증으로 사용하지 않는다. 운영 정본 초기화는
별도로 선택한 HSWM 소유의 로컬 POSIX 저장소에 한정한다.

2026-10-17 14:47 UTC에 사용자 요청에 따라 HSWM의 로컬 ext4 경로
`.hswm-local/omc-source-registry-v1/`를 새 운영 저장소로 초기화했다.
`hswm-omc-operational-bootstrap`은 공개 GE-2/LE-0 controller의
trigger → sealAction → recordVerification → submitDelta 경로를 사용했다.
정본 state revision은 **1**, 선택된 atom은 **3개**다.

- `source:user-verbatim`: 기존 사용자 원문 449바이트, `USER_PRIMARY`.
- `source:usl-graph-projection`: 기존 `graph/placement.usl.json` 19,613바이트,
  `SECONDARY_AI_PROJECTION`.
- `selection:source-preservation`: 두 원문의 hash·권한 구분·참조를 보존하는 별도 관계.

원문 payload를 실제 content object와 byte 단위로 대조했다. source hash, schema,
provenance를 검증한 등록이며 그래프 해석의 진실성·새 사용자 canon·실행 권한·W 학습을
승인한 것은 아니다. 기존 저장소나 부분 실패 경로에 재초기화를 시도하면 거절한다.

HSWM의 `.hswm-local/omc-readset-export.json`, `omc-readset-runtime-closure.json`,
`omc-readset-registration.json`을 등록했다. manifest에는 config/schema와 로컬 실행
의존성 등 **30개 파일**을 고정했다. 고정 helper는 Node 24.20.0 실행 파일의 SHA-256을
검사해 OMC의 제한된 PATH에서도 같은 Node를 사용한다. 설치된 Effect의 모든 전이 파일과
OS 라이브러리는 이 manifest 범위 밖이다.

OMC의 새 입력은 `.local/rebalance-owner-loop/registry-canonical.json`과
`state-canonical.json` 쌍이다. `require_canonical_readset=true`로 native `connect`,
`check`, runtime preflight 및 phase check를 통과했다. 전체 store의 파일명·내용·권한과
control journal은 이 읽기 전후 동일했다. 기존 registry/state, 배치, USL 그래프,
이전 문맥에 속한 학습 이력은 유지했다. 기존 예약 실행을 새 입력으로 전환하지 않았다.

```bash
python3 cli.py canonical check \
  --registry .local/rebalance-owner-loop/registry-canonical.json \
  --state .local/rebalance-owner-loop/state-canonical.json
```

HSWM 타입·Effect 경계 검사와 build, exporter **8개**, bootstrap **7개** 테스트가 통과했다.
실제 운영 연결 관리 실행 ID는 `3fd385e721944d2dac3478ec9b3b27e3`이며,
상세 결과는 `.local/rebalance-owner-loop/remaining-core-implementation-validation.json`에 있다.

별도의 read-only fleet
관측에서는 DellTower의 **NVIDIA RTX PRO 6000 Blackwell Max-Q Workstation Edition**도
확인했다. 관측 시 driver는 `580.178.04`, 메모리는 총 `97,887 MiB`, free `83,276 MiB`였다.
이는 두 번째 물리 GPU 후보이며 free 값을 owner가 예약 가능한 용량으로 취급하지 않는다.
관측은 `.local/rebalance-owner-loop/gpu-readiness.json`에 boot·UUID와 함께 보존했다.
아래 Dell 고정 canary 실행 프로필을 추가했지만 메모리 topology/NUMA, 실제 모델 서비스
compatibility와 checkpoint/handoff/restore는 검증하지 않았다. 실제 GPU 이동은 실행하지 않았다.

## Dell GPU owner 수명주기

`scripts/rebalance_gpu_owner.py`는 Dashboard의 **기존 SQLite 원장**에 OMC operation·fence·
plan·단계 공통 request digest를 결속한다. 별도 예약 원장을 만들지 않는다.
고정 workload는 `omc:workload:dell-gpu-buffer-audit`, native template은
`dell-gpu-buffer-audit/v1`, profile은 `resource:profile:delltower-fixed-buffer-v1:stream`이다.

`reserve`는 `RESERVED`를 저장하고 프로세스를 시작하지 않는다. `stage`는 같은 run에 대한
`START_INTENT`를 먼저 저장한 뒤 owner가 재검증한 실행만 시작한다. 성공 receipt 뒤에도
`VERIFIED` 상태로 원래 admission 예약을 유지하며, 명시적 `commit` 또는 `rollback`에서
반환한다. 시작 응답이 불명확하면 `UNKNOWN`과 예약을 유지하고 같은 run을 reconcile한다.
확정·회수 응답 유실에 따른 재시도는 같은 fence와 receipt를 재사용한다.

실행 대상은 UUID로 고정한 1MiB CUDA 복사 검증이다. RAM owner 한도는 1GiB이며
adapter는 정확한 RAM domain·owner source pin을 확인한다. 이 canary는 VRAM 예약을
제공하지 않으므로 양의 `gpu_memory_bytes`를 거절한다. `VERIFIED`는 **RAM admission을
잡아 둔 상태**이며 worker가 GPU 버퍼를 계속 들고 있는 상태가 아니다. commit의 시간은
worker가 측정한 CUDA 초기화·할당·복사·검증·반환 구간만 사용하고 누락된 값을 만들지 않는다.

```bash
# read-only: 고정 profile/source pin 및 runtime adapter 등록값 확인
python3 scripts/rebalance_gpu_owner.py profile
# runtime이 생성하고 pin한 request 파일에 대해서만 호출
python3 scripts/rebalance_gpu_owner.py reserve --request /absolute/operation/reserve.request.json
```

Dashboard에 Dell 전용 controller/worker와 per-template source digest를 추가했다.
기존 DGX controller를 바꾸지 않고 Dell의 capabilities/start/status/cancel을 해당 owner로
보낸다. 2026-10-17 Dell에 고정 소스를 배포하고 capabilities·template·source digest를
확인했다. 설치 도구는 `deploy/install_dell_owner.py`이며 고정 host·경로·파일 집합을 검사하고,
기존 실행 lock과 예약을 확인한 뒤 controller를 마지막에 전환한다. 검증 실패 시 이전 파일로
복구하며 기존 서비스·모델·원장을 재시작하지 않는다.

초기 실장비 admission은 `CGROUP_CONTEXT_UNVERIFIED`에서 중단됐다. 당시 `kjra`가
`/proc/1/ns/cgroup`을 읽을 수 없고 비대화형 sudo도 없어, 자기 namespace와 PID 1의
namespace가 같은지 증명할 수 없어 GPU canary를 실행하지 않았다.
설치 도구의 `--inspect`로 이 경계를 확인하며 `--print-admin-config`는 필요한 최소
sudoers 설정 데이터를 출력한다. 명시적인 `--configure-cgroup-readlink`는 이미 사용 가능한
Docker 관리자 경로에서 고정된 로컬 이미지로 `/usr/bin/readlink /proc/1/ns/cgroup` 명령만
허용한다. 이미지 다운로드·네트워크·추가 capability 없이 sudoers 디렉터리 하나만 마운트하고,
기존 파일을 덮어쓰지 않는다. 문법·파일 내용·권한·PID 1과 자기 cgroup namespace를 검증하며,
실패 시 이번 실행의 marker와 inode가 일치하는 파일만 회수한다. 회수 확인이 불가능하면
`UNRESOLVED`로 남긴다.

Dell 배포 해시는 공통 controller와 proposal import를 포함한 6개 파일을 고정한다.
worker는 CUDA Driver API 인자 형식을 선언하고 실제 device UUID를 확인한 뒤
`cuCtxCreate_v2`에 선택된 device를 전달한다. 할당·복사 실패 시에도 context와 버퍼를
반환하며 Dell capability의 GPU 메모리 모델은 `DISCRETE`로 기록한다.

```bash
python3 deploy/install_dell_owner.py --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD --inspect
python3 deploy/install_dell_owner.py --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD --print-admin-config
# 승인된 단일 명령 권한 설정
python3 deploy/install_dell_owner.py --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD --configure-cgroup-readlink
```

2026-10-17 사용자 승인 후 이 단일 sudoers 규칙을 Dell에 적용했다. 비대화형 PID 1 조회와
자기 namespace는 모두 `cgroup:[4026531835]`였으며 고정 6개 파일을 재배포한 뒤
`enforcement_available=true`, `DISCRETE`, admission 허용을 확인했다.
실제 broker job `job-195599b1149b44b9b2a34542702d488b`에서 `RESERVED → GATED → VERIFIED`
전이를 거쳐 명시적 commit으로 `SUCCEEDED`, `reservation_active=false`가 됐다.
고정 UUID의 CUDA 구간은 **332.270ms**, worker의 RAM peak는 **59,002,880 bytes**였고
`memory.events`의 high/max/oom/oom_kill은 모두 0이었다. 이 peak는 VRAM 사용량이 아니다.
소스 digest는 `29d656915a88a423da55015de49863e43dd1843960d427cb632f9a8db73c9f6f`다.
배포 receipt와 검증 근거는 기존 `.local/dell-owner/` 및
`.local/rebalance-owner-loop/remaining-core-implementation-validation.json`에 보존한다.
모델 서비스나 HSWM을 이동하지 않았으며 이 진단 시간을 실제 workload 개선 표본으로 넣지 않았다.

실제 SQLite 원장과 OMC runtime 통합 테스트에서 예약·단계별 실행·확정·재시도·source drift
후 회수를 검사했고, 하드웨어·저장소 admission 경계는 fixture였다. managed NFS 임시
테스트에서도 SQLite 전이 자체는 실행하지만 운영 코드의 local-filesystem 검사는 그대로 둔다.
이 결과를 운영 모델의 live migration으로
표현하지 않는다.

### 이번 구현의 검증 범위

최근 전체 회귀는 2026-10-17 09:12 UTC에 **378 tests, 0 failures, 0 skips**로 통과했다.
CHU_OS Python 3.13 환경에서 RDF/SHACL을 포함해 212.513초가 걸렸고,
64MiB/600초 managed bulk 예산을 지켰다. 새 AI 사이클의 실제 runtime·학습 저장 연결,
crash 후 같은 operation 복구, deadline·pass 한도, 입력 파일 충돌, 학습 경계 우회 차단,
commit·rollback의 예약 반환 증거, 필수 canonical v2 등록 검사를 포함한다.
별도 실제 DGX AI 사이클은 아래 기록처럼 `HOLD`로 끝나 예약을 반환했다.
12:45 UTC Dell 후속 변경은 installer·native SQLite 통합 25개와
Dashboard remote/controller/CUDA worker 22개, 총 **47 tests**를 managed bulk에서 통과했다.

이전 회귀는 2026-10-17 08:36 UTC에 **357 tests, 0 failures, 0 skips**로
통과했다. CHU_OS의 기존 Python 3.13 환경에서 RDF/SHACL 검사를 포함해 실행했으며,
64MiB/600초 managed bulk 예산 안에서 246.508초가 걸렸다. 실행→학습→다음 계획,
동시 실행·학습 실패·저장 직후 crash·같은 operation 재시도, 배포 입력 경계를 포함한다.
실제 owner·GPU·HSWM 저장소의 검증 범위는 아래와 각 절의 구분을 따른다.

2026-10-17 후속 검증에서 OMC `test_rebalance*.py` 180개, Dashboard broker/remote/controller
테스트 39개, HSWM canonical durable-runtime/exporter 테스트 35개가 통과했다.
후속으로 등록 경로 회귀 검사를 추가한 exporter 테스트 7개도
`HSWM_OMC_VERIFY_DIST=1`에서 통과했다. 이 검사는 생성된 실행 파일을 native fixture 저장소에
연결하고 읽기 전후 파일 내용·경로·권한이 동일함을 확인한다.
HSWM TypeScript 타입 검사, OMC module manifest, 지식 그래프 검사도
통과했다. HSWM native `npm run build`는 64MiB 예산의 managed bulk 실행에서 성공했고,
고정 launcher는 생성된 read-only exporter를 호출한다. 실제 LAN 관측과 GPU fixture 검증은
위 절에서 구분한다.

후속 루프에서 Dashboard의 기존 `scripts/rea_busybox_eval.py`를 기존 resource-orchestration
개발 모듈에 연결해 전체 render/check를 통과했고 development graph 테스트 20개도 통과했다.
현재 OMC 지식 그래프는 53 nodes / 75 edges다. Dell 고정 진단의 실장비 실행은 위 범위에서
검증했다. 원문 보존용 운영 store/config는 위 후속 등록 절의 별도 입력 쌍에 연결했다.

## 실행 결과를 다음 AI 판단에 반영

`rebalance_finalize.py`는 duration·memory history와 최대 256개 operation commit을
`omc-rebalance-feedback-state/1` 단일 파일로 관리한다. 두 이력의 검증이 모두 끝난 뒤
local lock 아래 atomic replace를 하므로 한쪽 이력만 저장되지 않는다. 이미 저장한
operation의 같은 plan/result 재전달은 현재 상태를 그대로 반환하며, 다른 결과로 바꾼
재시도와 이전 이력을 기준으로 만든 새 operation은 거절한다.

planner와 broker `prepare`, runtime의 `--feedback`은 같은 파일에서 duration history와
memory history를 함께 읽는다. 원래 registry 파일은 바꾸지 않고 메모리 이력이 반영된
사본의 digest를 계획에 고정한다. 기존 표본이 있으면 init에 그 파일들을 전달해야 한다.
표본이 없는 새 실행에서만 아래 empty 옵션을 쓴다.
runtime에서 `--feedback`을 지정하면 `--finalize-feedback`도 필수다. 학습 저장을 건너뛴
실행이 다음 operation에 가려지는 것을 허용하지 않는다.

```bash
python3 scripts/rebalance_finalize.py init --state "$PWD/.local/rebalance/feedback.json" \
  --empty-history --empty-memory-history
python3 scripts/rebalance.py --registry registry.json --state state.json \
  --observations observations.json --feedback "$PWD/.local/rebalance/feedback.json" --out plan.json
python3 scripts/rebalance_runtime.py --registry registry.json --state "$PWD/state.json" \
  --observations observations.json --plan plan.json --config runtime-config.json \
  --operation registered-canary-001 --feedback "$PWD/.local/rebalance/feedback.json" --finalize-feedback
```

위 registry·state·관측·adapter는 실제 owner 등록 파일이어야 한다. AI 경로는 broker
`prepare --feedback`으로 후보 입력을 만들고, `consume` 결과를 runtime의 `--plan` 대신
`--proposal-result`로 전달한다. job/run/reservation/candidate/model/context와 결과 digest를
intent·최종 결과·복구 결과에 보존한다. 이 출처 기록은 실행 허가가 아니므로 fresh 자원·
의미 문맥·이득 검사를 다시 통과해야 한다. 추론 지연은 workload 실행시간 학습에 넣지 않는다.

owner commit과 feedback 저장 사이에는 분산 원자성이 없다. 실행은 COMPLETE인데 학습
저장이 실패하면 같은 인자로 재시도해 durable result에서 학습만 마친다. 이미 완료한 owner
작업은 다시 호출하지 않는다. feedback lock을 먼저, runtime state lock을 나중에 획득하며
첫 owner 동작 전 `.pending.json`에 operation·plan·runtime state를 저장한다. 프로세스가
죽어도 이 표식은 남아 다음 operation을 막으므로 학습 누락을 다른 작업이 앞지를 수 없다.
안전한 실행 전 거절·완료된 rollback, 또는 두 이력 저장 완료 뒤에만 표식을 해제한다.
runtime journal 디렉터리의 `feedback-binding.json`은 최초 사용한 학습 파일과 state 경로를
고정한다. 이후 학습 인자를 생략한 raw 실행, 다른 학습 파일 또는 같은 journal 안의 다른
state 파일을 통해 이 경계를 건너뛸 수 없다. commit과 rollback 모두 단순 성공 응답으로
완료 처리하지 않고, 같은 fence에 대한 terminal 상태와 `reservation_active=false` 증거가
있어야 한다. commit은 `SUCCEEDED`를 요구하며, 이전 완료 결과와 crash 복구에서도
원래 request·receipt를 다시 검사한다.
과거 journal에 이 반환 증거가 없으면 다음 operation을 차단한다. 기존 성공·실패 기록에
증거를 임의로 채우지 않고 해당 owner의 원래 작업을 조회해 해결해야 한다.

필요하면 `rebalance_finalize.py finalize --state <feedback> --plan <plan>
--result <operation의 result.json>`으로 독립 재개할 수 있다. pending 중에는 원래 runtime
journal의 정확한 result와 대조한다. pending 없는 일반 import는 신뢰하는 로컬 writer가
검증한 runtime result를 제공하는 계약이며, JSON의 `verified`나 digest만으로 외부 작성자를
인증하지 않는다. 임의 외부 JSON을 학습 입력으로 받아서는 안 된다. 동시 실행 차단,
저장 전후 crash와 재시도, 다음 실제 planner의 두 history digest 소비를 통합 테스트로 검사했다.

실제 CPU owner에서 얻은 기존 peak 표본 4개는
`.local/rebalance-owner-loop/feedback.json`에 검증 후 초기 이력으로 옮겼다. 해당 파일의
duration 표본은 0개다. 추론 지연이나 planner 추정치를 실제 실행시간 표본으로 만들지 않았다.
기존 memory history·placement·CHU 파일은 그대로 보존했다.

## 중단 후 재개 가능한 AI 실행 사이클

`cli.py rebalance`는 기존 proposer와 runtime·학습 저장을 한 operation으로 연결한다.
`init`은 registry·현재 배치·관측·학습·실행 설정의 바이트를 고정하고 후보 입력을 만든다.
`step` 한 번은 기존 broker의 한 pass 또는 runtime 실행 한 번을 수행한다. `show`는
저장된 진행 상태만 읽는다. 별도 예약 장부나 상주 스케줄러를 만들지 않는다.

```bash
python3 cli.py rebalance init --cycle "$PWD/.local/rebalance/cycle-001.json" \
  --owner /home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD \
  --operation registered-canary-001 --runtime-state "$PWD/state.json" \
  --feedback "$PWD/.local/rebalance/feedback.json" --registry registry.json \
  --state state.json --observations observations.json --config runtime-config.json \
  --service-uid '<registered-proposer-service>' --gpu-uuid '<registered-proposer-GPU>' --knowledge
python3 cli.py rebalance step --cycle "$PWD/.local/rebalance/cycle-001.json"
python3 cli.py rebalance show --cycle "$PWD/.local/rebalance/cycle-001.json"
```

위 인자는 실제 owner 등록과 fresh 관측으로 채워야 한다. 추론이 진행 중이면 같은 cycle을
다시 `step`하여 기존 job을 조회한다. 검증된 AI 선택과 독립 planner 결과가 `HOLD`이면
이동 없이 종료하며, `READY`만 등록된 canary 실행과 학습 경로로 연결한다. 완료 후 재호출은
저장된 결과를 반환한다. runtime 중단은 같은 operation journal로 복구하므로 새 추론 작업을
제출하지 않는다. 최대 16 pass·900초 경계에서 불명확한 작업은
`WAITING_OWNER_RECONCILIATION`으로 남기며 성공으로 간주하지 않는다.

이 프로그램 연결 자체가 새 하드웨어 admission을 부여하지 않는다. canonical read-set이
필수인 정책에서는 launcher·config·schema·runtime dependency closure를 고정한 v2 등록만
받아들인다. 운영 canonical 저장소·read-set 등록과 실제 모델 handoff 계약은
각 owner에서 제공해야 한다. Dell 고정 진단에 필요한 cgroup 증거는 위 실장비 검증에서 확인했다.

2026-10-17 09:08 UTC에 이 사이클로 실제 DGX 추론을 확인했다. fresh dev-01 관측과
기존 메모리 표본 4개, 검사된 연구 그래프를 입력했고 등록 후보는 `candidate:keep` 하나였다.
첫 pass의 `GATED` 작업을 같은 ID로 재개하여 두 번째 pass에서 `SUCCEEDED`와 예약 반환을
확인했다. 결과 검증은 `VERIFIED`, 배치 판단은 `HOLD`였으며 runtime은 호출하지 않았다.
job은 `job-2cd88a324a7e4476856faae06a514b03`, run은
`run-01cbdd6e049b4149877364f3b15da723`이다. owner가 기록한 추론 시간은 498.633ms다.
완료 후 재호출이 owner 효과 없이 같은 결과를 반환하고, 원래 placement·feedback 바이트가
유지됨을 확인했다. private journal은 `.local/rebalance-cycle/hold-20261017-0907.json`이다.
이는 실제 AI 연결과 재개의 증거이며, 여러 배치 간 선택 성능이나 이동 이득의 증거는 아니다.

## DGX의 실제 AI 판단 작업 연결

`scripts/rebalance_broker.py`는 `prepare → run → consume`으로 기존 DGX 모델에서
배치 후보를 선택하는 실제 작업을 실행한다. `prepare`는 등록된 배치의 하드 제약을 먼저
검사하고 최대 4개의 후보 ID와 실제 CPU/RAM/GPU·망 미관측 상태를 4KiB 이하로 요약한다.
모델은 후보 ID 하나만 반환한다. `consume`는 owner의 입력·코드·실행·서비스 신원을 검증한
뒤 원래 문맥과 현재 시각으로 `make_plan`을 다시 실행한다. 배치 변경을 실행하지 않는다.

실제 운영 원장은 systemd `resource-observe.service`와 `resource-dispatch.service`의
`WorkingDirectory`에서 확인한 **METAHUMOTONIC_DASHBOARD**의 기본 원장이다.
OMC 연구 소유자인 THE_GREAT_FLOW의 다른 체크아웃에 별도 예약 원장을 만들지 않는다.
브리지는 선택한 경로가 두 서비스의 실제 owner와 다르면 실행을 거절한다.
관측·자동 배정 타이머와 다른 작업의 예약을 그대로 공유하며 새 template은 자동 배정 목록에
추가하지 않았다. `submit`은 큐 등록이고, 자원 예약과 실제 실행은 owner의 원자적 `dispatch`다.

등록 template은 `omc-placement-proposal/v1`이다. 기존 Qwen3-4B receiver를
DGX loopback 8001에서 사용하며 컨테이너 ID·시작 시각·부팅·모델 root·등록 digest·GPU UUID를
확인한다. 실제 Docker 내부 8000 → host 8001 매핑을 읽고 요청 전후 모델 API도 대조한다.
vLLM은 관측 당시 0.25.1이며 모델 revision은 미관측이다. mutable image tag를 불변 판본으로
취급하지 않는다. HTTP proxy·redirect와 임의 URL을 허용하지 않는다.

클라이언트는 CPU 1코어 상당 quota, RAM max 1GiB/high 768MiB, swap 0, tasks 16,
실행 30초, 출력 최대 128토큰으로 제한한다. **기존 vLLM 서버의 RAM·VRAM은 이 클라이언트
cgroup 밖에 있다.** 이 예약은 GPU 독점이나 모델 메모리 예약을 뜻하지 않는다. 클라이언트
취소만으로 서버의 GPU 요청 종료까지 증명했다고 하지 않는다. timeout은 owner 상태를 조회하고
확인된 범위만 처리해야 한다. 이번 정상 실행은 응답과 클라이언트 종료를 모두 확인했다.

2026-10-16 실제 실행 `job-8c599e4ebfd34a1c8b72a59b4df69cb9`는
`run-da8104fbdb1c446cb4e6fa35e4c89a71`로 성공했다. 출력 9토큰, HTTP 요청과 이후 신원·결과
검증을 합한 시간은 **499.27ms**, 클라이언트 memory peak는 **40,357,888 bytes**였다.
해당 cgroup의 memory.events는 모두 0이었고 종료 확인 뒤 공통 예약을 반환했다.
이 시간은 순수 GPU kernel 시간, 전체 큐·SSH 비용 또는 클러스터 성능 개선치가 아니다.

입력은 실제 OMC에 등록된 449바이트 원문의 content-pin 검증 작업과 두 호스트의 현재 관측을
참조했다. 다른 장비의 작업 예약 예산과 망 성능이 확인되지 않아 **유지 후보 하나만** 통과했고,
모델의 `candidate:keep`을 다시 검사한 결과는 `HOLD`였다. 원문과 기존 USL graph는 동일했다.
HSWM canonical read-set은 `NOT_CONNECTED`로 표시했고 HSWM 쓰기는 수행하지 않았다.
이 실행은 실제 GPU 판단·공통 예약·결과 소비 경로의 연결 근거다. 후보 선택 품질이나 자원
리밸런싱 효과를 평가한 실험이 아니며, 운영 모델·데이터·프로세스를 이동하지 않았다.

실제 owner 작업의 AllocationBundle 그래프는 locked rdflib 7.1.4·pySHACL 0.30.1로
RDF 왕복과 로컬 SHACL 검사를 통과했다(`conformant=true`, 71 records). 원본과 왕복 의미
digest는 `49981a041acc8972b0ba742b08389d5cd704d3aa7f330fffe38cd585d2378f16`으로 같았다.
이 검사는 자원 배정 기록의 로컬 교환 profile에 대한 것이며 HSWM 전체 적합성 검사가 아니다.

```sh
python3 scripts/rebalance_broker.py --help
python3 scripts/rebalance_broker.py prepare --help
python3 scripts/rebalance_broker.py run --help
python3 scripts/rebalance_broker.py consume --help
python3 deploy/install_dgx_proposer.py --help
```

DGX 배포기는 실제 owner의 실행 lock과 로컬 예약을 확인하고, 등록된 4개 소스를 해시로
검증해 교체한다. controller를 마지막에 전환하며 기존 run·모델·타이머·DB는 보존한다.
이전 코드의 한 벌은 DGX `omc-proposer-backup-latest`에 남는다. 비공개 등록·원본 요청·
최신 실행 결과는 ignored `.local/rebalance-dgx/`와 owner의 기존 원장에 둔다.
판단 작업의 시간은 실제 이동 대상 작업의 service time 학습에 섞지 않는다.

## 등록 CPU 작업과 공통 예약 원장 연결

`scripts/rebalance_corpus.py`는 선택한 OMC 원문을 각각의 UID·URI·UTF-8 바이트
해시를 가진 JSONL로 고정한다. 최대 128개 문서, 총 4MiB이며 사용자 원문과 AI 문서를
합쳐 새 주장을 만들지 않는다. 기존 state의 `semantic_context`를 그대로 보존한다.
`prepare`로 입력을 만들고, 기존 owner의 `shared_storage.py put`으로 검증된 NFS
namespace에 복사한 뒤 `bind`로 같은 바이트의 `stream` 또는 `local` 프로필을 고정한다.

`scripts/rebalance_workload.py`는 Dashboard의 등록 CPU corpus template을
실행한다. 실제 systemd observe/dispatch 서비스의 WorkingDirectory가 가리키는
checkout을 확인하고 그 owner의 기본 원장만 사용한다. 별도 예약 DB를 만들지 않는다.
입력·정책·실행 코드와 OMC 문맥을 intent에 고정하고, 기존 브로커의
submit → 원자적 admission/dispatch → reconcile을 호출한다. 응답이 끊기면 같은
idempotency key와 job ID로 이어받는다. 확인되지 않은 종료를 자원 반환으로 바꾸지 않는다.

`consume`은 실제 owner 원장의 현재 작업을 다시 읽고, 제공된 작업 snapshot과
일치하는지 확인한다. `rebalance_workload_evidence.py`가 입력·실행·boot·systemd
제한·결과 파일·독립적으로 계산한 문서 coverage·예약 반환을 검증한다. PVE 물리 RAM,
dev-01에서 보이는 RAM, CT307과 사용자 cgroup 상한을 각각 독립 제약으로 기록한다.
이 수치를 더해 클러스터 총 여유 RAM으로 만들지 않는다.

```sh
python3 scripts/rebalance_corpus.py prepare --help
python3 scripts/rebalance_corpus.py bind --help
python3 scripts/rebalance_workload.py run --help
python3 scripts/rebalance_workload.py consume --help
```

`run`은 한 번의 제한된 진행 단계다. `RECONCILE_SAME_JOB`이면 동일한 bundle,
operation 경로, key로 재실행한다. `CONSUME`는 결과 검증 단계로 진행하라는 뜻이다.
관측된 시간에는 worker gate 대기, 입력 무결성 확인, staging, payload 실행의 구분이
있다. 모델 응답 시간이나 coordinator 왕복 시간을 payload 성능 학습값으로 섞지 않는다.

이 연결의 실행 권한은 해당 CPU 문서 검사 작업에 한정된다. 결과는 `placement_executed=false`,
`admission_grant=NONE`이며 범용 배치용 `OWNER_SCHEDULABLE` 관측이나
`rebalance_runtime`의 이동 완료 receipt로 승격하지 않는다. 아래의 DGX 경로는 같은
유한 작업을 다른 호스트에 새로 제출하며, 장기 실행 프로세스나 GPU 모델 이동은 후속 구현이다.

2026-10-16 실제 검증에서는 문서 22개와 사용자 원문 3개를 242,871바이트의 JSONL로
고정했다. 같은 NFS 입력을 두 프로필에서 순차 실행했고 두 작업 모두 `SUCCEEDED`,
`reservation_active=false`였다. 결과 artifact의 문서 수·coverage·문자 수·원문 해시가
일치했고 local 프로필의 실제 복사본 바이트도 다시 검증했다.

| 프로필 | worker 전체 시간 | staging | payload 실행 |
| --- | ---: | ---: | ---: |
| NFS 직접 읽기 (`stream`) | 6.962 ms | 0 ms | 3.228 ms |
| 로컬 복사 후 읽기 (`local`) | 28.332 ms | 10.540 ms | 3.513 ms |

worker 전체 시간은 gate 대기·입력 검사·helper 준비/검사 등도 포함하며 외부 큐와
coordinator 왕복은 제외한다. 프로필당 한 번, 캐시 초기화 없이 실행한 관측이다.
이 작은 입력에서 복사 비용이 컸다는 증거이며 일반적인 속도 향상이나 물리 망 대역폭을
입증하지 않는다. 두 작업은 CPU 100%, RAM 최대 256MiB/high 192MiB, swap 0,
TasksMax 16, 최대 120초로 제한됐다. 실행 후 미반환 예약은 0건이었고 기존
rebalance state와 placement state는 실행 전과 정확히 일치했다. HSWM read-set은
기존 `NOT_CONNECTED` 상태를 보존했다.

실제 job은 `job-8d4ec99365724c56bbd5b1b11f8c9911`과
`job-dfed2edd77e24396ac24dc076303590e`다. private 원본 bundle·작업·검증 결과는
ignored `.local/rebalance-workload/`에, 권한 있는 실행 기록은 owner의 기존 원장에 있다.
새 테스트 17개와 전체 회귀 검사 201개 중 200개가 통과했다. 기본 Python에
RDFLib/pySHACL이 없어 선택적 CHU reference 검사 1개는 건너뛰었다. placement graph와
모듈 manifest 검사도 통과했다. 상태 보존 비교는 JSON 내용 및 canonical digest 기준이다.

## 제한형 호스트 비교와 피드백 루프

`dgx-research-corpus-audit/v1`은 동일한 corpus를 DGX의 CPU에서 실행한다.
UTF-8 입력 최대 1MiB를 기존 SSH 경로의 stdin으로 전달하고, 원격 controller가
해시로 고정한 spec 파일을 만든다. worker argv에는 그 파일 경로와 digest만 넣는다.
큰 문서의 argv 길이 제한과 기존 GPU 진단의 4KiB 입력 제한을 분리했다.
예약은 같은 Dashboard 원장을 사용하며, DGX RAM·모든 공유 cgroup 조상·CPU 제약을
검사한다. 이 CPU 작업의 allocation에는 GPU device나 VRAM 예약을 넣지 않는다.

`rebalance_remote_corpus_evidence.py`는 원격 결과 바이트와 독립 계산한 coverage,
실행 코드 묶음, systemd 제한·invocation·boot, 실행 당시의 관측과 조상 예산을 검증한다.
dev-01은 RAM 256MiB/high 192MiB·120초, DGX는 1GiB/high 768MiB·30초이며
둘 다 CPU 100%·swap 0·TasksMax 16이다. 서로 다른 등록 프로필의 측정이므로 같은
자원 조건에서의 CPU 성능 비교로 해석하지 않는다.

`rebalance_feedback_loop.py`는 두 경로의 같은 입력·원문 목록·기대 결과·semantic
context를 고정하고 A-B-B-A 순서로 실행한다. 두 쌍 모두 미리 정한 절대·상대 이득을
충족하면 B-A-A-B 확인 단계를 수행한다. CLI 기본 절대 이득 기준은 5ms이며 상대 기준은
0%다. 아래 실측에서는 상대 기준을 명시적으로 10%로 고정했다. 최대 실행은 8회,
기본 시간 예산은 1,800초다. 확인이 부족하거나 실패하면 baseline을 유지한다.
확인 단계의 회귀는 baseline routing policy로 복귀한다. 이 정책은 다음 새 작업의
경로를 뜻하며, 실행 중인 프로세스나 모델 메모리를 옮기지 않는다.

한 `step`은 새 작업을 최대 한 개만 제출한다. state lock과 durable intent 뒤에
owner를 호출하고, UNKNOWN은 동일 job으로만 재조회한다. 시간 예산이 지나도
이미 제출한 작업의 확인 경로는 유지한다. owner source·policy pin은 제출 전에 비교한다.
boot·자원 domain 구조는 각 경로의 첫 검증 결과에서 고정하고, 이후 결과 검증 후
변화가 발견되면 cohort를 무효화한다. 관측 시각과 여유량은 매 admission에서 새로 확인한다.
기존 USL 그래프와 HSWM 문맥은 그대로 보존하며, 현재 HSWM 연결 상태는
`NOT_CONNECTED`다.

점수는 명시적으로 `WORKER_PHASES_ONLY`다. `wait + stage + run + verify`의 합이며
외부 큐, SSH 업로드, admission·controller 왕복을 포함하지 않는다. 이 루프의 결과만으로
망 대역폭·클러스터 전체 처리량·최적 배치를 주장하지 않는다. 다음 비용 모델에는
동일한 경계에서 측정한 실제 전송과 큐 비용을 추가해야 한다.

```sh
python3 scripts/rebalance_corpus.py bind --help
python3 scripts/rebalance_feedback_loop.py init --help
python3 scripts/rebalance_feedback_loop.py step --help
python3 scripts/rebalance_feedback_loop.py status --help
```

배포는 `deploy/install_dgx_proposer.py`가 기존 원장의 execution lock과 원격 drain을
확인하고 다섯 파일의 digest를 검증한다. 파일 교체 후 capability를 다시 읽고 실패하면
기존 파일과 proposer registration을 복구한다. 상주 모델·timer·원장은 변경하지 않는다.

### 2026-10-16 호스트 비교 결과

`corpus-hosts-20261016c`에서 고정된 문서 25개·242,871바이트를 A-B-B-A 순서로
실행했다. 네 작업 모두 `SUCCEEDED` 및 독립 검증 `VERIFIED`였고 예약을 반환했다.
입력 digest, 결과 coverage, semantic context가 네 번 모두 일치했다.

| 순서 | 등록 경로 | worker phase 합계 |
| --- | --- | ---: |
| A1 | dev-01 / stream | 6.306 ms |
| B1 | DGX / inline | 3.367 ms |
| B2 | DGX / inline | 5.593 ms |
| A2 | dev-01 / stream | 6.830 ms |

대응하는 두 쌍의 차이는 2.940ms와 1.237ms로, 사전 고정한 5ms 기준에 미달했다.
최종 결정은 `HOLD / BASELINE_RETAINED`이며 BAAB 확인 실행이나 경로 전환은 하지
않았다. 캐시 초기화·호스트 격리·순서 무작위화 없이 측정한 서로 다른 등록 프로필의
worker 시간이다. 전송과 외부 큐를 포함한 완료 시간이나 일반적인 CPU 우위를 뜻하지 않는다.

앞선 cohort 두 개도 보존했다. 첫 cohort는 DGX worker의 CLI 인자 수 검사 오류로
실패한 실행을 제외하고 `HOLD`했다. 두 번째는 성공한 DGX 결과를 OMC가 owner profile의
`:stream` 접미사 불일치로 거절해 `INVALIDATED`했다. 두 결함을 고친 뒤 새 cohort로
검증했으며, 과거 실패 결과를 성공 기록으로 바꾸지 않았다. 별도 검토에서 8회 확인 성공 시
활성 경로 값을 갱신하지 않는 분기도 수정했고 해당 경로는 회귀 테스트로 확인했다.

검사 시 공통 원장 25개 작업의 활성 예약은 0개였다. 기존 rebalance state와 placement
state의 원시 파일 SHA-256은 실행 전후 같았고, HSWM `NOT_CONNECTED`도 유지됐다.
원본 evidence·job/run ID·phase 시간·전후 해시는 ignored
`.local/rebalance-feedback/live-final-check.json`과 `state-final.json`에 있다.
OMC 전체 테스트는 217개 중 216개 통과, 선택적 RDF/SHACL 검사 1개 skip이다.
후속 활성 경로 수정은 새 회귀 사례를 포함한 loop 테스트 9개로 추가 검증했다.

### 조정자 관점의 완료 비용

`--score-scope COORDINATOR_OBSERVED_COMPLETION/1`을 선택하면 첫 `run()` 호출 직전부터
최종 결과의 독립 검증이 끝날 때까지의 경과 시간을 사용한다. 기본
`WORKER_PHASES_ONLY`와 과거 cohort는 유지되며 두 종류의 점수를 합산하거나 섞지 않는다.
새 경계에는 제출·입력 전달·admission·실행·조회·결과 검증과 재조회 사이의 공백이 포함된다.
이 시간은 조정자가 검증 완료를 확인하는 비용이며, worker의 실제 종료 시각은 아니다.

`rebalance_cost.py`는 Linux boot ID·time namespace·clock 구현과 측정 코드 판본을 고정한
`monotonic_ns()` 차이를 사용한다. 서로 다른 호스트의 wall clock은 빼지 않는다.
owner의 `submit`·`dispatch`·`show`·`reconcile` 호출별 횟수·경과 시간·오류 횟수도
진단용으로 보존한다. 이 호출 시간은 이미 전체 시간 안에 포함되므로 다시 더하지 않는다.
전송과 큐 대기 각각의 시간, 물리 RTT·대역폭은 아직 분리 측정하지 않는다.

각 pass 시작을 먼저 저장하고, pass 실행 시간과 pass 사이 공백의 합이 전체 시간과
정확히 일치하는지 확인한다. 완료한 pass 이후 같은 시계 범위에서 재개할 수 있다.
미완료 pass를 발견하거나 시계·측정 코드가 바뀌면 비용은 `UNAVAILABLE`이다. 기존 job의
결과와 예약 반환은 계속 확인하지만 그 비용 표본은 선택에서 제외하고 `HOLD`한다.
비용 관측은 최대 128 pass로 제한하며 기존 작업 수·시간 예산과 UNKNOWN 재개 규칙도 유지한다.

경로 비교에는 두 표본의 재조회 공백 합을 보수적 여유로 적용한다. 원래 시간 차이에서
이 여유를 뺀 이득이 절대·상대 기준을 모두 충족해야 후보가 된다. 확인 단계도 같은
조건을 적용한다. 이 여유는 통계적 신뢰구간이나 실제 종료 시각의 오차 추정치가 아니라,
희소한 관측만으로 작은 성능 차이를 선택하지 않게 하는 차단 조건이다. 공백을 뺀 시간을
실제 작업 지연으로 주장하지 않는다. 후보 계산·첫 source pin 검사·최종 정책 결정과
상태 직렬화 등 측정 구간 밖의 비용도 전체 사용자 요청 시간으로 확대하지 않는다.

시계의 차이만 사용한다는 선택은 [Python의 monotonic clock 계약](https://docs.python.org/3/library/time.html#time.monotonic_ns)을
따른다. 전체 operation과 포함된 하위 operation의 측정 경계는
[OpenTelemetry Trace API](https://opentelemetry.io/docs/specs/otel/trace/api/)를 참고했으며,
OTel SDK를 설치하거나 원격 telemetry를 전송한 것은 아니다.

2026-10-17 초기 검사에서는 thin-pool 임계값 때문에 managed 실행이 거절됐다. 이후
관리 실행이 허용된 시점에 실제 coordinator scope의 네 번 비교를 완료했다. 두 쌍의 이득은
각각 -643.95ms, -1293.30ms였고 재조회 공백 여유는 약 60,038ms, 60,040ms였다.
결과는 `HOLD / BASELINE_RETAINED`, pending 작업은 없다. 작은 차이를 개선으로
승격하지 않았으며 이전 worker-only 결과와 섞지 않았다. private 근거는
`.local/rebalance-feedback/cost-state-20261017.json`에 보존했다.

아래는 같은 비교를 새 등록 입력으로 재현하는 명령 형식이다. 기존 state가 있으면 먼저
조회하고 init을 반복하지 않는다. managed 실행의 전역 임계값·동시 실행 한도는 유지한다.

```sh
proxmox-scratch run omc-coordinator-cost-tests --max-bytes 67108864 --timeout 600 -- \
  python3 -m unittest discover -s tests -v
python3 scripts/rebalance_feedback_loop.py init \
  --loop-id corpus-costs-20261017 \
  --baseline-bundle .local/rebalance-workload/stream-bundle.json \
  --challenger-bundle .local/rebalance-feedback/dgx-bundle.json \
  --state .local/rebalance-feedback/cost-state-20261017.json \
  --score-scope COORDINATOR_OBSERVED_COMPLETION/1 \
  --max-attempts 8 --max-wall-seconds 1800 --min-gain-ms 5 --min-gain-fraction 0.1
proxmox-scratch run omc-coordinator-cost-live --max-bytes 67108864 --timeout 900 -- \
  python3 -u .local/rebalance-feedback/run_live.py .local/rebalance-feedback/cost-state-20261017.json
```

이 명령은 기존 private bundle과 30초 재조회 driver를 재사용한다. 새로운 비교에는 fresh
owner 관측·source pin과 결과 검증이 필요하며 과거 성공 기록이 새 실행을 허가하지 않는다.

## 실제 운영 전에 해결할 문제

[망 기반 CHU](NETWORK_CHU.md)는 개인 망 등록과 세 호스트의 실제 관측·GB10·공유 자원 제약·방향별 연결을
네이티브 CHU_OS v0.1 표현으로 구성한다. observation CLI의 `--network-chu`가 이를 읽고
source snapshot CID를 보존하며 유효한 실측 경로만 전달한다. 미측정 링크와 UNKNOWN
admission을 그대로 유지하므로 이 연결만으로 새 이동이 허용되지는 않는다.

1. **이동 가능한 작업 계약.** immutable 데이터 복사, 무상태 서비스 재시작, GPU 모델
   replica, 체크포인트 작업, live DB는 서로 다른 owner 실행기가 필요하다. 메모리 복사만으로
   프로세스의 소켓·잠금·RNG·외부 부작용을 복원할 수 없다.
2. **관측 범위와 예약 경쟁.** 컨테이너가 본 CPU/RAM을 물리 클러스터 전체로 확대하지
   않는다. 이동 중 외부 스케줄러가 같은 자원을 쓰는 문제는 owner의 원자적 lease/fencing으로
   막아야 한다. OMC 내부 lock 하나만으로 외부 경쟁을 해결했다고 할 수 없다.
3. **예측과 학습 자료.** 모델·입력 크기·양자화·배치·캐시·GPU 프로필별 성능 차이를
   실제 작업에서 수집해야 한다. 회귀 모델을 만들었다는 사실과 예측/리밸런싱 성능 개선은
   다르다. 기준 배치, 미노출 구간의 shadow 비교, 작은 canary와 rollback 기준이 필요하다.
4. **망과 공유 자원.** 링크 공칭 속도와 실제 전송률은 다르며 비대칭일 수 있다.
   공통 NIC·스위치·PCIe 루트·메모리 컨트롤러를 공유하는 경로의 동시 혼잡은 별도 모델이
   필요하다. 현재 방향별 예산 검사를 이러한 공유 병목의 완전한 모델로 보지 않는다.
5. **진동과 실패.** 최소 이득·cooldown, 준비 중 이중 메모리, checkpoint 비용,
   예약 만료, 통신 단절, coordinator crash, owner commit 후 상태 기록 실패를 함께 다룬다.
   분산 owner와 로컬 상태 사이의 완전한 단일 트랜잭션은 없다. 원복도 실패할 수 있으므로
   미해결 작업을 남기고 새로운 이동을 차단해야 한다.

다음 운영 연결은 조정자 관측에 포함된 전송·큐·admission 비용을 owner가 구간별로
분리 측정하고, 입력 크기와 동시 부하에 따른 경로 선택을 검증하는 것이다. 운영 GPU 모델이나
활성 DB의 자동 이동은 별도의 owner 계약과 실측 검증 전까지 미구현이다.

## 검토한 공식 근거

2026-10-16 확인. 원천 설명을 적용한 설계 판단이며, OMC가 해당 시스템을 도입했다는
뜻이나 성능 우위의 근거는 아니다.

- [Kubernetes Scheduling Framework](https://kubernetes.io/docs/concepts/scheduling-eviction/scheduling-framework/):
  배치 선택과 binding, 예약 및 실패 시 해제의 경계를 참고했다.
- [Kubernetes Topology Manager](https://kubernetes.io/docs/tasks/administer-cluster/topology-manager/)와
  [Memory Manager](https://kubernetes.io/docs/tasks/administer-cluster/memory-manager/):
  CPU·메모리·장치의 NUMA 결합과 시스템 예약량을 자원 제약으로 다룬다.
- [NVIDIA DCGM entities](https://docs.nvidia.com/datacenter/dcgm/latest/learn/core-services/entities-and-groups.html)와
  [topology and links](https://docs.nvidia.com/datacenter/dcgm/latest/learn/core-services/topology-and-links.html):
  GPU 식별 및 연결 상태와 측정된 전송 성능을 구별한다.
- [Ray placement groups](https://docs.ray.io/en/latest/ray-core/scheduling/placement-group.html):
  작업 묶음의 자원 예약과 locality 정책을 참고했다.
- [Qwen3 공식 설명](https://qwenlm.github.io/blog/qwen3/)과
  [vLLM reasoning outputs](https://docs.vllm.ai/en/stable/features/reasoning_outputs/):
  제한된 후보 ID 선택 요청에 `chat_template_kwargs.enable_thinking=false`를 사용했다.
  반환 JSON의 형식과 후보 소속은 별도 코드로 검사한다.

### 저장된 경로 판정 재검토

다음 개발자가 원장에 적힌 결론을 다시 쓸 때는 `python3 cli.py rebalance review --state <피드백 원장>`으로 검토한다. 성부가 보관한 시도 순서와 예산 안에서 성령이 돌려준 실행 근거를 읽고, 성자의 기존 판정 기준을 다시 적용하는 읽기 전용 명령이다.

수용 기준은 두 비용 범위에서 검증된 시도만으로 당시 경로와 이득을 재계산하고, 검증할 수 있는 해시와 요약값을 대조하는 것이다. 같은 작업 ID가 두 번 쓰였거나 노드가 재시작돼 표본 조건이 바뀌면 해당 비교를 거절해야 한다. 실패한 시도와 중간 후보는 보관하고 최종 경로 선택은 미확정으로 표시한다. 점수 판정에 도달한 원장이라도 연결된 원본 입력 파일이 사라지면 재검토가 막힌다. 검토는 당시의 입력·측정 범위에서만 유효하다.

종료 코드 0과 `REPRODUCED`는 보관된 근거로 당시 선택을 다시 얻었다는 뜻이다. 출력에는 근거의 상태 해시, 시도별 작업 ID·점수, 관측 범위, 두 경로의 이득과 선택된 경로가 있다. 종료 코드 1과 `INCOMPLETE`이면 중단 사유와 검토한 시도까지만 인계한다. 원본 불일치·점수 변조·중복 근거는 종료 코드 2와 `BLOCKED`로 돌려준다. 상태 파일과 연결된 입력은 읽기만 하며, 일치 판정은 기록의 진본성이나 현재 장비의 속도를 보증하지 않는다.


<a id="corpus-follow-up"></a>
### 재현한 선택으로 다음 비교 시작

`omc rebalance feedback follow-up`은 이전 비교 원장을 다시 검토하고, 재현한 최종 경로 UID와 그 작업 묶음을 새 비교의 첫 기준으로 고정한다. 새 원장에는 이전 원장 해시, 사용한 판정 프로그램 판본, 이전 작업 ID가 남는다. 입력 자료·측정 범위·채택 기준은 이어 쓰고, 시도 횟수와 경과 시간은 새 회차에서 집계한다.

```sh
omc rebalance feedback follow-up --prior-state previous.json --loop-id next-comparison \
  --state next.json --max-attempts 8 --max-wall-seconds 1800
omc rebalance feedback status --state next.json
```

위 명령은 로컬 계획을 만든다. 실제 실행을 맡은 소유자의 `feedback step`은 첫 제출 전에 소스·정책 판본을 대조한다. 달라지면 `OWNER_SOURCE_PINS_CHANGED`로 중단한다. 후보가 확인 중이거나 중단된 비교는 새 기준을 만들 수 없다. 과거 포맷은 저장된 영수증으로 결론을 재현하며, 당시 판정 프로그램 해시가 없는 경우 `recorded_program_sha256`에 `null`을 표시한다.

12월 11일에 작업기 시간 원장과 조정기까지 포함한 시간 원장에서 각각 네 건의 영수증으로 기존 경로 유지 판정을 재현했다. 두 후속 계획 모두 첫 기준으로 그 경로를 읽었고, 현재 Dashboard 소유자 파일의 해시 8개가 달라 첫 작업 제출 전에 중단됐다. 당시의 선택 근거는 재사용됐으며, 현재 하드웨어의 성능 이득은 아직 미측정이다.
