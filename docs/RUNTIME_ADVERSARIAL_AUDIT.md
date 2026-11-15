# 입운구 자원 수명·RAM 입장·결과 복구 적대적 검증

## 코어 후속 수정과 실물 확인 — 2026-11-11

[사용자 범위 지시](../records/2026-11-11/core-resource-rebalancing/user-verbatim.txt)에 따라
HOH 제품 후속은 HOH의 `.usl/local/omc-product-handoff-20261111.json`에 분리했다.
메시지 도구는 standalone 세션 수신 경로 미지원으로 전송되지 않았다. 이 파일은 작업 인계이며
수신 담당자의 확인으로 표현하지 않는다. 아래 변경은 OMC 실행·자원 수명·복구 계약에 한정한다.

- **A1:** Linux unit의 원래 request 설명·InvocationID·cgroup을 결속한다. 종료가 확인되지
  않으면 UNKNOWN으로 유지하여 활성 작업 수와 RAM 예약에서 빼지 않는다. 같은 실행의
  재조회에서 unit/cgroup 종료가 확인된 뒤에만 종결한다. 클라이언트 강제 종료를 서비스
  종료로 대신하지 않는다. cgroup은 자손까지 포함하는 `populated`를 확인한다.
- **A2/A3:** native request digest, task, 입력, owner 판본, 메모리와 실행 조건을 전송 전에
  보존하고 최초 응답과 재조회에 같은 검사를 적용한다. 출력은 신원·크기 검증 뒤 저장한다.
  구형 미확정 실행에 원래 요청 근거가 없으면 새 응답에서 의도를 만들어 수락하지 않는다.
- **A6:** 실행 전 거절이 확인된 후보만 30초 동안 다음 선택에서 제외한다. 원래 의도·후보
  권한은 유지하고 명시적 `--on`은 다른 장비로 바꾸지 않는다. UNKNOWN은 재실행하지 않으며,
  모든 후보가 보류됐으면 WAITING으로 남는다. 실패 횟수·실행 이력을 초기화하지 않는다.

원격 Mac 회귀 `omc-core-56375b808801a773`은 **70개 중 68개 통과, native 입장 계약
A4/A5 두 항목은 expected failure**였다. OMC 소스 snapshot commit과 파일 해시를 고정했고
관련 오류·뜻밖의 성공은 0개다. 첫 원격 묶음의 Mac 명령 경로/누락 fixture 오류는 실패로
보존한 뒤 실제 설치된 hash 도구와 고정 JSON fixture를 사용해 다시 확인했다.

`live-recovery-01`은 실제 평가 VM과 Windows Job Object에서 응답 유실·취소 네 사례를
통과했다. 유실은 실제 완료 응답을 클라이언트에서 버리는 방식이다. 같은 ID 재호출은 새
작업을 시작하지 않았고 원래 결과를 재조회했다. 다른 입력의 같은 ID는 거절됐으며 취소 뒤
시험 parent/child 프로세스가 남지 않았다. 시험당 256MiB·120초 한도를 사용했다. 호스트
네트워크 차단·재부팅이나 다른 사용자의 작업 중단을 시험한 것은 아니다.

`live-fallback-04`에서는 Mac mini의 계획이 READY인 뒤 우리가 만든 점유용 canary를
시작했다. 그 owner가 실제 OWNER_BUSY를 반환하자 같은 probe ID·동일 입력이 MacBook에서
성공했다. native dispatch는 거절 1회와 실행 1회이며, probe의 실제 실행은 1회다.
거절된 owner의 probe 시작 표식은 없고, 대체 결과의 payload SHA·시작 nonce·key가 일치했다.
점유용 canary도 CANCELLED 및 잔류 프로세스 0개를 확인했다. 이 PASS에는 stale-ready
관측 주입 옵션을 사용하지 않았다. Mac의 메모리 제어는 RSS 표본 기반이며 Linux hard cap과 구분한다.

로컬 전체 보관량 계수의 native timeout과 다른 작업 점유는 별도 기록으로 보존했다.
원격-only coordinator는 이 작은 고정 canary의 Git/JSON/SSH 조정만 수행하고 실제 계산·
시간·메모리·저장 admission은 기존 원격 owner가 집행한다. 새 큐·자원 원장·daemon을 만들지 않는다.

