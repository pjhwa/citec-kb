# 온톨로지 분야별 전문가 확정 (Ontology expert review)

설계: `docs/superpowers/specs/2026-12-15-ontology-expert-review-design.md`, 계획: `docs/superpowers/plans/2026-12-15-ontology-expert-review.md`.
이 문서는 PR 1(핵심: 모델·서비스·API·규칙 제안기·CLI), PR 2(화면), PR 5(사람 제안 입력 폼·필터·컴포넌트 검색·바로잡기), PR 6(별칭 인식 상위 규칙·LLM 상하위 제안기)까지 반영한다. 이후 PR이 갱신한다.

## 개요

컴포넌트(`lexicon_terms`의 정규 이름)에 대한 두 종류의 **제안**을 분야 담당자가 사람이 직접 판단해 확정한다.

| kind | 의미 | `value` |
|---|---|---|
| `component_domain` | 컴포넌트가 분야에 속한다(한 컴포넌트가 여러 분야 가능) | 분야 키(= `domain_key`) |
| `component_broader` | 컴포넌트의 상위 컴포넌트(컴포넌트당 1개, 트리, 사이클 거부) | 상위 컴포넌트 정규 이름 |

흐름: **제안**(규칙 제안기 또는 사람) → 담당자가 **판정**(확정 / 반려 / 수정, 확정 후 철회) → 현재 확정 상태.
판정은 추가 전용 테이블(`ontology_verdicts`, DB 트리거로 UPDATE/DELETE/TRUNCATE 차단)에 쌓인다. 자동 확정은 없다.
AI(MCP)에는 판정 도구가 없다. 판정은 UI/API에서 단회 nonce(60초, 제안 한정, 발급받은 행위자 한정)로만 가능하다.

상태: `proposed` → `confirmed`(confirm/modify) / `rejected`(reject); `confirmed` → `revoked`(revoke);
`component_broader`에서 같은 subject에 새 상위가 확정되면 이전 확정은 `superseded`.
`modify`는 `component_broader`에서 같은 분야의 다른 기존 컴포넌트를 상위로 지정할 때만 가능하다. 분야 자체의 수정은 없고,
반려하면서 올바른 분야로 새 제안(사람)을 올린다.

**주의 — 철회는 대체를 되돌리지 않는다.** 새 상위가 확정되어 이전 상위가 `superseded`가 된 뒤 새 상위를 철회하면,
이전 상위는 복원되지 않고 그 컴포넌트는 확정된 상위가 없는 상태가 된다(`superseded`는 종료 상태, `superseded_by`로 추적).
이전 상위가 맞았다면 사람이 다시 제안·확정해야 한다.

분야 키는 마이그레이션이 시드한 11개(`app/frames/citec_taxonomy.py`와 같은 문자열: Linux, Windows, VMware, OpenStack, Network, Storage, Database, Middleware, Kubernetes, Ceph, 성능)다. 횡단 분야 `성능`은 규칙 제안기가 컴포넌트의 소속 분야로 제안하지 않는다(담당자 등록·사람 제안은 가능).

## 플래그 (환경변수)

| 변수 | 기본 | 의미 |
|---|---|---|
| `ONTOLOGY_REVIEW_ENABLED` | `false` | 꺼져 있으면 모든 `/v1/ontology/*`가 404 `{"detail": "ontology review disabled"}` |
| `ONTOLOGY_PROJECT_ENABLED` | `false` | 꺼져 있으면 `cli project`가 Neo4j에 **쓰지 않고** 종료 코드 4로 거부한다(`--dry-run`과 `verify`는 읽기 전용이라 꺼져 있어도 된다). API 라우트와는 무관 |
| `ONTOLOGY_ADMIN_OVERRIDE` | `false` | 켜면 담당자 명단에 없는 admin도 모든 분야를 판정할 수 있고 판정에 `acted_as_admin=true`가 기록된다 |
| `ONTOLOGY_LLM_ENABLED` | `false` | 켜면 `generate`가 LLM 제안기도 실행한다(규칙이 분야를 못 맞춘 컴포넌트만). 이 플래그가 마스터 스위치다: 꺼져 있으면 `--llm`/`?llm=true`로도 켤 수 없다. 켜져 있어도 LLM 백엔드(OpenRouter 키 또는 Fabrix 설정)가 없으면 경고 로그만 남기고 규칙만 실행한다 |
| `ONTOLOGY_LLM_BROADER_ENABLED` | `false` | 켜면 `generate`가 **분야 LLM 단계 다음에** LLM 상하위 제안기를 실행한다(아래 "LLM 상하위 제안기"). `ONTOLOGY_LLM_ENABLED`도 켜져 있어야 동작하며 이 플래그가 이 단계의 마스터 스위치다(`--llm`/`?llm_broader=true`로 켤 수 없다). 이 플래그는 **LLM 상하위 단계만** 켜고 끈다. 규칙의 별칭 인식(아래 "별칭 인식 상위 규칙")은 이 플래그와 무관하게 항상 켜져 있으며, 이전에 상위 후보가 하나도 없던 컴포넌트에만 제안을 추가하고 상위 제안이 이미 열려 있거나 확정된 컴포넌트에는 아무것도 추가하지 않는다 |
| `ONTOLOGY_LLM_MAX_CALLS` | `20` | 실행(1회 generate)당 LLM 호출 상한(0 이상). **분야 단계와 상하위 단계가 이 상한을 합쳐서 쓴다**(한 번의 generate는 어떤 경우에도 이 값을 넘겨 호출하지 않는다). 넘는 배치는 처리하지 않고 보고서에 `truncated=true` |
| `ONTOLOGY_LLM_BATCH_SIZE` | `20` | 호출 1회에 보내는 컴포넌트 수(1..50) |
| `ONTOLOGY_LLM_DEADLINE_SECONDS` | `300` | LLM 단계의 전체 시간 예산(10..3600초). **분야 단계와 상하위 단계가 이 시간을 합쳐서 쓴다**(상하위 단계는 분야 단계가 쓴 시간을 뺀 나머지만 쓴다). 이 시간이 지나면 **새 호출을 시작하지 않고**(진행 중 호출은 끝날 때까지 기다린다) `truncated`·`deadline_reached`를 보고한다. API 프록시 타임아웃(600초)보다 충분히 작게 둔다 |

기능을 켜려면 `api` 재시작이 필요하다(마이그레이션 `20261215_0027`은 시작 시 자동 적용, 새 테이블만 추가).

## API (`/v1/ontology`)

권한은 `AUTH_MODE`가 켜져 있을 때의 역할이다. `AUTH_MODE=off`이면 역할 게이트는 없지만 분야 명단 규칙은 그대로 적용된다.

