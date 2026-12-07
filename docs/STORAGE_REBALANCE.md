# OMC 저장소 압력과 실제 회수 경계

## VM 전체를 옮기기 어려울 때 배포 입력만 분리하기

HOH 배포를 맡은 VM의 게스트 등록에 `"release_inputs": true`를 지정하면 기존 보관 타이머가 `/srv/hoh-main/native/<commit>/bundle.tar.gz`도 검사한다. 배포의 stage 단계는 이 입력을 업로드하고 실행 번들을 펼친다. 서비스와 rollback은 펼친 코드 및 별도의 프로필을 사용한다. 현재판·직전판, 미완료 배포, 보존 기간 이내의 입력은 SSD에 둔다. 완료 영수증과 원본이 모두 최소 7일을 지났고 commit·아카이브·manifest 지문이 맞는 입력이 대상이다.

두 사본을 각 디스크에서 다시 읽고, tar 안의 모든 일반 파일을 원래 배포 manifest로 확인한다. 원본을 반납할 때 게스트의 백업 잠금, HOH 배포 잠금, 파일의 독점 lease, 세대와 SHA-256을 다시 확인한다. 원본의 업로드 경로에서 빠진 파일은 두 NAS 보관소의 root 전용 디렉터리에서 `hoh-<commit>-<archiveSha256>.tar.gz`로 찾을 수 있다. 이름의 두 값은 원래 배포 영수증에 있다. 다음 명령은 선택한 사본을 새 경로로 복원하고 전체 지문을 재검사한다.

```sh
python3 deploy/journal_archive_cycle.py --policy "$HOME/.config/omc/journal-archive/policy.json" \
  --guest 100 --restore-bundle "$ARCHIVE_NAME" --copy secondary --output "$NEW_PRIVATE_FILE"
```

`omc trinity capacity`의 `observed_bytes_by_kind`에는 후보 종류별 SSD 할당량이 담긴다. 호스트의 메모리·I/O 대기율이 높으면 목록과 예상량까지만 반환하고 무거운 해시 검증과 이전은 다음 회차로 미룬다. `omc launch pool-status`의 `last_effect_by_kind`에서 마지막 회차에 실제 반납한 파일을 확인한다. 물리 풀 감소량은 호스트의 후속 표본에서 별도로 확인한다.

## 보관 후보가 부족할 때의 닫힌 저널 회수

`omc launch pool-status`의 `backup_waits`는 백업 중인 게스트별로 표시한다. 컨테이너가 suspend 모드로 전환되어 NFS 임시 디렉터리를 쓰고, 같은 백업 프로세스가 현재 쓰는 게스트 로그에서 소유권 설정 오류가 반복되면 `backup_issue.code`가 `NFS_STAGING_OWNERSHIP_ERRORS`다. 백업 담당자는 임시 파일시스템의 가용량, 숫자 UID·GID, ACL·확장 속성 보존과 복원을 확인한다. 백업 잠금은 원래 작업이 끝나고 게스트·볼륨 식별을 재검사한 뒤 풀린 것으로 판정한다.

운영 CLI는 `launch pool-journal-owner`로 결속한 정책 지문과 진행 중 의도, 최근 회차·물리 표본을 `launch pool-status`에서 보여 준다. 이 조회로 보관기를 추가 실행하거나 후보 바이트를 새 작업의 여유로 계상하지 않는다.

저널 정책 옆에 소유자 전용 `placement-owner.json`을 등록하면 같은 타이머가 기존 LVM 자동 확장의 설정·여유 extent와 복구 시험의 판정을 다시 읽는다. 필드는 `pool_uuid`, Proxmox의 `/etc/omc/capacity-trial-<id>.json` 경로인 `policy`, 해당 파일의 `sha256`이다. `secondary_journal_owner.placement_alternatives`에서 실제로 옮겨야 하는 바이트와, 사용량이 그대로일 때 추가해야 하는 풀 용량을 각각 조회한다. 목적지가 서비스 검증에 실패하면 시험 VM만 정지한다. `--retire-trial`로 검증 기록과 원래 백업을 확인한 뒤 해당 시험 VM·디스크만 반납할 수 있다.

같은 정책 디렉터리에 0600 `releases.json`이 있으면 설치기는 구판 CLI 소유자 확인도 30분 주기로 등록한다. `omc-native-release-archive/1`에서 풀 UUID, OMC·scratch 실행기, 기존 ORCA_SETTING checkout·tier 설정과 다섯 소유 스크립트의 결합 지문을 지정한다. 물리 압박과 미사용 판본이 함께 확인될 때만 기존 `proxmox-scratch` 예약을 받아 `storage_runtime_releases.py --run`을 실행한다. 기존 소유자가 버전 응답, 암호화 백업, 복원, 경로 교환을 검증한다. 입력이 없으면 예약이 생기지 않으며 응답 유실은 원래 이전 영수증으로 대사한다.

대용량 VM의 디스크 배치를 변경하기 전에는 `deploy/pve_capacity_trial.py`가 Proxmox에서 원본 VM·LV·풀과 독립 NFS 목적지를 확인하고 최근 VMA를 별도 VMID에 복구할 수 있다. 기본 부팅·HA를 끈 복원 의도를 먼저 저장하고 그 의도의 native UPID만 조회한다. 완료된 복구본의 디스크 소유권을 확인하고 NIC를 제거한 후 게스트 에이전트로만 접근한다. 등록한 서비스와 로컬 HTTP 요청, 게스트 루트 SQLite FULL-sync 쓰기와 재개방을 운영 게스트와 비교한다. 비교 결과가 두 번 일치하거나 최대 세 번에 도달하면 복구본을 종료한다. `QUALIFIED`는 이 비교의 결과다. 서비스 외부 의존성, 원래 SSD로의 되돌리기 용량·시간과 실제 전환의 위임은 별도 조건이다. 원본 볼륨을 바꾸거나 제거하는 명령은 복구 시험에 포함하지 않는다.

같은 감독기의 메모리 회수 기록을 읽을 수 없으면 기존 요청과 누계는 보류한다. 등록된 레거시 기록이 현재 게스트의 init보다 오래됐고 체크포인트가 없으며, 방금 읽은 네이티브 입장 예비량이 충분하고 현재 회수 대상이 하나도 없을 때 별도 예산을 가진 브라우저·작업·KV 소유자는 자신의 원장과 입장 검사를 거쳐 다시 동작한다. `independent_memory_owners`에서 판단 근거를 조회한다. 체크포인트를 사용하는 회차는 커서에 고정된 SHA-256을 만족하는 사본으로 진행할 수 있다.

