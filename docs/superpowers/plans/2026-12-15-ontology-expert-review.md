# 온톨로지 분야별 전문가 확정 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development. 스펙: `docs/superpowers/specs/2026-12-15-ontology-expert-review-design.md` — **구현 전에 반드시 읽는다.** 이 계획은 파일 구조·인터페이스·규칙·테스트 목록을 정의하고, 코드는 구현자가 TDD로 작성한다(테스트를 먼저 쓰고 실패를 확인한 뒤 구현).

**Goal:** 자동 제안(컴포넌트의 분야 소속·상하위)을 분야 담당자가 UI에서 판단·확정하고, 확정 결과를 Neo4j에 투영한다.

**Architecture:** 결정(`decisions`) 확정 층의 규칙(추가 전용 판정, 단회 nonce)을 온톨로지 제안에 적용한다. 제안기는 교체 가능한 인터페이스(규칙 + LLM). 확정 이력은 Postgres, 확정 결과만 멱등 투영기가 Neo4j에 반영한다.

**Tech Stack:** FastAPI, SQLAlchemy 2, Alembic, Postgres, Neo4j 5.26, pytest, 바닐라 HTML/JS.

---

## 공통 규칙 (모든 PR)

- 브랜치는 PR마다 `main`에서 새로 딴다. 커밋 메시지 끝에 `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- 테스트는 repo venv로 `cd apps/api && ../../.venv/bin/python -m pytest ... -p no:cacheprovider`. DB 테스트는 환경변수가 없으면 skip되어야 하고(모듈 import 가능), 스크래치 DB에서만 실행한다.
- **TDD 증거:** 구현 전 실패 실행 요약을 보고서에 붙인다.
- 리뷰에서 받은 교훈(앞선 작업에서 실제로 버그/구멍이 나온 항목): 식별자·SQL·Cypher에 값을 끼워 넣지 않는다(바인딩), 단언은 부분 문자열이 아니라 구조·정확한 값, 변이(조건 반전·분기 삭제)가 테스트에 잡혀야 한다, 오류 경로(잘못된 입력은 SchemaError/4xx이지 raw 예외가 아님)를 테스트한다.
- 스크래치 인프라(읽기/쓰기 허용): Neo4j `bolt://localhost:17687`(`neo4j`/`citecgraph`), Postgres는 `scripts/scratch_db_test.sh`/환경변수 `CONFLUENCE_SYNC_TEST_DATABASE_URL`·`GRAPH_TEST_DATABASE_URL` 패턴(구현자가 스크립트를 읽어 확인). **개발 인스턴스(포트 8579 Neo4j, 8574 Postgres)에는 쓰지 않는다.** neo4j 드라이버는 repo venv에 없으므로 `PYTHONPATH=/tmp/claude-1000/-home-citec-dev-citec-kb/1de3b37f-1499-4318-95b8-1b73392d1afe/scratchpad/neo4j_only`를 앞에 붙인다.

---

## PR 1 — 핵심: 모델·서비스·API·규칙 제안기 (`feat/ontology-review-core`)

**Files**
- Create: `apps/api/alembic/versions/20261215_0027_ontology_review.py` (revision `20261215_0027`, down `20261114_0026`; 마지막 리비전을 확인해 맞춘다)
- Modify: `apps/api/app/db/models.py` (5개 모델 추가; 결정 모델 근처 패턴 참고)
- Create: `apps/api/app/ontology_review/__init__.py`, `service.py`, `proposers.py`, `authz.py`, `cli.py`
- Create: `apps/api/app/routers/ontology_review.py` (+ `app/main.py`에 등록)
- Modify: `apps/api/app/settings.py` (`ONTOLOGY_REVIEW_ENABLED`=false, `ONTOLOGY_ADMIN_OVERRIDE`=false; LLM 플래그 `ONTOLOGY_LLM_ENABLED`·`ONTOLOGY_LLM_MAX_CALLS`와 CLI `--no-llm`은 PR 3에서 추가)
- Create: `docs/ONTOLOGY_REVIEW.md`(사용법·API·운영 절차 초안; 이후 PR이 갱신)
- Tests: `apps/api/tests/test_ontology_review_*.py`

**Task 1.1 마이그레이션과 모델**
- 스펙 3절의 5개 테이블. `ontology_domains`는 `app.frames.citec_taxonomy`의 11개 분야 키로 마이그레이션에서 시드(키 문자열을 그 모듈에서 읽어 하드코딩과 일치하는지 테스트).
- `ontology_verdicts`에 `BEFORE UPDATE OR DELETE` 트리거(`20261105_0021_decisions.py`의 `decision_verdicts_immutable` 패턴). downgrade는 트리거와 테이블을 지운다.
- CHECK 제약: `kind`, `status`, `proposer_kind`, `verdict` 허용 값. 부분 유니크 인덱스 `uq_ontology_open_proposal (kind, subject, value) WHERE status IN ('proposed','confirmed')`.
- 테스트(스크래치 Postgres, skip 가능): upgrade/downgrade, 트리거(직접 SQL UPDATE/DELETE 실패), CHECK 위반, 부분 유니크.

