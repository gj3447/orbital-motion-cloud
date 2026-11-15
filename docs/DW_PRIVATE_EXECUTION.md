# DW private 실행 주체와 권한 중개기

2026-11-10 · SECONDARY_AI 구현/관측. 사용자의 “ㅇㅇ 그렇게 작업 쭉 해서 작업 진행해줘봐 ㄱㄱ”를
실행 계정 분리와 권한 중개기 구축으로 이어갔다. DW와 회사 METAHUMO의 권한을 합치지 않는다.

**전용 계정·서명 중개기·제한된 실행 진입점을 설치했고, 2026-11-10 09:44 UTC에
정상 작업→허용 서명→결과→철회·반납을 포함한 실물 수용 17개가 통과했다.**
적용 범위는 아래의 새 private 실행 경로다. 기존 대화 세션 전체의 계정 이관을 뜻하지 않는다.

## 현재 경계

| 주체 | 실제 UID/GID | 범위 |
|---|---|---|
| DW controller | UID 1000 | 정확한 입력과 프로그램을 선택하고 작업 준비·조회·철회. 현재의 신뢰된 관리 세션 |
| `omc-dw-vault` | UID 992 | 별도 Ed25519 키와 권한 상태. 일반 서명/키 읽기 API 없음 |
| 작업자 A `omc-dw-a` | UID 988 / GID 979 | 자기 작업의 봉인된 입력·프로그램과 제한된 IPC |
| 작업자 B `omc-dw-b` | UID 987 / GID 978 | A와 별도 OS 주체, 동일한 제한 |
| root launcher | UID 0의 고정 helper | 기존 managed scope를 확인하고 UID를 내린 뒤 sandbox 실행·관측·반납 |

작업자 계정은 nologin이며 privileged supplementary group이 없다. 현재 실행 중인 Codex/Claude
관리 세션을 새 UID로 이관하거나 종료하지 않았다. 따라서 **기존 UID 1000 관리 세션 사이의 격리까지
완료한 것은 아니다.** 새 `private` 경로에 맡긴 도구/프로그램에 적용되는 경계다.
LLM provider/API 자격 중개, 기존 SSH·실제 코인 키의 이관, 원격 TEE는 구현 범위에 포함하지 않았다.
새 서명키는 `omc-dw-task-ticket/1` 및 `omc-dw-execution-receipt/1` 전용이며 기존 지갑 키가 아니다.

입력/프로그램은 SHA-256과 함께 Linux sealed memfd로 전달한다. 중개기는 peer가 실제 controller인지
`SO_PEERCRED`로 확인한다. caller가 JSON에 쓴 UID·role은 권한이 되지 않는다. 작업 ID·입력/프로그램
hash·worker UID·원래 cgroup·boot ID·authority 코드 판·최대 120초 유효기간을 결속한다.
중개기 key를 작업자에게 넘기지 않고, 정해진 작업 명세만 서명한다. 완료/철회/만료된 capability는
재사용할 수 없다. 동일 ID·조건의 재호출은 기존 기록을 반환하고 작업이나 만료 시간을 갱신하지 않는다.

작업자는 별도 host UID와 mount/PID/network/user namespace를 사용한다. 홈·원본 저장소·키 보관소는
보이지 않고, 허용 입력·프로그램·authority socket만 연결한다. 환경은 PATH/LANG으로 다시 구성하고
bubblewrap이 설정하는 `PWD=/tmp`와 선택적인 `LC_CTYPE=C.UTF-8`만 추가 허용한다.
supplementary group·capability를 제거하며 NoNewPrivileges를 적용한다. worker가 접속한 실제 PID의
host UID와 namespace inode, NoNewPrivs/Seccomp/CapEff를 root launcher가 확인해야 실행 gate가 열린다.

LXC의 `/proc/sys`가 읽기 전용이라 Bubblewrap `--disable-userns`는 적용에 실패했다. 이 제약을
무시하지 않고 고정 x86-64 seccomp filter로 `unshare`/`setns`와 clone의 namespace flags를 거절한다.
clone3는 ENOSYS로 거절해 libc의 일반 clone fallback을 허용한다. x32/다른 syscall ABI는 거절한다.
이는 namespace 생성 제한이며 모든 syscall의 allowlist나 커널 취약점 방어를 뜻하지 않는다.
두 작업자에서 `unshare(0)`/`setns(-1,0)`의 EPERM을 실제로 확인했다.

## 사용

