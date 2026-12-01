# 공유 KG의 입운구 헌법 위치 기록

2026-12-01 · `SECONDARY_AI` 작업 기록. 읽는 이는 헌법을 개정하거나 이 KG 기록을 정정·철회할 다음 작업자다.

공유 KG에서 `입운구 헌법`을 검색하면 인역강 헌법만 나왔다. [10-26 기록](../../2026-10-26/omc-authority-operating-model/README.md)의
"공유 KG에 복제하지 않는다"에 대해 사용자는 2026-12-01에 이렇게 말했다.

> 그 복제하지 않는다가 너무 그 복제되서 용량 많이 차지안하고 그 최적화 한다는거 같은데 ㅇㅇ

이를 본문 복제를 피하라는 뜻으로 적용해(AI 해석), 조문과 사용자 원문은 넣지 않고 위치만 가리키는 기록 1개를 발행했다.
발행 직전 사용자가 적용을 승인했다.

- 기록: `sym:Artifact:omc-constitution-location-2026-12-01` → `REFERENCES`(ACTIVE) → `github:repo:1403344489`
- [발행 입력](bundle.json) · [publisher 영수증](kg-bundle-receipt-omc-constitution-location-2026-12-01.json): 새 기록 1개, 관계 1개, 기존 노드 갱신 0개
- 되읽기: `ontology_search("입운구 헌법", include_preliminary=true)`가 이 기록을 EXACT_ALIAS로 돌려주고, `ontology_get`의 본문·출처 판본·해시와 `ontology_neighbors`의 관계 방향·상태가 입력과 같았다.

고정한 판은 v1.2(`3522c13`)다. 헌법을 개정해도 이 기록은 경로를 가리키므로 조회에는 계속 쓸 수 있고, 고정 판본만 옛것이 된다.
정정·철회는 [인역강의 발행·수정 경로](../../../../THE_GREAT_FLOW/kg/README.md)대로 같은 publisher의 후속 bundle을 쓴다. Git revert는 KG를 되돌리지 않는다.

```sh
/home/lagyeongjun/.local/venvs/chatgpt-ops/bin/python /home/lagyeongjun/CD/SYMPOSIUM/scripts/kg_publish_bundle.py \
  --bundle records/2026-12-01/constitution-kg-location/bundle.json   # preflight만; 같은 UID가 이미 있다고 보고해야 정상
```
