# D04 고정 회차 예산 승인과 미제출 판정

2026-12-06 UTC · SECONDARY_AI 실행 관측. D04 `d04-test-credit-20261126-01`에 한해 WSL 1회, 최대 1,200초·10 TEST_CREDIT의 시험 예산이 승인됐다. 직전 제안과 직접 응답은 HOH 소유 기록에서 구분해 보존했다. [사용자 원문](user-verbatim.txt) · [HOH의 회차 범위](https://github.com/gj3447/HOH/blob/35fd2669e185bf6ef423bbb03fa0650738395088/sources/d04-wsl-test-credit-20261206.md)

| 단계 | 원 소유자에서 확인한 결과 |
|---|---|
| 이전 효과 조회 | HOH의 해당 회차 예산 파일과 OMC의 로컬 run 디렉터리가 없었다. 조사한 기존 로컬 시험 원장 2개에서 동일 job을 찾지 못했다. WSL의 동일 ID 조회는 `Interpreter changed`로 거절돼 원격 기록의 존재 여부는 미확인이다. |
| 입력 확정 | HOH의 `package("verify")`에서 617개 파일, 3,338,240바이트, archive SHA-256 `4f6aea7a8c108ae19c791e7175c08dacdd785803abdacc18baf45a9106de66e5`를 재구성했다. 고정 규칙과 일치했다. base revision `8767780de62339c2c26a23a6865d378ea41fc4e8`, candidate `f70d7cb44e68aa8ca51a41aba29735033ffce29b34daf2f73ae6cb9c61417825`. |
| 검증기 확인 | HOH 로컬 검증기와 MHC 어댑터가 읽은 기대 SHA-256은 `ea097246e3e74158cc2fb4e3b4263eef8db71f4e056c7a49b56867cc6a9c3b61`이다. OMC 활성 자원 릴리스가 WSL에서 읽은 실제 검증기는 `51f0f0b4f1a701f6552aecf8b7cf281e2e14b25afe003e1e67a16b0907d55c19`, 디스패처는 `66dfeaeee0d12de67903dc40154ed3ade00171b27ac9055fe7d9056fdae3248b`였다. 읽힌 정책은 `2bda6142a7856ae65daca88e205f90ae62be7106c088e073d7fb8d26ef4749e5`다. |
| 입장 확인 | HOH 공유 사본의 직접 `plan`은 구 OMC 독자로 인해 카탈로그 스키마를 거절했다. 설치된 OMC 독자는 v2 카탈로그를 정상 판독했다. 이 독자로 조회한 WSL 소유자의 `status`와 동일 ID `show`는 모두 종료 코드 2, `REJECTED: Interpreter changed`였다. 설치 해시를 읽은 것만으로 실행 입장은 성립하지 않는다. |
| 판본 변경 영향 | 소유자 `configure_feedback_task.py --node windows-metahumo-wsl --impact-only`가 `PENDING_REQUESTS`를 반환했다. 직접 교체 영향은 대기 14건·미종결 1건이며, 이미 결속이 다른 105건은 별도 집합이다. W08 -02의 기존 요청 검토는 `PRESERVE_ORIGINAL_ROUTE_OR_OBTAIN_OWNER_REPLAN`, 병행 계획은 `WAITING_REQUIRES_OLD_OWNER_EVIDENCE`였다. |
| 이번 효과 | 제출·staging·예약·지급·환불을 호출하지 않았다. 이번 시도의 실행 0회, 사용 0 TEST_CREDIT이다. D04 전체 수용은 `NOT_EVALUATED`다. |

**재개 조건.** WSL 소유자가 인터프리터 결속을 복원하고, 기존 요청을 원래 원장·가드로 재개할 수 있는 전환을 확인해야 한다. `python3 cli.py development bhgman d04 --probe`로 실제 검증기와 HOH 고정 판본을 대조한다. 일치하면 동일 ID의 기존 원격 효과부터 재조회한 뒤, 아직 사용되지 않은 승인 한도에서만 견적·입장·실행을 진행한다. 정상 원격 조회가 돌아오기 전에는 이미 실행됐는지 추측하지 않는다.

입력·작업기 판본과 예산은 [HOH 고정 캠페인](https://github.com/gj3447/HOH/blob/ffe86bc153d03ebcbd0a0c760e0d8e28df0801f9/scripts/feedback-cluster.py), 설치 판본 판독은 [OMC 소유 도구](https://github.com/gj3447/orbital-motion-cloud/blob/2bc9bc3a3998a2496f42fc4421c5d1e9a435679f/scripts/cluster_owner.py)에서 확인할 수 있다.
