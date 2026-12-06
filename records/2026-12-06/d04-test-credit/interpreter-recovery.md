# D04 WSL 인터프리터 복구 자료와 입장 판정

2026-12-06 UTC · SECONDARY_AI 관측. WSL `d04-test-credit-20261126-01`의 승인 범위는 1회·최대 1,200초·10 TEST_CREDIT이다. [기존 승인 및 검증기 판본](README.md)

## 어디서 달라졌나

등록 경로 `/usr/bin/python3`는 OMC-CI에서 `/usr/bin/python3.12`를 가리킨다. WSL의 `nobody` 계정으로 시스템 해시 도구를 실행해 이 파일을 읽었다. dpkg 로그에는 2026-12-05 09:38:25에 `python3.12-minimal:amd64`를 `3.12.3-1ubuntu0.16`에서 `.17`로 갱신한 기록이 있다. 현재 파일은 dpkg 설치 목록, 캐시에 남은 .17 deb의 ELF, Ubuntu 서명 인덱스가 지정한 deb의 ELF와 일치했다.

| Ubuntu 판본 | deb SHA-256 | 패키지 안의 `usr/bin/python3.12` SHA-256 | OMC에서의 의미 |
|---|---|---|---|
| 3.12.3-1ubuntu0.16 | `3535ddab53a2f39f8cda32250bbf5bb066616f5902b642d15ef56047f83911d3` | `a92f0f95e883390c7256b2e441484aac06b1002dbe1d924141a77c8d82f96223` | 기존 WSL 소유자가 등록한 바이트 |
| 3.12.3-1ubuntu0.17 | `d452689b9660845345a4c3e05e4ad82c082d5474e04031b7aa47f1a6d5610a6e` | `e50d468e8b0adfb05733f5b87b3cff34829c4a8c1aea50c865aa8bdfe4bb150f` | 현재 WSL의 실제 바이트. 조회한 동일 WSL 원장·경로의 카탈로그 보관본 29개에는 이 해시로 등록된 항목이 없었다. |

두 판본 모두 WSL에 설치된 Ubuntu 공개 키링으로 `InRelease`의 서명(지문 `F6ECB3762474EDA9D21B7022871920D1991BC93C`)을 확인하고, 서명 목록 → `Packages.xz` → deb → 실행 파일 순서로 SHA-256을 대조했다. WSL의 APT 캐시와 로컬 패키지 인덱스에서 .16을 찾지 못해 공식 과거 스냅샷에서 회수했다. [Ubuntu .16 스냅샷](https://snapshot.ubuntu.com/ubuntu/20260901T000000Z/dists/noble-updates/InRelease) · [Ubuntu .17 스냅샷](https://snapshot.ubuntu.com/ubuntu/20261015T000000Z/dists/noble-updates/InRelease)

dev-01의 `~/.local/state/omc/recovery/`에 두 deb를 실행 권한 없이 두었다. `wsl-interpreter-a92f0f95e883/`와 `wsl-interpreter-e50d468e8b0a/`에 각각 deb·InRelease·Packages.xz·공개 키링이 있다. 같은 디렉터리의 `hoh-feedback-ea097246e3e7.py.source`는 [HOH 고정 커밋](https://github.com/gj3447/HOH/blob/ffe86bc153d03ebcbd0a0c760e0d8e28df0801f9/scripts/feedback-cluster-worker.py)과 HOH 로컬 검증기의 원본 바이트를 대조한 복구 자료다. 이 보존 작업은 WSL의 패키지·등록 정책·작업기를 변경하지 않았다.

## 공유 원장의 남은 조건

- OMC 설치기의 `--impact-only`는 직접 교체 시 대기 요청 6건과 미종결 요청 1건을 반환했다. 이미 결속이 달랐던 115건은 별도 집합이다. 수치는 해당 조회 시점 기준이다.
- 미종결 `hoh-paper-archive-166deab-public`은 로컬 `START_INTENT`이며 소유자 영수증이 없다. `rollout review`는 `RECONCILE_SAME_ID_REQUIRED`를 반환했고, 이 ID를 이용한 병행 전환 계획은 기존 native 원장 범위 증거가 없어 거절됐다. 로컬 wire 출력이 비어 있는 사실만으로 종료 여부를 판단할 수 없다.
- 소유자가 기존 요청을 원래 결속과 같은 원장에서 재조회할 수 있는 경로를 확인한 뒤 현재 보안 업데이트 판본의 등록·검증기 전환을 검토한다. 단순 해시 교체나 미종결 건 취소는 이 D04 예산에 포함되지 않는다. 기존 요청을 재계획해야 하면 해당 소유자의 결정과 중복 효과 처리가 먼저다.
- D04 검증기 실측 기록은 직전 조회의 `51f0f0b4…`, 계약 기대값은 `ea097246…`다. 이번 재개 루프는 등록 인터프리터의 불일치를 독립 확인한 시점에 검증기 조회를 중단한다. 현재 파일을 다시 측정하지 않은 결과를 새 검증기 관측으로 쓰지 않는다.

`python3 cli.py development bhgman d04 --probe`가 실제·등록 인터프리터와 정책 교체 영향 집합을 보여준다. 같은 수의 대기라도 대상 ID가 바뀌면 새 근거로 판정한다. 인터프리터가 일치할 때만 WSL 소유자에게 검증기 바이트를 질의하고, 읽기 전후에 인터프리터가 달라지면 미확인으로 남긴다. 검증기까지 일치해도 다음 단계는 소유자 증거 검토다. 이 회차에서 D04 staging·제출·예약·지급은 모두 0건이다.