```sh
python3 cli.py private status
python3 cli.py private run sha256 --input docs/OMC_CONSTITUTION.md \
  --id dw-doc-001 --ttl 60 --wait-seconds 120
python3 cli.py private show dw-doc-001

# 사용자 지정 Python은 제한된 DW 작업자 안에서 실행한다.
# 프로그램은 DW_INPUT(bytes)을 받을 수 있고 표준 라이브러리를 사용할 수 있다.
python3 cli.py private run python --script analysis.py --input input.txt \
  --slot b --id dw-analysis-001 --ttl 60 --wait-seconds 120
python3 cli.py private revoke dw-analysis-001
python3 cli.py private recover dw-analysis-001
```

`run`은 기존 `proxmox-scratch`에 256MiB RAM/swap 0/32MiB disk-growth/작업 TTL+30초로 진입한다.
root helper도 같은 실제 cgroup에 속하고 128–512MiB memory.max·swap 0·PID 한도를 확인해야 한다.
단순히 이름이 비슷한 프로세스를 새 자원 원장에 등록하지 않는다. UID 전환 후에도 원래 scope 한도가
적용되며 기존 admission reserve를 낮추거나 다른 작업을 중지하지 않는다.
publisher의 exclusive lock과 실행기의 shared lock으로 코드 교체와 실행이 겹치지 않게 한다.

출력 본문은 기본 화면과 `show`에 나타나지 않는다. 권한·hash·서명·종료 metadata만 반환한다.
필요한 stdout은 `--output /absolute/private-directory/result`로 새 파일에 저장한다. 부모는 caller 소유
0700 local filesystem이어야 하고 결과는 0600이다. 공유 NFS로 `DW_ONLY` 출력을 쓰는 경로는 거절한다.
worker에는 일반 파일 조회나 키 조회 API가 없고, 결과 FD 회수도 controller에게만 허용한다.

지원 작업은 `sha256`, `gzip`, `python`이다. 입력 1MiB, 프로그램 256KiB, stdout+stderr 합계64KiB,
tmpfs 16MiB, 프로세스/파일 descriptor rlimit을 적용한다. `python`의 성공은 종료 코드·출력 bytes에
대한 관측이며 프로그램의 의미적 정답/유용성 검증이 아니다. 이 receipt를 자동 MHC 지급 근거로
등록하지 않았다. 현재 Jetson 비민감 시장은 기존 별도 경로를 유지한다.

중개기는 별도 resource allocator가 아니라 permission store다. 보관은 최대 64 job·64MiB이며
자동 삭제하지 않는다. 한 UID의 미확정 실행은 다음 작업으로 넘기지 않는다. 응답 유실 시 같은 ID의
상태를 읽고, `recover`는 원래 launcher가 사라졌고 해당 scope에 worker가 없음을 확인한 후에만
미완료 grant를 닫는다. 임의 작업을 새 ID로 자동 재시작하지 않는다.

## 설치와 소유

owner 구현은 `scripts/dw_protocol.py`, `dw_authority.py`, `dw_launcher.py`, `dw_worker.py`,
`dw_seccomp.py`, client는 `dw_private.py`다. `/etc/omc/dw-authority.json`과 설치 manifest는 root 소유이고,
runtime은 SHA-256으로 정한 `/usr/local/lib/omc-dw/<revision>/`에 둔다. signer key와 SQLite는
`/var/lib/omc-dw-authority/`의 UID 992·0700 영역에 있다. 공개키는 root 소유
`/etc/omc/dw-authority.pub`에 고정하고 client가 Ed25519 receipt를 검증한다.

설치는 `deploy/install_dw_authority.py`에 검토한 source hashes를 전달하는 root 작업이다. dev-01
직접 sudo와 Admin connector의 실행 tool은 이 세션에서 사용할 수 없어, 기존 등록된 Proxmox
owner의 `pct exec 307` 경로를 사용했다. 대상 machine-id hash가 로컬 dev-01과 같은지 먼저 확인했다.
기존 계정·키·외부 서비스는 인수하지 않는다. 전용 계정/파일이 예상과 다르면 설치를 거절한다.

Debian의 서명된 저장소에서 `bubblewrap 0.12.0-1~deb13u1` 한 패키지만 설치했고 다른 패키지는
업그레이드하지 않았다. setuid bubblewrap을 사용하지 않는다. 설치 manifest는 source/binary 판을 고정한다.
systemd socket/service는 이 authority 전용이다. 서비스는 UID 992, RAM128MiB·swap0·CPU25%·Tasks24,
NoNewPrivileges·ProtectSystem=strict·ProtectHome·PrivateDevices·AF_UNIX를 적용하며 restart loop는 없다.
sudoers는 UID1000 사용자의 고정 root helper 한 개만 허용한다. helper는 임의 명령/경로를 받지 않는다.