Linux 종료 확인 판본 `cc7701f461ec7b2c643a3dbb72fa4abff4baa16ba5996eb6b6b450e5f09cf035`
은 평가 VM·DGX·Windows/WSL에 설치했다. 기존 worker·작업 목록·RAM/CPU/디스크 한도는 유지했다.
Windows/WSL은 처음에는 다른 작업과 owner lock 때문에 보류됐지만, 2026-11-11 후속 확인에서
유휴 상태와 잠금 해제를 확인한 뒤 같은 검증 판본으로 교체했다. 현재 runner/policy hash와
기존 자원 한도 일치도 실제 owner에서 되읽었다. 전체 OMC 기능 완료나 24시간 안정성 수용과는
구분한다. 정확한 적용 시각·실행기 영수증은 `.local/ops/core-rebalance-20261111/result.json`을 따른다.

**A4/A5의 native RAM 원자 예약·입장 계약 통일은 아직 미해결이다.** 장기 안정성도 기존
감독기의 24시간 조건과 OOM·namespace·관측 공백 기준을 그대로 유지하며, 위 단기 PASS로
대신하지 않는다. 원래 감사와 실패 근거는 아래에 보존한다.

수명 판정 참고: [systemd-run의 wait/collect 계약](https://www.freedesktop.org/software/systemd/man/latest/systemd-run.html).

## 수정 전 감사

2026-11-11 · Codex / SECONDARY_AI · 현재 작업 사본의 소스 검토와 오프라인 오류 주입.
기준은 [인역강의 브라우저 회수·RAM 예약 연구](https://github.com/gj3447/the-great-flow/blob/78e52372f417765363280509214f0dac724eddf8/data/research-organization/omc-memory-lifecycle-20261111/HOW_TO.md)다.
운영 코드·서비스·예약·금융 상태를 변경하지 않았다. 새로 추가한 것은 재현 검사와 이 보고서다.

**선택한 92개 검사 중 보호 동작 86개가 통과했고, 6개 반례에서 기대 계약을 만족하지 못했다.**
그중 RAM 원자 예약은 현재 문서에도 한계가 명시된 기능 미구현이며, 나머지는 종료·복구·배치 경로의
검사 누락 또는 동작 불일치다. 정상 경로의 통과를 오류 경로의 보장으로 확대하면 안 된다.
현재 운영 장비에 잔류 worker나 잘못된 결과가 발생했다는 현장 관측은 아니다.

## 먼저 고칠 사항

### A1 · P1 · 종료 요청 실패 후 미확정 실행이 예약 집계에서 빠짐

위치: `scripts/cluster_job.py` 561–578행과 `active()` 138행.

- 조건: Linux 실행의 `systemctl stop`이 exit 1로 실패하고, `systemd-run` client의 wait도 timeout한다.
- 오류 주입: 실제 service를 만들지 않고 native subprocess 경계를 mock했다. 별도 service는 종료되지
  않은 상황으로 두고, client process group만 SIGKILL되어 returncode=-9가 되는 경로를 실행했다.
- 관측: `run.json`은 `FAILED`로 저장되고 `active(p)`는 빈 목록을 반환했다. 따라서 다음 admission의
  active count와 RAM 예약합에서 빠진다. `systemctl stop` 반환 코드를 검사하지 않고 service cgroup의
  종료도 확인하지 않는다.
- 영향: client 종료와 작업 service 종료가 다른 오류 상황에서 살아 있을 수 있는 작업을 미집계한다.
  정상 `systemd-run --wait` 완료 경로가 모두 잘못됐다는 뜻은 아니다.
- 수정 방향: stop 실패/종료 미확인은 UNKNOWN 또는 DRAINING으로 보존한다. 원래 unit·invocation과
  cgroup의 실제 종료를 확인한 뒤 멱등 반환한다. 단순 `check=True` 추가만으로는 복구·반납 계약이 완성되지 않는다.
- 재현: `ReceiptAndTerminationAudit.test_failed_systemd_stop_cannot_release_a_possibly_live_worker`.

### A2 · P1 · 클러스터 재조회가 다른 job의 성공 결과를 수락

위치: `scripts/cluster_owner.py:reconcile`, 149–161행.

- 조건: 요청한 run ID는 `wanted`, 응답 key는 `another-job`이다. owner 판본과 input SHA는 같다.
  동일 archive를 여러 CI shard가 공유하는 상황을 모델링했다.
- 관측: input/owner 검사는 통과하고 잘못된 job의 stdout을 저장한 뒤 SUCCEEDED로 바뀐다.
  이 경로에는 응답 `key == run_id` 검사가 없다.
- 영향: 잘못 전달된 응답·혼선·손상에 대한 방어가 부족하다. 네트워크/실제 원격 상태를 바꾸지는 않았다.
- 수정 방향: 쓰기 전에 원래 key·native request digest·task·archive/revision·자원/기한을 결속해 비교한다.
  현재 alias를 원래 host UID로 되찾는 기존 보호는 유지한다.
- 재현: `ReceiptAndTerminationAudit.test_cluster_reconcile_rejects_another_job_with_the_same_input`.

### A3 · P2 · Windows 재조회는 최초 실행보다 계약 검사가 약함

위치: `scripts/windows_owner.py:execute` 73–99행, `reconcile` 102–120행.

- 조건: key와 input SHA 및 owner는 같지만 task는 unrelated-task, request SHA는 다른 값,
  memory_limit은 원래 요청 128MiB 대신 8GiB인 SUCCEEDED 응답을 넣었다.
- 관측: 재조회는 이를 수락했다. 최초 execute가 확인하는 task·request digest·memory limit을
  reconcile에서는 같은 수준으로 확인하지 않는다. active_processes_after=0 검사는 별도로 존재한다.
- 수정 방향: START_INTENT 전에 정확한 native request 또는 그 재계산에 필요한 필드를 보존하고,
  execute/reconcile이 동일한 결과 검증 함수를 사용하도록 한다. 출력 저장도 검증 뒤에 한다.
- 재현: `ReceiptAndTerminationAudit.test_windows_reconcile_rejects_changed_task_and_request_limits`.

### A4 · P1 설계 미구현 · dev-01 native 입장은 RAM 예약합을 검사하지 않음

위치: `ORCA_SETTING/scripts/storage_guard.py:try_admission`, 438–469행 및 `run_job`.

- 조건: 가용량 13GiB, 보호 floor 12GiB, 다른 두 프로젝트, 빈 슬롯을 같은 snapshot으로 관측한다.
  각 작업의 합법적인 hard cap은 8GiB이며 아직 실제 메모리를 charge하지 않은 상태다.
- 관측: native allocator는 두 lease를 허용한다. 선언 cap 합 16GiB가 관측 여유 13GiB를 넘는다.
  현재 RAM cap은 scope 실행에 연결되지만 입장 전 reservation 합에는 연결되지 않는다.
- 범위: 큰 RAM을 실제 할당하거나 OOM을 발생시키지 않았다. 즉시 OOM이 발생한다는 예측도 아니다.
  현재 owner 문서는 가용량 관측을 RAM 예약 원장으로 주장하지 않는다. **사용자가 원하는 원자 RAM
  예약 자동화에 아직 도달하지 못한 상태**라는 판정이다.
- 수정 방향: 같은 native admission lock에서 RAM 요구량을 lease에 기록하고 합계를 검사한다.
  보호 서비스·조상 예산·batch capacity를 함께 정하고 오래된 lease의 미지 RAM을 0으로 처리하지 않는다.
- 재현: `NativeAdmissionAudit.test_ram_commitments_cannot_exceed_available_bytes_before_workers_charge`.

### A5 · P2 · 같은 메모리 관측에서 직접 경로와 OMC 경로의 입장 판정이 다름

위치: native `resource_result`와 `scripts/program_launch.py:eligibility` 325–339행.

- 조건: 유효 여유 12.5GiB, floor 12GiB, 새 요청 1GiB다.
- 관측: native의 memory blocker는 없지만 OMC는 MEMORY_RESERVE를 반환한다.
  native는 시작 전 floor, OMC는 요청량을 더한 여유를 검사하기 때문이다.
- 영향: 경로에 따라 들어가거나 기다리므로 작은 작업의 지연을 설명하기 어렵다.
- 수정 방향: A4의 RAM 계약을 먼저 정하고 같은 prospective/atomic 판정 함수를 사용한다.
  OMC 검사를 단순 삭제하거나 floor를 내려 일치시키는 수정으로 끝내면 A4 위험이 커진다.
- 재현: `NativeAdmissionAudit.test_native_and_omc_agree_at_the_same_headroom`.

### A6 · P2 · 실행 직전 거절된 노드를 다시 고르고 대체 노드를 사용하지 않음

위치: `scripts/program_launch.py:run`, 547–550행과 589–591행, `plan`의 rank.

- 조건: A/B 모두 preflight에서는 READY지만 실제 시작 시 A가 OWNER_BUSY로 명확히 거절한다.
  B는 시작할 수 있는 것으로 둔다. 명시적 `--on` 없이 같은 요청을 재시도한다.
- 관측: 선택은 A→A이고 결과는 WAITING이다. prestart_refusals는 보존하지만 다음 planner 선택에는
  전달하지 않는다. 이력으로 인한 후보 제외/후순위 조정이 없어 같은 경합이 반복될 수 있다.
- 대조군: preflight 단계부터 A가 busy면 B로 넘어가는 검사는 통과했다. 모든 분산 배치가 실패하는 것은 아니다.
- 수정 방향: 시작 전 거절이 증명된 attempt만 예산 안에서 다른 적격 후보로 전환한다.
  UNKNOWN은 같은 run 조회로 남기고, 명시적 `--on`과 권한·입력·판본 조건을 유지한다.
- 재현: `RoutingAudit.test_confirmed_prestart_refusal_uses_other_ready_owner`.

## 잘 작동한 부분

| 보호 장치 | 이번 확인 범위 |
|---|---|
| 브라우저 결과 보존과 회수 fence | 결과 수집 전 cleanup 거절, 실패한 cleanup 뒤 다음 요청 차단, 저장된 결과 유지, 재시작 복구 등 6개 선택 검사 통과 |
| 오래된 cleanup의 멱등성 | 앞 요청의 ACK가 뒤 요청의 active_turn을 해제하지 않음. 201개 stale cleanup 기록이 live 작업을 가리는 반례도 통과 |
| 불명확한 시작의 중복 방지 | transport timeout 뒤 UNKNOWN을 저장하고 같은 ID 재호출 시 executor를 두 번 부르지 않음 |
| 입력·원래 owner 결속 | 바뀐 input SHA와 policy 판본은 재조회에서 거절. 원래 host UID를 찾는 최근 수정을 지우지 않음 |
| 잘못된 관측 거절 | NaN 시각, bool 가용량, 음수 room이 READY로 승격되지 않음 |
| 실제 슬롯·프로젝트 잠금 | native 기존 검사에서 별도 프로세스 동시 admission의 슬롯 한도·프로젝트 lane·FIFO 보존 확인 |
| 미확정 lease 보존 | 죽은 supervisor의 lease를 기다림 intent처럼 자동 삭제하지 않음. PID/start/boot 재사용 구분 |
| 작업별 hard cap·cache 경계 | MemoryMax/swap 0 명령, 초과 cap 거절 및 dirty/tmpfs/잘못된 cache 관측 방어 검사 통과 |
| DW 권한 단위 검사 | 별도 UID·capability·만료·철회·서명/출력의 12개 단위 검사 재실행 통과 |

브라우저 검사는 실제 SQLite 상태와 mock BrowserPort를 사용하는 회귀다. 이번에 개인 로그인 browser의
탭을 닫거나 실제 cgroup RAM 회수를 측정하지 않았다. 11월 10일의 DW 실물 17개 PASS,
27.8MiB peak/256MiB cap/OOM 0은 역사적 실행 근거이며 이번 92개 집계에 더하지 않았다.
이번 읽기 전용 private status에서는 12개 이력 job이 모두 terminal이고 inflight는 0이었다.

## 검사 수와 재현

- 기존 OMC program_launch + DW authority: 36개 통과.
- native admission + rebalance + cache credit: 38개 통과.
- browser/provider cleanup 선택 회귀: 6개 통과.
- 새 adversarial 계약 검사: 12개 중 보호 대조군 6개 통과, 위 6개 미충족.

[재현 파일](../tests/test_runtime_contract_audit.py)의 expectedFailure는 **열린 결함/미구현 표시**다.
기본 unittest가 `OK (expected failures=6)`라고 표시해도 안전성 12개 PASS가 아니다.
별도 audit 진입점은 `OPEN_FINDINGS` JSON과 exit 1을 반환한다. 6개 모두 기대한 행동 assertion에서
실패했으며 fixture 예외·import 실패·unexpected error는 0개였다. 수정하면 해당 marker를 제거하고
회귀 검사로 유지해야 한다.

```sh
python3 -B -m tests.test_runtime_contract_audit --audit-json
python3 -B -m unittest tests.test_program_launch tests.test_dw_authority -v
# ORCA_SETTING에서
PYTHONPATH=tests python3 -B -m unittest test_storage_guard_admission test_storage_guard_rebalance test_storage_guard_cache_credit -q
# chatgpt-api/scripts/chatgpt_web_relay에서
node --import tsx --test --test-concurrency=1 --test-name-pattern='cleanup|201 stale' \
  test/provider-sessions.test.ts test/generation-admission.test.ts
```

모든 오류 주입 상태는 임시 디렉터리에 한정했다. systemctl·SSH·실제 대용량 할당을 mock으로 차단했다.
새 fixture는 현재 sibling ORCA_SETTING owner 소스를 필요로 한다. 이 결과는 같은 검토자의
코드·오류 주입 검토이며 독립 외부 감사나 운영 전체의 안전성 인증이 아니다.
원격 owner들의 배포 판본 동등성, 장기 부하, 실제 stop 장애, Chromium 종료 ACK 유실,
캐시의 지연 refault/PSI 영향은 이번 검사의 미확인 범위다.

## 검토 판본과 수정 순서

아래는 2026-11-11 05:20 UTC까지 변경되지 않았음을 확인한 WORKTREE_BYTES다.
설치된 원격 실행물이 모두 이 판본이라고 주장하지 않는다.

| 파일 | SHA-256 |
|---|---|
| OMC scripts/program_launch.py | 866cb5b7d098c5bafa99a4ea7da715e34c806ba6ce3537e3cbcf0ed09deaa237 |
| OMC scripts/cluster_job.py | 3eda39dc86c902b67f3181ad41113f6da346d145f8cac76dff2d517e2b7e4edc |
| OMC scripts/cluster_owner.py | 5c83aa1012c88226dc11cec9bb833bfdc8358c7ebf83dc0001347454ee4e7ddf |
| OMC scripts/windows_owner.py | eec2ac76dcceba8efa8a48a67753a37f6e43b712bb3222c6eb981c5175a1b98d |
| ORCA_SETTING scripts/storage_guard.py | f3dc5b6c3dd38dee0a36773282a0d6fbbec573f05fbc2f0423ef778239f31299 |
| chatgpt-api scripts/chatgpt_web_relay/src/browser.ts | ee6265a15ee70c211538d4e56b466b0b49b2106c80cfe01d8c9d63a85f94125b |
| chatgpt-api scripts/chatgpt_web_relay/src/relay.ts | 94cb54dde976cbf22dc97e9036fc444d478d523d79997b19538fac7b5931d5e6 |
| chatgpt-api scripts/chatgpt_web_relay/src/provider.ts | 53d1924d0e8b2092473add2fd0069553782ba3af1b9a517e54903fc47b2d9a2b |
| chatgpt-api scripts/chatgpt_web_relay/src/provider-store.ts | 9120b3b086d318121b0dca89e5efadc5f0bc452c1c9ae722071cd7ec6095fbdf |

우선순위는 A1 종료·예약 보존 → A2/A3 재조회 결속 → A4/A5 입장 계약 통일 → A6 명확한 거절의
대체 배치다. 앞선 [하드코딩·결합도 감사](ADVERSARIAL_HARDCODING_AUDIT.md)의 guarded cancel,
host UID 결속, 관측 타입 검사 등 이미 수정된 보호는 유지한다. 이번 감사에서 운영 수정은 하지 않았다.
