# AILAB 수집과 출처 그래프

`omc import`는 DellTower의 기존 SSH·GitHub CLI 인증으로 회사 AILAB를 읽고, 개인 OMC의 비공개 bulk 보관소에 검증된 사본을 만든다. 회사 원본의 METAHUMO 권한과 개인 작업 공간의 Dimension Walker 권한은 유지한다. 이 문서는 AI 작성 운영 안내이며 사용자 원문이나 회사 규정을 대신하지 않는다.

수집은 native Git 묶음으로 모든 공개된 브랜치·태그·도달 가능한 이력을 먼저 확보하고, GitHub 메타데이터와 첨부, 기본 브랜치 파일 펼치기, 등록 데이터로 이어진다. 각 단계는 허브와 HOW_TO/WHAT_IS 지식 모듈, 작은 저장소부터 처리한다. 라이브 조직 목록과 정확한 허브 커밋의 catalog를 대조한다. 숫자 GitHub repository ID를 정체성으로 사용하므로 이름 변경과 삭제·접근 불가를 구분한다.

## 바로 쓰기

OMC checkout에서 실행한다. `omc`가 PATH에 없으면 `python3 cli.py`로 바꾼다.

```sh
omc import status --summary
omc import coverage
omc import search 'data-locator' --limit 5
omc import read --repo AILAB_DASHBOARD --path README.md
omc import graph query --question coverage
omc import graph query --question relations
omc import assets plan
```

검색 결과에는 저장소·커밋·원본 경로·행·SHA-256·원본 링크가 붙는다. Git 묶음이 검증됐으면 native `git grep`으로 기본 브랜치를 바로 검색하고 일치한 파일의 Git blob 해시를 다시 확인한다. 파일을 펼칠 때까지 기다릴 필요가 없다. Git 묶음이 없으면 기존 파일 스냅샷을 검색한다. 검색 범위는 2 MiB 이하 텍스트 파일이며 검색에 잡히지 않았다고 원문이 없다는 뜻은 아니다.

```sh
# 수동 재개: 완료한 동일 커밋은 다시 다운로드하지 않는다.
omc import sync
omc import sync --repo AILAB_DASHBOARD --phase all
omc import sync --phase metadata
omc import sync --phase history
omc import sync --phase extras
omc import assets discover
omc import assets fetch --max-bytes 8589934592
omc import assets plan --repo SX3i_ICP_SPEC
omc import assets recover --repo SX3i_ICP_SPEC
omc import assets snapshot-current
omc import dependencies fetch
omc import lfs plan
omc import lfs fetch
omc import graph export
omc import graph check
```

수집 명령은 `proxmox-scratch`의 기존 admission을 자동 사용한다. 16 MiB로 제한한 작은 파생 RDF export는 별도 flock으로 직렬화한다. 수집기가 이미 실행 중이면 다음 수동 실행은 피하고 상태나 로그를 읽는다. 프로젝트 admission과 별도 flock이 동시 쓰기를 막는다. 완료 상태가 바뀐 뒤 저장된 그래프는 낡을 수 있으며 `graph check`는 이를 실패로 보고한다. `graph query`는 현재 검증 상태에서 새로 구성한 그래프를 질의한다.

## 자동 실행

```sh
python3 deploy/configure_ailab_sync.py --start
systemctl --user status omc-ailab-import.service omc-ailab-import.timer
journalctl --user -u omc-ailab-import.service -n 30 --no-pager
```

사용자 systemd timer는 종료 후 15분마다 최대 1분의 지연을 두고 점검한다. 초기 미수집 항목이 남으면 다음 회차를 이어가고, 수집 후에는 6시간이 지나야 갱신한다. 아직 갱신 시각이 아니면 admission이나 네트워크 호출 없이 종료한다. 한 회차는 history → LFS → metadata → extras → assets → graph export/check를 진행한다. 최근 6시간 안에 검증한 단계는 재사용하고, 시간 예산을 넘기면 다음 회차에 이어간다. 데이터 locator는 Git 묶음에서 직접 찾아 읽는다. 기본 브랜치를 개별 파일로 펼치려면 `sync --phase source`를 별도로 실행한다. 저장소 단위로 완료되므로 실행 도중에도 완료한 저장소는 검색할 수 있다.

