# 이용자 작업의 디스크·메모리 입장과 재배치

`omc run`과 `omc launch plan/run`은 같은 배정기를 사용한다. 새 요청은 등록된 실행 경로 안에서 RAM 예비량, 실행기 한도와 저장소 여유를 확인한다. 선호한 경로가 부족하면 같은 권한 범위의 적격 후보를 고른다. 지정한 `--on` 경로가 부족하거나 모든 후보가 막히면 `WAITING`을 반환한다. 같은 실행 ID로 다시 조회·제출하면 이미 시작한 작업의 중복 실행을 막는다.

## 설치 후 기본으로 적용되는 검사

- POSIX 클러스터 실행기는 작업·임시·캐시·등록된 backing 경로의 여유를 각각 확인한다. 실행 중인 작업의 선언 상한과 OS 가용 RAM, Linux에 보이는 작업 slice와 부모의 `memory.max`·`memory.high`까지 확인한다. 소유 잠금에서 입장을 재검사한다. RAM 예약은 기존 작업이 아직 상한까지 커질 수 있다고 보수적으로 계산한다.
- Windows 실행기는 작업 볼륨의 예비량에 고정된 작업공간 상한 64 MiB를 더한다. 작업 볼륨과 시스템 볼륨이 같으면 시스템 예비량도 그만큼 남겨야 한다. 예전 Windows 실행기가 볼륨 구분을 보고하지 않으면 배정기가 두 볼륨 모두에 여유를 요구한다.
- AILAB 배치와 systemd edge의 POSIX 파일시스템 검사는 등록 작업 위치의 새 쓰기와 여유를 비교한다. 노드의 `disk_reserve_bytes`가 있으면 그 값을 쓰고, 없으면 파일시스템 크기의 5%를 예비량으로 잡는다. AILAB 명령의 실제 쓰기 상한 집행은 해당 배치 소유자 몫이다. 로컬 scratch는 선택한 storage profile의 네이티브 입장 검사를 사용한다. 조정기 자체도 실행 결과를 저장할 여유를 확인한다.
- OMC 메모리 감독기는 상태 파일을 동기화한 뒤 원자 교체하고 부모 디렉터리도 동기화한다. 손상된 회수 기록 또는 기존 잠금과 함께 사라진 기록은 `UNAVAILABLE`로 남긴다. 해당 회차의 변경을 보류하고 다른 관측을 계속한다. `DEGRADED` 상태는 운영자에게 보이며 기존 회수 횟수·바이트를 초기화하지 않는다.

## 물리 풀을 공유하는 설치

게스트가 볼 수 있는 파일시스템과 그 뒤의 물리 용량은 별개의 제약이다. 풀 소유자는 같은 물리 저장소에 작업을 쓰는 노드를 **설치 단위로 한 번** 연결한다. 이후 이 카탈로그를 사용하는 모든 이용자에게 계획·실행 검사가 적용된다. 독립 HDD에 쓰는 경로는 실제 backing을 기준으로 따로 등록한다. 하나의 노드 안에서 프로그램별 backing이 다르면 서로 다른 소유 경로로 등록하거나, 그 노드가 사용할 수 있는 해당 풀의 전체 작업 상한을 보수적으로 반영한다.

소유자가 발행하는 관측 파일은 `storage-pool-observation/v1` JSON이다. `pool_uuid`(안정된 물리 풀 ID), `epoch`(UTC Unix 초), `size_bytes`, `data_percent`, `metadata_percent`가 필요하다. Linux LVM 외의 저장소도 이 단위와 의미를 제공할 수 있다. 메타데이터가 별도 제약이 없는 저장소에서만 `metadata_percent`를 0으로 발행한다. 자료 원문과 자격증명은 필요 없다.

아래 이름과 한계는 예시다. 기존 신뢰 관계로 같은 실행 소유자가 관리하는 관측 파일과 전용 예약 디렉터리를 지정한다. 여러 카탈로그가 같은 풀을 쓰면 동일한 관측·예약 디렉터리·정책을 공유한다. 예약 디렉터리의 부모는 미리 준비하고 OMC 실행 소유자만 쓰도록 한다. 새 전용 디렉터리는 등록 명령이 생성한다. 서로 다른 OS 계정의 이용자는 같은 소유 실행 서비스를 통해 제출한다. 별개 서비스의 로컬 사본 두 개로는 동시 입장을 조정할 수 없다.

