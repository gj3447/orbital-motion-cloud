# 입체운행구름 하드코딩과 결합도 적대적 검증

2026-11-11 · SECONDARY_AI. 아래 원래 감사 결과와 후속 수정·검증을 구분한다.

## 추가 원인 추적·통신 단절·연속 관측 — 2026-11-11

사용자의 후속 검증·원인 확인 요청에 따른 결과다. 아래 과거의 “간헐 실패 원인 미확정”은
그 당시 상태이며, 이번에는 실제 실패 지점까지 계측했다.

**확인한 직접 원인:** 정상 반환 검사에서 관측했던 125는 임의의 결과 변조가 아니라
실행기의 `TIMEOUT` 종료 코드였다. 같은 검사 순서의 재현에서 `print()` 프로세스는
31.578초 후에도 `WAIT_TIMEOUT`·`STILL_ACTIVE(259)`였고, Python 본문 진입 표식과 출력이
없었다. CPU 사용은 31.25ms에 불과했다. 실제 계산량보다 기동·스케줄링·종료 지연과
30초 테스트 기한의 불일치가 문제였다. 정상 종료 0과 명시적 종료 7은 정리 전후 그대로
반환되는 대조군도 확인했다. 모든 옛 125 사건의 하위 OS 원인이 동일했다고 소급 단정하지 않는다.

원인 추적 중 추가로 확인하고 수정한 부분:

- Windows C: 여유가 6,172,672 bytes, 재조회에서 5,332,992 bytes까지 낮았다. D:는 약
  173GB가 남아 있었지만 기존 입장은 작업 드라이브만 검사했다. 실제 Windows system
  directory의 볼륨을 조회하고 기본 2GiB reserve를 검사하도록 native owner와 adapter를
  보완했다. 부족하면 새 작업을 `SYSTEM_DISK_RESERVE`로 거절하되 기존 결과·동일 ID
  재조회는 유지한다. `nodes status`와 `ops inspect`에도 system_disk가 표시된다.
- 설치 작업이 실행 중이지 않음을 확인한 뒤, 설치된 Anaconda Python의 `pip cache purge`로
  다운로드 캐시 753개를 회수했다. 직전 여유 1,473,851,392 → 직후 4,470,407,168 bytes,
  증가량은 약 3.0GB다. GPU Python 실행 파일 hash는 불변이다. 관측 중 공간이 자연 변동한
  부분까지 이 회수의 성과로 계산하지 않는다. Conda·npm 캐시와 사용자 Temp는 조회만 했다.
- Job PID 목록의 assigned/listed 값에 무조건 동등성을 요구하면 동시 생성·종료 때 정상
  관측을 실패로 만들 수 있었다. 반환 목록이 짧은 경우만 불완전으로 취급하고, 전체 조회를
  최대 3번 다시 한다. 한도 초과·중복 PID·지속되는 불완전 관측은 계속 거절한다.
- 멤버 목록 조회가 끝난 후 root 프로세스 상태를 다시 확인하여 오래된 상태로 timeout을
  붙이는 경로를 막았다. 잘못된 Wait 결과도 정상 종료로 취급하지 않는다. 자연 종료 코드는
  자식 정리 전에 보존하고 root wait/exit 관측을 영수증에 남긴다.
- 커널 정확성 검사의 보호 기한만 30→90초로 조정했다. 0.2초의 별도 timeout 검사는 그대로다.
  생산 작업의 요청 기한·RAM·CPU 정책은 늘리지 않았다. 공간 회수 뒤에도 옛 30초 검사에서는
  자식 종료 사례가 실패했으므로, C: 부족을 모든 지연의 유일 원인으로 주장하지 않는다.

검증 결과:

| 경계 | 실제 결과 |
|---|---|
| Windows 회귀 | 최종 판본의 20개 검사 한 묶음 PASS. 디스크 거절/재조회, PID 목록 변화, 정상 종료, 메모리 제한, 취소, timeout, 자식 종료 포함 |
| 실행 중 실제 SSH 연결 종료 | Linux 시험 부모·자식이 실행 중일 때 이 시험의 SSH client만 pidfd로 SIGKILL. dispatcher는 UNKNOWN 유지 |
| 새 조정기 프로세스의 복구 | 별도 Python/CLI 프로세스가 같은 ID를 재사용. 재실행 없이 SUCCEEDED로 복구, 원래 nonce·결과 hash 유지, cgroup/시험 process 0 |
| 연속 운전 | 600.000초 관측 동안 실제 Windows SHA-256 작업 20/20 PASS. 동일 ID 재조회도 모두 재사용, 각 작업 active process 0 |

연속 관측의 전체 호출 시간은 최소 2.489초·중앙값 2.5675초·최대 5.121초였고,
native peak의 최대는 12,693,504 bytes, 요청 RAM 한도는 128MiB였다. 이 시간은 계획·전송·
실행·검증·재조회 비용을 포함하며 순수 연산 시간이나 다른 장비 대비 속도 향상률이 아니다.
10분의 이 작은 workload 검증을 24시간 안정성이나 임의 AI workload의 완료 보장으로 확대하지 않는다.