`deploy/journal_archive_cycle.py --policy /절대/경로/policy.json`으로 미리 본 뒤 `deploy/install_journal_archive.py --policy /절대/경로/policy.json --apply`로 사용자 systemd 타이머를 설치한다. 기존 OMC 물리 풀 표본과 보관 소유자의 실측 부족량 또는 `NO_ELIGIBLE_DATA`를 시작 조건으로 사용한다. Proxmox에서 풀 UUID와 각 게스트 디스크의 현재 슬롯·LV UUID를 재확인한다. 게스트마다 등록한 machine-id와 루트 파일시스템의 장치·fsid를 비교해 다른 마운트의 로그를 건드리지 않는다.

소유자 전용 0600 JSON 정책의 스키마는 `omc-journal-archive/1`이다. `pve`와 `nas`는 호스트 키를 검증하는 SSH 목적지, `omc`는 설치된 CLI 절대 경로다. `pool_uuid`, `target_percent`는 실제 풀과 상한을 지정한다. `guests`의 각 항목은 `id, kind, ssh, machine, root_source, root_fsid, slot, volume, volume_uuid`로 같은 게스트와 원본 디스크를 지정한다. CT는 기존 PVE 접속을, VM은 해당 게스트의 관리 접속을 쓴다. `stores`에는 NAS의 서로 다른 실제 마운트 두 개를 `mount, uuid`로 지정한다. `age`는 최소 보존 초, `batch, rate, reserve, archive_cap`은 각각 회차 바이트, 초당 전송 바이트, 각 목적지의 최소 여유 바이트, 게스트당 목적지별 최대 바이트다. `max_full_avg10`의 `io, memory`는 호스트 PSI 상한(%)이다.

닫힌 systemd 저널만 처리한다. 원본이 `ARCHIVED`이고 기본 보존기간을 넘었는지 확인한 뒤 네이티브 검사를 수행한다. NAS에서는 NFS로 내보내지 않은 root 전용 `omc-private-journal-archive/<machine-id>/<기존 이름>`에 보존한다. 두 디스크의 바이트와 SHA-256을 다시 읽고 저널을 검증한다. 원본의 이름·inode·mtime·ctime·바이트 지문이 여전히 같을 때만 그 원본 한 개를 반납한다. 재시작 시 같은 의도를 읽어 두 사본을 재검증한다. 손상 파일은 원위치에 남기고 다른 후보를 진행한다. 회차 끝의 게스트 루트 discard와 호스트 LVM 재측정으로 파일 크기와 물리 풀의 순변화를 구별한다. 순감소가 없으면 30분 후 다시 평가한다. 보관본은 NAS 관리자가 해당 파일에 `journalctl --verify --file=<경로>`와 `journalctl --file=<경로>`를 실행해 다시 읽을 수 있다.

## 2026-11-10 — Dell 디스크·메모리 owner 연결

기존 회사 `MEMORY_MANAGER`에 `scripts/resource_rebalance.py`를 추가하고,
완료된 고정 큐만 보던 `nas-tier-capacity80` 서비스에 연결했다. 매일 실행하는
기존 tiering 작업과 전송 잠금을 공유한다. CPU·RAM은 기존 `ailab-rebalance`가 맡으며,
디스크 이전은 그 owner의 최근 관측으로 입장하고 각 항목 직전에 다시 확인한다.

루트 여유 20GiB 아래에서 적격 자료를 검토하고 40GiB 회복을 목표로 한다.
한 회차 최대 4묶음·12GiB, 묶음당 4GiB, 32회 누계와 무진전 중단이 있다.
scratch는 소유 그래프의 3일 휴면 규칙으로 연결했고, 최근 읽힘·점유·DB·자격·환경
보호는 유지한다. 이 수치들은 사용자의 통합 조정 요청에 대한 AI 운영 선택이다.

이전은 기존 NAS adapter의 SHA·메타데이터·원자 교환 계약을 사용한다. 이후 native
그래프와 원래 경로 resolver에서 owner/asset/revision과 인용 멤버를 되읽는다.
HSWM의 원문 URI와 소비 경로를 보존하는 연결이며 공유 HSWM 정본·W를 수정하지 않는다.
상태·관측만 갱신되어도 의미 판본이 바뀐 것으로 취급하지 않도록 선언된 배치 규칙과
그 출처·볼륨 연결만 고정한다. 불확실한 실행은 같은 round를 보존하고 중단한다.

`ops inspect`의 `owner_memory`와 `owner_storage`는 등록된 같은 host UID를 사용한다.
메모리 조정기가 active여도 디스크의 WAITING_OWNER·WAITING_ELIGIBLE·STOPPED 상태를
가리지 않는다. 실제 감소량과 논리 이전량을 구분한다.
`health_scope=REGISTERED_FILESYSTEMS_ONLY`와 `controlled_filesystems`를 함께 읽는다.
현재 자동 조정 범위는 `/`이며, 이 항목의 HEALTHY를 다른 파티션·HDD·외장 SSD의
건강 또는 용량 정상으로 확장하지 않는다.

```sh
python3 cli.py ops inspect --config .local/ops/config.json
ssh delltower '~/.local/bin/nas-tier resource-status'
python3 -B -m unittest tests.test_owner_storage tests.test_ops_health tests.test_ops -q
```

소유 구현·그래프 결정·복구 계약은 회사 MEMORY_MANAGER의
`docs/RESOURCE_REBALANCE.md`와 `decision:disk-memory-rebalance`에 있다.
첫 실조회는 기존 다른 세션의 이전을 보존하는 `WAITING_OWNER`, 메모리 `ok`였다.
이를 새 조정기의 공간 회수 성공으로 집계하지 않는다. 등록된 URI·선택된 소유 그래프의
검증 범위를 전체 HSWM 실행·학습 완료로 확대하지 않는다.

후속 실운영에서는 새 조정기가 2회차·7묶음·7.502GiB를 이전하고 공간 목표에 도달했다.
이어 기존 `mm.py refresh-nas`를 연결해 NAS 관측 505→3,909판과 AIR 98판을
검증·반영했다. 완료한 7판은 생성 그래프에서도 같은 Asset/Owner, manifest SHA와
NAS 위치로 연결된다. 이 갱신은 metadata 관측이며 전체 payload 재해시가 아니다.

현재 `owner_storage.catalog_refresh`가 자료 목록의 VERIFIED/CURRENT·대기·실패와
신선도를 별도로 보여 준다. 게시 영수증·입력 판본·소유 어휘를 검사한 뒤 기존 관측과
생성 뷰만 갱신하고, 입력이 같으면 재작성하지 않는다. 편집 중인 배치 정책은 자동
관측이 활성화하지 않는다. 다음 압박 회차는 기존 pending ID·완료량·예산을 이어 쓰며
이미 끝난 자료를 이중 집계하지 않는다. 기존 native 전송 잠금은 그대로이고 관측 뷰의
publisher 잠금은 독립적이다. 추가 운영 계약은 소유 문서의 후속 절을 따른다.

아래 Dell scratch guard 설명은 10월 설치 이력이다. 11월 10일 확인한 설치판은
삭제 기능이 없는 후보 조회용이며 timer는 disabled다. 이 작업에서 자동 삭제기로
되돌리지 않았다.

