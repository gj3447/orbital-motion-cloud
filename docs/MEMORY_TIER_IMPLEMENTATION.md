# OMC 메모리 계층 자동 활용 구현 진행

부모 결과 ID: `omc-memory-tier-automation-20261107`. 구현 담당자와 다음 실행이 이 문서를 읽고 완료 조건·남은 의존성·시도를 이어간다. 설계·진행 판단은 SECONDARY_AI이며 실제 관측과 구분한다.

## 현재 실행 — 24시간 수용 관측 단계

2026-11-07 20:16 UTC · **기능 경로의 실물 검증은 끝났고 전체 목표는 active다. 24시간 연속 수용은 아직 완료하지 않았다.** 구현 source/정적 owner 등록을 유지하며 `.local/ops/controller.json`의 `memory_supervision`과 실제 owner `health --since`를 이어 확인한다.

- 현행 배포 ELF는 **`dd36f42b165e92cff0d5d44585c4c3dbf3140a9e3ea0b20918afd17d1a16bd4f`**, static entry는 **`95ba85da27252e3d918fe9d34a894876a499b4cfe09f4e4643a97a79f2ca4df1`**다. 실제 논문 소비의 결과 schema는 `omc-kv-document-result/2`이며 원문 구간 ID에서 인용을 결정적으로 추출하고 AI 요약은 SECONDARY_AI / semantic truth NOT_EVALUATED로 유지한다.
- 비교 workflow **`52a08d2249e84a6bbc2d4ba52275af1b`**는 baseline/disk 모두 SUCCEEDED·예약 반납·자동 RETIRED다. baseline job `job-1b5f6e0b2f9046deb6180f8f0be2a9dd` / run `run-3da6701afa9f42a5aa6c072ec752a652`, disk job `job-d27fd89a27f44adabe230ca60eaf51a8` / run `run-c808cd56d88741c683ecb42e33d6c50d`. 원문 연결 8/8, prompt/response SHA 비교도 각각 8/8 일치했다. 반복 TTFT 중앙값은 **278.679722→85.974117ms**, 외부 cache hit 증가 6,080 tokens, disk reads/writes 25/27, allocated 1,019,219,968 bytes였다. KV working set 추정 1,037,795,328 bytes > GPU pool 536,870,912 bytes다. 모델 cgroup peak 6,030,245,888 bytes / max 14GiB / swap 0 / OOM 0이며 host UMA와의 관측 scope는 구분한다. 공유 GPU의 이번 표본이지 일반 인과 성능 보장은 아니다.
- 위 결과로 피드백 revision 5가 disk를 선택했다. **후속 workflow `1b1c135d14e7437895760bf2b40c79b4`**는 이 선택을 실제 소비해 **disk job 하나만** 실행했다. job `job-fa3ef94fad1944fbb7ed0cded3884439` / run `run-ceadc30894614d2ea9930beb55fbdb6e`, 8개 원문 결속 검증, TTFT 중앙값 86.063954ms, SUCCEEDED·예약 반납·RETIRED다. 현재 KV feedback revision 6, KEEP_MEASURED_DISK다.
- 비교/후속의 자동 retirement native IDs는 **`24b28e63bb874d3cac73f94d42e5cf25` / `bcd668e885e1445b89782a88783082e5`**다. 해당 operation의 container/unit/약 1GB private KV/active registry를 제거하고 원본 weights·결과·공통 정책은 유지했다. 이전 실패 세 건도 FAILED·RETIRED로 보존했으며 성공으로 재표기하지 않았다.
- 일반 자료의 작은 RAM 선택, 326MB Netdata NAS 소비, 128MiB 안의 실제 SIGKILL 후 160MiB 검증 재사용·전체 소비·반납, ENOSPC의 무재시도 실패 처리, 실제 ops child의 recovery wrapper 소비가 확인됐다. 자세한 IDs와 결과는 아래 이력에 남겼다. source/inventory SHA를 바꾸지 않았고 worker RAM·swap·native 원장을 확대하지 않았다.
- active KV 모델 중 controller restart에서도 같은 job/run/reservation/spec SHA·model PID가 유지됐다. 기존 `vllm`과 `vllm-receiver`는 모두 running이며 StartedAt은 각각 2026-10-21 05:42:12Z / 05:44:13Z다. receiver의 기존 PID/StartedAt도 최초 비교 전과 같다. endpoint 8개는 HEALTHY다. root 정책·service UID·user 세션 경계는 유지했다.
- 관측 검사에서 IMPLEMENTATION_DRIFT 기간을 activation 후 24시간에 더할 수 있던 틈을 고쳤다. **실제 활성화 후 현재 창: 2026-11-07 20:07:32.057291 UTC → 가장 이른 수용 2026-11-08 20:07:32.057291 UTC.** candidate digest **`4113b88ad146dfc60268fecbfb868e01e44a6daa0820eb306af9a54553355c5d`**. 현재 OBSERVING / owner PENDING, 이유 WINDOW_SHORT다. 변경·gap이 생기면 이 창은 다시 시작하므로 날짜만 보고 완료하지 않는다. 미로드 24시간을 상속하지 않는 반례를 포함한 관측 검사 6개, 전체 OMC ops 96개가 통과했다.
- **21:08 UTC 첫 bounded 회차 자동 갱신을 실조회했다.** timer LastTrigger가 21:08:01 UTC로 바뀌며 controller PID 2275007 → 2285741, invocation `1f75181ec7d54c0e928beb2009da4079` → `cd6b5eb877d94aa6af406306c4ecda48`로 전환됐다. process start delta는 3,630.640432초다. 같은 candidate digest/start epoch를 유지했고 sample 121, 최대 supervisor gap 42.043424초, 세 OS-visible/CT307 OOM delta 0, endpoint 이상 0이었다. RAM 128MiB/swap 0/CPU 25%/RuntimeMax 1h도 유지했다. 관측 도구는 재시작을 호출하지 않았다. 원문 증거는 `.local/ops/memory-supervision-round-proof.json`이다. 24시간 수용은 여전히 미완료다.
- owner 최종 관리 실행 **`56ba5eebfdf443dfbbf0472ba54b9696`**에서 render/check는 PASS였지만 후속 unit fixtures가 NFS TMPDIR에서 local-ledger/UID guard에 거절돼 전체 exit 1이었다. 앱이나 guard를 완화하지 않고 **`a9ab383988d742ccb41f362455dc9231` / `omc-memory-citation-local-tests`**에서 16MiB native POSIX memory scratch로 재실행했고, 17 tests 및 native exit 0을 20:16:38 UTC에 확인했다. 실패 실행은 보존한다. 기존 17개 owner KV/document unit tests와 native 36 tests의 정상 POSIX 실행은 이미 통과했다.
- **남은 일:** 같은 후보의 >=24시간 연속성·owner counter/gap/boot 수용 및 bounded controller 회차 갱신 확인, 현재 native leases/서비스 한도/기존 사용자 서비스 보존을 최종 재조회. 관측 완료 전 `update_goal complete`를 호출하지 않는다. 일반 프로세스 live migration·원격 RAM의 투명 통합·물리 호스트 전체 reboot·공유 NAS 전체 단절 시험을 완료했다고 확대하지 않는다.

