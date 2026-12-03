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
