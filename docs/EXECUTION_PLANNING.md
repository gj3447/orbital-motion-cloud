# 하드웨어별 실행 후보 비교

`scripts/execution_plan.py`는 [하드웨어·소프트웨어 적응 계획](HARDWARE_SOFTWARE_FIT_PLAN.md)의
첫 두 단계에 해당하는 제한된 비교 도구다. K01의 `scalar-exact-v1`과
`chunked-exact-v1`을 대상으로, 같은 작업·입력의 후보가 현재 장비 조건에 맞는지 검사하고
전체 예상 시간을 비교한다. 기존 K01 계약과 구현을 재사용한 코드이며 설명과 정책은 SECONDARY_AI다.
추가한 [네이티브 변형](NATIVE_VARIANTS.md)은 동일 계약의 C 구현을 고정된 두 빌드로 제공하며,
별도 artifact 핀을 갖는 measurement `/2`로 같은 검증 경로에 연결한다.

## 입력과 판정

- **소유 등록** `omc-fit-registry/1`: 호스트·부팅·capability 해시, 자원 예산·잔여량 기준,
  정확한 K01 artifact·계약 판본, 허용 ISA·Python runtime·CPU feature, 비용 추정과 개선 문턱.
- **후보 요청** `omc-fit-request/1`: K01 spec, 기준 후보 ID, 등록된 추정 ID를 참조하는 후보 목록.
  후보가 명령·바이너리 해시·비용·자원 한도를 덮어쓰면 거절한다.
- **불변 입력**: K01 바이너리 입력. 실제 바이트를 spec의 encoding·count·SHA-256과 대조한다.
- **관측** `omc-execution-observation/1`: `observe`가 읽는 OS·Python·CPU feature와 메모리·루트 디스크.
  관측 시작 시각부터 최대 90초 동안 유효하다. 호스트별 관측 하나만 받는다.

추정은 정확한 spec의 의미 digest, 호스트의 capability digest, variant와 설정에 결속한다.
후보 ID는 요청 안에서 쓰는 이름이다. 작업의 정체성은 별도의 K01 spec으로 유지하고,
실제 후보 내용은 소유 등록의 추정 ID로 고정한다. 등록 파일은 소유자가 검토한 입력으로 취급한다.
비용은 `transfer + build + queue + execute + verify + rebind`의 **비음수 정수 밀리초**다.
추정 근거를 반드시 적으며 도구는 이 값을 성능 실측으로 바꾸지 않는다.
자원 요구량 역시 소유자가 선언한 예산으로, 실제 peak memory 측정 결과가 아니다.

관측 만료·미래 시각·부팅/장비 판본 변경·지원되지 않는 ISA/runtime·필수 feature 미관측·용량 부족은
해당 후보를 부적격으로 만든다. 기준 후보도 부적격이면 `BLOCKED`와 선택값 `null`을 출력한다.
기준안이 적격이면 절대 개선량과 상대 개선율을 **모두** 만족하는 후보만 선택한다.
동점이나 이득 없음은 기준안을 유지하고, 동률 대안은 후보 ID 사전순으로 고른다.

## 로컬 사용 예

아래 예는 현재 장비의 관측과 K01 입력을 만들되, 비용에는 명시적으로 **합성 예시값**을 쓴다.
이 예의 선택 결과로 실제 속도 향상을 주장할 수 없다. 실제 사용에서는 소유자가 검토한
장비 등록·자원 예산·비용 모델로 바꾼다. `.local/`의 개인 입력·관측·출력은 Git에서 제외된다.

저장소 루트에서 실행한다.

