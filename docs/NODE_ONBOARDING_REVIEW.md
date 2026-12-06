# 신규 노드 준비 자동화: 현재 공백과 적대적 검증

2026-12-06 구현된 후보 등록, SQLite 쓰기 확인과 작업별 공개 절차는 [자원 노드 수용 안내](RESOURCE_NODE_ACCEPTANCE.md)를 따른다. 아래는 11월 판본의 검토 기록이다.

2026-11-11 · SECONDARY_AI · HOW_TO · 실행·설치가 아닌 조사와 격리 검증.
독자는 OMC 노드 준비 과정의 구현자다. 기존 OS가 설치된 PC/VM을 추가하는 경우를
우선 대상으로 한다. 빈 장비의 OS 설치, 기존 디스크 초기화, 전체 서비스 이전은 별도다.

판정은 **BLOCK — “컴퓨터만 추가하면 곧바로 안전하게 작업 가능”이라는 일반 주장**이다.
기존에 등록·검증된 HOH/Engine CI 프로필의 실행 성공을 부정하는 판정은 아니다.
현재 필요한 것은 기존 owner 설치기·자원 입장·작업 실행을 이어 주는 준비·검증·복구 과정이다.

## 확인한 것과 확인하지 않은 것

기존 제어 검사 55개가 통과했다. 새 격리 반례 6개도 현재 제약을 재현했다.
반례 검사의 성공은 **결함/제약 재현 성공**이며 신규 노드 수용 성공이 아니다.
운영 호스트의 재부팅·마운트 해제·디스크 포화·네트워크 단절을 유발하지 않았다.
일부 앞선 코드를 작성한 동일 검토자의 검사이며 독립 외부 감사로 표시하지 않는다.

검토 대상은 `program_launch.py`, `cluster_owner.py`, `cluster_job.py`, `fleet_nodes.py`와
cluster/eval/Windows/DGX owner 설치기다. Git HEAD만으로 미커밋 구현을 식별하지 않고
파일별 CURRENT_LOCAL_BYTES SHA-256을 동결했다. 검토 종료 시 8개 원천 해시가 같았다.
정확한 범위·해시·판정은 ignored `.local/node-onboarding-review/contract.json`과
`receipt.json`, 재현 코드는 `tests/test_node_onboarding_adversarial.py`에 있다.

```sh
python3 -m unittest tests.test_program_launch tests.test_cluster_admission_storage \
  tests.test_cluster_job tests.test_cluster_maintenance tests.test_stage_capacity tests.test_eval_owner -q
python3 -m unittest tests.test_node_onboarding_adversarial -v
```

## 현재 보장과 부족한 연결

| 항목 | 직접 확인한 현재 동작 | 추가로 필요한 것 |
|---|---|---|
| 신뢰·무결성 | SSH host key 확인, 실행기·정책·Python 해시, owner 권한 구분, source scope 거절이 있음 | 새 장비의 최초 신뢰 설정·만료/철회와 안정 ID를 하나의 가입 기록에 결속 |
| 자원 입장 | 오래된/잘못된 관측, RAM 한도, root/workspace/Windows backing 공간 부족을 거절 | 실제 대상 볼륨 신원·inode·I/O 압력, 같은 물리 호스트의 공통 예산까지 검증 |
| 실행·재시도 | 작업 ID·입력 해시를 보존하고 불명확한 실행을 즉시 중복 제출하지 않음 | 재부팅/조정기 유실 후 실제 unit·프로세스·결과를 조사해 같은 작업을 종결하는 복구 |
| 설치·업그레이드 | immutable 코드, 정책 이전 사본, 활성 작업 거절, 로컬 catalog의 동시 변경 검사가 있음 | 원격 설치와 catalog 공개 사이의 중단을 같은 enrollment ID로 재개/보상 |
| 작업 준비 | 알려진 플랫폼별 도구 설치·CI 실행 사례가 있음 | 실제 작업별 canary 결과를 배정 가능 조건으로 사용; 조회 성공과 구분 |
| 저장 수명 | 성공 CI scratch와 검증된 입력 정리, HOH 이력의 검증 보관 경로가 있음 | 실패 자료 보관 한도·복원/보존·이전 조건을 각 owner에 연결; 새 노드로 기존 bytes가 자동 이전되지는 않음 |

### 재현 결과

