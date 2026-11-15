# HSWM 후속 실측: 전송·충돌·문맥 비용·W 판정

2026-10-18 · SECONDARY_AI · [이전 연구](P2P_HSWM_RESEARCH.md)의 미측정 항목을 실제 실행했다. 기존 P2P 코드와 35원자 연구 그래프는 적용돼 있고, 이번 결과는 [별도 16원자 판본](../graph/p2p-hswm-measurement.json)에 연결한다. 기존 `NOT_RUN` 기록은 당시 상태로 보존한다. 공유 live HSWM 게시나 전체 클라우드 배포 완료를 뜻하지 않는다.

## 관측과 해석 — WHAT_IS

**전송보다 수신 파일시스템 비용이 크게 나타났다.** 기존 48원자·32원문·7질의 snapshot을 실제 libp2p 프로세스로 옮겼다. 각 환경에서 워밍업 1회를 제외하고 10회씩 측정했으며, 모든 수신의 native replay와 7개 질의 답이 일치했다. 같은 입력·바이너리·코드에서 임시 파일시스템을 NFS와 관리되는 64MiB tmpfs로 바꿨다.

| 단계 | NFS 중앙값 (최소–최대) | tmpfs 중앙값 (최소–최대) |
|---|---:|---:|
| 프로세스 시작·전송·수신 파일 게시 | 279.9ms (234.5–378.6) | 44.2ms (39.1–62.7) |
| ZIP 검사·파일 해제 | 9,308.1ms (4,485.5–10,625.0) | 8.3ms (7.4–9.6) |
| 새 프로세스의 native replay·검사 | 2,263.3ms (2,102.2–2,665.7) | 2,192.0ms (2,111.1–2,299.8) |
| provider 종료 뒤 기존 사본 재검증 | 1.46ms (1.29–2.04) | 1.27ms (1.19–1.46) |

archive는 188,833바이트다. 전송 시간에는 수신 파일의 fsync·게시도 포함되므로 회선 대역폭으로 환산하지 않는다. NFS 실험 뒤 tmpfs를 실행한 순차 비교라서 시간대·부하·cache 효과가 남는다. 모집단 신뢰구간이나 일반적인 속도 향상 배수로 주장하지 않는다. tmpfs는 검증용 임시 공간이며 원문과 최종 증거의 영속 저장을 대체하지 않는다.

**실제 두 기기 간 전송도 별도로 측정했다.** 등록된 dev-01 ↔ DGX 경로에서 방향별 1MiB를 워밍업 1회·측정 3회 전송했다. 총 payload 8MiB의 바이트·SHA-256·양 끝 boot ID를 확인했다. 작업 시간 중앙값은 dev→DGX **561.7ms**, DGX→dev **550.7ms**다. 이는 SSH 연결 준비·생성·전송·해시를 포함하는 작업 비용이다. 앞 표의 libp2p loopback 실험과 프로토콜·payload·측정 범위가 달라 직접 성능 순위를 매기지 않는다. 여러 기기의 libp2p와 WAN/NAT 측정은 아니다.

실행 중 기존 진단의 상태 응답이 2MiB 한도를 넘는 문제가 발견됐다. [진단 adapter](../scripts/network_transfer_probe.py)가 기존 owner의 read-only `read_status`를 사용하되, 전체 과거 job payload 대신 **모든 reservation flag와 필요한 호스트 관측만** 반환하도록 수정했다. 활성 예약 거부와 owner freshness·execution lock 검사는 유지한다. 큰 이력과 활성 예약이 함께 있는 회귀 사례로 확인했다.

**분기 탐지와 병합 수렴은 다른 결과였다.** 기존 HSWM native journal에 아래 입력을 실제 적용했다.

| 입력 | 결과 |
|---|---|
| 공통 부모에서 만든 A 분기 | 수용 |
| 같은 부모에서 내용이 다른 B 분기 | 수용; A와 상태 digest가 다름 |
| A 뒤에 B / B 뒤에 A | 각각 `PREDECESSOR_INVALID` |
| 이미 적용한 A 중복 입력 | `PREDECESSOR_INVALID` |
| A journal과 B envelope 혼합 | `ENVELOPE_INVALID` |

이는 국소 journal의 충돌·선행 관계 검증이다. 현재 OMC snapshot 경로에는 분기를 자동 병합하는 adapter가 없다. 서로 다른 replica가 A/B를 먼저 받으면 자동 수렴한다는 결론을 낼 수 없다. adversarial multiwriter CRDT 실험의 대체물이 아니다.

**장애와 허용 peer 변경도 실행했다.** provider가 없을 때 새 수신은 실패하고 부분 파일을 게시하지 않았다. 다시 provider를 시작한 뒤 전체 바이트 재전송은 성공했다. 허용 peer를 교체해 재시작하면 이전 peer의 새 요청은 거부되고 새 peer는 성공했다. 반면 이미 받은 사본은 `CACHE_VERIFIED`, `peer_authenticated_this_call=false`로 읽혔다. 이는 cache의 무결성 검사이며, live 권한 철회나 이미 받은 데이터의 사용 권한을 보장하지 않는다. 부분 바이트부터 이어받기는 구현돼 있지 않다.

