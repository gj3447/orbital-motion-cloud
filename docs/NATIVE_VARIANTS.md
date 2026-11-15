# 네이티브 K01 변형

`native/sum_i64.c`는 기존 K01의 입력·정확한 정수 합·최종 overflow 계약을 C로 구현한다.
`research/k01_workload_contract/workload.py`와 과거 실험 핀은 변경하지 않는다.
구현·빌드 정책과 아래 설명은 SECONDARY_AI다.

## 같은 의미, 다른 실현

wire는 기존 8-byte header, little-endian count, signed int64 원소다. C 커널은 바이트를
직접 읽어 alignment·aliasing에 의존하지 않고 `__int128`에 누산한다. 최대 65,536개 원소의
중간 합은 이 범위 안에 있다. 최종 합만 int64 범위를 검사하므로 큰 중간 합이 나중에
상쇄되는 유효한 입력도 처리한다. 잘못된 header·개수·부족/후행 바이트·NULL ABI 인수는 거절한다.

네이티브 실행 adapter는 wire의 경계·count·SHA와 정확한 spec을 검사하고 Python 정수 배열을
만들지 않은 채 C에 전달한다. 이후 별도로 시간을 재는 verifier는 원문을 완전히 디코딩하고
기존 Python oracle과 대조한다. **보고하는 총 시간에는 실행과 이 독립 검증이 모두 포함된다.**
따라서 관측한 차이는 wire 처리·ctypes 경계·검증을 포함한 파이프라인 차이이며, C loop만의
성능으로 해석하지 않는다.

## 두 빌드와 호환성

| Variant | 고정 CPU 옵션 |
| --- | --- |
| `native-i128-generic-v1` | `-march=x86-64 -mtune=generic` |
| `native-i128-host-v1` | `-march=native -mtune=native` |

공통 옵션은 `-std=c11 -O3 -fPIC -shared -Wall -Wextra -Werror`다.
현재 지원 대상은 Linux x86-64와 `/usr/bin/gcc`다. request에서 compiler·source·argv·flags·library
경로를 받지 않는다. 빌드 subprocess는 고정 PATH와 locale만 가진 환경에서 최대 30초 실행한다.

두 artifact 모두 현재 관측의 capability 해시에 보수적으로 결속한다. generic이라는 이름으로
다른 장비의 ABI·운영체제·CPU 호환성이 검증됐다고 가정하지 않는다. `-march=native`가
항상 더 빠르다고 가정하지도 않는다. 기존 Python 후보와 함께 측정해 고른다.

## 빌드와 등록

```sh
proxmox-scratch run omc-native-build --max-bytes 33554432 --timeout 180 -- bash -eu -c '
  python3 -B scripts/execution_native.py build --variant native-i128-generic-v1
  python3 -B scripts/execution_native.py build --variant native-i128-host-v1
'
```

`.local/native/<variant>/artifact.json`과 내용 주소 `.so`는 runtime reader가 사용하는 로컬 캐시다.
소스·adapter·계약·GCC driver 해시/버전·고정 flags·capability·binary·build identity를 검사한다.
이 정보는 전체 linker·headers·OS를 고정한 hermetic toolchain 증명이 아니다.
같은 바이너리 바이트를 공유해도 variant별 빌드 출처는 구별한다. 빌드가 없거나 바뀌면 자동 실행
대신 오류를 반환한다. 라이브러리는 worker의 검사 경계에서 결속하고 timed call에서는 그 binding을
재사용한다. 부모와 worker는 측정 전후에 artifact 정보를 다시 대조한다.

