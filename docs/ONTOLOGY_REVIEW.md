# 온톨로지 분야별 전문가 확정 (Ontology expert review)

설계: `docs/superpowers/specs/2026-12-15-ontology-expert-review-design.md`, 계획: `docs/superpowers/plans/2026-12-15-ontology-expert-review.md`.
이 문서는 PR 1(핵심: 모델·서비스·API·규칙 제안기·CLI) 기준 첫 버전이다. 이후 PR이 갱신한다.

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
| `ONTOLOGY_ADMIN_OVERRIDE` | `false` | 켜면 담당자 명단에 없는 admin도 모든 분야를 판정할 수 있고 판정에 `acted_as_admin=true`가 기록된다 |

기능을 켜려면 `api` 재시작이 필요하다(마이그레이션 `20261215_0027`은 시작 시 자동 적용, 새 테이블만 추가).

## API (`/v1/ontology`)

권한은 `AUTH_MODE`가 켜져 있을 때의 역할이다. `AUTH_MODE=off`이면 역할 게이트는 없지만 분야 명단 규칙은 그대로 적용된다.

| 메서드·경로 | 권한 | 설명 |
|---|---|---|
| `GET /domains` | 공개 | 분야 목록 `[{key,label,sort_order,active}]` |
| `GET /proposals` | 공개 | 쿼리 `domain`, `status`, `kind`, `sort=recent\|mentions`, `limit`(1..500, 기본 50), `offset`. 응답 `{items,total,limit,offset}` |
| `GET /proposals/{id}` | 공개 | 제안 + 근거 + 판정 이력(`verdicts`) |
| `GET /confirmed` | 공개 | 현재 확정 상태 `[{kind,subject,value,domain_key,proposal_id}]` (`value`는 수정 확정이면 최종 값) |
| `GET /metrics` | 공개 | 분야별 상태별 건수·담당자 수, `domains_without_experts`, `totals` |
| `GET /proposals/{id}/nonce` | 해당 분야 담당자 | 단회 nonce 발급 `{nonce,expires_at,ttl_seconds}`. 인증 꺼짐이면 쿼리 `decided_by` 필수 |
| `POST /proposals/{id}/verdict` | 해당 분야 담당자 | 본문 `verdict`(confirm\|reject\|modify), `nonce`, `decided_by`(인증 꺼짐일 때만 의미), `final_value`(modify), `rationale`(reject/modify 필수) |
| `POST /proposals/{id}/revoke` | 해당 분야 담당자 | 본문 `nonce`, `rationale`(필수), `decided_by`. 확정된 제안만 |
| `POST /proposals` | author+ | 사람 제안(분야 이관용): `kind, subject, value, domain_key, rationale[, proposed_by]`. `proposed_by`는 **인증이 꺼져 있을 때만** 쓰이고, 켜져 있으면 항상 인증된 이름이다 |
| `GET /experts` | admin | 담당자 명단 (`domain`, `include_inactive`) |
| `POST /experts` | admin | `{domain_key, principal_name}` 등록(비활성이면 재활성) |
| `DELETE /experts?domain_key=&principal_name=` | admin | 비활성화(이력 유지) |
| `POST /generate?dry_run=` | admin | 제안기 실행. `dry_run=true`는 저장 없이 같은 보고서만 반환 |

오류: 400 서비스 검증(빈/NUL/제어문자/너무 긴 값, 필수 누락, 잘못된 쿼리 값), 401 인증 필요,
403 담당자 아님·담당자 미등록 분야·nonce 불량·역할 부족, 404 없음(또는 기능 꺼짐),
409 이미 판정됨·전이 불가·중복 제안, 422 사이클·잘못된 수정, 그리고 **요청 본문/쿼리의 스키마 위반**(pydantic: 본문 필드 길이 초과, `limit>500` 등 — 이 경우 `detail`은 문자열이 아니라 목록).
nonce와 판정은 **같은 행위자 이름**으로 묶인다(인증 켜짐이면 `principal.name`, 꺼짐이면 자기 신고한 `decided_by`).

## 운영 절차

