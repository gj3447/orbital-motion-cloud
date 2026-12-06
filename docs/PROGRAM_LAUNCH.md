# 프로그램 실행과 노드 연결

## 임시 쓰기 한도와 복구 판정

`omc run`으로 처음 제출하는 로컬 명령과 `omc launch register`로 새로 등록하는 프로필은 작업별 쓰기 한도를 요구한다. Linux scratch 실행기는 원래 작업 디렉터리를 읽기 전용으로 열고 각 실행에 전용 tmpfs를 준다. 파일 내용 한도는 디스크 요청과 승인된 RAM 절반 중 작은 값을 페이지 단위로 내림한다. 기본 inode 한도는 페이지 수와 65,536 중 작은 값이며 최솟값은 2다. 루트 디렉터리도 inode 하나를 사용한다. 종료하면 이 임시 자료는 없어지고 기존 실행기의 표준 출력과 영수증이 남는다. 보존할 파일을 만드는 기존 전용 프로필은 출력 경로와 반환 계약을 확인해 전환한다.

```sh
omc run --max-write-inodes 512 --disk 4M --memory 256M --dry-run -- /usr/bin/sha256sum
omc launch bound-writes gzip-stdin sha256-stdin python-version
omc launch bound-writes gzip-stdin sha256-stdin python-version --apply
omc launch pool-status
```

새 Linux cluster 노드는 설치된 도우미의 지문과 요청별 바이트·inode 한도를 결속한다. 작업공간과 소스 추출도 전용 tmpfs를 사용한다. 실행기는 읽기 전용 원본·요청과 회차별 HOME·캐시를 제공하고, 종료 후 1MiB 이하의 JSON 결과를 회수한다. 네이티브 stdout·stderr의 합계는 별도로 8MiB에서 차단한다. 설치 및 실제 수용 시험이 필요한 경로는 `NATIVE_WRITE_LIMIT_UNVERIFIED`로 대기한다. Windows의 설치된 `sha256-stdin`, `gzip-stdin`, `python-version`은 입력과 출력만 사용하는 작업으로 인정한다. 기존 고정 CI 산출물·다른 프로세스가 맡은 쓰기·OMC 밖에서 시작한 서비스는 해당 소유자의 저장 계약을 따른다.

`pool-status`에서 한 회차가 끝나고 그 이후의 물리 표본이 들어오면 `remaining_snapshot_allocated_bytes`와 `gap_if_snapshot_fully_reclaimed_bytes`로 이번 후보 집합이 얼마나 부족한지 확인한다. 원본 할당이 모두 같은 양의 물리 순회수로 이어진다는 가정의 숫자다. 실제 입장 가능량은 호스트 표본과 원래 예약 원장에서만 계산한다.

`omc launch pool-margin`은 해당 풀의 관리 밖 쓰기가 회수·재측정 동안 소비할 여유를 설정한다. `--unmanaged-bytes`와 `--window-seconds`에 같은 급증 구간의 바이트와 초를, `--response-seconds`에 해당 소유자의 대응 시간을 넣고 `--source`로 근거를 남긴다. 미리보기 후 `--apply`하면 신규 예약과 같은 원장 잠금 안에서 다시 확인한다. 확보할 공간은 올림한 ‘바이트 × 대응 시간 / 관측 시간’이다. 이미 예약한 작업의 쓰기를 이 입력에 다시 넣지 않는다. 영수증 합계와 80% 목표 부족분은 별도 값으로 유지한다. 새 노드의 Linux 실행 시험은 두 페이지와 inode 여덟 개짜리 볼륨에서 삭제 후 열린 파일과 빈 파일의 실제 한도 거부를 확인한다.

