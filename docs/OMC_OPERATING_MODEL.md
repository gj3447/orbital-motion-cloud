# OMC 기술 운영 기준 — DW와 METAHUMO를 연결하는 방법

2026-10-26 · `SECONDARY_AI` · [운영 헌법](OMC_CONSTITUTION.md)의 적용 설계.
회사 원천 7개를 고정 판본으로 가져와 검토했다. [원문·판본·해시·적용 판단](../records/2026-10-26/omc-authority-operating-model/README.md)을 따른다.
이 문서 작성으로 새 daemon·실행 권한·자동 배정·MHC 정산을 배포한 것은 아니다.

## 1. 권한과 구현 위치

사용자가 정한 경계는 **우리 = Dimension Walker 권한 / 회사 = METAHUMO 권한**이다.
아래 책임 배분은 그 경계와 기존 구현을 연결하는 운영 설계다. 권한 이름 자체가 root·SSH·KG writer 권한을 발급하지 않는다.

| 판단·효과 | DW 쪽 책임과 현재 위치 | 회사 METAHUMO 쪽 책임과 현재 위치 |
|---|---|---|
| 목적·의미·원천 판본 | OMC 설계, HSWM 문맥·출처, 인역강 연구 연결 | 회사 작업의 원천과 도메인 소유 계약 유지 |
| 장비 신원·현재 상태 | 기존 UID와 원천 namespace를 보존해 조회·해석 | AILAB `graph/hosts.json`, `graph/compute.json`, `compute/resources.py` |
| 호스트 압박과 배치 조절 | 회사 owner에 필요한 요구·예산을 전달 | AILAB `graph/rebalance.json`, `compute/rebalance.py`, `ailab-batch` |
| 허용 작업의 예약·실행·복구 | 기존 broker·OMC adapter와 서명 요청 계약 사용 | 선택한 실행 owner가 admission·예산·작업 식별자·결과를 확인 |
| 회사 관측 화면 | 필요하면 현재 API의 출처·시각을 보존해 소비 | METAHUMO_MANUFACTURE의 입체운행구름 앱, AILAB 관측·이력 API |
| 개인의 관측 화면·기여 접점 | HOH의 기존 소유 범위와 연결 | 회사 앱을 개인 앱으로 개명하거나 소유권을 이전하지 않음 |
| 기여 검증·정산 | MHC의 검증·이의·정산 계약에 연결 | 허용된 기여의 원천 실행 근거 제공; 사용률 자체를 보상으로 발행하지 않음 |

회사 AILAB·MM·각 도메인 저장소는 계속 원천 소유자다. 가져오는 것은 검증한 원칙·명세와 필요한 연결이며,
회사 구현의 독립적인 사본을 또 운영하거나 같은 cgroup에 두 번째 조정기를 붙이지 않는다.
DW 원천 보관·회사 native 실행 정책은 [우리의 위임 payload 경계](NATIVE_RESOURCE_MIGRATION.md)에 적용된다.
회사가 자체 소스 저장소·개발 도구를 보유하는 것을 금지하는 일반 법칙으로 확장하지 않는다.

## 2. 유지할 운영 연결

```mermaid
flowchart LR
  D[DW: 목적·의미·판본·요구량] --> P[최신 관측과 owner 조건으로 판단]
  O[METAHUMO: 자원·압박 관측] --> P
  P --> A[소유 실행기의 admission·예약]
  A --> E[허용된 작업 실행]
  E --> R[결과·비용·자원 반환 확인]
  R --> D
  O --> C[METAHUMO의 호스트 조정기]
  C --> O
  O --> V[읽기용 CLI·화면]
  R --> V
```

이것은 책임·정보 흐름이다. DW가 원격 메모리 설정을 직접 쓰거나 HSWM 정본 W를 자동 변경한다는 뜻이 아니다.
호스트 조절은 짧은 주기, 작업 배정은 제출·완료 사건, HSWM 정책 개선은 검증된 결과에 맞춰 별도로 수행한다.
제어 주기·TTL·예산은 해당 owner 정책에서 읽는다. 회사의 25 GiB 여유 목표·5초 주기·DTD 프로필을 dev-01의 기본값으로 복제하지 않는다.