## 상세 실행 이력

### 다음 실행에서 먼저 확인

19:47 UTC `dd36f42b165e92cff0d5d44585c4c3dbf3140a9e3ea0b20918afd17d1a16bd4f` 배포가 관리 실행 **`405b49df86f14cc48ae2a1b625b8ecbb` / exit 0**으로 끝났다. 새 key **`paper-review-source-citations-20261107`**를 submit하고 controller를 restart했다. 현재 request ID는 **`52a08d2249e84a6bbc2d4ba52275af1b`**다. `.local/ops/kv-work/state.json`에서 이 ID와 key로 읽어 이어간다. 세 이전 요청과 source/response 계약을 혼동하지 않는다.


**19:44 UTC 후속:** `0091e6bc1dfd45e18cc69a0f8f199918`의 baseline `job-05154850441a4191b5930c30f1fb9fc4` / `run-d0a4832fa8d84ed69cf33fe73503f078`도 FAILED·예약 반납이었다. LMCache 문서의 question 1에서 모델이 생성한 85자 인용이 어느 입력 원문에도 없었다. response SHA `6cd83ac0e674e2c5e2b66d006e2cef17a1dba7a974ed215d3350d313c8c44e7d`이며 source binding 실패를 정상 결과로 승격하지 않았다. 자동 retirement native `e6b0d181b2b94c418edb691f2fd4650f`는 19:35:31 UTC exit 0 / RETIRED다.

현재 후보는 **원문 구간 ID로 인용을 결속하는 result schema `omc-kv-document-result/2`**다. 입력 네 문서의 원래 UID/URI/SHA와 약 5.5KB 범위는 유지한다. 각 원문을 47개의 유니코드 offset 기반 구간으로 표시하고 모델은 자유 요약과 `quote_id`를 반환한다. 인용문은 코드가 선택된 원문 구간에서 그대로 추출한다. 잘못된 ID·원문 밖의 자유 인용·잘못된 source mapping은 거절하며 의미적 적합성은 여전히 NOT_EVALUATED다. 원문/AI 해석/결정적 추출을 구분한다. 이전 문자열 생성 방식의 실패와 결과 schema를 소급 변경하지 않는다.

이 후보의 Python owner KV/문서 17개 및 OMC KV workflow 13개 검사가 통과했고, native 관리 실행 **`f3d89cd546724b3d828989a82aefe25d`**도 36 tests/ARM/exit 0이다. candidate ELF **`dd36f42b165e92cff0d5d44585c4c3dbf3140a9e3ea0b20918afd17d1a16bd4f`**, entry는 95ba…로 같다. `omc-kv-source-citation-upgrade` 관리 실행으로 배포 중이며 실제 handle/receipt 확인 후 새 고유 workflow를 제출한다. 이전 세 workflow는 모두 FAILED·자동 RETIRED다.


**19:29 UTC 현재 진행할 KV workflow는 `0091e6bc1dfd45e18cc69a0f8f199918`**, key `paper-review-verbatim-span-20261107`다. 배포 SHA는 **85040ce9468669b0dd0552b3ae3435d33be75a77d230bd59aeaeea00d4a519f3**, family `777fef8420d4d3779a08b1a756a5340fca69528d7185d13c37a3f9191883e5f6`, baseline/disk 선택 revision 3이다. controller를 새 판으로 restart했으며 이 요청의 actual state/job IDs를 읽어 이어간다. `66a5…`와 `ac7…`는 FAILED 및 자동 retirement **RETIRED**로 확정됐다. 두 실패 요청을 재사용하지 않는다.


19:26 UTC 후속: archive workflow `f09b9bec5c7144df8a610c5658f1a4f8` / native `8dcba8b8a3cc4909b1310399aa9db2a2`는 **SUCCEEDED**다. 실제 ops child가 새 recovery wrapper를 호출했고 1 attempt, elapsed 26.653840초였다. 두 번째 KV workflow `66a5e8f91046438380d28e7649ebfdc1`의 baseline `job-9331f191bd60462187809510c14a617e` / `run-ecb63760227f4bce93640dabce2d6287`는 **FAILED·예약 반납**됐다. 생성한 LMCache 인용 245자는 원문과 정확히 일치했지만 표시 길이 160자 제한을 넘었다. 전체 응답 397 bytes/summary 127자임을 원문과 대조했다. 원문 일치 검증을 제거하지 않고, 전체 제안 인용을 검증한 뒤 표시만 최대 160자로 줄이며 원 응답·원 길이·shortened 표시를 보존하도록 고쳤다. 기존 2KiB 응답 및 160 생성 token 한도는 유지한다. 위조된 뒷부분을 표시 축약으로 숨길 수 없다는 반례도 추가했다.

새 build `342691087e414163b8498fb368c30c2d`는 **native 36 tests/ARM/exit 0**이다. candidate ELF는 `85040ce9468669b0dd0552b3ae3435d33be75a77d230bd59aeaeea00d4a519f3`이며 배포 관리 실행 `c925392fdde84327a08c3c542d37e1b3`도 19:28:53 UTC exit 0으로 완료됐다. 아래 5404…는 직전 배포다. 새 작업을 제출하기 전 actual native-endpoints의 SHA와 upgrade receipt를 확인한다.

active baseline 동안 controller restart의 실물 증거는 `66a5…/controller-restart-proof.json`이다. job/run/reservation/spec SHA와 model PID **2414789**, StartedAt이 불변이었고 예약도 유지됐다. 자동 retirement는 `ac7…`에서 native `b6dec82a47eb41cdb8646d8d973b5602`, `66a5…`에서 native `0d846eda1d5d4eacb40bcfe86b276fca`가 exit 0이었다. 후자는 19:24:14 UTC native 종료/반납·supervisor MainPID 0을 확인했다. Workflow의 마지막 PREPARING 표시는 controller의 다음 reconcile에서 확정하며, native 작업을 재시작하지 않는다.


