# HOH 수용 검사와 CT307 SSD 회수

## 배포 수용 검사

`omc trinity diagnose hoh-ci-acceptance`로 후보의 실행기 신원, 보관 예산, 물리 풀 상태를 확인한다. 평가 VM의 루트 여유량과 CI 소유자의 `max_retained_bytes`는 별도 한도다. 소스 업로드 뒤에는 작업에 필요한 증가량까지 포함해 입장을 다시 검사한다.

설치된 기본 카탈로그 옆의 비공개 등록 파일 `hoh-admission-recovery.json`이 이 평가 VM을 지정하면 일반 `omc launch run`도 새 수용 요청에서 필요한 복구를 수행한다. 다른 노드가 먼저 배정되거나 기존 실행 ID·고정 티켓을 사용하는 경우 원래 요청을 따른다. 명시적으로 복구를 요청할 때는 다음 명령을 사용한다. `INPUT_JSON`에는 실제 stage 영수증의 `archive_sha256`와 HOH의 원래 `revision`이 들어간다.

```sh
omc launch run hoh-ci-acceptance --on inspect-eval-01 --recover-admission \
  --input "$INPUT_JSON" --id "$NEW_RUN_ID"
```

이 경로는 같은 평가 VM에 다음 순서를 적용한다.

1. 등록된 실행기가 `INTERPRETER_CHANGED`를 반환하면 Ubuntu 보안 저장소의 서명, 발행 시각, 패키지 색인 SHA-256, 설치된 버전의 배포 패키지, 패키지 안의 Python 바이트를 대조한다. 실행기·작업기·기존 정책이 일치하고 미종료 작업이 없을 때 소유자 잠금 안에서 Python 핀만 갱신한다. 이전 카탈로그와 정책을 보관하고 새 소유자의 응답을 읽은 뒤 카탈로그를 공개한다.
2. 이전 작업이 입장 표본을 남긴 뒤 캐시를 생성할 수 있으므로, 선택된 평가 VM에서 매 새 제출 직전에 네이티브 소유자의 계산 함수로 전체 보관량을 다시 측정한다. 새 요청의 여유가 부족하면 두 캐시의 동일 Chromium·FFmpeg 배포본부터 비교한다. 파일 내용과 실행 권한이 일치하면 소유자 전용 읽기 전용 사본으로 연결하고 원래 두 경로에서 작업 계정의 실행 파일 접근을 확인한다. 설치별 잠금과 버전 정보는 각각 보존한다. 더 많은 공간이 필요하면 설치가 끝난 npm·APT 다운로드 캐시부터 살피고, 이어서 배포 번들로 재생성할 수 있는 런타임 캐시를 CT307 전용 HDD에 gzip tar로 보관한다. HDD에서 다시 읽은 SHA-256과 원격 원본에서 다시 만든 tar의 SHA-256이 일치할 때만 해당 캐시를 회수한다. 각 회수 뒤 실측 여유가 요청량을 만족하면 멈춘다.
3. 기존 OMC 실행 경로가 원본 revision·입력 해시와 실제 실행 예산을 다시 확인하고 결과를 기록한다. 기존 실행 ID, 고정 계획표, 다른 카탈로그와 다른 노드에는 이 복구 옵션을 사용할 수 없다. 운영 서비스의 전환은 HOH 소유자의 별도 절차를 따른다.

보관 영수증과 복원 가능한 tar는 `/srv/omc-cold/recovery-1000/eval-ci-cache/`에 있다. 영수증의 SHA-256은 gzip을 풀어 얻은 tar 전체의 해시다. `gzip -dc ARCHIVE.tar.gz | sha256sum`으로 대조할 수 있다. 과거 CI 요청과 성공·실패 영수증은 원래 실행 위치에 남는다.

## CT307의 기존 임시 데이터

CT307의 전용 ext4 볼륨은 PVE의 `data20tb-backup`에 있다. `relocate_cold_tree.py`는 PVE 등록과 게스트의 실제 loop backing file을 모두 확인한다. 이전할 경로는 `/var/tmp/orca` 아래의 닫힌 HSWM 임시 트리 한 개로 지정한다.

```sh
python3 deploy/relocate_cold_tree.py "$CLOSED_TREE"
python3 deploy/relocate_cold_tree.py "$CLOSED_TREE" --apply
```

파일 수·크기·최근 쓰기·열린 파일·메모리 매핑을 검사한 뒤 대상을 복사한다. 파일별 SHA-256, 소유자·모드·시각, ACL·확장 속성을 비교하고 원래 경로를 원자적으로 전환한다. 이전 inode와 새 데이터 확인이 끝나면 SSD 사본을 회수한다. 중단 시 같은 경로로 같은 명령을 실행해 영수증에서 이어간다. 영수증의 `RELOCATED`와 `omc launch pool-status`의 새 표본을 함께 확인한다. 원본 바이트 합계와 물리 풀 감소량은 각각 기록한다.