## 3. 회사에서 가져와 적용할 원칙

| 원칙 | OMC에서의 적용 | 완료를 판단할 근거 |
|---|---|---|
| 보호·대화·배치 구분 | 호스트마다 보호 대상과 제어 가능한 cgroup/작업 범위를 명시 | 실제 귀속·설정과 동작, 보호 서비스 불변 확인 |
| 한 제어 대상의 책임 owner | Dell의 기존 `ailab-rebalance`를 존중; 과거 `omc-job-memory-cap`과 중복 제어하지 않음 | 현재 활성 writer와 제어 범위가 하나의 정책 경로로 설명됨 |
| 관측·예약·권한 분리 | CPU 사용률은 예약 코어가 아니며 GPU별 VRAM·UMA를 구분 | stale·누락·지원하지 않는 자원 요구를 거절하는 실제 경로 |
| 설명 가능한 배정 | 선택/탈락 이유·정책 판본·원천 관측·입력 판본을 기존 job/attempt에 연결 | 같은 입력·판본으로 이유를 되읽고 실제 대상과 대조 |
| 실행 뒤 검증·반납 | 제출 응답과 완료를 구분, 불확실한 시도는 같은 ID로 재조회 | 결과 내용·종료 상태·예약 반환을 확인; 재조회가 중복 실행을 만들지 않음 |
| 지속 관측과 사람의 화면 | 현재값·이력·오래됨·실패를 같은 근거에서 표시 | API와 화면의 같은 노드·시각·단위; 단절 때 UNKNOWN 표시 |
| 판본에 묶인 CI | 검사 명령·자원 예산·검사한 commit·결과를 결속 | 실행 결과와 게시 결과를 따로 확인; 미등록은 미구성 |

회사 `ailab/local-ci`의 조직 기본값은 회사 소유 결정이다. 개인 CI의 실행 위치·공개 범위는 개인 소유 계약에서 정한다.
회사 그래프를 읽었다는 이유로 회사 GitHub 쓰기나 모든 회사 작업의 배정 권한을 추가하지 않는다.

## 4. 서로 다른 메모리 작업을 구분한다

| 작업 | 의미와 경계 |
|---|---|
| `memory.high`·CPU weight 조절 | 호스트/계정의 배치를 느리게 하거나 우선순위를 조정. 예약량·VRAM 한도·OOM 방지 보장이 아님 |
| 캐시 회수 | 허용된 정확한 cgroup의 회수 가능 캐시. DW의 기존 `ops memory reclaim`은 boot ID·inode·보호량 검사를 유지 |
| 프로세스의 배치 귀속 변경 | 회사 delltower 프로필의 제한된 입양 기능. DTD `batch_only`에는 같은 권한을 가정하지 않음 |
| zram·OS 메모리 압축 | 해당 호스트의 별도 OS 정책과 권한. 회사의 설치 전례를 dev-01 또는 다른 노드의 설치 허가로 사용하지 않음 |
| 노드 간 작업 배정 | 지원 템플릿·입력·예약·결과 계약을 가진 작업을 배정. 실행 중 프로세스의 투명 이동과 구분 |
| 데이터·모델 이전 | 의미·판본·출처, 전송 비용과 이동 중 최대 메모리, rollback을 검증하는 별도 owner 작업 |

회사 문서는 systemd의 선언 `MemoryHigh`와 cgroup의 현재 `memory.high`가 다를 수 있음을 설명한다.
살아 있는 배치보다 낮은 선언을 reload로 반복 적용해 관리자 응답을 막았던 사례도 기록한다.
따라서 설정 파일만으로 동작을 판정하지 않고 실제 제어값·마지막 성공 판단·로그를 함께 읽는다.
이 전례를 OMC가 회사 유닛을 직접 수정하는 실행 지침으로 사용하지 않는다.

## 5. 지금 사용할 읽기 경로

아래는 이미 설치된 경로의 조회다. 회사 명령은 회사 소유자의 기존 접속 범위에서만 사용한다.
설정·인증 파일의 비밀을 출력하지 않는다. 모델 생성·작업 제출·재시작은 아래 명령에 포함되지 않는다.

