# 온톨로지 제안의 분야별 전문가 확정 — 설계

- 날짜: 2026-12-15
- 상태: 설계 승인됨(사용자), 구현 계획 작성 전
- 선행: `2026-12-15-ontology-schema-consistency-design.md`(스키마 선언과 읽기 전용 감사, PR #69/#70 머지)
- 상위 목표: 지식 일관성·설명 가능성·RCA 추적. 이 문서는 "자동 제안을 분야별 전문가가 직접 판단·확정하는 단계"를 시스템에 넣는다.

## 1. 배경

CI-TEC 부서원은 분야별 전문가(Linux, Windows, Network, Storage, OpenStack, VMware, Database, Middleware 등)다. 온톨로지를 아래에서 위로 자동 제안으로 쌓으려면, 제안의 정답 판정을 해당 분야 전문가가 맡는 단계가 필요하다. 이 저장소에는 비슷한 사람 확정 흐름이 이미 있다.

| 기존 자산 | 위치 | 재사용 방식 |
|---|---|---|
| 결정(`decisions`) 판정 규칙: 추가 전용 판정(DB 트리거), UI 발급 단회 nonce, `decided_by`/`auth_via` 기록 | `app/decisions/service.py`, 마이그레이션 `20261105_0021_decisions.py` | 같은 규칙을 온톨로지 제안에 적용 |
| 동의어 후보의 `proposed → approved/disabled` 전이표 | `app/synonyms/store.py` | 상태 전이를 표로 선언하는 패턴 |
| 분야 11개와 키워드 규칙 | `app/frames/citec_taxonomy.py` | 분야 시드와 규칙 제안기 |
| 컴포넌트 원천(정규 이름·변형어) | `lexicon_terms` 테이블 | 제안 대상 목록 |
| 결정/관리 화면 패턴, 관리자 탭 | `apps/web/public/decisions.html`, `admin.html` | UI 패턴 |
| 스키마 선언·감사 | `ontology/schema.yaml`, `scripts/verify/ontology_audit.py` | 투영 결과의 일관성 검증 |

없는 것: 분야 단위 담당자 개념(인증은 역할 기반뿐), 제안 종류를 가로지르는 검수함, 온톨로지(분야 소속·상하위) 제안과 그 확정 흐름.

## 2. 결정 사항 (사용자 확정)

| 항목 | 결정 |
|---|---|
| 첫 범위 | 온톨로지 제안 확정부터(기존 동의어·버킷·결정의 분야 묶음은 후속) |
| 제안 단위 | 컴포넌트의 **분야 소속**과 **상하위(broader)** |
| 확정 권한 | **DB 담당자 명단 + 관리 화면**(IdP 클레임 아님) |
| 제안 생성 | **규칙 + LLM 혼합** |
| 반영 범위 | **Postgres 확정 이력 + Neo4j 투영**(검색·답변 활용은 별도 단계) |
| 구현 방식 | PR 4개로 분할, 각각 독립 머지 |

## 3. 데이터 모델 (Postgres, 마이그레이션 `20261215_0027`)

패키지 `apps/api/app/ontology_review/`. (`app/ontology/`는 스키마 감사 패키지라 이름을 분리한다.)

- **`ontology_domains`**: `key`(PK, 문자열), `label`, `sort_order`, `active`, `created_at`. `citec_taxonomy`의 11개 분야로 시드한다(키는 그 모듈의 문자열 그대로).
- **`ontology_experts`**: `id`, `domain_key`(FK), `principal_name`, `active`, `added_by`, `added_at`, `UNIQUE(domain_key, principal_name)`. 한 사람이 여러 분야를, 한 분야에 여러 명을 맡을 수 있다.
- **`ontology_proposals`**: `id`(uuid), `kind`(`component_domain` | `component_broader`), `subject`(컴포넌트 정규 이름), `value`(분야 키 또는 상위 컴포넌트 정규 이름), `domain_key`(FK, **검수 라우팅 키**), `status`(`proposed`|`confirmed`|`rejected`|`revoked`|`superseded`), `proposer_kind`(`rule`|`llm`|`human`), `proposer_detail`(JSONB: 규칙 id, 또는 모델·프롬프트 버전), `confidence`(nullable), `evidence`(JSONB), `fingerprint`(근거 지문), `current_value`(수정 확정 시 최종 값), `created_at`, `updated_at`. 열린 제안 중복 방지: `UNIQUE(kind, subject, value) WHERE status IN ('proposed','confirmed')`.
- **`ontology_verdicts`**: 추가 전용. `id`, `proposal_id`(FK), `verdict`(`confirm`|`reject`|`modify`|`revoke`), `final_value`, `rationale`, `decided_by`, `auth_via`, `acted_as_admin`, `nonce_id`, `decided_at`. **`BEFORE UPDATE OR DELETE` 트리거가 예외를 던진다.**
- **`ontology_nonces`**: `id`(무작위), `proposal_id`(FK), `expires_at`(발급 후 60초), `used_at`.

현재 확정 상태 = `status='confirmed'`인 제안의 `COALESCE(current_value, value)`.

의미 규칙:
- `component_domain`은 한 컴포넌트가 **여러 분야**에 속할 수 있다(쌍마다 별도 제안).
- `component_broader`는 컴포넌트당 **상위 1개**(트리). 새 상위를 확정하면 이전 확정은 `superseded`가 된다. 서버는 사이클(`A→…→A`)을 거부한다.
- `component_broader`의 `domain_key`는 하위(`subject`) 컴포넌트가 속한 분야다. 하위 컴포넌트에 확정된 분야가 없고 제안된 분야만 있어도 그 분야로 라우팅한다. 분야가 전혀 없으면 제안을 만들지 않는다.

## 4. 상태 전이

```
proposed ──confirm / modify──▶ confirmed ──revoke──▶ revoked
proposed ──reject───────────▶ rejected
confirmed ──(같은 subject에 새 상위 확정)──▶ superseded      (component_broader만)
```
- 전이표는 코드에서 선언형 dict로 둔다(`app/synonyms/store.py` 패턴). 허용되지 않는 전이는 409.
- `modify`는 `component_broader`에서 **같은 분야 안의** 다른 기존 컴포넌트를 상위로 지정할 때만 가능하다. `component_domain`의 수정과 분야 변경은 불가하며, 반려하면서 올바른 분야로 **새 제안(제안자=`human`)**을 올려 그 분야 담당자에게 넘긴다.
- 반려된 제안은 `fingerprint`(종류·대상·값·근거 지문)가 같으면 재제안하지 않는다. 근거가 달라지면 새 제안이 가능하다.

## 5. 제안 생성

교체 가능한 인터페이스 `Proposer`: 입력 컴포넌트 목록(정규 이름 + 변형어) → 출력 `ProposalDraft` 목록. 생성 실행은 `generate_proposals(proposers, ...)`가 중복·반려 지문을 처리하고 저장한다.

1. **규칙 제안기(결정적, 항상 실행):**
   - 분야: `citec_taxonomy`의 분야 키워드 규칙을 정규 이름과 변형어에 적용. 근거에 규칙·맞은 키워드 저장. 횡단 분야 `성능`은 컴포넌트의 소속 분야로 제안하지 않는다.
   - 상위: 이름 포함 관계(예: "Oracle RAC"가 기존 컴포넌트 "Oracle"을 단어 단위로 포함). 가장 긴 일치를 선택하고 같은 분야 후보만 인정한다.
2. **LLM 제안기(보조, 설정으로 끌 수 있음):** 규칙이 분야를 못 맞춘 컴포넌트만 대상. **닫힌 집합 출력**(분야 키 목록, 기존 컴포넌트 목록)과 JSON 스키마 검증, 목록 밖 값은 버린다. 온도 0, 배치 처리, **실행당 호출 수 상한**(`ONTOLOGY_LLM_MAX_CALLS`). 모델·프롬프트 버전을 `proposer_detail`에 기록한다. LLM이 없거나 실패하면 건너뛴다(규칙만으로 동작).
3. **자동 확정은 없다.** 규칙과 LLM이 일치해도 "근거가 둘"이라는 신호로 표시만 한다.

## 6. 권한과 API (`/v1/ontology/...`, 플래그 `ONTOLOGY_REVIEW_ENABLED` 꺼짐 시 404)

| 엔드포인트 | 권한 | 비고 |
|---|---|---|
| `GET /domains`, `GET /proposals`, `GET /proposals/{id}`, `GET /confirmed`, `GET /metrics` | 공개 | `proposals`: `domain`, `status`, `kind`, `limit/offset`, 정렬 `mentions`(문서 언급 빈도순)|`recent` |
| `GET /proposals/{id}/nonce` | 해당 분야 담당자 | 단회, 60초, 제안 한정 |
| `POST /proposals/{id}/verdict` | 해당 분야 담당자 | `verdict`, `final_value`(modify), `rationale`(reject/modify 필수), `decided_by`, `nonce` |
| `POST /proposals/{id}/revoke` | 해당 분야 담당자 | nonce 필요 |
| `POST /proposals` | author+ | 사람 제안(분야 이관용) |
| `GET/POST/DELETE /experts` | 관리자 | 담당자 명단 관리 |
| `POST /generate` | 관리자 | 제안기 실행(CLI도 제공) |

서버 강제 규칙:
1. **분야 라우팅:** 판정자는 제안의 `domain_key` 담당자여야 한다. 담당자가 없는 분야는 확정할 수 없다(큐에 경고).
2. **AI 판정 불가:** 단회 nonce(60초, 제안 한정, 사용 시 소진). MCP에는 판정 도구가 없다.
3. **동시성:** 제안 행을 `FOR UPDATE`로 잠그고 이미 판정된 제안은 409.
4. **admin 대행:** `ONTOLOGY_ADMIN_OVERRIDE`(기본 false)일 때만 관리자가 모든 분야를 판정하고, `acted_as_admin`을 기록한다.
5. **인증:** `AUTH_MODE=off`이면 `decided_by`는 자기 신고(필수, 비어 있으면 400)이고 명단 대조는 이름 문자열 일치뿐이다. 켜져 있으면 `principal.name`으로 덮어쓰고 `senior|admin` 역할과 명단 일치를 요구한다. **한계(문서에 명시):** 인증이 꺼져 있으면 사칭을 막지 못하고 감사 이력으로만 의미가 있다. 전문가 구분의 실질 강제는 인증을 켜야 한다(결정 확정 층과 동일).

## 7. 화면

- **`apps/web/public/ontology.html`(신규, 전문가용):** 분야 탭(내 담당 분야 기본, 분야별 대기 건수 배지) → 검수 카드. 카드: 컴포넌트 이름·변형어, 제안 값, 제안자 배지(규칙/LLM, 신뢰도, 근거가 둘이면 표시), 근거(맞은 키워드, 이 컴포넌트가 언급된 문서 인용 링크 2~3건). 버튼: **확정 / 반려 / 수정**(반려·수정은 사유 필수). 기본 정렬은 문서 언급이 많은 컴포넌트 우선. 확정 이력과 `acted_as_admin`, 자기 신고 표시.
- **`admin.html` "지식 관리" 새 탭(관리자용):** 담당자 명단 관리, 제안 생성 실행·현황, 담당자 없는 분야 경고.
- 기존 `decision.html`의 nonce 흐름(`/nonce` 발급 후 판정 호출, `decided_by` 입력, 오류 표시)을 따른다.

## 8. 그래프 투영과 스키마·감사 확장

- **투영기:** Postgres의 현재 확정 상태를 읽어 Neo4j를 맞추는 **멱등** 작업. `Domain` 노드와 `(Component)-[:IN_DOMAIN {tag:'CONFIRMED'}]->(Domain)`, `(Component)-[:BROADER {tag:'CONFIRMED'}]->(Component)`. 철회·대체된 항목은 그래프에서 제거한다. 다시 돌려도 결과가 같고, 전체 재백필로 그래프가 비워져도 재투영으로 복구된다. 두 관계는 어떤 sync 경로도 소유하지 않으므로(`_replace_owned_edges_tx`는 Document/FailureBucket 소유만 지움) sync가 지우지 않는다.
- **락:** `sync_cli`와 같은 Postgres advisory lock(`_ADVISORY_LOCK_KEY`)을 non-blocking으로 잡는다. 못 잡으면 건너뛴다(다음 주기).
- **`ONTOLOGY_PROJECT_ENABLED`**(기본 꺼짐)로 켠다. `--verify`는 Postgres 확정 집합과 그래프 `CONFIRMED` 관계를 비교해 불일치를 보고한다.
- **스키마 v2 (`ontology/schema.yaml`):** 클래스 `Domain`(키 `key`), 관계 `IN_DOMAIN`(Component→Domain), `BROADER`(Component→Component). **`C-REL-TAG`의 허용 값에 `CONFIRMED`를 추가한다**(안 하면 새 관계가 전부 위반). `neo4j_client._CONSTRAINTS`에 `Domain` 고유 제약 추가(코드-스키마 일치 테스트가 강제). 감사에 규칙 `BROADER_CYCLE`(깊이 상한) 추가.
- 투영기가 쓰는 라벨·관계 이름은 스키마와의 일치 테스트 대상에 포함한다.

## 9. 테스트

- 단위: 규칙 제안기(분야 규칙, `성능` 제외, 이름 포함 상위), LLM 제안기(가짜 클라이언트: 닫힌 집합 밖 값 폐기, 잘못된 JSON, 호출 상한, 비활성), 중복·반려 지문, 상태 전이표, 분야 권한(명단 외 403, 명단 없음 불가, admin 대행 플래그), nonce(단회·만료·제안 한정), 분야 변경 수정 거부, 사이클 거부, 상위 대체(superseded), 동시 판정 409.
- DB(스크래치 Postgres, `CONFLUENCE_SYNC_TEST_DATABASE_URL`/`scripts/scratch_db_test.sh` 패턴): `ontology_verdicts`에 직접 UPDATE/DELETE 시 트리거가 막는지, 마이그레이션 upgrade/downgrade.
- 그래프(스크래치 Neo4j, 태그 노드만 생성·삭제): 투영 멱등성, 철회 시 삭제, 비-`CONFIRMED` 관계 불변, 락, `--verify`, `BROADER_CYCLE` 감사 규칙, 변이 검증.
- 화면: 구현 단계에서 브라우저로 직접 확인.

## 10. PR 분할과 롤아웃

| PR | 내용 |
|---|---|
| 1 | 마이그레이션 0027, 모델, 서비스, API, 권한·nonce, 규칙 제안기, CLI, 설정 플래그 |
| 2 | `ontology.html`과 admin 탭 |
| 3 | LLM 제안기 |
| 4 | 투영기, 스키마 v2, 감사 규칙 `BROADER_CYCLE`, 일치 테스트 갱신 |

운영 순서: 마이그레이션 → 담당자 등록 → 규칙 제안 → 전문가 확정 → 투영 켜기. 이번에는 런타임 코드가 바뀌므로 `api` 재시작(마이그레이션 자동 적용)이 필요하다. 마이그레이션은 새 테이블만 추가한다. **롤백:** 플래그를 끄면 화면과 투영이 멈춘다. 그래프의 `CONFIRMED` 관계는 정해진 Cypher로 제거한다(먼저 건수를 읽고 확인). 테이블은 그대로 둔다(downgrade는 이력을 지운다).

## 11. 범위 밖

검색·답변에서의 활용, RCA 관계, 동의어의 개념 승격, 자동 재검토(`needs_recheck`), 담당자 알림(화면의 대기 건수 배지만 제공), 기존 동의어·버킷·결정의 분야별 묶음(후속).

## 12. 알려진 위험

- 인증이 꺼진 환경에서는 분야 권한이 이름 문자열 신뢰에 의존한다(6절).
- LLM 경로는 개발 환경의 크레딧 부족으로 실제 호출 검증이 어려울 수 있다. 가짜 클라이언트 테스트가 기본이다.
- 컴포넌트 목록(`lexicon_terms`) 규모와 품질에 따라 초기 제안 수가 많을 수 있다. 문서 언급 빈도순 정렬과 분야별 큐로 완화한다.

## 13. 구현 중 확정된 세부 규칙 (앞 절과 다르면 이 절이 우선)

독립 리뷰와 구현 과정에서 확정·변경된 규칙이다. 결정 근거는 각 PR의 리뷰 기록과 커밋 메시지에 있다.

**데이터 모델 (3절 보강)**
- `ontology_experts`에 정규화 키 `principal_key`를 두고 `UNIQUE(domain_key, principal_key)`로 중복을 막는다(`principal_name`은 표시용). 같은 키를 다시 등록하면 기존 행을 돌려주거나(활성) 재활성화한다(비활성). 제거는 `active=false`(soft delete)이고, 없는 담당자 제거는 404.
- `ontology_proposals.superseded_by`(자기 FK, `ON DELETE SET NULL`): 새 확정이 이전 확정을 대체하면 이전 제안들에 새 제안 id를 기록한다. 대체된 제안에는 판정 행을 만들지 않는다(판정 `verdict` CHECK에 supersede 값이 없다). 감사는 이 컬럼으로 추적한다.
- `ontology_nonces`에 `issued_to`, `issued_at`을 둔다. nonce는 발급 대상(정규화한 행위자 이름)에 묶이며, 판정 시 `decided_by`가 같아야 한다(다르면 403).
- `ontology_verdicts`에는 `BEFORE UPDATE OR DELETE` 트리거 외에 `BEFORE TRUNCATE` 문장 트리거도 있다. 테스트 정리는 `ALTER TABLE ... DISABLE TRIGGER USER` 후 TRUNCATE.
- 컨펌/수정(`confirm`/`modify`) 트랜잭션은 전역 advisory lock(`pg_advisory_xact_lock(hashtext('ontology_review.confirm'))`)으로 직렬화한다(A→B와 B→A를 동시에 확정할 때 사이클 검사를 둘 다 통과하는 경쟁 상태 방지). 제안 생성도 `hashtext('ontology_review.generate')`로 직렬화한다. 두 키는 코드베이스의 다른 advisory 키와 겹치지 않음을 테스트가 확인한다.

**판정 규칙 (4·6절 보강)**
- `revoke`는 `reject`/`modify`와 같이 사유(rationale)가 필수다(없으면 400).
- `modify`: `component_broader`에서만, 최종 값은 **같은 분야에 제안 중/확정된 제안의 대상인 기존 컴포넌트**(`lexicon_terms.canonical`이면서 해당 분야의 `proposed`/`confirmed` 제안의 `subject`)여야 하며 자기 자신이나 원래 값과 같으면 안 된다(422).
- 닫힌 제안(`rejected`/`revoked`/`superseded`)에는 nonce를 발급하지 않는다(409).
- 이름 정규화는 `service.normalize_name` 하나로 통일한다(NFC → 공백 정리 → trim → casefold). 담당자 명단 대조, nonce 바인딩, authz 모두 이것을 쓴다.
- 입력 검증: 필드 최대 길이(id·nonce 64, subject/value/final_value 256, domain_key 64, 이름류 128, `auth_via` 16, rationale 4000), NUL·제어문자·잘못된 타입은 모두 `OntologyError(400)`이며 DB 예외가 500으로 새지 않는다. `limit`/`offset`은 bool을 거부하고, 알 수 없는 분야 필터는 404.
- 라우터는 nonce 발급과 판정에 **`ActorDecision.name`(권한 정책이 확정한 이름) 하나**를 쓴다. 인증이 켜져 있으면 요청의 `decided_by`는 무시한다.
- `GET /experts`는 관리자 전용이다.

**제안 생성 (5절 보강)**
- 상위(broader) 규칙: 하위 컴포넌트(`subject`)의 **주 분야**(규칙 분야 중 분류 체계 순서상 첫 번째)를 후보가 분야 집합에 포함해야 하고, 제안의 `domain_key`는 하위의 주 분야다. 예: `Oracle Linux`는 주 분야가 Linux이므로 Database의 `Oracle` 아래로 제안되지 않는다. 근거(evidence)에는 `{rule, contained, primary_domain}`이 들어간다.
- 토큰화: NFC 정규화 후 casefold, 토큰은 `[a-z0-9]+` 연속, 한글 연속, 그 외 문자 연속. 공백·`_`·`-`·구두점은 구분자, 문자 종류가 바뀌면 분리. 상위 후보는 하위의 연속된 토큰 부분열이면서 토큰 수가 더 적은 다른 컴포넌트이고, 가장 긴 일치(토큰 수 → 글자 수 → casefold 순)를 고른다. "Oracle"은 "Oraclevm"/"Oracle19c"에는 맞지 않고 "Oracle RAC"/"Oracle을"에는 맞는다.
- `matched_keywords`는 casefold·중복 제거·정렬해서 저장한다(대소문자 변형 추가가 지문을 바꿔 반려된 제안을 되살리지 않게).
- 지문(`fingerprint`)은 `doc_mentions`·`doc_mentions_capped`를 제외한 근거로 계산한다(말뭉치가 커지면서 값이 변해 반려 지문이 무력화되는 것을 막는다).
- `doc_mentions`: `chunks.tsv`를 `phraseto_tsquery('simple', …)`로 정규 이름과 최대 7개 변형어를 OR로 매칭한 활성 청크 중 **`chunks.id` 순 앞 1000개**의 서로 다른 문서 수. 상한에 닿으면 `doc_mentions_capped=true`이며 그 값은 하한이다. `sort=mentions`는 근사 정렬이다.
- `generate_proposals`는 `dry_run`(저장·언급 계산 없음)과 `skipped_unknown_domain` 카운터를 가진다. 열린 중복/반려 지문 검사 전에 알 수 없거나 비활성인 분야를 건너뛴다. `revoked`/`superseded`는 새 제안을 막지 않는다.
- 제안기 구성은 `app/ontology_review/factory.py::build_proposers(settings)`가 맡는다(PR 3이 LLM 제안기를 여기에 추가).

**알려진 한계 (12절 보강)**
- 규칙 제안기는 분류 체계 키워드에 없는 컴포넌트(Redis, Kafka, F5, 3PAR, Cisco 등)에는 분야를 제안하지 못한다. 실제 시드 75개 중 28개만 분야가 제안된다. 이 공백을 메우는 것이 PR 3(LLM 제안기)의 목적이다.
- 분류 체계 자체의 오탐(예: `Apache Kafka`→Middleware, `Docker`→Kubernetes)은 제안기가 그대로 물려받아 검수 큐에서 사람이 거른다.

**LLM 제안기 세부 규칙 (PR 3)**
- **닫힌 집합과 입력**: 규칙이 분야를 하나도 못 맞춘 컴포넌트만 대상으로 한다. 허용 분야 키는 코드의 분류 체계에서 가져오고(`성능` 제외) 프롬프트에 닫힌 집합으로 준다. 응답은 JSON 배열만 허용하고 보낸 컴포넌트(NFC 정확 일치)·허용 분야 키(또는 null)·0..1 신뢰도만 받는다. 컴포넌트나 분야는 모델 출력으로 생기지 않는다. 컴포넌트 이름·변형어는 데이터로 `BEGIN_DATA`/`END_DATA` 사이 한 줄 JSON에만 넣는다. **LLM 제공자에게 가는 데이터는 컴포넌트 이름과 변형어뿐**이다.
- **마스터 스위치**: `ONTOLOGY_LLM_ENABLED`가 꺼져 있으면 `--llm`/`?llm=true`로도 켤 수 없다. `--no-llm`/`?llm=false`는 이번 실행만 끈다. `dry_run`은 LLM을 호출하지 않고 기록도 쓰지 않는다.
- **물어본 기록**: 테이블 `ontology_llm_asks`(마이그레이션 0028), 키 `(subject, prompt_version)`, 컬럼 `model`, `outcome`(`proposed`/`null`/`discarded`), `asked_at`. 답이 **처리됐을 때만** 기록한다(유효한 분야 → `proposed`, null → `null`, 무효·목록 밖 항목 → `discarded`). 실패한 배치(예외·깨진 JSON·`LLMUnavailable`)의 컴포넌트, 응답에서 빠진 컴포넌트, 호출 상한·시간 제한으로 못 물어본 컴포넌트는 기록하지 않아 다음 실행에서 다시 시도한다. 같은 `prompt_version`에서는 기록된 컴포넌트와 열린 분야 제안이 있는 컴포넌트를 다시 묻지 않는다(미질문 컴포넌트를 이름순으로 이어서 처리하므로 잘린 실행이 굶지 않는다). 다시 묻기: `--retry-llm`/`retry_llm=true`, 또는 `prompt_version`을 올린다. 기록은 제안 저장과 같은 트랜잭션에서 UPSERT한다.
- **3단계 생성**: (1) 짧은 읽기 세션으로 컴포넌트·열린 제안·물어본 기록을 읽는다, (2) LLM 제안기는 DB 연결·락 없이 호출한다, (3) 쓰기 트랜잭션에서 advisory lock을 잡고 열린 중복·반려 지문을 다시 검사한 뒤 제안과 기록을 저장한다.
- **비용·안정 제한**: 온도 0, 실행당 `ONTOLOGY_LLM_MAX_CALLS`, 배치당 `ONTOLOGY_LLM_BATCH_SIZE`, 전체 `ONTOLOGY_LLM_DEADLINE_SECONDS`(새 호출을 시작하지 않을 뿐 진행 중 호출은 끝까지 기다린다), 연속 3개 배치 실패 시 LLM 단계 중단, 키·크레딧 오류(`LLMUnavailable`)면 즉시 중단. 어느 경우든 규칙 제안은 저장된다.
- **제안 기록**: `proposer_kind='llm'`, `proposer_detail={model, prompt_version}`, `confidence`는 모델 자기 보고값, `evidence={rule: "llm_domain_classification", model, prompt_version, reason?}`(`reason`은 평문 200자 이내). **지문은 `(kind, subject, value)`와 고정 근거 `{rule: "llm_domain_classification"}`로만** 계산하므로 신뢰도·reason·모델·프롬프트 버전이 바뀌어도 반려된 제안이 되살아나지 않는다. 자동 확정은 없다.

**투영기 세부 규칙 (PR 4)**
- 플래그 `ONTOLOGY_PROJECT_ENABLED`(기본 꺼짐)는 `cli project`의 **쓰기**만 막는다(종료 코드 4, 드라이버·Postgres 접속 전에 거부). `project --dry-run`과 `verify`는 읽기 전용(READ 세션, Postgres `SET TRANSACTION READ ONLY`)이라 꺼져 있어도 허용되고 락도 잡지 않는다.
- 종료 코드: 0 성공, 1 오류(Neo4j/Postgres 연결·`neo4j` 패키지 없음 등, 부분 적용 없음), 2 사용법, 3 advisory lock 사용 중(아무것도 안 씀), 4 비활성. `verify`는 불일치가 있어도 0이고 `--strict`일 때만 1.
- `Component`는 MATCH만 한다. 그래프에 없는 하위/상위의 사실은 건너뛰고 `skipped_missing_component`(엣지 수)·`missing_components`(이름)로 보고하며 노드는 만들지 않는다. `Domain`은 `ontology_domains`에서 MERGE(`label`, `sort_order`, `active`)하고 `Domain.key` 고유 제약을 첫 쓰기에서 보장한다.
- 투영하지 않고 보고하는 경우: BROADER 사이클(자기 참조 포함, `skipped_cycle`), 한 하위에 확정 상위가 둘(`skipped_conflict`), `ontology_domains`에 없는 분야 값(`skipped_unknown_domain`). Postgres가 이미 막는 상태이므로 방어선이다.
- 쓰기는 Neo4j 트랜잭션 하나(Domain MERGE, 제거, 중복 정리, 추가)이며 상위 교체는 원자적이다. 모든 DELETE는 `WHERE r.tag = 'CONFIRMED'`를 가지며 노드는 지우지 않는다. 엣지는 `MERGE (a)-[r:REL {tag:'CONFIRMED'}]->(b)`로 만들어 비-CONFIRMED 관계와 섞이지 않고 중복되지 않는다. 값은 모두 쿼리 파라미터다.
- `sync_cli`와 같은 advisory lock을 non-blocking으로 잡고(못 잡으면 `skipped_lock`) 항상 해제한다.
- 스키마 v2(`version: 2`): `Domain`, `IN_DOMAIN`, `BROADER`, `C-REL-TAG`에 `CONFIRMED`. 감사 규칙 `BROADER_CYCLE`은 깊이 상한 20(`BROADER_CYCLE_MAX_DEPTH`)이고 그보다 긴 사이클은 잡지 못한다.
- `verify`는 `missing_in_graph`, `extra_in_graph`(중복 복사본 포함), `unprojectable`(확정이지만 Component 노드가 없어 투영 불가 — 보고만 하고 `ok`에는 영향 없음)을 낸다.
- 안전장치(PR 4 리뷰 반영): **제거 가드** — 그래프에 `CONFIRMED` 엣지가 있고 확정 집합이 비었거나, 제거 수가 `REMOVAL_FLOOR`(10)와 기존 엣지의 `REMOVAL_FRACTION`(50%)를 **모두 초과**하면 `project`는 쓰기 전에 중단하고 종료 코드 5(`--allow-large-removal`로만 통과; 정확히 10건·정확히 50%는 통과, 마지막 확정 철회도 override 필요). 추가는 막지 않는다. `--dry-run`은 중단하지 않고 같은 경고를 출력한다. **대상 출력·확인** — 모든 `project`/`verify`는 `neo4j: host:port`, `postgres: host:port/db`(자격 증명 제외)를 출력하고, `project` 쓰기는 `--yes`가 없으면 계획만 출력하고 종료 코드 2로 끝난다. 종료 코드는 0/1/2(사용법 또는 `--yes` 없음)/3/4/5다. `app.settings`의 `NEO4J_URI` 기본값이 개발 Neo4j(8579)이므로 이 확인이 필요하다.
- 이름 매칭은 정확한 문자열 일치다(대소문자·NFC 차이는 `skipped_missing_component`). 쓰기 트랜잭션은 60초 제한이며 초과 시 전부 롤백되고 종료 코드 1이다(Domain당 엣지 수만 건 이상이면 제한에 닿을 수 있음 — 현재 규모는 해당 없음). `BROADER_CYCLE` 감사는 깊이 20 한계가 있다(투영기는 깊이 무관하게 사이클을 건너뜀). `verify`는 무효로 건너뛴 확정 행을 `unprojectable_invalid`(건수 전체, 목록 최대 20, 사유 포함)로 보고하고 `--strict`는 이 값이 0보다 크면 1을 낸다. 컨테이너 환경변수는 생성 시 고정이므로 `ONTOLOGY_PROJECT_ENABLED` 변경은 `docker compose up -d api`(재생성)가 필요하다.

## 14. 확장: 사람 제안 입력, 바로잡기, 상하위 보강 (2026-12-16 확정)

운영에서 5단계(LLM 제안)까지 수행한 뒤 "분야 선택 제안밖에 보이지 않는다"는 피드백이 있었다. 원인은 (a) LLM 제안기가 분야만 제안하고, (b) 상하위는 이름 포함 규칙(`NetApp_Cluster` ⊃ `NetApp`)에서만 나와 거의 생기지 않으며, (c) 화면에서 새 제안을 입력할 수 없어 전문가가 오분류를 바로잡거나 계층을 만들 수 없기 때문이다. 이를 위해 아래를 추가한다. **새 마이그레이션은 없다**(기존 테이블과 `evidence` JSON 사용).

### 14.1 화면에서 사람 제안 입력과 목록 필터
- 검수 화면에 **"새 제안"** 폼: 종류(분야 소속 / 상위 컴포넌트) → 컴포넌트(이름 검색) → 값(분야 선택 / 상위 컴포넌트 검색) → 사유(필수). `POST /v1/ontology/proposals`(기존, author+)를 호출한다. 제안자는 사람으로 기록되고, 제안은 해당 분야 담당자의 큐로 간다. 제안자가 확정을 대신하지 않는다(확정은 항상 별도 담당자 판정).
- **컴포넌트 이름은 `lexicon_terms`에 있어야 한다**(서버 검증, 400). 상위 값도 동일. 분야는 활성 분야여야 한다. 오타·임의 문자열이 큐와 그래프에 들어가는 것을 막는다.
- 신규 `GET /v1/ontology/components?q=&limit=`(공개 읽기, 플래그 적용): `lexicon_terms`의 정규 이름 부분 일치 검색(상한 있음, 정렬 결정적, 바인딩 파라미터). 폼의 자동완성 용도.
- `GET /proposals`에 필터 `proposer_kind`(rule|llm|human)와 `q`(대상 컴포넌트 이름 부분 일치)를 추가. 화면에 종류·제안자·이름 검색 필터를 둔다(분야 소속과 상하위가 섞여 보이는 문제 해소).

### 14.2 바로잡기 (correct)
- **의미:** 틀린 제안(대기)이나 틀린 확정을 **반려/철회하면서 올바른 값으로 교체 제안을 한 번에 올린다.** 교체 제안은 사람 제안(`proposer_kind=human`)으로 `proposed` 상태이며, 올바른 값의 분야 담당자가 확정한다(다른 분야 소속을 다른 분야 전문가가 확정하지 못하게 하는 원칙 유지). 자동 확정 없음.
- `POST /v1/ontology/proposals/{id}/correct` — 본문: `nonce`, `rationale`(필수), `new_value`, `new_domain_key`(분야 소속은 `new_value`와 같아야 함; 상위는 하위 컴포넌트의 분야), `decided_by`(인증 꺼짐일 때만). 권한·nonce는 **기존 제안의 분야 담당자**(`ActorDecision.name`으로 nonce 발급과 동일). 한 트랜잭션에서 (1) 기존 제안을 `proposed`면 `reject`, `confirmed`면 `revoke`(사유 기록, 판정 행 추가), (2) 교체 제안 생성(`evidence.corrects = <기존 id>`, `evidence.correction_reason`). 하나라도 실패하면 전체 롤백(예: 교체 제안이 이미 열린 제안과 중복이면 409 — 기존 제안은 그대로).
- 허용 범위: `component_domain`은 값(분야) 교체, `component_broader`는 상위 교체(같은 분야 안이면 기존 `modify`로도 가능하지만 `correct`는 다른 분야로의 이관도 허용). `superseded`/`rejected`/`revoked` 제안에는 불가(409). 교체 값이 기존 값과 같으면 422. 새 값은 14.1의 검증(컴포넌트·분야 존재)을 통과해야 한다. 상위 교체가 사이클을 만들 수 있는 경우는 확정 시점에 기존 사이클 검사가 거른다.
- 화면: 모든 카드(대기·확정됨)에 **"바로잡기"** 버튼. 분야 카드는 분야 선택, 상위 카드는 상위 컴포넌트 검색·선택, 사유 필수. 결과 토스트에 교체 제안이 어느 분야로 갔는지 표시. 교체 제안 카드에는 "교정: <기존 카드> 대체" 표시.

**구현 세부 (PR 5).** 스펙이 열어 둔 부분에서 내린 결정:
- **지문(fingerprint) 규칙:** `correct`의 교체 제안은 이전에 반려된 같은 (kind, subject, value) 지문이 있어도 **허용**한다. 사람이 명시적으로 요청한 값이고, 지문에는 `evidence.corrects`가 들어가 생성기의 지문과 같아질 수도 없다. 열린 제안(proposed·confirmed) 중복만 막는다(409).
- **응답 형태:** `{old: <제안>, replacement: <제안>, verdict: <기존 제안에 기록된 반려/철회 판정>}`.
- **오류 코드:** 입력·사전/분야 검증 400, nonce 403, 없는 제안 404, 기존 제안 종료·교체 제안 중복·**`new_domain_key`에 활성 담당자 없음(리뷰 반영: 아무도 확정할 수 없는 교체 제안을 막는다)** 409(**nonce 소모를 포함해 전부 롤백**), 교체 값이 기존 유효 값(`current_value` 우선)과 같으면 422. `component_domain`의 `new_value != new_domain_key`는 `POST /proposals`와 같이 400.
- **잠금:** 기존 제안 행을 `FOR UPDATE`로 잠근다(반려/철회 경로와 같다). 확정 어드바이저리 락은 잡지 않는다 — 아무것도 확정하지 않고(철회는 간선 제거, 교체는 `proposed`), 그래서 사이클·이중 상위를 만들 수 없다. 서로 다른 두 기존 제안이 같은 교체 제안으로 몰리면 유니크 인덱스가 한쪽을 409로 만든다.
- **교체 제안의 subject는 다시 사전 검증하지 않는다**(기존 제안의 subject를 그대로 승계). 새 값(상위)과 새 분야만 검증한다. 새 사람 제안(`POST /proposals`)의 subject는 사전에 있어야 하고, NFD 입력은 사전의 NFC 철자로 저장된다.
- **`GET /components`:** `limit`은 문자열로 받아 서비스가 1..50을 검증한다(422가 아니라 400). 정렬은 `lower(canonical) COLLATE "C"`(접두 일치 우선) — DB 로케일과 무관하게 결정적. `GET /proposals`의 `q`·`proposer_kind`도 서비스에서 검증(400).
- **화면:** 교체 제안 카드의 "교정" 배지는 `evidence.corrects`로 판단하고, 기존 제안의 이력은 `GET /proposals/{corrects}`로 지연 로드한다(기존 제안 쪽에는 새 필드를 만들지 않았다 — 마이그레이션·응답 변경 없음).

### 14.3 상하위 규칙 보강 (별칭 인식)
- 이름 포함 규칙이 후보의 **변형어(variants)** 도 별칭으로 본다. 예: `SKE_K8S`는 정규 이름 `Kubernetes`가 아니라 변형어 `k8s`를 가진 컴포넌트 아래로 제안된다. 토큰화·주 분야·가장 긴 일치 규칙은 그대로이며, 근거에 `matched_alias`(어느 별칭으로 맞았는지)를 기록한다. 하위 컴포넌트가 자기 변형어로 후보를 포함하는 경우는 보지 않는다(오탐 방지; 정규 이름 기준). 개발 시드(`data/seeds/lexicon/core.json`)에서 개선 전후 상위 제안 건수와 의심 사례를 측정해 보고한다.

### 14.4 LLM 상하위 제안기
- **대상:** 분야가 **사람에 의해 확정된**(`component_domain`, `confirmed`) 컴포넌트 중 확정된·대기 중인 상위 제안이 없는 것. 후보(선택지)는 **같은 분야로 확정된 다른 컴포넌트**(닫힌 집합)이며 LLM은 그중 하나 또는 `null`만 고를 수 있다. 확정된 분야가 없으면 아무것도 묻지 않는다(분야 확정이 선행 조건).
- 제안: `kind=component_broader`, `proposer_kind=llm`, `domain_key`=하위의 확정 분야, 근거 `{rule:"llm_broader_selection", model, prompt_version}`. 자동 확정 없음. 응답 검증(대상·후보 일치, NFC, null 허용, 신뢰도 범위, 중복 폐기), 프롬프트 주입 방어(데이터 블록 이스케이프), 호출 상한·배치·시한·연속 실패 차단, 질문 기록(`ontology_llm_asks`, **프롬프트 버전 `broader-v1`**로 분야 분류 기록과 구분)·`--retry-llm`은 PR 3의 분야 LLM 제안기와 같은 방식이다. 이미 확정된 사이클을 만들 후보는 제안 전에 거른다.
- 설정: `ONTOLOGY_LLM_BROADER_ENABLED`(기본 꺼짐; `ONTOLOGY_LLM_ENABLED`가 켜져 있어야 동작). CLI `generate`가 둘 다 켜져 있으면 분야 단계 → 상위 단계 순으로 실행하고, `--no-llm`은 둘 다 끈다. 상위 단계에서는 LLM에 **컴포넌트 이름·변형어와 같은 분야 후보 이름·변형어만** 보낸다(그 외 데이터 없음). 실제 LLM 호출은 개발 환경에서도 검증되지 않았으며 가짜 클라이언트 테스트 기반이다.

### 14.5 PR 분할
| PR | 내용 |
|---|---|
| 5 | 14.1 사람 제안 폼·필터·컴포넌트 검색, 14.2 바로잡기(백엔드+화면) |
| 6 | 14.3 별칭 인식 규칙, 14.4 LLM 상하위 제안기 |

### 14.6 구현 세부 (PR 6)
결정 근거와 측정 결과. 앞 절과 다르면 이 절이 우선한다. 새 마이그레이션 없음.

**최종 규칙 (리뷰 반영, 아래 항목과 다르면 이 항목이 우선)**
- **정규 이름 우선**: 정규 이름으로 맞는 상위 후보가 있으면 별칭은 보지 않는다(별칭이 더 길어도). 별칭은 정규 이름 후보가 하나도 없는 컴포넌트에만 쓰이며(별칭끼리는 토큰 수 → 글자 수 → casefold), 따라서 PR 6 이전에 상위가 있던 컴포넌트는 정확히 같은 상위를 받고 새 링크는 이전에 상위가 없던 컴포넌트에만 생긴다. 현실적 57개 세트 측정: 이전 상위 28개 모두 유지, 새 링크 6개(전부 상위 없던 컴포넌트); 최초 구현은 이 중 5개를 다른 부모로 옮겼다.
- **경쟁하는 상위 금지**: `generate_proposals`는 `component_broader` 초안(규칙·별칭·LLM 모두)을 그 대상에 이미 열린(`proposed`) 또는 확정(`confirmed`) 상위 제안이 **어떤 값으로든** 있거나 같은 실행에서 앞선 초안이 있으면 건너뛴다(`skipped_duplicate`). 이전에는 같은 값만 중복으로 막혔으므로 새 안전장치이며, 확정을 대체(supersede)하는 두 번째 상위가 생기지 않게 한다. 반려·철회·대체는 열린 제안이 아니다.
- **같은 실행의 규칙 → LLM**: 상하위 LLM 단계는 앞 단계(규칙)가 같은 실행에서 저장하게 될(활성 분야, 열린 중복 아님, 반려 지문 아님) 상위 초안이 있는 대상을 묻지 않는다(`excluded_same_run`). 반려 지문 때문에 저장되지 않을 규칙 초안의 대상은 LLM이 물을 수 있다.
- **후보 200개 순위(개정)**: ① 정규 이름·변형어가 배치 하위의 토큰 연속 부분열인 후보, ② 토큰을 공유하는 후보를 분야 후보 내 역문서빈도(드문 토큰 먼저), ③ 나머지 casefold 이름순. 알파벳 대체 순위는 큰 분야에서 뒤에 오는 진짜 상위를 체계적으로 놓쳤다(560개 구성원 합성 분야에서 58% 누락 → 0%).
- `matched_alias`는 NFC·공백 정리해서 저장한다(근거 전용, 지문에는 영향 없음).

**별칭 규칙**
- 상위 후보의 변형어를 정규 이름과 같은 방식(`tokenize`)으로 별칭화한다. 후보당 가장 좋은 별칭(토큰 수 → 글자 수 → 정규 이름 우선)을 고르고, 후보 간에는 별칭 토큰 수 → 별칭 글자 수 → 후보 이름 casefold 순이다. 정규 이름만 있을 때의 결과는 이전과 동일하다.
- **지문**: `evidence`에 `matched_alias`를 추가했지만 `ProposalDraft.fingerprint_evidence`를 예전 근거 `{rule, contained, primary_domain}`으로 고정했다. 그래야 (a) 별칭 규칙 이전에 반려된 `name_containment` 제안이 같은 (subject, value)로 다시 나와도 반려 지문과 일치해 재제안되지 않고, (b) 어떤 별칭으로 맞았는지가 바뀌어도 지문이 바뀌지 않는다. 열린 제안은 (kind, subject, value) 키로 이미 중복 처리된다. 별칭 때문에 처음 나오는 (subject, value)는 새 제안이다.
- **안전장치(근거)**: 변형어 별칭은 ASCII 3자 미만(`go`, `db`, `fs`, `rx`)·숫자뿐이면 무시하고, 다른 컴포넌트도 같은 토큰을 가지면(정규 이름 또는 변형어) 모호하므로 무시하며, 후보의 정규 이름 토큰 수가 하위보다 **엄격히 적을 때만** 인정한다(별칭 링크가 항상 길이 순으로 줄어 사이클이 구조적으로 불가능). 정규 이름은 이전처럼 필터하지 않는다(`F5`, `ZS`, `MSA` 등 짧은 정규 이름 유지). 한글 별칭은 2자 이상 허용(`넷앱`).
- **시드 측정(`data/seeds/lexicon/core.json`, 75개)**: 상위 제안 2건(`NetApp_Cluster`, `NetApp_E_EF` → `NetApp`) → 3건. 새 링크 `SKE_K8S → Kubernetes`(`k8s`). 안전장치를 꺼도(짧은 별칭 필터, 모호성 필터 모두) 이 시드의 결과는 같아 시드 기준 의심 사례는 없다. 안전장치는 시드가 아니라 단위 테스트의 합성 사례(`db`/`go`/`1234`, 두 컴포넌트가 가진 같은 별칭 등)로 검증한다.

**LLM 상하위 제안기**
- 새 모듈 `llm_broader.py`(`LLMBroaderProposer`, `BroaderContext`, `build_broader_prompt`, `parse_broader_response`). 이스케이프 도우미는 분야 단계의 `_json_line`(기존 `_data_line`에서 추출)을 공유한다. 프롬프트의 JSON 객체는 `{domain, components:[{component, variants}], candidates:[{name, variants}]}`.
- **예산은 분야 단계와 합산**한다. `generate_proposals`가 앞 단계의 `calls`·`elapsed`를 `calls_used`·`elapsed_used`로 넘기고, 앞 단계가 `unavailable`이면 `prior_unavailable`로 호출 없이 건너뛴다. 이유: 운영자가 지정한 `ONTOLOGY_LLM_MAX_CALLS`는 비용 상한이므로 단계를 늘려도 한 번의 실행이 넘으면 안 된다. 별도 예산은 두지 않았다.
- **물어본 기록 인코딩**: PK `(subject, prompt_version)`에 분야가 없으므로 prompt_version을 `broader-v1:<분야 키>`로 저장한다(`prompt_version`은 VARCHAR(64)이므로 분야 키가 53자를 넘으면 그 분야를 건너뜀). 읽을 때는 `prompt_version LIKE 'broader-v1:%'`(autoescape)로 읽어 `(subject, domain)` 집합으로 만든다. 한 컴포넌트가 여러 분야에서 확정된 경우 분야마다 따로 묻고 기록한다.
- **구성**: `generate_proposals`는 `domain_scoped` 속성이 있는 제안기에 대해 1단계 읽기 세션에서 `load_context`(확정 분야 구성원, 열린 상위 제안 대상, 확정된 상위 관계, 물어본 기록)를 부른다. 이 컨텍스트는 읽는 시점 스냅숏이므로 같은 실행에서 확정된 분야는 반영되지 않는다.
- **후보 200개 제한**: 분야 구성원이 200개를 넘으면 배치의 이름·변형어와 토큰을 공유하는 후보를 우선, 그다음 casefold 이름순으로 200개(결정적). 모델이 그 목록 밖(분야에는 있지만 이 프롬프트에는 없는) 이름을 답하면 폐기한다.
- **사이클**: 확정된 상위 관계만 본다. 후보 선택 후 `subject`가 `parent`의 확정 조상 사슬에 있으면 제안하지 않고 `skipped_cycle`, 기록은 `discarded`. 같은 실행 안의 두 LLM 제안끼리는 검사하지 않는다(확정 시점 검사가 막는다).
- **보고서**: 분야 단계의 `llm` 딕셔너리는 키가 그대로이고(기존 정확 일치 테스트 유지), 상하위 단계가 구성되었을 때만 `llm.broader`가 추가된다. dry-run은 `{"skipped_dry_run": true}` 그대로.
- 실제 LLM 호출은 하지 않았다(가짜 클라이언트만).