남겨 둔 범위와 추가 관측:

- OS 전체 재부팅·공유 SSH 서비스 재시작·물리 NIC/라우터 차단은 수행하지 않았다.
  재시작 증거는 **새 조정기 프로세스**에 대한 것이며 호스트 재부팅 증거가 아니다.
- CPU 평균이 약 21%인 시점에도 논리 코어 16–19는 100%였고, 높은 CPU 소비 상위는 sshd였다.
  OpenSSH 파일 버전은 9.5.6.4, sshd 프로세스는 125개였다. 63개는 오래되고 직접 자식/TCP
  소유가 없는 후보였으며, 서비스에는 별도로 Established 연결 56개가 있었다. 높은 CPU 후보
  8개에서 약 1초간 CPU 증가와 I/O 증가 0을 관측했다. 프로세스별 TCP 소유만으로 세션
  부재를 인증할 수 없으므로 이들을 임의 종료하지 않았다. 이것이 모든 지연의 유일 원인이라는
  주장이나 안전한 일괄 종료 승인은 아니다. 세션별 소유와 서비스 유지보수 창 확인이 남아 있다.
- 같은 계열의 상류 [비대화형 세션 종료 정체 보고](https://github.com/PowerShell/Win32-OpenSSH/issues/2452)와
  [9.5.6.4의 세션 자원 누수 보고](https://github.com/PowerShell/Win32-OpenSSH/issues/2476)는 참고했다.
  보고된 결함과 이번 CPU 현상을 동일한 것으로 확정하지 않았고, preview 서버로 교체하지 않았다.

판본과 재현 입력은 `.local/recovery-investigation/`에 있다. `suite-fixed`는 기한 초과의
원래 계측, `same-input-after-space`는 동일 입력/옛 기한의 대조, `verified-kernel`은 최종 20개
회귀, `transport-b/result.json`은 실제 연결 종료와 새 조정기 복구, `soak-a/result.json`은
10분 관측이다. 실패·수동 취소·입장 거절은 보존했다. 최종 Windows runner SHA는
`ee2e2faed3d5b7119c9efad2fa8418b9403f6e653cd3821990941c045f9fa3c5`이며,
정책 SHA `8f1f7eaa4a710856ed960b9e4ca71fe187c6c1201cb81f40b6772adc39204f4c`는 유지했다.

기전의 기준: [Windows 종료 상태](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getexitcodeprocess),
[PID 목록의 버퍼 조건](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_process_id_list),
[중첩 CPU 한도의 상대 기준](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_cpu_rate_control_information).
이는 기동 지연의 OS 내부 원인을 모두 증명했다는 뜻은 아니다.

## 후속 수정과 검증 — 2026-11-11

사용자의 검증 문제 해결 요청에 따라 F1–F3, C1–C5와 추가 경로 검사 S1을 수정했다.
수정 전 실패 증거는 아래에 그대로 보존했다.

| 항목 | 적용한 동작 |
|---|---|
| F1 | 복구·취소는 저장된 host UID로 원래 실행기를 찾는다. cluster 취소는 이전 policy/runner/python 판본, 입력, run ID를 먼저 대조한다. native owner는 요청 digest까지 포함한 guard를 잠금 안에서 확인한 후 취소 표식을 쓴다. 구형 owner에는 검증 없는 취소를 보내지 않는다. |
| F2 | timestamp·TTL·가용량·room·reserve의 타입·유한성·범위를 검사한다. 잘못된 관측은 계획 기록에 넣기 전에 제외한다. |
| F3 | 노드 수집 후 경로를 해석한다. 없는 gateway는 pending_ssh로 남겨 후속 탐색에서 해소한다. |
| C1 | 새 실행 요청은 프로그램·후보 owner·gateway 의존 범위를 고정한다. 무관한 카탈로그 추가는 WAITING 재개를 막지 않는다. 관련 변경은 계속 거절하며 원래 catalog digest는 출처로 보존한다. |
| C2 | 새 선택 결과는 v2다. 비용 모델 신원에서 관측 시각·TTL·가용성만 제외하고, 비용·출처 판본·역할·입력/실행 문맥은 유지한다. 과거 표본은 검증한 원래 계약의 프로필로만 비교 근거를 보완한다. |
| C3 | 공통 비용 어휘·정규 직렬화·검증을 execution_contract.py로 분리했다. 일반 선택기 import가 K01 연구 fixture를 읽지 않는다. |
| C4 | 등록된 template 전체를 읽고 명시적 template_bindings 또는 remote section의 templates로 장비를 연결한다. 기존 remote 이름은 호환 어댑터로 유지한다. 표시된 등록정보가 실행 권한을 새로 부여하지 않는다. |
| C5 | 원천 권한 충돌을 SOURCE_CONFLICT와 source_errors에 표시한다. 기존 실행 권한을 유지하고 다른 노드 탐색은 계속한다. 엄격한 discover 호출은 충돌을 거절한다. |
| S1 | 실행 디렉터리와 lock의 symlink를 쓰기 전에 거절한다. 이는 검사한 경로 우회에 대한 방어이며 악의적인 동일 UID 프로세스와의 모든 파일 경쟁을 격리한다는 주장은 아니다. |

managed Linux 실행 `e6faf22b185e4a2e880e96f8c8062971`에서 **OMC 123개, MHC 41개,
RDF/SHACL·조회 32개, 합계 196개가 통과**했다. 수정 전 반례 15개와 POSIX 취소 표식·경로
검사가 포함된다. 초기 두 후속 실행의 실패는 잘못 지정한 테스트 모듈명과 작업본의 deploy
의존 누락이었다. 의존을 갖춘 최종 실행은 errors=0, failures=0이다.

기존 운영 시장의 v1 선택 계약 6개와 검증된 피드백 6개를 새 코드로 다시 확인했다.
기존 owner의 `market upgrade` 후 새 프로세스에서 코드 pin 일치, 22개 job의 전체 내용과
잔액 불변, totalSupply=100 ALPHA, escrow=0을 확인했다. 공급·체인·계약을 다시 만들지 않았다.
과거 v1 결정은 v1 계산으로 검증하고 원래 bytes를 유지한다. 의존 fingerprint가 없는 과거
launch 요청은 원래 전체 카탈로그 일치가 필요하며 불명확한 이력을 추정하여 옮기지 않는다.

등록된 POSIX owner **Mac operator·MacBook·평가 VM·Windows/WSL·DGX 5곳**에 기존 native
installer로 guarded cancel 판본을 적용했다. 설치 후 runner SHA
`3eda39dc86c902b67f3181ad41113f6da346d145f8cac76dff2d517e2b7e4edc`,
`guarded_cancel_version=1`, 불완전한 guard의 거절을 각 장비에서 확인했다.
각 owner의 worker bytes, 작업 목록, 권한, 자원 한도와 경로 설정은 유지했으며 runtime
release 경로와 그에 따른 policy pin만 갱신했다. Windows/WSL의 동시 정책 변경은 최신
원천을 다시 읽어 보존했고, 진행 중이던 다른 수용 검사가 끝난 뒤 설치했다. Windows SSH의
명령줄 길이 한도는 기존 feedback installer의 표준입력 전달 방식으로 처리했다.
실제 다른 작업을 취소한 검사는 없으며, native 취소 표식의 정상/오류 경로는 Linux fixture에서
검사했다. 테이블 Jetson은 connect-only로 유지했고 실행기·작업을 추가하지 않았다.

운영 fleet refresh는 23개 노드를 읽었고 이전에 가려졌던 `rea-busybox-score/v1` 등록도
표시했다. 등록 health endpoint 8개가 HEALTHY였으며 이 검증의 scratch lease·대기 요청은
종료됐다. 별도 연구·soak 인스턴스의 금융 상태를 일괄 갱신하지 않았다.

운영 원천에서 `host:dgx`의 inventory scope=personal과 실행 grant=METAHUMO 불일치를
실제로 확인했다. 새 탐색은 이 차이를 드러낸다. 장비의 물리 소유와 특정 실행의 권한이
같은 역할인지 원천 owner의 설명이 필요하므로 자동 권한 변경은 하지 않았다.

재현:

```sh
python3 -B -m unittest tests.adversarial_hardcoding tests.test_hardcoding_fixes \
  tests.test_program_launch tests.test_resource_selection tests.test_fleet_nodes \
  tests.test_cluster_job tests.test_execution_plan tests.test_cluster_archive_compaction \
  tests.test_cluster_admission_storage tests.test_cluster_maintenance tests.test_stage_capacity
# MHC owner에서 PYTHONPATH=tools:../orbital_motion_cloud
python3 -B -m unittest test_market_alpha test_market_selection test_market_launch test_market_refresh
node --test tools/test_market_graph.mjs tools/test_market_resource_graph.mjs
```

dev-01에서는 해당 명령을 기존 proxmox-scratch owner로 실행한다. MHC 테스트의 임시 상태는
로컬 파일시스템이어야 한다. 최종 실행은 memory scratch 16MiB, RAM 2GiB, swap 0,
디스크 증가 128MiB, 실행 300초 상한을 사용했다. 로그는 해당 managed artifact의
`omc.log`, `mhc.log`, `market-graph.log`에 있다.

## 실제 취소·응답 유실·재시도 — 2026-11-11 후속

사용자의 “핵심작업 진행” 요청으로 실제 개인 Windows와 Linux 평가 VM에서 다음 네
시나리오를 완료했다. 작업마다 256MiB RAM·120초 실행 한도를 사용했다. 입력은 작은 자체
canary와 고정된 fixture Git commit이며, 일반 사용자 데이터·회사 소스·테이블 Jetson은 대상이 아니다.

| 실제 owner | 시험 | 결과 |
|---|---|---|
| Windows Job Object | 실행 중 취소 | PASS. 부모·자식이 실행 중임을 확인한 뒤 원래 run을 취소. native CANCELLED, job active 0, fixture process 0 |
| Windows Job Object | 완료 응답 유실·재시도 | PASS. 실제 응답 1,573 bytes를 client에서 버려 UNKNOWN을 만든 뒤 같은 ID로 결과 복구. 초기 제출 1회, 원래 nonce·정확한 결과 hash 유지 |
| inspect-eval-01 cgroup | 실행 중 취소 | PASS. 잘못된 request guard는 부작용 없이 거절. 올바른 취소는 native CANCELLED, termination.confirmed=true, cgroup 및 fixture process 0 |
| inspect-eval-01 cgroup | 완료 응답 유실·재시도 | PASS. UNKNOWN→같은 ID 재조회→SUCCEEDED. 초기 제출 1회, 원래 nonce·정확한 결과 hash 유지, cgroup 및 fixture process 0 |

네 경우 모두 local cached retry와 native owner의 동일 요청 재전송을 확인했고, 같은 ID의
다른 입력은 거절됐다. Windows의 최종 두 경우는 실제 관측 프로세스와 native 총 계수가
각각 3이었고, 명시한 부모·자식의 생성 시각을 결속한 별도 조회에서도 살아 있는 process는
없었다. “프로세스는 언제나 두 개”라는 시험 가정은 사용하지 않는다.

응답 유실은 **실제 계산을 마친 owner의 응답 bytes를 client 수신 경계에서 버리는 fault
injection**이다. owner 실행·OS 한도·최종 결과는 mock이 아니다. 물리 NIC/라우터 단절,
실행 도중 SSH 연결 절단, owner/호스트 재부팅, 장기 연속 운전을 통과했다고 확대하지 않는다.

이번에 추가로 드러난 Windows 종료 확인 문제도 보완했다.

- 최초 취소는 5초 안에 종료 확인을 마치지 못해 UNKNOWN을 남겼다. 후속 프로세스 조회에서는
  해당 부모·자식이 모두 사라졌음을 확인했다. 30초의 제한된 확인 창을 둔 재시험에서
  실제 확인 시간 7.422초를 관측했다. 실행 기한과 자원 한도 자체를 늘린 것은 아니다.
- Job Object 계수 0만으로는 독립 프로세스 조회와 확인 시점이 맞지 않는 사례가 있었다.
  실행 중 관측한 멤버의 실제 핸들을 보관하여 종료 신호를 기다린 뒤 닫고 accounting을
  확인하도록 바꿨다. 최종 Windows 두 실기 시험의 종료 확인은 각각 4.234초·2.437초였다.
- 시험 harness가 CLI exit 2를 항상 명령 거부로 읽던 오류도 고쳤다. 취소 접수의 START_INTENT와
  의도적으로 취소된 작업의 FAILED/owner CANCELLED를 실제 REJECTED와 구별한다.

설치된 Windows runner는
`dbb8c4d7a3c2f4182575f253955356f4fe3e3e33d12b6d09ada806769fa8c134`이다.
기존 policy bytes·작업 목록·GPU 설정·자원 한도는 보존하고 실행기와 기존 profile의 경로만
갱신했다. Linux 실기 시험은 실행 시 등록되어 있던
`cc7701f461ec7b2c643a3dbb72fa4abff4baa16ba5996eb6b6b450e5f09cf035` 판본을 사용했다.
동시에 진행된 다른 owner 작업의 변경은 덮어쓰지 않았다.

검증기의 실패도 보존한다. 로컬 관련 회귀 45개와 첫 Windows native 회귀 12개는 통과했다.
이후 핸들 추적을 추가한 Windows 묶음 회귀는 13개 중 12개가 통과했고 정상 반환 검사
1개가 exit 125로 실패했다. 동일 실행 코드의 해당 검사만 분리한 재검사는 통과했지만,
이 간헐 실패의 원인은 확정하지 않았다. 묶음 전체가 한 번에 통과했다고 보고하지 않는다.
초기 두 native 회귀의 총계 해석·시험 가정 실패, 최초 UNKNOWN도 성공으로 덮어쓰지 않았다.

실제 결과의 위치:

- `.local/recovery-live/20261111f/result.json`: Windows 최종 취소·응답 복구 두 경우.
- `.local/recovery-live/linux-direct-20261111/{cancel,drop-reply}/result.json`: Linux 두 경우.
- `.local/recovery-live/20261111a/`, `20261111b/`, `windows-kernel-*`: 초기 실패와 재검사 근거.

Windows 최종 campaign의 managed 실행은 `1fb97d1bcbc04bb2997e169790636f6e`로 종료됐다.
첫 local admission의 전체 저장소 inventory timeout, 평가 VM/WSL의 OWNER_BUSY 때문에
시작하지 않은 시도도 보존했다. Linux는 VM이 비었을 때 기존 native CLI로 작은 입력을
제출하고 취소·조회했다. 실제 연산은 해당 owner의 systemd/cgroup 한도에서 실행했다.
다른 작업을 중지하거나 admission 기준을 낮추지 않았다.

반복할 때는 `python3 -B tests/live_owner_recovery.py --help`로 명시적 live 시험 경로를 읽고,
새 campaign ID를 사용하기 전에 이전 시도의 종료를 확인한다. 이 스크립트는 기본 unittest
discovery에서 실행되지 않는다. Windows Job Object 단위 검사는 Windows owner에
`tests/test_windows_job.py`와 `scripts/windows_job.py`를 명시한 작은 bundle로 실행한다.

## 수정 전 감사 결과

다음은 수정 전의 관측이다. 이 감사 단계에서는 운영 코드와 실제 장비 정책을 변경하지 않았다.

**결론: 바뀌어도 되는 설정·관측에는 과하게 묶여 있고, 바뀌면 안 되는 취소 대상 신원은 충분히 고정하지 않는 부분이 있다.** Windows에서 원문 바이트를 고정한 정책 검사 14개를 실행해 **8개 시나리오의 위반·결합 제약, 6개 대조군 통과, 예기치 않은 예외 0개**를 확인했다. NaN과 Infinity가 한 시나리오의 두 subtest라 assertion 실패 수는 9다.

세 항목은 동작 결함으로, 나머지 다섯 항목은 유연성·배포·관측 계약의 제약으로 분류했다. 고정된 승인 범위나 자원 상한 자체를 결함으로 세지 않는다. 이는 같은 에이전트가 수행한 반례 검사이며 독립 외부 감사나 운영 전체의 안전성 인증이 아니다.

## 재현된 동작 결함

### F1 · P1 · 별칭 재지정 뒤 취소가 다른 owner를 향함

위치: [program_launch.py](../scripts/program_launch.py) 641–648행, [cluster_owner.py](../scripts/cluster_owner.py) 48–62행.

- 입력: 원래 worker 별칭은 host:mac-operator다. 원래 실행의 host UID·policy/runner/python 해시가 들어 있는 기록을 남긴 후, 같은 별칭을 host:macbook과 다른 정책에 연결한다.
- 기대: 원래 실행의 owner와 다르면 변경된 상대에게 cancel을 보내지 않는다. 읽기용 상태 조회는 허용할 수 있다.
- 관측: `cluster_owner.query(new_node, 'cancel', 'same-id')`가 호출됐고 대상은 host:macbook이었다.
- 원인: 취소 대상 n을 현재 카탈로그의 별칭에서 가져온 뒤, 과거 실행의 owner_identity와 대조하지 않는다. query가 확인하는 것도 현재 n의 신원이다. 반면 reconcile에는 이전 owner 대조가 있다.
- 영향: 재배정·장비 교체 후 같은 run ID가 다른 owner에 있으면 원래 작업이 아닌 상대에게 취소 요청을 보낼 수 있다.
- 범위: 실제 네트워크 취소는 mock으로 차단했다. 다른 실제 작업이 종료됐다는 주장은 아니다.

수정 기준: 부작용 전에 원래 host UID·owner/policy 판본·실행 식별자를 확인하고, native owner도 예상된 실행 신원을 받아 검증해야 한다. 현재 별칭만으로 대상을 결정하지 않는다. 신원을 확인할 수 없으면 취소를 중단한다.

검사: `test_cluster_cancel_cannot_follow_rebound_alias_to_different_owner`.

### F2 · P2 · 비정상 메모리 관측이 적격으로 통과

위치: [program_launch.py](../scripts/program_launch.py) observation/eligibility, 특히 323–328행.

- 입력: 기존 AILAB 관측 형식에서 시간·상태·batch 값은 정상이고 host.available만 NaN 또는 Infinity.
- 기대: 관측 불능/오류로 후보 제외.
- 관측: 두 값 모두 plan.status=READY, selected=dtd, eligible=true.
- 원인: 가용량·owner room의 유한한 수/정수 여부를 확인하지 않고 비교한다. NaN 비교는 reserve 검사에 필요한 참 값을 만들지 않는다.
- 영향: 내부 planner/run 소비자가 미관측 용량을 적격으로 취급할 수 있다. CLI JSON 출력의 엄격한 직렬화가 나중에 실패할 수 있지만, 그 시점은 관측 검증 경계가 아니다.
- 범위: 실제 메모리 초과 실행을 시키지는 않았다. 최종 native owner의 별도 admission이 남아 있다.

수정 기준: 관측 입구에서 timestamp·TTL·capacity·room·reserve의 타입, 유한성, 범위를 검사한다. 값이 없거나 유효하지 않으면 실행 후보로 쓰지 않는다.

검사: `test_nonfinite_owner_memory_is_never_ready`의 두 subtest.

### F3 · P2 · 인벤토리 순서에 따라 유효한 SSH 경로가 사라짐

위치: [fleet_nodes.py](../scripts/fleet_nodes.py) 62–84행.

- 입력: 동일한 gateway와 worker 두 개. worker는 gateway를 통한 ssh-hop을 가진다.
- 기대: 노드 집합·관계가 같으면 입력 배열 순서와 무관하게 같은 경로를 얻는다.
- 관측: gateway→worker 순서는 ssh 경로를 유지하고, worker→gateway 순서는 worker의 ssh 필드를 제거한다.
- 원인: 노드를 한 개씩 추가하면서 아직 등장하지 않은 gateway를 없다고 판단하고 경로를 버린다. 뒤에서 gateway가 추가돼도 복구하지 않는다.
- 영향: 같은 내부망 인벤토리로도 입력 순서에 따라 연결 정보가 달라진다.

수정 기준: 노드 신원 수집과 관계/경로 해석을 두 단계로 나눈다. 이름순 정렬로 한 사례만 고치는 방식은 충분하지 않다. 실제로 없는 gateway는 명시적인 미해결 관계로 남긴다.

검사: `test_discovery_route_does_not_depend_on_inventory_order`.

## 재현된 결합·확장성 제약

| ID·우선순위 | 변경 조건과 관측 | 해석·수정 방향 |
|---|---|---|
| C1 · P2 | 실행 전 WAITING인 작업에 무관한 HTTP 프로그램 하나만 추가해도 같은 ID가 `Run ID already binds a different request`로 거절됨 | request가 전체 catalog_sha256에 결속된다. 현재 문서상 보수적인 계약이지만 자동 탐색/등록과 대기 재개가 충돌한다. 프로그램·후보 owner·관련 경로·권한의 의존 범위를 고정하고 무관한 인벤토리 변경은 분리 |
| C2 · P2 | 비용·작업·입력은 같고 observed_at_epoch만 100→110으로 갱신하면 timing_evidence가 비어지고 near 예상 시간이 50,000→10,001ms로 복귀, 선택도 far→near로 바뀜 | 기록이 삭제된 것은 아니다. 전체 profile digest에 시각이 들어 있어 과거 보정의 비교 대상에서 빠진다. 안정된 비용 모델 판본과 관측 신선도를 분리 |
| C3 · P2 | 정상 import는 성공하지만 K01의 contract.json 읽기만 실패시키면 일반 resource_selection import 자체가 실패 | resource_selection→execution_plan→K01 workload→연구 fixture라는 불필요한 import-time 의존. 공통 비용 어휘·직렬화·검증을 작업 중립 모듈로 분리 |
| C4 · P2 | owner 정책의 templates에 새 이름을 등록해도 broker_tasks 결과에 나타나지 않음 | reader 안의 세 이름과 remote_* 이름표만 읽는다. 등록된 능력의 표시조차 코드 변경을 요구한다. owner가 제공하는 host–template 결속을 읽되 실제 실행 적격성은 별도 판단 |
| C5 · P3 | 기존 UID의 카탈로그 권한과 원천 인벤토리 scope가 충돌해도 예외·충돌 상태 없이 기존 노드를 유지 | 외부 인벤토리로 권한을 덮어쓰지 않는 점은 맞다. 다만 충돌을 관측자에게 보여 주지 않는다. 거절 또는 명시적 SOURCE_CONFLICT를 제안하며 자동 권한 변경을 요구하지 않음 |

C1 위치: [program_launch.py](../scripts/program_launch.py) 463–469행과 대기 시 catalog를 다시 읽는 main 루프.

C2 위치: [resource_selection.py](../scripts/resource_selection.py) 165–171행. 이는 이 파일의 실행시간 피드백 보정이며 HSWM native journal/W가 지워졌다는 뜻이 아니다. 실제 비용·실행 판본이 달라졌을 때 과거 보정을 제외하는 대조군은 통과했다. 수정 시 기존 금융 계약에 저장된 v1 decision·digest를 소급 변경해서는 안 된다.

C3 위치: [resource_selection.py](../scripts/resource_selection.py) 12행, [execution_plan.py](../scripts/execution_plan.py) 19행, [workload.py](../research/k01_workload_contract/workload.py) 16–19행. 실제 파일을 삭제하지 않고 별도 테스트 프로세스에서 해당 읽기에만 FileNotFoundError를 주입했다.

C4 위치: [fleet_nodes.py](../scripts/fleet_nodes.py) 50–58행. 새 이름의 등록정보가 가려지는 사실을 확인한 것이며, 그 새 작업이 실제 native handler까지 설치돼 실행 가능하다고 검증한 것은 아니다.

C5 위치: [fleet_nodes.py](../scripts/fleet_nodes.py) 65–66행. 테스트는 예외를 기대하지만, 명시적 충돌 결과를 반환하는 설계도 가능하다. 현재 구현에는 둘 다 없다. 이 항목은 기존 명세 위반을 확정한 취약점과 구분한 관측 계약 제안이다.

### 실제 감사 실행 중에도 발생한 C1 관련 현상

첫 Windows 감사는 실행 전 WAITING이었고, 대기 중 카탈로그가 바뀌자 동일 ID 재개가 거절됐다. 그 시점에 program_sha256과 input_sha256은 동일했다. 과거 노드 binding 전체는 이 기록에 보존되지 않아 그 라이브 변경이 전부 무관했다고 단정하지 않는다. 위 합성 C1은 HTTP 항목만 바꿔 무관한 변경의 영향을 별도로 분리했다.

이후에는 원래 실행이 시작되지 않았음을 확인하고, 동일한 승인된 node/owner binding을 복사한 고정 카탈로그와 새 감사 ID를 사용했다. 실제 owner의 현재 신원·정책·admission 검사는 유지했다. 카탈로그 복사를 새 실행 권한으로 취급하지 않았다.

## 정상적으로 방어한 대조군

다음 여섯 시나리오는 통과했다.

- 오래된 owner 관측은 WAITING으로 처리.
- 실제 비용 추정이 바뀌면 이전 timing 보정을 제외.
- 실제 프로그램 프로필 변경은 기존 intent와 충돌로 거절.
- 동일한 intent 재조회는 실행을 반복하지 않음.
- 미등록 edge UID는 현재 명시된 owner 범위에서 거절.
- 원래 owner가 유지된 경우 취소 요청은 그 owner를 향함.

따라서 owner 승인 범위·자원 상한·정확한 실행 판본 검사를 일괄 제거하는 것이 해법은 아니다. [cluster_job.py](../scripts/cluster_job.py)의 승인된 DGX 프로젝트/계정 범위와 [program_launch.py](../scripts/program_launch.py)의 named edge 제한은 현재 위임을 보존하는 정책이다.

## 구조상 추가 관측

- launch 자동 선택은 Windows/cluster→scratch→edge→AILAB 순위와 가용 메모리에 묶여 있다. 이는 명시된 기본 정책이지 임의 workload의 최적 배정 증거가 아니다.
- resource_selection은 fastest/cheapest·가격·피드백을 비교하지만 주된 소비자는 별도 MHC 경로다.
- execution_plan은 K01 정의와 variant에 묶인 비교기이며 범용 프로그램 의미를 자동 추론하는 실행기로 해석할 수 없다.
- fleet discovery는 등록된 owner 인벤토리의 결합이다. 모든 내부망 장비를 자유 탐색·등록·권한 부여한 상태가 아니다.

현재 핵심 문제는 이 구체화의 존재 자체보다, 인벤토리·관측 시각·작업 신원·선택 정책의 변경 범위가 서로 섞여 있다는 점이다.

## 미검증 항목과 실행 환경

Linux에서 기존 회귀 묶음과 전체 적대적 검사를 실행하려던 두 요청은 **자식 테스트 시작 전** 저장소 전체 집계 시간 초과로 거절됐다.

- 710b424f899b41ea840192b478f436a5
- da4acbd14ba24991af44611f0623be32

[proxmox-runtime-guardrails](/home/lagyeongjun/.config/orca/codex-runtime-home/home/skills/proxmox-runtime-guardrails/SKILL.md)의 “Run temporary work through `proxmox-scratch run LABEL -- COMMAND...`”와 거절 우회 금지에 따라 직접 같은 검사 묶음을 실행하지 않았다. 두 번째 영수증의 memory scratch cleanup 실패 표시는 그대로 보존했으며, 현재 두 요청의 활성 lease/waiter는 없다.

등록된 개인 Windows Job Object owner에서 원본 Python 파일 15개의 정확한 바이트를 확인한 뒤 정책 검사만 수행했다. Windows 텍스트 추출의 개행을 원래 LF 바이트로 되돌려 원천 SHA256과 대조했다. owner 관측·효과, POSIX flock, 원자적 파일 발행은 테스트 포트로 모의했다. **실제 원격 취소·POSIX 잠금·커널 격리·장기 운영을 검증한 결과가 아니다.**

POSIX 디렉터리 symlink를 통한 run-root 경계 후보는 [감사 검사](../tests/adversarial_hardcoding.py)에 작성했지만 실행하지 못했다. 정적 의심으로만 남기며 위 여덟 재현 항목에 포함하지 않는다. 기존 전체 회귀도 이번 회차에는 미실행이다.

## 재현과 원천

- 검사: [adversarial_hardcoding.py](../tests/adversarial_hardcoding.py)
- Windows bundle 작성기: [build_windows_adversarial_bundle.py](../tests/build_windows_adversarial_bundle.py)
- 최종 native run: omc-hardcoding-audit-v4-20261111
- 완료 관측: 2026-11-11T02:15:52.965118+00:00
- Windows owner: RAM 한도 1 GiB, peak 29,777,920 bytes, 종료 후 활성 자식 0.
- 결과: 14개 시나리오 중 8개 실패·6개 통과, assertion 실패 9·예외 0. 위반을 발견했으므로 owner 작업도 FAILED로 정직하게 반환했다.
- v2/v3의 13개 검사 이후, 취소 대조군의 원래 신원 필드를 보완하고 K01 import 반례를 추가했다. 테스트가 허용 가능한 읽기용 owner 조회까지 금지하지 않도록 cancel 효과만 검사했다.
- 최종 검사 뒤 원천 15개가 snapshot과 동일함을 확인했다.

재조회:

```sh
python3 cli.py launch --catalog .local/audit/windows-v2/catalog.json show omc-hardcoding-audit-v4-20261111
```

Linux 실행 조건이 해결된 뒤 전체 15개 감사 계약을 실행하는 명령:

```sh
proxmox-scratch run omc-adversarial-audit --timeout 180 --wait-seconds 300 \
  --max-bytes 67108864 --ram-bytes 536870912 --memory-bytes 16777216 -- \
  python3 -B -c 'import os,tempfile,unittest; tempfile.tempdir=os.environ["STORAGE_MEMORY_TMPDIR"]; unittest.main(module="tests.adversarial_hardcoding",verbosity=2)'
```

현재 열린 항목이 있으므로 감사 검사는 실패하는 것이 정상이다. 기본 test_*.py 자동 수집에서는 제외해 다른 작업의 기존 CI에 갑자기 알려진 실패를 끼워 넣지 않았다. 수정 후에는 반례를 유지하고 통과 범위를 다시 판정해야 한다.

기존 실행 근거는 `.local/audit/windows-v2/runs/omc-hardcoding-audit-v4-20261111/{run.json,input,stdout,stderr}`다. 새 검증 원장이나 로그 복사본은 만들지 않았다.

| 원천 | SHA256 |
|---|---|
| scripts/program_launch.py | 09df1cfff52868afa5f6030197b4a2d27c132dced67b4510e2ff9dec5755a728 |
| scripts/fleet_nodes.py | 7773283a130e50a172d56d160b425f7a0d34492fa9a0691de8ddc278d742b331 |
| scripts/resource_selection.py | b7dad242afc63704bd2781623e3f566e15fb87cf3d83b121fff4ef1055531e62 |
| scripts/cluster_owner.py | 506629ebb1b77f9390952d08f28579d21cd83ad84e2ea2a9f42d0886828a7486 |
| tests/adversarial_hardcoding.py | 96de037fec30f29b7ecc64c33928c9887b5bbd8ed2c6da33b9001c6b76bab664 |
| 실제 입력 bundle | 5dda49116de2a6094370610dcfa93bfb644bf4c3980b6141e25e2b5e11bb9205 |
| stdout | e93525d7f1e5cb483c06958c2418656953b05851c481bffe58b0398cd988758f |
| stderr | 8233de5e9cf6bd65a7d4893444636ce86efc0af97a7f4b3283e43af321ee3b7e |

소스는 현재 작업공간 snapshot이며 미커밋 소스가 원격 HEAD와 같다고 주장하지 않는다. 운영 코드 수정·설치·재시작은 수행하지 않았고 감사 코드와 이 보고서만 추가했다.

## 수정 순서와 완료 기준

1. **취소 대상 binding**: 별칭이 바뀌어도 원래 host/owner/실행 신원을 검증한 요청만 부작용을 허용. readonly 조회와 취소를 구분해 F1·정상 owner 대조군 통과.
2. **관측 값 검증**: 모든 launcher adapter가 유한한 관측 계약을 통과해야 READY가 되도록 F2와 정상/누락/만료 대조군 확인.
3. **발견 순서와 충돌**: 노드 수집→관계 해석으로 F3를 해결하고 동일 UID의 권한/출처 충돌을 명시.
4. **카탈로그와 실행 신원 분리**: 관련 프로그램·owner·경로·권한 변경은 계속 거절하되 무관한 metadata 갱신은 대기를 중단하지 않게 C1 검증. UNKNOWN을 새로 실행하지 않는 기존 계약 유지.
5. **추정 판본과 관측 신선도 분리**: 시간만 갱신한 경우와 실제 비용/입력/실행 판본 변경을 구분. 과거 계약 hash는 보존하는 버전 있는 변경으로 C2 처리.
6. **공통 비용 모듈과 capability 표시**: K01 연구 artifact를 필수 import에서 분리하고, owner가 등록한 능력의 표시와 실제 admission을 구분해 C3/C4 처리.

현재 관련 실행기가 다른 작업에도 사용되고 있으므로, 수정은 각 소유 계약과 판본 변경을 따라 별도 검증·적용해야 한다. 이번 결과는 결함을 고쳤다는 보고가 아니라 재현 가능한 수정 기준이다.