**LLM의 문맥 비용은 줄었지만 정확도 개선은 관측되지 않았다.** 실제 DGX `qwen3.8-27b` 서비스에 고정 32개 과제를 각각 한 번 호출했다. 두 arm은 같은 35원자 native RDF에서 검증한 11,322바이트 content view를 사용했다. 전체 arm은 모든 기록을, 선택 arm은 요청한 정확한 UID의 기록만 모델에 전달했다.

| 실제 선택 arm | 정답 | 호출당 평균 provider 토큰 | 작업 시간 중앙값 |
|---|---:|---:|---:|
| 전체 native 문맥 | 14/14 | 2,523.9 | 3,737.9ms |
| UID로 선택한 native 문맥 | 18/18 | 153.7 | 2,628.1ms |

이 표본의 평균 토큰 차이는 **93.9% 감소**다. 두 arm 모두 adapter까지는 전체 원문을 읽으므로 원문 I/O 감소를 측정한 것은 아니다. 과제는 해당 UID의 type·status·authority·observedOutcome 네 값을 찾는 좁은 사실 조회다. 의미 검색, 자연어 연구 종합, 미지 과제 일반화 또는 HSWM 전체 효능을 입증하지 않는다. 모델과 tokenizer의 실제 가중치 판본은 독립 검증하지 않았다.

**W 학습·보류 평가도 실행했고, 정책 변경은 보류됐다.** 기존 HSWM_LIKENESS producer가 선택 확률 0.5/0.5를 실제 기록했다. 미리 고정한 train 16개와 holdout 16개를 사용했고, 같은 관계/관측 family를 양 split에 나누지 않았다. 전체 32회가 비용·원문 receipt·독립 정답 비교를 갖춰 export됐으며, 누락·실패를 제외하지 않았다. 같은 corpus에서 만든 과제들이므로 독립적인 실제 task-family 모집단에 대한 일반화는 제한된다.

train에서 선택 문맥이 후보가 됐으나 holdout 결과는 `MORE_EVIDENCE_OR_REJECT`다. 고정 Hoeffding/Bonferroni 구간의 효용 차이는 **[−0.9750, 1.9854]**, 성공률 차이는 **[−0.5037, 0.6503]**였다. 작은 무작위 arm 표본의 IPS 추정은 자연 범위를 벗어날 수 있어 clipping하지 않는다. 효용 하한 > 0.01 및 성공률 하한 ≥ −0.05 조건을 만족하지 않았다. 별도 프로세스 `w replay`가 제안을 보류했고 로컬 배치·live 정책 모두 변경하지 않았다. 이는 finite context×coalition W의 실제 pilot이며 HSWM 장기 transition disposition 학습은 아니다.

## 방법과 다음 적용 — HOW_TO

결과를 보기 전에 고정한 조건은 32개 과제·정답·family split, 동일 모델, temperature 0, 출력 최대 128 tokens, 호출당 최대 65초, 1회만 실행, 정답의 JSON 배열 직렬화, utility `success − 0.1 × tokens / 32768`, train/holdout arm 최소 4회, alpha 0.05, 최소 개선 0.01, 성공률 비열등 허용폭 0.05다. 자동 재시도나 holdout을 본 뒤 조건 변경은 없었다. source receipt는 adapter가 바이트를 받았다는 관측이며 모델의 이해를 인증하지 않는다.

원관측은 [measurement source](../records/2026-10-18/p2p-hswm-measurement/observation.json) 한 곳에 보존한다. [검증기](../scripts/p2p_hswm_measure_check.mjs)는 원래 그래프의 정답, 실제 답, 각 arm의 수·정답·토큰 평균, 그래프에 연결한 metric 값을 대조한 뒤 기존 HSWM native compiler를 호출한다. ignored 원시 cohort·W 입력·보고서의 위치와 SHA-256도 원관측에 남긴다. 재생성 가능한 export/RDF는 `.local`에만 둔다.

2026-10-27 연결 정리: 원관측의 `sourceModel.sha256`에 정확히 일치하는 당시 그래프를
[고정 입력](../records/2026-10-18/p2p-hswm-measurement/source-model.json)으로 보존했다.
측정 그래프의 SOURCE가 `files[].originalPath`로 이 고정본을 명시하고 검증기가 실제로
읽는다. 중복 연결·해시/크기 변경·소유 경로 이탈은 거절한다. 원관측의 바이트·정답·측정값은
바꾸지 않았다. 현행 Rust 전송기와 모델 호출 adapter·전송 진단·검증기의 소스 핀은 현재 파일로
갱신하고 `previousPin`과 `bindingScope`로 이전 연결과 구분했다. 현재 파일의 검사 통과가
과거 실행 바이너리나 당시 모델 호출을 재현했다는 뜻은 아니다. 현행 SSH 진단은
서명·JSON hex 방식의 V2이며, 과거 V1 전송 측정값을 V2 성능으로 바꾸지 않는다.