- **직전 KV workflow `66a5e8f91046438380d28e7649ebfdc1`**, key `paper-review-quote-bound-20261107`: 새 source/release family의 baseline/disk 비교 요청이다. `.local/ops/kv-work/state.json`과 `.local/ops/kv-tier/<op>/provision.json`, 실제 owner `show <job_id>`를 이어 읽는다. controller가 한 번만 준비·제출하며 임의로 다른 operation/job을 재제출하지 않는다.
- **완료한 archive workflow `f09b9bec5c7144df8a610c5658f1a4f8`**, key `artifact-auto-recovery-wrapper-20261107`: 새 consumer wrapper를 기존 ops request가 실제 호출하는 정상 경로다. Netdata, 128MiB RAM, 4MiB cache/block, policy revision 4, 같은 native allocation 안의 consumer 최대 두 번이다.
- 두 요청은 19:15 UTC QUEUED로 등록했고 기존 `omc-ops-controller.service`만 restart했다. 진행 중인 요청의 source pin에는 `ops.py`, `ops_memory_work.py`, tier/consumer와 KV 준비·retirement 코드가 들어 있다. **실행 중 pinned 파일을 바꾸지 않는다.** 새 native build handle은 남지 않았다. native 상태는 fresh `proxmox-scratch jobs`와 해당 supervisor/receipt로 확인한다.

### 이번에 실제로 확인한 결과

- 작은 RAM 요청 `2dae8cf038504cb5afd4f7ef9996891b` / native `a6bde275382742008b531875e4b5816c`는 18:57 UTC exit 0·SUCCEEDED다. node-exporter 12,168,577 bytes를 RAM cache 12MiB로 소비했고 disk read 0, kernel memory.max 128MiB / peak 44,027,904 bytes / swap 0 / OOM 0이었다. inventory hash `2ca5246f861361d27f9f5bccd91a65f5851dc2cecacf3a3bce71eb7cf03d38b8`이며 native 반납까지 확인했다.
- 앞선 큰 Netdata 자동 요청 `e1b4392230c24b39aacf92de7a71cf07` / `ad9fed582c0748469acac8192632e68c`, 후속 `44c050c42a7d44d9b4d8b182c8731291` / `1e163fc33b48412eacf584bdd310acf4`는 NAS_BLOCKS로 SUCCEEDED였다. source 326,669,610 bytes, inventory 2,976 members/2,963 files, expanded 962,383,486 bytes, inventory SHA `e1d721ddd22bcc88c4a66d2b425749ada07aa75a3d10eb671f47feb6390e296b`가 같다. 다음 요청이 실제로 4MiB block 정책을 소비했고 이번 표본의 elapsed 52.117→22.585초를 기록했다. 공유 FS의 관측 비교이며 일반 인과 성능 증명은 아니다.
- **실제 consumer crash 복구 native `de4aa94c1f17415490710e1534685eb4`는 19:03 UTC exit 0**이다. `memory_consumer.py`가 첫 child SIGKILL(-9) 뒤 같은 예약 안에서 두 번째 child를 실행했다. 167,772,160 bytes를 검증해 재사용하고 원본 326,669,610 bytes 전체 소비·동일 inventory·payload 반환을 확인했다. kernel RAM max/peak 128MiB, swap 0, OOM/oom_kill 0, max charge 2,963회다. `/dev/full`의 실제 ENOSPC는 단 한 번 시도하고 실패했다. 이는 격리된 kernel fault injection이며 공유 NAS를 가득 채우거나 단절한 시험이 아니다. 관리 실행의 `artifacts/fault-acceptance.json`에 결과와 source pins가 있다.
- `memory_consumer.py`는 최대 두 child만 허용한다. 같은 live native lease/cgroup/한도/OOM 신원을 재확인하고 SIGKILL/SIGSEGV 또는 지정된 transient I/O만 한 번 재시도한다. SIGTERM, disk-full, 원문 무결성 오류, 알 수 없는 종료, OOM은 재시도하지 않는다. 부모 시간까지 elapsed에 포함하고 native worker RAM/시간/공간을 늘리지 않는다. 첫 자동 요청의 public jobs 필드 오인 실패 `a7308717e49b4e118af593baccf3a164`는 그대로 FAILED로 보존했다.

### KV 정적 등록·자동 소비의 현행 판

- 실제 broker는 **METAHUMOTONIC_DASHBOARD**다. owner render/check `573bd09e27d342b8a7e5a9e228ecf4b4`가 18:58 UTC exit 0, 121 repos / 11,024 nodes / 22,640 edges PASS였다. 다른 checkout의 빈 원장을 쓰지 않는다.
- 최초 새 native build `af4c47000d5d407ea9822ee00cb98bd1`은 35 tests/ARM build/exit 0이었다. `27dea8013c54486f80e56fcab031f8ca`에서 root policy schema 3와 DW 정적 registry를 전환했다. 이후 operation 등록은 `/etc/omc/resource/kv-services/<op>.json` 및 owner `.cache/resource-broker/kv-services/<op>.json`만 게시하며 공통 policy/native-endpoints bytes를 바꾸지 않는다. 기존 opaque global profile 교체 방식은 자동 반복하지 않는다.
- **현행 배포 controller ELF `54040893024082c91a03ae53cfea0d2ba076162e23d05f0e81f9761fbb9f58ed`**, static entry `95ba85da27252e3d918fe9d34a894876a499b4cfe09f4e4643a97a79f2ca4df1`이다. 후속 build `dde82b18d9e74b44a092d2e3736f9e55`의 35 tests/ARM/exit 0, upgrade `2d3342a83c104e8d86ab1a3fe9a87874`의 19:14 UTC exit 0을 확인했다. DW static policy SHA `d5392db677cdbfee8adad0197e2fadb946181d02a444af38894de1fdc26d81c9`는 반복 준비에서 유지한다.
- 실제 소비자는 `omc-kv-document-review/v1`: TMO·LMCache·Mooncake·FlexGen의 기존 PDF SHA를 검사한 약 5.5KB 발췌문 네 개에 기여/실행 조건 질문을 두 개씩 한다. padding 없이 실제 원문 prefix를 재사용한다. 원문 UID/URI/SHA, prompt/response hash, 인용 일치를 검증한다. 요약은 SECONDARY_AI / semantic truth NOT_EVALUATED다. 원 PDF·추출 recipe·소스·키는 DW에 남고 승인 문서 데이터와 signed ELF만 MH에 간다.
- 첫 실제 workflow **`ac7afd6e9f004f26931228a7a2408891`**는 native preparation `942f9648ace045fc845173e98c91aa8c`로 두 stopped container/registry를 자동 게시하고 owner opt-in job `job-af2b7b2638c24054acd2aa5022935fe9` / run `run-f13dc23ab95e4a3c86bdec35d65b9206`을 자동 실행했다. baseline worker가 `Supporting quote missing from original excerpt`로 실패했고, 두 service 종료와 reservation_active=false를 확인했다. 첫 기록은 길이/원문 불일치 세부 응답을 구분하지 못했다. 기준을 완화하지 않고 quote 길이 지시와 실패 응답 context를 보완해 위 5404… 판을 만들었다.
- 실패 operation은 관리 실행 `42fa4d4737304714951899aaa1ecd08e`에서 **RETIRED, exit 0**이었다. native lease·owner job·model/proxy 종료를 확인한 뒤 자기 container/unit/private cache/active registry만 제거했다. 원본 weights, 결과와 공통 정책을 유지했다. `deploy/retire_kv_operation.py`는 현재 idempotent replay 때도 실제 부재를 다시 조회하며, 사용된 worker의 로그도 보존한다. 이전 날짜별 실험 cache는 이 새 operation cleanup과 구분해 남아 있다.
- `ops_kv_work.py`가 기존 ops loop에 연결돼 있다. 준비는 기존 proxmox-scratch, 모델은 기존 owner opt-in dispatcher와 원장을 쓴다. 같은 source/release의 첫 baseline/disk 비교 후 >=5% 이득과 인용 검증 수를 대조해 다음 요청을 선택한다. cooldown 뒤 두 번의 회귀나 실패는 baseline으로 되돌린다. ACK 유실은 같은 supervisor/owner key로 조회한다. 같은 작업의 model/proxy 반납까지 증명해야 완료되며, 이어 별도의 fenced native retirement를 자동 요청한다. 이 선택/cleanup의 실물 다음 요청 소비는 아직 확인해야 한다.
- 검사: OMC ops 95개, memory 29개, retirement 4개, owner KV/문서 16개와 기존 remote/broker 검사를 통과했다. 새 native 판의 35개 검사도 실제 관리 실행에서 통과했다. 단위 검사만으로 실제 논문 소비 성공을 주장하지 않는다.

