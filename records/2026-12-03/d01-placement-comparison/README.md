# D01·D03·D05 임시 저장 위치 대조 실행 범위

## 사용자 원문

`user-verbatim.txt`는 2026-12-03 현재 대화의 최신 사용자 원문을 보존한다.

> ㅇㅇ 다음 작업 쭉 진행해줘봐 그 해결해야하는거 해결을 진행해줘야해 ㅇㅇ

## 기존 제안

직전 deadline campaign의 두 dev-01 실행은 같은 focused Vitest 단계에서 종료했다. 두 실행의 `npm ci --offline`는 통과했고 OOM·`memory.high`·`memory.max` 증가는 관측되지 않았다. 두 번째 실행은 `program-feed-chat-turns.test.ts:159`의 채팅 기록 보관·재조회·페이지 이동 검사가 5,000 ms를 넘었다는 비공개 오류 출력을 남겼다.

준비된 후속 제안은 같은 HOH worker, archive, 입력 형식, 3 GiB RAM 및 1,200초 제한을 사용하는 두 조건이다.

| 순서 | 고정 ID | 임시 저장 위치 | 총 저장 예산 |
| --- | --- | --- | --- |
| 1 | `d01-feedback-placement-20261203-01` | 기존 bulk 저장소 | 2 GiB |
| 2 | `d01-feedback-placement-20261203-02` | disk 2,080,374,784 bytes와 owner tmpfs 67,108,864 bytes | 2 GiB |

각 회차는 최대 1,200초이며 두 회의 누적 한도는 2,400초다. 기존 `d01-feedback-scratch-20261126-*`와 `d01-feedback-deadline-20261129-*` ID, ledger, 잔여 시간은 이 범위에 사용할 수 없다. 후속 owner campaign은 별도 ledger와 이 두 ID를 결속해야 한다.

## 적용 해석

이 기록은 `SECONDARY_AI`가 사용자 원문을 위 paired bulk·tmpfs 두 조건의 한정된 진행 의사로 해석한 결과다. 사용자 원문은 owner budget 등록, ID 발급, 자원 admission, 실행 성공, timeout 원인의 확정, 성능 우위, D03 시간 예측 수용을 스스로 증명하지 않는다.

실행 전 HOH는 기존 5초 Vitest 기준에서 실패 원인을 분리하거나 수정안을 검증하고, 두 별도 ID와 archive·worker revision·SHA-256·입력·누적 예산을 owner ledger에 등록한다. OMC는 그 뒤 각 조건의 새 plan, run ticket, native receipt, verifier·collector 결과, cgroup·PSI, lease 반납을 같은 실행 ID에 결속해 읽는다.

## 12월 3일 bulk pre-worker 대조

bulk `-01`은 plan ticket과 3 GiB admission 뒤 project 전체 storage count가 90초를 넘어 worker 실행 전 terminal refusal이 됐다. 같은 project의 scoped full count는 46.919534초에 complete했고 177,907,228,672 bytes를 반환했다. 20초 warmup helper는 실패해 accounting 값으로 쓰지 않았다. 추가 128 MiB RAM·16 MiB storage canary는 CPU load gate에서 300초 기다린 뒤 명령과 영수증 없이 끝났다.

이 기록은 bulk `-01`의 same-ID retry, tmpfs `-02` 발급, verifier·collector 성공이나 timeout 원인의 확정을 뜻하지 않는다. owner가 complete accounting과 동일 ID recovery 계약을 확정할 때까지 paired workload는 진행하지 않는다. 원시 대조 값은 `measurement.json`에 고정했다.

## 후속 영수증 대조 준비

수집기는 두 조건의 `run.json`, native receipt, worker result와 사전 plan을 ID별로 읽어 다음을 같은 행에 둔다.

- planner 관측 시각과 `execution_binding_sha256`
- owner ledger·archive·worker revision·worker SHA-256·입력 SHA-256
- native 시작·종료·반납, cgroup peak·OOM·PSI
- verifier·collector 상태와 5초 검사 결과
- tmpfs 조건의 비공개 placement digest·발급 memory/disk budget

한 조건의 실패, 미관측, `UNKNOWN`, `START_INTENT`, lease 잔존은 성공·0초·성능 우위로 바꾸지 않는다. 두 ID가 terminal이 아닌 동안 두 번째 결과를 다음 선택 표본으로 사용하지 않는다.

## OMC 회귀 검증