등록한 `omc-cold-tree-recovery.timer`는 이전 회차 종료 후 30분 간격으로 물리 풀 압력을 확인한다. 회차당 한 개의 닫힌 HSWM 작업만 처리하며, 중단된 영수증을 먼저 확인한다. 한 번에 최대 16개 후보를 조회하고 다음 시작 위치를 보관한다. 표본에서 대상을 찾지 못하면 `NO_ELIGIBLE_DATA_IN_SAMPLE`, 모든 후보를 확인했다면 `NO_ELIGIBLE_DATA`를 반환한다. `systemctl --user list-timers omc-cold-tree-recovery.timer`로 다음 확인 시각을 볼 수 있다.

## HSWM 복구 판단을 두 소유자에서 조회하기

`omc trinity recovery`는 HOH 수용 검사의 실제 보관량·요청량과 CT307 물리 풀의 부족량·미완료 경로를 각각 읽는다. `decision`은 두 경로가 함께 사용하는 HSWM 프로그램의 결과다. `EVALUATE_OWNER_STEP`이면 기존 소유자가 예산과 후보를 검사할 차례다. `HOLD_UNOBSERVED`이면 해당 소유자 관측부터 복원한다. 한쪽 조회가 실패해도 다른 쪽 결과를 볼 수 있다.

등록 인터프리터 변경이 확인되면 `VERIFY_SIGNED_RUNTIME`을 먼저 반환하고 소유자의 서명 검증 절차를 거친다. `RECONCILE_SAME_OPERATION`이면 기존 영수증을 먼저 확인한다. HOH에서 검증된 사본만 남고 원격 회수 의도가 없으면 `COPY_ONLY`로 마친다. 원격 의도가 있으면 원래 항목·해시·정책을 대조해 같은 작업을 마무리한다. CT307에서 이미 공개한 경로는 압력이 해소된 뒤에도 같은 inode의 회수를 이어간다. 복사 후 전환 전이라면 정상 압력에서 원본을 유지한다. 복구를 시도했는데 새 보관량 측정에서 순여유가 늘지 않으면 `HOLD_NO_PROGRESS`를 반환한다.