1. 배포 후 `api` 재시작(마이그레이션 적용), `ONTOLOGY_REVIEW_ENABLED=true`.
2. **담당자 등록**: `python -m app.ontology_review.cli experts add Database "홍길동" --by 관리자` (또는 `POST /experts`).
   담당자가 없는 분야는 확정할 수 없다. `GET /metrics`의 `domains_without_experts`로 확인한다.
3. **제안 생성**: `python -m app.ontology_review.cli generate --dry-run`으로 건수를 먼저 보고, `generate`로 저장한다(재실행해도 중복 없음, 반려된 동일 근거는 재제안하지 않음).
4. **확정**: 담당자가 `GET /proposals?domain=…&sort=mentions`로 큐를 보고 nonce 발급 → 판정한다(UI는 PR 2).
5. 롤백: 플래그를 끄면 API가 멈춘다. 테이블과 이력은 그대로 둔다.

CLI는 `apps/api`에서 실행한다: `python -m app.ontology_review.cli {generate [--dry-run] | experts add <domain> <name> [--by NAME] | experts remove <domain> <name> | experts list [<domain>]}`.
종료 코드 0 성공, 1 `OntologyError`(메시지는 stderr), 2 사용법 오류.

## 한계

- **`AUTH_MODE=off`는 자기 신고(honor system)다.** `decided_by`는 이름 문자열이고 명단 대조도 문자열 일치뿐이라 사칭을 막지 못한다. 감사 이력(`auth_via=anonymous`)으로만 의미가 있고, 분야 구분의 실질 강제는 인증을 켜야 한다(결정 확정 층과 동일).
- **`doc_mentions`는 근사치다.** `sort=mentions`는 제안 생성 시 저장한 `evidence.doc_mentions`(활성 청크 일치 상한 내 서로 다른 문서 수, 상한에 닿으면 `doc_mentions_capped`)를 쓴다. 이후 문서가 바뀌어도 갱신되지 않는다(다음 생성에서 새 제안에만 계산).
- **담당자 식별은 `principal.name`에 의존한다.** 인증이 켜져 있을 때 명단과 대조하는 값이 `principal.name`인데, `name`이 없는 토큰(목록 형식 토큰 포함)은 모두 `"user"`가 된다(`app/auth/principal.py`). 담당자에게는 **고유한 `name`이 있는 토큰**(관리자 발급 토큰 등)을 발급해야 서로 다른 사람이 같은 담당자로 취급되지 않는다.
- `AUTH_MODE` 값 `false`/`0`을 `app/auth/deps.py`의 역할 게이트는 "꺼짐"으로 보지만 `principal.py`와 `authz`는 그렇게 보지 않는다(기존 인증 계층의 불일치). 이 값으로는 운영하지 말고 `off` 또는 켜진 모드를 쓴다. 이 기능에서 판정 경로(nonce/verdict/revoke)는 이 경우에도 닫힌 쪽으로 실패한다.
- 담당자가 없는 분야로 라우팅된 제안은 판정할 수 없고 `GET /metrics`의 `domains_without_experts`에서만 보인다(화면은 PR 2).
- 규칙 제안기만 있다(키워드 규칙 + 이름 포함 관계). 정밀도는 키워드 품질에 달려 있어 전문가 반려가 정상 흐름이다.
- `modify`는 `component_broader`만, 분야 변경은 불가(반려 + 새 사람 제안).

## 이후 PR이 추가할 것

- PR 2: `apps/web/public/ontology.html`(전문가 검수 화면), `admin.html` 지식 관리 탭, 이 문서의 UI 절.
- PR 3: LLM 제안기(`ONTOLOGY_LLM_ENABLED`, `ONTOLOGY_LLM_MAX_CALLS`, `--no-llm`), `build_proposers`에 연결.
- PR 4: Neo4j 투영기(`ONTOLOGY_PROJECT_ENABLED`, `project`/`verify`), 스키마 v2, 감사 규칙 `BROADER_CYCLE`.
- 마지막: 운영 반영 절차(배포·플래그 순서·롤백) 최종본.