| 메서드·경로 | 권한 | 설명 |
|---|---|---|
| `GET /domains` | 공개 | 분야 목록 `[{key,label,sort_order,active}]` |
| `GET /proposals` | 공개 | 쿼리 `domain`, `status`, `kind`, `proposer_kind`(rule\|llm\|human, 그 외 400), `q`(subject 부분 일치, 대소문자 무시, 128자 이하, `%`·`_`·`\`는 문자 그대로, NUL·제어문자는 400), `sort=recent\|mentions`, `limit`(1..500, 기본 50), `offset`. 필터는 AND로 결합. 응답 `{items,total,limit,offset}` |
| `GET /components?q=&limit=` | 공개 | 새 제안 폼의 자동완성용 컴포넌트 검색. `lexicon_terms.canonical` 부분 일치(대소문자 무시, `%`·`_`·`\`는 문자 그대로, 바인딩 파라미터), `limit` 1..50(기본 20; 범위 밖·정수 아님은 **400**), 비어 있는 `q`는 알파벳 순 앞 `limit`개. 정렬은 "q로 **시작**하는 이름 먼저, 그다음 이름순(바이너리 비교)"으로 결정적. 응답 `[{canonical, variants(앞 5개)}]`. NFD로 입력한 한글도 NFC로 정규화해 찾는다 |
| `GET /proposals/{id}` | 공개 | 제안 + 근거 + 판정 이력(`verdicts`) |
| `GET /proposals/{id}/context` | 공개 | 쿼리 `limit`(1..5, 기본 3; 범위 밖이면 400). 제안의 subject(정규 이름 + 변형어 최대 7개)가 언급된 활성 문서 최대 `limit`건 `[{document_id, external_id, title, source_type, source_uri, snippet}]`. `doc_mentions`와 같은 `chunks.tsv` 구문 일치(앞 1000개 청크 상한), 문서는 중복 없이 청크 id 순. `snippet`은 300자 이하 **일반 텍스트**(화면이 이스케이프). `external_id`는 문서 링크(`doc.html?eid=&st=`)용 |
| `GET /confirmed` | 공개 | 현재 확정 상태 `[{kind,subject,value,domain_key,proposal_id}]` (`value`는 수정 확정이면 최종 값) |
| `GET /metrics` | 공개 | 분야별 상태별 건수·담당자 수, `domains_without_experts`, `totals` |
| `GET /proposals/{id}/nonce` | 해당 분야 담당자 | 단회 nonce 발급 `{nonce,expires_at,ttl_seconds}`. 인증 꺼짐이면 쿼리 `decided_by` 필수 |
| `POST /proposals/{id}/verdict` | 해당 분야 담당자 | 본문 `verdict`(confirm\|reject\|modify), `nonce`, `decided_by`(인증 꺼짐일 때만 의미), `final_value`(modify), `rationale`(reject/modify 필수) |
| `POST /proposals/{id}/revoke` | 해당 분야 담당자 | 본문 `nonce`, `rationale`(필수), `decided_by`. 확정된 제안만 |
| `POST /proposals` | author+ | 사람 제안: `kind, subject, value, domain_key, rationale[, proposed_by]`. `proposed_by`는 **인증이 꺼져 있을 때만** 쓰이고, 켜져 있으면 항상 인증된 이름이다. **PR 5부터 검증이 엄격하다**(아래 "사람 제안 검증") |
| `POST /proposals/{id}/correct` | 기존 제안의 분야 담당자 | **바로잡기**: 틀린 제안을 반려/철회하면서 올바른 값의 교체 제안을 한 번에 올린다. 본문 `nonce`, `rationale`(필수), `new_value`, `new_domain_key`, `decided_by`(인증 꺼짐일 때만). nonce는 기존 `GET /proposals/{id}/nonce`(기존 제안 대상)로 받는다. 응답 `{old, replacement, verdict}` |
| `GET /experts/mine` | 인증된 누구나 | 내 담당 분야 `[{domain_key, principal_name}]`(활성 명단 행만, 이름은 `normalize_name`으로 대조, 남의 행은 절대 반환하지 않음). 인증 켜짐: 토큰의 `principal.name`을 쓰고 `name` 쿼리는 무시(익명이면 401). 인증 꺼짐: 쿼리 `name` 필수(자기 신고, 비면 400). 화면의 ★·기본 탭이 이것을 쓴다 |
| `GET /experts` | admin | 담당자 명단 (`domain`, `include_inactive`) |
| `POST /experts` | admin | `{domain_key, principal_name}` 등록(비활성이면 재활성) |
| `DELETE /experts?domain_key=&principal_name=` | admin | 비활성화(이력 유지) |
| `POST /generate?dry_run=&llm=&llm_broader=&retry_llm=` | admin | 제안기 실행. `dry_run=true`는 저장 없이 같은 보고서만 반환(**LLM을 호출하지 않는다**). `llm=false`는 이번 실행만 규칙 전용(분야·상하위 LLM 단계 모두 끔; 생략·`true`는 `ONTOLOGY_LLM_ENABLED`를 따른다). `llm_broader=false`는 LLM 상하위 단계만 끈다(`true`는 `ONTOLOGY_LLM_BROADER_ENABLED`를 못 켠다). `retry_llm=true`는 이미 물어본 컴포넌트도 다시 묻는다(두 LLM 단계 모두). LLM 제안기가 구성된 경우에만 응답에 `llm` 객체가 추가되고, 상하위 단계가 구성된 경우에만 그 안에 `broader` 하위 객체가 붙는다 |

`/proposals/{id}/context`의 `limit`: 정수가 아니면(`abc`) **422**(pydantic, `detail`은 목록), 정수지만 1..5 밖이거나 bool이면 **400**(서비스 검증, `detail`은 문자열). 본문·쿼리의 형식 위반은 422, 서비스가 값을 검증해 거부하면 400이다.

### 사람 제안 검증 (PR 5, 동작 변경)

`POST /proposals`(와 `correct`의 교체 제안)는 다음을 서버에서 검증하고 어기면 **400**과 한국어 메시지를 돌려준다. 이전에는 임의 문자열이 그대로 큐에 들어갔다.

- `subject`는 `lexicon_terms.canonical`에 **정확히** 있어야 한다(대소문자 구분; NFD 입력은 NFC로 맞춰 사전의 철자로 저장).
- `component_broader`의 `value`(상위)도 `lexicon_terms`에 있어야 하고 `subject`와 달라야 한다.
- `component_domain`은 `value == domain_key`, `domain_key`는 **활성** 분야여야 한다.
- 같은 `(kind, subject, value)`의 열린(`proposed`·`confirmed`) 제안이 있으면 409.
- 이미 운영 DB에 들어 있는 사전 밖 이름의 제안은 그대로 남는다(이 검증은 새로 만드는 제안에만 적용). 테스트에서 사람 제안을 임의 이름으로 만들던 곳은 `lexicon_terms`를 먼저 시드하도록 고쳤다.

### 바로잡기 (`POST /proposals/{id}/correct`)

전문가가 오분류를 발견했을 때 "반려(또는 철회) + 새 제안"을 두 번 하지 않고 한 번에 한다.

- **권한:** 기존(OLD) 제안의 분야 담당자만. `senior`+ 역할, 해당 분야 명단, 인증 꺼짐이면 `decided_by` 필수 — 판정·철회와 같은 `authorize_domain_action` 흐름이고 nonce와 판정은 같은 행위자 이름에 묶인다(관리자 대행도 `ONTOLOGY_ADMIN_OVERRIDE`가 켜져 있을 때만).
- **한 트랜잭션:** (1) nonce 소비, (2) 기존 제안이 `proposed`면 `reject`, `confirmed`면 `revoke`(판정 행 추가, 사유 = 본문 `rationale`), (3) 교체 제안 생성. 하나라도 실패하면 전부 롤백된다(nonce도 소모되지 않는다 — 같은 nonce로 다시 시도할 수 있다).
- **교체 제안:** `proposer_kind=human`, 상태 `proposed`, `domain_key = new_domain_key`, `proposer_detail = {"by": 행위자, "corrects": 기존 id}`, `evidence = {"corrects": 기존 id, "correction_reason": 사유}`. **자동 확정은 없다.** 교체 제안은 `new_domain_key` 분야 담당자만 확정한다(다른 분야로 이관하면 기존 분야 전문가는 그 제안의 nonce조차 받지 못한다 → 403).
- **허용 값:** `component_domain`은 `new_value == new_domain_key`(활성 분야). `component_broader`는 `new_value`가 `lexicon_terms`에 있고 subject와 다르며 `new_domain_key`가 활성 분야(같은 분야 안의 상위 교체뿐 아니라 다른 분야로 이관도 가능). 상위 교체가 사이클을 만들 수 있는 경우는 확정 시점의 기존 사이클 검사가 거른다.
- **오류:** 400 입력·사전에 없는 컴포넌트·비활성/없는 분야·사유 누락, 403 nonce 불량/만료/타인 것/비담당자, 404 없는 제안, 409 기존 제안이 이미 닫힘(rejected·revoked·superseded), 교체 제안이 다른 열린 제안과 중복, 또는 **`new_domain_key`에 활성 담당자가 없음**(`분야 'X'에는 활성 담당자가 없습니다. 먼저 담당자를 등록한 뒤 바로잡으세요`) — 어느 경우든 **기존 제안은 그대로**이고 nonce도 소모되지 않으므로 담당자 등록 후 같은 nonce(60초 안)로 다시 시도할 수 있다. 같은 값 422가 중복 409보다 먼저 판정된다, 422 교체 값이 기존 값과 같음(수정 확정이었다면 최종 값 기준).
- **그래프:** 확정 제안을 바로잡으면 기존은 `revoked`가 되어 확정 상태(`GET /confirmed`)에서 빠진다. 교체 제안이 확정되기 전까지 그 컴포넌트의 분야/상위는 비어 있다(투영 규칙은 변경 없음, 기존 철회와 동일).
- **같은 값을 이전에 반려한 적이 있어도** 교체 제안은 만들 수 있다(사람이 명시적으로 요청한 것이므로 생성기의 "반려한 지문은 다시 제안하지 않는다" 규칙을 적용하지 않는다).

오류: 400 서비스 검증(빈/NUL/제어문자/너무 긴 값, 필수 누락, 잘못된 쿼리 값), 401 인증 필요,
403 담당자 아님·담당자 미등록 분야·nonce 불량·역할 부족, 404 없음(또는 기능 꺼짐),
409 이미 판정됨·전이 불가·중복 제안, 422 사이클·잘못된 수정, 그리고 **요청 본문/쿼리의 스키마 위반**(pydantic: 본문 필드 길이 초과, `limit>500` 등 — 이 경우 `detail`은 문자열이 아니라 목록).
nonce와 판정은 **같은 행위자 이름**으로 묶인다(인증 켜짐이면 `principal.name`, 꺼짐이면 자기 신고한 `decided_by`).

## 운영 절차

1. 배포 후 `api` 재시작(마이그레이션 적용), `ONTOLOGY_REVIEW_ENABLED=true`.
2. **담당자 등록**: `python -m app.ontology_review.cli experts add Database "홍길동" --by 관리자` (또는 `POST /experts`).
   담당자가 없는 분야는 확정할 수 없다. `GET /metrics`의 `domains_without_experts`로 확인한다.
3. **제안 생성**: `python -m app.ontology_review.cli generate --dry-run`으로 건수를 먼저 보고, `generate`로 저장한다(재실행해도 중복 없음, 반려된 동일 근거는 재제안하지 않음).
4. **확정**: 담당자가 `ontology.html`에서 큐를 보고 판정한다(아래 "화면" 절). API로 직접 할 때는 `GET /proposals?domain=…&sort=mentions` → nonce 발급 → 판정.
5. 롤백: 플래그를 끄면 API가 멈춘다. 테이블과 이력은 그대로 둔다.

CLI는 `apps/api`에서 실행한다: `python -m app.ontology_review.cli {generate [--dry-run] [--no-llm|--llm] [--no-llm-broader] [--retry-llm] | experts add <domain> <name> [--by NAME] | experts remove <domain> <name> | experts list [<domain>] | project [--dry-run] [--yes] [--allow-large-removal] | verify [--strict]}`.
종료 코드 0 성공, 1 오류(`OntologyError`·투영 오류, 메시지는 stderr), 2 사용법 오류 **또는 `project`에 `--yes`가 없음**(계획만 출력, 쓰지 않음), 3 투영 락 사용 중(아무것도 쓰지 않음), 4 투영 비활성(`ONTOLOGY_PROJECT_ENABLED` 꺼짐), 5 제거 가드(아래, 아무것도 쓰지 않음).

## 그래프 투영 (PR 4)

확정된 사실을 Neo4j에 반영하는 **멱등** 작업이다. Postgres의 현재 확정 상태(`status='confirmed'`, 값은 `COALESCE(current_value, value)` — 철회·대체·반려·제안 중은 제외)가 단일 출처이고, 그래프의 `tag='CONFIRMED'` 관계와 비교해 **차이만** 적용한다.

| 투영 대상 | 의미 |
|---|---|
| `(:Component)-[:IN_DOMAIN {tag:'CONFIRMED'}]->(:Domain)` | 컴포넌트의 분야(다중 값 가능) |
| `(:Component)-[:BROADER {tag:'CONFIRMED'}]->(:Component)` | (하위)→(상위). 하위당 하나. 상위가 바뀌면 같은 트랜잭션에서 이전 엣지를 지우고 새 엣지를 만든다 |
| `(:Domain {key,label,sort_order,active})` | `ontology_domains`에서 MERGE(Postgres 값과 다를 때만 갱신). `Domain.key` 고유 제약(`CREATE CONSTRAINT IF NOT EXISTS`)을 첫 쓰기 실행에서 보장한다 |

생성된 엣지의 속성은 `tag`, `proposal_id`, `projected_at`(ISO)뿐이다. 이미 있는 엣지는 갱신하지 않는다(그래서 같은 사실을 철회 후 다시 확정해 `proposal_id`만 달라져도 엣지는 그대로다).

**안전 규칙**
- `tag='CONFIRMED'`가 아닌 관계는 읽지도 지우지도 않는다(모든 DELETE는 `WHERE r.tag = 'CONFIRMED'`). 노드는 절대 지우지 않는다. 롤백으로 Domain 노드를 남겨 두어도 무해하다.
- `Component`는 **MATCH만** 한다. 그래프에 없는 컴포넌트(하위든 상위든)의 사실은 건너뛰고 `skipped_missing_component`(엣지 수)와 `missing_components`(이름 목록)로 보고한다 — 고아 노드를 만들지 않는다. 문서 sync가 해당 Component를 만든 뒤 다시 실행하면 투영된다.
- 상위(BROADER)에서 사이클(자기 참조 포함)에 속한 하위, 한 하위에 확정 상위가 둘인 경우, `ontology_domains`에 없는 분야 값은 건너뛰고 보고한다(Postgres가 이미 막는 경우이며 방어선이다).
- 값은 모두 쿼리 파라미터이고 라벨·관계 이름은 코드의 고정 문자열이다(`test_ontology_code_consistency.py`가 투영기의 Cypher에서 쓰인 라벨·관계가 스키마에 선언돼 있는지, f-string 보간이 없는지 검사한다).
- 쓰기는 Neo4j 트랜잭션 하나다. 중간에 실패하면 전부 롤백된다. 트랜잭션 시간 제한은 60초(`_TIMEOUT_S`)다: 시간이 넘으면 깨끗이 롤백되고 종료 코드 1이다. 엣지가 아주 많은 Domain(수만 건 이상의 `IN_DOMAIN`)을 한 번에 투영·제거하면 이 제한에 걸릴 수 있다 — 현재 규모(수백 컴포넌트)에서는 문제없고, 걸리면 롤백 후 오류 메시지가 나오므로 부분 적용은 없다.
- **제거 가드**: 그래프에 `CONFIRMED` 엣지가 있는데 (a) 확정 집합이 비어 있거나 (b) 제거 건수가 `REMOVAL_FLOOR`(10)를 넘고 동시에 기존 엣지의 `REMOVAL_FRACTION`(50%)보다 많으면, `project`는 쓰기 전에 `제거 N건 / 기존 M건 — Postgres 읽기가 비었거나 잘못된 DB일 수 있습니다…`로 중단하고 종료 코드 5를 낸다(`--allow-large-removal`로만 통과). 제거 수가 정확히 10이거나 정확히 50%면 막지 않는다. 가드는 제거에만 적용되고 추가는 막지 않는다. 합법적으로 **마지막 확정 사실을 철회**한 경우에도 `--allow-large-removal`이 필요하다. `--dry-run`은 중단하지 않고 같은 경고와 "실행하면 exit 5"를 출력한다.
- 이름 매칭은 **정확한 문자열 일치**다(대소문자·유니코드 정규화(NFC) 차이도 다른 이름). Postgres의 subject가 `Component.canonical_name`과 대소문자나 NFC만 달라도 `skipped_missing_component`로 건너뛰고 엣지·노드를 만들지 않는다. 문서 sync가 쓰는 정규 이름과 `lexicon_terms.canonical`이 같은 문자열이어야 한다.
- 쓰기 실행은 `sync_cli`와 **같은 Postgres advisory lock**(`_ADVISORY_LOCK_KEY`)을 non-blocking으로 잡는다. 이미 잡혀 있으면(그래프 sync 진행 중 등) 아무것도 쓰지 않고 종료 코드 3으로 끝난다 — 나중에 다시 실행한다. 락은 항상 해제한다.
- 두 관계는 어떤 sync 경로도 소유하지 않아(`_replace_owned_edges_tx`는 Document/FailureBucket만 지움) sync가 지우지 않는다. 전체 재백필로 그래프가 비워지면 `project`를 다시 실행하면 복구된다.

**실행** (api 컨테이너 안, `app.ontology_review`가 마운트된 `apps/api/app`에 있으므로 코드 배포 후 바로 쓸 수 있다)

```bash
cd ~/citec-kb
docker compose exec -T api python -m app.ontology_review.cli project --dry-run   # 읽기 전용, 플래그 불필요
docker compose exec -T api python -m app.ontology_review.cli verify              # 읽기 전용, 플래그 불필요
# ONTOLOGY_PROJECT_ENABLED=true 로 api 컨테이너를 재생성한 뒤에만:
docker compose exec -T api python -m app.ontology_review.cli project              # 대상·계획을 출력하고 exit 2 (쓰지 않음)
docker compose exec -T api python -m app.ontology_review.cli project --yes        # 실제 쓰기
docker compose exec -T api python -m app.ontology_review.cli project --yes --allow-large-removal   # 대량 제거 의도 시
```

Neo4j 접속은 `NEO4J_URI`/`NEO4J_USERNAME`/`NEO4J_PASSWORD`(컨테이너에 이미 있음)를 쓴다. **경고: `app.settings`의 `NEO4J_URI` 기본값은 `bolt://localhost:8579`(개발 Neo4j)다.** 호스트에서 직접 돌리면 환경변수 없이도 개발 그래프에 쓸 수 있다. 그래서 모든 `project`/`verify` 실행은 맨 위에 대상을 `neo4j: host:port`, `postgres: host:port/dbname`으로 출력한다(자격 증명·쿼리 문자열은 절대 출력하지 않음, 포트가 없으면 Neo4j 7687·Postgres 5432). **쓰기는 `--yes`가 있어야만** 하고, 없으면 대상과 계획(`plan: added=… removed=… …`)만 출력하고 종료 코드 2로 끝난다 — 대상이 의도한 곳인지 확인한 뒤 `--yes`를 붙인다.

**환경변수 반영**: `docker-compose.yml`의 `api`는 `env_file: .env`와 `environment:`로 환경을 받는다. 컨테이너의 환경은 **생성 시점**에 고정되므로 `.env`에서 `ONTOLOGY_PROJECT_ENABLED`를 바꾼 뒤 `docker compose restart api`만 하면 새 값이 반영되지 않는다. `docker compose up -d api`로 컨테이너를 재생성해야 하고(`docker compose exec`는 그 컨테이너의 환경을 쓴다), 적용되었는지 `docker compose exec -T api printenv ONTOLOGY_PROJECT_ENABLED`로 확인한다.
출력 예: `added=4 removed=1 unchanged=10 domains_merged=0 skipped_missing_component=2 skipped_unknown_domain=0 skipped_cycle=0 skipped_conflict=0` 뒤에 건너뛴 이름이 `  missing_component<TAB>이름` 줄로 이어진다. 두 번째 실행은 `added=0 removed=0`이어야 한다.

**`verify`** — Postgres 확정 집합과 그래프의 `CONFIRMED` 관계를 비교한다(읽기 전용 세션, 쓰기 없음). `missing_in_graph`(확정인데 그래프에 없음), `extra_in_graph`(그래프에 있는데 확정이 아님·중복 복사본), `unprojectable`(확정이지만 Component 노드가 없어 투영할 수 없음 — 보고만 하고 `ok`에는 영향이 없다), `unprojectable_invalid`(확정이지만 무효라 건너뛴 행: `cycle`/`conflict`/`unknown_domain`, 건수는 전체, 목록은 최대 20건이며 사유 포함)을 출력한다. 불일치가 있어도 종료 코드는 0이고 `--strict`를 주면 `ok`가 거짓이거나 `unprojectable_invalid`가 0보다 클 때 1이다.

**롤백** — 플래그를 끄면 더 이상 쓰지 않는다. 이미 투영된 엣지를 지우려면 먼저 건수를 확인한다.

```cypher
MATCH ()-[r:IN_DOMAIN|BROADER {tag:'CONFIRMED'}]->() RETURN type(r), count(r);
// 확인 후
MATCH ()-[r:IN_DOMAIN|BROADER {tag:'CONFIRMED'}]->() DELETE r;
```

Domain 노드는 남겨도 된다. 이후 `project`를 다시 실행하면 확정 상태대로 복구된다.

**실패 양상**: 종료 코드 5(제거 가드 — Postgres 연결 DB가 맞는지 대상 출력을 확인하고, 의도한 제거면 `--allow-large-removal`), 4(플래그 꺼짐 — 의도된 거부), 3(락 사용 중 — 다음 주기에 재실행), 2(`--yes` 없음 — 계획만 출력), 1(Neo4j/Postgres 연결 오류, `neo4j` 패키지 없음 등 — 메시지는 stderr, 아무것도 부분 적용되지 않음). `skipped_missing_component`가 계속 크면 해당 컴포넌트가 아직 문서 sync로 그래프에 생성되지 않았다는 뜻이다.

## 화면

- **`/ontology.html` (전문가용, 내비 "온톨로지 확정")** — 분야 탭(`GET /domains` + `GET /metrics`의 대기 건수 배지, 담당자 없는 분야는 ⚠). 기본 탭과 ★는 `GET /experts/mine`으로 확인한 내 담당 분야(인증 꺼짐이면 저장된 이름, 이름을 바꾸면 다시 조회), 없거나 조회에 실패하면 대기 건이 있는 첫 분야. 401이면 오류 옆에 `/login.html` 링크가 붙는다. 담당자 없는 분야는 상단 경고를 띄우고 그 분야의 판정 버튼을 끈다.
  - **검수 대기**: 문서 언급순 큐(30건씩, "더 보기"). 카드에 제안(`subject → 분야 X` / `subject ⊂ 상위 X`), 제안자 배지(규칙/LLM/사람, 신뢰도), 근거(맞은 키워드, `문서 언급 n` — 상한이면 `≥ n (상한)`, 포함 관계·주 분야). "근거 문서·이력"을 펼치면 `GET /proposals/{id}/context`로 문서 3건(제목은 `doc.html` 링크, 발췌 포함)을 지연 로드한다.
  - **확정 / 반려 / 수정**: 카드 안 인라인 입력(브라우저 대화상자 없음). 반려·수정·철회는 사유 필수, 수정은 `component_broader`에서만이며 같은 분야에서 제안 중·확정된 컴포넌트 중 자신과 원래 값을 뺀 후보를 고른다. `Enter` 제출(한글 입력 중 제외), `Esc` 취소.
  - 흐름: `GET /proposals/{id}/nonce?decided_by=` → `POST …/verdict`. 인증이 꺼져 있으면 "내 이름"이 필수(자기 신고, `localStorage` `citec_decider`에 저장 — `decision.html`과 공유)이고 nonce와 판정에 **같은 이름**을 보낸다. 인증이 켜져 있으면 이름 입력이 숨겨지고 서버가 토큰의 name을 쓴다.
  - 오류: 403(비담당자 / 담당자 미등록 / nonce 만료) · 409(이미 판정됨 → 목록 새로고침) · 422(사이클 등) · 400 · pydantic 목록 `detail`을 한국어로 보여 준다. 정확히 `ontology review disabled`(404)이면 "기능이 꺼져 있습니다(ONTOLOGY_REVIEW_ENABLED)" 패널만 보인다.
  - **필터(PR 5):** 목록 위의 "종류"(전체/분야 소속/상위 컴포넌트), "제안자"(전체/규칙/LLM/사람), "컴포넌트 이름"(부분 일치 검색, 입력 후 0.3초 뒤 적용·Enter 즉시·Esc로 지움) — 분야 탭과 "검수 대기/확정됨" 보기와 함께 적용된다. 필터는 화면 메모리에만 있고(새로고침하면 초기화) 탭의 대기 건수 배지는 필터와 무관하다. 필터가 켜져 있으면 요약에 표시되고 "필터 해제" 버튼이 나온다.
  - **새 제안(PR 5):** "+ 새 제안" 버튼 → 종류 선택 → 컴포넌트 검색(이름 일부를 치면 0.25초 뒤 목록이 뜬다; ↑/↓ + Enter 또는 클릭으로 **목록에서 골라야** 한다. 사전에 없는 이름은 제안할 수 없다) → 값(분야 소속이면 분야 선택, 상위 컴포넌트면 상위 컴포넌트 검색·선택과 "검수 분야" 선택) → 사유(필수) → "제안 등록". 성공하면 어느 분야 담당자의 대기열로 갔는지 알려 준다. 제안자가 확정을 대신하지 않는다. 인증이 꺼져 있으면 "내 이름"이 제안자로 기록되고, 켜져 있으면 토큰 이름이다. 오류(400 사전에 없음·잘못된 값, 403 author 미만 역할, 409 같은 제안이 이미 있음)는 한국어로 표시된다.
  - **바로잡기(PR 5):** 대기·확정됨 모든 카드의 "바로잡기" 버튼. 분야 카드는 올바른 분야를 고르고, 상위 카드는 올바른 상위 컴포넌트를 검색해 고른다(다른 분야로 옮길 때는 "검수 분야"도 바꾼다; 담당자가 없는 분야는 "(담당자 없음)"으로 표시되고 선택할 수 없다). 사유 필수. 실행하면 기존 카드는 목록에서 사라지고(대기였으면 반려, 확정이었으면 철회) 토스트가 교체 제안이 어느 분야 담당 전문가에게 갔는지 알려 준다. 교체 제안은 해당 분야 전문가가 따로 확정해야 한다. 교체 제안 카드에는 "교정: 기존 제안 대체" 배지가 붙고, 펼치면 교정 이력(기존 제안의 값·상태·누가 어떻게 처리했는지)과 교정 사유를 보여 준다. 같은 교체 제안이 이미 열려 있으면 409로 알려 주고 기존 제안은 그대로다.
  - **확정됨**: 분야의 확정 목록. 펼치면 판정 이력(판정자, `자기 신고`(auth_via=anonymous), `관리자 대행`, 사유)과 근거 문서. 이 확정이 대체한 이전 상위(`superseded_by`가 이 제안을 가리키는 제안)를 표시하고, **철회**(사유 필수)는 "대체된 이전 상위는 복원되지 않는다"는 안내를 띄운다.
- **`/admin.html` › 지식 관리 › "온톨로지 확정" 탭(관리자)** — 분야별 상태 건수·담당자 수(담당자 없는 분야는 빨간 경고), 담당자 명단(추가 / 비활성화는 두 번 눌러 확인 / 비활성 포함 보기), 제안 생성("미리보기(dry-run)"와 "생성", 보고서 표시). 기능이 꺼져 있으면 안내 문구를 보인다.
- 화면 코드는 DOM API(`textContent`)와 `esc()`만 사용한다. 컴포넌트·문서 제목·사유 등 모든 값은 텍스트로 렌더링된다.

## LLM 제안기

규칙 제안기는 분류 체계 키워드에 없는 컴포넌트(Redis, Kafka, F5, 3PAR, Cisco 등)에 분야를 제안하지 못한다. LLM 제안기는 **규칙이 분야를 하나도 못 맞춘 컴포넌트에 한해** 분야 후보를 추가로 제안한다. 코드: `app/ontology_review/llm_proposer.py`.

**실행**

```bash
# 평소(ONTOLOGY_LLM_ENABLED=true): 규칙 + LLM
python -m app.ontology_review.cli generate
# 이번 실행만 규칙 전용 / LLM 없이 건수만 보기
python -m app.ontology_review.cli generate --no-llm
python -m app.ontology_review.cli generate --dry-run     # LLM 호출 없음
curl -X POST ".../v1/ontology/generate?llm=false" -H "X-API-Key: <admin>"
```

**동작과 안전장치**
- LLM 제안은 `proposer_kind='llm'`이고 분야 단계는 `kind='component_domain'`, 상하위 단계(아래 "LLM 상하위 제안기")는 `kind='component_broader'`인 **제안일 뿐**이다. 상태는 `proposed`이고 자동 확정은 없으며 담당자가 사람 눈으로 확정/반려한다. `confidence`는 모델의 자기 보고값이라 참고용이다. `proposer_detail`에 `{model, prompt_version}`, `evidence`에 `{rule: "llm_domain_classification", model, prompt_version, reason?}`(`reason`은 평문 200자 이내, 선택)가 저장된다.
- **닫힌 집합**: 프롬프트에 허용 분야 키 목록(`성능` 제외, 코드의 분류 체계에서 가져옴)을 주고 JSON 배열 `[{"component","domain"(키 또는 null),"confidence"(0..1)}]`만 요구한다. 응답은 엄격히 검증한다: 보낸 컴포넌트 이름과 정확히 일치(NFC)해야 하고, 분야는 허용 키 중 하나여야 하며(null·목록 밖은 버림), `confidence`는 0..1의 숫자여야 한다(아니면 그 항목 버림), 중복은 버리고 추가 키는 무시한다. JSON이 깨졌거나 배열이 아니면 그 배치를 건너뛰고 `batches_failed`로 센다. **모델 출력으로 컴포넌트나 분야가 새로 생기는 경로는 없다.**
- **프롬프트 주입 방어**: 컴포넌트 이름·변형어는 데이터로 취급한다. 사용자 메시지의 `BEGIN_DATA`/`END_DATA` 사이 한 줄 JSON에만 넣고(꺾쇠, 백틱, `&`, 줄바꿈 계열 문자는 `\uXXXX`로 이스케이프), 시스템 프롬프트는 데이터와 무관하게 고정이다. 이름에 지시문이 들어 있어도 출력 검증 때문에 목록 밖 값은 저장되지 않는다. 200자 초과 정규 이름은 보내지 않고(`skipped_oversized`), 변형어는 최대 8개·각 200자 이내만 보낸다.
- **비용 상한**: 온도 0, 배치당 `ONTOLOGY_LLM_BATCH_SIZE`개, 실행당 호출 `ONTOLOGY_LLM_MAX_CALLS`회, 전체 `ONTOLOGY_LLM_DEADLINE_SECONDS`초. 컴포넌트는 이름순으로 처리하고, 상한이나 시간 제한에 걸리면 나머지는 처리하지 않고 `truncated=true`로 보고한다.
- **물어본 기록(`ontology_llm_asks`, 마이그레이션 0028)**: 컴포넌트의 답이 **처리되면**(유효한 분야 → `proposed`, 모델이 `null` → `null`, 항목이 무효·목록 밖 → `discarded`) `(subject, prompt_version)`로 기록하고, 같은 `prompt_version`에서는 다시 묻지 않는다(`skipped_already_asked`). 따라서 상한에 걸려 잘린 실행도 다음 실행이 **아직 안 물어본 컴포넌트부터 이어서** 진행하고, 반려됐거나 모델이 분야를 못 정한 컴포넌트가 매번 호출을 소모하지 않는다. 실패한 배치(예외·깨진 JSON·`LLMUnavailable`)의 컴포넌트와 모델이 응답에서 빠뜨린 컴포넌트는 기록하지 않으므로 다음 실행에서 다시 시도한다. 이미 열린(proposed/confirmed) 분야 제안이 있는 컴포넌트도 묻지 않는다(`excluded`). **다시 묻는 방법**: `generate --retry-llm` / `POST /generate?retry_llm=true`(기록을 무시; 열린 제안이 있는 컴포넌트는 여전히 제외), 또는 프롬프트를 바꾸고 `PROMPT_VERSION`을 올리면 의도적으로 전부 다시 묻는다. dry-run은 기록을 쓰지 않는다. 기록은 제안 저장과 같은 트랜잭션에서 쓰이므로 저장이 롤백되면 같이 사라진다.
- **반려 후 재제안 방지**: LLM 제안의 지문은 `(kind, subject, value)`와 고정 근거 `{rule: "llm_domain_classification"}`로만 계산한다. 신뢰도·`reason`·모델·프롬프트 버전이 바뀌어도 반려된 제안이 되살아나지 않는다(모델을 바꿔도 마찬가지). 같은 컴포넌트에 **다른** 분야를 제안하면 새 제안이다.
- **dry-run은 LLM을 호출하지 않는다.** 건수는 규칙 제안만 반영하고 보고서에 `llm: {"skipped_dry_run": true}`가 나온다. LLM 제안 건수를 미리 보는 방법은 없다(비용 때문).
- **실패 동작**: 키·크레딧이 없거나 인증/결제 오류(`HTTP 401/402/403`, Fabrix `responseCode=401/402/403`, 또는 credit·quota·unauthorized·forbidden 등의 문구)면 `LLMUnavailable`로 LLM 단계만 즉시 중단하고(`unavailable=true`) 이미 얻은 결과와 규칙 제안은 그대로 저장한다. 그 밖의 호출 오류(타임아웃, 429, 5xx 등)나 깨진 응답은 그 배치만 건너뛰고(`batches_failed`) 다음 배치를 계속하되, **연속 3개 배치가 실패하면 LLM 단계를 중단**한다(`aborted_after_failures=true`, 남은 배치가 있으면 `truncated`). 응답이 아닌 예외는 `Exception` 단위로 잡으므로 호출 계층의 일반적 예외는 위처럼 처리되지만, 프로세스 종료·`KeyboardInterrupt` 같은 `BaseException`과 DB 오류(예: 저장 단계의 동시 생성 충돌은 `OntologyError` 409)는 잡지 않는다. 규칙 제안은 LLM 단계의 실패와 무관하게 저장된다.
- **긴 실행과 DB 연결**: LLM 호출은 **DB 트랜잭션·advisory lock 밖에서** 한다(읽기 → LLM 호출 → 쓰기 순서). 이는 CLI와 API 진입점에서 성립한다(호출 전에 DB 세션을 쓰지 않는다). `generate_proposals`를 직접 부르는 호출자가 이미 그 세션으로 쿼리했다면 그 연결은 호출 동안 계속 잡혀 있다. 쓰기 단계에서 열린 중복·반려 지문을 다시 검사하므로, 그 사이 다른 실행이 같은 제안을 만들어도 중복으로 건너뛸 뿐 오류가 되지 않는다.
- **비용이 반복되는 경우**: 쓰기 단계가 실패하거나 롤백되면 이미 지불한 호출의 결과(제안과 물어본 기록)가 사라지므로 다음 실행이 같은 호출을 다시 하고 다시 과금된다. 동시에 두 실행을 돌리면 호출은 DB 락 밖에서 일어나므로 **둘 다 호출 비용을 낸다**(쓰기는 advisory lock으로 직렬화되어 중복 제안은 만들어지지 않는다). 동시 실행은 피한다.
- **최대 소요 시간**: 최악의 경우 `ONTOLOGY_LLM_DEADLINE_SECONDS` + 진행 중이던 호출 1회다. 어댑터의 호출 타임아웃은 120초이지만 httpx의 단계별(연결/읽기 등) 시간 제한이라 호출 전체의 상한이 아니다. 기본값 300이면 API 프록시 제한(600초) 안에 들어오지만 3600에 가까운 값은 그렇지 않다. LLM 단계는 느릴 수 있으므로(호출 수 × 모델 지연) **긴 실행은 CLI(`python -m app.ontology_review.cli generate`)로 한다.** API로 실행하면 프록시가 요청을 끊어도 서버의 작업은 계속될 수 있다.
- **무효한 분야 제안도 "물어봄"으로 기록된다**: LLM이 비활성·미등록 분야를 골라 `skipped_unknown_domain`이 되거나 열린 중복·반려 지문으로 건너뛴 컴포넌트도 처리된 답으로 기록되어 같은 `prompt_version`에서는 다시 묻지 않는다(같은 프롬프트는 같은 답을 낼 가능성이 높아 호출만 낭비하기 때문). 분야를 다시 활성화한 뒤 다시 받으려면 `--retry-llm`을 쓴다.
- 기존 호출 경로를 그대로 감싼다: `app/llm_chat.py::chat_complete`(RAG와 같은 동기 호출). 백엔드는 `Settings.llm_backend`가 정한다: `COMPANY_*` Fabrix 설정이 모두 있으면 Fabrix, 아니면 `OPENROUTER_API_KEY`가 있으면 OpenRouter, 둘 다 없으면 없음. 기록되는 모델 id는 OpenRouter이면 `config/models.json` 프로필의 `openrouter_id`(`Settings.openrouter_model_id`), Fabrix이면 `COMPANY_MODEL_ID`다.

**보고서(`generate` 출력/응답의 `llm`)**: `calls`, `batches_failed`, `discarded_items`(검증 탈락 항목), `no_domain`(모델이 null로 답함), `truncated`, `deadline_reached`, `aborted_after_failures`, `unavailable`, `excluded`(이미 열린 제안이 있어 건너뜀), `skipped_already_asked`(이미 물어봄), `skipped_oversized`, `skipped_collision`(NFC로 같아지는 이름 중 첫 번째만 보냄), `proposed`. LLM 제안기가 구성되지 않았으면 `llm` 항목 자체가 없다(기존 응답과 동일).

**데이터와 비용 주의**
- LLM 제공자에게 전송되는 것은 **컴포넌트 정규 이름과 변형어뿐**이다(문서 본문, 사용자, 티켓 등은 보내지 않는다). 프롬프트와 응답은 저장하지 않는다.
- 호출은 설정한 백엔드(OpenRouter 또는 사내 Fabrix)의 과금 대상이다. 처음에는 `ONTOLOGY_LLM_MAX_CALLS`를 작게 두고 결과 품질을 검수 큐에서 확인한 뒤 올린다.
- **검증 범위: LLM 경로는 가짜 클라이언트로만 검증했다.** 실제 모델 호출은 개발 중 한 번도 하지 않았다(자동 테스트·스모크 모두). 따라서 실제 모델의 응답 형식 준수율, 분야 정확도, 과금·지연은 운영에서 처음 관찰된다. 켜기 전 **CLI로** `docker compose exec -T -e ONTOLOGY_LLM_ENABLED=true -e ONTOLOGY_LLM_MAX_CALLS=1 api python -m app.ontology_review.cli generate`를 한 번 돌려 `llm.batches_failed`/`discarded_items`를 확인하는 것을 권한다(API가 아니라 CLI: 시간 제한·로그를 직접 볼 수 있다).

## 별칭 인식 상위 규칙 (PR 6)

규칙 제안기의 이름 포함 규칙(`name_containment`)은 상위 **후보 컴포넌트의 변형어(variants)도 별칭으로** 본다. 예: `SKE_K8S`는 정규 이름 `Kubernetes`가 아니라 그 변형어 `k8s`를 가진 컴포넌트 아래로 제안된다(근거 `matched_alias: "k8s"`).

- **정규 이름 우선**: 정규 이름으로 맞는 상위 후보가 하나라도 있으면 별칭은 **전혀 보지 않는다**(별칭이 더 길어도 정규 이름이 이긴다). 별칭은 정규 이름 후보가 없는 컴포넌트에만 쓰이므로, 이 규칙 이전에 상위가 있던 컴포넌트는 정확히 같은 상위를 받는다(`SKE_K8S`처럼 이전에 상위가 없던 컴포넌트에만 새 링크가 생긴다). 별칭끼리는 토큰 수 → 글자 수 → casefold 이름 순이다.
- **경쟁하는 상위 금지**: 규칙·별칭·LLM 어느 쪽이든, `component_broader` 제안이 이미 열려(`proposed`) 있거나 확정(`confirmed`)된 컴포넌트에는 **값이 달라도** 새 상위 제안을 만들지 않는다(`skipped_duplicate`로 집계). 이전 구현은 같은 값만 중복으로 막았으므로 이것은 새 안전장치다: 확정을 대체하는(supersede) 두 번째 상위가 생기지 않는다. 반려·철회·대체된 제안은 열린 제안이 아니므로 막지 않는다. 한 실행 안에서도 한 컴포넌트에 첫 상위 제안만 남는다.
- 유지되는 규칙: 토큰 단위 연속 포함(부분 문자열 아님), 별칭 토큰 수 < 하위 토큰 수, **하위의 주 분야**를 후보가 가질 것, 가장 긴 일치(토큰 수 → 글자 수 → casefold 이름) 우선, 자기 자신 제외, 입력 순서와 무관한 결정적 결과. 하위 컴포넌트 **자신의 변형어는 상위를 찾는 데 쓰지 않는다**(정규 이름 기준).
- 후보가 정규 이름과 별칭 양쪽으로 맞아도 한 번만 센다(정규 이름 우선, `matched_alias`는 정규 이름).
- **별칭 안전장치**(변형어에만 적용, 정규 이름은 그대로): ① 글자·숫자가 ASCII 3자 미만(`go`, `db`, `fs`, `rx`)이거나 숫자뿐이면 무시(한글 등은 2자 이상), ② 같은 토큰을 **다른 컴포넌트도** 정규 이름이나 변형어로 가지면(모호) 무시, ③ (정규 이름 우선과 별개로) 변형어 별칭은 후보의 **정규 이름 토큰 수가 하위보다 적을 때만** 인정한다(링크가 항상 더 짧은 쪽으로만 이어져 별칭으로도 사이클이 생기지 않는다).
- **지문은 이전과 같다.** `evidence`에 `matched_alias`(NFC·공백 정리한 문자열)가 추가됐지만 지문은 예전 근거 `{rule, contained, primary_domain}`으로만 계산(`fingerprint_evidence`)하므로 이 규칙 도입 전에 반려된 제안은 그대로 반려로 남고(재제안 없음), 열린 제안은 (kind, subject, value) 중복으로 건너뛴다. 별칭 때문에 값이 달라진 제안은 새 (kind, subject, value)이므로 새 제안이다.
- 현실적 57개 컴포넌트 세트(검수용)에서 이전 상위가 있던 28개는 모두 같은 상위를 유지하고, 상위가 없던 6개(`K8s Node NotReady`, `Postgres Vacuum Bloat`, `kube Pod CrashLoopBackOff`, `vSphere DRS Rule Conflict`, `vSphere HA Admission Control`, `리눅스 커널 패닉`)에만 새 링크가 생겼다(회귀 테스트가 이를 고정한다).
- 개발 시드(`data/seeds/lexicon/core.json`, 75개): 상위 제안 **2건 → 3건**. 새 링크는 `SKE_K8S → Kubernetes`(별칭 `k8s`) 하나이며 의심 사례는 없었다. 안전장치는 이 시드에서는 결과를 바꾸지 않는다(시드 변형어에 충돌하는 짧은 별칭이 없음); 단위 테스트가 충돌·짧은 별칭 사례를 검증한다. 운영 렉시콘은 더 커서 건수가 달라질 수 있으니 `generate --dry-run`으로 먼저 건수를 본다.

## LLM 상하위 제안기 (PR 6)

분야가 **사람에 의해 확정된**(`component_domain`, `confirmed`) 컴포넌트에게 같은 분야의 다른 확정 컴포넌트 중 상위(broader) 하나(또는 `null`)를 고르게 한다. 코드: `app/ontology_review/llm_broader.py`.

**켜기**: `ONTOLOGY_LLM_ENABLED=true` + `ONTOLOGY_LLM_BROADER_ENABLED=true`(기본 꺼짐). 단계 순서는 규칙 → 분야 LLM → 상하위 LLM. `generate --no-llm`은 둘 다, `generate --no-llm-broader`(API `llm_broader=false`)는 상하위 단계만 끈다. `--dry-run`은 어느 단계도 LLM을 호출하지 않고 기록도 쓰지 않는다. `--retry-llm`은 두 단계의 기록을 모두 무시한다.

```bash
# 분야를 전문가가 확정한 뒤에, 처음에는 호출 1회로 CLI에서
docker compose exec -T -e ONTOLOGY_LLM_ENABLED=true -e ONTOLOGY_LLM_BROADER_ENABLED=true \
  -e ONTOLOGY_LLM_MAX_CALLS=1 api python -m app.ontology_review.cli generate
```

`VAR=값 docker compose exec ...` 형태는 변수를 **컨테이너에 넘기지 않는다**(호스트 셸에만 설정된다). 위처럼 `-e`를 쓰지 않으면 컨테이너가 시작될 때 받은 값(`.env`; 설정이 없으면 `ONTOLOGY_LLM_MAX_CALLS` 기본 20)이 그대로 쓰인다. 상시 적용하려면 `.env`에 쓰고 `docker compose up -d api`로 재생성한다.

**대상과 닫힌 집합**
- 대상: 분야가 확정된 컴포넌트 중 열린(`proposed`/`confirmed`) 상위 제안이 없고, **같은 실행에서 규칙 단계가 상위 제안을 만들 예정이지 않은** 것(규칙 초안이 반려 지문 등으로 저장되지 않을 때는 물어본다). 선택지(후보)는 **같은 분야로 확정된 다른 컴포넌트**뿐이며 LLM은 그중 하나 또는 `null`만 고를 수 있다(후보 밖 이름·자기 자신·대소문자 다른 이름은 폐기). 컴포넌트·분야는 모델 출력으로 생기지 않는다. 렉시콘에 없는 확정 컴포넌트는 보내지도 묻지도 않는다.
- 분야 확정이 없거나 확정 컴포넌트가 2개 미만인 분야는 묻지 않는다(`skipped_small_domain`은 그런 분야에 속한 **컴포넌트 수**이지 분야 수가 아니다). **여러 분야로 확정된 컴포넌트는 분야마다 한 번씩** 묻는다(각각 그 분야의 후보로).
- 후보 목록은 프롬프트당 최대 200개(정확히 200개면 자르지 않는다). 분야의 확정 컴포넌트가 200개를 넘으면 ① 정규 이름·변형어가 배치 하위의 토큰 연속 부분열인 후보(진짜 상위일 가능성이 높음), ② 토큰을 공유하는 후보를 **드문 토큰 순**(분야 후보 안의 역문서빈도, `cluster`처럼 흔한 토큰이 밀어내지 못하게), ③ 나머지를 casefold 이름순으로 200개 보낸다(결정적, `candidates_capped`로 보고). 검증은 **그 프롬프트에 실제로 보낸 후보**만 허용한다.
- 이미 **확정된 상위 관계로 사이클**을 만드는 부모는 제안 전에 거른다(`skipped_cycle`, 기록은 `discarded`). 확정 시점의 사이클 검사는 그대로 남는다.

**물어본 기록**: 같은 테이블 `ontology_llm_asks`(새 마이그레이션 없음)를 쓰되 `ontology_llm_asks`의 키가 `(subject, prompt_version)`이라 분야를 담을 수 없으므로 **분야를 prompt_version에 넣는다**: `broader-v1:<분야 키>`(64자 제한, 넘는 분야는 건너뜀 `skipped_oversized_domain`). 분야 단계 기록(`ontology-domain-v1`)과 섞이지 않는다. 처리된 답(유효한 부모 → `proposed`, `null` → `null`, 무효·목록 밖·사이클 → `discarded`)만 기록하고, 실패한 배치·응답에서 빠진 컴포넌트·상한/시한으로 못 물은 컴포넌트는 기록하지 않아 다음 실행에서 이어서 처리한다.

**제안 기록**: `kind=component_broader`, `proposer_kind=llm`, `domain_key`=하위의 확정 분야, `proposer_detail={model, prompt_version}`, `evidence={rule:"llm_broader_selection", model, prompt_version, reason?}`. 지문은 `(kind, subject, value)`와 고정 근거 `{rule:"llm_broader_selection"}`뿐이라 신뢰도·모델·reason이 바뀌어도 반려된 제안이 되살아나지 않는다. 자동 확정은 없다. 같은 (subject, parent)를 규칙 제안기가 먼저 만들었으면 열린 중복으로 건너뛴다.

**예산과 안전**: `ONTOLOGY_LLM_MAX_CALLS`·`ONTOLOGY_LLM_DEADLINE_SECONDS`는 **분야 단계와 합산**한다(분야 단계가 쓴 호출·시간을 뺀 나머지만 쓰며, 남지 않으면 `truncated=true`로 호출 없이 끝난다). 분야 단계에서 `LLMUnavailable`(키·크레딧)이 나면 상하위 단계는 시도하지 않는다. 온도 0, 배치당 `ONTOLOGY_LLM_BATCH_SIZE`개 컴포넌트, 연속 3개 배치 실패 시 중단, DB 연결·advisory lock 없이 호출(읽기 → 호출 → 쓰기). 확정 분야는 읽기 단계에서 한 번 읽으므로 같은 실행에서 방금 확정된 분야는 반영되지 않는다.

**전송 데이터**: 하위 컴포넌트의 **이름·변형어**, 같은 분야 후보의 **이름·변형어(후보당 최대 4개)**, 그 분야 키뿐이다. 문서·사용자·티켓은 보내지 않는다. 이름·변형어·분야 키는 모두 `BEGIN_DATA`/`END_DATA` 사이 한 줄 JSON으로만 들어가고 `< > ` & U+2028/2029/0085`는 이스케이프된다(분야 단계와 같은 도우미).

**화면**: 상하위 LLM 제안은 분야 제안과 **같은 검수 큐**에 `component_broader` 카드로 나타나며 제안자 배지는 "LLM"이다(필터 `제안자=LLM`, 종류=상위 컴포넌트로 따로 볼 수 있다). 카드에는 신뢰도 칩, `LLM: model=… · prompt_version=…`, 모델이 준 짧은 근거(`LLM 근거: …`)가 보이고, 별칭으로 맞은 규칙 제안은 `이름 포함 관계: <상위> (별칭 <별칭>로 일치)`로 표시된다. 값은 모두 textContent로만 넣어 이름·근거 문자열이 마크업으로 해석되지 않는다. 확정·반려·수정·바로잡기는 분야 제안과 같은 흐름이다(수정·바로잡기 값은 PR 5의 `lexicon_terms` 검증을 받는다).

**보고서**: `llm.broader` 하위 객체 — `calls`, `proposed`, `null`(모델이 null), `discarded_items`, `batches_failed`, `truncated`, `deadline_reached`, `aborted_after_failures`, `unavailable`, `excluded`(열린·확정 상위 제안이 있어 대상 아님), `excluded_same_run`(같은 실행의 앞 단계가 이미 상위 제안을 만들 예정이라 묻지 않음), `skipped_already_asked`, `skipped_small_domain`, `skipped_not_in_lexicon`, `skipped_oversized`, `skipped_collision`, `skipped_oversized_domain`, `skipped_cycle`, `candidates_capped`. CLI 출력은 `... llm: ...  broader: ...` 순이다.

**첫 실행 권장**: 담당자가 분야를 확정한 **뒤에**, `ONTOLOGY_LLM_MAX_CALLS=1`로 **CLI**에서 한 번 돌려 `broader: batches_failed`/`discarded_items`/`null` 비율을 보고 검수 큐의 품질을 확인한 뒤 상한을 올린다. 이 단계도 가짜 클라이언트로만 검증했고 실제 모델 호출은 한 번도 하지 않았다.

## 한계

- **`AUTH_MODE=off`는 자기 신고(honor system)다.** `decided_by`는 이름 문자열이고 명단 대조도 문자열 일치뿐이라 사칭을 막지 못한다. 감사 이력(`auth_via=anonymous`)으로만 의미가 있고, 분야 구분의 실질 강제는 인증을 켜야 한다(결정 확정 층과 동일).
- **`doc_mentions`는 근사치다.** `sort=mentions`는 제안 생성 시 저장한 `evidence.doc_mentions`(활성 청크 일치 상한 내 서로 다른 문서 수, 상한에 닿으면 `doc_mentions_capped`)를 쓴다. 이후 문서가 바뀌어도 갱신되지 않는다(다음 생성에서 새 제안에만 계산).
- **담당자 식별은 `principal.name`에 의존한다.** 인증이 켜져 있을 때 명단과 대조하는 값이 `principal.name`인데, `name`이 없는 토큰(목록 형식 토큰 포함)은 모두 `"user"`가 된다(`app/auth/principal.py`). 담당자에게는 **고유한 `name`이 있는 토큰**(관리자 발급 토큰 등)을 발급해야 서로 다른 사람이 같은 담당자로 취급되지 않는다.
- `AUTH_MODE` 값 `false`/`0`을 `app/auth/deps.py`의 역할 게이트는 "꺼짐"으로 보지만 `principal.py`와 `authz`는 그렇게 보지 않는다(기존 인증 계층의 불일치). 이 값으로는 운영하지 말고 `off` 또는 켜진 모드를 쓴다. 이 기능에서 판정 경로(nonce/verdict/revoke)는 이 경우에도 닫힌 쪽으로 실패한다.
- 담당자가 없는 분야로 라우팅된 제안은 판정할 수 없고 `GET /metrics`의 `domains_without_experts`에서 보이며, 화면은 경고를 띄우고 그 분야의 판정 버튼을 끈다.
- 규칙 제안기(키워드 규칙 + 이름 포함 관계)가 기본이고 LLM 제안기는 선택이다. 정밀도는 키워드 품질에 달려 있어 전문가 반려가 정상 흐름이다.
- 사람 제안(`POST /proposals`, 바로잡기)은 PR 5부터 이름이 `lexicon_terms`에 있어야 하지만 **LLM·규칙 제안기는 이 검증을 거치지 않고** 렉시콘에 있는 이름만 만든다(LLM 상하위 단계는 렉시콘에 없는 확정 컴포넌트를 보내지도 않는다). LLM 상하위 제안은 분야 확정 이후에만 생기므로 분야 제안이 확정되기 전의 새 컴포넌트에는 상위 제안이 없다(사람 제안 폼으로 보강).
- `modify`는 `component_broader`만, 분야 변경은 불가(반려 + 새 사람 제안 — PR 5부터 "바로잡기"가 이를 한 번에 한다).
- 바로잡기는 기존 제안의 분야 담당자만 실행할 수 있다. 담당자가 없는 분야로는 `correct`가 409로 거부되어 "확정할 수 없는 교체 제안"이 생기지 않는다. 다만 `POST /proposals`(새 제안)는 담당자 없는 분야로도 허용된다(큐에 보이고 `domains_without_experts`에 표시되지만 담당자가 등록되기 전에는 확정할 수 없다). 화면은 담당자 없는 분야 옵션에 "(담당자 없음)"을 붙이고, 새 제안 폼은 경고와 토스트("담당자 미등록 — 담당자를 등록해야 확정할 수 있습니다")로, 바로잡기 폼은 옵션 비활성화로 알린다(`GET /metrics` 기준).

## 운영 적용 절차 (최종)

모든 단계는 **앞 단계가 정상임을 확인한 뒤** 넘어간다. 1단계(배포)까지는 기능이 꺼져 있어 운영 동작이 바뀌지 않는다.
**무엇이 어디서 검증되었는지:** 개발 서버 api 컨테이너에서는 `python -m app.ontology_review.cli`의 import와 `--help`(`/app`에서 실행),
그리고 감사 스크립트 실행만 확인했다(개발 DB에는 아직 이 기능의 마이그레이션이 적용되지 않았다). DB를 쓰는 하위 명령
(`experts`/`generate`/`project`)과 화면·API 동작은 스크래치 Postgres·Neo4j에서 검증했고, **개발/운영 Postgres·Neo4j에서는 한 번도 실행하지 않았다.**
특히 `project`(그래프 쓰기)는 스크래치 Neo4j에서만 실행했다. LLM 경로도 실제 호출은 한 번도 하지 않았다(가짜 클라이언트로만 검증).
따라서 첫 적용은 반드시 개발 서버에서 이 절차 전체를 먼저 한 번 수행한 뒤 운영에 적용한다.

### 0. 사전 확인

- 사내 GitHub(`code.sdsdev.co.kr`)의 `main`에 이 기능의 PR(#71·#72·#73·#75)이 들어왔는지 확인한다(github.com → 사내 반영은 기존 방식).
- DB 백업: `scripts/backup_postgres.sh`. 마이그레이션은 **새 테이블만 추가**(0027 `ontology_*` 5개, 0028 `ontology_llm_asks`)하고 기존 테이블을 바꾸지 않지만, 배포 전 백업은 습관으로 둔다.
- 이미지 재빌드는 필요 없다. api 이미지에는 `PyYAML`과 `neo4j` 드라이버가 이미 들어 있다:
  `docker compose exec -T api python -c "import yaml, neo4j; print('ok')"`.
- 그래프(Neo4j) 백업: `docs/BACKUP_RESTORE.md`에는 Neo4j 절차가 없다. 투영기는 `tag='CONFIRMED'`인 `IN_DOMAIN`/`BROADER`만 건드리고
  기존 관계·노드는 건드리지 않으므로 아래 롤백 Cypher로 되돌릴 수 있다. 그래프 전체 백업이 필요하면 조직 절차를 따른다.

### 1. 코드 배포 (기능 꺼짐)

```bash
cd ~/citec-kb
scripts/git_pull_deploy.sh --dry-run          # 적용될 커밋과 위험 파일 확인
scripts/git_pull_deploy.sh --force-image-diff -y --services "api"
```

- `--force-image-diff`가 필요한 이유: 이 저장소의 앞선 변경(스키마 감사 PR)이 `requirements*.txt`에 `PyYAML`을 추가했기 때문에 스크립트가 중단한다. 이미지에 이미 있으므로 무시해도 안전하다(위 사전 확인).
- `--services "api"`: 마이그레이션과 새 코드는 api 재시작으로 적용된다(`api-entrypoint.sh`가 `alembic upgrade head`). 화면 파일은 bind-mount라 `web` 재시작은 필요 없다.
- 확인:
  ```bash
  docker compose exec -T api python -m alembic current       # 20261215_0028 (head)
  curl -s http://localhost:8573/v1/ontology/domains           # {"detail":"ontology review disabled"} (플래그 꺼짐이 정상)
  curl -s http://localhost:8573/v1/health
  ```
- 롤백: 스크립트는 헬스체크 실패 시 직전 커밋으로 자동 복구한다. 테이블은 그대로 둬도 무해하다(`downgrade`는 판정 이력을 지우므로 하지 않는다).

### 2. 인증 결정 (전문가를 쓰기 전에)

`AUTH_MODE=off`에서는 확정자 이름이 **자기 신고**라 분야 권한(담당자 명단)이 사칭을 막지 못한다. 감사 이력으로만 의미가 있다.
분야별 전문가 구분을 실제로 강제하려면 인증을 켠다(`docs/AUTH_ENABLEMENT.md`). 켠다면:

- 전문가에게는 **`senior` 역할의 사람용 토큰**을 발급하고, 토큰 **이름(`name`)은 사람마다 고유**해야 한다. 이름이 없는 토큰은 모두 `"user"`가 되어 서로 다른 사람이 같은 담당자로 취급된다.
- 발급 옵션은 `python3 scripts/issue_system_token.py --help`와 `docs/AUTH_ENABLEMENT.md`를 따른다(`senior`/`admin`은 `--allow-privileged`).
- `AUTH_MODE`에는 `off` 또는 켜진 모드만 쓴다. `false`/`0`은 `deps.py`와 `principal.py`가 다르게 해석한다(기존 인증 계층의 불일치).

### 3. 검수 기능 켜기

`.env`에 추가하고 api 컨테이너를 **재생성**한다. 환경변수는 컨테이너 생성 시점에 고정되므로 `docker compose restart`로는 반영되지 않는다.

```bash
echo 'ONTOLOGY_REVIEW_ENABLED=true' >> .env
docker compose up -d api
curl -s http://localhost:8573/v1/ontology/domains | head -c 200       # 분야 11개
```

`ONTOLOGY_ADMIN_OVERRIDE`(관리자가 명단 밖 분야를 대행)는 기본 꺼짐 그대로 둔다. 필요할 때만 같은 방식으로 켠다.

### 4. 담당자 등록과 제안 생성

```bash
# 담당자 (또는 admin.html → 지식 관리 → "온톨로지 확정" 탭)
docker compose exec -T api python -m app.ontology_review.cli experts add Database "홍길동" --by 관리자
docker compose exec -T api python -m app.ontology_review.cli experts list

# 규칙 제안 (LLM 없이)
docker compose exec -T api python -m app.ontology_review.cli generate --dry-run --no-llm
docker compose exec -T api python -m app.ontology_review.cli generate --no-llm
```

- 담당자가 없는 분야의 제안은 판정할 수 없다. `GET /v1/ontology/metrics`의 `domains_without_experts`와 admin 탭 경고로 확인한다.
- 규칙 제안기는 분류 체계 키워드로만 분야를 제안한다. 개발 시드 기준 컴포넌트 75개 중 28개에 분야가 제안되며, 오탐(예: `Docker`→Kubernetes)은 전문가가 반려하는 것이 정상 흐름이다.
- 시범: 한 분야부터 시작해 `ontology.html`에서 확정/반려/수정을 해 보고, 판정 이력(`GET /v1/ontology/proposals/{id}`)을 확인한다.

### 5. LLM 제안 (선택, 처음 실제 호출)

LLM 경로는 **지금까지 실제 호출로 검증된 적이 없다**(형식 준수율·정확도·비용·지연 미측정). 제공자로 나가는 데이터는 컴포넌트 이름·변형어·분야 키뿐이며, 사용 중인 백엔드(OpenRouter/Fabrix)로 보내도 되는지 먼저 확인한다.

```bash
printf 'ONTOLOGY_LLM_ENABLED=true\nONTOLOGY_LLM_MAX_CALLS=1\n' >> .env
docker compose up -d api
docker compose exec -T api python -m app.ontology_review.cli generate --dry-run   # LLM을 부르지 않는다
docker compose exec -T api python -m app.ontology_review.cli generate             # 호출 1회
```

결과(분야 정확도, 형식 오류 `discarded_items`, 응답 시간)를 보고 `ONTOLOGY_LLM_MAX_CALLS`를 단계적으로 올린다. 긴 실행은 API가 아니라 CLI로 한다.
이미 질문한 컴포넌트는 다시 묻지 않으며(`ontology_llm_asks`), 다시 묻고 싶으면 `--retry-llm` 또는 프롬프트 버전 변경.

### 6. Neo4j 투영 (확정 결과를 그래프에 반영)

전제: 전문가 확정이 쌓여 있고(`GET /v1/ontology/confirmed`), 그래프 백필/동기화가 돌고 있지 않을 때.
투영은 **운영 그래프에 쓰는 유일한 단계**이므로 읽기 전용 점검을 먼저 한다.

1. 투영 전 감사 기준선(읽기 전용, `docs/ONTOLOGY_AUDIT.md`의 컨테이너 절차). 투영 전에는 `IN_DOMAIN`/`BROADER`가 0건이어야 한다.
2. 플래그: `.env`에 `ONTOLOGY_PROJECT_ENABLED=true` → `docker compose up -d api`.
3. 읽기 전용 확인 (플래그와 `--yes` 없이도 동작):
   ```bash
   docker compose exec -T api python -m app.ontology_review.cli verify
   docker compose exec -T api python -m app.ontology_review.cli project --dry-run
   ```
   출력의 `neo4j: host:port`가 **의도한 인스턴스**(컨테이너 안에서는 compose의 `neo4j:7687`)인지, `postgres:`가 운영 DB인지 확인한다.
   호스트 셸에서 `NEO4J_URI` 없이 실행하면 설정 기본값(`localhost:8579` = 개발 인스턴스)을 가리킨다.
   `skipped_missing_component`(그래프에 Component 노드가 없는 확정 항목)와 `skipped_*`를 확인한다.
4. 실제 반영:
   ```bash
   docker compose exec -T api python -m app.ontology_review.cli project --yes
   docker compose exec -T api python -m app.ontology_review.cli verify --strict   # 차이 0이면 exit 0
   ```
   종료 코드: 2 `--yes` 누락(쓰기 없음), 3 락 사용 중(백필 진행 중, 나중에 재시도), 4 플래그 꺼짐, 5 대량 삭제 가드
   (기존 확정 관계가 있는데 목표가 비었거나 삭제가 10건 초과·50% 초과 — 잘못된 DB를 가리키는 사고를 막는 장치이며, 정말 마지막 확정을 철회한 경우에만 `--allow-large-removal`).
5. 투영 후 감사 재실행: `UNDECLARED_*`·`C-REL-TAG`·`DOMAIN_RANGE:*` 0건, `BROADER_CYCLE` 0건이어야 한다.
6. 이후 확정이 늘 때마다 `project --yes`를 다시 실행한다(**자동 주기 실행은 아직 없다**).

롤백(투영 취소): 먼저 건수를 읽고 확인한 뒤 지운다. `CONFIRMED` 관계만 지워지며 다른 관계·노드는 그대로다.
```cypher
MATCH ()-[r:IN_DOMAIN|BROADER {tag:'CONFIRMED'}]->() RETURN type(r), count(r);
MATCH ()-[r:IN_DOMAIN|BROADER {tag:'CONFIRMED'}]->() DELETE r;
```

### 7. 기능 끄기 (언제든)

`.env`에서 해당 플래그를 `false`로 바꾸고 `docker compose up -d api`. 화면과 API는 404(기능 꺼짐)가 되고, 데이터(제안·판정 이력)는 그대로 남는다.

### 추가 기능 적용 (2026-12-16: 화면 입력·바로잡기·상하위 제안)

앞의 1~7단계가 끝난 환경에 아래 기능을 더한다. **마이그레이션과 환경변수 변경은 필요 없고**(스키마는 `20261215_0028` 그대로), 배포하면 바로 쓸 수 있다. 상하위 LLM 단계만 별도 플래그(기본 꺼짐)다.

**1) 배포 (api만 재시작):**
```bash
cd ~/citec-kb
scripts/git_pull_deploy.sh --dry-run
scripts/git_pull_deploy.sh -y --services "api"      # 이미지 관련 파일이 diff에 있다고 중단하면 --force-image-diff (앞 단계와 같은 이유)
docker compose exec -T api python -m alembic current  # 20261215_0028 (head), 변화 없음
curl -s 'http://localhost:8573/v1/ontology/components?q=Oracle' | head -c 300   # 컴포넌트 검색이 보이면 새 코드 적용됨
```
`ontology.html`의 JS/CSS가 바뀌었으므로 브라우저는 **강력 새로고침(Ctrl+F5)** 한다.

**배포로 달라지는 동작 (알고 있어야 하는 것):**
- `POST /v1/ontology/proposals`: 렉시콘에 없는 컴포넌트·상위 값, 비활성 분야는 이제 **400**. 기존에 저장된 제안은 그대로다.
- 바로잡기(`/correct`)는 교체 값의 분야에 **활성 담당자가 없으면 409**(기존 제안은 건드리지 않음). 먼저 담당자를 등록한다.
- 별칭 상위 규칙은 `generate`에서 **항상 켜져 있다**. 이전에 상위 후보가 없던 컴포넌트에만 새 상위 제안이 생기고, 이미 열린/확정된 상위가 있는 컴포넌트는 건드리지 않는다. (dry-run으로 건수를 먼저 본다.)

**2) 전문가가 하는 일 (쉬운 순서):**
1. `ontology.html`에서 자기 분야 탭을 연다. 카드마다 **확정 / 반려 / 바로잡기**를 고른다.
   - 맞으면 **확정**. 틀렸으면 **바로잡기**: 올바른 분야(또는 올바른 상위)를 고르고 사유를 쓰면, 틀린 제안은 반려(또는 확정은 철회)되고 올바른 값이 새 제안으로 해당 분야 담당자에게 간다. 교체 값의 분야에 담당자가 없으면(화면에 "담당자 없음") 먼저 담당자를 등록한다.
   - 단순히 필요 없는 제안이면 **반려**(사유 필수).
2. 목록에 없는 새 사실(예: Redis는 Database)은 상단 **"+ 새 제안"**: 종류(분야 소속/상위 컴포넌트) → 컴포넌트를 검색해서 고르고 → 값 → 사유. 제안은 해당 분야 담당자 큐로 가고 거기서 확정한다. 컴포넌트는 반드시 목록(검색 결과)에서 골라야 한다.
3. 목록 상단 필터(종류·제안자·이름 검색)로 분야 소속/상위, 규칙/LLM/사람 제안을 나눠 본다.
4. **상하위는 분야가 확정된 뒤에 가장 잘 쌓인다.** 분야를 먼저 확정하면 LLM 상하위 단계(아래)가 같은 분야 안에서 상위를 제안한다.

**3) 상하위 제안 만들기 (운영자):**
```bash
# 별칭 규칙 (LLM 없이). 먼저 건수 확인
docker compose exec -T api python -m app.ontology_review.cli generate --dry-run --no-llm
docker compose exec -T api python -m app.ontology_review.cli generate --no-llm
curl -s 'http://localhost:8573/v1/ontology/proposals?kind=component_broader&status=proposed&limit=5'   # 상위 제안 확인
```
LLM 상하위 단계(선택, **분야 확정이 어느 정도 쌓인 뒤**):
```bash
echo 'ONTOLOGY_LLM_BROADER_ENABLED=true' >> .env      # ONTOLOGY_LLM_ENABLED=true 는 이미 켜져 있어야 한다
docker compose up -d api                              # 환경변수는 재생성해야 반영된다
docker compose exec -T -e ONTOLOGY_LLM_MAX_CALLS=1 api python -m app.ontology_review.cli generate
```
- `-e`를 빼면 컨테이너에 설정된 값(기본 20)이 쓰인다. 처음에는 반드시 `-e ONTOLOGY_LLM_MAX_CALLS=1`.
- 출력의 `broader:` 통계(호출 수, 제안 수, null, discarded)를 확인하고, 제안 품질을 화면에서 본 뒤 호출 수를 단계적으로 올린다. 실제 LLM 호출은 개발·운영 어디서도 검증된 적이 없다.
- 분야가 **확정된** 컴포넌트가 같은 분야에 2개 이상일 때만 질문한다(후보가 같은 분야의 확정 컴포넌트뿐이기 때문). 분야 확정이 없으면 호출 수는 0이다.

**4) 롤백:** 스크립트가 헬스체크 실패 시 직전 커밋으로 자동 복구한다. LLM 상하위 단계는 `.env`의 `ONTOLOGY_LLM_BROADER_ENABLED=false` 후 `docker compose up -d api`. 이미 생성된 제안은 화면에서 반려하면 된다(삭제 기능은 없다).

### 알려진 제약 요약

- `AUTH_MODE=off`: 확정자 이름이 자기 신고. 인증을 켜야 분야 권한이 실제로 강제된다.
- LLM 제안기는 실제 호출 미검증. 규칙 제안기는 키워드가 없는 컴포넌트(Redis, Kafka, F5 등)에 분야를 제안하지 못한다.
- 투영의 이름 매칭은 정확한 문자열 일치(대소문자/NFC 차이는 건너뜀), 한 트랜잭션 60초 제한, `BROADER_CYCLE`은 깊이 20까지.
- 철회는 대체를 되돌리지 않는다(이전 상위 자동 복원 없음).
- 거절/철회/대체된 제안의 목록 화면은 없다(이력은 확정 카드와 API로 확인).