`omc trinity show recovery_flow`에서 운영 함수와 논문·소스의 연결을 조회할 수 있다. `omc trinity graph`의 각 `RecoverySource`에는 원본 URL, 내려받은 파일 이름, SHA-256이 있다. 파일을 모아 둔 폴더는 `omc trinity recovery-sources --directory DIR`로 원본과 대조할 수 있다. 연구 비교와 적용 한계는 기존 리밸런싱 HOW_TO에 기록했다. [연구 원문](https://github.com/gj3447/the-great-flow/blob/main/data/research-organization/omc-hswm-recovery-protocol-20261206/HOW_TO.md)


CT307 자동 회차는 새 이동을 시작할 때 해당 물리 풀의 기준 표본을 기존 영수증에 기록한다. `RELOCATED` 뒤에는 같은 풀에서 종료 시각보다 나중에 채집된 표본을 기다린다. 용량이 같을 때만 전후 사용량 차이를 `net_pool_bytes_released`로 기록한다. 다른 작성자의 동시 쓰기도 이 차이에 포함된다. 풀이 바뀌거나 기준 표본이 없는 옛 영수증에는 과거 물리 회수량을 추정해 넣지 않는다.

## 게스트 백업 중 대기

PVE 설정의 원본 볼륨을 확인한 뒤, 게스트에 `backup` 잠금이 있고 실행 중인 `vzdump`의 PID·시작 시각과 열린 게스트별 로그가 모두 일치하면 `WAIT_FOR_BACKUP`을 반환한다. 다른 잠금, 소유자 불명 잠금, 잠금 해제 이후 아직 살아 있는 동일 게스트 작업은 보류한다. 저널 회수기는 원래 풀·볼륨·게스트와 백업 UPID를 보존하고 타이머에서 다시 확인한다. 잠금과 해당 게스트 작업이 모두 사라지면 `last_backup_reassessment`에 같은 볼륨의 새 표본이 남는다. 같은 풀의 다른 게스트는 독립적으로 평가할 수 있다.

등록한 저널의 원본 회수와 CT307 경로 전환·원본 삭제는 PVE 공유 설정 잠금 안에서 수행한다. CT307의 큰 트리를 삭제할 때는 묶음 사이에 잠금을 풀어 새 백업이 시작될 수 있게 한다. 원본 검증과 사본 전송은 이 임계 구역 밖에서 수행한다.

## 남은 SSD 용량의 후보별 근거

`omc trinity capacity`는 등록된 물리 풀과 HOH 원본 보관기, 게스트별 저널, CT307의 닫힌 임시 데이터 및 비활성 CLI 배포본을 읽는다. 항목별 원본 할당 바이트, 복사 바이트와 목적지 점검 결과를 함께 반환한다. 게스트 잠금·미관측은 `observed_source_bytes: null`로 표시한다. HOH 사전 필터의 합계와 보류한 파일은 즉시 회수 가능한 합계에서 제외한다.

저널은 소유자가 보호하는 원본과 보류 파일을 제외한 뒤 게스트당 한 회차 예산과 최대 32파일 범위에서 봉인·무결성을 검증한다. 두 목적지의 UUID·여유·게스트별 quota를 확인하고 같은 목적지의 여유는 한 번만 배분한다. CLI 배포본은 원소유자의 전체 복원 시험을 거쳐야 한다. VM 디스크 이전 시험과 LVM 자체 증설 관측은 별도로 표시한다. `gap_if_preflight_bytes_fully_reclaimed`는 원본 추정치가 전부 물리 풀 감소로 이어진 경우의 조건부 차이다. 실제 입장에는 원소유자의 새 물리 표본이 필요하다.


새 HOH 요청의 `run.json`에는 자동 등록으로 제출했는지, 입력 판본·해시, 제출 직전의 보관량·한도·요청량, HSWM 판정과 추가 회수 여부가 `admission_preflight`에 남는다. 복구가 발생한 경우 같은 작업의 사후 계측도 기록한다. 성공 여부는 기존 HOH 조정기가 브라우저 검사 결과와 소스 해시를 원래 번들에 대조해 결정한다.

평가 VM의 등록 캐시 루트에서는 `npm`, `native-npm`, `npm-native` 각각의 `_cacache`도 다운로드 캐시 대상으로 취급한다. `content-v2`와 `index-v5`를 확인하고 작업공간 이름을 포함한 tar를 독립 HDD에서 다시 읽어 대조한다. 각 npm 설치의 설정, 로그, 패키지 실행 트리는 원래 위치에 둔다.

## 실행별 보관량과 완료된 체크아웃의 콜드 티어

`omc trinity retained-growth`는 평가 실행기의 원래 32GiB 보관량을 실행 ID별로 분해한다. `source_bytes`에는 `checkout_bytes`가 포함된다. `artifact_bytes`는 검증 산출물, `receipt_bytes`는 영수증과 실행 로그다. 여러 실행이 참조하는 stage 패키지는 해시당 한 번 별도로 세고 캐시는 경로별로 센다. 합계는 잠금 아래에서 설치된 실행기의 `retained_bytes`로 다시 대조한다. 네이티브 한도는 경로별 논리 바이트다. 한 inode를 가리키는 두 파일 이름이 있으면 한도에 두 번 포함될 수 있다.

```sh
omc trinity retained-growth > first-sample.json
omc trinity retained-growth --baseline first-sample.json
```

별도 등록한 평가 VM의 콜드 티어는 PVE의 `data20tb-backup`에 있는 32GiB 가상 디스크다. 게스트에서 `/srv/omc-hoh-cold`의 장치 일련번호, Btrfs UUID와 소유권을 대조한다. 새 복사에는 4GiB의 목적지 여유를 남긴다. 루트와 콜드 볼륨은 같은 HDD 백엔드를 사용한다. 이 작업의 완료 수치는 평가 VM의 활성 작업공간 한도와 콜드 볼륨 사용량을 각각 나타낸다.

성공한 HOH 수용 작업의 요청, 작업 영수증, 원래 입력 아카이브 및 PASS 결과가 같은 실행과 판본에 묶여야 이전 대상이 된다. 이전 범위는 완료된 `source` 또는 그 아래 `repo`다. 외부 하드링크가 있는 빌드는 독립된 `repo`를 검사한다. 같은 inode의 입력 `source/native.tar.gz`와 보존된 자기 빌드 산출물은 SHA-256과 빌드 영수증을 대조해 기존 산출물을 가리키도록 연결한다. 이때 감소한 논리 사용량을 별도 물리 디스크 회수로 합산하지 않는다.

보관기는 앞선 봉인 사본에서 쓰기 가능한 Btrfs 스냅샷을 만들어 동일한 파일 데이터의 extent를 공유한다. 전용 작업 계정으로 복사한 뒤 파일별 SHA-256, 경로, 소유권·모드, 나노초 mtime, 확장 속성, 내부 하드링크와 symlink 대상을 검사하고 콜드 스냅샷을 읽기 전용으로 봉인한다. 완료된 작업의 원래 경로는 그 사본을 가리킨다. 외부 런타임 캐시를 참조하는 기존 node_modules 링크는 원래 캐시 수명을 따른다. 활성 작업과 실패 기록, 실제 배포 아카이브와 브라우저 검증 결과는 기존 소유자에게 남는다.

`omc-eval-checkout-tier.timer`는 실행 중인 작업이 끝난 뒤 주기적으로 측정하고, 다음 4GiB 요청과 운영 여유 1GiB를 목표로 오래된 작업부터 제한된 수를 이전한다. 요청 자체의 수용 기준은 기존 4GiB다. 압력으로 막힌 새 HOH 요청도 같은 보관 절차를 호출한다. 기존 복사·경로 전환·회수 영수증이 있으면 해당 작업에서 재개한다. 콜드 디스크와 작업기의 신원, 원본 inode, 공개된 subvolume UUID, 미종료 작업 및 백업 잠금이 확인되는 범위에서만 전환한다.

`deploy/eval_checkout_tier.py enroll --filesystem-uuid UUID --apply`는 미리 준비된 이 볼륨의 PVE 등록과 게스트 실제 마운트를 검증해 비공개 카탈로그 옆에 등록한다. `recover`는 이전 계획, `recover --apply`는 실행, `cycle --apply`는 전후 계측까지 수행한다. 원래 장부의 `checkout-growth/sample.json`, `last-change.json`과 `last-recovery.json`에서 최근 측정·순증감·복구 효과를 읽을 수 있다. 콜드 볼륨의 `intents/<실행 ID>.json`에 해당 사본의 해시·원본 inode·완료 단계가 남는다.

### 2026-12-07 평가 VM 실측 기록

기존 삼위일체 그래프의 `recovery_flow`에서 성부의 주기별 보관 조정, 성자의 입장 판단, 성령의 실행별 계측·체크아웃 이전을 조회한다. 같은 영역의 `observations`에는 당시 DW 평가 VM의 사건과 검증 실행이 연결돼 있다. `rdfs:seeAlso`는 HOH 참여(`hoh`), 작업 배치(`launch`), 저장소 재입장(`recovery`), 물리 풀 입장(`disk`)의 기존 책임 분류로 이어진다. 메모리 압박과 서비스 부하 분산의 판단 기준은 각각 `trinity show memory`, `trinity show routing`에서 조회한다.

```sh
python3 cli.py trinity show recovery_flow | jq '.observations[] | select(.type == "RetentionObservation") | {growthAttribution, submission, coldStorage}'
```

01:37–02:00 UTC에 보관량이 1,011,601,259바이트 증가했다. `hoh-spirit-2fa2f7a-build-01`의 소스·산출물, 공용 캐시와 입력 등을 대조한 뒤 59,436바이트가 미귀속으로 남았다. 복구 뒤 별도 요청 `hoh-retained-growth-789f535-20261207`은 4GiB 입장 기준과 브라우저 검사 49개를 통과했다. 이전 후 기존 경로에서 소스 파일 247개의 해시도 일치했다.

05:16 UTC에 32GiB 작업공간의 논리 여유는 5,361,749,824바이트였다. 5GiB 운영 목표와의 차이는 6,959,296바이트였다. 완료된 체크아웃 25건을 보관한 HDD 파일시스템의 사용량은 1,499,598,848바이트였고, 물리 SSD 풀의 순회수량은 미계측이다. 현재 작업공간 여유는 `omc trinity retained-growth`로 다시 측정한다.

그래프에는 원본 대신 다섯 영수증의 파일명과 SHA-256을 보관한다. 해당 원본을 보유한 운영자는 다음 명령으로 대조할 수 있다. `EVIDENCE_DIR`은 소유 체크아웃의 `.local/launch/retained-growth-20261207` 디렉터리다.

```sh
python3 cli.py trinity show recovery_flow |
  jq -r '.observations[] | select(.id == "omc:trinity:observation/20261207/hoh-retention") | .. | objects | select(.type == "PrivateReceipt") | "\(.sha256)  \(.fileName)"' |
  (cd "${EVIDENCE_DIR:?}" && sha256sum --check --strict)
```

### 공유 main에 반영된 판본

복구 실측은 커밋 `2c0a028`에 기록됐다. 2026-12-07 08:59:16 UTC에 공유 `main`은 `5e0e666`에서 `60a02f7`로 19커밋 전진해 당시 원격과 일치했다. 원격과 겹친 파일 2개를 포함해 미커밋 수정 20개의 내용과 권한을 대조했다. 이때 스테이징된 파일과 충돌 파일은 각각 0개였다.

`python3 cli.py trinity show knowledge`의 `observations`에서 당시 양쪽 커밋과 게시된 그래프를 조회할 수 있다. `verifiedObservation`은 위 HOH 실측을 가리킨다. 이후 도입한 [Git 게시와 기본 작업 폴더 절차](agent-rules/OWNER.md#git-handoff)로 현재 원격과의 차이를 확인한다.