```sh
# DW / 이 저장소
python3 cli.py ops catalog
python3 cli.py ops inspect --config .local/ops/config.json
python3 cli.py agents inspect
omc-dgx status --json
systemctl --user show omc-ops-controller.service omc-ops-prometheus.service --property=Id,ActiveState,Result,RuntimeMaxUSec

# 회사 METAHUMO의 기존 계정·CLI
ssh delltower '~/.local/bin/ailab-rebalance status --json'
ssh delltower '~/.local/bin/ailab-compute pc --json list'
ssh delltower '~/.local/bin/ailab-compute job --json templates'
```

`pc list`는 저장 관측을 읽으므로 `observed_at`·`age_seconds`·`stale`·`error`를 반드시 함께 본다.
`--refresh`는 원격 조회와 소유 상태·이력 갱신을 수행한다. `job templates`는 실행 가능한 계약 목록이며 실행 요청이 아니다.
조회 접근과 서명된 worker 실행은 서로 다른 경로다. 회사 owner 명령을 `omc-worker`의 제한된 forced command 대신 임의 실행하는 우회로로 쓰지 않는다.

## 6. 상태를 판독하는 방법

`systemd failed` 하나만으로 수집기나 실행기가 고장 났다고 판정하지 않는다.

| 관측 | 확인할 구분과 다음 판단 |
|---|---|
| 우리 ops의 `Result=timeout` | 이번 조회에서는 선언된 24시간 수명 종료. 재기동 전에 보관 위치·admission·현 소유 정책 확인 |
| fleet collector의 exit 3 | 기존 코드에서는 critical 경보를 뜻함. 보고서 시각·성공 노드·접속 실패를 읽어 관측 중단과 구분 |
| 회사 로컬 CI의 exit 1 | 이번 로그는 특정 commit의 기존 검사 실패 재보고. 검사가 실패한 것과 실행기 기동 장애를 구분 |
| `active`지만 오래된 `daemonAt` | 성공적인 제어 반복을 증명하지 못함. 새 배정에 오래된 관측을 쓰지 않음 |
| GPU/CPU 사용률이 낮음 | 작업 가능 권한·데이터·여유 예약·장치 독점 조건을 따로 확인 |
| 작업 timeout 뒤 결과 미확인 | 예약과 시도 ID를 보존해 되읽기. 동일 작업을 새 ID로 즉시 재실행하지 않음 |

2026-10-26 비교에서는 회사 수집기·리밸런서가 가동 중이고 현재값·이력 API가 10개 노드를 반환했다.
회사 작업 목록은 성공 13·취소 3·실패 1이었으며 자동 배정은 `dispatch_enabled=false`, 고정 템플릿은 2종이었다.
우리 ops의 6개 endpoint와 두 A2A agent는 응답하지 않았고, 별도 DGX 상세 관측과 두 모델 endpoint는 정상이었다.
fleet 수집은 7개 중 6개 성공·1개 연결 실패였다. 이 수치는 당시 관측이며 지금의 상태나 성능 비교 점수가 아니다.
회사 문서 일부의 과거 DTD `max_jobs: 0` 설명과 확인한 현재 정책 `max_jobs: 1`도 구분한다. 현재 배정 가능 여부는 현 정책·CLI·admission으로 확인한다.

## 7. 다음 구축 순서와 수용 기준

아래는 아직 완료하지 않은 운영 통합 계획이다. 같은 역할의 새 registry·queue·controller를 먼저 만들지 않는다.