```sh
omc launch --catalog /srv/omc/catalog.json pool-register \
  --node worker-a --node worker-b --pool-uuid pool-a \
  --observation /srv/omc/observations/pool-a.json \
  --ledger-directory /srv/omc/reservations/pool-a \
  --data-ceiling-percent 80 --metadata-ceiling-percent 90 --max-age-seconds 120

omc launch --catalog /srv/omc/catalog.json pool-status
omc launch --catalog /srv/omc/catalog.json plan example-job
```

같은 풀의 별칭은 여유를 합산하지 않는다. 배정 시 풀 사용량과 기존 예약을 빼고 작업 증가량이 남는지 검사한다. 실제 제출 직전에 공통 잠금 아래 재검사하고 작업 의도와 예약을 영속화한 뒤 넘긴다. 소수 둘째 자리 사용률의 보고 정밀도를 고려해 0.01%p를 여유로 둔다. 관측 만료·풀 신원 불일치·원장 손상은 해당 경로를 보류시킨다. POSIX 실행기가 공유 풀 ID를 보고하는데 등록이 없거나 다르면 `PHYSICAL_POOL_BINDING_REQUIRED`다.

네이티브 종료가 확정된 작업도 **종료보다 새 물리 표본**을 받을 때까지 성장 예약을 유지한다. 결과가 불명확하면 원래 실행 ID로 소유자 결과를 대조한다. 시작 전 거절이 확정되면 그 예약을 반납한다. 별도로 보내는 클러스터 입력 아카이브도 길이와 내용을 고정해 같은 풀에서 예약하며 전송이 끊기면 같은 내용의 재시도가 원래 예약을 이어 쓴다. 이미 사용한 원본 블록의 회수는 해당 저장소 소유자가 복구 사본·원래 경로를 검증하고 풀에서 재측정하는 절차를 따른다.

`pool-status`에는 목표까지 부족한 바이트, 아직 실행 중이거나 결과 미확정인 예약 수, 새 표본을 기다리는 완료 건, 연결된 노드와 다음 조치가 나온다. `ops inspect`와 감독기도 같은 정보를 읽는다. 별도 카탈로그를 쓰는 설치에서는 ops 설정의 `launch_catalog`에 경로를 지정한다. 등록이 없으면 `UNREGISTERED`, 관측 실패는 `UNAVAILABLE`이다. 다른 프로그램이 OMC 밖에서 쓰는 공간과 게스트에서 관측할 수 없는 backing은 저장소 제공자의 예비량·쿼터·신선한 관측으로 관리한다.

배정기 변경은 갱신된 OMC에서 적용된다. 체크섬으로 고정된 원격 POSIX·Windows 실행기의 실행 시점 강화는 기존 소유 배포 절차로 해당 실행기 판본을 갱신한 뒤 적용된다. 기존 실행의 판본과 영수증은 보존한다.

## 여유가 있는 경로 선택