롤백은 실행 중인 자기 작업을 조회·철회·반납한 뒤 전용 socket/service를 중지하고, 해당 helper의
sudoers 항목과 현재 runtime pointer만 원래 판본으로 복구하는 순서다. 서명키·permission DB·입출력·
공개키와 과거 runtime 판은 지우거나 되감지 않는다. 다른 프로젝트 서비스와 데이터는 대상이 아니다.

## 관측과 남은 검증

- 권한·중복·철회·만료·서명/출력·코드 판·private metadata·출력 저장·seccomp ABI 검사 12개 통과.
- 실제 UID 988/987 및 UID1000에서 authority 개인키 읽기 거절.
- 실제 UID 988/987의 관리자 status API 거절.
- 두 작업자의 읽기 전용 호환성 probe에서 mount/net/PID/user namespace가 parent와 다르고,
  home/vault가 보이지 않으며 관리자 API·unshare/setns가 거절됨. 일반 job 실행 수용과 별개다.
- resource owner를 거치지 않은 root launcher 호출은 실제로 거절됨.
- 초기 정상 canary와 전체 acceptance 시도는 admission 대기 시간 안에 시작하지 못했고 job도 없었다.
  관측 native headroom은 약 9.8–10.1GiB로 기존 12GiB reserve보다 작았다.
  기존 host cache recovery도 과거 swap/refault guard와 이후 OOM counter 변화 때문에 재개 조건을
  충족하지 않아 수정·reset·kernel reclaim을 하지 않았다.

실물 수용 프로그램은 `scripts/dw_acceptance.py`다. 최종 `dw-live-002`는 PASS다. 실제 정상 서명·결과,
두 UID 사이 capability 재사용 거절, 만료 후 시작 거절, 실행 중 철회·프로세스 종료, 별도 프로세스의
receipt 재조회까지 한 bounded run에서 판정한다. synthetic input만 사용하고 테스트 capability를
출력하지 않는다. 아래 새 prefix는 새로운 합성 검사 거래이며, 완료한 ID를 재실행하는 명령이 아니다:

```sh
proxmox-scratch run omc-dw-live-acceptance --timeout 240 --wait-seconds 180 \
  --max-bytes 67108864 --ram-bytes 268435456 -- \
  python3 scripts/dw_acceptance.py --prefix dw-live-003 \
  --report .local/dw-authority/acceptance.json
```

### 2026-11-10 메모리 진단과 실제 원격 검사

`memory-reserve`는 클러스터 전체 RAM 부족이 아니라 해당 local owner의 입장 거절이다.
관측 당시 dev-01에는 reclaimable kernel slab 약 4.3GiB가 있었지만 기존 계산은 파일 캐시만
일부 반영했다. ORCA_SETTING owner의 cache-credit에 유효한 slab 관측의 절반, 최대 2GiB를
추가했다. 전체 cache credit 8GiB, LXC max/high 40/36GiB, 입장 여유 12GiB와 작업별 제한은
유지한다. 이는 회수 가능량의 보수적 추정이지 실제 RAM 반환이나 다른 노드 RAM 합산이 아니다.
[계산·경계·복구](../../ORCA_SETTING/docs/MEMORY_CACHE_CREDIT.md)를 따른다.

개인 Windows `windows-metahumo`에서 기존 `python-unittest-bundle` owner로 메모리 예산
5개와 수정한 cache-credit 16개를 실행해 통과했다. 각 최대 Job 메모리는 15,273,984 및
25,903,104 bytes, 종료 후 process 수는 0이었다. 후자는 `--on` 없이 기존 자동 배치를
사용했다. 처음 원격 cache 검사에서는 Windows 경로 표현을 잘못 비교한 테스트 fixture 1개가
실패했고, Path 비교로 고친 새 입력 판본에서 16개가 모두 통과했다. 실패 기록은 유지한다.
관련 Linux 회귀는 cache 16개, NFS/메모리 30개, admission 14개, rebalance 8개가 통과했다.

```sh
python3 cli.py launch show dw-memory-policy-20261110-01
python3 cli.py launch show dw-cache-credit-20261110-02
```

명시적으로 선택한 Python 소스만 개인 DW 노드에 전달했다. 현재 이 bundle owner는 Windows
Python 3.10이므로 Linux FD·UID·namespace 검사는 이동 대상으로 취급하지 않는다. 회사 노드의
가용량이나 connect-only 등록은 DW 소스 실행 연결의 증거가 아니다. 일반 프로그램은 등록된
동등 실행 profile과 fresh owner admission을 가진 노드를 기존 launch planner가 선택한다.

