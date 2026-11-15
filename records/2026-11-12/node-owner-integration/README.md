# 노드 수명 연구의 기존 실행 owner 연결

2026-11-12 · SECONDARY_AI 작업 기록. USER_PRIMARY 후속 지시: “다음 핵심작업 진행해줘 ㄱㄱ”.
이전 연구 홈은 https://github.com/gj3447/HOW_TO_CLUSTER_NODE_LIFECYCLE 이며,
기존 E2 연구 VM의 참조 owner를 운영 예약부로 설치하지 않는다.

## 변경과 확인 범위

- 기존 cluster_job에 Linux filesystem UUID/mount source와 작업 경로의 결속을 추가했다.
  stage, admission, worker, 보관 정리, 복구 진입에서 정책과 실제 볼륨을 대조한다.
  ext4에는 inode 여유 32,768개를 요구한다. WSL 9p의 합성 inode는 미확인으로 남긴다.
- 새 run에 boot ID와 supervisor 시작 신원을 보존한다. 재부팅과 old unit/cgroup 부재가
  확인되면 실패로 종결하고 자원 예약을 반환한다. 외부 효과는 UNKNOWN이며 자동 재실행하지 않는다.
  원래 supervisor나 unit이 살아 있으면 예약을 보존한다. 과거 신원 없는 실행도 그대로 보존한다.
- 원격 정책 반영과 로컬 catalog 공개 사이의 실패는 불변 operation ID로 복구한다.
  같은 ID의 의도 변경, active/UNKNOWN 실행, 판본·worker·볼륨 변조는 거절한다.
- 실제 시험에서 작은 작업에도 owner 최대 disk 예산을 요구하는 간극을 발견했다.
  프로그램 상한과 기존 owner 상한 중 작은 disk_bytes를 계획·원자 입장·사용량 검사·
  결과 재조회에 연결하고 활성 작업의 disk 약정도 합산했다. RAM/CPU 및 저장 상한을 올리지 않는다.

원천은 scripts/cluster_job.py, cluster_owner.py, program_launch.py, owner_receipt.py와
배포 진입 deploy/bind_cluster_storage.py다. 기존 archive-only updater의 legacy 호환성도
유지한다. 확인된 원천은 native regression의 source.git 및 manifest로 판본을 고정한다.

## 관측과 보존한 실패

00:18 UTC 조회에서 회사 Dell `/data`는 99%(가용 48,509,042,688 bytes), `/`는 90%였다.
가용 RAM은 약 54.1GB였지만 swap 여유는 약 17.2MB였다. 기존 배치·대화 작업을 종료하지 않았다.
개인 Windows/WSL은 다른 물리 노드이며 Dell의 디스크 여유로 합산하지 않는다.

첫 평가 VM preflight는 3GiB 입력 보관 한도 때문에 파일 전송 전에 거절됐다.
기존 native compact 계약으로 완료된 CI 입력
`6eb27648fbcc82a8a9ce168d19186eb536bb46d23dd69739660a0be2f80767f6`을 무손실 gzip으로 바꿔
38,154,281 bytes를 확보했다. 원래 tar identity와 실행 결과·로그를 보존했다.
이 공간 회복은 평가 VM의 입력 보관분이며 Dell 공간 확보가 아니다.

그 뒤 WSL preflight는 입력 전송에 성공했으나 retained owner 예산 때문에 WAITING이었다.
이 실행의 본문은 시작되지 않았다. 당시 보관량 24,235,985,408 bytes, 상한
25,769,803,776 bytes였으며 작은 회귀 검사에도 최대 작업 공간 2GiB를 요구했다.
이 관측으로 작업별 disk budget 연결을 보완했다. 원래 실패/대기 결과는 덮어쓰지 않는다.

격리 검사 43개, 후속 78개, disk 변경 후 관련 69개가 통과했다. 서로 겹치는 검사를
독립 표본으로 더하지 않는다. 기존 평가 owner에서 중간 판본 110개도 통과했다.
작업별 disk budget 판본의 native 120개 중 완료된 과거 실행 재조회 1개에서 회귀를 검출했다.
기존 결과를 돌려주기 전에 새 admission용 disk 한도를 읽는 순서를 수정했고, 해당 검사를
제거하거나 기대값을 낮추지 않았다. 최종 판본의 native 검사와 실제 적용 결과는 아래에 추가한다.

## 근거 위치와 재현

로컬 보존 경로: `.local/ops/node-owner-integration-20261112/`.
원래 source bytes·routing graph와 operation intent/remote/result가 있다.
원격 owner는 `owner-transition.<operation-id>.json` 및
`owner.before-node-lifecycle-<policy-sha>.json`에 불변 의도와 이전 정책을 보존한다.
임시 source snapshot·실행 로그는 기존 managed-dev artifact 경로에 남긴다.

`tests/cluster_core_regression.py --help`의 native 회귀 경로와
`deploy/bind_cluster_storage.py --help`의 판본 검증·idle 적용을 사용한다.
적용 중 응답이 불명확하면 같은 operation ID를 재사용하고 새 ID로 우회하지 않는다.
원복은 먼저 해당 owner의 신규 배정을 중지하고 active/UNKNOWN이 없음을 확인한 뒤,
정확한 이전 정책·runner와 해당 노드/profile pin만 함께 복원한다. 전체 catalog나
실행 기록을 과거 사본으로 되감지 않는다.

