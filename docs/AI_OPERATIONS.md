# AI용 운영 CLI

## 내부망 작업 후보 조회

장비·실행 경로를 선택할 때 `omc nodes status`를 먼저 읽는다. 현재 CPU/RAM/GPU,
원천 owner, freshness, 등록 작업과 차단 이유는 `omc nodes refresh --apply`로 갱신한다.
기존 fleet timer도 5분마다 같은 조회를 수행한다. 실행은 `omc launch plan/run` 또는
노드가 가리키는 기존 native broker 계약을 사용한다. 개인 Windows의 bounded Job
Object와 테스트 bundle, 자동 선택·재조회·복구는 [프로그램 실행 안내](PROGRAM_LAUNCH.md#내부망-발견과-개인-windows-실행--2026-11-09)를 따른다.
`ops inspect`에도 `fleet_nodes` 요약이 들어가므로 기존 관측 에이전트가 같은 상태를 읽는다.
관측 등록이 원격 실행 허용이나 GPU workload 설치를 뜻하지 않는다.

<a id="eval-locator"></a>
## dev-01에서 평가 VM의 SSH 주소 복구

`inspect-eval-01` 연결이 시간 초과되면 아래 첫 명령으로 Proxmox VM309의 주 NIC 주소와 기존 별칭을 확인한다. 현재 NIC 주소에서 기존 SSH 신뢰 키, 등록된 Python과 실행기 파일의 해시, 소유자 상태를 대조한다.

```sh
python3 -B deploy/refresh_eval_address.py
python3 -B deploy/refresh_eval_address.py --apply
omc development bhgman d05 --probe
```

`CURRENT`이면 기존 별칭이 정상이다. `VERIFIED_ADDRESS_CHANGE`이면 기존 주소의 연결에 실패했고 현재 NIC 주소에서 같은 소유자를 확인했다. 이때 `--apply`는 기존 설정을 로컬에 백업하고 해당 별칭의 `HostName` 한 줄을 바꾼다. 변경된 별칭의 검증에 실패하면 다른 수정이 끼어들지 않은 경우 원래 바이트를 복구한다. 마지막 명령은 실제 작업의 입장 조건을 두 호스트별로 보여준다.

## Proxmox 저장소 장애와 입운구 복구 — 2026-11-26

01:17 UTC의 `pve/data`는 데이터 사용률 **100.00%**, 메타데이터 **3.87%**였다.
`dmsetup status`는 `out_of_data_space`와 `error_if_no_space`를 보고했다.
`dmeventd`는 앞서 여러 번 자동 확장을 시도했지만 23,314 extents(약 91 GiB)를
요청할 때 VG에 남은 것은 138 extents(552 MiB)였다. VM100(HOH)과 VM200(NFS·데이터 서비스)은 QMP `io-error` 상태가 됐고,
CT307에서도 ext4 쓰기 오류가 발생했다. VM309의 시스템 디스크는 VM200이 제공하는 NFS에 있어 이 장애의 영향을 함께 받았다.
Thin volume의 논리 할당 합은 512.02 GiB, 사건 당시 공용 pool의 실제 용량은 364.28 GiB였다.
[LVM thin pool 확장과 자동 확장 조건](https://man7.org/linux/man-pages/man7/lvmthin.7.html).

- `lvextend --test` 후 VG의 미할당 공간에서 `pve/data`에 384 MiB를 추가했다.
  원래 볼륨과 파일을 유지했고, device mapper 상태가 `rw`로 돌아온 것을 확인했다. VG 미할당 공간은 168 MiB다.
- dev-01의 정확한 ext4 루트와 VM100의 루트만 TRIM했다. dev-01의 npm 레지스트리 다운로드 캐시를 비운 뒤
  해당 루트를 다시 TRIM했다. 설치한 패키지, npm 실행 패키지(`_npx`), 세션, 스냅샷, 사용자 파일은 보존했다.
  01:28 UTC 소유 관측의 pool 데이터 사용률은 **99.23%**, dev-01 루트 가용량은 **8.30 GiB**였다.
  TRIM이 보고한 논리 바이트는 실제 pool 회수량에 합산하지 않는다.
- 물리 여유를 확인한 뒤 VM200과 VM100을 차례로 `qm resume`했다. 두 VM 및 VM309의 QMP 상태가 `running`이었다.
  VM200의 NFS·Docker `active`, dev-01의 NFSv4 응답과 기존 mount 접근,
  등록된 HOH 연결의 HTTP 200, CodeKG 연결의 `READY`를 확인했다.
- 평가 VM의 기존 SSH 호스트 키와 등록 `cluster-job` 실행기 신원을 함께 확인한 뒤, dev-01의 `inspect-eval-01` SSH 별칭만
  guest agent가 보고한 주소로 바로잡았다. 롤백 사본은 SSH 설정 디렉터리의 `config.before-inspect-eval-20261126`이다.
  다른 별칭과 호스트 키 검증은 유지했다. HOH 3 GiB 입장 조회에서 평가 VM은 SSH 대신 `MEMORY_RESERVE`를 반환했다.
  현재 가용 약 6.73 GiB에서 작업 3 GiB와 기존 예비량 4 GiB를 충족하는 경로는 WSL 하나였다.

01:28 UTC에 dev-01은 루트 8 GiB 조건을 충족했지만, `proxmox-scratch`는 thin pool 98% 긴급 기준 때문에 입장을 거절했다.
VM100의 Docker 조회는 참조 없는 이미지에서 회수할 양이 없고, 회수 가능한 빌드 캐시도 약 269 MB만 보고했다.
대신 dev-01의 이미 고정된 Mathlib 의존성 빌드 출력 약 6.5 GiB를 설치된 Lake의 `clean`으로 정리했다.
원본 Mathlib 커밋과 의존성 manifest SHA-256이 유지되는 것을 확인했다. 이 빌드 출력은 후속 Lean 검사에서 다시 생성하거나
캐시를 내려받을 수 있다. 조사 단계에서 Lean shim이 도구를 받기 시작한 건은 중단했고, 이번에 생긴 로컬 임시 다운로드 파일만 제거했다.
이후 CT307 루트를 TRIM한 01:36 UTC의 thin pool은 **97.75%**, dev-01 루트 가용량은 **14.79 GiB**였다.
[Lake의 빌드 출력 정리 계약](https://lean-lang.org/doc/reference/latest/Build-Tools-and-Distribution/Lake/).

01:37 UTC에 기존 관리 실행기로 1 MiB·128 MiB 한도의 빈 검증 작업을 시도했다. 용량 조건을 통과해 예약 단계까지
진행했으나, OMC의 NFS 보관 디렉터리 전체 할당량 집계가 두 번 90초 안에 끝나지 않았다. 최종 영수증은
`exit_code: 125`, `work_dir: null`이었다. VM200에서 같은 시간대 I/O PSI `full avg10`은 약 73%였고,
NFSv4와 기존 서비스 연결은 응답했다. 관리 작업의 수용을 확인하려면 보관량 집계도 완료돼야 한다.
부분 집계나 오래된 표본으로 입장 조건을 충족시키지 않는다.

**공유 물리 용량이 근본적으로 여유로워진 것은 아직 아니다.** 사용 중인 게스트가 한 thin pool을 공유하고,
사용자 세션·체크아웃·빌드 산출물 같은 루트 쓰기 일부는 새 관리 작업의 admission 바깥에 있다.
VG 여유 168 MiB로는 자동 확장 시험이 요구한 양을 공급할 수 없다.
활성 세션과 연구 원천을 보존하고, 기존 격리·입장 한도를 유지한다.

## 공유 SSD 여유와 입운구 관리 작업 복구 — 2026-11-27

05:54 UTC에 `pve/data`가 다시 **99.15%**였다. VM100·200·309는 `running`, NFSv4와 HOH가
응답했다. 세 게스트의 루트 TRIM 후 **98.99%**였다. 남은 공간은 파일시스템과 공유 thin pool에서 각각 확인했다.
dev-01의 지난 Lean 설치 임시 다운로드 5개와 재생 가능한 Mathlib `.ltar`만 정리했다. Lean/Mathlib 원본·manifest·설치 도구는 유지했다.
파일의 할당량 합은 4,377,350,144 bytes였다. CT307 루트의 두 번째 TRIM 뒤 06:00 UTC 소유 관측에서
thin pool **97.91%**와 dev-01 루트 가용 **18.80 GiB**를 확인했다.

NAS 측에 이미 설치된 계수기로 입운구 프로젝트 보관 경로의 배정 블록을 새로 전수 집계했다.
할당량은 **163.256 GiB**, 측정은 **6.808초**였다. VM200의 I/O PSI `full avg10`은 약 5.6%로,
전날 시간 초과 당시 약 73%와 달랐다. 06:01 UTC의 관리 작업 `4a532f9718514b869d3b6867bd0cbb89`는
1 MiB 디스크·128 MiB RAM의 원래 입장 기준으로 실행돼 **exit 0**이었다. 시작·실행 중·종료 계수는 모두 완결됐고
각각 2.38초·2.33초·2.17초였다. 종료 뒤 해당 예약과 미확정 lease가 없었다. 보관량 원장·98% 긴급 기준·실행기 설정은 유지했다.
이는 이 시점의 집계와 실행 경로를 확인한 결과다. 이후 I/O 경합 중 같은 지연을 보장할 자료는 아직 없다.
입운구 보관 경로에 한정한 7일 이상 임시 작업 폴더 삭제 계획은 후보 0건이었다. 적용 삭제는 실행하지 않았다.

Git 전체 무결성 검사에서 전날에 쓰인 객체 6개와 `deploy/install_cluster_runner.py`의 0으로 채워진 작업 사본을 찾았다.
당시 변경분과 보존된 이전 트리로 각 객체를 재구성해 원래 객체 해시가 모두 같을 때만 교체했다.
손상된 바이트는 비공개 로컬 복구 디렉터리에 보존했다. 브랜치나 커밋을 재작성하지 않았고,
복구 뒤 `git fsck`, 실행기·경로 회귀 검사 12건, 설치기의 WSL 대기 보호 조회가 통과했다.
입운구 로컬 Git에 `core.fsync=committed,reference`를 지정해 새 객체와 참조의 동기화 범위를 강화했다.
기존에 명시된 설정은 없었으며 되돌릴 때는 입운구 저장소에서 `git config --local --unset core.fsync`를 실행한다.
[Git 2.47.3 동기화 설정](https://raw.githubusercontent.com/git/git/v2.47.3/Documentation/config/core.txt).

두 물리 경로의 HOH 입장 재조회는 여전히 평가 VM `MEMORY_RESERVE`, WSL 적격을 반환했다.

기존 ORCA_SETTING 관리 작업 `eafedaf8fc0641639fefe3841a4c4d4c`로 비활성 Claude 구판 7개를
HDD로 이전했다. 원래 경로는 각 검증 사본을 가리키며, 판본 응답·백업의 전체 복원·원본 대조가 완료된 뒤 SSD 사본을 회수했다.
7개의 로컬 논리 할당량은 2,481,205,248 bytes였다. 기존 작업의 종료 코드는 0이고, 원래 경로와 사본 7개를 다시 확인했다.
06:10 UTC 이후 CT307 루트 TRIM 전후의 물리 pool은 **97.93% → 97.30%**, dev-01 루트 가용은 약 **21.11 GiB**였다.
VM100·200·309 `running`, HOH HTTP 200, NFSv4 응답, 관리 슬롯 4개 반환과 미확정 lease 0건을 재확인했다.

VG 미할당 공간은 여전히 168 MiB다. 98% 차단까지 남은 물리 여유는 최종 관측 기준 약 **2.55 GiB**다.
따라서 재발 여유는 관리 작업이 다시 입장한 이번 상태와 별도로 물리 SSD 여유로 계속 판정한다.

## DW 실행 분산과 Proxmox 저장소 배정 — 2026-11-28

10:35 UTC에 CT307 루트만 `pct fstrim 307 --ignore-mountpoints 1`로 회수했다.
`dmsetup status pve-data-tpool`의 사용량은 64 KiB 청크 10,300개, 약 **644 MiB** 감소했다.
thin pool은 **97.90% → 97.73%**, 10:39 UTC 후속 관측은 **97.75%**였다. 98%까지 약 0.91 GiB,
80% 미만까지 약 64.7 GiB가 남았다. 등록된 보관 자료 70개는 모두 이미 bulk에 있었다.
`hswm-native`의 관리 작업 `8634f16c8e654c8593a6491580766d7e`는 128 MiB RAM과 1 MiB 디스크 한도에서
종료 코드 0을 반환했고 예약이 반납됐다. 모델 호출은 0회다.

각 게스트의 루트에서 4 KiB 쓰기·`fdatasync` 32회와 내용 재독해를 실행했다.
VM100 NVMe 경로의 중앙값/p95는 **0.812/1.823 ms**, VM309의 20TB NFS 경로는 **133.378/650.505 ms**였다.
두 경로 모두 내용 재독해는 통과했다. 이 표본은 저장 경로의 쓰기 지연 관측이다.
VM100의 온라인 이전은 보류했다. 현재 20TB는 VM200을 통해 제공되며, VM200 부팅 디스크도 공유 풀에 있다.
`omc-fast`는 호스트 루트와 같은 NVMe에 있고 여유 약 42.6 GiB로 VM100이나 VM200의 현재 할당량을 수용하기 어렵다.
별도 SSD가 연결되면 VM100과 VM200 부팅 볼륨의 배치를 각각 검토하고, HOH 응답·NFS 재기동·복구 검증 후
SSD 원본 회수와 실제 pool 사용률을 확인한다. 최신 상태에서 VM200의 containerd 이전은 `HOLD_SERVICE_CONTINUITY`였다.

별도 물리 장비 `mac-operator`의 입운구 회귀 `omc-core-975d041552e47749`는 원 커밋의 macOS fixture 경로와
저장소 실행기 판본 차이로 203개 중 8개가 실패했다. 같은 OMC 커밋 `59e2807`에 기존 작업 트리의
두 fixture와 설치된 저장소 실행기 모듈을 고정한 재검증에서 로컬 집중 검사 20개, Mac 작업
`omc-core-d1c2f4e55266e525`의 전체 203개가 통과했다. 두 실행 영수증은 기존 `.local/ops/infra-20261128-mac*`에 있다.
HSWM 실제 모델 프로그램의 현재 실행 프로필은 `dev-01`이며, 다른 노드의 HSWM 소스·입력 연결은 별도 계약으로 진행한다.

### 같은 날 후속 — HOH 객체 보관의 RAM 선행 조건

11:32 UTC에 pool이 98.78%로 다시 올랐고, 증가분은 주로 VM100의 부팅 볼륨에 있었다.
dev-01의 비활성 9월 체크아웃 두 곳에서 재설치 가능한 `node_modules`만 정리했다. Git 판본과
`package.json`·`pnpm-lock.yaml` 해시를 전후 대조했다. 경로별 합계 4.75 GiB와 달리 루트 파일시스템에서
직후 돌아온 공간은 약 132 MiB였다. `pnpm store prune`의 추가 공간 회수는 관측되지 않았다.
세 게스트의 루트 TRIM과 OMC의 Node 실행 파일 중복 제거 1건 뒤에도 pool은 약 98.7%였다.
중복 제거 영수증 `c7b1719d5d914a6486027f390ee95dc2`는 서비스 신원 보존을 확인했다.

VM100 `/srv/hoh-main/data/objects`는 약 55 GiB다. 설치된 HOH 보관기의 새 읽기 전용 인벤토리가
객체 3,939개 중 보호 604개와 보관 후보 3,335개·47,383,449,600 bytes를 보고했다. 후보 합계는 실제 pool 회수와 다르다.
HOH 서비스는 active지만 시작 검사 시 가용 RAM은 약 450 MiB로 1 GiB 시작 조건을 충족하지 못했다.
기존 보관기는 한 회차 2 GiB 한도로 20TB 사본과 4TB 복구 사본을 검증한 뒤 원본을 회수한다.
호스트 예비 6 GiB를 유지하는 배정안은 CT307 상한 48→46 GiB와 VM100 8→10 GiB이며 VM100 재기동이 필요하다.
`omc launch plan`의 HSWM 요청은 `READY`였지만 `hswm-native` 실제 1 MiB 작업은 `Thin pool is critical`로 시작 전 거절됐다.

<a id="vm100-archive-20261128"></a>
## VM100 RAM 재배정과 HOH 보관 실행 — 2026-11-28

사용자 승인으로 CT307의 표시 상한과 LXC 공통 상한을 48→46 GiB, 공통 `memory.high`를 45→43 GiB로 조정했다.
VM100은 정상 종료 후 12:13 UTC에 10 GiB로 시작했다. 호스트 관리기가 VM 합계 42 GiB와 예비 6 GiB를 포함한 예산을 `ENFORCED`로 확인했다.
변경 전 정책·게스트 구성은 호스트의 `/var/lib/omc-memory-budget/repairs/20261128-hoh-archive-2g/`에 있다.
HOH 운영 유닛은 자동 시작이 꺼져 있어 부팅 후 기존 유닛을 시작했다. 유닛 파일 SHA-256과 실행 중인 Docker 컨테이너 24개의 ID가 전후 일치했다.
K3s 노드 `Ready`, NFSv4 응답, 12:14 UTC HOH 내부·외부 HTTP 200을 확인했다. 부팅 중 외부 주소는 일시적으로 HTTP 530을 반환했다.
보관기의 가용 RAM 관측은 5,593,456,640 bytes였다. 재기동 전 pool은 98.98%, 첫 회차 시작 직전은 98.40%였다.

첫 회차 `e86fa8d3779d40739fe3205c74d5faf5`는 새로 집계한 후보 3,367개 중 149개를 처리해 12:19:06 UTC에 `COMPLETE`를 반환했다.
보관기는 20TB 주 사본을 전체 복원해 객체별 해시를 검사했고, 4TB 사본을 다시 읽어 내용과 manifest를 대조했다.
양쪽 manifest를 다시 조회한 결과 압축본은 각각 536,232,652 bytes, SHA-256은 `be523f2d72707198aa6bb415a3ec8fa384b347d1bdc1852b35b3dacca08d87c3`였다.
원래 경로 2,518개에서 회수한 파일 할당량은 2,141,786,112 bytes였다. 보관 중 HOH 서비스 신원이 유지됐다.
공유 풀은 회차 직전 5,878,658개에서 종료 후 5,819,508개로 사용 청크가 감소했다(청크당 64 KiB, 98.40% → 97.41%).
이 차이는 같은 시각의 다른 writer까지 포함한다. 종료 후 VM100 루트 TRIM 직전과 직후의 청크 수는 같았다.
HOH HTTP 200과 NFSv4 응답을 다시 확인했다. 12:20 UTC `hswm-native` 관리 작업 `6bfb1ae23024426cb9804bf92d21b9bd`는
RAM 128 MiB·디스크 1 MiB 조건에서 입장해 종료 코드 0을 반환했다. 기존 시간별 보관 타이머가 다음 회차의 실제 상태를 다시 검사한다.

## Windows 기반 VM200 복구 사본 — 2026-11-29

VM200의 11월 29일 부팅 백업 아카이브 21,146,962,016 bytes를 기존 DW OpenSSH 경로로
Windows D:의 소유 계정·SYSTEM 전용 복구 디렉터리에 복제했다. 원본 VMA 구조 검사를 통과했다.
이 아카이브는 시스템 디스크와 EFI 복구점이다. cloud-init 설정이 있고, NAS 물리 데이터 디스크 두 개는
`backup=0`으로 범위에서 제외돼 있다.

첫 SSH 스트림은 초기에 정체됐고, 새 SFTP 전송은 같은 크기의 파일을 만들었다.
완료 뒤 독립 SHA-256 비교가 일치하지 않아 첫 사본을 `.sha-mismatch` 이름으로 분리했다.
원본을 반복해서 읽은 해시는 같았다. Windows 사본과 직접 비교해 다른 8 MiB 구간 세 개를 찾아,
D:의 별도 작업 사본에 원본 블록만 대조하여 썼다. 최종 이름으로 전환하기 전과 후에 각각
전체 SHA-256을 읽어 원래 값과 **두 번 일치**했다. 잠긴 첫 스트림의 임시 파일은 정확히 일치한
자기 전송 프로세스를 종료한 뒤 회수했다. 손상 구간이 생긴 원인은 미확정이며, 불일치 사본은
계속 격리 상태다. 근거는 비공개 `.local/ops/vm200-windows-recovery-20261129/verification.json`과
구간 대조 기록에 있다.

08:31 UTC readback은 VM200 `running`, NFSv4 응답, D: 가용 **110.91 GiB**, C: 가용 **0.317 GiB**였다.
위 결과는 Windows 복구 사본의 무결성이다. 실제 VM 복원과 Windows SMB 부팅 경로는 미수용이다.

### Windows SMB 부팅 경로 후속 검증

같은 날 Windows D:는 별도 NVMe이고 NTFS `OK`였다. Windows C:는 약 3.2 GiB가 남았고, NTFS 이벤트 98과
`fsutil`에서 `Spot Fix Needed`와 dirty 상태를 확인했다. Windows 이벤트 1001에는 12:39–13:44 UTC에
비정상 재부팅을 동반한 bug check가 3회 있었다. 두 건은 `0x1a`였으며 발생 원인은 미확정이다.
[Windows NTFS 복구 문서](https://learn.microsoft.com/windows-server/administration/windows-commands/chkdsk),
[Windows MEMORY_MANAGEMENT 문서](https://learn.microsoft.com/windows-hardware/drivers/debugger/bug-check-0x1a--memory-management).

Proxmox에서 Tailscale SMB 접속은 TCP 445에서 시간 초과됐다. 유선 LAN의 지정 Proxmox 주소 하나만 허용한
임시 공유에서 암호화된 SMB 3.1.1을 사용했다. 32 MiB 쓰기·`fsync`·재마운트 후 SHA-256을 읽었고
Windows가 D:에서 직접 읽은 값과 일치했다. Proxmox CIFS의 `smbclient` 상태 확인 명령도 통과했다.
운영 후보인 유선 LAN의 양쪽 주소는 DHCP 할당이므로 장기 사용에는 재부팅 뒤에도 주소가 유지되는 경로가 필요하다.

검증된 복구본과 동일한 Proxmox 원본 VMA에서 64 GiB 시스템 디스크와 EFI를 Windows D:의 임시 SMB 공유에
복원했다(819.5초). 처음 사용한 QEMU `cache=none` 옵션은 EFI 파일을 여는 단계에서 `EINVAL`로 실패했다.
`cache=writethrough`로 같은 복원본을 다시 열어 Debian과 systemd까지 기동했다. NAS 디스크를 빼고 부팅하면
필수 bind mount 때문에 emergency mode에 들어갔다. 운영 데이터를 붙이지 않고 빈 ext4 디스크 두 개에 해당
마운트 속성과 경로만 구성하자, NIC 없는 QEMU에서 `data-01 login:`까지 **22.0초**에 도달했다. 관리 작업
`fa8f049377f549cd98b010d25b4a4371`은 exit 0으로 종료했다. 이 시험은 OS 디스크와 EFI의 부팅 가능성을
확인했다. 운영 VM200의 데이터 서비스와 Windows 재부팅 후 자동 연결은 이 시험 범위 밖이다.
종료 뒤 임시 공유·방화벽 규칙·계정·시험 디스크를 회수했고, 21,146,962,016 bytes 복구 아카이브를
다시 조회했다. VM200과 VM309는 `running`, 운영 NFSv4는 응답했고 `pve/data`는 88.84%였다.

운영 전환은 Windows 오류 수리와 안정화 뒤에 다시 판정한다. 다음 순서는 C: 주요 데이터 백업 확인,
Windows 메모리 진단과 C: NTFS 복구, 유선 주소 고정 및 Windows 재부팅 뒤 SMB 연결 재현, 그리고 원본을
보존하는 VM200 시스템·EFI·cloud-init 전환과 NFS 확인이다. 지금 VM200 원본 볼륨은 `local-lvm`에 있다.

### Windows C: 복구 준비와 복사 무결성 재검증 — 2026-11-29

19:43 UTC에 C:는 NTFS dirty 및 `Spot Fix Needed`, D:는 NTFS `OK`였다. `wbadmin`은 D:에 있는 Windows
시스템 백업을 찾지 못했다. Windows 부팅 설정은 보호된 D: 복구 디렉터리의 `windows-system-bcd-20261129.bak`로
내보냈고, `bcdedit /store`로 다시 열었다. 512 MiB를 여섯 패턴으로 읽고 쓴 온라인 메모리 검사에서는 불일치가
없었다. C:와 D:의 NVMe SMART 로그는 각각 `CriticalWarning=0`, `MediaDataIntegrityErrors=0`이었다.
[NVMe SMART 로그 계약](https://learn.microsoft.com/en-us/windows/win32/fileio/working-with-nvme-devices).

`D:\OMC-Windows-C-recovery-20261129`를 소유 계정과 SYSTEM으로 제한하고 `C:\BlenderWork`의 지정 자료와
`C:\kg`를 복사했다. `BlenderWork`의 ZIP 약 736 GiB, GGUF, 오프라인·재분석 지점은 복사 범위에서 제외했다.
Robocopy의 파일 크기·시각 비교는 둘 다 차이 0을 반환했으나, Blender 파일 SHA-256 점검과 후속 전체 점검에서
각각 다른 사본 한 개가 실패했다. 두 초기 사본은 각각 원본과 1비트 달랐고 반복 읽기에서 불일치가 재현됐다.
원본에서 다시 복사한 파일은 최종 경로에서 SHA-256을 대조했고 두 초기 사본은 격리했다. 전체 대조 결과와
실패 파일의 보완 검증을 합쳐 **64,013개, 16,004,872,610 bytes**가 원본과 일치했다.

복사 오류의 발생 위치는 미확정이다. C:의 제외 자료와 별도 백업 범위, 재부팅 시 로컬 화면 접근 가능 여부를 확인한 뒤
오프라인 메모리 진단과 NTFS 복구를 진행한다. Windows가 안정화되기 전에는 운영 VM200을 이관하지 않는다.

11월 30일 재대조에서 어제 복구한 66,719바이트 JPEG의 C: 읽기 값이 처음 격리한 사본과 같았다.
파일 수정 시각은 동일했고 8회 일반 읽기, 5회 무버퍼 읽기, dev-01의 독립 SHA-256이 같은 차이를 확인했다.
두 버전의 차이는 오프셋 4,063에서 1비트였다. 두 JPEG 모두 디코딩됐으며 최초 바이트의 출처는 미확정이다.
Windows C:의 현재 값과 D: 백업을 다시 일치시켰고, 앞서 검증한 버전도 보호된
`integrity-quarantine`에 보존했다. 해당 파일과 전날의 다른 교체 파일은 독립 확인에서 현재 원본과 일치했다.

8 GiB 온라인 메모리 검사에서 네 패턴 모두 불일치 0건이었다. 마지막 Windows 기동 시간과 bug check 기록은
전날과 같았고, C:는 여전히 dirty 및 `Spot Fix Needed`였다. C: 자동 검사를 제어하는 Windows의 `chkntfs.exe`가
원격 세션에서 `Access is denied`를 반환했다. C:의 미보존 중요 자료 및 로컬 콘솔 확인 전에는 재부팅을 보류했다.
[Windows 시작 시 자동 디스크 검사](https://learn.microsoft.com/windows-server/administration/windows-commands/autochk).

### Windows 부팅 진단과 NTFS 복구 — 2026-12-03

Windows는 00:22 UTC에 `0x3b` bug check 이후 재기동했다. C: 여유는 오전 점검 중 약 300 MiB까지 내려갔다.
재생성 가능한 NVIDIA DXCache의 오래된 `.nvph` 142개만 회수해 약 5.15 GiB까지 확보했다.
Windows의 시스템 이미지 백업은 조회되지 않았다. 이전 부분 백업을 다시 읽었고 장애 덤프를 D:의
소유자 전용 복구 디렉터리에 복사하여 해시를 대조했다.

C:의 `$Corrupt`에는 `IndexOffset` 한 건, `$Verify`에는 항목이 없었다. NTFS 레코드를 읽어
손상 범위를 Codex의 설치형 `semver` 패키지 `bin` 디렉터리 인덱스로 확인했다.
파일 ID에 대한 온라인 복구 요청 뒤에도 그 항목이 남았다. `Repair-Volume -SpotFix`는 `Failed`와
다음 시작에 적용할 C: 검사 항목을 반환했다. 첫 재부팅 요청 직후 새 `0x3b`가 발생했고,
Windows SSH 복귀 뒤 C:는 여전히 dirty였으며 메모리 진단 결과는 없었다.

최대 절전 기능을 일시 해제해 C: 가용 공간을 16.11 GiB로 늘렸다. EFI의 메모리 진단 실행 파일을
읽었고, D:에 내보낸 BCD와 진단 전용 1회 부팅 설정을 별도 세션에서 확인했다. 09:11:46 UTC에
Windows 메모리 진단용 두 번째 재부팅을 요청했다.
13분 후에도 Windows SSH가 응답하지 않아 오프라인 검사 결과와 C: 후속 상태는 관측하지 못했다.
이때 Proxmox의 운영 VM200은 `running`이었고 NFSv4가 응답했다.

후속 조회에서 Windows는 10:08:39 UTC에 정상 기동했고, 10:19:06 UTC의 Windows 메모리 진단
결과(`System` 이벤트 1201, `Debug` 이벤트 2001)는 오류 0건이었다. 11:41 UTC까지 진단 뒤 새 bug check가
관측되지 않았다. C:는 여전히 `Spot Fix Needed`였고, 같은 `IndexOffset` 한 건과 디렉터리 접근 실패가 남았다.
다른 진단 부팅 항목 없이 `Repair-Volume -SpotFix`가 등록한 C: 시작 검사 항목을 별도 세션에서 읽었다.
11:42:31 UTC에 해당 디스크 복구를 위한 Windows 재부팅을 요청했다.
11:42:56 UTC의 정상 기동 뒤 예약은 소비됐으나 C:는 dirty와 `Spot Fix Needed` 상태였고, 같은 손상 한 건이
남았다. SSH와 로컬 `SYSTEM` 예약 작업 모두 `chkdsk.exe`와 `chkntfs.exe` 읽기 전용 호출에서 실행이 거부됐다.
검사용 예약 작업을 회수했다. 두 검사 실행 파일과 `autochk.exe`의 서명은 유효했고, `sfc /verifyfile`의
`autochk.exe`와 `chkdsk.exe` 검증은 exit 0이었다. `reagentc /info`에서 WinRE가 활성화된 것을 확인했다.
다음 C: 복구는 WinRE 콘솔에서 Windows 볼륨을 식별하고 그 볼륨에 `chkdsk /spotfix`를 실행하는 단계다.
[WinRE의 CHKDSK 사용 근거](https://learn.microsoft.com/windows-server/administration/windows-commands/chkdsk).

재부팅 뒤 유선 LAN의 임시 암호화 SMB 3.1.1 공유를 다시 연결했다. 32 MiB 쓰기와 `fsync`, 재마운트 뒤
SHA-256이 Windows의 직접 읽기와 일치했다. 검사용 공유·규칙·계정·파일을 회수했다. D:에 보관한 기존
VM200 VMA 아카이브의 전체 SHA-256도 이전에 검증한 원본과 일치했다. 운영 VM200과 NFSv4는 응답했고,
C: 복구와 Windows 장비 안정성 확인이 남았다.

## Proxmox 운영 구성 통합 — 2026-10-26

사용자의 4개 구성 요청을 적용했다. 상시 가동 guest는 **13 → 7 → 4개**다.
Proxmox **Pool View → active**에는 아래 4개만 둔다. 나머지 9개 CT는
`rollback` pool에서 정지·자동 시작 해제 상태로 기존 CT의 파일과 복구 설정을 보존한다.
4개는 헌법의 필수 개수가 아니라, 운영·데이터·작업·실험 경계를 유지하는
이번 AI 운영 설계다. 배치 통합이 각 서비스의 데이터·계정·소유권 통합을 뜻하지 않는다.

| Active guest | 역할 | RAM 설정 |
|---|---|---|
| VM100 cpu-edge-01 | HOH 및 기존 운영 서비스 | 8 GiB |
| VM200 data-01 | DB·NAS + CT300 KG + CT308 상주 서비스 | 24 GiB |
| CT307 dev-01 | Orca·개발 + CT310 브라우저·데스크톱 | 40 GiB 상한 |
| VM309 inspect-eval-01 | 평가 환경 + SUPULLIM CI runner | 12 GiB |

**2026-11-10 변경(사용자 요청 "근본 해결 … proxmox 세팅", SECONDARY_AI 수치 선택):** 호스트 계산 여유를
10 → 6 GiB로 줄이고 LXC 공통 max/high를 40/36 → **44/41 GiB**, CT307 표시값을 44 GiB로 올렸다.
재시작 없이 적용했다. 근거 관측: dev-01은 38.4/40 GiB·swap 8/8 GiB·3일간 cgroup OOM kill 33회였고,
호스트 자체 사용은 system.slice 1.3 GiB 수준, 호스트 가용은 약 30 GiB였다. 적용 직후 관리 실행기의
여유가 9.5 → 13.7 GiB가 되어 대기 중이던 작업 2개가 바로 입장했다. 최악의 경우(VM 44 + QEMU 부가
약 1 + LXC 44) 호스트 몫은 약 5 GiB다. 여유는 12 GiB 기준에서 1.7 GiB뿐이라 지속 해결은 아니다.
게스트 내부 실사용은 VM200 10.4/24 GiB, VM309 0.9/12 GiB였고(나머지는 게스트 페이지 캐시),
balloon이 꺼져 있어 이 몫을 dev-01로 옮기려면 해당 VM 재시작이 필요하다. 이는 미실행·사용자 결정 대기다.
되돌리기: 호스트 `/var/lib/omc-memory-budget/repairs/20261110-dev01-budget/`의 `before-policy.json`을
`/etc/omc/proxmox-memory-budget.json`으로 복원하고 `pct set 307 --memory 40960`(사용량이 새 high보다 2 GiB 이상 낮을 때 적용됨).
아래 문단의 40/36/10 GiB 수치는 그 이전 설정이다.

**같은 날 후속(사용자 승인 "재시작해도 문제없으면"):** VM309 12 → 8 GiB, VM200 24 → 16 GiB로 줄이고
LXC max/high를 **56/53 GiB**, CT307을 56 GiB로 올렸다. 현재 VM 설정 합계는 32 GiB다. 재시작에서 드러난 문제:

- VM309: Proxmox cloud-init instance-id가 게스트의 이전 값과 달라 재부팅 때 per-instance 모듈이 다시 돌았다.
  SSH 호스트 키가 재생성됐고 `inspect` authorized_keys는 설정값(dev-01 키 1개)으로 다시 쓰였다. 최근 25일
  로그인에 쓰인 키는 그 하나뿐이었다. dev-01 `~/.ssh/known_hosts`의 192.168.0.34 항목을 guest agent로 읽은
  새 키로 교체했다(이전 파일은 `known_hosts.before-vm309-rekey-20261110`). 다른 클라이언트는 미확인이다.
- VM200: 같은 일을 막으려고 재시작 전에 `/etc/cloud/cloud-init.disabled`를 만들었고 호스트 키·authorized_keys·shadow는
  그대로다. 그러나 4TB Samsung(`/srv/dgx4tb`, journal 없는 ext4)이 부팅 fsck에서
  `Group 17088's inode table … conflicts` / `RUN fsck MANUALLY`로 실패해 emergency mode가 됐다. 직전 점검은
  10-21 clean이었다. 수리 없이 `ro,noblock_validity`로 붙여 부팅을 이어갔다. NFS export와 20TB bind mount는 정상이다.
  **Docker는 owner의 `connector-storage-guard`가 "/srv/dgx4tb filesystem-not-writable"로 거절해 내려가 있고
  우회하지 않았다**(DB·KG 컨테이너 15개 정지). `ttest-chain`도 같은 이유로 실패한다.
  게스트 `/root/pre-reboot-20261110/`에 재시작 전 목록·키 사본·fsck 로그와 읽기 전용 `e2fsck -fn` 결과를 둔다.
  수리(`e2fsck` 쓰기 실행)는 데이터 손실 가능성이 있어 사용자 결정 대기다.
- 2026-11-10 후속(사용자 결정: 복사 후 수리): `/srv/expansion20tb/recovery-dgx4tb-20261110/`에
  `nas/proxmox-backup`(891G, 재생성 가능)만 빼고 rsync 복사했고 오류는 0건이다. 4TB 사용 서비스
  (`graphspec-validator`, `lakatotree`, `mhb-ts`, `ttest-arena`)와 `nfs-server`를 내리고 unmount한 뒤
  `e2fsck -fy`를 실행했다. 고친 것은 pass 5(bitmap·free count·group descriptor)와 extent tree 최적화뿐이고
  파일 삭제나 `lost+found` 추가는 없다(전후 6개 동일). 재검사 `e2fsck -fn`은 rc=0이다. fstab 그대로 rw로 다시 붙였고
  storage guard가 통과해 Docker와 컨테이너 15개, NFS export 9개, 위 서비스들이 올라왔다.
  `nfs-server.service`는 `srv-dgx4tb.mount`를 Requires하므로 4TB가 없으면 20TB export도 뜨지 않는다.
  `lakatotree-rearm`/`lakatotree-contract-refresh` 실패는 `/opt/lakatotree-ops` 부재로 이전부터 있던 것이다.
  복구 사본은 사용자가 지우라고 할 때까지 둔다. journal 없는 ext4라는 근본 조건은 그대로다.
- 2026-11-11 되돌림(사용자 결정): VM200을 16GiB로 줄인 뒤 managed lane(파일 약 208만 개)의 `du`가 관리 실행의
  90초 집계 한도를 반복해서 넘겨 모든 세션의 admission이 `INVENTORY_TIMEOUT`으로 막혔다. `drop_caches` 뒤 7초까지
  줄지만 다시 느려졌다. VM200을 24GiB로 되돌리고(정상 종료 후 재시작) LXC 공통 한도를 max 48GiB / high 45GiB로 낮췄다
  (VM 합계 40GiB, 호스트 여유 6GiB). owner 도구는 캐시 포함 사용량 때문에 live 하향을 거절했고, `pct set 307 --memory 49152`가
  한도를 먼저 내려 캐시가 회수된 뒤 `ENFORCED`가 됐다. 그 사이 OOM kill은 없었다. 재시작 뒤 4TB는 rw, bind 10개,
  Docker 컨테이너 15개, export 9개, 실패 unit 0개다. 이전 값은 호스트 `/var/lib/omc-memory-budget/repairs/20261111-nas-restore/`에 있다.
- 2026-11-11 4TB 분리(사용자 결정 "근본 해결"): NAS의 `nfs-server`는 4TB 아래 공유 3개 때문에 nfs-server-generator가
  `RequiresMountsFor=/srv/dgx4tb/...`를 자동으로 붙여, 4TB가 없으면 20TB 공유까지 뜨지 않았다. 세 공유
  (`nas/hswm`, `pv-metahumotonic-memo`, `nas/proxmox-backup`)에 `mountpoint=/srv/dgx4tb`를 붙이자 generator가 의존성을
  만들지 않았고(20TB 공유와 같은 방식), 드롭인은 `RequiresMountsFor=/srv/expansion20tb` + `Wants/After=srv-dgx4tb.mount`로 바꿨다.
  시험 공유로 마운트 지점이 없으면 mountd가 "not a mountpoint"로 거절하는 것을 확인했다(루트 디스크로 쓰이지 않음).
  공유 9개와 dev-01 `/mnt/bulk`·`/mnt/development` 읽기/쓰기는 정상이다. 백업은 VM200 `/root/nfs-decouple-20261111/`.
  `tune2fs -j`로 4TB에 저널을 추가했다(다음 마운트부터 동작). `nas/hswm`은 OMC `placement.py`가 20TB와 다른 디스크의
  복제 사본(`omc-replicas`)으로 고정해 쓰므로 4TB에 둔다. 메모 볼륨은 비어 있어(8KB) 옮기지 않았다.
  더 이상 쓰지 않는 Proxmox `dgx-backup`(9월까지의 백업)은 20TB `backups/proxmox-dgx4tb-archive-20261111/`로 복사 중이며,
  자동 정리 대상 저장소 밖에 둔다. 남은 4TB 결합: Docker는 `connector-storage-guard`와 `require-data-disk.conf`로 4TB를 요구한다
  (bind 대상은 20TB지만 마운트 지점이 4TB 안에 있음). 이것은 그 소유 설계라 이번에 바꾸지 않았다.
- 같은 날 Proxmox 7월 스냅샷 2개(VM100 `pre-dgx-cpu-20260719T211343`, CT300 `pre-router-private-20260718`)를 사용자 결정으로
  삭제했다. thin pool 83.31% → 82.40%. 이전 설정은 호스트 `/var/lib/omc-memory-budget/repairs/20261111-snapshot-retire/`.
- 2026-11-11 Docker/DB의 4TB 결합 해제(사용자 원칙: "DB를 내려도 상관없게 느슨하게, 부분마다 따로 올리고 업그레이드").
  DB 데이터는 원래 20TB에 있고 `/srv/dgx4tb/...`는 그 폴더를 4TB 안에 bind한 경로였다(10개 모두 inode 동일 확인).
  `data-services/compose.yaml`의 9개 경로를 20TB 실제 경로로, 메일 compose 실행 위치를 `services/appdata/mail`로 바꿔
  13개 컨테이너를 재생성했다(kafka 익명 볼륨 ID 유지). Docker는 이제 `RequiresMountsFor=/srv/expansion20tb`만 요구하고,
  `connector-storage-guard`는 Docker용 별도 설정(`connector-storage-docker.json`, 20TB만)으로 실행한다.
  백업은 기본 설정 그대로 4TB 디스크 신원과 bind를 계속 검사한다(백업은 원본과 다른 디스크여야 하므로 의도된 결합).
  `wait-dgx4tb.conf`, `require-20tb-services.conf`는 제거했다. 두 guard 설정 모두 runtime PASS, PostgreSQL accepting.
  남은 것: `airo-kg`(4TB 옛 백업 폴더를 /backup으로 읽기 전용 마운트)와 `openobserve`는 compose 밖에서 만든 컨테이너라
  같은 날 이어서 다시 만들었다. `openobserve`는 같은 이미지·포트·환경으로 `/data`만 20TB 실제 경로로(healthz ok).
  `airo-kg`(Neo4j)는 `/data`·`/logs`를 20TB 실제 경로로, 읽기 전용 `/backup`을 체크섬이 같은 20TB 복사본
  (`backups/proxmox-dgx4tb-archive-20261111/airo_kg_backup_20260721_1602`)으로 바꿨다(HTTP·bolt 응답, DB creationDate 유지).
  옛 컨테이너는 `*-before-20tb-20261111` 이름으로 멈춰 두었다(재시작 정책 no). 이제 4TB 경로를 쓰는 컨테이너는 없다.
  작업 중 `minio`가 05:21:41에 `docker stop`으로 멈췄고 주체를 찾지 못했다(sudo·qemu-ga 기록 없음, docker.sock 공유 컨테이너 없음).
  원래 실행 중이던 컨테이너라 다시 시작했다. 백업 위치는 VM200 `/root/docker-decouple-20261111/`.
- VM200 설정에는 이전부터 `scsi1 ssd=1→0` pending 변경이 남아 있고 Proxmox가 적용하지 못한다(경고만, 기동은 됨).

물리 메모리는 약 94 GiB다. VM 설정 합계 44 GiB, LXC 공통 max 40 GiB,
호스트 계산 여유 10 GiB를 유지한다. LXC high 36 GiB / swap max 8 GiB도 유지했다.
유일한 active LXC인 CT307의 표시값을 48 → 40 GiB, swap 16 → 8 GiB로 맞췄다.
이미 상위 공통 한도가 적용되던 값이므로 실효 한도는 같다. LXC가 40 GiB를
미리 전부 차지하는 것은 아니다. 브라우저 프로세스의 실제 RAM은 통합 후에도 필요하다.
작업별 RAM 상한·4개 managed slot·새 작업 12 GiB 여유 검사도 유지한다.
16:01 UTC host 관측의 가용 RAM은 약 48 GiB였으며 순간값이다.

### 서비스와 접근 경로

- VM200: `codekg`, `mhb-ts`, `ttest-chain`, `ttest-arena`, `lakatotree`,
  `openobserve`, `mcp-grafana`, `graphspec-validator`, `golink-keyring`을 기존
  계정과 개별 systemd unit으로 실행한다. MemoryMax·TasksMax·재시작 제한을 적용했다.
- CodeKG는 Neo4j **2026.06.0** 별도 instance로 유지한다. 기존 VM200 Neo4j에
  합치지 않았다. DB는 SSD의 `/var/lib/neo4j`, 도구와 큰 상주 서비스 파일은
  `/srv/dgx4tb/nas/omc-runtime`에 두고 기존 실행 경로에서 연결한다.
- `/data`는 VM200에 이미 있는 Lakatotree NAS 원본으로 연결한다. VM200의 기존
  `/opt/lakatotree-ops`는 유지하며, 이전한 Lakatotree unit 안에서만 해당 이전본을
  `BindReadOnlyPaths`로 보이게 한다. 기존 OpenObserve와 이전본도 저장소·포트를 분리한다.
- Debian Python 3.13 venv는 동일 버전의 독립 CPython 3.13.5에 연결했다.
  GraphSpec 검증기는 이 배포판 실행 파일의 GNU_STACK 누락 때문에 Ubuntu에서
  스레드 생성이 실패했다. 같은 libpython의 공개 진입점을 호출하는 작은 실행기를
  비실행 스택으로 링크해 해결했고, `MemoryDenyWriteExecute=yes`를 유지했다.
  원천은 `deploy/python_noexecstack_launcher.c`다.
- CT307에는 기존 Chromium 152.0.7977.82와 4개 browser unit, 단일 system relay,
  Xfce/xrdp를 옮겼다. 서버 설정은 `/etc/chatgpt-web-relay`로 옮겨 기존 dev 클라이언트
  설정과 충돌하지 않게 했다. 원본의 user relay와 system relay가 같은 DB를 사용할 수
  있었으므로 양쪽을 모두 멈춘 뒤 최종 DB/WAL을 동기화했다. 새 호스트에는 하나만 실행한다.

| 기존 주소 | 현재 처리 위치 |
|---|---|
| `192.168.0.19:7687`, Tailscale `100.64.0.8:7687` | VM200 CodeKG |
| `192.168.0.{26,27,29,31,33,35}` | VM200 상주 서비스와 기존 제한 주소 |
| `100.64.0.12:55170` | VM200 Lakatotree, 기존 Tailscale identity |
| `192.168.0.30:5515`, `192.168.0.30:3389` | CT307 relay와 RDP |
| `100.64.0.17` | CT307의 기존 desk Tailscale identity, 허용된 SSH/RDP |

`omc-consolidated-network.service`와 단일 nftables table이 명시한 LAN 별칭과
접근 제한만 관리한다. `.31:18087`은 기존 3개 LAN 원천, `.35:22`는 기존 Mac
주소로 제한한다. 각 guest의 기본 IP·라우트·주 Tailscale은 유지한다.
`omc-tail@...`는 비특권 userspace proxy로 필요한 기존 identity를 유지한다.
Tailscale ACL을 넓히지 않았다. dev의 `100.64.0.7`은 desk SSH만 허용되며,
RDP와 relay의 Tailscale 경로에 대한 dev 차단은 기존 정책이다. RDP의 허용 원천은
기존 headscale 정책을 따른다. 네트워크 설정 변경은 `systemctl reload
omc-consolidated-network`로 적용하며, 의존 서비스를 중지시키는 restart를 피한다.

RDP 로그인은 기존 **dev-01의 lagyeongjun 비밀번호**를 사용한다. desk의 다른
비밀번호 해시를 dev 계정에 덮어쓰지 않았다. 기존 SSH 주소의 host key는 새 실행
호스트의 key가 되므로 클라이언트는 다음 fingerprint를 대조해야 한다.
VM200 ED25519: `SHA256:ThFaxFuQXs2SEvS5N0EtpNVhJ4RtXlRpdehQM62QhNw`.
CT307 ED25519: `SHA256:sr7IxdK1jSx3b66s9lw13nglbp2OJeakZJknnDXoI6U`.

### 검증과 남은 상태

원본 writer를 정지한 상태에서 파일 내용을 비교했다. CodeKG는 이전 전후 노드
1,425개·관계 2,883개가 일치했고 LAN 인증 조회와 외부 tailnet Bolt 협상을 통과했다.
상주 서비스 HTTP, 체인 기동, Grafana MCP initialize/list/read(9개 도구), GraphSpec,
LinkedIn keyring unlock을 확인했다. 새 서비스들은 active/enabled다.
HOH 공개 홈페이지·상태 API·직접 endpoint 모두 HTTP 200이고, HOH container는
07:19 UTC 시작·restart 0·healthy 상태다. CI runner와 Inspect viewer도 active다.
Orca daemon은 **08:33:29 UTC 시작 세션**과 `OOMPolicy=continue`를 유지한다.
통합 중 새 host OOM 기록은 없었다. active guest와 물리 host를 재부팅하지 않았으며,
전체 부팅 복구와 실제 RDP 로그인은 시험하지 않았다.

브라우저의 로그인/요청 기록을 보존했고 native CLI에서 pro-1·3·4는 GUI IDLE,
scan complete, ready_to_send=true를 확인했다. pro-2는 기존 UNKNOWN 요청 1개와
pause를 그대로 유지한다. personal-main의 owner 전용 예약도 유지한다.
이전 중 원본 재시작으로 열린 창이 홈 화면으로 돌아갔다. 이전 시도 전의 SNSS
세션 파일은 host의 `desk-sessions-before-cutover/`에 별도 보존했다.
원래 5/2/10/10개 ChatGPT 탭 배치는 완전 복구되지 않았다. native 창 복원으로 열린
과거 14개 탭은 조회 지연을 일으켜, 이 복원 시도가 연 것으로 확인한 탭만 닫았다.
복구 자료와 해당 창의 URL 목록은 host의 비공개 이전 디렉터리에 보존한다.

Lakatotree HTTP 200 본문은 이전과 같은 `degraded`다. Neo4j/PG/Mongo는 `ok`,
writer lease `lost`, runtime authority `unverified`, critique history `disabled`다.
기존 authority 감사 실패를 우회하거나 통합 성공으로 덮지 않는다. LinkedIn profile의
기존 `is_authenticated=false`도 유지했으며 외부 게시·로그인 작업은 하지 않았다.

통합 직후 원본 디스크를 남긴 2026-10-26 16:01 UTC의 SSD thin-pool 사용률은
약 95.27%였다. 아래 10월 27일 후속 이전 전의 관측이다. 무거운 임시 작업은 기존 bulk 실행기를
따른다. 마이그레이션의 실패 receipt와 약 1.15 GB scratch/artifact는 bulk에 보존했다.
작업 종료 시 active/unresolved managed lease는 없었다.

### 복구와 실행 원천

1차 13 → 7 이전은 host `/var/lib/omc-consolidation/20261026/`, 이번 7 → 4 이전은
`/var/lib/omc-consolidation/20261026-four/`에 원본 설정과 상태를 기록한다.
원래 디스크를 단순히 켜면 중복 IP·Tailscale identity·writer가 생긴다. 대상 서비스를
먼저 중지하고 최신 DB/파일을 원래 디스크로 동기화한 뒤 주소와 identity를 반환한다.
CodeKG는 source `neo4j.service`, 새 대상은 `codekg.service`임도 구분한다.

일회성 이전 절차는 `deploy/consolidate_proxmox.py`, `deploy/consolidate_ci.py`,
`deploy/consolidate_four.py`, `deploy/consolidate_runtime_four.py`에 있다.
진행 단계가 있는 절차이며 완료된 이전을 처음부터 재실행하지 않는다.
VM200에 추가한 임시 SSH 공개키 승인 1줄은 제거했고, 새 연결의 인증 거절도 확인했다.
상시 제어기는 기존 systemd 및 소유 managed runner다.

## 저장 공간과 후속 운영 복구 — 2026-10-27

정지된 복구용 CT301·302·303·304·305·306·308·310의 rootfs를 기존
`data20tb-backup` NFS로 옮겼다. 기존 20TB HDD·VM200의 export를 재사용하고
storage ID나 guest를 추가하지 않았다. CT300과 VM100의 스냅샷은 유지한다.
8개 CT는 계속 stopped/onboot=0이며 현재 운영 서비스의 대체 writer로 켜지 않는다.

각 CT는 native `pct move-volume --delete 0` 뒤 원본과 대상을 읽기 전용으로
비교했다. 전체 파일 checksum·ACL·xattr·소유자·mode·링크·mtime과 추가 파일을
검사하고 차이가 없을 때만 `pct set --delete unusedN`으로 정확한 SSD 중복본을
회수했다. 복구용 CT의 파일과 설정은 HDD에 남는다. 17:36 UTC에 8개 모두
`COMPLETE`, 17:39 UTC thin-pool은 **82.08%**였다. 시작 관측은 약 95.77%이며,
공유 풀의 전후 관측이므로 TRIM 보고량이나 이미지 논리 크기를 회수량에 더하지 않는다.

18:14 UTC에는 VM309의 평가용 `scsi0`도 기존 NFS의 qcow2로 온라인 이전했다.
native `qm disk move --delete 1`이 live mirror 동기화와 설정 전환을 마친 뒤
이전 SSD 볼륨을 회수했다. **pool 79.32%**, VM의 boot ID와 Inspect·CI runner
PID가 이전 전후 같고 루트 파일 쓰기·fsync·읽기 검사도 통과했다. Viewer의 401은
기존 인증 요구 상태로 유지했다. `protection=1`을 해제하지 않았고 재부팅하지 않았다.
원천은 `deploy/relocate_eval_disk.py`, 기록은 같은 host 디렉터리의 `309-eval.json`과
native copy log다. 최초 사전 검사는 cloud-init의 special 구획을 스냅샷으로 보아
변경 전에 중단됐다. native 스냅샷 목록도 함께 확인하도록 수정하고 실제 스냅샷·대기
설정·알 수 없는 구획의 거절 회귀를 포함한 8개 검사를 통과한 뒤 실행했다.

평가 디스크의 I/O는 이제 HDD/NFS 특성을 따른다. 실제 CI 부하 성능이나 전체
재부팅 복구를 검증한 결과는 아니다. NAS VM200의 부팅 순서 20과 대기 180초,
VM309의 순서 50은 유지한다. VM200의 NAS 자체 루트는 자기 NFS로 옮기지 않는다.
VM309를 SSD로 되돌릴 때도 충분한 물리 여유와 서비스 상태를 확인한 뒤 native
disk move를 사용한다. 회수된 SSD 볼륨을 참조하는 예전 설정만 복원하지 않는다.

통합한 브라우저 환경으로 dev-01 루트 사용량도 늘었다. 기존 200GiB rootfs의
가용량은 약 36GiB로, 자동 압박 해제 조건 40GiB보다 작았다. 위 이전 후 물리 풀
여유와 8GiB 추가 사용 시의 여유까지 확인하고 native `pct resize`로 **208GiB**로
온라인 확장했다. 이후 루트 여유 **43.54GiB**, pool **79.35%**를 확인했다.
실제 파일시스템 크기·쓰기/fsync/읽기·boot ID·다른 CT 설정과 Orca 세션을 확인했다.
파일이나 캐시를 삭제하지 않았고 ext4 reserve·RAM·swap·admission 기준은 유지했다.
원래 설정, native 로그, 최종 readback은 host의 `307-root-resize.json` 등에 있다.
최초 후속 검사 명령의 문자열 오류는 native 확장 뒤 발생했다. 이 실패 이력을
남기고 확장을 반복하지 않은 채 검사만 수정해 통과했다. native 축소는 지원하지
않으므로 200GiB라는 과거 설정값만 덮어쓰는 rollback을 하지 않는다.

등록된 cold 자료 61개의 백업은 18:38 UTC에 완료됐다. 처리량은 375,476개 파일,
52,377,361,624 bytes이며 snapshot은 `3134471a95d9b68f5874c9e2214c277647acbf76a465293b9026ab97ee82f529`다.
관리 실행 `dc5e0b69ac9442349967c39bd905fc13`도 exit 0이다. 중단된 두 과거 writer의
PID가 없고 owner 작업이 종료됐음을 확인한 뒤 native `restic unlock`로 stale lock
2개만 정리했다. 후속 구조 검사는 스냅샷 57개에서 오류가 없었고, 최신 스냅샷의
명시 표본 3개는 `restore --verify`와 독립 SHA-256 비교를 통과했다. 구조 검사에
표시된 비치명적 중복 후보 파일 29개는 보존하며 prune/forget을 실행하지 않았다.
전체 pack payload 읽기와 전체 볼륨 재해 복구 시험은 이 검사 범위가 아니다.

백업 중 전체 보관 폴더의 용량 조회가 자신의 I/O와 경합해 60초 제한을 넘는 문제도
고쳤다. 현재 사용자 runner는 측정 시간 초과나 반복 ENOENT 때 자신의 작업 그룹만
잠시 멈추고 같은 제한으로 완전한 값을 다시 측정한 뒤 재개한다. 재측정 실패는
여전히 작업 실패다. 용량 상한·예약·다른 세션·root collector는 바꾸지 않는다.
회귀 53개와 실제 별도 writer의 생존·작업 재개 검사, 위 전체 백업을 통과했다.
백업/배치 unit의 현재 runner·대기·예산 계약과 설치 판본/복구본은
[ORCA_SETTING 운영 상태](../../ORCA_SETTING/STATUS.md)와
[저장소 실행기](../../ORCA_SETTING/docs/STORAGE_GUARD.md)에 있다.

18:39 UTC 후속 adaptive cycle은 `IDLE`, `pressure_active=false`, 미완료 복구 0개다.
이전 중 잠시 정지한 adaptive timer도 active/enabled로 복귀했다. 최종 상태 관측은
상시 guest `100,200,307,309`, pool 79.36%, dev 루트 여유 약 43.53GiB,
HOH HTTP 200·health probe 8/8이다. Orca의 10월 26일 08:33:29 UTC 세션과
`OOMPolicy=continue`를 유지했고, 이번 작업 시작 15:24 UTC 이후 host OOM 기록은 없다.

임시 검증 SSH key는 Proxmox 원천 주소와 읽기 전용 receiver로 제한했다.
완료 후 VM200의 해당 승인 1줄·receiver·로컬 임시 key를 제거하고 같은 key의
새 인증이 거절되는 것을 확인했다. 다른 SSH key와 설정은 보존했다.

원천은 `deploy/relocate_rollback_storage.py`, `deploy/rollback_rsync_receiver.py`다.
host `/var/lib/omc-consolidation/20261027-storage/`의 CT별 JSON, native copy log,
검증 receipt와 원래 설정을 보존한다. 실패한 검사와 재시도 이력도 삭제하지 않는다.
복구 이미지는 기존 NFS storage를 통해 조회하며 SSD로 되돌릴 때는 충분한 여유를
확인한 뒤 native move-volume을 사용한다. 삭제한 SSD 볼륨을 가리키는 과거 설정이나
`storage.cfg.before`를 그대로 덮어쓰지 않는다. 같은 HDD 안의 사본이므로 물리 디스크
고장에 대한 독립 백업으로 해석하지 않는다.

## dev-01 / 개인 Proxmox 메모리 보호 — 2026-10-26

17:33 KST 장애는 CT307의 한도 초과만이 아니라 물리 호스트 `global_oom`이었다.
ORCA 아래 Python 작업 한 개의 anonymous RSS가 약 40.5 GiB였고, 호스트 swap은
16 GiB 중 136 KiB만 남았다. systemd의 `OOMPolicy=stop`이 같은 daemon scope의
다른 세션까지 종료했다. 원인 근거는 호스트 kernel journal과 dev-01 user journal이다.

이번 개인 환경 복구의 소유자는 OMC의 호스트 예산과 ORCA_SETTING의 기존 관리 실행기다.
회사 Dell의 조정기·설정은 변경하지 않는다. 아래는 AI 운영 구현이며 사용자 정본이 아니다.

- 물리 약 94 GiB 중 VM 설정 44 GiB를 그대로 두고 호스트용 10 GiB를 계산에 남긴다.
  `/sys/fs/cgroup/lxc` 전체에 high 36 GiB / max 40 GiB / swap max 8 GiB를 적용한다.
  현재 CT307은 이 공통 한도와 같은 RAM 40 GiB / swap 8 GiB로 표시값을 맞췄다.
  `scripts/proxmox_memory_budget.py`와 `deploy/proxmox-memory-budget.json`이 원천이다.
  현재 사용량 + 2 GiB가 high보다 크면 새 한도 적용을 거절한다. VM 설정 증가로
  예산이 맞지 않으면 실패를 표시하며 다른 VM을 중지하거나 자동 감축하지 않는다.
- host의 `omc-proxmox-memory-budget.service`는 guest 기동 뒤 실행하고 timer가
  60초 간격으로 적용값과 VM 예산을 검사한다. 기존 한도는 압박 중 다시 쓰지 않는다.
  재부팅 후 설정 경로는 설치했으나 실제 재부팅 검증은 하지 않았다.
- `orca-daemon-.scope.d/50-omc-oom.conf`의 `OOMPolicy=continue`를 user manager가
  읽는다. 기존 두 daemon에 재시작 없이 적용했으며, 커널이 선택한 프로세스의 종료를
  systemd가 다른 세션의 종료로 확대하지 않는다. daemon 자체의 생존을 보장하는 설정은 아니다.
- `proxmox-scratch run`은 작업 시작부터 별도 `omc-managed-<run>.scope`를 사용한다.
  RAM 기본 4 GiB, `--ram-bytes` 128 MiB..8 GiB, swap 0, 최대 512 tasks,
  기존 wall-time을 커널/systemd 경계에서도 적용한다. 작업 내부 OOM은 해당 작업 그룹을 끝낸다.
  기존 slot·project lane·저장소 admission은 유지한다. 상세 계약은
  [소유 실행기 문서](../../ORCA_SETTING/docs/STORAGE_GUARD.md#workload-ram-and-host-budget)를 따른다.
- 기존 host storage collector가 같은 신뢰 경로로 물리 가용량과 LXC 공통 예산을 전달한다.
  새 admission은 로컬 가용량·물리 가용량·LXC max까지의 여유 중 최솟값을 읽는다.
  12 GiB 여유 기준, 관측 TTL 180초를 유지하며 누락·오래됨·무제한 예산은 거절한다.
  이 관측은 RAM 예약 원장이 아니며 여러 시작 사이의 사용량 증가를 완전히 예측하지 않는다.
- 직접 실행한 Codex/Claude 하위 작업의 보완 장치는 기존 `omc-job-memory-cap`이다.
  dev-01 profile은 2초마다 보고 anon RSS 512 MiB 이상인 작업 트리를 8 GiB/swap 0
  scope로 옮긴다. 프로세스 incarnation을 다시 확인하고 보호 프로세스가 포함된 트리는 제외한다.
  **옮기기 전 메모리 charge는 이전 cgroup에 남을 수 있으며 빠른 증가는 표본 사이에 발생한다.**
  따라서 이 감시기를 시작부터 제한하는 관리 실행기의 대체나 완전한 OOM 방지로 쓰지 않는다.

확인 명령:

```sh
ssh proxmox '/usr/local/lib/omc/proxmox_memory_budget.py --config /etc/omc/proxmox-memory-budget.json'
systemctl --user show 'orca-daemon-*.scope' -p Id -p OOMPolicy -p ActiveState
systemctl --user status omc-job-memory-cap.service
proxmox-scratch jobs --query blockers
python3 scripts/verify_memory_isolation.py
```

마지막 명령은 관리 실행기의 admission 아래 128 MiB 작업 OOM, 별도 96 MiB 그룹의
형제 생존, 600 MiB 합성 작업의 실제 격리를 검사한다. 실사용 세션에 OOM을 일으키지 않는다.
62개 단위·회귀 검사와 세 live canary를 통과했다. NFS scratch에서 소유권/잠금 검사가
실패한 최초 실행을 보존했고, owner가 제공하는 `--memory-bytes 67108864`의
`STORAGE_MEMORY_TMPDIR`를 시험용 `tempfile.tempdir`로 지정해 50개 runner 검사를 통과했다.
운영 한도를 약화하거나 NFS 관측 실패를 성공으로 처리하지 않았다.

원천 계약: [systemd OOMPolicy](https://www.freedesktop.org/software/systemd/man/latest/systemd.scope.html#OOMPolicy=),
[Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html).
이 보호는 현재 VM 배정과 host reserve를 전제로 한다. 새 VM/메모리 변경 전에 예산을 검토한다.

복구가 필요한 경우 먼저 현재 상태를 읽는다. host의 이전 세 cgroup 값은
`/var/lib/omc-memory-budget/pre-20261026.json`에 있다. timer를 중지한 뒤 그 정확한
값으로 되돌릴 수 있으며 VM/CT 재시작은 필요 없다. runner는 두 user wrapper의
`.before-memory-20261026` 사본으로 되돌린 후 host collector의
`storage_guard.py.before-29aa2f08b899`를 복원한다. 역순이면 새 runner가 예산 관측 누락을 거절한다.
이 rollback은 새 보호를 해제하므로 일반적인 세션 복구 동작으로 자동 실행하지 않는다.
작업 감시기를 중지해도 이미 생성한 작업 scope는 작업 종료까지 제한을 유지한다.
최종 실행 판본·검증 상태는 [ORCA_SETTING STATUS](../../ORCA_SETTING/STATUS.md)에 기록한다.

이 문서는 `SECONDARY_AI` 구현 안내다. 자원 관측은 owner의 할당 허가가
아니며, 도구 확보·프로세스 실행·실제 클러스터 연결을 구분한다.

## 시작

저장소에서는 `python3 cli.py ops`, 설치된 gateway에서는 `omc ops`를 쓴다.
명령 구조와 반환 상태를 먼저 조회한다.

```bash
omc ops --help
omc ops catalog
omc ops inspect --config .local/ops/config.json
omc ops query --config .local/ops/config.json 'up'
omc ops memory status
omc ops native --executable promtool prometheus -- --help
omc ops native haproxy -- -h
```

`catalog`는 16개 도구의 정확한 경로·버전·확보 상태와 문서 링크를 JSON으로
반환한다. `BINARIES_READY`는 실행 파일 확보, `SOURCE_READY`는 소스/차트 확보다.
`source_kind`는 펼쳐진 checkout과 고정 commit의 전체 소스 archive를 구별한다.
GPU/cluster 전용 구성은 실제 owner의 빌드 환경에서 archive를 펼쳐 사용한다.
서비스 건강 상태는 `inspect`에서 별도로 조회한다. `native`는 등록된 실행
파일의 SHA-256을 확인하고 shell 없이 인자를 전달한다. 네이티브 도구의 권한을
축소하는 샌드박스는 아니므로, 해당 도구의 도움말과 owner 범위를 먼저 확인한다.
실행 제한은 120초다. 장기 서버는 아래 systemd 구성으로 실행한다.

| 도구 | gateway에서 준비하는 것 | 실제 사용 조건 |
|---|---|---|
| Prometheus / promtool | 바이너리, 메트릭 DB, PromQL API | 로컬 POSIX 데이터 디렉터리 |
| Grafana | OSS CLI/API 프로필, Prometheus datasource | 로컬 DB, 로그인 자격 증명; 전체 UI는 검증된 archive에 보관 |
| node_exporter / blackbox_exporter | 바이너리, 제한된 로컬 수집/HTTP probe | 관측 namespace를 구별 |
| HAProxy | 바이너리, 로컬 health gateway, 관리 소켓 | 모델 라우팅은 같은 revision의 replica 등록 |
| cAdvisor / Netdata | 바이너리; Netdata는 portable CLI 프로필 | daemon용 전체 bundle은 archive에 보관, 해당 host의 접근권·경로 등록 필요 |
| Ray | 격리된 Python 환경과 CLI | 실제 cluster 및 작업별 자원 계약 |
| Nomad / kubectl / Helm | CLI 바이너리 | owner가 등록한 cluster/context |
| DCGM / DCGM exporter | 고정 revision 소스 | 지원 GPU/driver, 해당 host의 native 배포 |
| Descheduler | 고정 revision 소스와 chart | Kubernetes 및 eviction 정책 |
| Dynamo / llm-d | 고정 revision 소스 | 호환 GPU worker 또는 Kubernetes serving stack |

클러스터가 없는 gateway에 새 Kubernetes/Ray/Nomad 클러스터를 자동 생성하지
않는다. 기존 Dell/DGX에는 [native owner 경계](NATIVE_RESOURCE_MIGRATION.md)를
따른다. 프로젝트 Python 소스를 원격으로 복사해서 실행하지 않는다.

## 확보와 로컬 서비스

```bash
proxmox-scratch run omc-ops-tools --timeout 7200 --max-bytes 8589934592 -- python3 -u deploy/install_ops_tools.py
proxmox-scratch run omc-ops-stack --tier ssd --timeout 300 --max-bytes 1073741824 -- python3 deploy/configure_ops_stack.py --start
```

SSD admission이 거부되면 직접 SSD 쓰기로 우회하지 않는다. 2026-10-21에는
thin pool 사용률 88%로 SSD admission이 불가하여, CLI 검증용 DB를 명시적인
tmpfs 모드로 구성했다. 이 이력은 영구 보관되지 않으며 logout/reboot 때 사라진다.
기존 DGX 터널 두 개는 읽기 전용 scrape에만 사용한다.

```bash
proxmox-scratch run omc-ops-stack --timeout 300 --max-bytes 1073741824 -- python3 deploy/configure_ops_stack.py --volatile-data --vllm-target 127.0.0.1:18800 --vllm-target 127.0.0.1:18801 --start
```

릴리스 archive는 공개 SHA-256을 확인한다. 소스는 정확한 upstream commit과
받은 archive 해시를 기록한다. Ray는 격리 환경의 dependency lock을 남긴다.
설치 manifest는 `.local/ops/install.json`이며 대용량 파일은 관리된 artifact
store에 남는다. `--only`, `--refresh`, `--tools-dir`로 실패한 항목만 재시도할 수
있다. `--refresh`는 최신 upstream을 다시 확인하므로 의도적인 업데이트에 쓴다.
실패한 부분 설치는 실행 준비 완료로 간주하지 않는다.

서비스는 `omc-ops-{metrics,node,blackbox,prometheus,haproxy,grafana}.service`다.
모두 사용자 systemd 및 loopback에서 실행하며, CPU 25%, TasksMax 96,
메모리 128~512 MiB(tmpfs Prometheus는 768 MiB)로 제한한다. 기본 `bounded` 모드는 한 번의
실행 최대 24시간이며 자동 시작·재시작을 하지 않는다. 운영 복구용 `persistent` 모드는
이 6개 서비스에 종료 시한을 두지 않고 사용자 서비스 시작 시 켜며, 실패 때만 10초 뒤 재시작한다.
재시작은 5분 안에 3회로 제한한다. 원인을 고치지 않은 무한 재시도를 하지 않는다.
`omc-ops-controller.service`는 별도로 30초 간격, 최대 120회/1시간 동작한다.
상태는 `.local/ops/controller.json`, 라우팅 실행 상태는 그 옆
`controller.routing.json`이다. 같은 모델의 replica가 없고 `routing.enabled=false`이면
`ops controller-ready`의 `ExecCondition`으로 시작을 건너뛴다. 이는 설정되지 않은
모델 제어기의 정상 비활성 상태이며, 기존 Prometheus/blackbox가 설정의 모든 health
endpoint를 계속 관측한다. 잘못된 활성 라우팅 설정은 정상 비활성으로 숨기지 않는다.

2026-10-27: 과거 endpoint 장애로 실패한 controller를 이 조건으로 재구성했다.
systemd `inactive/dead`, `Result=success`와 blackbox health 8/8 성공을 확인했다.
과거 실패 receipt는 보존한다. 모델 replica를 만들거나 일반 프로그램 배치에 이
모델 weight controller를 사용하지 않는다. 준비 상태·조건과 HAProxy 실제 소켓을
포함한 회귀 26개가 통과했다. 실행 중 Prometheus는 설정 검증 후 SIGHUP으로 갱신했다.

2026-10-26 내부망 복구에서는 24시간 시한으로 수집기가 종료된 원인을 확인하고
`--service-mode persistent`를 적용했다. 재구성할 때 옵션을 생략하면 저장한 모드를 유지한다.
`--service-mode bounded`로 되돌리면 자동 시작도 해제한다. controller는 두 모드 모두
1시간·120회 제한과 자동 재시작 없음이 유지되며 로그인 자동 시작 대상에서도 제외한다.
작업 실행·배치 admission·모델 변경 권한은 이 서비스 수명 설정과 별개다.

```bash
proxmox-scratch run omc-ops-recover --timeout 240 --max-bytes 67108864 -- python3 deploy/configure_ops_stack.py --service-mode persistent --start
```

`--start`는 이미 실행 중인 서비스를 재시작하지 않는다. 실행 중인 판을 바꿀 때는 해당
서비스를 명시적으로 재시작하고 `ops inspect`로 확인한다. tmpfs의 Prometheus/Grafana
디렉터리는 시작 전에 재생성하지만, 재부팅 전 이력·대시보드 DB의 영속성을 보장하지 않는다.
사용자 서비스의 재부팅 후 자동 시작에는 호스트의 기존 linger 설정이 필요하다.
fleet 수집기의 종료 코드 3은 **수집 완료 + 자원 critical 경고**다. systemd에서는
`SuccessExitStatus=3`으로 수집 실패와 구분하며, JSON·journal의 경고는 그대로 보존한다.

복구 readback(2026-10-26): 8개 health endpoint 정상, Prometheus 6개 대상 `up=1`,
controller 연속 3회 이상 `OBSERVE_ONLY`·오류 0을 확인했다. 상시 서비스 8개(수집·게이트웨이
6개 + A2A 2개)의 실제 `RuntimeMaxUSec=infinity`, 자동 시작, 재시작 횟수 제한과 기존
CPU·메모리·task 상한을 확인했다. `RuntimeMaxSec=0`은 이 호스트에서 즉시 시간 초과를
일으키므로 무제한 의미로 쓰지 않는다. 재부팅 시험은 수행하지 않았다.
fleet의 개인 `data-01` 등록과 재생성된 자체 node-exporter cgroup 식별자를 갱신했고,
Mac mini의 오래된 접속 주소는 레포 밖 SSH 설정에서 수정해 MacBook 경유 접속까지 확인했다.
관련 단위·통합 검사 31개가 통과했다. 별도의 신규 A2A 왕복 검사는 managed runner의
CPU headroom 부족으로 180초 대기 후 실행 전에 거절되어 미검증이다.

```bash
systemctl --user status 'omc-ops-*.service'
journalctl --user -u omc-ops-prometheus.service -n 40 --no-pager
python3 deploy/configure_ops_stack.py --start
systemctl --user stop 'omc-ops-*.service'
```

기본 포트는 Prometheus 19090, Grafana 13000, node 19100, OMC 19108,
blackbox 19115, HAProxy 18080이다. HAProxy 기본 backend는 로컬 OMC health다.
실제 LLM 요청을 처리하는 backend는 아직 등록하지 않은 상태로 시작한다.
Grafana 관리자 비밀번호는 `.local/ops/grafana-admin.password`(0600)에 있으며,
명령 인자나 로그에 넣지 않는다. 구성 재실행은 기존 AI 정책 JSON을 보존한다.

Prometheus retention은 24시간/256 MiB이며 이는 파일시스템 hard quota가 아니다.
WAL·head·compaction은 추가 공간을 사용한다. 수집 항목과 실행 시간을 함께
제한한다. [Prometheus는 NFS TSDB를 지원하지 않는다](https://prometheus.io/docs/prometheus/latest/storage/).
영구 DB는 별도 admission된 로컬 SSD artifact가 필요하고, 현재는 tmpfs의
일시적 이력만 제공한다. 바이너리/archive는 bulk에 둔다.
`omc_*` 메트릭은 수집기 namespace/cgroup 범위이고, `node_*`는 `/proc` 가시 범위다.
두 값을 장비 전체의 실제 할당 가능 메모리로 단정하지 않는다.

## AI 부하분산 루프

AI는 관측 → 계획 → 신선도 재검증 → 적용 → readback 순서로 동작한다.
등록된 서비스 전체를 반복 관측하려면 아래 명령을 쓴다. 설정을 매 회 다시 읽고,
최근 64회 요약 및 마지막 관측을 state에 남긴다. 같은 state의 루프는 하나만
실행된다. 의존 서비스 장애나 라우팅 검증 실패가 3회 연속이면 중지한다.
등록된 replica가 없으면 실제 관측만 지속하며 배치를 지어내지 않는다.

```bash
systemctl --user stop omc-ops-controller.service
omc ops loop --config .local/ops/config.json --state .local/ops/loop.json --steps 10 --interval 30 --apply
```

수동 루프를 띄우기 전에 기존 controller를 중지해 같은 backend에 두 writer를
만들지 않는다. `route-apply`/`cycle`을 직접 사용할 때도 동일하다.

이것은 명시된 정책을 실행하는 제어 루프다. LLM 추론을 백그라운드에서 호출하거나
스스로 권한을 확대하지 않는다. AI는 이 JSON을 근거로 별도 작업 계획을 세운다.
`native`를 임의 반복하는 대신 등록된 `cycle`을 사용한다. 기본 정책은
`routing.enabled=false`, `servers=[]`다. 모델 revision과 실제 HAProxy server
이름, Prometheus의 단일 raw metric selector를 등록한 뒤에만 켤 수 있다.

```json
{
  "enabled": true,
  "socket": "/absolute/path/to/haproxy.sock",
  "backend": "registered_model",
  "model_revision": "owner-verified-model-revision",
  "model_root": "owner-verified-model-root",
  "ttl_seconds": 60,
  "max_weight_delta": 10,
  "cooldown_seconds": 30,
  "servers": [{
    "id": "replica_a",
    "model_revision": "owner-verified-model-revision",
    "identity_url": "http://127.0.0.1:REGISTERED_PORT/v1/models",
    "queue_query": "vllm:num_requests_waiting{instance=\"registered-host:8000\"}",
    "kv_query": "vllm:kv_cache_usage_perc{instance=\"registered-host:8000\"}",
    "capacity_weight": 1
  }]
}
```

이는 전체 config의 `routing` 예시다. metric 이름은 설치된 vLLM `/metrics`에서
확인한다. Prometheus scrape도 해당 endpoint를 등록해야 한다. 큐와 KV 각각의
실제 sample 시각을 확인하고, 누락/복수 시계열·NaN·stale·다른 모델 revision·
down/drain/weight 0인 server는 차단한다. KV 값은 0..1이다. 평균·합계 등의
PromQL 계산식은 timestamp가 원본 신선도를 가릴 수 있어 routing 입력에서 거부한다.
`/v1/models`의 실제 root도 매번 확인한다. revision은 owner의 배포 pin이며,
모델 API만으로 weight 파일의 hash나 revision이 검증되는 것은 아니다.

점수는 `capacity_weight × max(0.01, 1-KV) / (1+queue)`다. 이는 초기 휴리스틱이며
지연 개선이 입증된 최적화는 아니다. 가중치는 1..100, 한 번의 변화량은 정책
상한 이하이며, 적용 직전 같은 계획이 나오는지와 적용 후 실제 값을 확인한다.
실행 중 요청이나 KV cache를 다른 worker로 이동시키지 않는다.

```bash
omc ops route-plan --config .local/ops/config.json --out .local/ops/route-plan.json
omc ops route-apply --config .local/ops/config.json --plan .local/ops/route-plan.json --state .local/ops/route-state.json
omc ops cycle --config .local/ops/config.json --state .local/ops/route-state.json --steps 10 --interval 30 --apply
```

최대 120회/1시간이다. 적용 실패 시 `APPLYING` 의도를 보존하고 다음 변경을
차단한다. AI는 소켓 `show stat`과 저장된 계획을 비교하고 원인을 해결해야 한다.
부분 적용을 성공으로 기록하거나 자동으로 state 파일을 삭제하지 않는다.
현재값을 확인한 뒤 해당 실패 state를 별도 보존하고 새 state로 재계획한다.
라우팅 config를 바꾸면 이전 계획은 무효다. 문제 발생 시 `enabled=false`로
변경하고 루프를 중지하며, HAProxy가 이미 적용한 값은 별도로 확인한다.

## 메모리 리밸런싱

```bash
omc ops memory status
omc ops memory plan --help
omc ops memory execute --help
omc ops memory reclaim --config .local/ops/config.json --workload REGISTERED_ID --bytes 67108864
```

`plan`과 `execute`는 기존 [OMC 리밸런서](REBALANCER.md)에 위임한다.
RAM/VRAM/UMA, 이동 중 최대 메모리, cooldown과 owner admission을 확인한다.
실행에는 그 작업을 지원하는 owner adapter가 필요하다. 임의 프로세스의 live
migration, 다른 장비 RAM의 투명한 합산, 일반 vLLM 모델 이전을 제공하는 것은 아니다.
GPU/CPU 공유 UMA는 두 번 더하지 않는다.

`tier-audit`는 설치 manifest에서 upstream SHA-256으로 확인된 닫힌 도구 artifact 하나를
작은 RAM cache와 관리된 disk block으로 저장하고, RAM cache를 비운 뒤 disk에서 다시 읽어
전체 SHA-256을 대조한다. 현재 지원 입력은 최대 1GiB이며 임의 프로세스나 LLM KV 이전과는
별개다. 작업 scope·살아 있는 native lease·project를 확인하므로 기존 managed runner 안에서
실행한다. `--cache-bytes`는 보관하는 payload cache 한도이며 interpreter·현재 I/O block·
metadata를 포함한 전체 RAM 한도는 runner의 `--ram-bytes`가 집행한다.

```sh
proxmox-scratch run omc-memory-tier-audit --timeout 600 --wait-seconds 3600 --max-bytes 1073741824 --ram-bytes 134217728 -- python3 -B cli.py ops memory tier-audit --tool netdata
```

중단 시 이전 실패 scratch의 정확한 `tmp/memory-tier`를 `--resume-store`로 지정할 수 있다.
같은 project 안의 종료된 run만 허용하며 원본·정책·디렉터리 신원과 기존 block 내용을 다시
검증한다. 검증 성공 뒤 자신이 만든 payload block을 반환하고 작은 결과는 해당 run의
`artifacts/memory-tier-result.json`에 남긴다. runner의 최종 accounting/반납 성공은
별도로 확인한다. 명령의 VERIFIED만으로 전체 관리 실행 완료나 상시 배치 완료를 선언하지 않는다.
현재 구현·실행 판정은 [메모리 계층 구현 진행](MEMORY_TIER_IMPLEMENTATION.md)에 이어 쓴다.
v2 cache manifest는 native lease에 묶인 run/namespace의 uid·gid·device 표현을 별도로
고정한다. NFSv4가 이를 65534로 표시하는 경우 process UID 1000과 동일한 의미로 비교하지
않는다. CLI에는 임의 UID override가 없으며 namespace 변경·foreign file·hardlink는 계속
거절한다. 기존 v1 실패 cache는 자동 재해석하지 않고 진단 자료로 보존한다.

`reclaim`은 등록된 로컬 cgroup의 **회수 가능한 캐시**에 reclaim 요청을 보낸다.
`memory_targets`에 workload별 `allow_reclaim=true`, 정확한 `cgroup` 절대 경로,
현재 `boot_id`, cgroup `inode`, `max_reclaim_bytes`(최대 256 MiB),
`protected_bytes`를 명시해야 한다. 기본은 빈 등록부다. 실행 사용자에게 해당
`memory.reclaim` 쓰기 권한이 있어야 하며 sudo 우회나 전역 `drop_caches`를 쓰지 않는다.

`swappiness=0`으로 anonymous memory를 swap으로 밀어내는 요청을 피한다.
지원하지 않는 커널은 실패로 반환하며 다른 방식으로 몰래 재시도하지 않는다.
`memory.max` 축소, 프로세스 종료, GPU cache 강제 해제는 하지 않는다.
보호량은 실행 직전의 검사이지 동시 작업의 사용량을 고정하는 예약이 아니다.
커널은 요청보다 적거나 많은 양을 회수할 수 있고, 전후 차이는 동시 작업의
영향을 받는다. [cgroup v2 문서](https://docs.kernel.org/admin-guide/cgroup-v2.html)를 따른다.

## 멀티에이전트 통신과 그래프 반영 범위

운영 도구 16개 위에 **A2A SDK + LangGraph + OMC CLI adapter**를 별도로
구축했다. `omc agents`가 관측 에이전트와 검토 에이전트의 실제 HTTP 통신,
checkpoint 재개, 등록된 모델의 제안 생성을 담당한다. 기존 `ops` controller는
계속 명시된 라우팅 정책을 실행한다. [설치·사용·그래프 계약](AGENT_RUNTIME.md)을 따른다.

공식 후보 12개와 별도 메시지 전달 기반 NATS의
[비교·적용 상태](../../THE_GREAT_FLOW/data/research-organization/omc-multi-agent-tools-20261022/WHAT_IS.md),
[연결 제안](../../THE_GREAT_FLOW/data/research-organization/omc-multi-agent-tools-20261022/HOW_TO.md),
[연구 등록 상태](../../THE_GREAT_FLOW/data/research-organization/omc-multi-agent-tools-20261022/README.md)를
별도로 기록했다. 연구 당시의 미구현 상태는 그 시점의 기록이며, 이후 선택한
A2A·LangGraph 구현과 실제 검증 증거는 위 runtime 문서 및 로컬 receipt에 남긴다.

`omc agents graph`는 16개 도구의 확보 관측과 실행별 agent/message/task/result를
native HSWM 내용 원자와 typed relation으로 변환한다. journal 재생·RDF/SHACL·
질의를 검사하고 USL view를 내보낸다. 기존 [agent-cloud 연구 그래프](AGENT_CLOUD_RESEARCH.md),
owner 연구 기여 그래프, 이 운영 증거 그래프는 서로 다른 범위다.

## 검증

`python3 -m unittest tests.test_ops tests.test_rebalance_memory tests.test_rebalance_observation`
는 routing 상태 전이·stale 관측·실패 latch·reclaim 경계·기존 메모리 계약을
검사한다. 실제 서비스 상태와 acquisition 결과는 `.local/ops/`의 현재 JSON을
조회한다. 단위 테스트를 GPU 또는 실운영 모델 이전의 성공 증거로 쓰지 않는다.

2026-10-22 검증에서는 41개 테스트(설치된 HAProxy의 실제 HTTP 전달·소켓 가중치
변경 포함)가 통과했다. Grafana 시작 장애를 실제 루프가 3회 관측한 뒤 중지했고,
필수 plugin 파일 및 실행 구성을 보완한 후 엔드포인트 8개 정상, Prometheus
scrape 대상 6개 `up=1`, Grafana → Prometheus API 정상 조회를 확인했다.
새 controller는 정상 관측을 3회 연속 기록했다. 서비스 7개의 메모리·CPU·task
상한 및 controller 1시간/수집기 24시간 제한을 실제 systemd에서 확인했다.

메모리 검증은 직접 설치한 `omc-ops-node` cgroup만 등록했다. 최대 요청 1 MiB,
실행 직전 보호량 4 MiB, 검증 요청 64 KiB였으며 `PARTIAL_EAGAIN`, 관측 감소량
0 bytes, 서비스 건강 유지가 결과다. 이를 메모리 절감 성공으로 해석하지 않는다.
현재 등록은 boot ID와 inode에 묶여 있으므로 해당 서비스 재생성 후 재검증해야 한다.

2026-10-22 당시 전체 `cli.py check`에는 이 변경 밖의 P2P graph pin 불일치 두 건이 남았다
(`p2p_hswm_llm_worker.py` 및 `native/p2p-transfer/src/main.rs`). 이번 도구의
테스트와 content manifest 검증은 별도로 통과했으며 그 기존 pin을 바꾸지 않았다.

2026-10-27 후속 정리에서는 문서 manifest를 현재 바이트로 갱신하고,
P2P의 현행 구현 연결과 과거 측정 입력을 분리했다.
[고정 입력과 검증 범위](P2P_HSWM_MEASUREMENTS.md)를 따른다.


### 등록된 scratch profile의 storage admission

`omc launch register`의 `--storage-profile NAME`은 local scratch profile에만
저장한다. `omc launch plan`은 그 이름, 같은 public run label, 요청한
`--ram-bytes`를 기존 `proxmox-scratch jobs` 관측에 전달한다. `omc launch run`도
동일한 profile과 RAM·disk bound를 `proxmox-scratch run`에 전달한다. owner가
모르는 profile이나 현재 admission이 거절되면 plan/run은 실행을 시작하지 않는다.
이 profile은 storage 위치와 native admission을 선택할 뿐, 다른 호스트에 모델·상태를
복제하거나 global lane과 reserve를 바꾸지 않는다.

```sh
python3 cli.py launch register hswm-routing-cost --node dev-01 --cwd /path/to/HSWM \
  --memory 1G --disk 1G --storage-profile hswm-native --source-ref hswm:source -- /path/to/leaf
python3 cli.py launch plan hswm-routing-cost --memory 1G --on dev-01
```

scratch plan이 `WAITING`이면 candidate의 `owner_admission`에는 CPU load와 상한,
관측 RAM·reserve·요청량, native RAM admission 상한, slot/FIFO blocker가 남는다.
lease ID, 경로, owner command는 표시하지 않는다. 이 진단은 owner refusal을 설명할
뿐 reserve를 낮추거나 다른 작업을 중단시키는 권한을 주지 않는다.

## 메모리 피드백과 실제 작업 관측 — 2026-11-03

기존 `ops loop`에 `scripts/ops_memory_loop.py`를 연결했다. 별도의 scheduler나 MCP를 추가하지 않는다. `memory_loop.enabled=true`와 명시적인 대상 등록이 있어야 작동한다. 커널 회수 판단은 모니터링 UI의 HTTP 정상 여부에 의존하지 않는다. UI 장애는 DEGRADED로 표시하고 요청 라우팅은 보류하지만, fresh native 관측·cgroup 보호 조건을 통과한 회수 경로는 독립적으로 판단한다. 현재 native admission의 유효 headroom이 충분하면 `ADMISSION_MEMORY_HEALTHY`로 HOLD하며, 캐시 추정량을 예약 가능 RAM에 다시 더하지 않는다. native owner가 cache credit를 사용하더라도 그 계산과 한도를 변경하지 않는다.

```bash
omc ops memory feedback-step --config .local/ops/config.json --state .local/ops/memory-feedback-shadow.json
# 같은 검토된 정책으로 한 단계만 적용. --apply가 없으면 커널에 쓰지 않는다.
omc ops memory feedback-step --config .local/ops/config.json --state .local/ops/memory-feedback-run.json --apply
omc ops loop --config .local/ops/config.json --state .local/ops/controller.json --steps 120 --interval 30 --apply
systemctl --user status omc-ops-controller.service
```

정적 `memory_targets` 또는 `memory_loop.managed_projects`에 선택한 project ID·job label만 대상이 된다. managed 대상은 native lease, 실제 child PID, `omc-managed-<lease-id>.scope`, boot ID·inode를 함께 대조한다. 다른 프로젝트나 단지 이름이 비슷한 프로세스를 선택하지 않는다. 정적 대상의 `expires_at_epoch`가 지나면 사용하지 않으며 임의로 새 cgroup에 재결속하지 않는다.

회수량은 대상의 허용 상한, 깨끗한 inactive file 추정, 보호량, 실제 부족량과 PSI를 고려해 제한한다. 같은 대상의 직접 `reclaim`과 피드백 호출은 공통 잠금을 쓴다. 실행 의도와 요청 예산을 먼저 저장하고 기존 `ops.reclaim`의 `swappiness=0` 경로를 호출한다. 직후와 다음 관측의 PSI·refault·OOM·swap 증가·보호량 위반을 확인한다. 응답 유실이나 APPLYING 상태의 재시작은 재실행하지 않고 `STOPPED_UNCERTAIN`으로 남긴다.

한 상태 파일의 최대 요청은 32회·합계 2GiB이며 각 요청은 기존 256MiB 상한보다 작거나 같다. 실제 등록값이 더 작으면 그 값을 따른다. cooldown은 30–300초이고, 세 번 효과가 없거나 압박 상태에서 가능한 대상이 없으면 중단한다. 관측된 file/current 감소는 동시 작업의 영향을 받으므로 인과적 절감량이라고 주장하지 않는다. 건강한 상태의 HOLD도 정상 결과다.

기존 controller 서비스는 RAM 128MiB·CPU 25%·최대 1시간·자동 재시작 없음의 경계를 유지한다. `memory_loop` 또는 routing이 구성됐을 때만 실행 대상으로 판단한다. controller 상태의 OBSERVED는 검사기가 돌아간다는 뜻이다. 별도 `imports` 등록의 `import_progress`는 FRESH/IN_PROGRESS/WAITING/GAPS/BLOCKED로 실제 수집 작업의 상태를 구분하며, 모니터링 endpoint가 정상이라고 수집도 완료됐다고 표시하지 않는다.

이번 확인에서는 기존 등록된 모니터링 cgroup에 1MiB를 요청해 current가 14,323,712→13,205,504 bytes로 관측됐다. 이는 작은 native 호출·readback 확인이며 전체 시스템 RAM 복구나 tail latency 개선 시험이 아니다. 실제 메모리 루프는 native headroom이 충분한 상태에서 요청 0회로 HOLD했다. 사용자 daemon의 cold file cache 대상은 한 시간 만료·요청당 16MiB·낮은 우선순위로 제한하고, OMC의 native 수집 worker는 별도 lease 확인과 요청당 64MiB 상한으로 선택한다. 메모리 한도·swap 한도·기존 admission 조건은 변경하지 않았다.

실제 DGX 관측의 두 endpoint는 서로 다른 model root를 보고했으므로 동일 replica 풀로 등록하지 않았다. 실제 HAProxy 프로토콜 검사는 기존 격리된 HTTP fixture에서 수행하며, production 모델 트래픽 분산의 성능 증거로 확대하지 않는다.


수정된 메모리 경로는 상태 파일이 달라도 checkout 공통 coordinator 잠금으로 중복 적용 루프를 거절한다. 같은 coordinator 안의 직접 actuator 호출은 그 소유 문맥을 재사용하고, cgroup별 잠금도 유지한다. 별도 수동 적용은 기존 controller를 먼저 중지한 뒤 한다. dry-run은 커널 효과를 만들지 않는다.

첫 회차에서 등록 만료 뒤 가능한 캐시가 없다는 관측이 세 번 누적되어 실제로 STOPPED_NO_PROGRESS가 됐다. 이때 actions/requested_bytes는 0이었다. 같은 boot ID·inode·쓰기 가능 여부와 낮은 PSI를 재확인한 뒤, 원래 중단 상태를 보존하고 `memory_loop.state_path`로 새 검토 회차를 선택했다. 이전에 소비한 요청·횟수는 새 상태로 이월한다. 만료를 자동 연장하거나 불확실한 APPLYING 결과를 지워 재실행하는 기능은 없다. 새 회차도 대상별 한 시간 만료와 기존 controller의 한 시간 수명을 유지한다.

### 중단된 작업의 조회 — 2026-11-05

`omc ops inspect --config .local/ops/config.json`은 endpoint 건강과 별도로
`import_progress` 및 `memory_feedback`을 반환한다. 수집 실패·오래된 결과는
과거 `COMPLETED_WITH_VISIBLE_GAPS`보다 우선하여 `BLOCKED`로 표시한다.
여러 수집 중 하나가 실패하면 다른 수집의 실행·대기 상태로 그 실패를 가리지 않는다.
원천별 원인과 실제 진행 여부는 기존 `imports`에 그대로 남는다.

메모리 조회는 명시된 `memory_loop.state_path`의 기존 상태만 읽으며 파일·잠금·커널을
변경하지 않는다. 등록이 없으면 `STATE_NOT_REGISTERED`, 파일 누락·잘못된 형식·시각은
`UNAVAILABLE`이다. 원래 `record_status`, 판단 이유, 요청 횟수·바이트와 정책 일치 여부를
반환한다. 600초가 지난 관측은 `freshness=STALE`이며, 중단 상태와 미확정 `APPLYING`은
그대로 표시한다. 이 시간은 조회용 기준이며 실행 admission의 TTL이 아니다.
최근 `OBSERVED`도 프로세스 생존·상시 가동의 증명은 아니다. 정책이 달라진 비종료 관측은
`POLICY_CHANGED`로 표시하며, 조회로 중단 상태를 초기화하거나 실행을 재개하지 않는다.

이번 실조회에서는 endpoint 8개가 정상이지만 AILAB은 `Project managed-storage cap reached`로
`BLOCKED`, 선택된 메모리 회차는 `STOPPED_NO_PROGRESS`와 `STALE`였다. 이 회차의 기존 요청은
1회·16MiB로 보존돼 있다. 후속 운영 복구에는 수집 저장공간의 owner 계약과 메모리 대상의
현재 유효성을 각각 확인해야 한다. 이번 변경은 상태 판독을 보완하며 두 작업의 복구 완료를 뜻하지 않는다.
회귀 명령은 `python3 -m unittest tests.test_ops_health tests.test_ops_memory_loop tests.test_ops tests.test_ailab_runtime`이다.

### 운영 복구 — 2026-11-06

사용자의 실제 운영 복구 요청으로 기존 두 실행 경로를 재개했다. 메모리 대상의 boot ID·inode·
쓰기 가능 여부와 PSI를 다시 확인하고, 만료 등록을 이번 한 시간 회차에 한해 갱신했다.
기존 등록 `omc-ops-node`도 선택했으며 보호량·요청당 상한·전체 예산은 유지했다.
중단된 원래 상태와 설정 복구본을 보존하고 기존 1회·16MiB 사용량을 새 상태에 이월했다.
00:37:29 UTC에 기존 `omc-ops-controller.service`를 재기동했고, 새 설정 digest를 읽은
연속 관측과 `ADMISSION_MEMORY_HEALTHY` 대기를 확인했다. 새 회수 요청은 없었다.
서비스의 1시간 수명·RAM 128MiB·CPU 25%·TasksMax 96·자동 재시작 없음은 유지한다.

AILAB의 원인은 128GiB 프로젝트 한도 아래 보관량 132,068,085,760 bytes와 최소 8GiB
예약의 합이었다. [증분 회차 예산](AILAB_IMPORT.md#보관량-변화에-대한-다음-회차-계획--2026-11-03)을
4GiB까지 줄이도록 고치고 DB·작업 트리 배분도 조정했다. 원본 자료·상한·다른 프로젝트는
변경하지 않았다. 기존 `run_ailab_sync.py --resume`이 같은 admission 원장을 통해 대기한 뒤
작업 `d4f52d290d634fe29669b8457d234349`를 실행했다. 실제 작업의 RAM 2GiB·swap 0·
TasksMax 512·2시간 제한을 확인했고, 현재 214개 저장소 갱신이 진행 중이다.
전체 회차 성공·최종 native 용량 확인과 자료 누락 해소는 아직 완료로 처리하지 않았다.
비공개 `.local/ailab/recovery-20261106.log`와 기존 admission/automation 상태가 진행 근거다.

첫 메모리 회차는 01:37:29 UTC에 원래 `RuntimeMaxSec=1h`로 종료됐다(`Result=timeout`).
미확정 intent·후속 검사 대기가 없고 예산이 남아 있음을 확인한 뒤, 01:38:40 UTC에 같은
서비스를 한 회차 더 시작했다. 만료된 두 정적 대상은 갱신하지 않았다. 당시 유효 대상은
위의 실제 OMC 수집 lease 하나였으며 기존 1회·16MiB 사용량과 전체 상한을 유지했다.

01:53 UTC의 완전한 프로젝트 용량 관측은 135,372,697,600 bytes(약 126.1GiB)다.
128GiB 한도 아래 약 1.9GiB만 남으므로 다음 최소 4GiB 회차는 들어가지 않는다.
원본을 보존하는 지속 갱신을 위해 OMC에만 192GiB를 배정하는 변경안을 준비했다.
ORCA_SETTING의 소유 실행기 검사 100개와 OMC 관련 검사 90개가 통과했고, 후보 launcher의
실제 `jobs` 읽기도 검증했다. 기본·다른 프로젝트 cap, 회차 성장량, RAM·동시성·볼륨 검사는 유지한다.
정책안은 비공개 `.local/ops/storage-cap-proposal-20261106/project-storage-policy.proposed.json`,
후보 실행기는 그 옆 `candidate/`에 있다. 이 시점에는 한도 확대 결정을 기다렸으며,
이후 승인·설치는 아래 기록을 따른다.

수집 회차는 02:07:30 UTC에 **exit 125**로 끝났다. NFS client의 전체 `du`가 90초 제한을
넘었고 자기 worker를 잠시 멈춘 뒤의 완전 재측정도 시간 초과했다. 원래 요청·실패 receipt와
확보 자료는 보존한다. Git 이력 212개+빈 저장소 2개, 메타데이터 214개, 부가 자료 213개+부분
완료 1개, DB 46개 수집은 끝났으며 작업 사본·DB 522개 재검증은 통과했다. 전체 보관본 검증은
중단됐으므로 회차 성공이나 전체 자료 검증 완료로 보고하지 않는다. bulk의 RUNNING은 중단 때
남은 상태이고, admission의 FAILED와 native 종료 코드가 현재 실행의 종결 근거다.

실제 중단 원인에는 기존 native NAS 측 용량 조회를 OMC의 정확한 project key에도 연결했다.
기존 HOH 등록을 유지하는 v2 allowlist이며 volume·NFS squash UID/GID·경로·inode·전체 결과와
90초 제한 검사는 유지한다. OMC 전체 측정은 56.543초에 135,372,697,600 bytes를 반환했다.
설치된 NFS 보완 launcher는 `052de2d4718c825077a524409f45fa03f406c5c43000dc9cf362d7e1aeba8d4e`,
core는 기존 `ed02202b...` 그대로이며 cap 정책을 추가하지 않았다. wrapper 복구본은 owner의
private `repairs/20261106-omc-native-counter/`다. 한도 확대 후보에는 이 보완도 포함했다.

메모리 제어기는 이후 회수 가능한 등록 캐시가 없는 압박 관측 세 번으로
`STOPPED_NO_PROGRESS`에 도달했다. 사용량은 여전히 1회·16MiB이며 다른 세션을 회수 대상에
추가하지 않았다. 수집 timer는 예산 결정 전 같은 거절을 반복하지 않도록 일시 정지했다
(enabled 등록은 보존). 한도 결정 후 기존 `--resume`·timer와 유효한 대상의 메모리 회차를
재개하고, 최종 native 완료 및 전체 검증을 다시 확인해야 한다.

설치 후 64MiB 성장·128MiB RAM의 작은 관리 실행으로 시작/종료 경로를 검증하려 했으나,
기존 대기열과 12GiB 미만의 native memory headroom 때문에 120초 대기가 만료되어 실행 전에
거절됐다. 이 검사를 성공으로 집계하지 않는다. 관측된 native 전체 count와 설치 판본의
`jobs` 읽기는 통과했고, 회귀는 실행기 102개·OMC 90개다. OMC의 미해제 lease나 대기 요청은
남지 않았다. 지속 복구는 192GiB 배정 결정, native 자원 admission, 재개 회차의 최종 완료가 남아 있다.

### 승인된 보관 한도 적용 — 2026-11-06 11:20 UTC

사용자는 직전의 OMC 전용 128→192GiB 배정안에 “ㅇㅇ 그렇게 해줄수 있냐 ㅇㅇ?”라고
승인했다(`USER_PRIMARY`, 이 대화). 다음은 그 결정을 적용한 AI 운영 관측이다.
준비한 launcher `f0a948f81fa704be242d6de2c12e60c13b344a91eba74476bfcb2986cf9b8034`와
owner/base digest에 결속된 project storage policy를 설치했다. 실제 `jobs`에서 OMC
206,158,430,208 bytes, 기본 137,438,953,472 bytes와 동시성 4를 확인했다.
base config·RAM reserve·작업 RAM·회차 성장 상한은 변경하지 않았다.
원래 wrapper는 owner의 private `repairs/20261106-omc-192g/`에 보존한다.

다음 계획이 새 한도를 읽어 12GiB 갱신 예산을 선택하고 저장 여유 검사를 통과했다.
당시 native RAM 여유는 약 11.4GiB로 12GiB 기준보다 작아 실행 대기 상태였다.
OMC 모니터링 서비스의 cold cache 추정 합계는 약 27MiB라 이 부족량을 해소하지 못한다.
기존 사용자 daemon의 보호량·회수 상한이나 다른 세션은 바꾸지 않았다.
직접 실행한 대기 요청을 자기 감독 프로세스만 정상 취소한 뒤 기존
`omc-ailab-import.service`와 timer로 대기·후속 실행을 넘겼다.

이전 대용량 검증의 중복 읽기도 보완했다. `verify_retained_archive`는 tar를 앞으로 한 번만
읽으며 전체 archive SHA-256과 각 멤버의 해시·크기를 함께 확인한다. tar 끝 뒤 padding도
전체 해시에 포함하고, 중복·unsafe·link 멤버 및 읽는 도중의 파일 교체를 거절한다.
매 bounded read에서 deadline을 검사하며 원본을 변경하지 않는다. 정확히 한 번의 전체 읽기,
padding 손상, 멤버 손상·중복·truncation·교체·deadline·실패 시 해시량 회귀를 포함한 관련 검사 55개가 통과했다.
단위 검사는 실제 수집 회차의 완료 증거와 구분한다.

### RAM 대기와 NFS 경합 복구 — 2026-11-07

기존 호스트 예산 관리기에 명시적인 `--cache-reclaim-bytes` 경로를 추가했다. 고정된
Proxmox `/sys/fs/cgroup/lxc`만 대상으로 boot ID·inode·설치된 VM/LXC 예산을 확인하고,
회수 가능 cold file 추정량과 보호량 위에서 `memory.reclaim`에 `swappiness=0`을 전달한다.
한 요청은 최대 256MiB, 같은 복구 상태는 최대 8회·2GiB이며 30초 cooldown을 둔다.
의도를 먼저 fsync하고, 응답 유실·APPLYING 재시작은 STOPPED_UNCERTAIN으로 막는다.
PSI·보호량·swap·refault·OOM/low 사건 증가를 검사한다. 기존 budget timer와 같은 owner lock을
사용하고 기본 timer 호출은 캐시를 회수하지 않는다. RAM/swap 한도·admission reserve는 유지했다.
[커널 계약](https://www.kernel.org/doc/html/latest/admin-guide/cgroup-v2.html#memory)에 따라
요청량과 관측된 감소량은 구분한다. 이 명령은 호스트 소유자의 제한된 복구 작업이며
다른 호스트의 권한이나 무제한 자동 회수 기능이 아니다.

호스트 회귀 17개를 통과한 뒤 owner script/one-shot unit을 설치했다. 원본은 host의
`/var/lib/omc-memory-budget/repairs/20261107-cache-recovery/`에 보존한다. 256MiB 요청 1회가
acknowledge됐고 current 감소 374,063,104 bytes가 관측됐다. 즉시 guard 위반은 없었으나
후속 관측의 swap 증가로 STOPPED_GUARD가 되어 추가 요청은 실행하지 않았다.
그 뒤의 새 관측에서 native 여유가 약 14GiB로 회복됐고 수집이 실제 admission됐다.
이 전체 변화를 단일 요청의 인과적 절감량으로 주장하지 않는다.

첫 회차 `a6be44feb12940ad94c117358166cfa0`는 임시 `verification.json.writing`이 사라지는
측정 경합 때문에 exit 125로 끝났다. native `/usr/bin/du:` 접두사를 core의
`du:` 전용 ENOENT 판별기가 인식하지 못한 원인을 확인했다. 알려진 실행 파일 접두사만
분류용으로 정규화하고 원래 진단은 유지하도록 수정했다. 혼합 권한·I/O 오류는 계속 실패하며
부분 합계를 사용하지 않는다. 회귀 103개 통과 후 launcher
`4046d6e8f3612f35857512e0a16802f6abd6cf92fba33ab74f2c4719c65f6356`를 설치했다.
192GiB 정책과 기존 core는 그대로이며 wrapper 복구본은 owner private
`repairs/20261107-omc-nfs-churn/`에 있다. 진행 중이던 구판 자기 회차는 정상 중지하고
미해제 lease가 없음을 확인한 후 `25e33538196d43afb04372cf88e48b06`으로 재개했다.

현재 실물 원본 위치가 미해결인 17개 M6 자산은 AIR VISION의 `M6_PROVENANCE_ROOT`를
참조한다. 소유 문서는 실제 개인 경로를 숨겼고 해당 환경 변수는 process/user/machine
모두 미설정이었다. 기존 Dell main-checkout 사본 경로와 등록된 AIR P833 하위 후보에서도
찾지 못했다. 원본의 실제 경로를 사용자에게 요청했으며 추측한 경로나 새 해시로 대체하지 않는다.

### 수집 회차 정상 종료와 남은 범위 — 2026-11-07

회차 `25e33538196d43afb04372cf88e48b06`은 11:01:37 UTC에 native exit 0으로
정상 종료했다. 수집기 상태는 `COMPLETED_WITH_VISIBLE_GAPS`이며 Git 저장소 214개와
빈 저장소 2개, 메타데이터·부가 자료 수집 및 작업 트리·DB 사본 551개 재검증을 마쳤다.
약 11.3GB Git pack의 전체 fsck가 내부 15분 제한에 걸린 한 항목은 제한을 30분으로
조정한 뒤 같은 수집 서명의 실패 항목만 다시 검사했다. 재검사
`89097ef39d4c4599a8059c55ef9d6dd1`은 11:14:36 UTC에 Git 214개 검증을 마쳤고,
최종 오류는 위 M6 원본 경로 17개뿐이었다. 남은 오류 때문에 재검사 exit 1과
`snapshot_ready=false`는 그대로 유지한다. 자동 갱신은 `FRESH`이고 기존 timer를 재개했다.

별도 coverage 점검에서 `urazi-research-mongo`의 인증 누락을 확인했다. 현재 소유자의
보호된 URI 파일을 소스 안에서만 사용하는 어댑터와 비밀 없는 설정 경로를 등록했다.
실제 읽기 전용 목록 조회가 성공했고 새 census는 서비스 9개 모두 가용으로 관측했다.
native `5eeb55a0ec7c4eb685ebe3d2e6f942d3`에서 DB·객체 저장소 사본 47개,
813,755,927 bytes를 실패 없이 확보했다. 12:25:07 UTC에는 작업 트리·DB 사본 552개,
Git ref 509개, 9,813,067,287 bytes의 재검증이 오류 없이 끝났다. 그래프 36,072 triples의
SHACL과 현재 상태 일치 검사도 통과했다. native 최종 용량 검사 후 12:25:38 UTC에
exit 0으로 종료했고 자기 lease·대기 요청은 남지 않았다. `database_gaps`·`worktree_gaps`는 모두 빈 목록이다.
최종 coverage는 M6 자산 17개만 미해결이며 `snapshot_ready`·`operational_ready`는
아직 false다. 등록된 상태 점검 endpoint 8개는 HEALTHY, 자동 갱신은 FRESH다.
별도의 캐시 feedback은 회수 가능한 등록 캐시가 없어 `STOPPED_NO_PROGRESS`에 머물며,
이를 실행 중이라고 표시하지 않는다. native RAM admission과 호스트 예산 제한은 유지한다.

캐시 회수의 후속 swap/PSI-only 중단은 정확한 상태 SHA와 30초 안정 관측을 요구하는
명시적 owner review로만 재검토한다. 미응답 intent·OOM·보호 사건·무진행 중단은 해제하지
않으며 사용한 예산도 초기화하지 않는다. 12:17 UTC 관측상 누적 4회·1GiB 요청이
acknowledge됐고 각 즉시 guard 위반은 없었다. 동시 작업이 있어 관측 감소량을 단일 요청의
인과적 절감량으로 해석하지 않는다. 호스트 회귀 23개가 통과했다.

### M6 원본 경로 연결 — 2026-11-07

사용자의 후속 복구 요청에 따라 최신 소유 문서와 AIR VISION의 작업 디렉터리를
대조했다. M6 이슈 내보내기 폴더에서 선언된 17개 파일, 34,284,662 bytes를 찾았고
각 크기·SHA-256이 locator 판본 `a1067ab4bbf8bcc0315f69161ac11cb7df3b64aa`와 모두
일치했다. 실제 경로와 전체 파일 관측은 비공개 `.local/ailab/m6-source-observation-20261107.json`에
보존한다. 원본·계정·회사 환경변수는 변경하지 않았다.

비공개 OMC 설정에 locator의 `air_vision`과 기존 SSH 별칭 `air-vision`의 연결, 정확한
데이터 루트와 `M6_PROVENANCE_ROOT` 값을 등록했다. 기존 P833 경로와 다른 호스트 설정은
보존한다. 설정 이전본은 `.local/ailab/config.before-m6-binding-20261107.json`이다.
17개 경로가 실제 수집기의 `RESOLVED`로 판정되는 것을 확인하고 기존 자동 수집 실행기의
`--resume`으로 회차 `a2335c1fe70140818827122e3309b944`를 시작했다.

### 등록된 수집·보관·복원 범위 복구 완료 — 2026-11-08

01:17:48 UTC에 전체 보관본 검증이 `VERIFIED`, 오류 0건으로 끝났다. Git 214개,
메타데이터 1,296개, 소스 파일 7,762개, 등록 자료 170개·데이터 파일 38,936건,
LFS 7개와 고정 의존성 30개를 확인했고 실제 해시량은 65,024,512,427 bytes다.
작업 사본·DB 554개, Git ref 511개, 9,815,133,450 bytes의 별도 재검증도 통과했다.
DB·객체 저장소 47개 수집과 그래프 36,124 triples의 SHACL·현재 상태 일치 검사가
성공했다. 회차는 `COLLECTION_READY`이며 native 최종 검사 후 01:18:40 UTC에 exit 0으로 종료했다.

M6 17개, 34,284,662 bytes를 새로운 관리 artifact 디렉터리로 실제 복원했다.
각 출력 파일을 다시 읽어 원래 선언 SHA-256·크기와 대조한 결과도 모두 일치했다.
복원 실행 `ecdf926bdb58418a809a7007bd959117`은 64MiB 성장·256MiB RAM·swap 0
조건으로 01:19:43 UTC에 native exit 0으로 끝났다. 상세 영수증은 해당 실행의
`artifacts/m6-restore-receipt.json`, 로그는 비공개 `.local/ailab/m6-restore-20261108.log`다.

최종 live coverage의 `snapshot_ready=true`, `operational_ready=true`와 모든 범위별
검사를 확인했다. 미해결 자료·작업 트리·DB 누락·검증 오류는 모두 0건이다.
`ops inspect`는 `FRESH`, 등록 endpoint 8개는 HEALTHY이고 자동 갱신 timer는
active/enabled다. 다음 예정은 07:18:21 UTC이며 자기 lease·대기 요청은 남지 않았다.
이 완료는 [명시된 AILAB 범위](AILAB_IMPORT.md#완료-범위)의 수집·보관·복원에 해당한다.
별도 캐시 회수 feedback의 `STOPPED_NO_PROGRESS` 기록과 기존 자원 한도는 유지한다.

## 등록 자료의 자동 계층 소비와 감독

`memory artifact-index`는 설치 manifest의 upstream-pinned archive를 실제로
읽어 member inventory와 파일 payload hash를 계산한다. 원본을 추출하거나
실행하지 않는다. 적재 가능한 작은 객체는 bounded RAM, 큰 객체는 기존
`memory_tier`의 검증된 NAS blocks로 소비하며 source UID/URI/SHA와 역할을
보존한다. NAS 소비 후 payload를 반환하고 native 최종 accounting을 별도로
확인한다. 현재 지원 형식은 gzip tar와 Netdata makeself gzip tar다.

```sh
# 명시적 관리 실행 안에서 소비자만 사용하기
proxmox-scratch run omc-memory-artifact-index --timeout 900 --max-bytes 1073741824 --ram-bytes 134217728 -- python3 cli.py ops memory artifact-index --tool netdata

# 기존 ops 감독기에 등록하고 의미가 같은 key의 중복 제출을 막기
python3 cli.py ops memory work-init --config .local/ops/config.json --tool netdata --tool node-exporter
python3 cli.py ops memory work-submit --config .local/ops/config.json --tool netdata --key MY_UNIQUE_REQUEST
python3 cli.py ops memory work-status --config .local/ops/config.json
```

`work-init`은 허용 도구 목록을 명시적으로 등록/갱신한다. 기존 상태 신원·한도와
feedback을 보존하며 사라진 상태를 초기화하지 않는다. 지원 요청은 최대 64개다.
`work-submit`은 실행 의도만 기록한다. 자원 원장은 추가하지 않는다. 기존
ORCA_SETTING runner가 RAM·공간·FIFO·scope 종료와 반납을 계속 맡는다.
OMC는 stable systemd unit, native lease/완료 receipt, worker handoff와 실제
결과를 대조한다. 응답 유실·재기동·UNKNOWN에서 새 native 실행을 중복 제출하지 않는다.

감독기는 128MiB/swap 0/CPU 25%, 한 회차 최대 1시간이다. 등록된 memory-work
timer가 다음 bounded 관측 회차를 시작하며 요청·feedback·kernel actuator
budget은 디스크 상태로 이어진다. 멈춘 reclaim component는 그대로 HOLD하고,
자료 작업은 자신의 fresh native admission을 받아 실행한다. 이 연결은 다른
서비스나 사용자 세션의 한도를 변경하지 않는다.

```sh
python3 deploy/configure_ops_stack.py --controller-only --start
systemctl --user show omc-ops-controller.service omc-ops-controller.timer --property=ActiveState,MainPID,RuntimeMaxUSec,MemoryMax
# 한 단계 관측; 실제 진행은 --apply를 명시하거나 등록 감독기가 수행한다.
python3 cli.py ops memory work-step --config .local/ops/config.json
```

자료 worker RAM은 128MiB다. 32MiB 이하 객체는 크기에 맞는 RAM cache를,
그보다 큰 객체는 4MiB RAM cache와 NAS blocks를 선택한다. growth 요청도
원본 크기와 metadata 여유에서 계산한다. 검증된 결과만 다음 요청의 policy
revision에 반영한다. 큰 block 후보는 같은 RAM 한도 내에서 비교하고, 이득이
없거나 반복 회귀가 관측되면 되돌리며 cooldown을 적용한다. 공유 filesystem의
한두 관측을 일반 인과 성능이나 HSWM W 학습으로 표현하지 않는다.

`memory_supervision`은 구현/등록 판본과 supervisor gap을 추적한다. 실제
owner의 `resource_broker.py health --since UTC_TIMESTAMP`가 그 이후의
dev-01/PVE/DGX 관측을 기존 원장에서 읽는다. 24시간, 최신 sample, 90초 이하
간격, boot/namespace/counter 연속성이 함께 필요하다. 이전 구현의 오래된
관측은 새 구현의 시간을 채우지 않는다. 관측 scope는 OS-visible counters와
CT307이며 전체 물리 머신 또는 모든 workload의 무OOM 보장이 아니다.

2026-11-11 후속에서는 선택된 native admission wrapper·불변 실행 파일·기본 설정·
정적 admission policy 해시도 관측 판본에 포함했다. lease나 순간 RAM 값은 판본에
포함하지 않는다. owner의 성공 표시는 요청한 시작 시각, 최신 시각, 실제 24시간
관측 범위, 90초 이하 간격, 표본 수, 세 host의 boot/namespace, OOM 변화 0을
함께 확인한 경우만 수용한다. 판본 교체 전 관측과 OOM 이력은 보존하며, 기존
feedback의 실행 횟수·요청량 예산은 초기화하지 않는다.
구형 `/usr/local/bin` 실행 경로도 같은 owner runner로 연결했고, 시스템 진입 파일의
해시도 관측 판본에 포함한다. 기존 정기 작업의 더 작은 서비스 RAM 상한은 유지한다.

### 작업 RAM 예약과 OMC 선택의 일치 — 2026-11-11

ORCA_SETTING owner가 기존 admission lock 아래에서 실행 전 RAM 상한을 예약한다.
OMC `launch`는 native `ram_admission.maximum_request_bytes`를 읽어 같은 예약량과
보호 여유로 후보를 판정한다. 이미 실행 중인 작업의 선언 RAM, 아직 자식을 시작하지
않은 예약도 합산한다. 여유가 부족한 후보는 선택 대상에서 빠지고 기존 다른 노드
선택 경로를 따른다. 실행 순간에는 native owner가 다시 원자적으로 입장을 결정한다.
이는 물리 RAM 선할당이나 인터넷 대역폭 통합을 뜻하지 않는다.

직접 실행과 OMC 경로의 불일치 A4/A5는 이 변경의 회귀 검사로 닫는다.
dev-01 owner의 12GiB 보호 여유·4개 slot·작업별 128MiB–8GiB 한도는 유지한다.
선택된 v2 policy는 구판 실행기의 신규 입장을 거절하며 기존 실행 중인 작업은
그대로 끝나게 한다. RAM 및 실제 커널 scope 검증·전환·이전 관측 근거는
`.local/ops/ram-admission-20261111/result.json`에 연결한다.
native 배포·되돌림 계약은
[owner 문서](../../ORCA_SETTING/docs/STORAGE_GUARD.md#aggregate-ram-admission)를 따른다.

현재 결과와 남은 KV 운영 소비자·장애 수용은
[메모리 계층 진행 기록](MEMORY_TIER_IMPLEMENTATION.md)을 따른다.

### KV 작업 등록과 공개 논문 소비자 — 실물 수용 진행 중

새 native 판을 관리 실행으로 빌드/검사한 뒤 `deploy/configure_kv_registry.py
--apply`가 정적 registry 계약으로 한 번 전환한다. 실제 owner의 queued/active
작업이 있으면 전환을 거절한다. 이후 `deploy/install_kv_tier.py
--operation-id HEX32 --apply`는 정지 container·고정 unit·작업별 등록만 준비한다.
공통 resource policy와 native endpoint bytes를 바꾸지 않으며 모델 시작은
기존 owner 예약 뒤 signed native start만 수행한다. operation은 단일 사용이다.

`scripts/kv_document_inputs.py --operation-id HEX32 --mode baseline --output PATH`
는 기존 공개 PDF 네 편의 SHA를 검사한 문서 데이터 입력을 만든다. disk mode도
같은 원문을 사용한다. `omc-kv-document-review/v1`은 원문별 두 질문의 요약과
근거 인용을 처리한다. 모델은 주어진 원문 구간 ID를 선택하고 코드가 실제
원문에서 인용을 추출한다. source UID/URI/SHA와 유니코드 offset 결속을 검증한다. 모델의 요약은 SECONDARY_AI이고
의미적/과학적 정확성을 자동 인증하지 않는다. artifact/문서 소비자는 서로 다른
계약이며, KV 입력은 실제 MTD owner의 허용 input root 아래에 보관한다.

현행 판은 실제 baseline/disk 비교와 선택된 disk 후속 요청까지 성공했다.
두 모드의 원문 연결·prompt/response hash가 각각 8/8 일치했으며, 반복 TTFT
중앙값은 이번 표본에서 278.68→85.97ms였다. 후속 disk 요청도 약 86.06ms와
원문 연결 8/8을 확인했다. 모두 native 예약 및 private KV를 반납했다.
24시간 연속 관측은 별도 수용 조건으로 남아 있다. 상세 IDs·실패 이력·현재
관측 창은 메모리 계층 진행 기록을 따른다.

정적 registry를 배포한 뒤 기존 ops loop에서 다음 계약을 사용한다.

```sh
python3 cli.py ops memory kv-init --config .local/ops/config.json
python3 cli.py ops memory kv-submit --config .local/ops/config.json --key MY_UNIQUE_REVIEW
python3 cli.py ops memory kv-status --config .local/ops/config.json
# 읽기 전용 1단계. 실제 감독기는 기존 controller가 담당한다.
python3 cli.py ops memory kv-step --config .local/ops/config.json
```

KV 요청은 최대 16개이며 stable preparation unit과 owner idempotency key를 쓴다.
준비는 기존 native storage admission, 모델 시작·반납은 기존 owner opt-in
dispatcher가 수행한다. 첫 source/release family는 baseline/disk를 비교한다.
검증된 인용 수가 줄지 않고 반복 질문 TTFT 중앙값이 5% 이상 개선된 경우 다음
요청이 disk를 선택한다. cooldown과 반복 회귀 rollback도 같은 피드백에 남긴다.
이는 공유 GPU의 제한된 관측 정책이며 인과적 성능 증명이나 HSWM W 학습이 아니다.

작업이 terminal이면 같은 ops component가 별도 native retirement를 요청한다.
owner job·native lease·model/proxy 종료를 모두 확인하고 자기 operation의
container/unit/private cache/active registry만 제거한다. 강제 종료는 없다.
원본 weights와 결과는 보존하고 공통 policy/native-endpoints는 바꾸지 않는다.
정리 실패와 응답 유실은 별도 상태로 유지하며 완료로 덮지 않는다.

일반 자료 consumer는 같은 native allocation에서 child를 최대 두 번 실행한다.
live lease·cgroup 한도·OOM 신원을 재확인하고 SIGKILL/SIGSEGV 또는 지정된
transient I/O만 한 번 재시도한다. SIGTERM, ENOSPC, 무결성 오류, 알 수 없는
종료 및 OOM은 재시도하지 않는다. 실제 128MiB Netdata 작업의 SIGKILL 후
160MiB 검증 재사용·전체 소비·반납과 격리된 `/dev/full` ENOSPC 처리를 확인했다.
공유 NAS 전체 장애 또는 물리 호스트 reboot를 시험한 것으로 확대하지 않는다.

## 캐시 회수 가능성 재관측과 재개 — 2026-11-08

HOH 브라우저 검증의 반복 대기를 점검한 결과, 기존 controller는 가동 중이지만
캐시 회수 상태는 약 22시간 전 `STOPPED_NO_PROGRESS`에 머물러 있었다. 실제 원인은
등록된 캐시 후보가 없는 압박 관측 세 번 뒤, 이후의 정상 headroom이나 새 managed
lease도 다시 관측하지 않는 종료 분기였다. 정적 대상 두 개의 만료는 별도로 유지한다.
수집·보관 작업 성공이나 controller `active`를 회수 기능의 현재 가동으로 해석하지 않는다.

`ops_memory_loop`는 이 **후보 부재로 멈춘 경우만** 기존 controller 안에서 다시 관측한다.
정책 digest가 같고, 현재 무효과 누적이 0이며, intent·후속 검사 대기가 없고,
기존 횟수·바이트 예산이 남아 있어야 한다. native owner의 fresh 관측에서 정상 admission
또는 같은 회수 후보가 연속 확인되고 기존 cooldown(운영값 60초)이 지나야 재개한다.
관측 간격이 cooldown 두 배를 넘거나 후보·압박 조건이 바뀌면 안정 관측을 새로 시작한다.
상태 하나의 자동 재개는 최대 8회이며, 32회·2GiB의 원래 효과 예산을 초기화하지 않는다.

재개한 단계는 `HOLD`만 반환한다. 실제 회수는 다음 정상 단계가 대상 권한·boot ID·inode·
live lease·PSI·보호량·fresh admission을 다시 확인한 뒤에만 할 수 있다. 만료 등록을
연장하거나 다른 작업을 자동 등록하지 않는다. 실제 회수 무효과, OOM/보호 조건 위반,
미확정 응답, 정책 변경, 예산 소진으로 멈춘 상태는 계속 잠긴다. dry-run은 재개하지 않는다.
`ops inspect`의 `memory_feedback.availability_recovery`가 `WAITING`·`OBSERVING`·
`REARMED`·`BLOCKED`를 구분하며, 원래 중단 이유와 사용 예산은 이력에 남긴다.

재현 검사는 아래 112개다. 새 반례는 후보 회복, 정상 admission, 관측 공백·압박 재발,
stale/foreign owner, 만료 등록, dry-run, 미확정·무효과·예산 중단의 보존을 포함한다.

```sh
python3 -m unittest tests.test_ops_memory_loop tests.test_ops_health -q
python3 -m unittest tests.test_ops tests.test_rebalance_memory tests.test_rebalance_observation -q
python3 -m unittest tests.test_ops_memory_observation tests.test_ops_memory_work -q
```

원래 source와 상태는 ignored `.local/ops/repairs/memory-availability-20261108/`에
보존했다. 기존 controller만 다시 로드했고 1시간·128MiB·swap 0·TasksMax 96과 timer를
유지했다. 등록된 자료/KV 작업에는 활성 요청이 없었고 별도 AILAB 수집과 사용자 세션은
중지하지 않았다. 구현 판본이 바뀌었으므로 24시간 수용 관측은 새 판본부터 다시 센다.
원복은 보존한 Python source를 복원하고 같은 controller만 다시 로드하되, 효과 예산과
실행 이력을 과거 state 사본으로 되감지 않는 순서다.

08:40:09 UTC에는 fresh 관측 간 61.78초의 조건 충족 뒤 실제 `REARMED`가 됐다.
08:43:16 UTC 재조회에서 feedback은 `OBSERVED/FRESH`, 기존 controller도 `OBSERVED`였고
native headroom은 14,023,380,992 bytes로 보호 기준 12,884,901,888 bytes를 넘었다.
원래 요청 1회·16MiB는 그대로이며 이번 재개가 추가 kernel reclaim을 수행한 것은 아니다.
정체된 HOH 브라우저 검증은 앞서 서버 CI 종료 후 입장했으며, 이 수정은 조건 회복 뒤에도
영구 중단되던 연결을 고친 것이다. 전체 물리 RAM 부족이나 모든 작업의 무대기를 보장하지 않는다.