| ID / 심각도 | 반례와 실제 결과 | 해석과 한계 |
|---|---|---|
| N01 / HIGH | `configure_cluster_owner.py --node new-approved-linux-host`가 인자 검사에서 거절됨. 일반 설치기의 선택지는 Windows WSL, Mac mini, MacBook으로 고정; eval/DGX는 별도 설치기 | 현재 닫힌 권한 경계는 의도된 보호다. 미래의 승인된 임의 노드를 설정 데이터로 추가하는 가입 기능이 없음. 이름의 `approved`는 실제 승인을 뜻하지 않음 |
| N02 / HIGH | 격리 정책의 Node/uv 경로가 `/usr/bin/true`여도 `status`와 `plan`이 자원 조건·pin을 통과해 `READY` | 도구별 실제 기능 시험이 readiness 조건에 없음. 실제 운영 장비가 이 잘못된 설정이라는 주장은 아님 |
| N03 / HIGH | intended bulk mount 대신 일반 디렉터리를 둔 fixture에 충분한 공간을 보고하면 cluster `disk_admission`은 허용 | 이 경로는 filesystem UUID/source 신원을 확인하지 않음. 실제 unmount는 하지 않았음. dev-01의 별도 storage-guard는 더 강한 volume 검사를 가지므로 전체 시스템에 일반화하지 않음 |
| N04 / HIGH | 존재하지 않는 PID/unit을 가진 오래된 `RUNNING` fixture가 계속 active로 계산되고 `reconcile`은 `UNKNOWN` | 중복 실행을 막는 안전 정지는 맞다. boot ID·실행 세대·native 종료/결과 확인에 따른 자동 복구가 부족 |
| N05 / HIGH | 원격 INSTALL을 완료한 뒤 catalog 공개 유실을 모의하면, 이전 digest로 같은 요청을 재실행할 때 policy drift로 거절 | 변조 거절과 이전 정책 사본 보존은 동작한다. 반쯤 완료된 정상 가입의 자동 재개는 없음 |
| N06 / MEDIUM | 서로 다른 논리 host UID에 같은 `physical_host_uid`를 붙여도 둘 다 배정 후보가 됨 | parent 태그 자체에 공통 예산 검증 효과가 없음을 확인. 실제 이중 예약/OOM은 미재현이며 기존 hypervisor/WSL 한도가 별도로 보호할 수 있음 |

N01–N05는 일반 자동 가입 완료 주장의 장애 조건이다. N06은 확대 전에 검증해야 할
예산 결합 공백이다. 오래된 예약을 시간만 보고 지우거나, whitelist를 제거하는 방식으로
이 검사를 통과시키면 기존 보호를 잃는다.

## 재사용할 오픈소스와 적용 경계

아래는 2026-11-11에 공식 문서를 읽고 비교한 후보이며 설치 제안이다.
새 cluster manager 전체를 도입했다거나 표준 인증을 받았다는 뜻이 아니다.