| 순서 | 맡을 곳과 연결 | 완료 기준 |
|---|---|---|
| 1. DW 관측의 지속성 | OMC ops/agents 소유 코드와 개인 저장·실행 owner. 현재 임시 DB·1시간/24시간 수명을 검토 | 실제 admission된 보관 위치, 예산·보존·중단·복구 정책, 서비스/관측 신선도 확인. 임시 제한 삭제만으로 완료하지 않음 |
| 2. METAHUMO 관측 재사용 | 기존 AILAB 조회와 DW의 기존 fleet/관측 adapter | 원천 namespace+host UID·관측 시각·정책 판본을 보존. 미연결·중복 호스트·UMA·stale 반례 통과 |
| 3. 유용한 실제 작업 하나 연결 | 기존 DW broker와 METAHUMO 실행 owner. 업무 목적과 검증 가능한 결과를 먼저 선정 | 목적→요청→원자 예약→실행→정확한 결과→반납을 한 job/attempt에서 확인; 실패·취소·재조회도 검증 |
| 4. 다음 실행에 피드백 반영 | 기존 OMC `rebalance`/feedback 경로와 HSWM 소유 계약 | 채택한 예산·경로 판본을 다음 실행이 읽는지 확인. 개선 효과는 동일 조건의 기준선과 별도 비교 |
| 5. 사용자에게 지속 제공 | 개인은 HOH, 회사는 MM의 기존 화면·API | 현재값과 이력, 작업 이유·상태·결과가 같은 출처를 가리킴. 단절·재기동 시 오표시 없음 |

상시 서비스의 수명·재시작 정책은 실제 owner가 정한다. 개인 Proxmox의 managed job/admission 경계와
회사 호스트의 배치·상주 서비스 규칙을 각각 유지한다. 호스트 전체 OOM 시험이나 운영 모델 이동을 수용 기준의 지름길로 쓰지 않는다.
현재 회사의 두 고정 작업이나 우리의 canary를 범용 AI 워크로드 배정 완료로 확대하지 않는다.

## 8. 헌법을 다음 작업에서 읽는 연결

| 헌법 조항 | 현재 소비 경로 | 확인 질문 |
|---|---|---|
| 1 권한 | `AGENTS.md` → 헌법 → 이 문서 1절, 기존 native owner 경계 | 이번 효과의 owner는 누구이며 어떤 위임으로 실행하는가? |
| 2 근거 | 출처 기록, 현재 CLI의 판본·시각·실패 필드 | 원문·해석·현재 관측을 되짚을 수 있는가? |
| 3 의미와 배치 | 기존 `REBALANCER.md`, `NETWORK_CHU.md`, native 전송 계약 | 의미·UID·판본·출처가 배치 변경 후 유지되는가? |
| 4 실행 | 기존 broker/attempt/반납·복구 경로 | 같은 요청이 실제로 끝났으며 중복 효과는 없는가? |
| 5 공존 | METAHUMO의 기존 조정기와 DW의 호스트 owner | 같은 제어값을 두 writer가 경쟁하지 않는가? |
| 6 참여 | 기존 자원 기여 문서와 MHC 소유 계약 | 관측·유용성·정산 자격을 구분하는가? |
| 7 운영 | CLI inspect, 서비스·관측 신선도, 기존 작업 이력 | 설치 이후에도 정해진 수명·복구 기준으로 사용 가능한가? |
| 8 발전 | 기존 OMC 피드백과 인역강 연구 이력 | 변경된 판본을 다음 실행이 사용했고 결과는 어떠했는가? |

이 표는 사람·에이전트가 읽는 적용 지도다. 새 권한 검사기나 자동 제어 구현을 선언한 것이 아니다.
HSWM의 원문·관계 조회와 전체 실행·W 학습은 기존 소유 계약대로 구분한다.

### 조항별 검사

각 조항에서 코드가 지킬 수 있는 불변식 하나 이상을 이미 거절하는 테스트다(2026-12-01 재고 조사).
`python3 cli.py check`는 아래 테스트가 그 이름으로 존재하는지만 확인한다. 테스트를 실행하지 않으며,
조항 전체나 개별 작업의 준수를 판정하지 않는다. 연결할 테스트가 없는 조항은 `UNENFORCED`로 적는다.