### 남은 수용과 유지할 경계

현재 두 workflow의 실제 결과, 같은 family의 다음 요청이 선택 정책을 소비하는지, active KV 작업 중 controller restart에서 job/run/container가 유지되는지, 성공한 cache의 자동 retirement·반납을 확인한다. 기존 격리 native lifecycle의 실패·ACK 유실·취소 시험 및 실물 오류 이력은 유지한다. 물리 호스트 전체 reboot 또는 공유 NAS 장애를 시험했다고 확대하지 않는다.

`memory_supervision`은 코드·정적 owner 등록·KV 설정과 supervisor gap에 결속된다. source/배포 변경이나 90초 초과 gap이면 새 창으로 구분하며, 기존 owner의 72시간 이력은 이 후보의 24시간을 대신하지 않는다. 현재 창은 `.local/ops/controller.json`을 읽는다. scope는 dev-01/PVE/DGX의 OS-visible counters와 CT307이다.

호스트 cache의 마지막 plan은 새 kernel 요청 없이 STOPPED_GUARD / `Swap increased, Refault guard`였다. 누적 4회·1GiB는 보존했고 swap/PSI-only review로 이 복합 guard를 해제하지 않았다. 별도의 OMC reclaim STOPPED_NO_PROGRESS / actions 1 / 16MiB도 유지한다. 보호 경계와 원래 사용자 세션을 낮추거나 재시작하지 않는다.

## LLM KV 실물 비교 — 완료한 3단계

**2026-11-07 15:51 UTC, 3단계 실물 비교 완료. 다음은 4단계 자동 소비·피드백·재기동/지속성이다. 전체 목표는 아직 active다.**

- 현재 등록 operation: `ec78411b3071433db719e7fcca8696de`. controller ELF `81adbd270a6ca5d0cf476be1ac55fb7a419e3203a2858f1132ce89cffb8c77b5`, static entry `95ba85da27252e3d918fe9d34a894876a499b4cfe09f4e4643a97a79f2ca4df1`. 모델·입력·entry·엔진 설정과 두 모드의 request/response hash를 대조했다.
- baseline `job-c1588f11a5bb4e66850f935910461872` / `run-2d62144686734f2d85b2d3def5b8d5f4`, disk `job-2078b9fa99054f8facad4bfe5d605cc3` / `run-e5a7f97616744d0289ff71b683907d4b`가 모두 **SUCCEEDED, reservation_active=false**다. managed 실행 `eefe39a274f442d182a24ff998b043f3`, `a8bc0a4490194c0ab4f9f035685f8c0b`도 각각 exit 0이다.
- 결과 원문: `.local/ops/kv-tier-20261107/ec78411b3071433db719e7fcca8696de/{baseline,disk}-job.json`. SHA-256은 baseline `dcb3a5a8bdafac4a3dbc21d7e9b06943dd471b41bcdc8a87817cecd54514f42e`, disk `e8e4fffac5db1798f4cb8f149e259a6968b3e0f2b09c5a02f0ce399336a5a51b`다. 실제 owner의 `resource_kv.validate_result`로 재검증했다.

| 이번 고정 표본 | baseline | disk KV |
|---|---:|---:|
| 정답 일치 | 8/8 | 8/8 |
| 첫 순회 TTFT 중앙값 | 272.67 ms | 295.24 ms |
| 반복 순회 TTFT 중앙값 | 271.60 ms | 78.22 ms |
| 외부 prefix hit counter 증가 | 0 tokens | 6,144 tokens |
| backend write / read | 0 / 0 | 24 / 24 |
| disk allocated | 4,096 bytes | 905,973,760 bytes |
| 모델 cgroup peak | 6,111,285,248 bytes | 6,293,688,320 bytes |
| query cgroup peak | 11,673,600 bytes | 10,780,672 bytes |

KV working set 추정 934,281,216 bytes는 GPU pool 536,870,912 bytes보다 크다. cache token layout은 고정 Qwen3-4B BF16의 36 layers × 8 KV heads × 128 head dim × key/value × 2 bytes다. 반복 순회 TTFT 비율은 3.47배지만 공유 GPU에서의 한 표본 비교이며 일반 성능 향상으로 확대하지 않는다. 디스크 backend read는 OS page cache를 포함할 수 있다. 모델 cgroup peak와 호스트 UMA 관측은 다른 범위이며 합산하지 않는다.