자동 배정은 권한·실행기 우선순위와 기존 입장 검사를 먼저 적용한다. 같은 우선순위에서 비교할 수 있는 후보가 여럿이면, 이번 요청이 가용 RAM과 디스크 각각의 몇 %를 차지하는지 계산한다. 그중 가장 큰 비율이 작은 후보를 우선한다. 예를 들어 RAM은 충분해도 요청 한 건이 작업 디스크의 남은 예산 전부를 차지한다면 다른 여유 있는 경로를 고를 수 있다. 계획의 `request_pressure`에 제약 자원과 비율이 나온다. 디스크 여유가 미관측인 후보는 같은 우선순위의 두 자원 관측 후보 다음에 검토한다. 명시적 `--on`, `--prefer`, 기존의 별도 실측 시간 선택은 각자의 계약을 따른다. Kubernetes의 필터·점수 분리에서 비교 절차를 가져왔다. 요청 대비 가장 좁은 여유를 비교하는 계산은 OMC 정책이다. [Kubernetes Scheduler Configuration](https://kubernetes.io/docs/reference/scheduling/config/#scheduling-plugins)

## 이미 찬 풀의 회복

`ops loop`는 새 작업이 모두 대기 중이어도 등록된 소유자에게 검증된 작업공간 한 건의 회수를 요청할 수 있다. 높은 사용률에서 회수를 시작하고 더 낮은 목표까지 여유를 확보하는 방식은 Kubernetes의 이미지 수명 관리와 최소 회수량 설계를 참고했다. 임시파일이 지워진 직후에는 원장이 `AWAITING_SAMPLE`을 유지한다. 동일한 물리 풀에서 완료 시각보다 새로운 표본을 받아야 다음 회차 또는 목표 도달을 판단한다. `logical_bytes`는 소유자가 정리한 파일 길이의 합이며 `net_used_decrease_bytes`는 동시 쓰기를 포함한 풀 사용량의 관측 차이다. [Kubernetes Garbage Collection](https://kubernetes.io/docs/concepts/architecture/garbage-collection/#container-image-lifecycle) · [Kubernetes Minimum eviction reclaim](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/#minimum-eviction-reclaim)

아래는 단독 감독기의 설정 예시다. 기존 ops 설정을 쓰는 설치에서는 기존 기능을 보존하고 풀 회수 필드를 추가한다. 예시의 풀은 이미 `pool-register`에서 등록했고 입장 상한은 80%다. `launch_catalog`는 해당 설치의 실제 카탈로그를 가리킨다. 한 풀에는 회수 담당자 한 곳을 지정하며 여러 이용자·감독기는 해당 풀의 잠금과 작업 ID를 공유한다.

```json
{
  "schema": "omc-ops-config/1",
  "routing": {"enabled": false, "servers": []},
  "launch_catalog": "/srv/omc/catalog.json",
  "pool_recoveries": {
    "pool-a": {
      "node": "worker-a",
      "target_percent": 75,
      "max_rounds": 4,
      "max_memory_full_avg10": 5
    }
  }
}
```

- 담당 POSIX 실행기는 같은 `physical_pool_uuid`, `maintain_successful_ci: true`, `storage_recovery_version: 1`과 카탈로그에 고정된 판본을 보고해야 한다. 소유자의 `work_root`가 그 풀에 실제로 있어야 한다. 작업·결과가 미확정이거나 가용 RAM이 소유자가 정한 예비량에 128 MiB를 더한 값보다 적으면 회수를 미룬다. `max_memory_full_avg10`은 선택 사항이다. 설정한 경우 Linux에서 메모리 때문에 유휴 상태가 아닌 작업 전체가 동시에 정체된 최근 10초 평균 백분율을 확인한다. 관측할 수 없으면 회수를 미룬다. 디스크 회수 때문에 메모리 정체가 더 심해지는 경우를 피하기 위한 검사다. [Linux Pressure Stall Information](https://docs.kernel.org/accounting/psi.html#pressure-interface)
- 내장 어댑터는 기존 재생성 가능 CI 작업의 성공 증거와 보관된 입력 아카이브의 SHA-256을 재검사한다. 한 번에 성공한 작업 하나의 `source`와 `tmp`만 정리하고 아카이브·요청·로그·결과를 보존한다. 다른 개인 프로젝트도 DW 소유자가 POSIX 실행기 설치 시 `--recovery-project OWNER/REPO`로 등록할 수 있다. 이 경우 기존 재생성 가능 작업 종류, `omc-ci-result/1` 성공 결과의 저장소·판본·그룹·입력 해시·성공 단계, 요청 기록, 아카이브 안의 `cluster-input.json`의 저장소·판본까지 일치해야 한다. 회사의 소스 허용 범위는 회사 소유자가 관리한다.
- 기존 감독기의 기본 조회로는 후보 판단만 확인한다. `--apply`를 사용하는 등록 감독기에서만 실제 회수가 시작된다. 아래는 독립 시험용 ops 구성에서 한 회차의 판단을 조회하는 명령이다. 정상 운영에서는 기존 감독기가 이 설정을 소비한다. systemd 사용자 환경에서 저장소 회수만 등록한 설치도 `python3 deploy/configure_ops_stack.py --controller-only --controller-config /srv/omc/ops.json --start`로 같은 감독기와 타이머를 설치할 수 있다. 설정과 같은 디렉터리의 `controller.json`이 감독 상태다.

```sh
omc ops loop --config /srv/omc/ops.json --state /srv/omc/preview.json --steps 1 --interval 30
omc launch --catalog /srv/omc/catalog.json pool-status
```

`NO_CANDIDATE`는 맡긴 범위에 회수 대상이 없다는 뜻이다. 남은 회차 예산이 있고 5분 뒤 신선한 물리 표본이 들어오면 네이티브 소유자의 성공 작업 목록이 달라졌는지 읽기 전용으로 확인한다. 이 목록 변화는 재검사를 시작할 근거이며 새 대상도 원본·결과를 다시 검증한다. `NO_PROGRESS`는 최신 물리 표본에서 감소를 확인하지 못한 상태다. 무진전·예산 소진에서는 반복 정리를 멈추고 풀 부족분을 계속 표시한다. 응답이 유실되면 원래 작업 ID의 소유자 결과만 조회한다. 메타데이터 압박은 별도 점검 대상이다. 입장 제한의 유일한 원인이 신규 요청의 예상 쓰기나 기존 예약이면 기존 파일을 정리하지 않는다.

## 기존 에이전트 설치에 반영하기

수정 중인 개발 체크아웃을 건드리지 않고 배포할 때는 같은 저장소의 CD 형제 위치에 배포 전용 linked worktree를 만든다. 원격 main에 게시된 깨끗한 판본에서 `python3 deploy/activate_resource_release.py`로 대상과 원장을 확인하고 `--apply`로 전환한다. 기존 카탈로그·워크플로 상태·조정 잠금의 위치를 Git 공통 디렉터리와 원래 상태 디렉터리 inode에 결속한다. 설치된 사용자 CLI의 run/launch/ops/nodes/rollout과 기존 감독기만 전환하고, 이전 launcher와 unit은 되돌림용으로 보관한다. 진행 중인 native work/KV 요청이 있으면 설치가 보류된다.

실제 쓰기 경로가 에이전트 기본 임시 폴더라면 운영자가 물리 backing과 상한을 확인한 별도 POSIX 볼륨 및 사용자 전용 0700 디렉터리를 먼저 준비한다. `deploy/configure_agent_tmp.py install --help`의 mount·fsid·용량·기존 경로 인자로 등록한다. 등록기는 기존 Bash 시작 파일에 관리 행을 추가한다. `systemd` 하위 명령은 서비스의 다음 기동에 쓸 환경과 마운트 사전 검사를 출력한다. `--bridge-running-python`을 지정하면 기존 Orca/Codex 환경에 속한 새 사용자-site Python 프로세스에서도 해당 임시 경로를 검증하고 고정한다. 별도 managed TMPDIR은 보존한다. 사용자 site를 끈 Python, 명시적인 경로, 이미 열린 파일은 이 브리지의 적용 범위 밖이다. 이 방식은 기존 대화·PTY의 강제 종료를 요구하지 않는다.

`omc launch pool-observe`는 connect-only 저장소 호스트의 실측을 등록하는 경로다. 새 writer 또는 회수 권한을 부여하지 않는다. 실행 노드를 등록할 때와 동일한 pool·관측·예비량 인자에 `--archive-watch-policy`를 지정하면 이미 보관 작업을 수행하는 HOH watcher의 동일 풀·최근 작업 ID/상태와 원본 할당 회수량을 `pool-status` 및 `ops inspect`에서 함께 조회한다. 원본 할당 회수와 동시 쓰기를 포함한 물리 풀 순감소를 따로 확인한다.

Proxmox의 CT가 파일을 반환했는데 thin pool에 빈 블록이 아직 반영되지 않을 때는 소유 호스트에서 `deploy/pool_root_discard.py`를 사용할 수 있다. root 소유 정책은 `ct_id`, `root_volume`, `root_uuid`, `vg`, `pool`, `pool_uuid`, `start_percent`를 지정한다. 함께 제공하는 `omc-pool-root-discard.service`와 timer는 기동 후 15분 및 6시간 간격에 현재 CT·LV 결속과 압력을 검사하고, 기준 이상이면 그 CT 루트의 미사용 블록만 반환한다. 추가 마운트는 제외한다. 저널의 `net_pool_decrease_bytes`는 전후 사용 청크 차이이며 동시 쓰기 때문에 음수일 수 있다. 서비스 데이터의 삭제량이나 물리 디스크 자체의 여유 증가와 구분한다.

Codex가 비로그인 Bash를 직접 시작하는 설치에서는 `configure_agent_tmp.py install`이 반환한 `nonlogin_bash_env`의 절대 경로를 해당 클라이언트 설정의 `shell_environment_policy.set.BASH_ENV`에 넣는다. 기존 환경 필터와 별도 managed TMPDIR를 유지하고, 새 네이티브 app-server의 `config/read`와 `command/exec`에서 실효 설정과 실제 임시 파일의 장치를 각각 확인한다. 이미 떠 있는 프로세스의 환경은 새 config만으로 바뀌지 않는다. 저장 경로가 확인된 설치만 연결하며 다른 용도의 BASH_ENV가 있으면 그 소유 시작 파일에서 두 설정을 명시적으로 연결한다. [Codex 셸 환경 설정](https://developers.openai.com/codex/config-advanced/#shell-environment-policy)