09:06 UTC에는 새 collector와 user runner를 적용했지만 유효 여유가 약 11.2GiB였다. 당시 180초
대기한 전체 DW acceptance도 exit 125로 **명령 시작 전에** 거절됐고 authority job은 생성되지
않았다. 해당 테스트가 대체 노드에서 통과했다고 주장하지 않는다. 실제 결과·철회·반납을 포함한
위 수용 검사는 그 시점에 남아 있었다. 과거 cache-recovery 중단 상태와 누적 예산은 바꾸지 않았다.

브라우저 GC는 full-scan IDLE과 active slot 0을 확인한 pro-3/pro-1에서 각 한 번만 수행했다.
관측 JS heap 감소 합계는 약 68MiB로 병목 해소에는 부족했다. 탭·세션 종료, pause 해제,
모델 요청은 하지 않았다. 설치 전 대기만 하던 저장소 정기 점검은 owner admission lock 안에서
PID/start/boot/service를 대조해 정상 취소했고, 기존 adaptive timer는 다음 정기 cycle을 유지한다.

갱신한 문서와 manifest 판본, 그래프 구조·SHACL은 통과했다. 전체 source-byte 검사는 별도
MHC 작업에서 바뀐 `tools/market_alpha.py`와 기존 `mhc-market` 핀의 크기가 달라 중단됐다.
그 외부 owner 판본을 임의로 갱신하지 않았으며 전체 그래프 검사를 PASS로 표시하지 않는다.

### 09:44 UTC 실물 수용 완료와 메모리 개선 방향

후속 사용자 요청에서 같은 native 경로에 다시 제출했다. 12GiB 보호 여유를 충족하자 정상 FIFO로
입장했다. 첫 실행 `dw-live-001`은 해시·압축·서명·접근 거절을 확인했으나 환경 변수 검사에서
실패했다. 설치된 bubblewrap man page는 `--clearenv`가 PWD를 유지한다고 명시하며,
별도 `dw-env-001` 실물 probe에서 정확히 LANG/PATH/PWD와 `PWD=/tmp`를 확인했다.
검사를 허용 이름과 고정 값 모두 확인하도록 수정했다. private runtime이나 보호 한도는 바꾸지 않았다.

최종 관리 run `8e33833c1a3a41079d7fefa1dc6fa7d1`은 exit 0, 검사 17개 PASS다.
8개 합성 job은 성공 6개·의도한 만료 전 시작 거절/철회 2개(CANCELLED)로 종료했다.
서명 검증·동일 ID 재실행 방지·gzip 복원, home/vault 은닉, 관리자 API·임의 서명·잘못된 명세 거절,
환경 제한·unshare/setns 거절·host network 차단, cross-UID/replay 거절, expiry·실행 중 철회,
새 프로세스의 receipt 재조회가 포함된다. scope RAM 상한 268,435,456 bytes, peak 29,147,136 bytes
(27.8MiB), swap 상한 0, OOM/oom_kill 0이다. 별도 authority service 메모리는 이 작업 peak에 포함하지 않는다.
원본 결과는 ignored `.local/dw-authority/acceptance.json`, native 종료 근거는
`.local/dw-authority/live-20261110-final.log`와 기존 storage owner receipt다.

메모리 문제의 지속적 해결은 다음 세 경로를 구분한다.

1. portable 검사·빌드·GPU 작업은 기존 개인 Windows/WSL/inspect-eval owner의 지원 profile로
   먼저 배치한다. 현재 필요한 런타임·입력 계약이 없는 노드는 가용량만 보고 선택하지 않는다.
2. dev-01의 상주 브라우저 수명 관리를 개선한다. 이번 관측 PSS는 자동화 브라우저 4개 약 7.8GiB,
   공용 브라우저 도구 약 1GiB였다. 완료한 요청과 자기 tab을 정확히 연결하고 결과 보존 후 회수해야
   하며, UNKNOWN·WAITING_USER·사용 중 tab은 유지한다. GC만으로는 충분하지 않았고 자동 회수는 미구현이다.
3. 현재 고정 12GiB floor는 256MiB 검사도 대기시킨다. 후속 owner 설계는 작업 RAM 요구량과
   실행 중 예약을 반영하되, 미관측 사용량·보호 서비스 여유·동시 시작·OOM 반례를 검증해야 한다.
   이번에는 floor를 낮추거나 새 우회 lane을 만들지 않았다. 작업별 예약을 반영하는 정책은 미구현이다.

따라서 실물 격리 수용은 완료했지만 장기 메모리 병목 전체가 해결됐다는 주장은 하지 않는다.

설치/호환성 출력은 ignored `.local/dw-authority/`에 보존한다. root/커널/하이퍼바이저와 현재
trusted controller는 계속 신뢰 주체다. 원격 관리자에 대한 기밀계산과 기존 모든 대화 세션의
OS 계정 이관, 보호된 모델/API 자격 중개는 아직 구현·검증하지 않았다.