model 14GiB/query 256MiB/host relay 64MiB를 16GiB owner hold 안에 포함하고 host 여유 8GiB를 보존했다. 양 모델 cgroup의 oom/oom_kill=0, swap.max=0을 확인했다. model·query·proxy 종료 후에만 반납했고 최종 model/proxy units는 모두 inactive/Result=success/MainPID=0이다. 기존 `vllm`·`vllm-receiver` 두 컨테이너와 health를 유지했고 receiver PID/StartedAt도 이전과 같다. 이 부모의 살아 있는 managed lease/waiter는 없다.

**운영 경계와 다음 행동**

- 실제 broker owner는 `METAHUMOTONIC_DASHBOARD`다. 검증된 원장 결과를 `THE_GREAT_FLOW`의 다른 checkout 원장과 바꾸지 않는다.
- model/relay는 uid 994/gid 981이다. AppArmor `unprivileged_userns`의 Docker UDS disconnected-path 거절은 host namespace에서 만든 고정 Unix relay로 해결했다. 전역 AppArmor나 query filesystem sandbox는 유지한다. relay 종료도 예약 반납 조건이다.
- 이 profile은 단일 사용 실험 등록이다. 완료된 container/claim을 새 run으로 재시작하지 않는다. `automatic_dispatch`에는 KV를 아직 추가하지 않았다. 새 실제 소비자, 준비/예약 lifecycle, 실패·재기동·cache retention/cleanup, 다음 정책 소비와 >=24h 관측을 4단계에서 연결해야 한다.
- 이전 operation `da41b4b00e80433185171cee9b013ea2`의 disk는 native 성공이었지만 LMCache 별도 registry counter가 vLLM `/metrics`에 없어서 당시 DW validator가 FAILED로 남겼다. 이 실패 이력은 보존했다. 현재는 실제 vLLM external-prefix counter를 읽으며 부재를 0이나 GPU 로컬 hit로 대체하지 않는다.
- 완료한 두 operation의 disk cache는 후속 persistence/cleanup 확인을 위해 private namespace에 보존했다. 원본 model weights는 read-only다. 자동 배치·지속 사용·전체 HSWM 학습 완료를 아직 주장하지 않는다.

## 사용자 지시 — USER_PRIMARY

> 해당 순서대로 작업하면서 완료될때까지 작업 루프엔지니어링 기반으로 계속 쭉 이어서 진행해줘 ㄱㄱ

출처: 2026-11-07 이 대화. 선행 설계는 인역강의 `data/research-organization/omc-memory-tiers-20261107/HOW_TO.md`다.

## 루프와 완료 조건

HOW_TO_LOOP_ENGINEERING `docs/LOOP_DESIGN.md`와 `howto/hswm-development/README.md#outcome-loop`의 기존 개인 보관본을 읽었다. 목표→행동 선택→실행→관측→평가→상태 갱신으로 진행한다. 같은 부모의 시도·실패를 유지하고 연속 두 번 무진전이면 다음 방법과 투입을 재검토한다. 새 framework나 에이전트 추가를 의무화하지 않는다.

각 구현 회차는 기본 2시간 이내의 기존 managed runner와 현재 자원 정책을 따른다. 새 관측/실패가 없는 이미 통과한 검사를 반복하지 않는다. 기존 사용자 세션·다른 writer·원본, DW/METAHUMO 권한, native admission과 보호량을 보존한다.

| 단계 | 사용자가 확인할 결과 | 현재 판정 |
|---|---|---|
| 1 운영 복구 | 수집·계수·정해진 감독 경로가 정상 동작하고 같은 attempt의 최종 결과·반납을 조회 | NAS 계수·연구 등록/반납 완료; 지속 감독은 4단계에서 확인 |
| 2 일반 데이터 | RAM 예산보다 큰 입력을 NAS 저장·재적재로 정확히 처리; 중단 후 재개와 공간 반환 | 등록 artifact의 실제 정상·중단 재개·반납 완료; 자동 배치 연결은 4단계 |
| 3 LLM KV | 실제 격리 worker에서 외부 KV 저장·재사용; 같은 입력·모델 baseline과 정확성·메모리·지연 비교 | 동일 모델/입력 baseline·disk 실물 비교, 외부 hit·정답·종료·반납 완료 |
| 4 배치·피드백·지속성 | 검증된 두 경로를 기존 owner 배치에 연결; 다음 실행의 정책 소비·장애/재기동 복구·지속 관측 | 일반 자료 자동 소비·피드백·감독 연결 검증; KV 운영 소비자·장애/24h 수용 미완료 |

등록된 자원과 지원 workload가 완료 범위다. 미지원 workload를 숨기거나 모든 프로세스의 RAM을 투명하게 합산했다고 보고하지 않는다. 시간 기반 지속 시험의 완료 전에는 현재 가동과 지속 검증을 분리한다.

## 시도와 다음 행동

