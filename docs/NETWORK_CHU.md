# 우리 망 기반 CHU

2026-10-16 · SECONDARY_AI 구현. 기존 [CHU와 CHU_OS의 구분](HSWM_GRAPH_CHU_OS_BOUNDARY.md)을
따른다. CHU는 계산가능한 것을 포괄하는 개념이고, 여기서는 실제 개인 망의 관측을
CHU_OS v0.1 콘텐츠·역할 있는 하이퍼관계·스냅숏으로 구성한다.

실제 장비와 등록된 연결을 읽고 질의할 수 있는 **OMC 소유의 네트워크 CHU 표현**이다.
네이티브 검증은 CHU_OS의 메모리 참조 구현으로 수행한다. 영속 OS 커널 수용은
`NOT_SUBMITTED`, OS runtime은 `NOT_READY`, HSWM read-set은 `NOT_CONNECTED`로 남긴다.
CHU 철학 정본이나 공유 KG에 새 개체·관계를 쓰지 않는다.

## 포함한 망과 자원

| 기존 ID | 현재 관측 대상 | 보존하는 구분 |
|---|---|---|
| `host:pve` | Proxmox 물리 호스트 | 물리 호스트의 OS 가시 자원과 CT307 제약 |
| `host:dev-01` | CT307 개발 환경 | PVE 안의 컨테이너이므로 부모와 CPU/RAM을 합산하지 않음 |
| `host:dgx` | DGX 추론 장비 | CPU·호스트 RAM·GPU 관측과 부팅 ID |
| 기존 GB10 GPU UUID | DGX GPU | UMA 공유 RAM을 독립 VRAM으로 환산하지 않음 |
| `host:data-01`, `host:codekg-01` | 추가 개인 컨테이너 등록 | 현재 broker가 관측하지 않은 자원은 미관측 |
| `host:mac-operator`, `host:macbook`, `host:windows-metahumo` | Mac·Windows 등록 | 현재 자원량·실행 가능 상태를 추정하지 않음 |
| `router:lgu-gapd7500r`, `router:tplink-inner` | 개인 라우터 등록 | 등록 관계와 실제 도달성·성능을 구별 |
| dev-01 → DGX, DGX → dev-01 | 방향별 통신 경로 | 대역폭·RTT는 현재 `UNKNOWN` |

개인 범위의 등록 호스트 8개·라우터 2대와 관측된 GB10을 포함한다. 현재 broker의 실제
호스트 관측은 dev-01·PVE·DGX 3개다. 나머지는 `UNOBSERVED_IN_CURRENT_OWNER_LEDGER`로
남기고 숫자나 시각을 만들어 넣지 않는다. 회사 범위 등록은 이번 개인 망에서 제외한다.
개인 장비의 기존 `AccessRoute`도 별도 엔티티로 포함한다. `TARGETS`·`VIA`의 출처와
방향을 유지해 SSH 경유·Proxmox 접근 문맥을 질의할 수 있다. 이 접근 경로는 물리 링크,
대역폭·지연 실측이나 실행 권한을 뜻하지 않는다. 원천에 없는 라우터 간 물리 연결은 만들지 않는다.
망 스캔, 대역폭 포화 실험, 모델·타이머 변경을 하지 않는다.
SSH 호출 시간이나 이전 작은 파일 왕복을 작업 전송 대역폭·RTT로 취급하지 않는다.
호스트의 CPU 사용률·MemAvailable·cgroup·압력은 실제 관측과 시간·TTL·관측 위치를 보존한다.
이 값은 owner의 예약 가능량과 다르므로 CPU/RAM/GPU admission은 모두 `UNKNOWN`이다.

## 사용자 선언 맥락

2026-10-17 사용자 원문은
[`records/2026-10-17/network-metahumo-canon/user-verbatim.txt`](../records/2026-10-17/network-metahumo-canon/user-verbatim.txt)에
UTF-8/LF 바이트로 보존한다. collector는 그 파일의 SHA-256을 `USER_PRIMARY` source로
핀하고, 선택적 `semantic_context` 컬렉션에 `SECONDARY_AI` 정규화 claim 두 개를 넣는다.
이는 이전 입력에 없던 선택적 컬렉션이므로 기존 입력의 content byte/CID는 바꾸지 않는다.

첫 claim은 사용자 선언인 “delltower 10G 컴퓨터의 메타휴모화”를 `METAHUMO_ENABLED` role
binding으로 보존한다. `host:delltower-precision-7960`은 legacy 별칭의 후보일 뿐이며,
`LEGACY_ALIAS_MATCH_NOT_HARDWARE_IDENTITY_CONFIRMED` 상태로 남긴다. 따라서
`host:proxmox-metahumo`, `host:windows-metahumo` 또는 다른 장비와 병합하지 않고, host entity,
admission, 실행 권한도 추가하지 않는다. 둘째 claim은 개인망의 사용자 선언 맥락을
`DIMENSION_WALKER`로 보존한다. 이는 망 성능 링크나 물리 장비 identity가 아니다.