## 남은 경계

실행 중 특권 mount 교체의 완전한 방어, 파일시스템 hard quota, 일반 신규 PC 자동 가입,
Windows/WSL 공통 물리 parent RAM 약정, VHDX의 실제 host volume GUID 결속은 별도다.
이번에는 운영 호스트 재부팅·disk-full·OOM을 주입하지 않는다. 재부팅/PID 재사용 분기는
native 코드의 격리 반례로 검증하며 이전 연구 VM의 실제 reboot 결과와 혼합하지 않는다.
HSWM W 학습이나 전체 HSWM 무중단은 검증한 범위가 아니다. 기존 노드/프로필/관계 UID와
이전 실행 결과의 역참조를 확인한다. Dell의 99% 데이터 디스크는 아직 별도 해결 대상이다.

## 최종 적용 관측

최종 원천으로 배포 전 native 회귀 120개가 통과했고, **평가 VM과 개인 WSL에 적용한 뒤 각각 120개가 다시 통과했다.**
두 실행 모두 disk_bytes=67,108,864(64MiB), memory_bytes=805,306,368(768MiB)로 실행했다.
원래 worker·계정·작업·RAM/CPU·보관 상한은 그대로다. 변경된 policy와 새 immutable runner를 다음 실제 작업이 사용했다.

공통 runner SHA-256: `e4f7fb4253f0fbdcd907d577f89d307420a47a9f65fa46ab4fc101d21cf9b444`.
Source manifest SHA-256: `f4dcc1a6f3a8b2ec43a613bd6c072fbe33d8f0ddfd6bafdf47653ab1d161e9eb`.

| Owner | 실제 실행 ID | 검증 | 적용 policy SHA-256 |
|---|---|---|---|
| inspect-eval-01 | `omc-core-b8fb92cfb7e1b6e4` | 120 PASS, native 종료 확인 | `3d36fab456f89d06bd5f545bf498b47de176156460060884d29df04b2833cf2e` |
| windows-metahumo-wsl | `omc-core-6b82c862da00c4a5` | 120 PASS, native 종료 확인 | `1c469ebfcfd8f6d261d902ab5ed61243b5a61116ae63cfa248f9090a78e423d2` |

사후 두 owner는 active=0, RAM 예약=0, disk 예약=0, storage binding=VERIFIED였다.
로컬 관리 실행기에도 이 작업의 lease/대기가 남지 않았다. WSL에는 같은 operation ID를
다시 적용했고 같은 policy/runner pin으로 재조회됐다. 설정 중단을 운영에서 주입한 것은
아니며 원격 policy 반영 직후의 유실은 격리 테스트에서 재현·복구했다.

기존 그래프의 노드 138개와 관계 257개는 UID와 속성이 그대로였고, catalog 내용 해시만 바뀌었다.
이전 실행 `omc-core-ec6c08499cf1cae1`도 그대로 SUCCEEDED/120 PASS로 읽혔다.
원래 실행 owner와 현재 owner의 판본은 별도 필드로 유지했다. 전체 HSWM 동작/학습을 검증한 것은 아니다.

00:49:50 UTC Dell 재조회: `/data`는 여전히 99%, 가용 42,481,569,792 bytes다.
따라서 이 작업을 Dell 데이터 디스크 포화 해소로 보고하지 않는다. 다음 핵심은 Dell owner의
자료·캐시·실행 결과별 보존 계약과 이동 목적지를 확인한 저장 수명 조치 및 물리 parent 결속이다.

새 계획의 disk capacity는 현재 byte 여유·활성 약정과 읽을 수 있는 최신 보관 표본에서 계산한다.
보관 표본이 없으면 이 부분은 미확인이며 실제 입장 때 native lock 아래 새 측정이 최종 결정한다.
운영의 실제 reboot·mount 교체·OOM 주입이나 장기 가용성 평가로 이번 결과를 확대하지 않는다.

### 판본 고정 실행 근거

- `/mnt/development/managed-dev/0f8ea9ab527179326fce/runs/node-owner-native-preflight-b5da34f18987458ebf0c438c32496d92/artifacts/preflight-final/result.json` — SHA-256 `e38c38eb366ed04a87708e418acfc7a5c3a4c49395ec118b305a182846d01fe9`. 같은 디렉터리의 source.git은 그 실행의 원천 snapshot이다.
- `/mnt/development/managed-dev/0f8ea9ab527179326fce/runs/node-owner-native-acceptance-e102143df1964c929f61e43f45897f93/artifacts/installed-eval/result.json` — SHA-256 `d5cf9d6af92632cd5bc1b3b1f5f3aeb77e24357b2fee5baf14fac08e1ef2c6b2`. 같은 디렉터리의 source.git은 그 실행의 원천 snapshot이다.
- `/mnt/development/managed-dev/0f8ea9ab527179326fce/runs/node-owner-native-acceptance-e102143df1964c929f61e43f45897f93/artifacts/installed-wsl/result.json` — SHA-256 `18b35d4b439cec2a4a3fc76e38b626b2d256bdf4094cd132d8605122e443eef1`. 같은 디렉터리의 source.git은 그 실행의 원천 snapshot이다.

제품 작업공간에는 기존의 다른 미커밋 변경이 많아 이를 묶어 커밋하지 않았다. 시험 snapshot과 연구 보고의 Git 기록이 이번 판본을 보존한다.

