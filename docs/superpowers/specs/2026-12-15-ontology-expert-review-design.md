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