메모리 회수는 의도·누계와 결과를 두 슬롯에 번갈아 저장하고, 마지막에 원자적으로 바꾼 커서가 가리키는 해시를 확인한다. 커널 요청은 커서까지 동기 저장하고 같은 요청 ID의 영속 표식을 처음 확보한 뒤에만 실행한다. 표식이 있으면 과거의 유효한 커서가 복원돼도 재요청을 보류한다. 커서가 마지막으로 확정한 상태가 `APPLYING`이면 재시작 시 `STOPPED_UNCERTAIN`으로 처리한다. 기본 슬롯은 같은 디렉터리에 있다. 별도 보관 장소를 사용할 때는 최초 체크포인트 작성 전에 운영 설정의 `memory_feedback_replica`에 소유자 전용 디렉터리의 절대 `directory`와 실제 파일시스템 `fsid`를 지정한다. 기본 위치에서 원본 경로가 사라지거나, 원장과 증거가 함께 훼손되거나, 기존 손상에 대해 검증할 체크포인트가 없으면 자동 회수는 보류된다. 상주 작업의 과거 예산은 유지한다. [근거와 중단 실험](https://github.com/gj3447/the-great-flow/blob/beb674d2ce97bb30dad1550331b04bdb47c75a52/data/research-organization/omc-pressure-recurrence-evidence-20261206/HOW_TO.md)

## 로컬 scratch 프로필의 임시 저장 공간

`launch register`에서 `--scratch-tmpfs-bytes 64M`을 선택하면 로컬 scratch 소유자가 회차 전용 임시 메모리 디렉터리를 제공한다. `--disk 2G --memory 3G`인 프로필의 총 저장 예산은 2 GiB이고 native 실행 인자는 `--max-bytes 2080374784 --memory-bytes 67108864 --ram-bytes 3221225472`다. 작업기가 `STORAGE_MEMORY_TMPDIR`을 명시적으로 선택해야 파일을 그곳에 쓴다. `launch graph`에서 해당 프로필의 `scratch_tmpfs_bytes`를, `launch plan`에서 저장 예산의 분할과 예약 여부를 확인한다. [소유자 저장 예산 계약](../../ORCA_SETTING/docs/STORAGE_GUARD.md)

## 실측 시간으로 실행 경로 선택

같은 등록 batch를 여러 허용 경로에서 실행했다면 기존 성공 기록의 ID를 `--timing-run`으로 지정할 수 있다. 아래 예에서 `worker-a-01` 등은 각 경로에서 이미 실행한 로컬 ID로 바꾼다. `plan`은 현재 입장 조건과 예상 시간을 조회한다.

```sh
python3 cli.py launch plan sha256-stdin --input ./input.bin \
  --timing-run worker-a-01 --timing-run worker-a-02 \
  --timing-run worker-b-01 --timing-run worker-b-02
```

`plan`을 `run`으로 바꾸고 새 `--id`를 주면 같은 규칙으로 경로를 선택해 기존 owner에 제출한다. 같은 실행 ID의 재호출은 원래 요청에 지정한 표본 ID 집합에 묶인다. 입력이 없는 프로그램은 `--input`을 생략한다.

### 저장한 계획에서 실행하기

선택한 경로를 이어 쓰려면 `READY` 계획을 JSON 파일로 저장하고 `run --from-plan`에 넘긴다.

```sh
python3 cli.py launch plan sha256-stdin --input ./input.bin > plan.json
python3 cli.py launch run sha256-stdin --id verified-input-01 --input ./input.bin --from-plan plan.json
```

`run`은 계획 응답의 `run_ticket`만 꺼내 프로그램 판본, 노드 UID와 실행기 결속, 입력 SHA-256, 메모리, 출력 검증 조건을 대조한다. 계획에서 지정한 경로를 사용하며 소유자의 현재 입장 조건을 다시 확인한다. 입력이나 실행 결속이 달라지면 거절하고, 경로가 지금 작업을 받을 수 없으면 `WAITING`을 반환한다. 다른 권한의 노드는 실행 시 기존과 같이 일치하는 `--on`을 지정해야 한다. 같은 요청의 재조회나 재시도에는 같은 실행 ID와 계획 파일을 사용한다.

시간 표본은 계획을 만드는 `plan --timing-run`에 준다. 저장한 계획을 사용할 때의 `run`은 이미 선택된 경로를 읽는다.

- 단위는 초다. 조정기가 어댑터를 호출하는 순간부터 결과를 받을 때까지 단조 시계로 잰다. 별도 archive 준비와 제출 뒤 수행하는 검증·자료 회수는 이 값에서 빠진다.
- 최근 7일의 성공 표본 가운데 프로그램 등록 내용, 입력 바이트와 입력 유무, 요청 메모리, 호스트·경로 설정이 일치하는 기록을 쓴다. 이전 형식의 기록에는 이 측정값이 없다. 저장 결과를 돌려줄 수 있는 cluster·Windows owner는 원격 영수증의 수행 시각도 이번 요청 구간과 맞아야 표본이 된다.
- 모든 적격 후보에 서로 다른 표본이 두 건 이상 있어야 중앙 시간이 가장 짧은 후보를 고른다. 근거가 부족하면 기존 선택을 사용한다. 결과의 `timing_selection`에 경로별 표본과 사유가 남는다.
- 자동 배정에서 최대 32개의 ID를 지정할 수 있다. `--on`이나 특정 노드의 `--prefer`는 별도 배정 방식이다. 현재의 권한·메모리·실행 파일·owner 입장 검사는 두 방식 모두에 적용한다.

클러스터 후보의 `retained_storage`는 보관 중인 파일과 이미 약속한 디스크를 반영한 사전 조회다. 최근 5분 안의 소유자 표본으로 요청량을 수용하면 `FITS`, 공간이 모자라면 `BLOCKED`다. 현재 보관량을 확정할 수 없으면 `NEEDS_OWNER_MEASUREMENT`로 표시한다. 이 경우 계획의 경로 상태는 `READY`일 수 있지만 `admission_preview.status`는 `RECHECK_REQUIRED`이며 디스크 입장이 확정된 뜻이 아니다. 실제 입장 시에는 소유자가 잠금 안에서 다시 판단한다.

`next_action`이 `REFRESH_RETAINED`면 등록한 노드를 지정해 보관량을 갱신한 뒤 원래 계획을 다시 조회한다.

```sh
python3 cli.py launch refresh-retained --node windows-metahumo-wsl
python3 cli.py launch plan hoh-feedback-browser --on windows-metahumo-wsl
```

최근 표본을 재사용하면 `FRESH_CACHE`, 새로 재면 `OWNER_SCAN`을 반환한다. 소유자는 활성 작업과 입력 전송을 확인하고 최대 15초의 측정 예산과 20만 개 항목 한도를 적용한다. 경합이나 불완전한 측정에는 `INCOMPLETE`와 이유가 남고, 다음 계획은 기존 표본의 유효기간을 따른다. 갱신을 지원하는 판본이 설치되기 전에는 `OWNER_REFRESH_UNSUPPORTED`를 반환한다.

### WSL 단발 보관량 계측

WSL에 별도로 승인된 단발 보관량 계측에는 `launch retained-census --node windows-metahumo-wsl --approval-id ID`를 사용한다. `deploy/install_retained_observer.py --census`로 검증된 별도 릴리스를 등록해야 한다. 재조회에는 같은 명령에 `--show`를 붙인다. `INCOMPLETE`와 `START_INTENT`는 저장량을 제공하지 않는다. 실행기 결속과 기본 15초·20만 항목 정책은 기존 경로를 따른다.

`wsl-retained-bootstrap-20261129`는 유휴 시 한 번, 60초·100만 항목 범위였으며 11월 29일 소진됐다. 12월 4일 최신 완전 표본을 확보하라는 [사용자 후속 지시](../records/2026-12-04/d02-wsl-retained-census/user-verbatim.txt)를 유휴 시 한 번의 보관량 계측으로 적용한다(Codex, `SECONDARY_AI`). 새 ID `wsl-retained-complete-20261204`는 60초 상한을 유지하며 최대 300만 항목을 읽는다. 전 회차가 17.388초에 100만 항목에 도달한 관측으로 정한 상한이며 전체 항목 수는 미확인이다. 구판 승인 기록은 보존하고, 새 계측의 완전 표본만 기존 계획에 전달한다.

### dev-01의 고정 HOH 작업 준비

변경할 캐시는 dev-01 scratch 소유자가 해당 예약에 지정한 `STORAGE_PROJECT_CACHE`다. 아래 동작은 각각 그 소유자의 3 GiB 관리 슬롯에서 실행한다. 준비 전에는 `runtime-inventory --cache CACHE`로 빠진 구성요소를 확인할 수 있다.

- Debian 13에서 `python3 -B -m scripts.feedback_debian_libraries prepare --refresh-index`는 예약 안에 서명된 Debian 목록을 따로 받아 정확한 패키지·버전·SHA-256을 확인한다. 시스템 패키지를 설치할 필요가 없다.
- `scripts/feedback_scratch_adapter.py prepare-runtime --id PREP_ID --node host:dev-01`은 HOH의 공개 준비 번들로 Node·Playwright·Chromium을 준비한다. `check-runtime --id CHECK_ID`는 이후 네트워크를 끈 HOH 작업기로 브라우저를 실행하고 선택된 한글 폰트·실행 파일·lock 해시를 반환한다.
- `prepare-dependencies --id DEPS_ID --node host:dev-01`은 고정 verify archive에서 꺼낸 backend lock과 vendor 파일만 사용해 npm 캐시를 채우고 오프라인 설치를 확인한다. 온라인 설치 후 중단됐다면 기존 native 종료 영수증과 반납 상태를 확인해 `--offline-only --resume-receipt RECEIPT_ID`로 같은 준비 ID의 오프라인 검사만 재개할 수 있다.
- 실제 verify 프로필은 `run-live --id-from-input --node host:dev-01 --worker-sha256 WORKER_SHA`를 사용한다. 실행 ID는 HOH가 발급한 입력의 ID와 같아야 한다. OMC는 그 시도의 cgroup 최고 사용량, 메모리 이벤트와 PSI를 기록하고 종료·반납은 소유자 영수증에서 확인한다.

### 검증한 결과 회수 시간으로 배정하기

출력 바이트를 미리 알고 있는 batch에는 `plan`과 `run` 양쪽에 `--expected-stdout-sha256`을 줄 수 있다. 값은 stdout 전체의 SHA-256이다. 검증 실패는 실패로 반환한다. 입력 snapshot, owner 호출, 로컬 결과 회수, 출력 검사 시간은 `run.json`의 `lifecycle`에 남는다. 동일 출력 계약과 경로에 결속된 성공 표본을 `--timing-run`으로 주면 `median_verified_total_seconds`를 비교한다. 원격 호출 안의 준비·실행 시간을 다시 합산하지 않는다.

### 구판 WSL을 보존한 보관량 갱신

개인 WSL의 주 실행기를 그대로 두고 보관량 계측만 별도 등록할 수 있다. `deploy/install_retained_observer.py`는 원래 정책·runner·Python·호스트와 native CI에서 검사한 계측 코드의 해시를 확인한다. 설치한 릴리스는 `refresh-retained` 한 동작만 제공하며 원래 소유자의 두 잠금과 cache를 사용한다. 일반 실행 파일 경로와 실행 카탈로그는 유지된다. 계측기 등록을 해제하면 구형 실행기에서는 `OWNER_REFRESH_UNSUPPORTED`로 돌아간다.

11월 26일 Windows 명령 길이와 JSON 인자 전달 오류를 수정해 실제 WSL에서 측정했다. 약 4.47초 뒤 20만 항목 한도에서 `INCOMPLETE / ENTRY_LIMIT`가 반환됐다. 이 결과는 보관 용량 부족이 확정됐다는 뜻이 아니다. 당시 완전한 관측은 없었으며 입장 한도는 32 GiB였다.

## 실행 신원과 탐색 변경 — 2026-11-11

[적대적 검증 후속 수정](ADVERSARIAL_HARDCODING_AUDIT.md)에 따라 새 요청은
프로그램·후보 owner·관련 gateway를 `omc-launch-intent/2`로 고정한다. 무관한 노드나
HTTP 프로그램 추가는 WAITING 재개를 막지 않는다. 과거 요청에 의존 fingerprint가 없으면
원래 전체 카탈로그 일치를 요구하며, 관련 실행 조건의 변경을 자동 승인하지 않는다.

취소·복구는 기록의 host UID로 원래 owner를 찾는다. cluster 취소는 실행 당시
policy/runner/python, 입력과 요청 digest를 native owner에서도 확인한다. 구형 owner는
안전한 취소 지원을 설치할 때까지 취소가 거절된다. 기존 installer의 idle/미해결 작업 검사를
통과한 뒤 실행기 판본을 갱신한다. 실행 디렉터리와 lock의 symlink도 거절한다.

Windows Job Object의 종료는 비동기다. 실행 중 job membership에서 관측한 프로세스의
핸들을 보관하고, 취소·시간 초과·부모 종료 뒤 이 핸들의 종료와 Job Object의 active process 0을
함께 확인한다. PID 재사용은 생성 시각으로 구분한다. 종료 확인은 최대 30초이며 실제 작업의
실행 기한·RAM·CPU 제한은 유지한다. 전송 계층은 이 확인 시간을 별도로 허용하고,
영수증의 `termination_wait_seconds`, `observed_processes`, `accounted_total_processes`에
확인 시간과 관측 범위를 남긴다. 핸들은 종료 신호를 확인한 뒤 닫고 최종 accounting을 읽는다.
확인에 실패하면 UNKNOWN을 유지한다. 총 계수에는 입장 실패도 포함될 수 있으므로 두 계수의
단순 동등성으로 전체 이력을 인증하지 않는다. `ROOT_AND_OBSERVED_JOB_MEMBERS`는 관측한
집합의 범위이며, 임의 프로세스 생성·탈출을 막는 보안 sandbox 보장이 아니다.
CLI의 exit 2는 START_INTENT/UNKNOWN/FAILED 같은 작업 상태에도 사용되므로
취소 접수와 최종 종료를 반환 JSON 및 `reconcile`로 구별한다.

추가 기동 검증에서 시스템 C:가 약 5–6MB까지 찬 상태를 발견했다. Windows owner는
작업 볼륨의 기존 여유 검사에 더해 실제 Windows system directory가 놓인 볼륨도 검사한다.
`system_disk_reserve_bytes`의 기본값·최소값은 2GiB다. 부족하면 새 실행은
`SYSTEM_DISK_RESERVE`이며 기존 결과/동일 ID 재조회는 유지한다. `system_disk`의 경로·여유·
reserve는 owner status와 기존 노드 관측에서 읽을 수 있다. 임의 사용자 파일을 삭제하는
자동 정리 기능은 아니다. 실제 통신 종료·새 조정기 복구·10분 관측 및 원인 계측은
[후속 검증 기록](ADVERSARIAL_HARDCODING_AUDIT.md)에 있다.

근거: [비동기 프로세스 종료와 핸들 대기](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-terminateprocess),
[Job Object 프로세스 목록](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_process_id_list),
[프로세스 accounting의 범위](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-jobobject_basic_accounting_information).

노드 탐색은 신원 수집 후 SSH 경로를 연결한다. gateway가 없으면 미해결 관계를 남긴다.
owner template 등록을 읽어 능력을 표시하며, 원천 권한 불일치는 `SOURCE_CONFLICT`로
보인다. 해당 표시가 기존 grant를 바꾸거나 등록된 능력에 실행 권한을 추가하지 않는다.

## DGX 일반 CI 연결 — 2026-11-11

사용자는 직전에 제시한 HOH/Engine 고정 커밋 소스와 CI 실행기의 DGX 전송 범위에
다음과 같이 진행을 승인했다(`USER_PRIMARY`; 이 대화의 원문).

> 일단 작업 진행해줘 ㄱㄱ 그 윈도우 컴도 해놓은거 맞지 ㅇㅇ?

아래는 그 승인을 적용한 `SECONDARY_AI` 구현·관측이다. 기본 native-only 계약에
**이 두 프로젝트의 CI 작업 사본만** 예외로 연결했다. 기존 signed native 자원
endpoint와 GPU 모델 실행 계약은 계속 별도로 유지한다.

`deploy/configure_dgx_ci.py`는 `host:dgx`의 METAHUMO 권한을 보존하고 별도 `omc-hoh-ci` 계정과
`/var/lib/omc-hoh-ci`에 한정한다. 두 프로젝트의 고정 커밋 입력과 CI 실행기만
대상이며 자격증명·dotenv 파일은 내보내지 않는다. 4GiB RAM·CPU 4코어분·동시 1개·
최대 1시간, host memory reserve 16GiB와 disk reserve 20GiB를 적용한다.
Linux ARM64 Node 24.21.0/uv 0.12.3은 공식 archive 해시로 검증해 설치했다.
CI unit의 `PrivateDevices=yes`와 별도 계정으로 기존 GPU 작업과 실행 범위를 구분한다.

사설 `.local/launch/dgx-ci-proposal.json`이 계획과 결정의 입력이다.
현재 `APPROVED`이며 실제 응답과 승인 당시 조건을 보존한다.
`APPROVED`라는 문자열 자체가 사용자 권한을 만들지는 않는다. 실제 응답을 확인한
운영자만 원문과 범위를 기록한 뒤 기존 설치 절차를 실행한다. 다른 MH 노드나
다른 저장소로 이 예외를 확대하지 않는다.

2026-11-22 사용자 결정(“ㅇㅇ 싹다 해줘 내 허락 맡지말고 바로바로 진행해줘봐”, AI가 남은 결정으로 “DGX 관련 2건(CHU CI 확대, HOH 보관 한도)”을 나열한 직후의 답)으로
범위를 `gj3447/CHU`·`gj3447/CHU_OS`까지 넓혔다. 사설 `.local/launch/dgx-ci-scope-decision-20261122.json`이 원문과 범위를 담고, 그 SHA-256이 정책의 `decision_ref`다.
실행기는 이전 HOH 전용 범위와 새 범위만 받는다(`APPROVED_DGX_SCOPES`). 다른 MH 노드나 다른 저장소로는 여전히 넓히지 않는다.
`deploy/extend_dgx_ci.py`가 정확한 DGX owner의 `runner`·`source_scope`·`tasks`(`chu-check` 추가)·`task_workers`만 바꾸고, 새 실행기가 정책을 받지 않으면 이전 정책으로 되돌린다.
`chu-check`는 `scripts/chu_ci_worker.py`가 실행한다. 고정 해시의 rustup-init 1.29.1과 CHU가 고정한 elan-init으로 관리 도구를 owner 캐시에 설치하고,
`scripts/bootstrap.py` 다음 `./chu check --json`을 돌린 뒤 `.chu/runs/<id>/report.json`·`evidence.ttl`을 run 디렉터리에 복사한다. 제출은 `python3 scripts/chu_ci.py CHU_OS a1b0cdb --id <id>`다.

첫 준비 작업은 DGX의 기존 DNS가 응답하지 않아 실패했다. 원래 실패 run을 남기고,
응답을 확인한 resolver를 해당 CI unit의 `/etc/resolv.conf`에 읽기 전용으로 연결했다.
호스트의 resolver 파일과 GPU 모델은 변경하지 않았다. 적용은 systemd의
[unit 전용 bind mount](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#BindPaths=)를 사용한다.
resolver 파일의 root 소유·직접 경로·SHA도 실행 전에 확인한다.

실제 `dgx-hoh-backend-3cd87ffd725e-20261111`에서 약 125MB 입력 전송은 3.11초,
타입 검사 8.30초, 단위 검사 112.00초, 빌드 9.67초였다. 단위 검사 **891개 통과·26개 제외**,
Engine 동일성 및 빌드가 통과했고 cgroup peak는 2,651,852,800 bytes였다.
전체 owner 실행은 140.38초이며 전송 시간과 구별한다. public hub 세 경로의
503/200 smoke 불일치는 실제 실패로 보존한다. 다른 commit/환경의 Windows 시간과
직접 비교해 속도 개선율을 주장하지 않는다.

같은 DGX에서 `b2996be51c99` Engine Node 21개와 Python 11개도 통과했다.
HOH/Engine의 기존 분산 CI 설정은 DGX를 후보에 포함하며, 백엔드 검사와 Engine Python에
우선 선택하도록 연결했다. Windows의 D: `OMC-CI` 실행기와 기존 후보는 유지한다.
ARM CI 결과가 x86_64 운영 bundle의 수용 검사를 대신하는 것은 아니다.

```sh
python3 deploy/configure_dgx_ci.py
python3 -m unittest tests.test_dgx_ci_scope tests.test_cluster_job tests.test_eval_owner tests.test_program_launch
```

## 실제 앱 검사에 연결한 개인 클러스터 — 2026-11-10

`cluster-job`은 기존 `launch`의 추가 owner adapter다. 개인 Windows의 기존
Ubuntu/WSL, 두 Mac과 개인 평가 VM에서 준비된 HOH CI 작업을 실행한다.
HOH의 `scripts/server-ci.py`가 이 프로필을 실제로 소비하며 독립 검사 묶음을
병렬 배정하고 결과를 합친다. 사용법과 현재 실패는 HOH의 `docs/SERVER_CI.md`에 있다.

Linux는 systemd/cgroup의 작업 RAM·swap 0·CPU·시간 한도를 사용한다.
Mac은 별도 프로세스 그룹과 합산 RSS 표본·시간·출력 한도를 사용하며,
Mac의 표본 검사를 Linux의 커널 RAM hard cap으로 표시하지 않는다.
각 owner는 원자 잠금, 활성 작업 수·예약 요구량·호스트 여유·디스크 한도를
검사한다. 기존 일반 Windows Job Object 실행기와 WSL guest를 같은 물리
호스트로 구분하며 GPU나 RAM 용량을 중복 합산하지 않는다.

원격 소스 archive는 등록된 DW 개인 owner와 위에서 승인한 DGX CI scope로만 간다. 경로 탈출·링크·중복
멤버와 용량 초과를 거절하고, stage와 실행에서 해시를 확인한다. 회사 장비의
서명 native 실행 경로는 이 소스 전송에 포함하지 않는다. archive·실행 기록은
owner 보관 한도 안에 유지되며 한도 도달을 성공이나 자동 용량 확대로 처리하지 않는다.
미확정 작업은 기존 ID로 조회·재확인하고, 명확히 입장 전 거절된 작업만 WAITING이다.

```sh
omc launch plan hoh-ci-backend --memory 4G
omc launch plan hoh-ci-linux-contract --on inspect-eval-01 --memory 512M
omc launch show EXISTING_RUN_ID
omc launch reconcile EXISTING_RUN_ID
```

`deploy/configure_cluster_owner.py`는 개인 노드의 고정 실행기·정책·도구 연결을
설치한다. 업그레이드는 미해결 작업이 없을 때 수행하며, 명시하지 않은 기존
자원 한도·작업/캐시 경로를 보존한다. 카탈로그의 다른 노드가 동시에 바뀌어도
현재 노드의 변경만 합치며, 같은 노드가 바뀌었으면 자동 덮어쓰지 않는다.
VM309의 등록은 해당 평가 VM 소유 설치기를 사용한다. WSL의 대량 작은 파일은
native 파일시스템에서 처리하고 실제 Windows backing volume 여유도 확인한다.
원본 입력과 결과 기록은 기존 D 드라이브 owner 경로에 남긴다.

이는 실제 CI 작업의 분산 연결이다. 모든 프로그램의 자동 이식, 현재 서비스의
무중단 이동, 모든 GPU의 범용 자동 배정이나 전역 최적화를 선언하지 않는다.

2026-10-27 · SECONDARY_AI 구현 설명. `omc launch`는 프로그램의 실행 후보와
접속 경로를 읽어 기존 실행 owner를 호출한다. Proxmox의 4개 운영 게스트는 그대로다.
원격 RAM을 로컬 RAM으로 합치거나 실행 중인 Orca 세션을 옮기지는 않는다.

## 사용

새 명령은 `omc run -- 프로그램 인자...`로 실행한다. 로컬 바이너리·현재 디렉터리와
요구량을 확인하고 관리 실행기를 사용하므로 사전 등록이 필요 없다. 이미 연결된 같은
명령은 기존 후보 노드를 재사용한다. 기본 RAM 4GiB·실행 2시간·디스크 성장 8GiB·출력
8MiB이며 옵션으로 해당 실행의 상한을 지정한다. 프로그램 stdout은 그대로 반환하고
실행 기록은 stderr에 안내한다. `--json`은 실행 메타데이터를 반환한다.

```sh
omc run -- /usr/bin/python3 --version
omc run --memory 12G --input ./workload.txt -- /usr/bin/sha256sum
omc run --replica dtd=/installed/workdir -- /absolute/installed/program argument
omc launch graph --run my-work-001
```

`--replica NODE=CWD`는 그 노드에 **이미 준비된 같은 명령**을 한 번 연결한다.
이후 동일 명령·디렉터리는 저장된 연결을 재사용한다. 입력 파일·프로젝트·의존성을
자동 복제하지 않으며 inline shell/Python 소스의 원격 등록은 거절한다. 등록된
명령이라도 cwd 독립성이 명시되지 않으면 다른 디렉터리의 실행에 재사용하지 않는다.
새 로컬 명령은 실행별 binding에만 남겨 카탈로그를 늘리지 않는다. 자원이 부족하고
준비된 원격 후보가 없으면 `WAITING`으로 남는다. `graph --run`은 해당 직접 실행의
고정 binding을 읽는다. 아래 `launch run`은 이름으로 등록한 프로그램의 기존 진입점이다.

```sh
omc launch list
omc launch plan sha256-stdin
omc launch run sha256-stdin --input ./workload.txt --id my-work-001
omc launch show my-work-001
omc launch connect hoh
omc launch connect desktop
omc launch graph
omc launch check
```

`run`의 기본 선호 정책은 `auto`(`DW_ONLY_PERSONAL_WORKER_THEN_LOCAL`)다. 같은 작업이 등록된
개인 Windows worker를 먼저, 개인 로컬 실행기를 다음으로 검토한다. 사용 중이거나
조건을 충족하지 못한 후보는 제외한다. `--prefer dev-01`로 로컬 우선을 명시할 수 있다.
**자동·선호 배정은 권한을 넘지 않는다**(사용자 2026-11-22: 지켜야 할 것은 DW에). DW 후보가 모두
부적격이면 METAHUMO로 넘기지 않고 `WAITING`이며, 다른 권한의 후보는 `AUTHORITY_BOUNDARY`로
표시된다. METAHUMO 노드는 `--on NODE`로 명시할 때만 쓴다. 아래 2026-10-27 관측의 DTD 자동 선택은
이 변경 전 기록이다.
이는 이미 연결된 작업의 배정 정책이며 임의 프로그램의 이식이나 성능 최적화 보장이 아니다.
등록된 후보의 최신 관측·메모리 요구·owner
한도·실행 파일 해시·작업 디렉터리를 확인하고 적격 후보를 선택한다. 로컬 후보는
native `jobs --for-label`로 프로젝트 lane과 FIFO 대기도 확인한다. 이 조회는 예약이
아니며 시작 시 실제 owner가 원자적으로 다시 admission을 판단한다.
`--memory 12G`처럼 요구량을 명시할 수 있다. 적격 후보가 없으면 `WAITING`이다.
`--wait-seconds 300`은 30초 간격으로 최대 5분 기다린다. 대기 없이 즉시 반환하는
것이 기본이다. `--on dtd`는 노드 고정이며 다른 노드로 우회하지 않는다.

결과 JSON의 `stdout` 파일에 프로그램 출력이, `stderr`에 실행기 진단이 남는다.
`SUCCEEDED`는 종료 코드 0이며 결과의 업무상 정확성까지 인증하지 않는다.
같은 `--id`는 같은 입력·카탈로그·프로그램·요구량에 결속된다. 시작 이후 응답이
끊기면 `UNKNOWN`이며 같은 ID로 다시 실행하지 않는다. `show`와 기존 owner의
작업 조회로 확인한다. `START_INTENT`만 남은 경우도 실행 여부 미확정이다.
다른 ID로 재시도하면 새 작업이므로 먼저 기존 작업의 상태를 확인해야 한다.

## 새 프로그램 연결

현재 사설 설정은 `.local/launch/catalog.json`이다. 실행할 각 노드에 프로그램과
필요한 데이터·환경이 준비되어 있어야 한다. 같은 프로그램 이름에 노드별 실행
프로필을 추가한다. CLI가 실제 설치 파일 해시와 디렉터리를 확인한다.

```sh
omc launch register my-check --node dev-01 --cwd /absolute/project \
  --memory 2G --timeout 120 --source-ref owner:my-project \
  -- /absolute/venv/bin/python /absolute/project/check.py
omc launch run my-check --id my-check-001
```

다른 노드의 같은 작업을 연결할 때는 같은 이름·자원/입력 계약으로 등록하되 해당
노드에 이미 설치된 프로그램과 디렉터리를 사용한다. 서로 다른 실행 프로필의 의미가
같다는 것은 등록자의 계약이며 바이너리 해시만으로 추론하지 않는다. 인터프리터
해시는 스크립트·패키지·모델·데이터 전체의 무결성 증명이 아니다. 해당 owner가
그 판본과 의존성을 관리한다. 등록은 관리자 설정이며 명령 샌드박스가 아니다.

DW 소스·환경 변수·자격 증명·작업 트리를 회사 노드로 자동 복사하지 않는다.
`--stdin workload-data`로 등록한 프로그램에 `--input`을 명시할 때만 최대 1MiB의
작업 데이터가 stdin으로 전달된다. 원본은 보존하고 실행 입력은 한 번 읽어 고정한다.
출력은 기본 1MiB, 설정 최대 64MiB에서 중단하며 사설 결과 저장소의 시작 전 예산은
256MiB다. 자동 삭제는 없다. 동시 외부 쓰기까지 제어하는 파일시스템 quota는 아니다.
결과가 찼으면 완료 결과를 보관한 뒤 정리한다. 미확정 작업 기록은 남겨 둔다.

## 현재 연결과 자원 제어

| 경로 | 실제 역할 | 자원 의미 |
|---|---|---|
| dev-01 → `proxmox-scratch` | 등록 프로그램 실행 | 기존 원자 admission·프로젝트 직렬화·RAM hard cap·swap 0·시간/디스크 제한 |
| Dell → `ailab-batch` | 가벼운 설치 프로그램 실행, 현재 launch 정책 최대 1GiB | 기존 owner가 batch slice와 `memory.high`를 조절 |
| Dell 경유 DTD → `ailab-batch` | 준비된 계산 프로그램의 원격 실행 | 기존 `dtd-kjra` 프로필, 현재 batch 여유와 호스트 reserve 확인 |
| 개인 Windows → `windows-job` | 해시·압축·명시적 Python 테스트 bundle | Windows Job Object hard cap, owner 직렬 잠금, RAM 여유 재검사, 시간·출력 제한 |
| airo → `systemd-edge` | 설치된 sha256sum·gzip으로 작은 데이터 작업 | 전용 cgroup의 RAM+swap 합계 512MiB·CPU 0.5코어, resident 서비스와 분리 |
| HOH·Grafana | 기존 HTTP 서비스 접속 주소 반환 | HTTP 상태 확인, 새 서비스 시작 없음 |
| 데스크톱·CodeKG | 기존 RDP/Bolt 주소 반환 | TCP 연결 확인, 사용자 로그인/쿼리 성공은 별도 |
| 브라우저 중계 | 기존 인증 필요 API 주소 반환 | 401/403은 `AUTH_REQUIRED`; 인증 없는 요청을 건강 확인 성공으로 바꾸지 않음 |
| 나머지 등록 호스트 | `connect-only` | 일반 프로그램 실행 계약 미등록, 가용 RAM·권한을 추정하지 않음 |

AILAB의 `--mem`은 **RAM 예약이나 hard cap이 아니라 soft throttle 기준**이다.
OMC는 별도 예약 원장·메모리 조정 데몬을 만들지 않는다. 따라서 관측상 여유와 실제
예약을 구분하고, 원격 실행 결과에도 `NONE_SOFT_THROTTLING_ONLY`를 표시한다.
관측은 30초 이내이며 owner의 `ok` 상태·최근 daemon 판단·PSI·batch 여유를 확인한다.
owner가 admission을 거절하거나 실행 중 환경이 바뀌면 해당 실행이 실패할 수 있다.
이미 시작했을 가능성이 있는 작업을 다른 노드에 자동 복제하지 않는다.

GUI/API는 기존 서비스에 연결하는 범위다. 새 GUI 세션·상주 서버 생성, 임의 GUI의
투명 원격 표시, OS에서 직접 연 모든 프로그램의 가로채기는 구현 범위에 포함하지
않는다. 직접 명령은 `omc run` 진입점을 사용하고 원격 후보에는 해당 owner 프로필을 연결한다.
GPU 작업은 일반 CPU/RAM 프로필 등록만으로 GPU admission을 얻지 않는다.

## 실행 그래프 계약

카탈로그는 호스트 인벤토리 사본이 아니라 **프로그램/접속 경로 binding**이다.
장비 UID는 기존 소유 인벤토리를 참조하고 관측은 `plan`/`run`에 시각과 TTL을 붙여
분리한다. `graph`는 현재 binding의 해시와 원본 UID를 포함한 사설 `property-graph/v2`
투영을 출력한다. `nodes[].properties`와 `relations[].from_uid/to_uid/type`은 기존 USL
adapter 계약을 따른다. locator는 DW의 실제 사설 카탈로그 파일이며 실행 권한을 뜻하지 않는다.
공유 KG 정전 쓰기나 RDF/SHACL 준수를 주장하지 않는다.

| 술어 | 방향 | 기수와 의미 |
|---|---|---|
| HAS_PROFILE | Program → ExecutionProfile | 배치 프로그램당 1..64개 등록 실행 변형 |
| RUNS_ON | ExecutionProfile → Host | 프로필당 정확히 1개 실행 호스트 |
| CONTROLLED_BY | ExecutionProfile → ExecutionOwner | 프로필당 정확히 1개 실행 owner |
| USES_ROUTE | ExecutionProfile → AccessRoute | 프로필당 정확히 1개 접근 경로 |
| TARGETS | AccessRoute → Host | 경로당 정확히 1개 목적 호스트 |
| VIA | AccessRoute → Host | 0..2개 등록 중계 호스트; 순서는 route의 `hops`에 보존 |
| CONNECTS_TO | Program → Endpoint | 접속 프로그램당 정확히 1개 주소 |
| HOSTED_ON | Endpoint → Host | endpoint당 정확히 1개 현재 호스트 |

`check`는 UID 중복·끝점·owner 구분·등록 프로필·명령/크기 제한을 검사한다.
`plan`이 실제 소비자이며 같은 binding에서 실행 후보를 읽는다. 검증 질문은
“이 프로그램은 어디서 실행되는가”, “누가 자원을 제어하는가”, “어느 중계를 거치는가”,
“로컬 메모리 조건이 부족할 때 무엇이 선택되는가”다. 해당 질문의 실제 답과
만료·파일 변경·단절·중복 ID 거절을 테스트한다.

## 검증 관측

2026-10-27 후속 직접 실행 검증: `direct-local-20261027`은 사전 등록 없는 printf를
현재 프로젝트에서 실행했고, 프로젝트가 사용 중일 때에는 대기 후 dev-01에서 성공했다.
`direct-overflow-20261027`은 8GiB+1 요구로 DTD를 자동 선택했고 입력 SHA-256이
일치했다. 같은 ID 재조회는 기존 결과를 반환했다. 당시 12GiB 요구는 원격 여유도
부족해 `WAITING`으로 남았다. 실제 8GiB/12GiB 메모리 할당 부하 시험은 아니다.
`direct-replica-20261027`의 명시 설치 경로 연결과 `direct-reuse-20261027`의 자동
재사용도 DTD에서 기대한 stdout을 반환했으며, 실행별 그래프 54노드·68관계를 확인했다.
직접 실행·만료·입력·출력 제한·프로젝트 점유·장애 후 중복 방지 회귀는 24개 통과했다.


2026-10-27: dev-01의 gzip 실행, Dell/DTD의 SHA-256 실행, DTD의 gzip 실행과
반환 바이트를 확인했다. 12GiB 요구에서는 dev-01의 8GiB 작업 cap과 Dell의
가벼운 작업 정책을 제외하고 DTD를 자동 선택했으며 반환 해시가 기대값과 일치했다.
이는 작은 입력의 라우팅 검증이며 **12GiB 실제 메모리 부하 시험은 아니다**.
사설 `runs/canary-*-20261027`이 해당 실행 기록이고 별도 정본/연구 성과로 올리지 않는다.
USL 0.3.0의 실제 adapter `check`가 통과했고, `context`에서 프로그램의 DTD 프로필·
호스트·owner·중계 경로를 조회했다. 파일/네트워크 resolver 관측이나 공유 KG 쓰기는 실행하지 않았다.

새 실행기 테스트와 카탈로그 검사는 통과했다. 2026-10-27 후속 정리에서는
`docs/AI_OPERATIONS.md`, `docs/AGENT_RUNTIME.md`의 원문을 검토하고 오래된 manifest
해시를 현재 파일 바이트에 맞췄다. 에이전트 안내의 작업 슬롯 수 표기도 현재 실행기
관측에 맞춰 정리했다. 이 등록 정리는 문서의 실행 주장 전체를 새로 실험했다는 뜻은 아니다.
전체 검사에서 드러난 SHACL 반환값 처리 오류도 수정했다. P2P 측정 당시 그래프는
정확한 고정본으로 보존하고 현행 구현 핀과 분리했다. 자세한 범위는
[P2P 측정 검증](P2P_HSWM_MEASUREMENTS.md)에 기록한다.
후속 검증: Python 검사기 회귀 19개와 Node P2P 회귀 7개가 통과했고,
`python3 cli.py check`에서 문서 44개·그래프 15개·보조 그래프 파일 8개의 검사가
오류 없이 완료됐다. Git 임시 저장소 검사는 관리 실행기의 64MiB 메모리 scratch를
사용했다. 이 결과는 저장소의 선언·원문·그래프 검증 범위다.

```sh
proxmox-scratch run omc-launch-tests --timeout 180 --max-bytes 33554432 \
  --ram-bytes 1073741824 -- python3 -B -m unittest discover -s tests -p test_program_launch.py -v
omc launch graph > .local/launch/graph.json
npm --silent --prefix ../USL run usl -- adapt \
  --graph "$PWD/.local/launch/graph.json" --namespace omc.program-launch --operation check
```

## 내부망 발견과 개인 Windows 실행 — 2026-11-09

`omc nodes`가 기존 DW 장비 목록·현재 launch binding·회사 `ailab-compute pc` 관측을
한 조회로 연결한다. 기존 fleet timer가 5분마다 최신 snapshot 하나를 갱신한다.
원천에 새로 등록된 장비는 `connect-only` 후보로 추가하고, 기존 UID·owner·실행
설정은 덮어쓰지 않는다. 이는 등록된 소유 인벤토리의 발견이며 전체 IP 대역 스캔은 아니다.

```sh
omc nodes refresh --apply
omc nodes status
omc nodes graph
omc ops inspect --config .local/ops/config.json
```

AI는 먼저 이 조회에서 작업 종류·개인/회사 owner·관측 시각·지원 프로그램·배정 차단
이유를 읽고, 해당 프로그램을 `launch plan`/`run`에 넘긴다. 새 관측이 필요한 경우
`refresh --apply`를 한 번 실행한다. 신선하지 않은 값이나 회사 `max_jobs: 0`을 실행
가능량으로 읽지 않는다. 회사 native compute와 AILAB batch, DW broker의 서로 다른
계약은 구별한다. `native_tasks`는 기존 DW broker의 등록이며 launch profile과 별개다.
`ops inspect`의 `fleet_nodes`는 기존 A2A observer가 사용하는 같은 CLI 결과에 포함된다.
VM·컨테이너·물리 호스트·UMA를 한 자원 합계로 더하지 않는다.

개인 Windows METAHUMO의 owner는 `D:\OMC`에 설치한다. Python 실행 파일·worker
코드·정책 판본을 계획과 실행 때 대조한다. 한 번에 한 작업, CPU 전체의 최대 50%,
작업 RAM 최대 8GiB, 호스트 RAM 여유 8GiB, 최대 2시간이다. 실제 작업은 프로그램의
더 작은 요청을 사용한다. 입력 1MiB, 출력 최대 8MiB, run당 디스크 64MiB 표본 검사,
retained state 256MiB를 유지한다. 디스크 표본 검사는 OS 전체 hard quota가 아니다.
Job Object는 RAM·프로세스 트리를 제한하며, 같은 계정의 임의 코드를 격리하는 보안
샌드박스는 아니다. [Windows의 생성 시 Job 배정](https://devblogs.microsoft.com/oldnewthing/20230209-00/?p=107812/)
방식으로 실행 전 제한을 적용하며 종료 뒤 남은 프로세스 0개를 확인한다.

```sh
omc launch plan gzip-stdin
omc launch run gzip-stdin --input ./document.txt --id document-compress-001
omc launch run python-unittest-bundle --input ./tests-bundle.json --id windows-tests-001
omc launch show windows-tests-001
omc launch reconcile windows-tests-001
omc launch cancel windows-tests-001
```

`python-unittest-bundle`은 사용자가 맡긴 개인 DW 소스 중 명시적으로 선택한 `.py`
파일 최대 128개·전체 1MiB와 unittest 모듈 이름을 받는다. package `__init__.py`와
필요한 의존 소스도 명시한다. 회사 노드에는 이 소스 전송 경로를 적용하지 않는다.
현재 Windows Python은 3.10이므로 프로젝트의 버전·패키지 요구를 먼저 확인한다.
OS별 테스트와 설치되지 않은 외부 의존성을 자동 호환으로 처리하지 않는다.

```json
{"schema":"omc-python-test-bundle/1","files":{"test_sum.py":"import unittest\nclass TestSum(unittest.TestCase):\n def test_sum(self): self.assertEqual(sum([1,2]),3)\n"},"tests":["test_sum"]}
```

응답이 끊긴 작업은 같은 ID의 native 결과를 `reconcile`로 읽는다. `show`와 `reconcile`은
다시 실행하지 않는다. `cancel`은 정확한 owner run에만 취소 표식을 보내고 실제 종료는
worker가 확인한다. 원격 결과가 불확실하면 UNKNOWN을 유지한다. 변경된 owner 판본으로
과거 작업을 재실행하지 않는다. 11월 9일에는 GPU 관측까지만 제공했으며,
11월 10일의 실제 CUDA 실행 연결은 아래를 따른다.

재설치는 `python3 deploy/configure_windows_owner.py --apply`와
`python3 deploy/configure_fleet_nodes.py --apply`다. Windows 설치는 기존 owner의 사용 중
상태와 철회를 확인하고 기존 정책을 보존한다. private launch catalog의 이전본 및 기존
fleet wrapper·unit·설정은 `.local/launch/`에 보관한다. Windows 실행물이 판본별 디렉터리에
남으므로 작업 종료를 확인한 뒤 이전 catalog binding으로 복귀할 수 있다. 상태·실행 이력을
되감거나 active run을 지우지 않는다.

실물 검증: Windows에서 `windows-owner-tests-20261109`의 5개 검사가 통과했다.
Job 배정·RAM 초과 할당 거절·시간 제한·정확한 작업 취소·프로세스 반환을 확인했다.
상세 결과는 기존 `.local/launch/runs/`와 Windows owner의 동일 run ID로 조회한다.
현재 발견 범위와 연결 실패는 `nodes status`가 기준이다. 테이블 Jetson의 기존 tailnet
경로와 소유 문서의 LAN 경로가 모두 시간 초과했으며 회사 관측도 unreachable이었다.
별도 `airo` Jetson은 정상 관측됐으며 당시에는 회사 배정 정책 0만 읽었다.
11월 10일에 추가한 정확한 실행 owner는 아래와 같이 구분한다.

## Windows CUDA와 airo 실행 연결 — 2026-11-10

Windows의 기존 Python 3.10과 NVIDIA 드라이버를 유지하고 `D:\OMC\environments`에
별도 PyTorch 2.11.0+cu128 환경을 설치했다. 공식 PyTorch wheel의 SHA-256,
설치 package 목록과 환경 manifest를 보존한다. 설치도 기존 Windows owner 잠금과
Job Object 아래에서 RAM 4GiB·CPU 50%·30분·디스크 성장 12GiB 예산으로 실행했다.
기존 Blender·사용자 Python·GUI 세션은 변경하지 않았다.

`torch-inference-bundle`과 `torch-training-bundle`은 개인 Windows의 CUDA 작업이다.
새 요청 직전 GPU UUID·현재 사용량·owner 판본을 확인하고, PyTorch allocator 최대
4GiB와 별도 GPU 여유 2GiB를 요구한다. GPU 사용률이 20%를 넘으면 새 작업을 보류한다.
같은 owner의 CPU/GPU 작업은 직렬이고, 작업의 호스트 RAM 기본값은 4GiB다.
이 한도는 PyTorch allocator에 적용하며 CUDA의 모든 외부 할당을 제한하는 장치 전체
OS quota가 아니다. 정확한 범위는 [PyTorch memory API](https://docs.pytorch.org/docs/stable/generated/torch.cuda.memory.set_per_process_memory_fraction.html)를 따른다.

```sh
omc launch plan torch-inference-bundle
omc launch run torch-inference-bundle --input gpu-input.json --id infer-001
omc launch run torch-training-bundle --input gpu-input.json --id train-001
omc launch reconcile train-001
omc launch cancel train-001
```

입력은 `omc-gpu-python-bundle/1`의 `files`(명시적 Python 파일), `entrypoint`,
`parameters`다. 전체 1MiB·파일 128개 제한을 유지한다. entrypoint에는 `OMC_INPUT`으로
parameters가 전달되고, `OMC_RESULT`를 지정하면 JSON으로 반환한다. inference는
`torch.inference_mode()`로, training은 gradient를 켠 상태로 실행한다. 사용자가 맡긴
신뢰한 소스를 실행하는 경로이며, 기존 CPU owner와 마찬가지로 untrusted-code sandbox는 아니다.
모델·외부 패키지·대용량 데이터가 필요하면 해당 프로젝트의 판본·입력 계약으로 별도 준비한다.

```json
{"schema":"omc-gpu-python-bundle/1","files":{"main.py":"import torch\nx=torch.tensor(OMC_INPUT['values'],device='cuda')\nOMC_RESULT={'sum':x.sum().item()}\n"},"entrypoint":"main.py","parameters":{"values":[1,2,3]}}
```

실물 검증은 `gpu-inference-20261110`의 GPU/CPU 결과 일치(최대 차이 약 3.81e-6),
`gpu-training-20261110`의 100회 역전파·업데이트와 손실 감소,
`gpu-budget-20261110`의 4GiB allocator 한도에서 5GiB 요청 거절이다.
모두 자기 프로세스를 반환했다. 작은 기능 수용 검사이며 실제 연구 모델의 품질·속도 향상
또는 모든 GPU 라이브러리의 격리를 입증한 것은 아니다.

airo는 **회사 AILAB generic coordinator의 `max_jobs: 0`을 유지**하면서,
이 요청으로 허용한 OMC 데이터 작업만 별도 root 소유 grant에 등록했다. 같은 제어 대상을
두 조정기가 관리하지 않도록 전용 `omcedge.slice`만 제어한다. KG·VPN·카메라·상주 서비스의
설정이나 프로세스는 변경하지 않는다. 회사 노드로 프로젝트 Python 소스·private key를
보내지 않으며 기존 `systemd-run`, `flock`, `sha256sum`, `gzip`만 실행한다.

구형 cgroup v1에서 `MemorySwapMax=0` 선언이 실제 swap 제한으로 적용되지 않는 것을
확인했다. 따라서 실제 `memory.limit_in_bytes`와 `memory.memsw.limit_in_bytes`가 모두
512MiB인지 읽고, 둘 중 하나라도 다르면 실행을 거절한다. 이는 RAM+swap 합계 한도이며
swap 사용량 0이라는 주장이 아니다. CPU 0.5코어·동시 작업 1개·호스트 RAM 여유 4GiB,
작업 120초·입력 1MiB·retained data 256MiB와 native unit 최대 64개를 적용한다.
별도 부팅 unit이 같은 combined limit을 준비하도록 등록했으며 실제 재부팅 시험은 하지 않았다.

```sh
omc launch plan gzip-stdin --on airo
omc launch run gzip-stdin --on airo --input observation.json --id edge-compress-001
omc launch reconcile edge-compress-001
omc launch retire edge-compress-001
```

native 입력·출력은 정확한 run 디렉터리에 보관한다. SSH 응답이 끊겨도 재실행하지 않고
같은 unit의 InvocationID·종료 상태와 저장 결과를 조회한다. gzip은 복원 바이트, sha256sum은
기대 해시를 확인한다. `retire`는 확인된 자기 unit만 반환하고 native 파일과 로컬 결과는
보존한다. 실제 `airo-observation-compress-native-20261110`에서 자원 관측 데이터의
압축·복원 일치와 native 종료·재조회·unit 반환을 확인했다. 최초 pipe+wait 방식의 호출
대기 실패는 원래 run에 보존하고, 저장 결과 기반 방식으로 수정했다.

재현 설치는 `deploy/configure_windows_owner.py --apply --gpu-environment <검증된 환경>`과
`deploy/configure_edge_owner.py --apply`다. Windows는 기존 owner 정책·철회와 미확정 run을
검사하고, airo는 현재 root 파일의 정확한 판본을 확인한다. rollback은 active 작업이 없는
상태에서 보관된 catalog와 owner 정책·unit 판본을 함께 복원한다. 다른 native 실행기의
정책이나 실행 이력을 과거 사본으로 되감지 않는다.

테이블 Jetson `airobotics-1`은 회사 tailnet 목록의 `100.64.0.28`에서 online으로 표시됐으나
실제 Tailscale ping과 SSH는 응답하지 않았다. 기존 개인 tailnet·등록 LAN·회사 gateway
경유 실패와 구별해 기록하며, 목록의 online을 통신 복구로 표시하지 않는다. 장비의 현재
위치·전원·공유기 연결 및 장비 쪽 SSH/tailscaled 확인이 필요하다. 이 상태에서 해당 장비의
workload를 배정하거나 VPN/방화벽을 추측해 변경하지 않는다.

이번 회귀 묶음은 86개 중 81개 통과·Windows 전용 4개 제외·과거 argv 형태의 테스트
fixture 1개 오류였다. fixture를 현재 Windows task 계약으로 고친 뒤 해당 선택·대체
검사는 통과했다. 전체 재실행은 공용 실행기의 CPU/RAM admission 대기가 만료되어
시작되지 않았다. GPU 추론·학습·allocator 거절과 airo 실행·재조회·취소·반납의 실제
검증 결과는 위 run ID 및 기존 `.local/launch/`에 보존한다.

## 설치 중 임시 파일 교체 경합 수정 — 2026-11-10

VES Live2D 제작 환경을 개인 Windows에 준비하던 중, venv가 `.pyc` 임시 파일을
교체하는 순간 실행기의 `is_file()` 이후 `stat()`가 실패해 작업이 종료됐다.
이미 옮긴 입력 41개의 바이트·해시는 보존했고, 해당 Python 프로세스가 남지 않은
것과 owner 잠금 반환을 확인한 뒤 복구했다.

용량 표본 계산은 파일마다 한 번의 `stat()`를 사용하며, 조회 사이 사라진 파일·
디렉터리의 `FileNotFoundError`만 허용한다. 권한·장치 I/O 오류는 계속 실패한다.
기존 디스크 한도 비교, Job Object RAM·CPU·시간 제한과 owner 정책은 유지한다.
표본 방식의 용량 검사이며 파일시스템 hard quota라는 의미는 아니다.

개인 Windows의 `ves-live2d-owner-churn-20261110`에서 9개 검사가 통과했다.
임시 파일 생성·삭제 중 정상 종료, RAM 초과 거절, 시간 제한, 정확한 작업 취소와
모든 자식 반환을 실제로 확인했다. 정책 SHA는 기존
`8f1f7eaa4a710856ed960b9e4ca71fe187c6c1201cb81f40b6772adc39204f4c`를 유지하며,
실행기 SHA는 `88f9e7759b7d5ecb5ed74e5525f2a6f92fda7af85d9663e49b613308ce7e0bfd`다.
기존 GPU 환경·사용자 GUI·다른 서비스는 이 변경 대상이 아니다.

## HOH 평가 VM 실행 연결 — 2026-11-10

dev-01의 40GiB LXC에서 메모리 입장이 막혀도 이미 별도 할당된 평가 VM의
여유를 사용할 수 있도록 `inspect-eval-01`을 기존 `cluster-job`에 연결했다.
별도 조정기나 메모리 풀을 만들지 않는다. 기존 `inspect-view`와 SUPULLIM runner는
유지하며 전용 비로그인 `hoh-ci` 계정으로 HOH의 고정 작업만 실행한다.
실제 소스·Engine pin·입력 archive hash와 원래 revision은 기존 OMC 실행 기록에 남는다.

VM 전체 12GiB 중 작업 합계는 최대 4GiB, 동시 작업 1개, CPU 2개분, 최대 60분이다.
입장 때 가용 RAM에서 작업 요구량 외 4GiB를 남긴다. Linux cgroup의 `memory.max`와
swap 0을 작업 내부에서 다시 확인한다. 기존 사용자의 home은 가리고 새 작업에
`OOMScoreAdjust=1000`을 적용한다. 기존 서비스의 메모리 한도·프로세스는 변경하지 않는다.
작업당 디스크 4GiB, retained data 24GiB, 여유 20GiB를 검사한다. 작업·캐시는 VM의
기존 HDD 기반 root에 둔다. 디스크 검사는 표본 방식이며 자동 삭제나 파일시스템 quota가 아니다.

재현 설치는 다음 명령이다. 현재 owner에 active/미확정 작업이 있으면 업그레이드를 거절한다.
기존 정책과 다른 노드의 동시 등록을 보존하고 선택한 노드의 binding만 갱신한다.

```sh
python3 deploy/configure_eval_owner.py --ssh inspect-eval-01 \
  --root /var/lib/omc-hoh-worker --worker ../HOH/scripts/cluster-ci-worker.py \
  --node-binary /var/lib/omc-hoh-worker/workspace/tools/node-v24.21.0-linux-x64/bin/node \
  --uv-binary /var/lib/omc-hoh-worker/workspace/tools/uv --apply
omc launch show hoh-eval-python-ccdbc2a-20261110
omc launch show hoh-eval-auto-contract-20261110
python3 -m unittest tests.test_eval_owner tests.test_cluster_job
```

첫 설치에는 먼저 `hoh-ci-toolchain`으로 공식 해시를 확인한 Node와 선택한 uv를 준비한다.
bootstrap source는 `cluster_owner.stage`로 전달하며 일반 소스와 같은 archive 한도를 따른다.
HOH의 기존 `.usl/local/server-ci/cluster.json`은 이 VM을 네 번째 후보로 포함하고
Linux 경계 검사에 우선 사용한다. 그 설정을 소비하는 기존 HOH CI와 원격 owner가
최종 입장을 판단한다. 설치 자체가 HOH CI 타이머를 시작하거나 제품을 배포하지 않는다.

고정 revision `ccdbc2a803465f3852d90d387d62088fb47c655f`에서 toolchain 설치,
Linux 경계 22개, Python 백엔드 507개·subtest 94개, 추천 검사 16개가 통과했다.
백엔드 10개·추천 1개는 제외됐고 RDFLib deprecation 경고 3개는 남았다.
Linux 경계는 최초 1GiB 실행과 실제 설정의 512MiB 선호 노드 선택 모두 성공했다.
로컬 adapter 회귀 7개도 통과했다. Linux peak RAM은 이 실행기에서 미측정이다.
전체 HOH CI·브라우저·운영 배포의 합격 증거로 확대하지 않는다.

기존 HOH 조정기의 `b6a4167de848` 실행에서도 Linux 검사가 이 VM을 선택해 성공했다.
같은 조정기는 백엔드 smoke·Interface 코드 실패를 보존했다. HOH-Engine의 누락된
사설 cluster 설정도 기존 owner에 연결했으며 `b2996be51c99`의 Node 검사는
mac-operator, Python 검사는 평가 VM에서 모두 성공했다. 기존 CI timer는 active/enabled로
복귀했다. HOH 로컬 HEAD가 origin/main과 다를 때에는 원래 커밋 일치 조건을 유지하며,
다른 작업자의 커밋을 자동 push/reset하지 않는다. 이 조건의 실패는 자원 부족과 구별한다.

저장소 진단에서는 등록 cold 자료 61개가 이미 bulk에 있었다. dev-01 root만
공식 `pct fstrim 307 --ignore-mountpoints 1`로 미사용 블록을 반환한 전후 공유
thin pool은 92.07% → 91.04%였다. TRIM이 보고한 35.3GiB를 실제 회수량으로 세지 않는다.
pool 압력은 남아 있으므로 새 빌드 산출물은 각 worker의 예산 안에 배치한다.
사용자 자료·snapshot 삭제, 서비스 중지, 기존 guard의 reserve 하향은 수행하지 않았다.

공식 동작 기준은 [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html),
[자원 요구량과 노드 배정](https://kubernetes.io/docs/concepts/configuration/manage-resources-containers/),
[Proxmox pct](https://github.com/proxmox/pve-docs/blob/master/generated/pct.1-synopsis.adoc)다.
이는 기존 실행 경로의 구현·관측이며 Kubernetes 도입이나 표준 인증을 뜻하지 않는다.

## CI 저장소 보존과 실제 배정 조건 — 2026-11-10 후속

`cluster-job`의 새 `maintain_successful_ci` 정책은 검증된 성공 CI의 `source`와 `tmp`만
회수한다. 작업 종료, 성공한 단계 결과, 같은 revision·archive hash, 읽을 수 있는 요청·로그,
원본 archive의 실제 SHA-256과 현재 디렉터리 binding을 확인한다. 실행 기록·결과·로그는
유지하고 실패·취소·미확정·acceptance·toolchain 작업은 보존한다. 단순 경과 시간으로 지우지 않는다.
입력 archive는 저장소별 최근 성공 두 판본, 실패/실행 중 참조, 미실행 입력과 최근 10분 내
staging lease를 보존한다. 회수한 성공 입력은 필요할 때 같은 Git exporter로 다시 준비한다.
같은 완료 run의 조회는 입력 cache가 회수된 뒤에도 실행을 반복하지 않는다.

기존 설치기에서 `--maintain-successful-ci`로 활성화하고 `--no-maintain-successful-ci`로
새 회수를 중단한다. `omc launch maintain --node <등록 노드>`가 명시적 진입점이며,
활성화된 owner는 staging·입장 전·작업 종료에도 같은 잠금과 검사를 사용한다.
`status`는 실제 backing volume 여유와 retained byte 한도를 배정 전에 노출한다.
표시된 scratch bytes는 파일 논리 크기이며 물리 SSD 회수량·hardlink 절약량으로 합산하지 않는다.

평가 VM에서 기존 성공 8개 약 1.14GB 논리 scratch를 회수했고 실패 자료는 보존했다.
`ci-retention-eval-20261110`은 실제 Engine Python 검사 성공 후 약 60MB scratch를 회수하면서
동일 결과와 로그를 반환했다. 경계·동일 ID·보존·입장·native 업그레이드 회귀 20개가 통과했다.
확장된 로컬 실행기 회귀는 shared admission의 선행 요청 대기가 만료되어 시작되지 않았다.

전체 백엔드 검사는 평가 VM의 HDD/NFS에서 20분을 초과했다. 이 실측에 따라 평가 VM의
`hoh-ci-backend` profile을 제거하고 Linux 경계·Python·Engine 검사에 사용한다.
반복 SSH 시간 초과가 관측된 MacBook은 개인 등록을 보존하되 HOH/Engine 자동 CI 후보에서
제외했다. 자동 CI는 Windows Linux worker, Mac mini, 평가 VM의 기존 세 owner를 사용한다.
메모리 여유만으로 모든 작업을 같은 성능의 후보라고 간주하지 않는다.

Windows Ubuntu의 가상 ext4 여유 약 1TB와 달리 실제 C: 여유는 약 9GB였고,
D:에는 약 190GiB가 남았다. 두 볼륨 모두 NVMe SSD로 관측했다. C: 디스크 입장 거절을
우회하지 않고 D:의 별도 `OMC-CI` 배포판으로 전용 CI 자료를 검증 이전한다.
Microsoft의 `wsl --install --name --location --no-launch` 경로를 사용하며,
기존 Ubuntu·docker-desktop 등록과 사용자 home 전체를 복제하거나 삭제하지 않는다.
실행 시점의 실제 cutover·검사 결과는 같은 절의 후속 관측과 기존 owner run에서 확인한다.

공식 근거: [WSL 디스크의 가상/물리 용량](https://learn.microsoft.com/en-us/windows/wsl/disk-space),
[WSL 관리 명령](https://learn.microsoft.com/en-us/windows/wsl/basic-commands),
[Kubernetes 압력 회수](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/).
Kubernetes descheduler도 임의 프로세스의 RAM·디스크를 투명하게 옮기지 않고,
재생성 가능한 workload를 내보낸 뒤 scheduler에 재배정을 맡긴다.
[공식 descheduler 설명](https://github.com/kubernetes-sigs/descheduler).


D: 이전은 전체 archive SHA-256 및 GNU tar의 내용·소유권·mode·ACL/xattr 대조 뒤
`OMC-CI` binding으로 전환했다. 실제 backing volume 여유 약 181GiB와 reserve 조건을 확인했다.
`hoh-backend-d-storage-20261110`의 동일 `e3b76ff8f368` 입력에서 단위 검사 890개 통과·26개 제외,
타입·Engine 동일성·빌드가 통과했다. 단위 검사는 129.33초, 빌드는 11.39초였다.
owner 실행은 173.22초였으며 사전 디스크 집계·전송 시간은 이 시간에 포함하지 않는다.
smoke는 public hub 세 경로의 503/200 불일치로 실패했다. 이를 인프라 성공으로 덮어쓰지 않는다.

Linux peak는 미관측이면 null이며 실제 systemd slice 경로의 `memory.peak`를 읽는다.
이전하는 동안 실행한 백엔드의 수동 커널 관측은 2,421,321,728 bytes였고 최종 peak는 아니다.
운영자가 이 구분을 확인하는 입력은 사설 `.local/ops/hoh-vm309/storage-followup.json`과 위 run이다.
상태 조회에서 전체 NTFS/NFS 트리를 반복 순회하지 않는다. 최근 5분의 같은 정책에 묶인
사용량 표본만 상태에 표시하고, 없으면 null로 표시한다. 실제 입장은 owner 잠금 아래에서
새로 전체 사용량을 확인한다. 회수는 이전 표본을 무효화한다. 기존 reserve를 낮추지 않았다.

D:의 `OMC/cluster/workspace-move.json`과 `ci-native-move-20261110.tar`는 이전 복구 근거다.
원래 Ubuntu의 전용 CI 자료도 보존했다. 과거 source root를 되돌릴 때에는 새 실행 중지·
작업 종료 확인과 새 결과/캐시 보존을 먼저 하고, 기존 owner installer로 정책·배포판 binding을
함께 바꿔야 한다. 이전 catalog 전체로 다른 노드의 후속 변경을 되감지 않는다.

최종 `hoh-d-final-contract-20261110`은 D: worker에서 성공했고 관측된 cgroup peak는
350,392,320 bytes였다(512MiB 제한). 결과·로그를 보존하면서 약 123MB 논리 scratch를
자동 회수했다. CI timer는 active/enabled로 복귀했다. 평가 VM의 진행 중 다른 acceptance
작업은 native upgrade guard가 보존했다. 이미 설치된 회수 정책은 동작하며 마지막 peak
경로 보완의 재설치는 idle 상태에서만 가능하다.

## CI 입력 보관·실행 복구 — 2026-11-11

HOH 후속 배포·검증 요청에 따라 네 CI owner의 저장 차단을 조사했다. 실제 디스크 여유와
별개로 2GiB 입력 한도가 찼고, 구판 stage는 실제 입력 크기 대신 256MiB를 요구했다.
입력 크기를 명시해 기존 상한 안에서 검사하도록 맞췄다. Mac·평가 VM에는 기존에 고정한
`rdflib==7.2.1`·`pyshacl==0.30.1` 실행 의존성 보완도 같은 CI worker로 반영했다.
Windows의 기존 feedback dispatcher와 작업·도구 등록은 유지했다.

`launch maintain --compact-archive SHA256`은 idle owner에서 종료된 CI 입력 하나만 gzip으로
보관한다. 원래 tar의 SHA-256을 압축 전후에 대조하고 원래 바이트 식별자로 계속 실행한다.
실패 결과·로그·작업 디렉터리는 지우지 않으며 실행 중 입력, 최근 staging lease, 미제출 입력,
acceptance 및 다른 native build가 참조하는 base는 제외한다. 실제로 843,697,360 bytes의
입력 보관량을 줄였고 Mac의 압축된 Engine 입력으로 원래 21개 검사를 다시 통과했다.
기존 성공 자료의 정상 보존 정책은 별도로 유지한다.

평가 VM의 이전 전송은 목표 입력에 0바이트 `.incoming`을 남겼다.
`--repair-empty-stage SHA256`은 잠금 아래에서 오래된 빈 파일·실행 참조 부재·inode·내용을
확인하고 검사 영수증을 남긴 뒤 그 빈 임시 파일만 정리한다. 내용이 있는 부분 전송은 거절한다.
관련 저장·실행 경계 검사는 32개 통과했다. 설치기는 원래 worker와 자원 설정을 보존하고
현재 owner 판본·idle 상태를 대조하며, 다른 세션의 진행 중 실행은 변경하지 않는다.

압축 뒤에도 새 입력·실패 근거를 함께 보존할 여유가 필요했다. 실제 root/workspace/backing
여유를 확인해 개인 Windows·Mac mini·평가 VM의 입력 한도를 2→3GiB로 조정했다.
Windows는 약 15.30GB 보관량과 작업당 2GiB 요구가 기존 16GiB를 초과했으므로 전체 보관
예산을 24GiB로 조정했다. 당시 실제 D: 여유는 약 182GB였다. 이 수치는 위임된 작업 안의
SECONDARY_AI 운영 선택이며 사용자 원문에 있던 수치로 취급하지 않는다. DGX의 저장 한도,
모든 노드의 RAM·CPU·작업당 용량·디스크 보호 여유는 유지했다. 변경 도구는
`deploy/configure_cluster_storage.py`; 지정된 저장 필드만 바뀌는지와 물리 여유를 확인한다.

운영판 `4fc60f748159db37396cf70928c5c87f87974cbf`의 최종 CI 15단계는 DGX 백엔드,
Mac UI, Windows Python 및 평가 VM Linux 경계 검사로 통과했다. 네 노드 모두 입력 준비에
성공했고 `stageErrors`는 비어 있다. 앞선 같은 입력을 Windows에
새로 전송하고 `ci-storage-recovered-windows-20261111-02`의 실제 Linux 경계 검사도
통과했다. 앞선 저장 대기와 Mac의 의존성 실패는 그대로 보존한다. 자동 CI timer를 재개했다.

기존 HOH rollout 담당 작업의 공개 재검증 `hoh-compact-public-4fc60f7-06`은 Windows에서
301개(123·107·15·25·31) 검사를 통과했고 운영 receipt는 `DONE_ROLLBACK_RETAINED`다.
마지막 계정 검사는 목적을 마친 별도 브라우저 context를 닫아 같은 PID/RAM 제한 안에서
로그아웃까지 검증했다. 앱 판본을 바꾸거나 실패한 검사를 성공으로 재표기하지 않았다.
정확한 before/after·owner 정책·실행 및 운영 근거는 ignored
`.local/ops/ci-storage-20261111/result.json`에 연결한다.

## 노드 수명 연구의 native 연결 — 2026-11-12

연구용 SQLite owner를 운영에 추가하지 않고 기존 `cluster_job`의 admission·stage·worker·
maintenance·show 경로를 보완했다. `storage_binding`을 설정한 owner는 root/work/cache/backing
경로의 mount target·filesystem root·filesystem UUID를 정책 판본에 결속한다. UUID가 없는
WSL 9p 경로는 mount source를 별도 종류로 표시한다. 이 값은 물리 디스크 GUID나 VHDX
위치의 증명이 아니다. [findmnt 공식 매뉴얼](https://man7.org/linux/man-pages/man8/findmnt.8.html)의
명시적 JSON/컬럼 출력을 쓰며, inode 관측이 신뢰 가능한 파일시스템에는 32,768개 여유를
적용한다. 9p의 합성 inode 수치는 검증된 여유로 표시하지 않는다.

새 실행은 boot ID와 supervisor 시작 시각을 기존 run에 함께 보관한다. `launch reconcile`이
실제 boot 변경과 old unit/cgroup 부재를 확인하면 실패한 실행의 예약을 종결한다. 외부 효과는
UNKNOWN으로 남기고 자동 재실행하지 않는다. 같은 boot에서는 원래 supervisor가 종료됐고
정확한 native invocation도 끝났다는 증거가 있어야 한다. 오래된 PID·시간 경과만으로
예약을 지우지 않으며 과거 신원 없는 run은 자동 복구 대상으로 승격하지 않는다.

`deploy/bind_cluster_storage.py`는 등록된 개인 평가 VM/WSL owner에만 적용한다. 기존
worker·작업·계정·RAM/CPU/보관 한도는 유지하고, owner/stage 잠금 아래 idle 상태를 다시
검사한다. 원천이 일치하는 native 회귀 결과가 있어야 적용한다. 설치 의도와 전후 정책 해시를
먼저 보존하므로 원격 정책 반영 뒤 catalog 응답을 잃어도 **같은 operation ID**로 이어간다.
다른 의도로 ID를 재사용하거나 중간에 바뀐 정책을 덮는 요청은 거절한다.

새 disk request protocol은 프로그램의 `max_disk_bytes`와 기존 owner `max_run_bytes` 중
작은 상한을 해당 실행의 `disk_bytes`로 고정한다. 계획·원자 입장·실행 중 사용량 검사·결과
재조회가 같은 값을 사용하고, 다른 활성 실행의 선언 디스크도 보수적으로 합산한다.
가령 64MiB 회귀 검사를 위해 owner 최대치 2GiB를 매번 요구하지 않는다. legacy node는
기존 계약을 유지한다. 이는 기존 주기적 사용량 검사를 세분화한 것이며 filesystem hard
quota나 전체 호스트 여유의 보장은 아니다.

```sh
python3 deploy/bind_cluster_storage.py --help
# --apply 전에는 읽기 전용 계획이다. verification은 실제 회귀 실행의 보존 경로다.
python3 deploy/bind_cluster_storage.py --node inspect-eval-01 --operation-id UNIQUE_ID
python3 deploy/bind_cluster_storage.py --node inspect-eval-01 --operation-id UNIQUE_ID --verification VERIFIED_RUN --apply
```

이는 일반 신규 PC 자동 가입, 모든 플랫폼의 물리 RAM 공동 예약, 실행 도중의 특권 mount
교체에 대한 완전한 보호나 HSWM W 학습을 구현한 것이 아니다. 기존 native source/결과 ID와
표준 그래프의 node/profile/relation UID를 유지하며 실제 적용·관측 범위는
[이번 작업 기록](../records/2026-11-12/node-owner-integration/README.md)을 따른다.

## 실패 보관본 회수와 실행기 배포 — 2026-11-22

HOH 세션 요구(openmsg c44674ac): maintenance가 실패·미검증 run의 archive와 scratch를 무기한 보관해 보관 한도가 다시 찼다.
같은 저장소·같은 작업 그룹에 **더 새로운 검증된 성공**이 있는 실패 run은 이제 `source`·`tmp` scratch를 정리하고 보관 슬롯에서 빠진다.
`request.json`·`stdout`·`stderr`·`task-result.json`은 남고 run 기록에 `retired_as: SUPERSEDED_FAILURE`가 붙는다.
task-result가 없거나 저장소·그룹을 알 수 없거나 이후 성공이 없는 실패, 활성·미확정 run은 그대로 둔다.

`deploy/install_cluster_runner.py`는 저장소의 `cluster_job.py`를 새 실행기 릴리스로 설치한다. owner의 현재 실행기가 이 파일의 커밋된 이전 판본일 때만 설치하므로 owner별 패치를 잃지 않는다.
평가 VM과 WSL owner에 `772eb005…`를 설치했다. Mac 두 대는 별도 패치 실행기라 거절됐다. DGX는 `deploy/extend_dgx_ci.py`로 `85f9b926…`이 들어갔다.
DGX에서 바로 maintenance를 돌린 결과, 밀린 실패 21개의 scratch 6.36 GB와 archive 19개가 정리돼 보관본이 2.12 GB에서 0.22 GB가 됐다. 한도 2 GiB는 올리지 않았다.

### CHU·CHU_OS DGX aarch64 관측 — 2026-11-22

`python3 scripts/chu_ci.py <CHU|CHU_OS> <commit> --id <id>`로 실행했다. archive에는 커밋 트리와 그 이력의 git bundle이 들어간다(사용자 체크아웃에 ref를 만들지 않는다).
worker는 원래 커밋을 HEAD로 복원하고 `CLAUDE.md` 링크를 되살린다. job TMPDIR는 unit의 private `/tmp`다.

| 저장소 | 실행 | 결과 |
|---|---|---|
| CHU `b41c83d` | `chu-dgx-20261122-04` | **34/34 PASS**, `ok: true`, native 37초 |
| CHU_OS `a1b0cdb` | `chu-os-dgx-20261122-05` | 39/41 PASS, native 153초, peak 2.9 GiB |

CHU_OS에 남은 실패는 CHU 코드나 플랫폼의 성질이다.
- `core-test`: 19개. `kernel/src/grant/linux.rs`의 `UnitSpec::command_with`가 x86_64가 아니면 `Unsupported`를 돌려줘 `Budget::validate`가 `Invalid("execution budget")`로 실패한다.
- `python-tests`: 7개. uv aarch64 CPython 3.13.5에 `os.pidfd_open`이 없어 5개, DGX `debugfs 1.47.0` 미지원 1개, 정규식 불일치 1개다.

앞선 실행에서 드러난 OMC 쪽 원인(git 저장소 없음, 이력 없음, `.venv` 외부 링크, 긴 TMPDIR의 AF_UNIX 경로)은 고쳤다. 툴체인은 owner 캐시에 남아 재실행의 bootstrap은 몇 초다.