- 선행 조사: 원문 14개·자료 ZIP 무결성 확인. 연구 등록 관리 실행은 THE_GREAT_FLOW 프로젝트의 NFS client `du` 90초 시간 초과 두 번으로 실행 전 실패했다. 이 실패는 이번 부모의 초기 의존성으로 보존한다.
- 10:10 UTC 관측: OMC 수집은 기존 다른 복구 회차 `25e33538196d43afb04372cf88e48b06`에서 실제 실행 중이고 memory feedback은 FRESH/ADMISSION_MEMORY_HEALTHY다. 재시작·중복 제출하지 않는다. 최종 완료와 timer 복귀는 아직 확인하지 않았다.
- 계수 복구 후보: 기존 native NFS counter의 allowlist에 THE_GREAT_FLOW의 정확한 project key 하나를 추가했다. 코드·한도·예약·기존 두 project는 유지하고 wrapper는 아직 전환하지 않았다. 현재 native 전체 count→후보 관리 실행→원래 wrapper digest 비교 후 전환 순서로 검증한다.
- 다음: 연구 등록을 같은 request로 완료한 뒤 일반 데이터 소비 adapter를 실제 작업과 연결한다. DGX 현재 관측은 GB10 UMA·가용 약 34GiB이며 기존 두 모델은 정상이다. 이 관측은 새 worker 예약이 아니다.
- 계수 후보의 native 전체 조회도 90초 제한으로 실패했다. 기존 wrapper는 전환하지 않았으며 두 project의 등록도 유지한다. 전송 위치 변경만으로 병목이 해소되지 않아 같은 측정을 반복하지 않고, 다른 수집 작업 종료·I/O 경합 변화 뒤 다시 판단한다. 원래 연구 등록은 아직 미완료다.
- 일반 데이터 adapter 준비: `scripts/memory_tier.py`와 기존 `ops memory tier-audit`를 연결했다. upstream-pinned 닫힌 artifact의 disk block 저장·RAM cache 상한·disk readback·부분 작업 재개·payload 반환을 구현했다. 15개 새 반례 검사와 기존 ops 24개를 포함한 해당 범위가 통과했다(기존 24개+첫 13개 결합 37개 통과 후 lease 경계 2개 추가 통과). 실물 대상은 이미 보관된 Netdata v2.12.1 패키지 326,669,610 bytes이며 새 다운로드는 없다. 실제 128MiB native 실행과 최종 accounting은 다음 확인 사항이다.
- LLM 준비 관측: DGX receiver image `sha256:30a38a1d74a17365eca400e83ffd885b250e0c8c0d3c5b508afa8c412d2ddf95`는 arm64이며 vLLM 0.25.1·LMCache 0.5.1·torch 2.11.0+cu130이 설치돼 있다. LMCache config 환경 변수는 미설정이었다. 기존 모델은 재시작하지 않았다. 새 격리 worker의 owner 예약·실행 adapter와 실제 KV 검증은 미완료다.
- 10:25 UTC: 실제 Netdata tier-audit를 native 큐에 제출했다. 요청 `260f094934a14683a1642ec2d1944ac7`, label `omc-memory-tier-audit`, RAM 128MiB/swap 0, 성장 1GiB, 실행 600초, admission 대기 최대 3600초다. 기존 수집의 동일 project lane 점유 때문에 WAITING이며 이후 native memory reserve도 충족해야 한다. 소스 4개의 digest를 고정한 `.local/ops/memory-tier-audit-20261107.py`가 변경된 소스로 조용히 실행되는 것을 거절한다. 중복 제출하지 않고 이 요청·native receipt를 재조회한다.
- 11:01 UTC: 기존 AILAB 회차가 `SUCCEEDED`로 반납됐고 `COMPLETED_WITH_VISIBLE_GAPS`를 게시했다. ops 조회의 FRESH는 최근 성공 시각이며 원본 누락이 사라졌다는 의미가 아니다. 메모리 회차는 다시 STOPPED_NO_PROGRESS/STALE이므로 지속 감독은 미완료다.
- 11:03 UTC: 위 Netdata native 작업이 exit 0으로 종료됐다. 입력·disk 저장·readback은 각각 326,669,610 bytes, SHA-256 일치, cache payload peak 4,194,304 bytes, process RSS peak 28,987,392 bytes, adapter 실행 38.076초다. native receipt의 RAM 134,217,728 bytes/swap 0, payload 반환 326,669,610 bytes, 종료 후 `tmp` 부재와 lease 반납까지 확인했다. 결과는 해당 managed run의 `artifacts/memory-tier-result.json`이다. 프로세스 RSS를 kernel 전체 메모리로 확대하지 않는다.
- 중단 복구: atomic publish 전에 죽은 프로세스의 미공개 pending block을 구분해 회수하도록 보완했다. 실제 subprocess의 exit 77 후 재개를 포함한 17개 데이터 adapter 검사가 통과했다. 동일 128MiB native 한도에서 160MiB 저장 뒤 child를 종료하고 재개하는 실물 시험을 요청 `edb33089d6a14fbc9d13cbff61a5b118`로 제출했다. driver는 `.local/ops/memory-tier-restart-20261107.py`이며 source와 install manifest를 함께 고정한다.
- LLM 실행 명세: `scripts/kv_tier_contract.py`는 기존 이미지와 정확한 Qwen3-4B revision을 고정하고 baseline/disk 모드를 만든다. 원본 모델만 read-only로 mount하고 network=none·UDS·RAM 14GiB·KV 512MiB·disk 1GiB·900초를 대조한다. 10개 반례 검사는 명세 변조·다른 container·예산/기기/환경 표류를 거절했다. `.local/ops/kv-tier-20261107/{baseline,disk}.json`은 미제출 계획이며 예약/실행 근거가 아니다.
- 실제 broker owner는 systemd WorkingDirectory의 `/home/lagyeongjun/CD/METAHUMOTONIC_DASHBOARD`다. `THE_GREAT_FLOW` 사본의 빈 원장을 실제 운영 원장으로 쓰지 않는다. live owner의 active reservation은 조회 시 0개였으며 새 KV profile의 native 실행 연결은 아직 필요하다.
- 계수 방법 재검토: gdu 5.39 기본 요약은 permission 오류를 성공으로 반환했고 dua 3.0 단일 디렉터리 모드는 GNU du와 대상/루트 집계가 달랐다. 이 숫자를 admission에 채택하지 않았다. dua를 256MiB·CPU 200%·55초의 읽기 전용 metadata warmup으로만 쓴 뒤 기존 GNU du 전체 조회가 10.811초에 49,725,218,816 bytes를 반환했다. 이 관측을 독립적인 인과 성능 증명으로 확장하지 않는다.
- 같은 90초 안에서 선택 project만 최대 20초 warmup 후 GNU du를 실행하는 ORCA_SETTING v3 후보를 준비했다. 최초 sandbox probe는 사용자 config 경로 접근 거절을 확인했고, root 소유의 빈 XDG config 경로로 고정해 보완했다. 원 실행기 wrapper와 cap·예약·live worker는 아직 변경하지 않았다.
- 후속 계수 배포: 최종 후보의 원래 90초 안에서 warmup+GNU du가 21.271초에 끝났다. 실제 관리 실행 `45fe304cbebc4444b6fc2720a1f8eab5`에서 연구 등록·graph render/check·최종 계수까지 exit 0을 확인한 뒤 두 user wrapper를 `319ac4047b209b4c70612307573e178cdd67e9802b8f31d157d4d671f152bf07`로 전환했다. 기존 4 slots·기본 128GiB·OMC 192GiB와 live worker를 유지했고 `jobs --check`도 PASS다. 자세한 계약은 ORCA_SETTING `docs/NFS_NATIVE_ACCOUNTING.md`다.
- 호스트 복구: fresh read-only `--cache-status`와 exact stopped-state SHA를 받는 30초 안정 재검토를 추가하고 배포했다. 미확정 intent·즉시 guard 위반·새 OOM/보호 사건·한도 소진은 해제하지 않으며 이전 사용량·중단 기록을 유지한다. 최초 재검토 뒤 실제 회수 시에는 I/O PSI가 다시 올라 새 kernel 요청 없이 중단됐다. 이후 다른 동시 작업이 swap/PSI 지연 중단을 같은 조건으로 검토하도록 현행 판을 보완·배포하고 추가 1회를 수행했다. 해당 변경을 덮어쓰지 않았다. 이 부모 작업은 같은 owner CLI와 누적 예산에서 이후 256MiB 요청 2회를 더 수행했다. 전체 누계 4회·1GiB, 두 요청 직후 guard 위반 0이며, admission headroom 13,043,943,424 bytes를 확인한 뒤 추가 회수는 HOLD했다. 감소량은 동시 작업의 영향을 포함한다.
- 첫 실물 중단 시험 `88585f34abf648af8e88ab3fe6efe046`은 NFS client가 uid/gid를 65534로 표시하고 process uid/gid는 1000인 차이 때문에 재개를 거절했다. 원본·완성 block은 보존됐고 해당 실패 scratch는 native 정책대로 남겼다. ownership 조건을 제거하지 않고, 살아 있는 native lease에서 허용된 run/namespace의 uid/gid/device **표현**을 별도로 고정했다. v2 cache manifest는 그 신원을 보존하며 v1을 조용히 재해석하지 않는다.
- 12:34 UTC: 수정된 실제 중단 시험 `40725e2b0d8749e2bf8aaedc6b61092a`이 native exit 0으로 끝났다. child exit 77 직전 160MiB 완성 block과 512KiB 미공개 block을 남겼고, 다음 process는 완성분 재검증·재사용 및 미공개분 회수 후 326,669,610 bytes 전체를 disk에서 다시 읽어 동일 SHA를 얻었다. kernel readback은 memory.max=134,217,728, swap.max=0, memory.peak=134,217,728 bytes, oom/oom_kill=0이었다. `max` charge 사건 2,396회는 그대로 기록하며 OOM과 구분한다. payload 전량 반환과 native 예약 반납을 확인했다. 데이터/ops 검사 44개도 통과했다.
- 부모 투입 재검토: 연구 등록·계수 복구와 일반 데이터의 실물 정상/재개 경로가 진전이다. 다음 구현 단위는 격리 LLM의 **실제 owner 예약·native 실행 계약**과 KV disk readback 비교다. 명세만으로 실행을 대체하지 않는다. 이후 검증된 경로의 자동 배치·다음 실행 피드백·지속 관측/재기동 시험까지 기존 목표를 유지한다.
- 연구 분류 후속: WHAT_IS/HOW_TO 두 source-pinned 분류를 추가했고, 정확한 새 HOW_TO UID의 design/SECONDARY_AI/NOT_EVALUATED readback을 확인했다. default 설치 판을 사용한 후속 실행 `d1aabe718611470ea25fb95058187f52`의 render/check와 native 최종 accounting도 exit 0이다. 연구 ZIP은 현재 README로 갱신하고 CRC를 검사했다.
- 13:55 UTC: KV native 실행·취소·재조회 구현의 27개 검사를 관리 실행 `994ea4f1f3ec416580dd46e536805c02`에서 통과했다. 시작 ACK 유실, 같은 ID 재조회, 다른 서비스 identity 거절, 질의 종료 뒤 모델 종료 전 예약 유지, disk retrieval 근거 누락 실패를 포함한다. ARM ELF `750158a5fdb717cdbcebac0c13bd0f34cdc36a33d9a0c47f875c8ec196e1a704`를 DW에서 빌드했고 glibc 상한 2.39를 확인했다. 모델 실행 성공 근거는 아직 없다.
- 실제 broker owner의 `resource_kv.py`와 기존 remote/broker에 새 고정 계약을 연결했다. UMA 16GiB 예약에는 모델 14GiB·질의 1GiB·제어 여유가 포함되며 별도 host 보호량 8GiB를 유지한다. `service_termination`까지 확인해야 SQLite 예약을 반환한다. 새 6개와 기존 remote/broker 36개 검사, owner render/check가 관리 실행 `5d9d6f6bd22e46e1b537f3fccf677fd6`에서 통과했다. 정책에 아직 등록하지 않은 기능을 자동 사용 완료로 표현하지 않는다.
- `deploy/install_kv_tier.py`는 기존 DGX 모델을 유지하고, 별도 baseline/disk 컨테이너를 **create 상태**로만 준비한다. root 소유 고정 systemd unit과 정확한 sudo 명령만 연결하며 worker에 Docker group/socket 권한을 주지 않는다. 모델을 시작하는 권한은 기존 broker 예약 뒤 native signed start 경로다. 실제 준비 요청 `9ca8f0a79f4c4108b7edc43871f6b2b6`의 최종 readback·게시 결과를 이어서 확인한다.