[기본 비교 예제](EXECUTION_PLANNING.md#로컬-사용-예)를 실행한 뒤 다음처럼 별도 연구 입력을 만들 수 있다.
이 예제의 등록 정책은 실제 운영 자원 승인과 구별한다.

```sh
python3 -B - <<'PY'
import copy
from pathlib import Path
from research.k01_workload_contract import workload as w
from scripts import execution_native as n
from scripts import execution_plan as p

root = Path('.local/fit-native')
root.mkdir(parents=True, exist_ok=True, mode=0o700)
registry = p.read_json(Path('.local/fit/registry.json'))
request = p.read_json(Path('.local/fit/request.json'))
payload = w.encode_input([((i * 17) % 97) - 48 for i in range(65536)])
request['spec'] = w.make_spec('omc:example:native', payload)
for estimate in registry['estimates']:
    estimate['semantic_sha256'] = w.semantic_digest(request['spec'])
    if estimate['variant_uid'] == 'chunked-exact-v1':
        estimate['settings'] = {'chunk_size': 4096}
template = copy.deepcopy(registry['variants'][0])
template['disk_required_bytes'] = len(payload)
for uid in n.NATIVE_VARIANTS:
    info = n.describe(uid)
    variant = dict(template, variant_uid=uid, artifact_sha256=info['artifact_sha256'])
    registry['variants'].append(variant)
    estimate = copy.deepcopy(registry['estimates'][0])
    estimate.update(estimate_uid='estimate:' + uid, variant_uid=uid, settings={},
        cost_ms=dict(transfer=0, build=0, queue=0, execute=1, verify=1, rebind=0),
        basis='Warm reused local artifact; compile time is accounted separately.')
    registry['estimates'].append(estimate)
    request['candidates'].append(dict(candidate_uid=uid, estimate_uid=estimate['estimate_uid']))
registry['minimum_improvement_ms'] = 0
registry['minimum_improvement_fraction'] = 0.05
for name, value in [('registry', registry), ('request', request)]:
    (root / (name + '.json')).write_bytes(p.canonical(value))
(root / 'input.bin').write_bytes(payload)
PY
proxmox-scratch run omc-native-measure --max-bytes 33554432 --timeout 180 -- bash -eu -c '
  python3 -B scripts/execution_measure.py benchmark \
    --registry .local/fit-native/registry.json --request .local/fit-native/request.json \
    --input .local/fit-native/input.bin --host host:local > .local/fit-native/measurement.json
'
python3 -B scripts/execution_measure.py assess \
  --registry .local/fit-native/registry.json --request .local/fit-native/request.json \
  --input .local/fit-native/input.bin --host host:local \
  --measurement .local/fit-native/measurement.json
```

## 측정과 비용

네이티브 후보를 포함한 measurement는 `/2` 형식으로 variant별 artifact·build·컴파일 시간과
dispatcher 해시를 담는다. 각 worker의 핀도 별도로 검사한다. 기존 `/1`은 Python 후보에만 쓰며
네이티브를 핀 없이 수용하지 않는다. 정확성 preflight·별도 holdout·개선 문턱·sign test는 기존과 같다.

측정은 준비된 artifact의 warm 실행·검증이다. `build_amortization`은 기록한 compiler 시간과
holdout의 호출당 warm 중앙값 차이로 손익분기 호출 수를 계산한다. 선택 artifact의 추가 빌드와
후보 전체의 빌드를 구별하며, 데이터 이동·library load·프로세스 시작·탐색 시간까지 포함한 운영
손익분기점이나 성능 보장으로 해석하지 않는다. 양의 이득이 없으면 호출 수는 `null`이다.

## 2026-10-16 로컬 확인

전체 테스트 103개와 UBSan standalone 검사를 통과했다. Linux x86-64, CPython 3.13.5,
GCC 14.2.0에서 위 65,536개 입력으로 Python scalar·chunk4096·native generic·native host의
네 후보를 비교했다. 탐색 3회 뒤 별도 holdout 9회, 회당 표본 3개·loops 8·warmup 2,
seed `20261016`으로 총 12개 worker를 실행했으며 측정은 약 19.98초에 끝났다.

선택은 `native-i128-generic-v1`이었다. holdout warm 실행+독립 검증 중앙값은 Python scalar
`233154611/8 ns`(29.1443ms), 선택 후보 `133927543/8 ns`(16.7409ms)였다.
현재 장비·입력·프로토콜에서 약 **1.74배**이며, 5% 개선 문턱을 9/9회 통과했다(`p=1/512`).
host 빌드를 선택하지 않았으며, 이 holdout은 선택 후보와 기준안의 차이를 검증한다.
다른 네이티브 후보에 대한 보편적 우위나 다른 입력·장비의 성능을 주장하지 않는다.

실제 compiler 시간은 generic 125.9498ms, host 159.61181ms였다. compiler 시간만의 모델에서는
선택 빌드의 추가 비용은 11회, 두 빌드의 합계는 24회 warm 호출 뒤 상쇄된다.
이 계산에는 library load·프로세스 시작·탐색·파일 입출력 비용이 포함되지 않는다.
원시 measurement와 등록 입력은 무시되는 `.local/fit-native/`에 두며 Git에 복제하지 않는다.

근거: [GCC `__int128`](https://gcc.gnu.org/onlinedocs/gcc/_005f_005fint128.html),
[GCC x86 options](https://gcc.gnu.org/onlinedocs/gcc/x86-Options.html),
[GCC instrumentation](https://gcc.gnu.org/onlinedocs/gcc/Instrumentation-Options.html),
[Python 3.13 ctypes](https://docs.python.org/3.13/library/ctypes.html).