| 프로젝트 | 가져올 기능 | 입운구에 적용할 범위와 주의점 |
|---|---|---|
| [Ansible](https://github.com/ansible/ansible) + [Molecule](https://github.com/ansible/molecule) | 원하는 설정으로 수렴시키는 배포와 반복 실행·장애 후 기능 검사 | 개인 DW 노드의 기존 설치기를 재사용. 회사 native-only 경로에는 일반 Ansible 원격 Python 전송을 그대로 적용하지 않고, DW에서 기존 승인된 native owner를 호출하는 경계를 유지 |
| [cloud-init](https://github.com/canonical/cloud-init) | 신규 Linux/VM의 초기 계정·네트워크·접속 준비 | instance ID와 첫 부팅 정책을 명시. 기존 운영 VM에 재실행하여 host key/계정 설정이 바뀌지 않게 해야 함 |
| [SPIRE / SPIFFE](https://github.com/spiffe/spire) | 노드와 workload 신원 검증, 인증서 발급·회전 | 기존 SSH/pin을 없애지 않고 신규 가입의 신뢰·철회 계약을 보완할 후보. Linux join token과 SSH certificate attestation을 검토; 모든 Windows/macOS 방식의 동등 지원을 가정하지 않음 |
| [Kubernetes](https://github.com/kubernetes/kubernetes)의 bootstrap·Lease·상태 제어 | 가입용 인증, node heartbeat, desired/observed 상태 재조정의 참고 구현 | 현재 OMC owner와 controller에 필요한 계약을 적용. K8s 설치 자체가 Dell 자료 이전이나 모든 native 프로그램의 실행 능력을 만들지는 않음 |

Ansible `--check`는 모의 실행이고 미지원 module이나 앞선 실행 결과에 의존하는 조건에
한계가 있다. 실제 canary를 대신하지 않는다. Molecule은 converge 후 idempotence,
side_effect, verify를 구분하므로 N02/N05의 반복·장애 복구 시험 설계에 맞는다.
[Ansible check mode](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_checkmode.html),
[Molecule testing philosophy](https://docs.ansible.com/projects/molecule/philosophy/).

cloud-init은 현재 instance ID와 cache를 이용해 첫 부팅을 판별한다. 복제 이미지에서
cache를 잘못 유지하면 per-instance 설정과 SSH host key 회전이 빠질 수 있다.
신규 이미지 준비와 기존 서버 재시작을 구별해야 한다.
[공식 첫 부팅 계약](https://docs.cloud-init.io/en/latest/explanation/first_boot.html).

SPIRE는 node와 workload attestation을 분리한다. Join token은 최초 가입 수단이고,
발급된 신원·등록 selector·갱신 조건이 뒤따른다. 네트워크에 보인다는 사실을 허가로
바꾸지 않는 설계 참고다.
[SPIRE concepts](https://spiffe.io/docs/latest/spire-about/spire-concepts/),
[node attestation과 join token](https://spiffe.io/docs/latest/deploying/configuring/).

Kubernetes의 bootstrap token은 용도와 만료를 표현하고, node Lease는 heartbeat의
갱신 시각으로 가용성을 관측한다. 이 두 계약도 데이터 이동이나 애플리케이션 준비 증명과
별개다. DiskPressure는 bytes뿐 아니라 inode 부족도 포함한다.
[Bootstrap tokens](https://kubernetes.io/docs/reference/access-authn-authz/bootstrap-tokens/),
[Leases](https://kubernetes.io/docs/concepts/architecture/leases/),
[Node pressure](https://kubernetes.io/docs/concepts/scheduling-eviction/node-pressure-eviction/).

## 논문에서 가져올 내용

다음은 성능 개선을 재현한 결과가 아니라 원문의 설계와 입운구 적용에 관한 해석이다.
고전 기반 논문을 선택했으며 최신 논문이라고 표현하지 않는다. 원문 PDF 3개의 bytes와
SHA-256을 private source cache에 보존했다.

1. **Verma et al., “Large-scale cluster management at Google with Borg”, EuroSys 2015**.
   DOI `10.1145/2741948.2741964`; 읽은 핵심은 abstract와 §3.1–3.3(PDF 4–5쪽).
   지속 상태, 입장/배정, 노드의 실제 상태 보고와 장애 후 중복 작업 처리를 연결한다.
   우리에게는 N04/N05의 단절 복구와 실제 작업 상태 확인을 설계하는 근거다.
   Borg의 정책을 보호 서비스 종료 권한이나 우리 환경의 성능 보장으로 가져오지 않는다.
   [원문](https://research.google.com/pubs/archive/43438.pdf).
2. **Ghodsi et al., “Dominant Resource Fairness: Fair Allocation of Multiple Resource Types”, NSDI 2011**.
   읽은 핵심은 abstract와 다중 자원·dominant share 정의. CPU만의 슬롯 수 대신 여러
   자원 요구의 상대적 점유를 고려한다. 입운구에는 물리 예산/예약/실제 입장이 정확해진
   다음 배정의 공정성을 개선할 참고다. 이 알고리즘이 볼륨 이전이나 원격 RAM 공유를
   제공한다는 뜻은 아니다.
   [저자 원문](https://people.eecs.berkeley.edu/~matei/papers/2011/nsdi_drf.pdf),
   [학회 기록](https://www.usenix.org/conference/nsdi11/dominant-resource-fairness-fair-allocation-multiple-resource-types).
3. **Das, Gupta, Motivala, “SWIM: Scalable Weakly-consistent Infection-style Process Group Membership Protocol”, DSN 2002**.
   DOI `10.1109/DSN.2002.1028914`; abstract와 §1(PDF 1–2쪽).
   실패 탐지와 구성원 정보 전파를 분리하고 suspicion 단계로 오판을 줄인다.
   연결 단절을 즉시 새 실행 허가로 바꾸지 않는 상태 설계의 참고다. 약한 일관성의
   membership 목록은 자원 예약의 단일 원장이나 신뢰 검증을 대신하지 않는다.
   [저자 원문](https://www.cs.cornell.edu/projects/Quicksilver/public_pdfs/SWIM.pdf).

## 우선 구현할 작은 단위

아래 상태와 필드는 **제안, 미구현**이다. 기존 `launch` catalog와 native owner를 이어
쓰며 병렬 예약부·새 scheduler부터 추가하지 않는다.

```text
발견 → 소유 범위 확인 → 준비 중 → 기능 검증 중 → 배정 가능
                         │             │             │
                         └── 실패/격리 ─┘             └→ 신규 배정 중지 → 작업 정리 → 탈퇴
```

1. **가입 기록과 복구를 먼저 만든다.** 안정 node UID와 별칭, owner/접근 범위, 물리 parent,
   OS/아키텍처, bootstrap operation ID, 목표/관측 판본, 실패 단계·재개 방법을 기록한다.
   원격 준비 완료를 먼저 기록하고 검증 후 catalog에 배정 가능 프로필을 공개한다.
   로컬 공개가 실패하면 같은 operation ID로 원격 결과를 대조해 재개한다.
2. **작업별 실제 canary가 readiness를 결정한다.** CPU/Node·Python 버전뿐 아니라
   입력 전송→해시→제한된 작업→결과 해시→작업 공간 회수까지 시험한다. GPU는 별도
   UUID·driver/runtime·작은 계산 시험이 필요하다. Mac의 표본 RSS와 Linux의 cgroup
   hard limit을 같은 보장으로 표시하지 않는다.
3. **실제 저장소와 물리 예산을 결속한다.** filesystem/source/volume ID, backing volume,
   bytes·inode 여유, 작업 증가량·로그·캐시 보존, 접근 지연/대역폭을 기록한다.
   같은 물리 PC의 WSL/Windows 또는 같은 Proxmox의 VM을 독립 RAM으로 합산하지 않는다.
   parent의 강제 한도와 그 아래 owner 예약이 함께 만족되는지 검증한다.
4. **단절·재부팅·탈퇴를 닫는다.** boot ID·프로세스 시작 신원·unit invocation·실행 세대와
   결과를 대조한다. 이전 실행이 더 쓰지 못하게 확인한 뒤 재시도 가능한 작업만 다시
   배정한다. 연결 복구만으로 미확정 작업을 새 ID로 만들지 않는다. 보호 DB/HSWM은
   일반 batch와 다른 owner 복구 절차를 유지한다.

첫 수용 대상은 기존 OS가 준비된 빈 시험 VM 하나다. 정상 가입, 동일 요청 재실행,
원격 설치 후 통신 단절, 검증 실패, 잘못된 mount, coordinator 유실/재부팅, 신규 배정
중지 후 탈퇴를 확인한다. 모든 경우에서 미검증 노드는 배정 불가이며, 다른 실행과
데이터 경로·결과 ID는 보존되어야 한다. 그 뒤 Windows/WSL·Mac·GPU 변형을 확대한다.

## 연구 계보와 적용 한계

기존 `infrastructure-orchestration` 주제와 HOW_TO 모듈
`research:module:eb774eb7-e576-4cdf-a767-e562c5abadbd`를 재사용한다.
OMC의 `AGENT_CLOUD_RESEARCH.md`, `PROGRAM_LAUNCH.md`, `NATIVE_RESOURCE_MIGRATION.md`와
앞선 `omc-agent-cloud-20261017`, `omc-local-refresh-20261110`을 조회했다. 이번 질문은
그 실행 구조의 신규 노드 수명·실패 복구를 발전시키므로 별도 연구 저장소를 만들지 않는다.
문헌 분석은 이 HOW_TO 탐색 안에 포함한다. 코드·테스트의 owner는 OMC에 유지한다.

연구 boot packet에는 기존 HOW_TO 최신 pin과 module HEAD의 불일치가 별도로 표시됐다.
이를 과거 자료 삭제·재핀이나 실제 HSWM 실행의 허가로 해석하지 않았다. 이번 검토의
판정은 위 동결한 현재 소스와 실행 가능한 반례에 근거한다. 새 노드 자동화 구축,
Dell 공간 회수, 운영 장애 재현, 자동 데이터 이전과 효과 검증은 수행하지 않았다.