## data-01 저장소 이전 검토

`scripts/storage_rebalance.py`는 data-01의 containerd 저장소를 읽고, 같은 제공 서버의
별도 20TB 로컬 ext4로 옮기는 **운영 검토안**을 만든다. 실행·삭제·서비스 정지는 하지 않는다.
기존 파일 [placement](HARDWARE_ADAPTIVE_PLACEMENT.md)는 원본을 보존하므로 회수량이 0이고,
등록 archive의 실제 이전은 ORCA_SETTING의 `storage-tier adaptive`가 담당한다.
운영 containerd는 archive adapter로 처리할 수 없다.

계획의 독자는 다음 유지보수 결정을 내리는 storage owner와 사용자다. 실제 장비 주소·
컨테이너 ID·개인 등록은 ignored `.local/storage-rebalance/`에만 남긴다. 새 공유 KG 기록이나
HSWM 실행 권한을 만들지 않는다. 이번 변경은 운영 진단이며 새 연구 결과가 아니다.

## 재현

```sh
python3 scripts/storage_rebalance.py --help
umask 077
mkdir -p .local/storage-rebalance
python3 scripts/storage_rebalance.py --collect \
  --host .local/storage-rebalance/host.json \
  --placement-state .local/placement/state/state.json \
  --runtime-state .local/rebalance-owner-loop/state-canonical.json \
  > .local/storage-rebalance/plan.json
# 지정한 policy가 있으면 해당 owner decision으로 목표 watermarks를 계산한다.
python3 scripts/storage_rebalance.py --collect \
  --host .local/storage-rebalance/host.json \
  --placement-state .local/placement/state/state.json \
  --runtime-state .local/rebalance-owner-loop/state-canonical.json \
  --pool-threshold-policy ~/.config/omc/pool-thresholds/policy.json
python3 -m unittest discover -s tests -p 'test_storage_rebalance.py' -v
```

`--collect`는 기존 SSH transport로 정해진 mount·용량·Docker ID/상태·containerd namespace만
읽는다. 컨테이너 환경 변수·자격 증명을 수집하지 않는다. 일반 `--observation FILE`은 동일한
owner 입력의 검사를 재현하며 새 현장 관측이 아니다. 300초 넘은 관측은 거절한다.
기존 계획과 비교할 때는 새 출력 파일에 `--verify-before <이전 plan.json>`을 사용한다.
동일 파일로 입력과 출력을 리다이렉션하지 않는다.

`--host`는 운영자가 선택한 private `omc-storage-owner-host/1` 입력이다. `host_uid`,
`ssh_target`, `pool_uuid`, `bulk_uuid`, `source_path`, `source_device`, `target_path`,
`target_mount`, `target_device`를 담는다. 그래프나 모델 출력에서 접속 권한을 유도하지 않는다.
현재 매핑은 ignored 경로에만 있고 코드·테스트에는 실제 내부 주소·장치 UUID를 넣지 않는다.

계획은 원래 소비 경로를 유지하는 로컬 bind mount를 제안한다. provider 자신의 OS 디스크를
자신이 제공하는 NFS로 이전하는 순환 의존성, 동일 장치, 다른 UUID, 기존 목적지,
100GiB reserve 침범, 다른 containerd namespace를 거절한다. 98% emergency는 그대로다.
정지 승인이 있어도 복사·복원·guard·실행기 조건 없이 실행 가능한 계획으로 승격하지 않는다.

`--maintenance-policy FILE`은 기존 사용자 결정을 다시 묻지 않고 계획에 결속한다.
private JSON은 `schema: omc-storage-maintenance-policy/1`, `registration_digest`(선택한
host JSON의 canonical SHA-256), `decision: AUTHORIZED_WITHOUT_SERVICE_INTERRUPTION`,
`source_ref`(결정 원문 참조)만 받는다. 다른 host 등록이나 추가 권한 필드는 거절한다.
실행 서비스가 있으면 `HOLD_SERVICE_CONTINUITY`를 내며, Docker live-restore 설정도
containerd root의 무중단 이전이나 검증된 failover를 증명하지 않는다. 이 기록은 실행 권한,
복구 검증, 저장소 admission을 대체하지 않는다.

pool 계산의 시작·해제 수치는 owner의 `omc-pool-thresholds/v1` 결정에서 읽는다.
`--pool-threshold-policy FILE`을 주면 그 승인된 policy와 fresh decision을 사용하고, 생략하면
로컬 owner registry의 baseline을 resolver가 읽는다. 출력은 policy hash·mode·decision ID를
함께 보존한다. 해제 목표는 strict below로 계산하며 실제 압력 해제에는 owner의 root 여유
검사도 필요하다. 원격 쓰기·공유 블록의 효과는 미측정이다.

## USL과 HSWM 보존

선택한 기존 placement state와 runtime state **전체 JSON**의 digest를 비교한다.
USL resource/link/meaning UID·locator·참여 역할과 순서·metadata·revision, HSWM read-set 및
미래 추가 필드도 비교에 포함된다. 두 state가 서로 다른 USL graph를 담으면 거절한다.
이 검사는 선택한 owner export의 보존이며 canonical HSWM 저장소나 전체 KG의 현장 검사와
다르다. native USL `adapt --format resource-graph --operation check`로 graph 구조도 검사한다.

containerd 이동은 애플리케이션 경로와 이미지·컨테이너 ID를 유지해야 한다. 따라서 이 계획은
USL locator 변경도 요구하지 않는다. 실제 전환 뒤에는 원래 소비 경로, 이미지 전체 집합,
기존 컨테이너 ID·mount·서비스 건강, owner state와 source hash를 다시 검사해야 한다.
검사기의 PASS를 실제 이전 완료나 전체 의미 보존의 증명으로 표현하지 않는다.

## 승인 대상과 이전 순서

실제 대상·예상 용량·실행 중 서비스 목록과 unit 초안은 private plan과
`.local/storage-rebalance/maintenance.md`를 따른다. 이 문서 자체는 정지 승인이 아니다.

1. 최신 pool·목적지 UUID·독립 복구 공간·이미지/컨테이너 집합을 재확인한다. 원격 쓰기의
   증가량·프로세스 수명도 관리 runner가 관측하도록 owner 실행기를 연결한다. 거절을 우회하지 않는다.
2. 영향을 받는 서비스의 유지보수 중단 범위를 확정한다. 관측된 실행 컨테이너만 정상 종료하고
   Docker socket·Docker·containerd writer를 정지한다. 다른 writer·overlay mount가 남으면 중단한다.
   NFS 서버와 VM200 부팅 디스크는 이동하거나 정지하지 않는다.
