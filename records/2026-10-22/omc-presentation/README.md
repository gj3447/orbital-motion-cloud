# 발표 기반 입운구 철학 분석

- 요청 원문: [소유 연구 작업의 user.txt](/home/lagyeongjun/CD/THE_GREAT_FLOW/data/research-organization/omc-presentation-20261022/user.txt).
- 결과: [분석 문서](../../../docs/OMC_PRESENTATION_ANALYSIS.md), [논증 그래프](../../../graph/omc-presentation.json), [검사·조회 CLI](../../../scripts/omc_presentation.py).
- 기준: 2026-10-21 「Agent Native」 40쪽 transcript 전체와 PDF 도식 2·13·17·36·38쪽. 음성·질의응답은 미확보. 기존 OMC 사용자 원문과 HSWM 직접 정의는 별도 출처다.
- 출처: 정확한 Git 판본·SHA-256·소유자·읽은 범위는 그래프 Source 노드가 소유한다. 개인 원본 저장소는 수정하지 않았으며 PDF의 실제 다운로드 바이트를 확인했다. 외부 공식 문서는 읽은 절과 URL만 고정했다.
- 모델: 59노드·93관계, 질문 8개. 직접 원문과 AI 해석을 구별한다. `REQUIRES`는 비순환, `MAY_ENABLE`은 조건부 순환을 허용한다.
- 검증: 신규 17개와 기존 그래프 진입점·출처 검사 18개, 합계 35개 통과. 원문 변경, 잘못된 슬라이드, 권위 승격, 관계 오류, 질의 오답, 고정 Git 판본 복원 실패를 검사했다. 전체 그래프 등록 목록과 콘텐츠 manifest 검사도 통과했다. OMC 전체 런타임 통합 검사를 새로 수행한 결과는 아니다.
- 수행 경계: 로컬 출처·논증·조회 구축. 사용자 정전 채택, 실시간 리밸런싱, 전체 HSWM 실행·학습, 공유 KG 게시, 후속 성능 실험 E1–E6은 이 작업의 완료 주장에 포함하지 않는다.
- 연구 정리: `omc-presentation-20261022`, 기존 `infrastructure-orchestration` WHAT_IS 재사용, 원장 `COMPLETE`. 소유 workflow의 render/check가 종료 코드 0으로 끝났다. 모듈 커밋 `5cd48f68d4daf1bfd7ba8da1a3acf191044680fd`의 실제 원문 바이트와 소유 입력 SHA-256 일치까지 확인했다. 연구 정리 관리 작업은 `a38f60eed3f34c8694c4e9eaf2afe571`이다.

```sh
python3 cli.py philosophy hydrate
python3 cli.py philosophy check
python3 cli.py philosophy query --question Q02
python3 cli.py philosophy query --question Q05
python3 cli.py philosophy show omc:claim:embodied-execution
```

관리 작업 ID: PDF 취득 `0b1650c3cac3466e817b7d9d7139e482`, PDF 도식 검사 `bc0aaabc6f304bea817aa4c2b7c2acac`, 테스트 `35f47e2da48b429b85bb1b0432cb5c30`. 재생성 가능한 검사 출력은 저장소에 복제하지 않는다.
