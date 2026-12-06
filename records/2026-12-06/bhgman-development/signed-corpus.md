# 피어 입력을 사용한 dev-01 서명 정산 관측

2026-12-06 UTC · SECONDARY_AI · 비행기맨 방식으로 OMC 개발을 이어 가며 실행한 단일 호스트 시험.

이전 직접 입력과 피어 입력 시험은 브로커가 `RUNNER_ANCESTRY_UNOBSERVED`로 입장을 거절해 환불로 끝났다. 이번에는 에이전트 셸의 cgroup과 실제 작업기 부모인 사용자 `app.slice`가 형제 계통이라는 것을 확인했다. 기존 `resource-observe.service`와 `resource-dispatch.service`는 `app.slice`에서 실행한다. 새 시험 직전 브로커 `plan`은 `eligible=true`, 거절 사유 0개였다. 이 값은 실행 전의 관측이다. [이전 두 건의 결과](https://github.com/gj3447/WHAT_IS_P2P/blob/5ad9d88ca8b5cc0c7ebcc9dab67f4342510f79af/research/paid-gzip-pqc.md)

3510바이트의 합성 문서 corpus를 허용된 두 libp2p 프로세스에서 전송해 `RECEIVED_VERIFIED`를 얻었다. 새 로컬 시험 원장에 10 TEST_CREDIT을 준비하고 요청자와 제공자의 별도 ML-DSA-65 키로 가격 4, 상한 6, 유효기간 240초의 동일 견적을 서명했다. 브리지가 자금과 실행 의도를 기록한 뒤, 특정 작업의 `omc_bridge.py advance` 한 번씩만 소유자의 사용자 `app.slice` 안에서 실행했다. 호출기는 transient service(메모리 256 MiB, swap 0, CPU 25%, 태스크 32개, 최대 90초)였다. 브로커가 실제 작업의 입장, 예약, 제약과 결과 확인을 담당했다. 서비스 설정 변경, 관측값 대입, 기존 거절 작업의 재사용은 없었다.

| 확인 항목 | 원 소유자의 결과 |
|---|---|
| 실행 구간 | 2026-12-06 10:20:13~10:20:41 UTC (원장의 생성·갱신 시각) |
| 계약 ID | `omc-bhgman-2045de813aae` |
| OMC job / run / 예약 | `job-1781b53447ee43768b522429750d4e4d` / `run-0f80720e7ea84060b4734a70fc185eb3` / `reservation-d4d2da80e35640549a4d68d4adf0982b` |
| 서명 계약 해시 / 입력 SHA-256 | `c64539b39fc71dcab60f326f13a6cfe446dbd2094feb02cb0f757d85b91843eb` / `bb3b2a69c92c1a7dd40992eeb682f41e8c3f151aacf036af109d916bb010672f` |
| 실행과 검증 | 첫 pass `GATED`, 다음 pass `SUCCEEDED`. 소유 결과 재조회와 독립 corpus 결과 대조 `VERIFIED`, `execution_performed=true` |
| 금융과 자원 | `SETTLED` 1건. 요청자 6, 제공자 4, 총량 10, 남은 예약액 0. 원 소유자에서 `reservation_active=false`, `termination_confirmed=true`, MHC에서 `cleanup_state=CONFIRMED` |
| 재호출 | 같은 계약 ID를 다시 호출한 전후 잔액과 outbox 전체가 동일했다. 이후 별도 프로세스에서 `EXECUTION_INTENT` 1개, `MONEY_FINAL` 1개를 확인했다. |
| 검증 증거의 SHA-256 | `9f25433e36bee056af987a5232f9c6b42db92a20028827886a6e464664c18c98` |

브리지 소스의 SHA-256은 `c3bd292b67d4d8e9629d1cb767792285d4cf387ec96e47052b24e5234fd22eb7`, OMC workload 어댑터는 `b7b430e7a31cd553c954b84e1ec8b39d363da1c6327bf919fa41e0fd44ab5ec9`였다. 브로커 작업에 기록된 runner 코드 SHA-256은 `12a1cfbc0157ec9c86e9a0f81b9ce94c04ed82d709354220cebe98431f90f30b`이다. [서명 브리지](https://github.com/gj3447/MHC/blob/846a57b781daa127a694a4be997db4e5d32b01b8/tools/omc_bridge.py) · [OMC 어댑터](https://github.com/gj3447/orbital-motion-cloud/blob/7c14602bf9e8c7b7790f3e4b618455d145b3c2e2/scripts/rebalance_workload.py)

dev-01에서 원래 작업을 읽으려면 다음 명령을 사용한다. 원장은 로컬 비공개 상태 디렉터리에 보존했다. 시험 서명 개인키와 임시 입력은 정리했다.

```sh
cd /home/lagyeongjun/CD
python3 METAHUMOTONIC_DASHBOARD/scripts/resource_broker.py show job-1781b53447ee43768b522429750d4e4d
python3 metahumocoin/tools/omc_bridge.py --state "$HOME/.local/state/metahumocoin/omc-bhgman-2045de813aae" \
  --owner "$PWD/METAHUMOTONIC_DASHBOARD" show omc-bhgman-2045de813aae
```

확인한 범위는 이 합성 corpus 한 건의 P2P 입력·서명 예약·실행·지급·반납이다. D04가 요구하는 D02와 동일한 HOH 입력과 audit, WSL 작업기 판본과 회차 예산은 별도 조건으로 남는다. 공개 MHC의 발행·정산과 HSWM 학습도 이번 시험에서는 측정하지 않았다.