관리 runner의 한 회차 제한은 2시간·최대 64 GiB 성장량·2 GiB RAM·swap 0이다. Git 초기 수집은 64 GiB, 후속 수집은 남은 데이터에 맞춰 12~40 GiB, 일반 갱신은 12 GiB를 예약한다. 일반 갱신의 예산은 Git·메타데이터·의존성 2 GiB, extras/LFS/등록 데이터 각 1 GiB, 현재 사본 256 MiB, DB 2 GiB, 작업 트리 4.75 GiB로 나눈다. 각 단계가 전체 예산을 따로 중복 배정하지 않는다. 실제 파일시스템 성장량과 프로젝트 cap은 native runner가 계속 검사하며 한도를 자동으로 늘리지 않는다. Linux 전송은 20 MiB/s, 수동 assets fetch의 기본 예산은 8 GiB다. 예산보다 큰 파일은 미완료로 남긴다.

Linux 데이터는 native `tar`로 묶어 전송한다. 작은 파일을 NFS에 하나씩 생성하는 지연을 피하면서 내부 파일마다 원본 SHA-256·크기를 검증한다. tar 형식이며 원래 파일 바이트·이름을 보존한다. 기존에 받은 개별 파일은 재사용하고 `asset_transfer: files`를 명시하면 기존 rsync 방식을 선택할 수 있다. 소스 공유 경로, 원본 경로 순으로 기존 locator를 사용한다.

`data/<key>/<version>/manifest.json`은 개별 `payload` 파일, `archives` 묶음, Git에서 복구한 `git_recoveries`를 함께 설명한다. 묶음 옆 JSON의 `files`는 검증된 멤버 목록이며, `mismatches`와 `missing`은 제외한다. 전체 데이터셋이 완료됐어도 일부 묶음은 `PARTIAL`일 수 있다. 빠진 파일을 다른 묶음이나 `payload`의 정확한 원문으로 보완한 경우다. 프로그램은 이 검증 목록과 SHA-256을 따르고, 완료한 tar 묶음은 표준 tar 도구로 읽거나 필요한 위치에 펼칠 수 있다.

없어진 파일은 `assets recover`로 같은 저장소의 수집된 Git 이력에서 찾는다. 파일명·크기 후보를 좁힌 뒤 **선언된 SHA-256과 정확히 같은 바이트**만 복구하고 Git object와 원본 경로를 기록한다. 다시 만든 비슷한 파일로 대체하지 않는다. 변경·누락이 확인된 동일 원본은 자동으로 반복 수신하지 않으며, 원인이 해결되면 `assets fetch --retry-gaps`로 명시해 다시 검사한다.

한 단계에서 연속 3개 수집 실패가 나면 회차를 실패로 끝낸다. 수집 중 실패는 automation.json, 수집 시작 전 native admission 거절·대기·중단은 비공개 config 옆 admission.json에 기록한다. 실행 전 거절도 연속 실패에 포함하고 세 번이면 ExecCondition이 재실행을 막는다. 감독 프로세스의 boot ID·PID·시작 시각도 확인하므로 죽은 프로세스를 실행 중으로 표시하지 않는다. 원인을 고친 후 아래 명령으로 실패 잠금을 해제하고 재개한다. 이미 같은 감독 프로세스가 살아 있으면 resume도 중복 실행하지 않는다.

```sh
python3 deploy/run_ailab_sync.py --resume

# 주기 갱신 중지. 이미 실행 중인 회차는 별도 service 상태로 확인한다.
systemctl --user disable --now omc-ailab-import.timer
```

## 도구와 저장 구조

DellTower의 `gh api`는 REST GET과 읽기용 GraphQL query만 사용하며 인증 파일을 복사하지 않는다. 기본 주소는 `delltower`, 실행 파일은 `/data/kjra/.local/bin/gh`이다. Git은 Dell의 기존 credential helper로 읽고 `/var/tmp/kjra-scratch/omc-ailab-export/<id>.git`에 독립 export cache를 만든다. 원본 checkout은 바꾸지 않는다. 무거운 원격 Git 작업은 owner의 `ailab-batch --mem 1G`를 거친다. 로컬 Git 수신 뒤 `git fsck --full`과 광고된 브랜치·태그의 정확한 ref 대조를 수행한다. 이미 받은 object는 다음 fetch에 재사용한다.

