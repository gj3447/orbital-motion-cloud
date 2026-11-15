# Network Metahumo user source

2026-10-17 사용자 원문을 `user-verbatim.txt`에 UTF-8/LF 바이트로 보존한다. 이 파일은
`network_chu_collect.py`가 만드는 선택적 `semantic_context`의 원전이며, SHA-256이 함께
기록된다.

정규화된 claim JSON은 `SECONDARY_AI` 해석이다. 원문은 `USER_PRIMARY`로 유지한다. 원문은
“delltower 10G 컴퓨터”의 메타휴모화와 내부망의 Dimension Walker 맥락을 사용자 선언으로
제공하지만, Dell Precision 7960 legacy jump-host UID, Proxmox metahumo UID, Windows
metahumo UID의 하드웨어 동일성이나 병합을 선언하지 않는다. 그러므로 claim은 별칭과 후보
UID만 보존하고 `identity_resolution`을 하드웨어 동일성 미확정으로 남긴다.

이 기록을 읽는 대상은 OMC network-CHU collector와 그 입력 검증기다. 10G의 실제
throughput, latency, NIC, 실행 권한, resource admission은 이 원문에서 나오지 않으므로
측정 전 `UNKNOWN`이다.
