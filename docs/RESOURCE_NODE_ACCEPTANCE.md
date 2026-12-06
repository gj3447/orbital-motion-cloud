# 새 컴퓨터를 OMC 작업 노드로 수용하기

운영 단위는 **장비 하나에서 소유자가 허용한 작업 한 종류**다. 빈 장비는 먼저 OS, 네트워크, 계정, SSH host key 또는 해당 소유자의 인증 수단을 준비한다. 장비 이름, IP, 여유 RAM만으로 실행 권한을 부여할 수 없다.

| 단계 | 운영자가 제공하는 것 | 확인 후 다음 단계로 넘길 것 |
|---|---|---|
| 최초 신뢰 | 물리 장비·VM/컨테이너의 관계, 안정 host UID, DW 또는 METAHUMO 소유자, 독립 채널로 확인한 접속 신원 | 같은 장비의 별칭과 서로 다른 소유자를 구분한 노드 명세 |
| 실행기 준비 | 대상 OS용 네이티브 실행기, 전용 계정, 허용 작업·시간·CPU·RAM·디스크 한도 | 소유자가 확인한 Python·실행기·정책 SHA-256과 작업별 실행 파일 pin |
| 저장소 결속 | 작업·임시·캐시·결과 경로, 각 마운트 신원, 물리 풀 관측과 공통 예약 원장 | 두 VM이 공유하는 SSD에는 같은 풀 UID. 독립 볼륨·마운트 신원을 설명할 수 없는 쓰기는 보류 |
| 후보 등록과 기능 시험 | 별도 후보 카탈로그, 이름을 지정한 작업, 작은 공개 입력 및 미리 계산한 기대 출력 해시 | 같은 노드에서 실행한 native 영수증·stdout·종료 증거. 물리 풀이 연결됐다면 종료보다 새로운 표본과 예약 반납 |
| 운영 공개 | 시험한 노드·작업만 추가한 후보, 다시 관측한 입장 조건 | 기존 카탈로그 잠금 안에서 원본이 같은지 대조하고 원자 교체. 소유권·판본·작업이 바뀌면 재시험 |
| 운영·철회 | 새 요청을 차단하고 시작된 작업 ID를 재조회. 보관 결과·반납을 확인한 뒤 프로필과 자격을 회수 | 다른 호스트로 재제출하기 전에 원래 writer 종료 또는 해당 소유자의 차단 확인 |

### 1. Linux에서 실제 쓰기 경로 확인

운영자가 사용할 마운트를 승인하고 worker와 **같은 마운트 namespace**에서 실행한다. 최초 관측의 경로를 운영자의 장치 등록과 대조한다. 마운트가 이미 빠진 상태의 관측을 그대로 승인하면 루트 디스크를 잘못 결속할 수 있다.

```sh
python3 scripts/node_storage_probe.py --directory "$WRITER_DIR"
python3 scripts/node_storage_probe.py --directory "$WRITER_DIR" \
  --boot-id "$APPROVED_BOOT" --mount-id "$APPROVED_MOUNT" --reserve-bytes "$RESERVE_BYTES"
```