## 다음 구현에서 유지할 경계

- 실제 broker는 현재 systemd WorkingDirectory인 METAHUMOTONIC_DASHBOARD의 공통 원장을 사용한다. 다른 사본의 빈 원장을 운영 원장으로 선택하지 않는다.
- 기존 1GiB 진단/제안 worker 예약을 14GiB 모델 서비스의 예약으로 확대 해석하지 않는다. 새 고정 profile은 서비스와 query worker의 요구를 분리하고 host UMA 총량을 한 번만 계산해야 한다.
- 기존 모델·서비스 등록은 유지하며 새 worker에는 별도 identity를 둔다. 미등록 실행을 관리자 SSH로 대신 수행하지 않는다. 소스·키는 DW, 허용된 native 실행 파일·선언 설정·작업 데이터만 MH에 둔다.
- 원 worker에 Docker 권한을 추가하지 않는다. 배포 owner의 정확한 container 시작/종료와 native probe를 기존 예약에 연결하고, 종료 확인 전에는 서비스가 사용한 예약을 반환하지 않는다.
- 동일 모델·입력·engine 조건의 baseline과 실제 disk retrieval을 비교한다. 일반 GPU prefix hit만으로 외부 KV 재사용을 증명하지 않는다. 마지막 두 단계의 실행·효과·지속성은 아직 미완료다.