- 1조: `tests/test_program_launch.py::LaunchTests.test_direct_exact_profile_reuses_graph_and_offloads_for_memory`, `tests/test_dw_authority.py::AuthorityTests.test_mutable_fd_and_foreign_principal_refused`, `tests/test_dw_authority.py::AuthorityTests.test_private_key_bytes_are_not_worker_input`, `tests/test_secret_envelope.py::AuthorityTests.test_dw_secret_does_not_reach_metahumo_or_p2p_without_a_recorded_decision` — 자동 배정이 권한 경계를 넘지 않고, 다른 주체와 키 bytes가 작업자에게 가지 않는다. DW 비밀은 결정 기록 없이 METAHUMO·P2P 수신자에게 봉인되지 않는다.
- 2조: `tests/test_graph_checks.py::SourceChecksTests.test_current_source_drift_and_size_fail_without_repinning`, `tests/test_graph_checks.py::FoundationTests.test_interpretation_cannot_become_user_canon`, `tests/test_cluster_maintenance.py::ClusterMaintenanceTests.test_missing_or_collected_memory_observation_is_not_zero`, `tests/test_feedback_memory.py::FeedbackMemoryTests.test_counter_rollback_and_changed_lease_never_become_zero_delta` — 원문 핀의 어긋남, AI 해석의 사용자 권위 승격, 미관측을 0으로 채우는 것을 거절한다.
- 3조: `tests/test_network_chu.py::NetworkChuTests.test_uma_and_shared_parent_do_not_become_aggregate_allocatable_capacity`, `tests/test_proxmox_memory_budget.py::MemoryBudgetTests.test_vm_snapshots_are_not_counted_twice_and_unknowns_fail`, `tests/test_kv_tier_contract.py::KVContractTests.test_insufficient_uma_not_rescued_by_gpu_telemetry`, `tests/test_memory_artifact.py::ArtifactTests.test_same_consumer_uses_ram_or_disk_without_changing_source_identity` — 메모리 중복 계산, 가용량을 배정 허가로 바꾸는 것, 자리 이동에 따른 원천 식별 변경을 거절한다.
- 4조: `tests/test_cluster_job.py::ClusterArchiveTests.test_same_id_replays_native_terminal_effect_without_second_execution`, `tests/test_rebalance_broker.py::BrokerTests.test_dispatch_transport_failure_keeps_start_intent_and_never_submits_twice`, `tests/test_legacy_native_reconcile.py::LegacyNativeReconcileTests.test_local_wire_receipt_alone_never_promotes_success`, `tests/test_cluster_admission_storage.py::ClusterStorageAdmissionTests.test_guarded_submit_rechecks_the_ledger_inside_the_owner_lock` — 같은 식별자의 두 번째 효과, 확인 안 된 결과의 성공 승격, 실행 직전 조건 변경을 거절한다.
- 5조: `tests/test_ops_memory_loop.py::MemoryFeedbackTests.test_different_state_paths_cannot_start_a_second_coordinator`, `tests/test_ops_memory_loop.py::MemoryFeedbackTests.test_no_duplicate_actuation_writer`, `tests/test_ops_memory_loop.py::MemoryFeedbackTests.test_pressure_reduces_quantum_and_high_pressure_holds`, `tests/test_hardcoding_fixes.py::NativeCancellationTests.test_changed_owner_input_or_request_never_writes_marker` — 한 대상의 두 번째 조정기·writer를 거절하고, 압박에는 자기 요청을 줄이며, 취소는 정확한 원래 실행에만 적용한다.
- 6조: `tests/test_feedback_evidence.py::FeedbackEvidenceTests.test_reserved_test_credit_binding_is_returned_only_when_owner_result_matches`, `tests/test_feedback_evidence.py::FeedbackEvidenceTests.test_unconfirmed_owner_termination_cannot_be_used_for_settlement`, `tests/test_browser_contribution.py::BrowserTests.test_foreign_forged_and_cancelled_results_rejected`, `tests/test_p2p_snapshot_authority.py::OwnerReceiverTests.test_owner_revoke_blocks_cache_before_native_read` — 결과 근거 없는 정산과 철회 뒤의 사용을 거절한다. 사용률·유용성·보상 자격의 구분과 AI 토큰·MHC 수량의 분리 기록은 검사가 없다(D04 정산 결정 뒤).
- 7조: `tests/test_ops_memory_observation.py::ObservationTests.test_green_label_cannot_replace_complete_bound_owner_evidence`, `tests/test_ops_memory_observation.py::ObservationTests.test_old_owner_history_cannot_substitute_for_new_candidate_time`, `tests/test_ailab_runtime.py::AutomationAdversarialTests.test_dead_supervisor_after_child_success_is_not_fresh`, `tests/test_rebalance_gpu_owner.py::Tests.test_success_is_released_canary_not_commit_or_migration` — 상태 라벨·과거 이력·canary 한 번을 지속 운영의 근거로 쓰는 것을 거절한다.
- 8조: `tests/test_ops_memory_observation.py::ObservationTests.test_native_admission_version_is_part_of_the_candidate`, `tests/test_hardcoding_fixes.py::SelectionCompatibilityTests.test_revision_and_cost_changes_do_not_reuse_old_timing`, `tests/test_async_phase_evidence.py::AsyncPhaseEvidenceTests.test_record_cannot_overwrite_a_native_result_file`, `tests/test_ailab_import.py::ImportTests.test_failed_refresh_preserves_last_verified_source` — 판본이 바뀐 뒤 옛 근거를 재사용하는 것과 기존 결과·검증된 원천을 덮어쓰는 것을 거절한다.