```sh
python3 -B - <<'PY'
import json
from pathlib import Path
from research.k01_workload_contract import workload as w
from scripts.execution_observation import observe

root = Path('.local/fit')
root.mkdir(parents=True, exist_ok=True, mode=0o700)
observation = observe('host:local')
assert observation['status'] == 'OK', observation['errors']
caps = observation['capabilities']
payload = w.encode_input([2, -1, 7])
spec = w.make_spec('omc:example:sum', payload)
host = dict(host_uid='host:local', boot_id=observation['boot_id'],
            capabilities_sha256=observation['capabilities_sha256'],
            memory_reserve_bytes=256 * 1024**2, disk_reserve_bytes=8 * 1024**3,
            memory_limit_bytes=256 * 1024**2, disk_limit_bytes=1024**2)
requirements = dict(architectures=[caps['architecture']], system=caps['system'],
                    python_implementation=caps['python_implementation'],
                    python_min_version=[3, 10, 0], cpu_features=[])
variants, estimates, candidates = [], [], []
for uid, elapsed in [('scalar-exact-v1', 100), ('chunked-exact-v1', 80)]:
    variants.append(dict(variant_uid=uid, artifact_sha256=w.artifact_digest(),
        definition_sha256=w.DEFINITION_SHA256, contract_uid=w.CONTRACT_UID,
        contract_revision=1, requirements=requirements,
        memory_required_bytes=64 * 1024**2, disk_required_bytes=len(payload)))
    estimates.append(dict(estimate_uid='estimate:' + uid,
        semantic_sha256=w.semantic_digest(spec), host_uid=host['host_uid'],
        variant_uid=uid, capabilities_sha256=host['capabilities_sha256'],
        settings={} if uid == 'scalar-exact-v1' else {'chunk_size': 32},
        cost_ms=dict(transfer=0, build=0, queue=0, execute=elapsed, verify=1, rebind=0),
        basis='Synthetic documentation example; not a performance measurement.'))
    candidates.append(dict(candidate_uid=uid, estimate_uid='estimate:' + uid))
registry = dict(schema='omc-fit-registry/1', hosts=[host], variants=variants,
    estimates=estimates, minimum_improvement_fraction=0.1, minimum_improvement_ms=10)
request = dict(schema='omc-fit-request/1', spec=spec,
    baseline_candidate_uid='scalar-exact-v1', candidates=candidates)
for name, value in [('observation', observation), ('registry', registry), ('request', request)]:
    (root / (name + '.json')).write_text(json.dumps(value))
(root / 'input.bin').write_bytes(payload)
PY
python3 -B scripts/execution_plan.py compare \
  --registry .local/fit/registry.json --request .local/fit/request.json \
  --input .local/fit/input.bin --observation .local/fit/observation.json
```

관측만 다시 수집하려면 `python3 -B scripts/execution_plan.py observe --host host:local`을 쓴다.
출력은 stdout JSON이며, `--observation`은 호스트별로 반복할 수 있다. 입력 파일은 일반 파일만 받고
JSON은 파일당 1MiB, 호스트·변형·추정·후보·관측은 각각 최대 64개다. 중복 키·ID와 NaN/Infinity는 거절한다.
종료값은 비교 제안/관측 정상 `0`, 기준안 부적격/부분 관측 `2`, 입력·조회 오류 `1`이다.

## 현재 경계와 검사

출력 `omc-fit-comparison-proposal/1`은 입력·등록·관측·계획기 해시와 후보별 거절 이유를 남긴다.
`execution_permitted`, `reservation_created`, `observed_performance`는 모두 `false`다.
호스트 ID와 예산 등록은 소유자 선언이며 인증 증명이 아니다. 관측은 보이는 OS와 cgroup 한도만
반영하며 VM 바깥의 물리 호스트 여유나 다른 참여자의 자원을 확정하지 않는다.
루트 디스크 관측은 20TB/4TB 저장장치 관측과 구별한다. 기존 DGX monitor의 다른 관측 schema를
자동 변환하지 않는다.

운영 작업의 배치·파일 복사·예약·취소·원복, 새 변형 생성·컴파일, HSWM 의미 그래프 쓰기와 CHU_OS admission은
후속 작업이다. 아래 측정 명령은 등록된 순수 K01 계산만 로컬에서 실행한다.
K01의 두 변형은 같은 Python 소스의 로컬 계산이며 이기종 실행 검증을 완료한 것이 아니다.
이 도구는 기존 HSWM/CHU_OS 경계와 소유 전송기의 계약을 유지하는 비교 입력을 제공한다.

```sh
python3 -B -m unittest discover -s tests -p 'test_execution_*.py' -v
```

## 실측으로 후보 재검증

`scripts/execution_measure.py`는 등록된 두 변형과 서로 다른 청크 설정을 최대 8개까지 비교한다.
`benchmark`는 실제 계산을 수행한다. 앞의 예제로 생성한 등록 파일과 입력을 사용할 수 있다.

```sh
proxmox-scratch run omc-fit-measurement --max-bytes 33554432 --timeout 180 -- bash -eu -c '
  python3 -B scripts/execution_measure.py benchmark \
    --registry .local/fit/registry.json --request .local/fit/request.json \
    --input .local/fit/input.bin --host host:local > .local/fit/measurement.json
'
python3 -B scripts/execution_measure.py assess \
  --registry .local/fit/registry.json --request .local/fit/request.json \
  --input .local/fit/input.bin --host host:local \
  --measurement .local/fit/measurement.json
```