두 claim 모두 `measurement_status: NOT_MEASURED`다. 10G 표기는 실제 NIC, throughput, latency
또는 link capacity 측정이 아니므로 기존 방향별 link metrics는 계속 `UNKNOWN`이고 리밸런서
topology로 넘어가지 않는다. `network_chu.py query`는 이 컨텍스트를 그대로 반환하지만
`topology`와 admission 출력에는 소비하지 않는다.

이 선언을 포함한 2026-10-17 로컬 입력은
`.local/chu-network/observed-network-input-role-context.json`, CHU는
`.local/chu-network/network-chu-role-context.json`에 생성했다. 콘텐츠 148개·하이퍼관계
132개를 실제 CHU_OS 참조 모델로 검증했고 RDF/SHACL·왕복·역할 끝점 검사를 통과했다.
관련 테스트 23개도 같은 Python 환경에서 모두 통과했다. 기존 이름의 입력·CHU와
placement/HSWM 문맥을 가진 기존 리밸런서 상태 파일은 원래 바이트를 유지한다.

`network_chu_collect.py`는 두 실제 systemd 서비스의 owner가 일치하는지 확인한다. 기본 수집은
Dashboard의 policy와 최대 2 MiB observation snapshot만 읽는
`omc-owner-observation-view/1`이며, 원문 바이트 SHA-256을 input에 핀한다. ledger와 job payload는
읽지 않으므로 `ledger_state: NOT_READ`, `dispatch_readiness: UNKNOWN`이고 실제 owner readiness나
예약 부재를 주장하지 않는다. 각 host/parent의 `observed_at`와 policy TTL은 개별 관측에 보존한다.
`--refresh`는 기존 등록 관측기를 한 번 실행한다. 선택한 registry·프로그램 바이트 digest도 보존한다.
이 파일 digest는 선택한 로컬 바이트를 식별하며 과거 원격 관측이 그 코드로 실행됐다는 증명으로
확대하지 않는다.

## 방향별 SSH 작업 비용

`scripts/network_transfer_probe.py`는 등록된 dev-01 ↔ DGX SSH 접근 경로에서 고정된
생성 바이트를 보내고 바이트 수·SHA-256·부팅 ID를 확인한다. 방향마다 1 MiB를
워밍업 1회와 측정 3회 보내므로 전체 payload는 8 MiB다. 새 SSH 연결을 사용하고
다중 연결 공유·압축을 끈다. 모델, 파일, 리스너 또는 타이머를 설치하지 않는다.
실행 전에 실제 공통 owner와 활성 예약 부재를 검사하고 같은 execution lock을 잡는다.
이 진단의 범위는 `DIAGNOSTIC_NOT_RESOURCE_LEASE`다.