데이터 전송은 시스템의 tar/rsync/SSH, 그래프는 해시 고정한 RDFLib 7.1.4와 pySHACL 0.30.1을 사용한다. Python 패키지는 `deploy/ailab-requirements.lock`을 `uv pip sync --require-hashes`로 설치한다. 추가 장비는 비공개 설정의 `asset_hosts`에 검증한 기존 SSH 별칭·플랫폼·허용 데이터 루트를 명시한다. AIR VISION의 `D:/data/P833`는 DellTower 경유 native PowerShell 스트림으로 읽고 원본 해시를 대조했다. SSH 자격 증명은 해당 장비에 그대로 둔다. `<env:…>` 경로는 `asset_env`의 명시적인 실제 경로가 있어야 사용하며 임의 경로를 만들어 채우지 않는다.

설정은 `.local/ailab/config.json`, 실제 사본은 설정의 `store`가 가리키는 `/mnt/development/managed-dev/.../artifacts/ailab`이다. 원문·인벤토리·관계 그래프는 비공개 외부 artifact이며 OMC Git에 넣지 않는다.

| 위치 | 사용하는 명령과 역할 |
|---|---|
| `inventory.json`, `catalog/<commit>/` | catalog, sync, graph: 실제 접근 가능한 저장소와 원본 관계 주장 |
| `state/<repo-id>.json` | sync, status, search, graph: 마지막 검증 결과와 갱신 오류 |
| `sources/<repo-id>/<commit>/` | search, graph: 원본 파일과 검증 manifest |
| `file-objects/<prefix>/<blob-id>` | sync: 변경 없는 Git blob을 공유. NFS가 hardlink를 거절하면 검증한 자체 object로 symlink |
| `metadata/<repo-id>/` | 이슈·댓글·PR·리뷰 본문·리뷰 댓글·릴리스 JSON, 내용 해시별 보존 |
| `history/<repo-id>/`, `wiki/<repo-id>/` | native Git 객체·불변 ref namespace와 검증 manifest |
| `lfs/index.json`, `lfs/objects/` | 전체 이력의 LFS 객체와 저장소별 연결. native fan-out 경로로 원본 보관 |
| `locators/<repo-id>/` | Git object에서 검증해 꺼낸 데이터 선언·위치 문서 |
| `discussions/`, `release-assets/` | Discussion 본문·댓글·답글과 릴리스 첨부 원본 |
| `assets.json`, `asset-state/`, `data/` | assets: locator 검색·재개·실제 파일 해시 검증 |
| `data/<key>/<version>/chunks/` | native tar와 멤버별 검증 결과. 상태·복구·데이터 소비자가 사용 |
| `data/<key>/<version>/current/` | 선언 뒤 변경된 파일의 별도 현재 사본. 과거 해시를 대체하지 않음 |
| `dependencies/index.json`, `dependencies/<repo>/<commit>/` | 재귀 Gitlink의 정확한 커밋과 원본 URL·보관 위치 |
| `acquisition.ttl` | graph check: 마지막 검증된 RDF 산출물 |
| `automation.json` | 자동 실행 상태·결과·연속 실패 횟수 |

변경 없는 소스 커밋과 같은 메타데이터 내용은 재사용한다. 새 소스 버전의 같은 blob은 실제 바이트를 공유한다. 초기 수집본은 일반 파일일 수 있다. 자동 삭제나 보존 기간 정리는 수행하지 않으며 저장 한도에 도달하면 native admission이 중단한다.

## 그래프 계약과 검증