<a id="usl-rebalancing"></a>
## 9. USL 기반 리밸런싱

2026-10-26 [사용자 방향](../records/2026-10-26/publication/README.md#user-source)을 적용한 AI 운영 설계다.
USL은 기존 자원의 native ID·주소 바인딩·표현·의미 관계를 연결하고, OMC는 소유자가 허용한 배치·실행·이동을 맡는다.
주소가 바뀌어도 작업·데이터·CHU의 의미·역할·출처는 이어져야 한다. 메모리 사용률만으로 의존 관계와 데이터 이동 비용을 버리고 재배치하지 않는다.

1. 기존 USL 연결에서 이번 작업의 자원·의존 관계를 선택한다. caller가 정한 읽기 범위에서만 관측하고 freshness·현재 판본을 확인한다.
2. OMC는 실제 자원 owner, 예약·가용량·데이터 위치·전송 비용·지연·적용 조건을 함께 평가한다. 링크 존재·관측 성공을 실행 허가로 바꾸지 않는다.
3. 기존 owner CLI로 허용된 복제·이동·작업 재배치를 수행한다. 실행 중 프로세스의 RAM을 다른 장비에 옮기는 능력을 USL 링크만으로 가정하지 않는다.
4. 이동 결과를 검증한 뒤 기존 연결 owner의 판본 계약으로 주소 바인딩을 갱신한다. 진행 중 작업과 복구에 필요한 이전 판본은 유지한다.
5. **주소 바인딩, 표현 내용, 선언된 의미 계약**을 각각 비교한다. UID·역할 있는 다자 관계·권위·원천 digest가 유지되는지 확인하고 다음 소비자가 새 판본을 읽었는지 검증한다.
6. 실패·철회·부분 전송은 같은 attempt로 조회·복구하며 검증 전 새 위치를 정상 상태로 공개하지 않는다. 개선은 실제 시간·비용·정확성·메모리 압박 결과로 평가한다.

USL adapter 자체는 자원 실행·접근 승인·크레딧·HSWM 학습 상태를 만들지 않는다. 이 절은 기존 USL과 OMC를 연결하는 기준이며 새 `usl rebalance` 명령이나 자동 이동 완료를 선언하지 않는다.

<a id="physical-resource-mhc"></a>
## 10. 물리 현실·기기 신뢰도·MHC를 함께 반영하는 자원 최적화

2026-11-10 [사용자 지시](../records/2026-11-10/physical-resource-mhc/README.md#user-source)를 적용한
`SECONDARY_AI` 운영 요구사항이다. 컴퓨팅·메모리·디스크·AI 토큰의 **느슨한 결합**과
**물리 조건·데이터 이동·기기 신뢰도에 근거한 최적화**, **MHC(메타휴모코인) 기반 경제**를 함께 유지한다.
기존 배치·전송·실행·정산 소유자가 후속 구현에서 읽을 기준이며, 이 절 자체가 실행기를 추가하지 않는다.

| 판단 대상 | 후속 설계·구현에서 반영할 조건 |
|---|---|
| 느슨한 결합 | 자원별 신원·소유자·수명·접근 계약·입출력·실패 경계를 유지한다. 장비 교체·단절·철회에 대응하며, 원격 메모리를 로컬 RAM과 같은 비용·의미로 취급하지 않는다. |
| 물리 하드웨어 | 실제 호스트와 VM·컨테이너의 관계, CPU/GPU 성능, RAM·VRAM·UMA, 디스크 용량·입출력 성능, 장비 내부·장비 사이 경로와 공유 병목을 판단 입력으로 둔다. 같은 물리 자원을 중복 계산하지 않는다. |
| 데이터 이동 | 데이터 위치·전송량(bytes), 방향별 유효 전송률(bytes/s), 지연(s), 경합·재전송, 직렬화·암호화·읽기/쓰기 비용을 구분한다. 명목 링크 속도와 해당 작업의 실측 이동 시간을 별도로 기록한다. |
| AI 토큰 | 공급자·모델·판본·tokenizer, 입력·출력·캐시·추론 토큰의 계량 범위, 가용 예산·호출 제한·대기·처리 속도·품질·이용 조건을 보존한다. 이미 계량된 토큰을 중복 가산하지 않으며, 공급자나 모델이 다른 토큰의 효용을 동일하다고 가정하지 않는다. |
| 기기 신뢰도 | 기기·경로·작업 종류별 가용성, 완료·실패·중단, 검증된 결과의 정확성·무결성, 복구 이력을 근거로 계산한다. 관측 기간·표본 수·시각·출처·불확실성을 함께 둔다. 미관측·오래된 관측은 UNKNOWN이며, 자기 보고나 MHC 보유량을 검증된 신뢰도로 바꾸지 않는다. |
| 전체 최적화 | 소유 권한·예약·용량·품질·기한·예산·요구 신뢰도를 만족하는 후보 안에서 전체 완료 시간, 자원·AI 토큰·MHC 비용과 실패·복구 위험을 비교한다. 데이터가 있는 곳에서 실행, 복제·이동 후 실행, 현 배치 유지도 후보로 비교한다. |
| MHC 경제 | 자원 약정·예약, 실제 사용 계량, 결과와 기여 검증, 합의한 가격·환불·정산을 기존 MHC 소유 계약으로 연결한다. 제안 가격·예약·완료·정산 상태를 구분하고 같은 작업을 중복 청구·보상하지 않도록 기존 job/attempt와 정산 식별자를 잇는다. |

여기서 “데이터 이동속도”는 **유효 전송률과 지연, 최종 이동 완료 시간**으로 나눠 다룬다.
이동 완료 시간에는 전송할 양뿐 아니라 준비·저장·검증까지 해당 작업에 필요한 비용을 포함한다.
예측값과 실측값, 계산·전송이 겹치는 구간을 구별하고 같은 비용을 두 번 더하지 않는다.
기기 신뢰도는 작업별 위험 판단에 사용하며, 신원 확인·접근 권한·성능·경제적 신용과 별도 근거로 유지한다.

사용자의 “완전 최적화”를 구현할 때는 작업별 목표·제약·비교 후보를 명시하고, 선택 이유와
예측·실측 차이를 기존 실행 기록에 남긴다. 동일 조건의 기준선과 시간·비용·품질·실패 복구를
비교해 다음 배치 판단에 반영한다. 전역 최적 달성은 별도 증명이 필요한 주장이다.
신뢰도 추정식·평가 기간·목표의 가중치·MHC 환산율·체인과 합의 방식은 이 발화로 확정하지 않는다.

다음 구현 검토에서는 **빠른 연산기지만 전송이 느린 경우, 빠르지만 실패가 잦은 기기,
신뢰도 관측이 없는 기기, 같은 호스트의 중복 자원, 단절·재시도에 따른 중복 정산**을 확인한다.
문서 반영은 이 기준의 기록 완료이며, 자동 최적화·신뢰도 계산·MHC 실정산의 동작 증거는 아니다.