3. 중지된 원본을 별도 디스크의 복구 사본과 20TB 목적지에 복사한다. numeric UID/GID, ACL,
   xattr, 내부 hardlink, sparse 파일과 내용 hash를 검증한다. 이 동작은 root 권한을 가진
   소유 실행기의 서버 로컬 ext4 경로에서 수행하며 NFS squash를 통해 metadata를 복원하지 않는다.
4. 복구 사본의 전체 readback과 목적지 검증 뒤 원래 경로를 새 ext4 자료에 bind한다.
   Docker와 containerd에 mount 의존성을 설치하여 미마운트 시 SSD로 쓰는 fallback을 막는다.
   일반 `data-root` 변경만으로 containerd 위치가 바뀐다고 가정하지 않는다.
5. 원래 실행하던 컨테이너만 시작한다. 전체 이미지 ID·컨테이너 ID·volume/bind 경로와
   기존 health/readiness를 대조하고 원래 포트의 기능을 검증한다. USL/HSWM 선택 state도 비교한다.
6. 검증을 마친 원본 SSD 사본만 회수하고 root TRIM 전후의 실제 thin-pool 사용률을 측정한다.
   `du` 크기, Docker의 reclaimable 표시, TRIM 보고 bytes를 실제 회수량으로 더하지 않는다.

새 저장소에 쓰기가 발생한 뒤에는 오래된 SSD 사본으로 단순 전환하지 않는다. 서비스를 다시
정상 종료하고 새 저장소의 변경분을 보존·대조한 후 역방향 복구해야 한다. 시작 전 실패라면
원래 디렉터리와 mount 의존성을 원복한다. 복구 과정 자체가 실패하면 미완료 상태를 남긴다.