**Task 1.2 서비스 계층 (`service.py`)** — 모든 함수는 SQLAlchemy 세션을 `session_scope()`로 연다(기존 `decisions/service.py` 패턴).
- 전이표(선언형 dict) `_TRANSITIONS`, 오류 클래스 `OntologyError(status_code, detail)`(404/409/403/400/422).
- `list_domains()`, `list_proposals(domain, status, kind, sort, limit, offset)`, `get_proposal(id)`(근거·판정 이력 포함), `confirmed_state()`, `metrics()`(분야별 상태별 건수, 담당자 수, 담당자 없는 분야 목록).
- `issue_nonce(proposal_id, actor)` / `_consume_nonce(...)`: 단회·60초·제안 한정, 사용 시 `used_at` 기록.
- `record_verdict(proposal_id, verdict, *, final_value, rationale, decided_by, auth_via, nonce, acted_as_admin)`: 제안 행 `FOR UPDATE`, 전이표 검사, 규칙(스펙 4절): `reject`/`modify`는 `rationale` 필수; `modify`는 `component_broader`에서만, `final_value`가 같은 `domain_key`에 속한 기존 컴포넌트여야 함; `confirm`/`modify`가 `component_broader`이면 같은 `subject`의 기존 확정을 `superseded`로, **사이클 검사**(후보 상위를 따라 올라가 `subject`에 닿으면 422); `revoke`는 `confirmed`만. 판정 행 추가 후 제안 상태 갱신.
- `create_human_proposal(kind, subject, value, domain_key, rationale, proposed_by)`.
- `add_expert/remove_expert/list_experts`(관리자용), 담당자 비활성은 삭제 대신 `active=false`.
- 테스트(스크래치 Postgres): 각 전이, 허용되지 않는 전이 409, 동시 판정(두 스레드 → 하나 성공·하나 409), 사이클 거부(직접·간접), 상위 대체, `modify` 제약, nonce(단회·만료·다른 제안 거부), 반려 후 같은 지문 재제안 차단은 Task 1.4에서.

**Task 1.3 권한 (`authz.py`)**
- `authorize_domain_action(principal, auth_mode, domain_key, decided_by, settings) -> ActorDecision(name, auth_via, acted_as_admin)`:
  - 인증 켜짐: `senior|admin` 역할 필요, `principal.name`으로 덮어씀. 명단(활성) 일치 필요. admin은 `ONTOLOGY_ADMIN_OVERRIDE`가 true일 때만 대행(`acted_as_admin=true`).
  - 인증 꺼짐: `decided_by` 필수(공백만이면 400), 명단 이름 문자열 일치 필요(대소문자·앞뒤 공백 정규화), `auth_via="anonymous"`.
  - 담당자가 한 명도 없는 분야는 어느 쪽이든 거부(403, "담당자 미등록").
- 기존 `app/auth/deps.py`의 `require_roles`/`get_principal` 패턴을 따른다.
- 테스트: 위 모든 분기(명단 외/명단 없음/admin 대행 on·off/인증 off 이름 대조/빈 `decided_by`), 대소문자·공백 정규화.

**Task 1.4 규칙 제안기와 생성 (`proposers.py`)**
- `ProposalDraft`(dataclass: kind, subject, value, domain_key, proposer_kind, proposer_detail, confidence, evidence), `Proposer` 프로토콜 `propose(components: list[Component]) -> list[ProposalDraft]`, `Component(canonical, variants)`.
- `RuleProposer`: 분야는 `citec_taxonomy`의 `tag_citec_domains`(없으면 `_CITEC_DOMAIN_HINTS`)를 정규 이름+변형어에 적용, `성능`은 소속 분야에서 제외, 근거에 `{rule, matched_keywords}`. 상위는 같은 분야 후보 중 이름에 **단어 단위**로 포함된 가장 긴 다른 컴포넌트(자기 자신 제외, 부분 문자열 오탐 방지: "Oracle"이 "Oraclevm"에 맞지 않음), `component_broader`의 `domain_key`는 하위의 규칙 제안 분야(없으면 제안하지 않음).
- `generate_proposals(session, proposers, *, components=None) -> GenerationReport(created, skipped_duplicate, skipped_rejected, per_domain)`: 컴포넌트는 `lexicon_terms`에서 읽음. 열린 제안과 같은 (kind, subject, value)는 건너뜀. **반려된 제안과 같은 지문이면 건너뜀**(지문 = sha256(kind|subject|value|근거 정규화 JSON)). 한 번에 한 트랜잭션, 부분 실패 시 롤백.
- 테스트(스크래치 Postgres + 순수 단위): 분야 규칙 표(각 11개 중 대표 사례, `성능` 제외), 상위 포함 규칙(단어 경계, 최장 일치, 분야 불일치 제외), 중복 방지, 반려 지문 재제안 차단 및 근거 변경 시 허용, 멱등(두 번 실행해도 건수 같음).