- 준비 회차 재검토: 첫 게시 검사는 NFS 임시 등록 파일의 uid 표현 차이로 실패해 작은 인증 metadata fixture를 DW 로컬 보호 폴더로 옮겼다. 두 번째 검사는 KV filesystem 접근을 거절했다. 실제 `omc-worker`는 uid 994/gid 981인데 초기 구현이 gid를 994로 가정했으며 994는 kvm 그룹이었다. 모델은 시작하지 않았다. 원인을 직접 id/namei로 확인한 뒤 정확한 gid 981과 동일 device의 접근 가능한 부모 경로에서 filesystem 여유를 읽도록 고쳤다. 미사용 컨테이너 두 개·그 고정 unit/grant를 retire하고 일반 native 관측을 먼저 복구하는 회차를 진행한다. 실패 자료는 원 operation ID에 보존하고 수정판은 새 operation ID로 준비한다.
- 최초 operation `95897cb61a5e4d67b723fb42c98cc6be`는 `694c996193b143fa83346328e3997fe3`에서 미기동 상태를 확인하고 retire했다. 수정 준비 `b51284527aa84f8ebe83292960354010`는 실제 게시에 성공했으나 baseline job `job-585f0c649c43432fbdec4b50dfcda4c9`는 user-994.slice의 기존 high 여유가 1GiB 질의 예약보다 작아 시작 전에 거절됐다. 해당 job은 native run/예약 없이 CANCELLED로 보존했다. 관리 실행 `f75d90a3bc254ba181545b6a13e52b2b`에서 그 미사용 준비만 retire했다.
- 질의 작업은 모델을 적재하지 않는 제한 HTTP/SSE 소비자이므로 새 KV query profile만 RAM 256MiB/high 192MiB로 줄였다. 기존 계정의 high 1.25GiB/max 1.5GiB, 기존 진단 profile, host 보호량 8GiB와 전체 KV 예약 16GiB는 유지했다. 실제 owner admission의 query ancestor 요구도 256MiB이고 physical host 요구는 16GiB인지 검사했다. native 28개·owner 43개 검사가 통과했다.
- 14:10 UTC: 최종 현재 준비 operation은 **`841de22513a24cb1a3b052724863190c`**, ELF는 **`bdc0157edfaca7afac57960e2a18329e66ccf0b8fddec2ab6d02aa3325e0f972`**다. 관리 실행 `12216a8e00c04d2c9d84c46ad5ef6211`이 정지 컨테이너/고정 unit/native capability·root 정책·DW broker 등록의 readback을 마치고 exit 0이었다. 이후 baseline을 `.local/ops/kv-audit-20261107.py`로 제출했다. 이 driver는 기존 owner timer가 reconcile하도록 두고 30초 간격으로 결과만 읽는다. 운영 결과는 해당 operation 폴더의 `baseline-job.json`/`disk-job.json`에서 이어 확인한다.

- 실제 baseline `job-1348dc863e8b417cadaa56e596f325d6` / `run-e8dfc28af13542cf8f5cb19ff4e85448`은 16GiB 예약 뒤 root unit까지 시작했다. 컨테이너의 glibc 2.35가 호스트용 ELF의 GLIBC_2.39 요구를 충족하지 못해 2026-11-07 14:11:24 UTC에 모델 적재 전에 exit 1했다. 기존 owner timer가 FAILED·service_termination.confirmed를 확인하고 reservation_active=false로 반납했다. 관리 실행 `77a43074259f4fd2ad645477dec7cf27`은 이 실패를 exit 1로 보고했으며 성공으로 승격하지 않았다.
- `6d8347f067154f36ac28bdc0add79941`에서 위 실제 terminal receipt·journal을 DW에 보존하고 그 시험 컨테이너/unit/grant만 retire했다. 호스트 native 관측은 복구됐고 현재 KV profile은 다시 비등록 상태다. 다음 수정은 `native/kv_server_entry.c`를 별도 signed static ELF로 배포한다. 모델 명령·uid 1000/gid 981·umask 0007만 고정하며 호스트 RPC 실행기를 image 안에서 재사용하지 않는다. controller artifact SHA와 entry SHA는 별개이고 양쪽 모두 root policy·실물 파일·mount identity에 결속한다. 네이티브/ARM 재빌드를 관리 실행기로 진행 중이며 실제 baseline/disk 비교는 여전히 미완료다.
- 정적 entry 배포 `ad515e5019dc483dbf114a55db9ebe97`는 ELF 실행을 통과했다. 다음 baseline `job-2edfcfa3eb974047b3c706031d51a84e` / `run-6dd9251411914e06b1ae9c5a345e6fc6`은 image passwd에 uid 1000이 없어 Torch `getpass.getuser()`에서 실패했다. 종료·반납 후 `dfb162a605c94d009c71c5d589452fc3`에서 그 terminal 준비를 retire했다. `USER=omc-kv`, `LOGNAME=omc-kv`, `TORCHINDUCTOR_CACHE_DIR=/tmp/torchinductor`를 포함한 전체 환경을 계획 데이터에 고정했다. root로 실행하거나 원본 image를 변경하지 않는다.
- 14:26 UTC의 **현재 operation은 `b146ab98727b4b76a7238c304b0c6f3c`**다. controller `21ba71b12492306024e85a4dcd4ba42fcb7f96b637c1c7865a1adbec24008b9c`, static entry `be95374e1cd4fd7b9793297ea3350472908da74ae0f91c1e5c2233c7ae78c3b0`를 사용한다. native 28개, OMC 명세/entry 19개와 owner 관련 43개 검사를 통과했다(마지막 entry 독립화 후 owner KV 7개를 다시 확인). 새 등록 `5cbc3af9521d469899b5702f2d61ab47`은 exit 0이며 baseline 관리 실행의 결과를 이어 확인한다. 아직 LLM KV 재사용 성공이나 4단계 자동 배치 완료를 주장하지 않는다.

- 이후 실제 환경 수용: `b146ab98727b4b76a7238c304b0c6f3c`는 CUDA 초기화에서 image의 기본 gpu_memory_utilization 0.92가 약 111.9GiB를 요구해 거절됐다. 설치된 vLLM `v1/worker/utils.py:request_memory`를 읽어 KV bytes와 별도로 적용되는 시작 검사를 확인하고 `--gpu-memory-utilization 0.10`을 양 모드의 같은 고정 명령에 추가했다. 해당 실행도 FAILED·반납 후 retire했다. 다음 `9f5a2fd251394a41ab02c33bb655dea5`는 weight loading 중 private tmpfs의 기본 noexec 때문에 Triton .so mmap이 실패했다. Docker/Moby의 [tmpfs 옵션 구현](https://github.com/moby/moby/blob/master/daemon/oci_linux.go)과 [소유 문서](https://docs.docker.com/engine/storage/tmpfs)를 대조하고 전용 1GiB tmpfs만 explicit exec로 설정했다. nosuid/nodev·비특권 사용자·read-only rootfs·예산은 유지한다. 이 실행 역시 종료·반납·증거 보존 후 retire됐다.
- **14:39 UTC 현재 준비 operation: `8c90db09f9bc44acb33dfba9ee224525`**. controller `1f21e617d6c9e8e80da557076aae73724429a86a6b8018c725052199f1420863`, static entry `e01ba9ab62c53d1893716f94a769862ec4fc1feda540b2fa2063b16704800edd`를 사용하며 tmpfs exec 설정을 반영했다. 앞의 operation들은 재실행하지 않는다. 이 회차의 `provision.json`과 `baseline-job.json`을 먼저 읽고 동일 job을 추적한다.
