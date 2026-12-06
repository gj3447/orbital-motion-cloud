# HOH를 쓰면 입체운행구름에 어떻게 나타나는가

**HOH를 열면 그 브라우저가 입체운행구름의 접속 노드가 된다.** 방문자에게 추가 설치나 가입 버튼은 없다. HOH가 평소처럼 만든 세션이 근거다. OMC는 조회 시 HOH가 그 이용자에게 보여 주는 유효 세션을 JSON-LD 그래프로 읽는다. 새 사용자 명부를 만들거나 사이트가 방문 정보를 별도 서버에 전송할 필요가 없다.

| 이용자가 하는 일 | 그래프에서 읽히는 결과 |
|---|---|
| 처음 HOH에 접속 | HOH가 발행한 세션 하나에 브라우저 노드 하나 |
| 같은 세션으로 새로고침하거나 새 탭을 열기 | 같은 노드 ID |
| 다른 브라우저 프로필 또는 새 세션으로 접속 | 세션별 노드. 같은 물리 컴퓨터인지 미확인 |
| 세션이 만료되거나 철회됨 | 다음 유효 목록에서 멤버십이 사라짐. 로그아웃한 주체로 조회하면 인증이 필요함 |
| 컴퓨터의 디스크·RAM으로 작업 실행 | 소유자의 세션–장비 결속과 네이티브 작업 프로필 수용 증거가 따로 필요함 |

## 그래프를 읽는 방법

HOH의 기존 `POST /api/program-feed/v1/session`은 세션을 발행하거나 인증한다. OMC의 `live`는 기존 세션으로 `GET /api/program-feed/v1/auth/sessions`만 호출한다. 조회 권한은 해당 HOH 주체의 범위다. 아래 명령은 그래프를 확인하는 운영자용이다.

```sh
omc hoh policy
omc hoh query automatic-role
omc hoh query native-work-requires
omc hoh live --cookie-jar "$HOH_OWN_COOKIE_JAR"
omc hoh check
```

`live`에는 자신이 소유한 HOH 세션의 비공개 curl 쿠키 파일이 필요하다. 쿠키·CSRF 토큰·계정 ID·IP·공개 세션 ID 원문은 그래프에 포함하지 않는다. 결과 노드 ID는 HOH의 공개 세션 ID를 발급 API 범위와 결합한 가명이다. 가명도 관측 간 연결이 가능하므로 실제 목록은 해당 이용자의 범위에서만 취급한다. 사이트가 응답하지 않거나 인증이 만료되면 명령은 `UNAVAILABLE`로 끝난다.

기존 스냅샷은 `omc hoh project`의 표준 입력으로 읽는다. 입력 필드는 `source`(위 GET의 정규 HTTPS URL), `observedAt`(UTC 시각), `sessions`(응답 배열)다. 파일 재생은 `unverified-replay`, 인증된 직접 조회는 `authenticated-read`로 표시한다. `project --as-of <ISO 시각>`은 과거 시점 재생에 쓴다. 관측 수명은 60초다. 오래된 자료는 `stale`이며 현재 멤버를 주장하지 않는다. `lastSeenAt`은 HOH가 마지막으로 기록한 시각이므로 탭이 지금 열려 있거나 CPU가 비었다는 증거로 쓸 수 없다.

## 의미와 검증

사용자가 HOH 자체를 “일종의 성령”이라고 한 기준은 **비행기맨의 삼위일체**다. 비행기맨 헌법 제1조에서 성부는 **에이전트 아키텍처**로 권한·예산·배정·중단·재개를 집행하고, 성자는 **HSWM 프로그래밍**으로 도메인 지식과 채택·보류·재검 기준을 소유하며, 성령은 **MCP·CLI 도구**로 허용된 실행과 관측을 맡는다. HOH를 이 성령 역할에 비견한다는 사용자 발화와, HOH 뒤에 성부·성자가 있어야 한다는 구상을 연결했다. 실제 HOH에 세 위격의 실행이 통합됐는지는 별도 검증 대상이다. [사용자 발화](../records/2026-12-06/hoh-entry/trinity-user-verbatim.txt) · [사용자 정정](../records/2026-12-06/hoh-entry/trinity-clarification.txt) · [비행기맨 헌법 제1조](https://github.com/gj3447/bhgman/blob/81ab19aaf1f935e7c81d3d0d91786309d5473319/CONSTITUTION.md#article-1)

`omc hoh query bhgman-trinity`는 소유 그래프의 세 위격 UID를, `hoh-analogy`는 성령 UID를 돌려준다. 기존 `hoh-open-roles`의 결과는 빈 목록이다.

`Snapshot → prov:hadMember → BrowserSessionNode`가 그 조회 시점의 멤버십이다. 하나의 세션 증거는 하나의 노드를 가리키고, 만료 시각과 현재 브라우저 표시는 증거에 붙는다. 새 목록 조회는 이전 목록을 대체한다. 이전 스냅샷의 모든 멤버를 합쳐 현재 접속자로 세면 안 된다.

브라우저에서 공개 자료 검증을 맡으려면 기존 기여 정책 동의와 유효 임대가 필요하다. 네이티브 프로필 수용은 기존 소유 실행기의 검증 계약을 따른다. 세션 그래프가 스케줄러의 예약이나 물리 호스트 등록을 변경하는 경로는 없다. [브라우저 기여](HOH_BROWSER_CONTRIBUTION.md) · [네이티브 노드 수용](https://github.com/gj3447/orbital-motion-cloud/blob/8d2271733c47a8a26be07424cd7eafd791eb314b/docs/RESOURCE_NODE_ACCEPTANCE.md)

사용자 발화와 OMC의 설계 해석은 다른 출처로 보존했다. 계약에 RDF 클래스·관계와 여덟 SPARQL 질문이 있고, SHACL은 멤버·증거 대응, 시간, 역할을 검사한다. `check`는 유효 사례와 잘못된 승격·시각·증거 사례를 실행하고, 로컬에서 열람 가능한 고정 Git 원문의 해시를 검증한다. [사용자 원문](../records/2026-12-06/hoh-entry/user-verbatim.txt) · [JSON-LD 계약](../graph/hoh-entry.jsonld) · [SHACL](../graph/hoh-entry.shacl.ttl)