입운구 전용 Mac CI `omc-core-4f9b4a1c772c642d`에서 375개 중 372개가 통과했고 3개를 건너뛰었다. 실패와 오류는 0개였다. Linux 부팅 ID와 볼륨 결속을 사용하는 테스트는 해당 시스템 관측을 fixture로 제공해 macOS에서도 같은 검사를 수행한다. D01 루프는 `--probe`로 128 MiB canary의 입장 가능 여부를 읽으며, 계측 실행과 HOH 대조에는 각 소유자의 원장을 사용한다.

## 09시 재개 검증

2026-12-03 09:07 UTC에 dev-01에서 RAM 128 MiB와 저장소 16 MiB를 요청해 `/usr/bin/true`를 제출했다. 이때 CPU load1은 37.66이었고 입장 상한은 12였다. FIFO 대열에 선행 요청이 있었다. 09:22 UTC에 900초 대기가 종료됐다. 종료 코드는 125였고 자식 프로세스·예약·새 영수증은 각각 0건이었다. 검증에는 프로젝트 전용 후보 실행기를 사용했다. 후보 SHA-256은 `415ec30b4d7d6baa5d56374c9d0024b3428a9c57ccce8afaa68f5fff576d9daf`이고 대기 결과는 `.local/ops/d01-recovery-20261203/090705Z/result.json`에 있다. 09:50 UTC에 등록 실행기로 재조회한 load1은 20.67이었다. CPU와 FIFO 조건 모두 대기였다.

| 단계 | 확인한 기록 | 다음 조건 |
| --- | --- | --- |
| 저장소 검증 | 후보 작업은 입장 대기 종료. 기존 bulk 예약은 반납됨 | 같은 프로젝트에서 작은 검증 작업의 종료·영수증·예약 반납 확인 |
| bulk 첫 ID 재개 | HOH 판독 `PRE_WORKER_STORAGE_REFUSAL`. 원장 행 1개, 발급된 재개 허가 0개 | HOH가 기존 행에 단회 허가를 발급하면 OMC가 같은 ID·입력·티켓으로 재개 |
| tmpfs 두 번째 ID | HOH 판독 `UNISSUED` | HOH가 bulk의 새 작업 결과, 예약 반납과 누적 시간을 확인하고 두 번째 회차 1,200초가 남았을 때 발급 |

원래 bulk 예약에서 165.116255초를 사용했다. OMC는 남은 시간을 초 단위로 내림해 재개 실행기와 자식 작업에 최대 1,034초를 준다. 원본 기록과 입력·출력은 `preworker-recovery/original-*`에 보관하고 재개 출력은 `preworker-recovery/attempt-1/`에 쓴다. 첫 입장 대기, 중복 호출 및 결과 불명 상태에서 같은 허가로 작업기를 두 번 시작할 수 없다. 재개한 회차는 D03의 새 시간 예측 표본에서 제외된다.

HOH 발급·판독 판본은 private `codex/d01-placement-retry-20261203`의 `7001c263512be1387dde2793cd01b82fc280aa43`이다. OMC 실행기 판본은 `2b2da74c692465bcbddf5c467eb9c513a6fe4262`다. 기존 plan과 입력을 다시 읽어 dev-01·3 GiB 결속을 확인했다. 재개할 때 HOH의 `authorize-preworker-retry`에는 실제 검증 영수증 ID를 넘기고, OMC의 `launch run --recover-preworker`에는 기존 bulk 카탈로그와 `bulk/plan.json`, `bulk/input.json`을 그대로 사용한다. 기존 첫 발급 전용 조정기로 첫 ID를 재발급할 필요는 없다.

독립 Mac CI 실행 `omc-core-82825fb5badf826e`는 379개 중 376개 통과, 3개 건너뜀, 실패·오류 0개였다. 앞선 실행 `omc-core-b9322b97a45c3007`에서 소스 묶음에 Git 이력이 없어 실패했던 회귀 테스트를 임시 Git 저장소로 재현하도록 고쳤다. HOH의 발급·판독·연동 검사는 42개 중 39개 통과, 3개 건너뜀이다. 격리 연동 검사에서 OMC가 만든 재개 기록을 HOH가 읽어 원래 165.116255초와 모의 실행 118초를 합산했고, 임시 원장의 두 번째 ID를 발급했다. dev-01의 두 저장소 조건에서 5초 Vitest 검사를 실행한 결과는 아직 없다.