표준은 [DCAT 3](https://www.w3.org/TR/vocab-dcat-3/)의 DatasetSeries/Dataset/Distribution, [PROV-O](https://www.w3.org/TR/prov-o/)의 Entity/Activity/Agent, [SHACL](https://www.w3.org/TR/shacl/)을 사용한다. 로컬 계약은 `graph/ailab-import.shacl.ttl`, 실행기는 `scripts/ailab_graph.py`다. 이 표준 활용은 외부 인증이나 회사 의미 체계의 확정을 뜻하지 않는다.

repository → commit snapshot → distribution/manifest를 연결하고 acquisition activity의 도구·출처·시각을 기록한다. 회사 catalog의 관계는 `CatalogRelation` 주장으로 원본 review/confidence/관계 JSON/커밋과 함께 보존한다. 관계를 새 사용자 정설로 승격하지 않는다. 원문 `SOURCE_DOCUMENT`, 회사가 보고한 관계 `SOURCE_REPORTED`, 수집기의 관측 `SYSTEM_OBSERVATION`을 분리한다.

SHACL은 정체성, 소유 조직, 커밋·해시 형식, 단계별 관측 수, 출처와 권한 종류를 검사한다. SPARQL의 coverage/provenance/gaps/relations/history 다섯 질의가 실제 소비자다. GitCapture/GitReference/GitSnapshot은 원본 ref·Git 디렉터리·manifest 해시와 데이터 locator를 연결한다. provenance와 history 결과를 실제 manifest 상태와 정확히 대조하며 저장된 RDF와 현재 상태의 동형성도 검사한다. 소스 수집은 Git blob SHA-1과 로컬 SHA-256을 확인하고, 데이터 파일은 locator의 SHA-256과 크기를 확인한다.

```sh
omc import graph schema
python3 -m unittest tests.test_ailab_import tests.test_ailab_verify tests.test_graph_checks
# SHACL 테스트까지 실행하려면 config.json의 graph_python으로 위 unittest를 실행한다.
```

## 완료 범위

`history: VERIFIED`는 관측한 모든 브랜치·태그와 그곳에서 도달 가능한 Git 이력을 받았다는 뜻이다. 서버에서 이미 삭제되어 도달할 수 없는 커밋까지 뜻하지 않는다. `source: VERIFIED`는 지정 커밋에서 허용한 일반 파일을 펼쳐 검증했다는 뜻이다. 둘은 별도이며 history만 있어도 원문 검색이 가능하다. `extras`는 wiki, Discussions, 릴리스 첨부를 구분한다. wiki 기능이 켜져 있지만 Git endpoint가 없는 경우는 `UNAVAILABLE`로 남겨 부재와 접근 실패를 섣불리 동일시하지 않는다.

대형 Git pack의 `fsck --full`은 최대 30분으로 제한한다. 2026-11-07에는 약 11.3GB pack의
전체 검사가 기존 15분에 시간 초과해 이 내부 제한을 조정했다. 보관본 검증에서는 전체 회차의
남은 deadline이 더 짧으면 그 값을 쓰며, native 작업의 2시간·RAM·저장 예산은 유지한다.
시간 초과를 무결성 성공으로 바꾸거나 `--full` 검사를 생략하지 않는다.

LFS는 설치된 Git LFS로 모든 수집된 ref의 이력을 조사하고 원본 객체를 받아 SHA-256·크기를 검증한다. 같은 객체는 한 번만 보관한다. 서버에서 없어진 객체는 비공개 설정 `lfs_worktrees`의 명시적인 원본 작업 폴더에서 정확한 해시가 일치할 때만 복구한다. 이 경로의 근거와 실제 수신 위치는 LFS index에 남긴다. 자동 갱신은 실패한 동일 객체를 계속 재시도하지 않으며, 원인이 해결되면 `lfs fetch`로 다시 확인한다. `LfsObject`·`LfsBinding`이 객체와 각 저장소의 이력 판본을 연결한다.

외부 submodule은 `.gitmodules` 또는 고정된 원본 clone 목록의 URL에서 정확한 커밋을 수집한다. bootstrap 스크립트를 실행하지 않는다. 공개 의존 저장소는 자격 증명 없이 해당 원본에서 읽고, 기존 조직 사본이 정확한 커밋을 포함하면 재사용한다. 하위 Gitlink도 최대 4단계·100개 안에서 추적하며 한도를 넘으면 미완료로 표시한다. 외부 저장소의 모든 이력을 수집했다는 뜻은 아니다.

변경된 JSON·로그는 복사 전·후 원본 SHA-256과 사본을 대조해 별도 현재 판본으로 보관한다. 등록된 SQLite는 원본을 `mode=ro`로 열어 온라인 backup API로 일관된 사본을 만들고, 사본의 quick_check와 전송 해시를 검사한다. 원본 DB나 WAL을 교체하거나 체크포인트하지 않는다. `CurrentCapture`는 `SYSTEM_OBSERVATION`이며 과거 선언 해시와 현재 사본의 해시를 함께 기록한다. `graph query --question current`와 `dependencies`가 이 연결을 읽는다.

`coverage`의 `declared_scope_ready`는 접근 가능한 조직 Git·GitHub 내용, 등록 데이터의 현재 사본, 고정 의존성이라는 명시 범위가 준비됐는지 검사한다. 과거 해시 일치는 별도이며, 변경된 파일을 같은 원문이라고 승격하지 않는다. 추가 범위는 `extended_checks`에서 분리해 판정한다. 실제 보관 바이트의 재검증, 복원 실행, 소유자에 등록된 작업 트리, 실행 중인 Dell 애플리케이션 DB·객체 저장소를 모두 확인해야 `snapshot_ready`가 참이다. `operational_ready`는 여기에 자동화의 신선도와 실패 상태까지 확인한다. 인증 실패와 미수집 경로는 `database_gaps`·`worktree_gaps`에 남는다. 원천에서 도달할 수 없는 Git 객체와 외부 의존 저장소의 전체 이력은 이 범위 밖이다. 따라서 수집 범위의 준비와 OMC 전체 기능의 완성을 동일시하지 않는다.

파일 펼치기와 검색은 `.env`·키·인증 관련 경로를 제외한다. Git 이력 사본은 원본 Git object를 보존하며 일반 문서나 과거 커밋 안의 모든 비밀을 자동 판별한다고 보장하지 않는다.

데이터는 Git 또는 펼친 소스에서 발견한 `*_data_locations.json`의 정확한 해시·크기와 DellTower 경로가 모두 있어야 전송한다. 별도 `sha256_manifest`는 같은 Git 커밋의 `longinus-data-binding/v1`을 읽고, 크기가 없으면 선언된 파일에만 native `stat`을 실행해 관측한다. 원본 해시와 크기 관측의 권한·시각을 구분한다. 다른 호스트만 가리키는 locator, 미해결 환경변수, 접근할 수 없는 manifest는 이유를 남기고 대기한다. 등록되지 않은 데이터를 추측해 발견했다고 표시하지 않는다. `git_content_complete`는 조직의 접근 가능한 저장소 모두에서 Git 이력 확보 또는 빈 저장소 확인을 마쳤는지 표시한다. `status`의 `snapshot_ready`·`completion_scope`는 보관본 검증 범위를, `operational_ready`·`automation`은 현재 자동 갱신 상태까지 포함해 표시한다. 범위 밖의 자료까지 확보했다고 해석하지 않는다.


## 보관본 검증과 복원

```sh
omc import verify
# 동일한 수집 판본에서 실패한 항목을 고친 뒤, 성공한 대용량 검증을 재사용:
omc import verify --retry-failures
omc import verify --local-captures
omc import restore --repo beadbrain --asset funnel_ledger_sqlite
omc import restore --repo AL_GA_BURNTHROUGH_SPEC --asset funnel_graph_20261014 --file validation.json
omc import coverage
```

`verify`는 native Git fsck와 정확한 ref, 메타데이터·LFS·의존성, 데이터 tar와 각 멤버, 개별 파일, SQLite quick_check를 검사한다. 결과는 `verification.json`에 남는다. 실패 항목 재검사는 수집 내용의 서명이 같은 완료된 검사에만 허용하며 이전 영수증을 보존한다. 수집 경로의 파일명이 바뀐 단일 파일도 저장 당시 이름과 선언 해시로 찾는다.

데이터 tar는 앞으로 한 번만 읽으면서 전체 archive SHA-256과 멤버별 해시·크기를 함께
확인한다. 끝의 padding도 전체 해시에 포함한다. 매 읽기에 deadline을 적용하고 파일 교체·
손상·중복 및 안전하지 않은 멤버를 거절한다. 실패한 검사에서도 실제 해시한 바이트는 기록한다.

`restore`는 새로운 managed artifact 디렉터리에만 파일을 쓰고 SHA-256과 크기를 확인한 후 경로를 반환한다. 기존 폴더는 덮어쓰지 않는다. 기본 `--version current`는 별도 현재 사본이 있으면 그것을 사용한다. `--version declared`는 원래 선언 해시의 바이트만 허용하며 없으면 실패한다. 원문 파일과 현재 관측을 서로 바꾸어 표시하지 않는다. 기본 복원 예산은 1 GiB이고 `--max-bytes`로 지정한다. 압축 멤버, 개별 보관 파일, 현재 사본을 같은 명령으로 꺼낸다.

## 미커밋 작업과 실행 중인 데이터 저장소

```sh
omc import worktrees census
omc import worktrees fetch --max-bytes 17179869184
omc import databases census
omc import databases fetch --max-bytes 8589934592
omc import graph export
omc import graph query --question local
```

작업 트리는 Dell 소유자의 `workspace.mani.yaml`과 native `git worktree list`에서만 찾는다. 다른 세션의 index·작업 파일·ref는 바꾸지 않는다. `GIT_OPTIONAL_LOCKS=0`과 읽기 전용 LFS 필터 설정을 사용하고, GitHub에서 이름이 바뀐 저장소는 저장소 ID로 연결한다. 미공개 HEAD도 로컬 private ref로 보관한다. 변경 파일은 복사 전후 SHA-256, HEAD·status를 대조하고 staged blob, unstaged 파일, untracked 파일, 삭제·링크를 별도 기록한다. 관측 뒤 다른 세션이 커밋한 경우 최초 기준점과 일관된 사본의 기준점을 모두 보존한다. 자격 증명 경로와 외부로 연결되는 부모 심링크는 제외 사유를 기록한다. 재실행은 동일 관측판에서 성공한 작업 트리를 재사용한다.

`databases census`는 실행 중인 Dell Docker의 PostgreSQL·MongoDB·MinIO를 관측한다. PostgreSQL은 native `pg_dump`의 트랜잭션 사본과 `pg_restore --list` 형식 검사, MongoDB는 native gzip archive를 사용한다. MongoDB의 여러 컬렉션은 하나의 트랜잭션 사본이라고 주장하지 않는다. MinIO는 native `mc mirror`로 새 임시 내보내기를 만들고 목록·ETag·크기의 전후 일치, 가능한 단일 파트 ETag/MD5, 각 객체의 SHA-256을 확인한다. 원본 서비스는 정지하지 않는다. 인증은 소스 호스트 안에서만 사용한다. 실행 중인 컨테이너의 오래된 환경값이 거부되면 근거가 있는 현재 소유자 Compose 설정을 사용하며, 자격 증명은 소스의 익명 파이프에서만 전달한다. 인증 설정이나 계정을 변경하지 않고 내보내기에는 인증용/system DB를 넣지 않는다. 인증 실패는 가용 데이터 부재로 바꾸지 않고 남긴다.

Compose를 사용하지 않는 `urazi-research-mongo`는 등록된 소유자 설정 파일의
`mongo_uri_file` 참조를 소스 호스트에서만 해석한다. 비공개 수집 설정에는 URI 대신
`database_owners["urazi-research-mongo"].settings_file` 경로만 둔다. 고정된 소유자 경로,
URI 파일의 소유 UID·0600·일반 파일 여부, 설정된 애플리케이션 DB와 컨테이너의 실제 loopback
공개 포트를 확인한다. URI는 소스 안의 익명 stdin으로만 전달하며 로컬 설정·로그·argv에
넣지 않는다. DB 목록은 현재 계정에 허용된 범위이고 인증용/system DB를 제외한다.
소유자 설정이 바뀌거나 인증이 거부되면 실패를 기록하며 계정이나 큐 작업을 변경하지 않는다.

소유자가 삭제해 현재 없는 작업 폴더, 정지되었거나 등록되지 않은 서비스, 원천에서 이미 영구 삭제된 버전은 현재 조회 가능한 소스 관측과 구분한다. MinIO의 조회 가능한 과거 버전은 정확한 version ID로 수집하며, 최신 객체와 ETag·크기가 같은 버전은 동일 바이트에 연결하고 버전별 메타데이터를 보존한다. 실제 완료 판단은 `coverage`의 범위와 항목별 결과를 사용하며, 전체 AILAB의 삭제된 모든 과거 상태까지 보장하지 않는다.

비공개 설정의 collect_worktrees와 collect_databases가 참이면 자동 갱신에도 두 단계가 포함된다. 각 회차의 작업 트리·DB 예산은 위의 phase_budgets 분할을 따르며 실제 쓰기는 native admission 한도를 따른다. 자동 삭제는 하지 않는다. 새 자료로 재검증 서명이 달라지면 남은 시간 안에서 다시 검증하며, 검증이 끝나지 않은 상태는 완료로 표시하지 않는다.

| private store | 소비자 |
|---|---|
| `verification.json`, `verification-previous.json` | 전체 검사와 실패 항목 재검사의 근거 |
| `last-restore.json` | 최근 실제 복원의 경로·해시 영수증 |
| `worktrees/census.json`, `worktrees/index.json` | 등록 작업 환경과 변경 사본·기준 커밋 |
| `databases/census.json`, `databases/index.json` | 서비스별 가용성·native 내보내기·인증 실패 |
| `local-verification.json` | 작업 트리·DB 보관 바이트의 별도 재검증 |

`LocalCapture`는 PROV Entity이며 파일이 있으면 DCAT Distribution이다. `SYSTEM_OBSERVATION` 권한, 소스 경로, 시각, 상태, 해시와 검증 방법을 SHACL과 `local` SPARQL 질의로 확인한다.


## 운영 상태의 적대적 검증 — 2026-11-03

보관본 PASS와 자동 갱신의 정상 동작을 별도로 판정한다. 마지막 성공이 9시간 16분(갱신 6시간 + admission 1시간 + 실행 2시간 + timer 지연 16분)을 넘으면 STALE이다. 더 최근의 native 실행 거절, 실행 실패, 죽은 감독 프로세스도 운영 준비 완료로 올리지 않는다. 자료 자체가 검증된 채 갱신만 막힌 경우 `snapshot_ready=true`, `operational_ready=false`가 정상 표시다.

프로젝트의 물리 사용량과 다음 작업의 예약량을 합친 값이 관리 한도를 넘는지 확인한다. 20TB 볼륨의 남은 공간, 프로젝트 cap, LXC의 실제 여유 RAM과 실행 대기열은 서로 다른 조건이다. 원본이 이미 bulk에 있으면 SSD→bulk 이전만으로 프로젝트 한도는 해소되지 않는다. 보존 자료를 자동 삭제하거나 다른 프로젝트 이름으로 한도를 우회하지 않는다.

검사는 오래된 PASS, 미래 성공 시각, 실행 전 quota 거절, FIFO 대기 만료, 자식 성공 뒤 native 최종 검사의 실패, 죽은 감독 프로세스, 세 번 실패 후 중단, 성공 후 재개, 단계 예산 중복 배정을 포함한다. `tests/test_ailab_runtime.py`의 재현은 격리된 프로세스와 임시 파일을 사용한다. 이것은 범용 GPU·live DB 이동이나 등록되지 않은 캐시 회수의 검증이 아니다.


## 보관량 변화에 대한 다음 회차 계획 — 2026-11-03

일반 갱신의 기본 제안은 12GiB이며, 작은 증분 갱신에서는 native 설정의 동일 프로젝트와 보존 lane들을 완전한 `du` 결과로 관측해 512MiB 여유를 두고 요청을 줄인다. 2026-11-06 복구에서 최소 계획을 기존 단계 분할기가 지원하는 4GiB로 맞췄다. 이 값은 예약 허가가 아니고 native admission이 마운트·전체 용량·동시성·RAM을 다시 검사한다. 관측 실패는 여유 공간으로 바꾸지 않는다. 최소 회차도 맞지 않으면 native 거절을 기록하며, 프로젝트 cap을 올리거나 원본을 삭제하거나 다른 프로젝트 이름으로 우회하지 않는다.

8GiB 미만의 증분 회차는 Git·메타데이터·의존성 512MiB, extras/LFS/등록 데이터 각
256MiB, 현재 사본 128MiB, DB 1GiB로 배분하고 나머지를 작업 트리에 준다.
4GiB 회차의 작업 트리 예산은 1.625GiB다. 이전 DB 수집 약 759MiB와 최대 작업 사본
약 1.52GiB를 기준으로 정한 배분이며 다음 자료도 반드시 들어맞는다는 보장은 아니다.
단계 예산을 넘는 항목은 미완료로 남기고 전체 실제 성장량은 native runner가 계속 제한한다.

계획기는 설치된 `storage-guard jobs`의 owner·관측 시각을 확인하고, 지원되는 경우 해당
프로젝트의 승인된 별도 보관 한도를 읽는다. 구형 실행기는 기존 기본 한도를 사용한다.
이 조회와 계획 생성은 한도 변경이나 admission이 아니며, 실제 예약은 항상 native 실행기가 한다.

새 asset 선언이 들어와도 사본 경로가 아직 없으면 검증은 `ASSET_NOT_CAPTURED`를 남기고 전체 결과를 FAILED로 끝낸다. 미수집 항목의 `path` 키 접근으로 검증기가 예외 종료하는 경우를 수정했다. 원인별 영수증을 다음 판단에 사용할 수 있게 유지한다. source owner가 선언한 main checkout의 표준 `data/<rel>` 사본을 명시적으로 연결하는 경우도 수신 후 원래 SHA-256 검사를 통과해야 완료다.