등록된 메모리 상한은 worker의 256MiB 주소 공간 한도를 수용해야 한다. 관측된 메모리도
이 한도와 소유자의 잔여량 기준을 충족해야 한다. 새 프로세스에만 CPU affinity와
메모리·파일 쓰기·CPU 시간 제한을 걸며, 전체 측정의 wall budget은 최대 60초다.
초과·오류·정확성 실패에서는 성공 measurement를 출력하지 않는다. `benchmark`는 반드시
프로젝트의 managed scratch 규칙에 따라 실행한다. 출력 파일은 개인 `.local/`에 보관한다.

기본 프로토콜은 탐색 3회, 별도 재검증 9회, 회당 표본 3개, 표본당 8회 계산, warmup 2회다.
각 worker는 12개 부호·경계·overflow 입력으로 먼저 검사하고, 측정 중에도 매 계산 결과를
독립 verifier와 대조한다. 후보 순서는 seed로 섞고 탐색에서 고른 하나만 기준안과 새 worker에서
비교한다. 재검증 결과로 다른 후보를 다시 탐색하지 않는다.

측정 범위는 **입력이 메모리에 준비된 상태의 실행과 검증**이다. 프로세스 시작·파일 읽기·전송·빌드
시간 전체를 측정한 것이 아니다. batch duration은 정수 ns, 호출당 시간과 중앙값은 정확한 유리수로
유지한다. 출력 `measured_candidate_costs`의 `measured_execute_verify_holdout_median_ns`와
`owner_estimated_other_cost_ms`를 구별한다.
전송·빌드·대기·재배치의 네 항목은 여전히 소유자 추정치다. worker peak RSS는 전체 프로세스 값이며
개별 변형의 peak memory 측정이나 보장으로 사용하지 않는다.

각 재검증 회차가 절대·상대 개선 문턱을 모두 만족했는지를 세고, 정확 단측 sign test에서
`p <= 0.05`일 때만 후보를 제안한다. 이 규칙은 독립 회차라는 통계적 가정을 가지며, 공유 장비의
상관된 부하까지 제거한 성능 보장은 아니다. 근거가 부족하면 기준안을 유지한다.
`assess`는 원시 표본과 판정을 다시 계산하고 source·spec·설정·장비·부팅·현재 관측을 검사한다.
measurement는 종료 후 300초 동안만 사용한다. 해시는 변경 검출용이며 측정자의 인증을 대신하지 않는다.

이 구현은 다음 공식 자료의 평가 원칙을 적용한 OMC 설계다. 해당 시스템을 설치하거나
동일 성능을 재현했다는 주장은 아니다.

- [TVM MetaSchedule](https://tvm.apache.org/docs/deep_dive/tensor_ir/tutorials/meta_schedule.html): 제한된 탐색과 실제 장비 측정을 연결한다.
- [pyperf 2.10.0](https://pyperf.readthedocs.io/en/stable/run_benchmark.html): warmup·여러 worker·측정 불안정을 다룬다.
- [Google Benchmark](https://google.github.io/benchmark/user_guide.html): 반복 실행과 후보 순서 무작위화를 지원한다.
- [KernelBench-Verified, 2026](https://arxiv.org/abs/2607.16241): 강한 기준 구현·다양한 입력의 정확성 검사·메모리 평가를 강조한다. GPU 연구이며 이번 CPU 결과와 구별한다.

2026-10-16 로컬 확인: 65,536개 부호 혼합 입력, scalar와 세 청크 설정, 총 12개 worker에서
탐색 후보 `chunk4096`은 별도 재검증의 5% 개선 기준을 3/9회 충족했다(`p=233/256`).
판정은 `BASELINE_RETAINED_NOISE_OR_THRESHOLD`였다. 이 측정은 속도 향상 주장을 지지하지 않는다.
입력 생성식은 `[((i * 17) % 97) - 48 for i in range(65536)]`, 청크 크기는 32·4096·8192,
seed는 `20261016`이며 나머지 프로토콜은 위 기본값이다. 이 입력을 다시 측정할 때는 spec과
추정의 의미 digest도 함께 새 입력에 맞추고, 측정 전에 절대 문턱 0ms·상대 문턱 5%를 등록한다.