**Task 1.5 API와 설정 (`routers/ontology_review.py`)**
- 스펙 6절의 엔드포인트. 플래그 꺼짐이면 모든 `/v1/ontology/*`가 404(`detail="ontology review disabled"`). 입력 검증(pydantic), 오류는 `OntologyError` → HTTPException 변환.
- `GET /proposals`의 `sort=mentions`: `lexicon`/문서 본문에서 컴포넌트 언급 빈도로 정렬 — 비용이 크면 `evidence.doc_mentions`(제안 생성 시 계산해 저장)를 정렬 키로 쓴다(구현자가 선택하고 이유를 보고).
- `docs/ONTOLOGY_REVIEW.md` 초안: 개요, 플래그, API 표, 운영 절차(담당자 등록 → 생성 → 확정), 한계(인증 꺼짐).
- 테스트: TestClient, `AUTH_MODE=off`와 켜짐 둘 다(기존 `test_decisions_db.py` 패턴), 각 엔드포인트 정상/오류(404 비활성, 403, 409, 422, 400), nonce 발급→판정 왕복, 담당자 없는 분야 경고가 `metrics`에 나오는지.

**Task 1.6 CLI (`cli.py`)**: `python -m app.ontology_review.cli generate [--no-llm] [--dry-run]`, `experts add|remove|list`. `--dry-run`은 저장 없이 건수만 출력. 테스트: 인자 파싱, dry-run 무저장.

**완료 기준:** `pytest tests -k "ontology_review"` 통과(DB 테스트는 스크래치에서 통과 확인), 기존 전체 스위트 회귀 없음, 변이 검증(전이표 조건 반전, 권한 분기 삭제, 사이클 검사 삭제, nonce 소진 삭제가 테스트에 잡힘).

---

## PR 2 — 화면 (`feat/ontology-review-ui`, PR 1 머지 후 `main`에서)

**Files:** Create `apps/web/public/ontology.html`; Modify `apps/web/public/admin.html`(지식 관리 탭 추가); Modify `docs/ONTOLOGY_REVIEW.md`.
- `ontology.html`: 스펙 7절. `decision.html`의 `api()` 헬퍼·nonce 흐름·오류 표시·자기 신고 입력 패턴을 재사용. 분야 탭 + 대기 건수 배지(`/metrics`), 카드 큐, 확정/반려/수정(사유 필수, 수정은 같은 분야 컴포넌트 선택 목록), 확정 이력 표시(`acted_as_admin`, 자기 신고). 기능 꺼짐(404) 시 안내 문구. 모든 값은 `esc()`로 이스케이프(XSS).
- `admin.html`: 기존 탭 마크업/JS 패턴(`data-tab`, `tab-panel`)을 따라 "온톨로지 확정" 탭: 담당자 명단(분야별 목록/추가/비활성), 제안 생성 실행(`POST /generate`)과 결과, 담당자 없는 분야 경고, 분야별 상태 건수.
- **검증(필수):** 스크래치가 아니라 로컬 API를 띄워(또는 개발 컨테이너의 bind-mount된 화면) 브라우저(claude-in-chrome)로 직접 확인: 담당자 등록 → 제안 생성 → 분야 선택 → 확정/반려/수정 → 이력 표시, 오류 경로(비담당자, 만료 nonce). 스크린샷은 저장소 밖에 둔다.
- 정적 검사: 화면 JS를 `node --check`(가능하면)로 문법 확인, 이스케이프 누락 grep.

## PR 3 — LLM 제안기 (`feat/ontology-review-llm`)