Docker의 공식 문서는 containerd image store에서 이미지·snapshot과 Docker volume/config의
저장소가 나뉘며 `data-root`로 전자를 변경하지 못한다고 설명한다.
[Docker 저장 디렉터리](https://docs.docker.com/engine/daemon/#daemon-data-directory),
[containerd 운영 문서](https://github.com/containerd/containerd/blob/main/docs/ops.md).
bind mount 선택은 경로를 보존하려는 이 환경의 운영 설계이며 upstream의 무중단 이전 보장이 아니다.

## 2026-10-18 HSWM 연결 유지 조건 반영

사용자는 작업 진행을 승인하면서 HSWM 연결 유지를 요구했다. 전체 containerd 이전은
canonical Neo4j를 포함한 15개 실행 서비스의 정지가 필요하므로 현재 조건에서는 보류한다.
기존 승인을 재요청하지 않으며, 유지보수 결정과 최신 관측은 ignored
`.local/storage-rebalance/maintenance-policy.json`, `plan-continuity.json`에 보존한다.

13:30 UTC 관측은 pool 84.55%, 후보 21.07GB다. 그사이 다른 저장소 작업이 회수한 양을
본 작업의 성과로 합산하지 않는다. 80% 미만까지 약 17.75GB가 더 필요하다.
13:38 UTC 재관측은 84.57%, 필요량 약 17.83GB이며, 등록된 56개 자료는 모두 이미 bulk에 있다.
HSWM 정본 read-set 3개는 `VERIFIED_READ_ONLY`, KG 조회와 연구 fabric doctor는 통과했다.
HOH 운영 응답은 chat `READY`, native HSWM `CONNECTED_EXPERIMENTAL`이다.
이는 연결 상태 관측이며 새 모델 실행·학습이나 추천 품질 검증이 아니다.
서비스 정지·이전·추가 회수는 하지 않았다. 아래 수치는 승인 전 당시 관측이다.

## 2026-10-18 앞선 준비 결과

실제 검사에서 containerd 약 34.06GB, 실행 컨테이너 15개/전체 18개를 확인했다.
pool 97.49%에서 모든 후보 블록이 반환된다는 가정이면 약 88.76%이며 85%까지는
추가 약 14.66GB가 필요하다. 공유 블록·동시 쓰기 때문에 실제 결과는 다를 수 있다.
후속 read-only 관측은 pool 96.92%였으며 같은 후보의 예상치는 약 88.19%, 추가 필요량은
약 12.44GB다. 이 사이 다른 저장소 작업도 진행 중이었으므로 감소를 본 작업의 회수로 계산하지 않는다.
8개 반례 검사와 native USL 구조 검사가 통과했다. 선택한 USL graph는 자원 두 개이며
그중 파일 자원 하나의 원문 449 bytes/SHA-256도 일치했다. 전체 KG의 모든 자원을 검사한 것은 아니다.
**이번 준비 작업의 추가 회수는 0이며 서비스 정지·이전은 미실행이다.**
당시 다음 결정은 private 유지보수안의 서비스 중단 허용 여부였으며, 후속 결정은 위에 기록했다.

## 내부 장비 관측과 Dell scratch guard

2026-10-18에 Dell 루트 디스크가 `/var/tmp/kjra-scratch`(421G)로 가득 차 Orca main이 `ENOSPC`로
응답을 멈췄다(10-11 사건과 같은 원인). 사용자 요청에 따라 1단계로 관측과 자동 정리만 설치했다.
자료 이전·서비스 재시작은 하지 않으며 실행 중 세션을 건드리지 않는다.

- **관측:** `scripts/fleet_memory.py`가 dev-01 사용자 timer(15분)로 등록 장비의 로컬 filesystem,
  RAM, swap, LVM thin pool과 guard 상태를 읽기 전용 sh probe로 읽는다. 85% 이상 warning,
  95% 이상 critical(종료 코드 3), RAM 여유 10% 미만 warning이다. 장비 목록은 private
  `~/.config/omc/fleet-hosts.json`(원본 `.local/fleet-memory/hosts.json`), 최신 결과는
  `~/.local/state/omc/fleet-memory.json`이다.
- **정리:** `deploy/omc-scratch-guard`가 Dell kjra 사용자 timer(10분)로 scratch filesystem 사용률을
  본다. `HIGH_PCT`(85) 미만이면 아무것도 하지 않는다. 그 이상이면 scratch 최상위 항목
  (`claude-<uid>/` 아래는 한 단계 더 깊은 항목) 중 `IDLE_MIN`(3일) 안에 수정된 파일이 없고,
  읽을 수 있는 프로세스가 fd/cwd로 잡고 있지 않으며, 이름이 `PROTECT_REGEX`(`env`)와 맞지 않는
  것만 지운다. 정리 후에도 `CRIT_PCT`(95) 이상이면 종료 코드 3으로 실패한다.
  읽을 수 없는 하위 디렉터리가 있는 항목은 유휴를 증명할 수 없으므로 보존한다(10-19 19:16부터
  이 경우 `find` 실패로 guard가 매번 중단됐다). 목록 비교는 `LC_ALL=C`로 하고 삭제 직전 보존 목록과
  다시 정확히 대조한다(10-20 첫 수정본은 ko_KR 정렬로 `comm` 경고를 냈다).
  scratch 밖, `/srv/sim`, DGX의 k8s 볼륨·모델 캐시는 관측만 한다.
- **작업 메모리 상자:** `deploy/omc-job-memory-cap`이 Dell kjra 사용자 서비스로 15초마다 Orca 터미널
  daemon scope 안을 본다. claude/codex 아래 shell·wrapper 다음의 첫 프로세스를 작업 root로 보고,
  그 트리의 anon RSS 합이 `TRIGGER_GIB`(8)에 이르면 트리 전체를 새 `omc-jobcap-<pid>-<start>.scope`
  (`MemoryMax` 40G, swap 0, `OOMPolicy=continue`)로 옮긴다. 넘치면 그 상자 안에서만 OOM이 난다.
  나중에 fork된 자식은 같은 상자에 붙인다. 신호를 보내지 않으며 agent·shell·언어서버·Isaac·Orca와
  이미 다른 scope(`systemd-run --user --scope`)에 있는 작업은 옮기지 않는다. 40G를 넘게 쓸 작업은
  직접 scope를 만들어 실행한다. `MemoryHigh`는 기본 해제다. swap이 없을 때 Dell 실측에서 작업을 죽이지도
  끝내지도 않고 기어가게 만들었다. 2026-10-19 사건(agent 작업 34G로 RAM·swap 소진)의 예방 조치다.

```sh
python3 -m unittest tests.test_scratch_guard tests.test_fleet_memory -v
install -m 755 scripts/fleet_memory.py ~/.local/bin/omc-fleet-memory
cp deploy/omc-fleet-memory.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload && systemctl --user enable --now omc-fleet-memory.timer
omc-fleet-memory show --state ~/.local/state/omc/fleet-memory.json

scp deploy/omc-scratch-guard delltower:.local/bin/
scp deploy/omc-scratch-guard.{service,timer} delltower:.config/systemd/user/
ssh delltower 'systemctl --user daemon-reload && systemctl --user enable --now omc-scratch-guard.timer'

python3 -m unittest tests.test_job_memory_cap -v
ssh delltower 'DRY_RUN=1 ONCE=1 python3 -' < deploy/omc-job-memory-cap   # 옮길 대상만 출력
scp deploy/omc-job-memory-cap delltower:.local/bin/
scp deploy/omc-job-memory-cap.service delltower:.config/systemd/user/
ssh delltower 'systemctl --user daemon-reload && systemctl --user enable --now omc-job-memory-cap.service'
```


## 2026-11-10 전체 회수 가능 범위 재확인

기존 무중단 조건을 유지해 `scripts/storage_rebalance.py --collect`로 새 계획을 계산했다.
관측 pool은 91.87%, 80% 미만까지 필요한 회수량은 약 46.30GB다.
VM200 containerd는 약 29.03GB이며 이것을 전부 회수한다고 가정해도 약 84.43%다.
추가 약 17.28GB가 필요하다. 이 값은 단순 용량 추정이며 공유 thin block·동시 쓰기·실제
회수량은 미측정이다. 새 private 입력과 결과는 `.local/storage-rebalance/plan-current.json`이다.

현재 source에는 canonical Neo4j를 포함한 실행 서비스 15개가 있다. 기존 owner 계획은
계속 `HOLD_SERVICE_CONTINUITY / NOT_EXECUTABLE`이다. 서비스 정지 없는 복제·전환이
검증되거나 독립 SSD capacity를 확보하기 전에는 이 디렉터리를 자동 이동하지 않는다.
NFS 제공 VM200의 부팅 디스크를 자기 NFS로 이동하면 부팅 의존성이 순환하므로 대상에서 제외한다.

따라서 전체 해결의 완료 조건은 새 작업의 적격 노드 배정·실제 backing volume admission,
완료 scratch 회수, 기존 활성 데이터의 검증된 이전 또는 hot tier 용량 확보다.
이번 [CI 실행 경로 보완](PROGRAM_LAUNCH.md#ci-저장소-보존과-실제-배정-조건--2026-11-10-후속)을
SSD 전체 압력 해제로 표현하지 않는다. `memory.high` 조정이나 HTTP load balancing은
기존 디스크의 bytes를 이전하지 않으며, 등록된 cold 자료가 모두 bulk에 있으면 자동 mover는
다른 서비스의 원천 자료를 새 cold 후보로 간주하지 않는다.

Docker의 [공식 저장소 설명](https://docs.docker.com/engine/daemon/#daemon-data-directory)에 따라
containerd image store와 Docker data-root를 별도로 다룬다. Kubernetes도
[노드 압력에서 회수와 workload eviction](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/)을
구분한다. 현재 소유 경로에 필요한 기능을 연결하는 것이며 새 Kubernetes 설치 자체를 해결로 제시하지 않는다.


## 2026-11-11 HOH 이력 보관과 실제 SSD 회수

HOH 상태 저장소의 과거 불변 객체가 현재 데이터와 수십 개 롤백 프로필에 hardlink로
남아 있었다. CPU/RAM 배정만으로는 이 bytes가 이동하지 않는다. HOH owner의
[상태 보관·복원 명령](https://github.com/gj3447/HOH/blob/bdec4472c98edd29c7259100de6884575d8b82ea/backend/docs/STATE_OBJECT_ARCHIVE.md)을 추가하여
현재·롤백 head의 참조, 최근 512개와 복원 pin을 보존한 뒤 미참조 이력만 보관한다.
20TB 주 사본의 모든 멤버를 실제 복원·해시 검증하고 별도 4TB 사본도 전체 대조한
후에만 SSD 사본을 회수했다. 두 볼륨은 같은 NAS 호스트에 있어 외부 재해 백업은 아니다.

- HOH 보관 완료 15묶음의 기록상 할당 회수량은 **35,326,922,752 bytes**다.
  실제 복원 검사로 local 결과가 갱신된 첫 canary는 이 합계에서 제외한다.
  주 사본과 4TB 사본 각각에서 실제 CID를 원래 경로·hardlink 관계로 복원했다.
- 사용하지 않는 같은 Node 실행 파일 12개를 내용·소유권·mode·mtime 대조 뒤
  hardlink로 공유해 **1,519,222,784 bytes**의 중복 할당을 회수했다.
  현재 실행 중이거나 service가 참조하는 inode는 교체하지 않았다.
- 기존 ORCA owner 도구로 미사용 Claude 배포판 2개를 검증·이전했다
  (**582,774,784 bytes**). 현재 실행판과 최신 두 판은 보존했다.
- 미사용 Docker 이미지의 archive·OCI member 검증 뒤 VM100 25개, VM200 1개를
  회수했다. alias 복원 조건을 충족하지 못한 2개는 남겼다. Docker daemon으로
  전체 restore를 한 시험은 아니며, 실행 container·volume은 변경하지 않았다.
- Neo4j 두 container의 현재 Browser 사본과 설치 ZIP을 보존하고, ZIP과 bytes가
  같은 과거 사본 50개에서 **8,240,963,584 bytes**를 회수했다. DB 데이터·로그는
  건드리지 않았으며 container 신원과 Browser HTTP 응답을 전후 대조했다.

루트 filesystem TRIM 뒤 공유 Proxmox pool은 **93.72% → 82.82%**였다.
390,070,272,000-byte pool의 전후 순감소는 약 **42.52GB**다. 동시 writer가 있으므로
위 파일별 할당값·TRIM 보고량을 더해서 pool 감소량으로 표현하지 않는다.
후속 재관측은 82.84%였다. **80% 미만 완료 목표는 아직 미달성**이며
82.84% 기준 약 11.08GB가 더 필요하다. 운영 배포는 다른 세션에서도 진행됐으며,
본 작업이 완료한 개별 회차 안에서는 HOH service 신원이 유지됐다.

`omc-hoh-storage.timer`는 시간당 fresh pool UUID/TTL과 native VM 조건을 확인한다.
85%에서 시작, 80% 미만에서 해제하며 현재 회복 중 상태를 유지한다. 한 회차는
2GiB 입력·256MiB RAM·swap 0·1 CPU·1시간 한도다. 로컬 조정기는 128MiB·CPU 25%다.
head·archive·배포 판본이 바뀌거나 실행 여부가 불확실하면 자동 재시도하지 않는다.
후보가 없으면 `NO_ELIGIBLE_DATA`로 표시하고 다른 디렉터리를 임의 삭제하지 않는다.
사설 정책의 SHA pin과 실제 설치본·소스 일치를 확인했고, 참조·변조·복원·배포
잠금·중복 제거 11개와 관측/상태 전이 3개 검사가 통과했다.

작업 ID와 세부 결과는 HOH `.usl/local/object-archive/runs/`, primary/backup manifest와
OMC `.local/storage-rebalance/`에 보존한다. 기존 ORCA 실행 receipt는
`fe2ad2af249c4236a28f3e8c07ec7052`(배포판), `fb94567e69d042dba2648e6d8aff2f18`(이미지),
`e6c88251957b46acad7ce3ef8e600690`(Browser)다. source/credential 내용은 기록에 공개하지 않는다.

잔여 active containerd 전체 이전은 기존 `HOLD_SERVICE_CONTINUITY`를 유지한다.
Docker 공식 문서도 [containerd와 Docker data-root의 별도 저장 경로](https://docs.docker.com/engine/storage/containerd/)를
명시한다. containerd 설정 변경과 실행 데이터의 무중단 전환은 별도 검증이 필요하다.
스냅샷을 가진 VM100의 native disk move는 원본 삭제를 거절하며, VM200 부팅 디스크를
자기 NFS로 옮기는 구성은 순환 의존성이 생긴다. 이 제한이나 목표 사용률을 낮춰서
전체 해결로 표시하지 않는다.

### 같은 날 후속: 재개·복원 경계 보완과 Dell의 별도 압박

보관 작업 재개 전 두 번째 사본의 실제 archive bytes와 복구 manifest를 다시 읽도록
보완했다. 부분 복원은 이미 복원한 inode를 재사용하며 변경된 메타데이터를 덮어쓰지 않는다.
집중 검사 18개를 통과한 판본의 자동 회차 `5ed7f53ba5ed40da9978bbfc8624b2e4`가
객체 34개·경로 102개·284,766,208 allocated bytes를 추가 회수했다. 독립 사본에도
COMPLETE manifest가 있으며, 회차 중 서비스 신원이 유지됐다. 이 판본의 소스 commit은
HOH `33eef819fd32dc8195c44bd9a0a89b974a0e3f44`다. 전체 통합 검사는 별도 managed job으로 수행한다.

Dell의 fresh fleet 관측은 root 97.3%, SSD2T 99.5%, sim 97.1%, data 98.4%다.
Proxmox 회수가 이 물리 장비의 공간을 늘린 것은 아니다. 회사 owner의 메모리 조정기는
살아 있으나, 설치된 `omc-scratch-guard`는 과거 자동 삭제 구현이 아닌 **읽기 전용 후보
검토 도구**로 교체돼 있고 timer는 disabled다. 위 10월의 설치·자동 삭제 명령을 현재
정책으로 재사용하지 않는다. source-bearing payload를 기존 signed worker로 보내거나
GPU 진단 권한을 디스크 이동 권한으로 해석하지 않는다. 소유 데이터·활성 환경의
보존 조건과 실제 대상 볼륨을 확인한 별도 저장소 조치가 필요하다.

Dell의 현행 읽기 전용 scratch 검토를 별도 512MiB/CPU 50%/180초 작업으로 실행했으나
전체 순회가 시간 한도에 도달했다. 삭제·이전은 없으며 후보 목록을 완전한 것으로
채택하지 않았다. daemon의 메모리 상태 `ok`와 약 40GiB 가용 RAM은 디스크 여유나
I/O 건강을 뜻하지 않는다. 같은 관측의 I/O PSI some/full은 약 25.76/14.83이었다.

전체 재귀 검토 대신 깊이 1로 한정한 메타데이터 관측은 완료했다. Dell scratch에는
최상위 65,402개 항목(디렉터리 62,001개·일반 파일 2,935개)이 있다. 일반 파일의
할당 합계는 약 512.5MB이며 큰 점유 원인을 파일 이름이나 개수만으로 단정하지 않는다.
실행 중 환경·socket·FIFO를 포함하므로 과거 삭제 timer를 되살리는 방식은 적용하지 않는다.

HOH `6608c8e`의 관리 검사에서는 POSIX tmpfs fixture 18개, 루트 223개(4개 제외),
타입 검사·export pin이 통과했다. DGX 분산 실행에서도 Interface 및 Linux 경계가 통과했고
백엔드 타입·Engine 동일성·빌드·smoke가 통과했다. 백엔드 단위는 906 통과·26 제외·
기존 실패 6개로 전체 성공은 아니다. 해당 실패는 HOH `DEV_STACK.md`가 원인 commit과
원래 변경 세션을 명시한 Maple 4개, utilities/http 2개와 같으며 기대값을 임의 수정하지 않았다.

최신 main 기반 `584b6a0`에서는 Interface 228 통과·4 제외, CI 경계 32+8 통과,
타입·Engine 동일성·빌드·smoke 통과를 확인했다. 백엔드 단위는 918 통과·26 제외·
동일한 기존 실패 6개다. 후속 `bdec447`은 status에 실제 독립 사본 SHA와 검증 시각을
표시하며, 4TB manifest의 실조회로 archive SHA 일치를 확인했다. 운영 설치본의 파일
pin과 native readiness, HOH health도 대조했다. source는 [HOH PR #2](https://github.com/gj3447/HOH/pull/2)에
보존했다. 공유 canonical의 다른 세션 변경 6개와 upstream 통합이 겹쳐 main을 덮어쓰지
않았으며, 내가 만든 과거 untracked 6개만 해시 대조 후 private 원본 보관 위치로 옮겼다.
운영 timer는 이 체크아웃이 아닌 immutable 설치본으로 실행한다.

Dell의 한정된 용량 순회에서 완료된 하위 항목 중 `claude-1001`은 약 153.03GB,
현재 HOH Live2D 작업 경로는 약 23.48GB였다. 전체 순회는 timeout/동시 파일 변경으로
완료하지 못했으므로 전체 합계나 안전 회수량으로 쓰지 않는다. Live2D owner 소스에는
별도 작업 RAM/swap·저장 한도와 reserve가 이미 있으며, 이 실행 중 자료를 정리하지 않았다.

마지막 pool 재관측은 83.31%, 80%까지 약 12.91GB다. 동시 쓰기가 계속되는 공유 풀의 순간값이다.

## 2026-11-29 개인망 자동 보관 주기

11월 28일 12:14 UTC의 첫 회차부터 29일 05:50 UTC까지 HOH 보관기는 서로 다른 16개 작업을 완료했다. 영수증의 원본 할당량 합계는 34,292,092,928 bytes였다. 회차 사이에 한 번 HOH 서비스를 기다렸고 다음 회차에서 재개했다. 29일 06:40 UTC의 공유 SSD 풀은 92.47%였다. 같은 시각 20TB 주 저장소와 4TB 복구 저장소에는 각각 약 14.0 TiB와 1.18 TiB가 남아 있었다. 보관기는 등록된 각 볼륨의 신원과 여유, 보관 경로의 한도를 따로 검사한다.

HOH 타이머는 회차 종료 15분 뒤 최대 3분의 지연을 두고 판단한다. 회수 중인 풀에 적격 이력이 있으면 최대 2 GiB를 처리한다. 80% 미만에서는 로컬 관측으로 끝내고, 후보 부족·메모리 부족·소유 서비스 대기 상태는 한 시간 후에 다시 조사한다.

일반 자료 타이머는 ORCA_SETTING의 `storage-tier adaptive preflight`로 실제 바인딩과 미완료 이전을 먼저 확인한다. 70개가 모두 bulk에 있고 미완료 이전이 0건이었던 회차는 `SKIPPED_ALL_REGISTERED_BULK`로 기록됐다. 이 경로는 32 GiB 디스크 및 2 GiB RAM 예약을 생략한다. 로컬 자료나 복구할 트랜잭션이 있으면 기존 `proxmox-scratch`가 입장부터 다시 검사한다.
07:13:59 UTC 실제 타이머 회차에서도 70개·미완료 0건을 확인했고, 일반 리밸런서의 예약 대기자는 0명이었다.

06:48 UTC 타이머가 시작한 HOH 보관 중 운영 서비스가 자체 512 MiB cgroup 한도에서 OOM으로 재시작했다. 실행 PID가 바뀌었으며 재시작 전후 배포 커밋은 같았다. 기존 검사에서 원본을 보존하고 멈춘 작업의 ID는 `4c19c22cf06549909f387580d287524d`다. 20TB manifest의 `RESTORE_VERIFIED`, 복구 사본 미완료, 원본 회수 0건을 확인한 뒤 이 ID에 한해 복구 대기를 설정했다.

HOH 소유 판본 `c8a194a`의 타이머가 07:09 UTC에 같은 ID를 재개했다. 원본 회수 직전 서비스 신원이 바뀐 경우, 아직 회수 전인 검증된 단계에서 한 번에 한해 4TB 사본을 확보하고 현재 서비스·보호 객체·파일 신원·해시를 다시 검사한다. 회수 도중 중단이나 사본 불일치는 운영자 점검 대상으로 남긴다. 07:11 UTC 양쪽 manifest의 `COMPLETE`와 동일한 SHA-256을 확인했다. 객체 139개, 원본 파일 할당량 2,146,246,656 bytes가 회수됐고 외부 HOH는 HTTP 200을 반환했다. 공유 풀 실측은 07:09 UTC 92.79%, 종료 직후 91.92%였다. 이 구간에는 다른 writer의 사용량 변화도 포함된다.

새 작업의 `omc launch plan`은 등록된 로컬 scratch 실행기 판본에 결속된 읽기 전용 저장소 검사를 지원한다. 기본 및 이름 있는 bulk 프로필에서 실제 예비량·요청량을 대조하고 기존 배정기가 허용된 다른 후보도 평가한다. `hswm-native` 1 GiB 요청은 저장소 검사에 통과했고, 1 TiB 시험 요청은 예산 초과로 예약 전에 거절됐다. 입장 검사와 타이머 상태는 `storage-guard jobs`, `storage-tier adaptive status`, `systemctl --user list-timers`로 각각 조회한다.

## 물리 풀의 동적 시작·해제 기준

개인망에서 활성화한 정책 파일은 `~/.config/omc/pool-thresholds/policy.json`이다. 운영자는 `min_stop_percent`와 `max_stop_percent`로 해제점의 범위를, `baseline_start_percent`와 `baseline_stop_percent`로 기본값과 두 기준 사이의 간격을 바꿀 수 있다. `enabled: false`는 다음 조회부터 이 기본값을 적용한다. 실제 디스크 이동과 긴급 차단은 각 저장소 관리기가 판단한다.

`omc-pool-thresholds.timer`는 약 2분마다 동일 UUID의 thin pool 사용량과 완료된 HOH 회차를 읽는다. SSD 쓰기 수요는 풀의 **관측 순증가 속도**에서, 회수 능력은 원본 할당량과 검증·대기를 포함한 회차 시간에서 추정한다. 20TB 주 사본과 4TB 복구 사본은 각각 장치 UUID, 실제 여유, 보관 경로의 한도를 확인한다. 계획에는 두 사본 중 작은 가용량과 이동 가능한 이력의 규모가 들어간다.

판정기는 관측된 증가 속도에서 예측 기간과 보관 한 구간을 회복하는 동안 필요한 바이트를 계산하고, 그 여유를 확보할 수 있는 가장 높은 사용률을 선택한다. 회수 능력이 부족하면 보수적인 하한과 그 사유를 반환한다. 완화 방향은 정책에 정한 시간당 변화량으로 제한한다. 해제 기준은 목표이며 실제 회수 예상치는 후보와 두 저장소에 들어가는 양으로 제한된다. 결정 만료, 정책 변경, 소스 관측 실패 또는 표본 부족은 기본값으로 복귀하는 이유로 남는다.

현재 판정과 근거는 아래 명령으로 확인한다.

```sh
policy="$HOME/.config/omc/pool-thresholds/policy.json"
uuid=$(jq -r '.pool_uuid' "$policy")
omc-pool-thresholds resolve --policy "$policy" --pool-uuid "$uuid"
```

AI 에이전트가 현재 관측에서 더 큰 여유가 필요하다고 판단하면 `advise`에 같은 policy와 UUID, `--decision-id`, `--stop-percent`, `--actor`, `--rationale`를 전달한다. 제안은 해당 결정의 수명과 안전 범위 안에서만 유효하다. 다음 관측 결정에서 이전 제안은 만료된다. 기본 자동 계산은 외부 모델 호출 없이 실행한다.

11월 29일 08:12 UTC 자동 회차에서 HOH 보관기, 일반 배치 계획, data-01 이전 검토가 동일한 결정 `18279b69a05890ab94920ff02117bb70cb83615f65115eab989548203bd3e731`을 읽었다. 당시 해제 범위는 75–85%, 기본 시작/해제는 85/80%였다. 관측된 순증가와 이동 가능한 이력을 반영한 결정은 시작 80%, 해제 75%였으며, HOH 회차 `4d14fe44572a4ff2965dcae7068efe8f`에서 이 기준으로 보관을 시작했다.

### 2026-11-29 동적 기준 적대 검증

400 GiB 시험 풀에서 39개 구간의 사용량을 일정하게 유지한 다음 마지막 2분에 4 GiB를 추가했다. 기존 90분위 통계는 증가를 0으로 계산했다. 수정한 판정기는 최근 관측 증가와 과거 분위값 중 큰 값을 사용한다. 회수 때문에 점유량이 감소한 구간은 쓰기 수요를 알 수 없는 표본으로 처리한다. 관측 속도는 계속 순증가량이며 동시에 일어난 총쓰기량은 미측정이다. 검증 경로가 가득 찼거나 최신 후보가 소진되면 그 사유와 보수적인 범위를 기록한다.

새 결정의 수명은 SSD 표본, 주 사본·복구 사본 용량 관측, 보관기 상태와 회수 근거의 남은 유효시간에 묶인다. 충돌하는 같은 시각의 측정, 물리 여유보다 큰 사용 가능량과 다른 풀의 예산은 기본값으로 복귀한다. 손상된 계산 이력은 실제 소스에서 다시 모은다. 실제 이동을 새로 시작할 때는 HOH와 일반 리밸런서가 마지막으로 기준을 재확인한다. 이미 시작된 작업은 해당 관리기의 복구 절차를 따른다.

AI 제안 수정에는 현재 적용 중인 결정 ID가 필요하다. 동시에 이전 ID를 제출한 두 에이전트 중 한 제안만 수용하고, 완화 방향에는 시간당 변화 상한을 적용한다. 정책 비활성화와 필수 관측의 만료는 명시된 기본값으로 돌아가는 별도 전이다. 고정 시드의 200가지 조합과 급증·회수·고갈, 시각 충돌, 조언 경합 회귀는 `python3 -B -m unittest discover -s tests -p 'test_pool*.py'`로 재현한다.

수정판 배포 뒤 08:56 UTC 자동 회차에서 세 소비 경로가 결정 `449d275cdd6b1c4492ab0deeeef7c6a1954aff8690a309f15bd03ea02169ed79`(시작 80%, 해제 75%)을 읽었다. 회차 `a48726b09b774e21a57ff5280693dc23`는 객체 139개를 처리해 09:01 UTC에 완료됐다. 20TB 사본의 전체 복원과 4TB 사본의 해시 검증이 기록됐고, 원본 파일 할당량 2,141,876,224 bytes를 회수했다. 종료 후 호스트 풀은 89.54%, HOH는 HTTP 200이었다.

### 2026-11-29 롤백 후 남은 쓰기 잠금

오전 회차가 계속 완료된 뒤 11:25 UTC의 읽기 전용 인벤토리가 `Rollback profile has a writer`로 멈췄다. 이때 보관 작업 ID는 아직 없었다. HOH 배포 영수증은 후보 서비스 정지 후 이전 데이터 디렉터리를 `post-cutover-1795951211442956291`로 옮긴 사실을 기록하고 있었다. Node의 배타적 파일 생성은 0바이트 파일에도 경로 존재 여부를 적용하며, Linux에서는 디렉터리 이름을 바꿔도 열린 파일 참조가 유지될 수 있다. 잠금의 나이와 크기만으로는 소유자가 종료됐다고 판단할 수 없다. [Node 파일 플래그](https://nodejs.org/api/fs.html#file-system-flags), [Linux rename](https://man7.org/linux/man-pages/man2/rename.2.html)

운영 복구 시 archive·release 잠금 안에서 롤백 영수증의 정확한 경로와 inode를 대조하고 프로세스 참조·마운트·Docker 바인딩을 조사했다. 사용자가 없는 보존본의 marker 한 개를 같은 파일시스템의 비공개 정비 디렉터리로 이동해 inode를 보존했다. 재확인에서 보존본 head SHA, 운영 marker inode, 서비스 PID가 모두 일치했다. 새 watcher는 **작업 ID 발행 전 인벤토리**에서 그 정확한 충돌을 관측하면 1시간 단위로 재검사한다. 이 규칙은 원본 회수 도중 오류나 불명확한 작업 결과에 적용되지 않는다.

앞선 동적 기준 검증에 사용한 방법은 게이지의 인접 관측 차이, 관측의 남은 유효시간, 현재 판본과 결속한 조건부 변경이다. RFC의 신선도와 조건부 쓰기는 로컬 설계에 적용한 비교 원칙이다. [Prometheus 게이지 변화량](https://prometheus.io/docs/prometheus/latest/querying/functions/#idelta), [RFC 9111 §4.2](https://www.rfc-editor.org/rfc/rfc9111.html#section-4.2), [RFC 9110 §13.1.1](https://www.rfc-editor.org/rfc/rfc9110.html#section-13.1.1)

복구 후 회차 `04be8119f2e04f30b05f3faebb43571b`는 16:33 UTC에 `COMPLETE`를 반환했다. 객체 102개와 경로 675개에서 원본 파일 할당량 2,146,840,576 bytes를 회수했다. 20TB·4TB 양쪽 manifest가 같은 SHA-256 `dd49da3f436dae619e2fef30ac549fa10f4915df6ff93f56273e22ed8a88d2a3`와 복원 검증 결과를 가리켰다. 종료 후 HOH는 HTTP 200, 공유 풀은 88.32%였다.

HOH 로컬 main의 롤백 생성 코드(`8389545`)는 marker가 존재할 때 저장 디렉터리를 rename하기 전에 후보의 유닛·설정 결속, 정지 상태와 파일 점유를 검사한다. 이 변경은 다음 배포 묶음을 위한 소스에 통합했다. 이미 배포된 서비스 묶음은 기존 고정판이고 보관 watcher 수정은 별도로 운영에 적용했다. 최신 원격 기준과 결속한 동일 변경에서 native 검사 15개, 내보내기 핀 123개, 관리 실행 `7a3b44488198422ebc74d308219ac6ee`의 루트 테스트(336 통과·6 제외)와 타입 검사가 통과했다.