관측 시간에는 SSH 연결 준비·바이트 생성·전송·해시·프로세스 종료가 포함된다.
이는 [OpenSSH 연결 공유 설정](https://man.openbsd.org/ssh_config.5)을 고정한 **작업 전체 비용**이다.
회선 대역폭이나 네트워크 RTT로 환산하지 않는다. 최대 표본값은 관측된 최대값이며
통계적 상한으로 주장하지 않는다. 별도 client/server를 사용하는
[iperf3의 전송 측정](https://software.es.net/iperf/invoking.html)과도 구별한다.

프로필은 method·route·client/worker digest, 크기, 방향, 양 끝 부팅 ID, 측정 시각과
90초 TTL을 포함한다. 실패·불완전 결과는 `FAILED`로 남기며 CHU 수집기로 가져오지 못한다.
`transport_profiles`는 선택적 CHU 컬렉션이고, 기존 `links`와 별도 역할로 연결한다.
확장 필드가 없는 이전 CHU는 바이트·CID를 바꾸지 않고 계속 검증된다.

```sh
python3 scripts/network_transfer_probe.py --owner /absolute/path/METAHUMOTONIC_DASHBOARD \
  --out .local/network-transfer/latest.json
python3 scripts/network_chu_collect.py --owner /absolute/path/METAHUMOTONIC_DASHBOARD \
  --refresh --transfer-measurements .local/network-transfer/latest.json \
  --out .local/chu-network/observed-network-input.json
```

probe의 `--refresh`는 기존 결과 파일을 교체하는 옵션이다. owner 관측 갱신과 다르다.
기존 타이머 관측이 만료되었다면 먼저 위 수집기의 `--refresh`로 등록 관측기를 실행한다.
프로필 수집 후 앞 절의 build/check/native 검증 명령으로 새 스냅숏을 만든다.

리밸런서의 owner workload 등록에 `transfer_profile_refs`를 명시했을 때만
별도 `transport_evidence`가 나온다. 각 ref는 `from_host_uid`, `to_host_uid`, `uid`,
`definition_digest`를 지정한다. 정확히 같은 1 MiB·방법·등록 ref·부팅·유효 시각에서만
`max_observed_operation_ms`를 보여준다. 449바이트 작업이나 다른 크기로 외삽하지 않는다.
이 정보는 `DIAGNOSTIC_NOT_PLACEMENT_COST`이며 기존 physical link 비용, 네트워크 여유량,
CPU/RAM/GPU admission, READY/HOLD 또는 이동 결정을 바꾸지 않는다.

2026-10-16 10:26 UTC 실제 제한 측정에서는 총 8 MiB의 바이트 수·SHA-256과 양 끝 부팅 ID를
확인했다. 아래 값은 측정 표본 3개의 SSH 작업 전체 시간이며 워밍업은 제외했다.

| 방향 | 중앙값 | 최대 관측값 |
|---|---:|---:|
| dev-01 → DGX | 584.896 ms | 589.549 ms |
| DGX → dev-01 | 572.228 ms | 573.669 ms |

프로필을 포함한 새 CHU는 콘텐츠 156개·하이퍼관계 141개·incidence 357개였고, 실제
참조 모델의 RDF/SHACL·왕복·역할 질의·재실행 검사를 통과했다. snapshot CID는
`urn:sha256:5c1106107d5cbb747e17c8de48d92c0d8331d018433a1c7f910b09893801b86e`다.
수집기 → CHU → 리밸런서 관측의 snapshot 결속도 확인했다. 449바이트 사용자 원문의
비용 요청은 `UNKNOWN: no extrapolation`으로 거절됐고, 물리 측정 링크 수는 0개다.
90초 이후 프로필은 만료되므로 이 표는 당시 관측이다.

기본 환경 회귀는 184개 중 183개 통과·RDF 의존성 검사 1개 skip이며, 실제 CHU_OS
환경에서는 별도 native test 5개와 위 스냅숏 검사가 통과했다. 기존 placement 상태 바이트,
generation 2, USL graph와 449바이트 사용자 원문은 그대로였고, 자원 이동은 실행하지 않았다.

## 정체성·역할·판본

`omc:network:personal`은 이 표현의 안정적인 논리 ID다. 콘텐츠 노드의 ID는 실제 바이트의
`urn:sha256:…`이고, 관측이 바뀌면 새 root·snapshot CID가 생긴다. 파일명은 저장 위치다.
이전 artifact는 해당 시각의 불변 관측이며 현재 상태로 자동 갱신되지 않는다.

CHU_OS에 이미 등록된 `group(group, member…)`만 사용한다. root는 순서·의미 역할을 가진
occurrence를 묶고, 각 occurrence는 실제 payload 노드와 다시 연결된다. 링크에는
`source`·`target`, 공유 자원에는 `physical_host`·`contained_host`, GPU에는
`resident_host`라는 OMC payload 역할을 보존한다. 이를 새 native relation으로 등록하지 않는다.
같은 바이트가 여러 장비·역할에 쓰이면 콘텐츠 노드는 공유하고 occurrence는 구별한다.
원래 registry의 관계는 별도 `registered_relations`에 원래 predicate·출처·판본과 함께
보존하고 `registered_source`·`registered_target`으로 연결한다. 등록 사실을 현재 관측으로
승격하지 않는다. CHU_OS의 7개 source pin도 콘텐츠 노드로 포함해 snapshot CID와 결속한다.

검사기는 그래프에서 입력을 역구성해 원본 입력 CID와 대조하고, 예상 네이티브 그래프를 다시
구성해 모든 바이트·역할·순서·끝점·상태 CID를 비교한다. source/target 교환이 문법상 유효한
`group`이어도 원래 네트워크 바인딩과 다르면 거절한다.

네이티브 검사는 CHU_OS의 `scripts/chu_model.py`와 6개 계약·shape 파일을 바이트로 핀한다.
실제 `Model.apply(create → link)`와 같은 요청 재실행, 이전 snapshot 보존, 모든 노드 바이트와
edge record를 대조한다. 소유 모델의 RDF·SHACL 검사 후 N-Triples 왕복의 triple 집합과
snapshot을 고정한 `(edge, role, ordinal, node)` 질의 답 전체도 비교한다.
결과 `REFERENCE_MODEL_ACCEPTED`는 이 참조 모델과의 호환성이다.

## 수집·생성·질의

개인 관측·연결 설정·생성물은 ignored `.local/chu-network/`에 mode `0600`으로 둔다.
공통 원장, CHU_OS 코드 또는 HSWM 상태를 복사해 새 운영 owner로 만들지 않는다.

```sh
OMC_OWNER_ROOT="$(realpath ../METAHUMOTONIC_DASHBOARD)"
OMC_CHU_OS_ROOT="$(realpath ../CHU_OS)"

python3 scripts/network_chu_collect.py --owner "$OMC_OWNER_ROOT" --refresh \
  --out .local/chu-network/observed-network-input.json
python3 scripts/network_chu.py build --chu-root "$OMC_CHU_OS_ROOT" \
  --input .local/chu-network/observed-network-input.json \
  --out .local/chu-network/network-chu.json
python3 scripts/network_chu.py check --bundle .local/chu-network/network-chu.json
python3 scripts/network_chu.py query --bundle .local/chu-network/network-chu.json --host host:dgx

"$OMC_CHU_OS_ROOT/.venv/bin/python" scripts/network_chu_native.py \
  --chu-root "$OMC_CHU_OS_ROOT" --bundle .local/chu-network/network-chu.json
```

네이티브 검사는 이미 준비된 CHU_OS Python 환경을 사용한다. 패키지 설치나 CHU_OS의
데모 결과를 이번 망의 검증으로 대신하지 않는다. 기본 OMC Python에 RDF 의존성이 없으면
해당 unit test만 명시적으로 skip하고 실제 네이티브 검사를 별도 환경에서 수행한다.
관측은 90초 TTL이다. 나중에 조회하면 같은 artifact도 `STALE_OR_FUTURE`로 표시될 수 있다.
전체 artifact를 매분 Git에 기록하지 않고 수집·생성 명령으로 재생성한다.

2026-10-16 09:14 UTC의 실제 생성·검증에서는 콘텐츠 146개·하이퍼관계 131개·incidence
331개가 수용됐다. snapshot CID는
`urn:sha256:fb3da8bae1fddd0b5c8dae4927a7699711f1a542aa5126edd012af9014c6a9fc`다.
수집 당시 호스트 3개는 `FRESH`, 나머지 5개는 `UNOBSERVED`였으며 실측 경로는 0개였다.
Python 3.13.5·RDFLib 7.6.0·pySHACL 0.40.1의 실제 소유 환경에서 네이티브 검증과
unit test 5개를 통과했다. 기본 환경 회귀는 167개 중 166개 통과·해당 의존성 검사 1개 skip이다.
기존 USL graph와 449바이트 사용자 원문은 이전 검증 판본과 같고 placement generation은 2다.

## 리밸런서가 소비하는 경로

```sh
python3 scripts/rebalance_observation.py observe --host-uid host:dev-01 \
  --network-chu .local/chu-network/network-chu.json
python3 scripts/network_chu.py topology --bundle .local/chu-network/network-chu.json --host host:dgx
```

기존 `normalize-runtime --runtime …`에도 `--network-chu`를 사용할 수 있다. 출력 source에
실제로 읽은 network UID·root·snapshot CID를 남겨 후속 계획의 observation digest와 결속한다.
기존 `--topology`와 동시에 지정할 수 없다.

CHU의 연결 목록 중 등록 측정·방향·양 끝 부팅 ID·호스트와 링크의 TTL이 모두 맞는 경로만
기존 `omc-rebalance-topology/1`로 전달한다. 현재는 미측정 링크 두 개를 CHU에서 질의할 수
있지만 리밸런서의 측정 링크 목록은 비어 있다. 역방향 성능을 복제하지 않는다.
독립 리밸런서도 기존 CPU/RAM/GPU admission·방향별 비용·TTL을 다시 검사한다.
스냅숏의 존재나 참조 모델 검사가 자원 예약·이동 권한이 되지 않는다.

다음 구현은 등록된 경로별 제한 측정, 공통 physical pool을 반영한 owner 예산,
이동 가능한 workload의 실행·rollback 계약, HSWM owner가 수용한 read-set 연결이다.
이번 네트워크 CHU가 이들의 자원 최적화 효능이나 분산 OS 실행을 입증하지는 않는다.

참고한 공식 자료: [CHU_OS 소유 계약](../../CHU_OS/spec/DATA_MODEL.md),
[CHU_OS 정체성](../../CHU_OS/spec/IDENTITY.md),
[hwloc의 topology·허용 자원 구분](https://www.open-mpi.org/projects/hwloc/doc/v2.14.0/faq.html),
[Linux 네트워크 namespace와 sysfs](https://docs.kernel.org/networking/sysfs-tagging.html).
외부 자료는 구현 판단의 근거이며 OMC가 hwloc을 설치·도입했다는 뜻은 아니다.