**Files:** Modify `apps/api/app/ontology_review/proposers.py`(또는 `llm_proposer.py`), `app/ontology_review/cli.py`, `docs/ONTOLOGY_REVIEW.md`; Tests `test_ontology_review_llm.py`.
- `LLMProposer(client, *, max_calls, batch_size, model_id, prompt_version)`: 규칙이 분야를 못 맞춘 컴포넌트만 입력. 프롬프트는 분야 키 목록을 닫힌 집합으로 제시하고 JSON(`[{"component": ..., "domain": <키|null>, "confidence": 0~1}]`)만 요구. 응답 파싱·검증: 목록 밖 분야/컴포넌트는 폐기, `confidence` 범위 검사, 잘못된 JSON은 그 배치를 건너뛰고 오류를 `GenerationReport`에 집계. 온도 0, 호출 수 상한 초과 시 중단.
- `LLMClient` 프로토콜로 주입(`app/llm.py` 등 기존 호출 경로를 어댑터로 감싼다. 구현자가 읽고 가장 맞는 것을 선택, 크레딧·키가 없으면 `LLMUnavailable`). **실제 호출 없이 가짜 클라이언트로 테스트**하고, 키가 있으면 한 건 스모크를 선택적으로 실행(보고에 명시).
- `ONTOLOGY_LLM_ENABLED=false`면 CLI/API가 LLM 제안기를 구성하지 않는다. `--no-llm` 지원.
- 테스트: 닫힌 집합 밖 값 폐기, 잘못된 JSON, 부분 배치 실패, 호출 상한, 비활성, 모델·프롬프트 버전 기록, 프롬프트 인젝션(컴포넌트 이름에 지시문이 들어 있어도 출력 검증으로 무해), LLM 실패 시 규칙 제안은 영향 없음.

## PR 4 — 투영·스키마 v2·감사 (`feat/ontology-review-projection`)

**Files:** Create `apps/api/app/ontology_review/projector.py`, `cli` 서브명령 `project|verify`; Modify `ontology/schema.yaml`, `apps/api/app/graph/neo4j_client.py`(`_CONSTRAINTS`에 `("Domain","key")`), `apps/api/app/ontology/validator.py`(`BROADER_CYCLE`), `apps/api/tests/test_ontology_code_consistency.py`, `docs/ONTOLOGY_AUDIT.md`, `docs/ONTOLOGY_REVIEW.md`; Tests `test_ontology_review_projection*.py`.
- 스키마 v2: 클래스 `Domain`(키 `key`), 관계 `IN_DOMAIN`(Component→Domain), `BROADER`(Component→Component), `C-REL-TAG` 값에 `CONFIRMED` 추가. **`schema.yaml` 변경 후 일치 테스트가 통과해야 한다**(`_CONSTRAINTS` 갱신, 투영기가 쓰는 라벨·관계 이름 검사를 일치 테스트에 추가).
- `projector.project(driver, session_factory, *, dry_run=False) -> ProjectionReport(added, removed, unchanged, skipped_lock)`: Postgres 현재 확정 상태를 읽고, Neo4j의 `tag='CONFIRMED'`인 `IN_DOMAIN`/`BROADER`와 비교해 차이만 적용(MERGE/DELETE 모두 파라미터 바인딩). `Domain` 노드는 `ontology_domains`에서 MERGE. 비-`CONFIRMED` 관계는 절대 건드리지 않는다(Cypher의 `WHERE r.tag = 'CONFIRMED'`). 같은 advisory lock(`app.graph.sync_cli._ADVISORY_LOCK_KEY`)을 non-blocking으로 잡고 못 잡으면 `skipped_lock`. `ONTOLOGY_PROJECT_ENABLED=false`면 실행 거부(`--force` 없음).
- `verify`: Postgres 확정 집합과 그래프 `CONFIRMED` 관계의 차이를 보고(읽기 전용).
- `BROADER_CYCLE` 감사 규칙: `MATCH (c:Component)-[:BROADER*1..N]->(c) RETURN count(DISTINCT c)`(N은 상한 상수), 읽기 전용 가드 통과, severity `error`.
- 테스트(스크래치 Neo4j + Postgres, 태그 노드만 생성/정리, 전후 전역 건수 동일 확인): 투영 멱등(두 번 실행 시 변경 0), 철회/대체 시 제거, 비-`CONFIRMED` 관계 불변, 락 보유 시 건너뜀, 비활성 플래그, `verify` 불일치 검출, 감사 `BROADER_CYCLE` 검출, 변이 검증, 스키마 감사 `UNDECLARED_*` 0 유지(새 관계가 스키마에 있는지).

---

## 최종 검증과 마무리 (모든 PR 머지 후)

1. 전체 API 스위트 회귀(실패는 `main`과 비교해 사전 존재 여부 판별).
2. 스크래치(또는 허용 시 개발)에서 종단 시나리오: 담당자 등록 → 제안 생성(규칙) → 확정 → 투영 → 감사(`schema v2`, 위반 0) → `verify` 일치.
3. 운영 반영 절차 문서화(`docs/ONTOLOGY_REVIEW.md` 마지막 절): 코드 배포(`git_pull_deploy.sh`, 이번에는 `api` 재시작 필요), 마이그레이션 확인, 플래그 순서, 담당자 등록, 롤백.