`omc nodes probe-storage`도 같은 인자를 받는다. 첫 호출은 읽기 전용이다. 두 번째는 boot·mount·여유를 먼저 검사하고, 허용된 로컬 파일시스템의 전용 임시 디렉터리에서 SQLite 한 행을 기록한다. DB·WAL·SHM의 열린 descriptor와 mount ID를 확인하고 재개방해 행을 읽은 뒤 시험 파일을 정리한다. boot/mount ID의 수명은 해당 부팅·namespace다. 실제 애플리케이션이 별도 경로를 열면 그 경로도 해당 작업에서 확인해야 한다. [SQLite WAL의 운영 조건](https://sqlite.org/wal.html)

등록된 Linux POSIX 클러스터의 실제 worker는 실행 직전 자기가 만든 작업별 임시 디렉터리를 다시 관측한다. 별도 `tmp_root`를 쓰면 볼륨 등록에 그 역할도 포함한다. 이전에 만든 등록에서 이 역할이 빠지면 재결속 전까지 해당 writer는 보류한다. 워커 코드를 pin한 기존 설치에서는 소유자의 배포·되돌림 경로로 판본을 전환해야 효과가 난다.

### 2. 운영 카탈로그를 건드리지 않고 후보 시험

`ACTIVE`는 기존 소유 카탈로그, `STAGED`는 **다른 디렉터리**에 둘 후보 카탈로그다. `NODE_SPEC`과 `PROFILE_SPEC`에는 소유자가 검토한 기존 launch 노드 및 작업 프로필 형식의 JSON 객체를 하나씩 둔다. 노드에는 authority, UID, 등록된 SSH 경로, 설치 경로·세 가지 해시, 예비량·작업 한도가 필요하다. 프로필에는 설치된 argv, cwd, executable_sha256이 필요하다. 검토한 기존 등록에서 추출할 때는 `jq --arg n "$NODE" '.nodes[$n]'`, `jq --arg p "$PROGRAM" --arg n "$NODE" '.programs[$p].profiles[$n]'`을 사용할 수 있다. 새로운 장비에는 그 장비에서 확인한 값으로 작성한다.

```sh
omc nodes --catalog "$ACTIVE" stage --node "$NODE" --program "$PROGRAM" \
  --authority "$AUTHORITY" --node-file "$NODE_SPEC" --profile-file "$PROFILE_SPEC" --candidate "$STAGED"

omc launch --catalog "$STAGED" run "$PROGRAM" --on "$NODE" --id "$RUN_ID" \
  --memory 128M --input "$INPUT" --expected-stdout-sha256 "$EXPECTED_STDOUT"

omc nodes --catalog "$ACTIVE" accept --candidate "$STAGED" --node "$NODE" \
  --authority "$AUTHORITY" --program "$PROGRAM" --run-id "$RUN_ID" \
  --input-sha256 "$INPUT_SHA" --expected-stdout-sha256 "$EXPECTED_STDOUT"
```

마지막 명령의 `QUALIFIED`를 확인한 뒤 같은 인자에 `--apply`를 붙이면 해당 프로필을 공개한다. 후보에 무관한 등록이나 변경이 섞이면 거절한다. 수용 시 한 시간 이내의 검증 결과, 디스크에 수집한 stdout과 실제 실행기의 동일 작업 결과, 새 입장 판단을 대조한다. 통신이 끊기면 같은 ID로 결과를 조회한다. 새 요청 ID로 미확정 작업을 복제하면 안 된다.

- **Linux/WSL 클러스터**에서는 작업공간과 임시 경로가 결속된 실행기 및 주문을 받을 실제 물리 풀 등록이 필요하다. 새 프로필의 `require_writer_mount`는 이후 정상 `launch plan/run`에서도 검사한다. `pool-register`는 공급자가 확인한 물리 풀과 이미 준비된 실행 노드를 연결하는 단계다. 장치 경로를 모르는 새 노드를 같은 이름의 풀에 임의 등록하면 안 된다. 한 프로필에 실제 backing을 하나로 설명할 수 없는 경우 분리하거나 계속 보류한다.
- **Windows 네이티브**에서는 실행기 Job Object의 종료 후 활성 프로세스가 0이어야 한다. 이번 수용 경로에서 공개할 수 있는 것은 기존 크기 제한이 있는 해시·gzip·버전 작업이다. Windows 볼륨에서 Linux WAL probe가 검증됐다고 표시하지 않는다.
- **macOS**의 기존 실행 경로를 계속 사용할 수 있다. 이 엄격한 POSIX 신규 등록에는 현재 Linux 마운트 확인이 필요하다. 새 macOS 저장소 writer의 수용에는 native 볼륨 식별과 대응하는 검증 구현이 추가로 필요하다.
- **회사 장비**는 METAHUMO가 설치한 실행기·작업·데이터 허용 범위를 따른다. 회사 AILAB 조회에 보이는 새 노드는 관측 후보이고, 회사 실행 프로필은 해당 소유자가 발행한다. DW 소스를 임의로 보내거나 공개 작업자를 개인 디스크 복구 담당자로 지정하지 않는다. [운영 소유 경계](OMC_OPERATING_MODEL.md)

### 3. 첫 작업에서 회수·재개까지 확인

[풀 등록과 회수 계약](RESOURCE_ADMISSION.md)의 `physical_pool`, 공통 원장, `pool_recoveries`를 연결한다. 일반 신규 배정은 원래 사용량과 예비량을 확인한다. 회수는 등록된 소유자가 재생성 가능성을 증명한 자료로 한정한다. 임시 경로에 있다는 사실만으로 SQLite 원본을 이 대상으로 등록할 수 없다.

RAM 회수 기록이 손상돼도 독립 디스크 회수에 `max_memory_full_avg10`을 명시한 풀은 네이티브 소유자의 실제 RAM 예비량·PSI 검사 아래 진행할 수 있다. 한도가 없거나 측정 불가·실제 압박이면 보류한다. 감독기의 dry-run과 실행 판본 불일치 차단은 계속 적용된다. 이미 발행한 작업의 영수증은 같은 ID로 대조한다. RAM 회수 기록과 예산 자체는 별도의 최신 백업·실행 영수증으로 복원해야 한다.

합격 조건은 ① 압박 풀의 새 쓰기 차단 ② 독립된 허용 목적지에서 출력 검증 ③ 원본 보존·복원 검증 후 회수 ④ 완료보다 최신인 같은 풀의 실측 ⑤ 작은 작업 재입장·종료·반납이다. `NO_CANDIDATE`와 `NO_PROGRESS`는 운영자에게 남긴다. 일반 HTTP 서비스는 그 뒤 같은 서비스·판본의 독립 복제본이 준비됐을 때 [서비스 라우팅](REBALANCER.md)을 검증한다.