측정에서 정한 다음 행동은 다음과 같다.

- 작은 검증용 snapshot은 관리되는 메모리 scratch에서 해제·검증하는 경로를 사용한다. 이번 benchmark 명령에 적용했으며 운영 수신기의 기본 영속 저장 설정은 변경하지 않았다.
- 충돌 발생 시 선택한 판본을 유지하고, 다중 작성자 병합은 별도 owner 정책과 함께 구현한다.
- cache 사용 권한 철회가 필요하면 사용 직전 owner 권한 판정이 있어야 한다. transport hash를 실행 허가로 쓰지 않는다.
- 문맥 선택 후보는 비용 감소의 근거가 있지만, 정책 채택은 기존 baseline을 유지한다. 다음 효능 실험은 독립 corpus·task-family의 새 holdout으로 사전 설계한다.
- WAN/NAT는 다른 인터넷망의 시험 노드와 해당 전송 기능이 필요하다. 현재 결과의 미측정 상태를 지우지 않는다.

재현은 새 경로를 사용한다. 모델 pilot 재실행은 새로운 cohort이며 기존 holdout과 합치지 않는다.

```sh
proxmox-scratch run omc-hswm-prepare --timeout 180 --max-bytes 67108864 -- \
  node scripts/p2p_hswm_evaluate.mjs prepare .local/p2p-hswm-measure/new-pilot
proxmox-scratch run omc-hswm-pilot --timeout 900 --max-bytes 134217728 -- \
  ../HSWM_LIKENESS/hswm-likeness w produce \
  .local/p2p-hswm-measure/new-pilot/plan.json .local/p2p-hswm-measure/new-pilot/run
../HSWM_LIKENESS/hswm-likeness w export \
  .local/p2p-hswm-measure/new-pilot/run/template.json \
  .local/p2p-hswm-measure/new-pilot/run/raw.json \
  --out .local/p2p-hswm-measure/new-pilot/run/learning-input.json
../HSWM_LIKENESS/hswm-likeness w run \
  .local/p2p-hswm-measure/new-pilot/run/learning-input.json \
  --out .local/p2p-hswm-measure/new-pilot/run/w-report.json

proxmox-scratch run omc-p2p-memory --timeout 300 --max-bytes 134217728 \
  --memory-bytes 67108864 -- sh -c \
  'test -n "$STORAGE_MEMORY_TMPDIR" && exec env TMPDIR="$STORAGE_MEMORY_TMPDIR" python3 scripts/p2p_hswm_benchmark.py --out .local/p2p-hswm-measure/new-benchmark.json'

node scripts/p2p_hswm_measure_check.mjs
python3 -m unittest tests.test_network_transfer_probe tests.test_p2p_hswm_llm_worker
node --test tests/test_p2p_hswm_measurement.mjs
```

측정값 대조·반례와 네트워크/모델 adapter 회귀 테스트 **14개**가 통과했다. 후속 **16원자·3질의**는 native admission, journal replay, **152,321바이트 RDF**, SHACL과 정확한 질의 답 검사를 통과했다. `writeBack: FORBIDDEN`, shared live 게시 없음은 유지한다.

소유 연구 정리는 **COMPLETE**다(2026-10-18 15:25:35 UTC). 전역 동시 작업 제한으로 보류됐던 [동일 등록 요청](../../THE_GREAT_FLOW/data/research-organization/omc-p2p-hswm-measure-20261018/request.json)을 재실행해 원문 기록·owner 그래프 갱신·검사를 완료했다. WHAT_IS commit은 `7ac0460a8e4b90e0809badbf1007153a3b01ce94`, HOW_TO는 `dc14da145db5204e2eb33a239870c0a9de4e6f6b`다. 관리 실행 `efe6fc7623ca4967a3c7b2e945ea526e`는 exit 0으로 종료했다. 등록 완료가 W 채택 보류나 위 실험의 한계를 바꾸지는 않는다.

```sh
proxmox-scratch run omc-p2p-hswm-measure-organize --timeout 300 --max-bytes 67108864 -- \
  python3 scripts/research_workflow.py apply \
  --request data/research-organization/omc-p2p-hswm-measure-20261018/request.json
```

구현 후속: [로컬 snapshot 사용 검사](P2P_HSWM_RECEIVER.md)를 추가했다. 선택 판본·만료·철회를 매 read에 확인하며 cache도 같은 경로를 사용한다. 위 관측 파일은 당시 측정 원문으로 유지한다. 이 후속은 원격 owner 사용 권한이나 HSWM 정본 활성화를 연결한 결과가 아니다.
