# 온톨로지 분야별 전문가 확정 (Ontology expert review)

설계: `docs/superpowers/specs/2026-12-15-ontology-expert-review-design.md`, 계획: `docs/superpowers/plans/2026-12-15-ontology-expert-review.md`.
이 문서는 PR 1(핵심: 모델·서비스·API·규칙 제안기·CLI)과 PR 2(화면)까지 반영한다. 이후 PR이 갱신한다.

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
| `ONTOLOGY_LLM_ENABLED` | `false` | 켜면 `generate`가 LLM 제안기도 실행한다(규칙이 분야를 못 맞춘 컴포넌트만). 이 플래그가 마스터 스위치다: 꺼져 있으면 `--llm`/`?llm=true`로도 켤 수 없다. 켜져 있어도 LLM 백엔드(OpenRouter 키 또는 Fabrix 설정)가 없으면 경고 로그만 남기고 규칙만 실행한다 |
| `ONTOLOGY_LLM_MAX_CALLS` | `20` | 실행(1회 generate)당 LLM 호출 상한(0 이상). 넘는 배치는 처리하지 않고 보고서에 `truncated=true` |
| `ONTOLOGY_LLM_BATCH_SIZE` | `20` | 호출 1회에 보내는 컴포넌트 수(1..50) |
| `ONTOLOGY_LLM_DEADLINE_SECONDS` | `300` | LLM 단계의 전체 시간 예산(10..3600초). 이 시간이 지나면 **새 호출을 시작하지 않고**(진행 중 호출은 끝날 때까지 기다린다) `truncated`·`deadline_reached`를 보고한다. API 프록시 타임아웃(600초)보다 충분히 작게 둔다 |

기능을 켜려면 `api` 재시작이 필요하다(마이그레이션 `20261215_0027`은 시작 시 자동 적용, 새 테이블만 추가).

## API (`/v1/ontology`)

권한은 `AUTH_MODE`가 켜져 있을 때의 역할이다. `AUTH_MODE=off`이면 역할 게이트는 없지만 분야 명단 규칙은 그대로 적용된다.

| 메서드·경로 | 권한 | 설명 |
|---|---|---|
| `GET /domains` | 공개 | 분야 목록 `[{key,label,sort_order,active}]` |
| `GET /proposals` | 공개 | 쿼리 `domain`, `status`, `kind`, `sort=recent\|mentions`, `limit`(1..500, 기본 50), `offset`. 응답 `{items,total,limit,offset}` |
| `GET /proposals/{id}` | 공개 | 제안 + 근거 + 판정 이력(`verdicts`) |
| `GET /proposals/{id}/context` | 공개 | 쿼리 `limit`(1..5, 기본 3; 범위 밖이면 400). 제안의 subject(정규 이름 + 변형어 최대 7개)가 언급된 활성 문서 최대 `limit`건 `[{document_id, external_id, title, source_type, source_uri, snippet}]`. `doc_mentions`와 같은 `chunks.tsv` 구문 일치(앞 1000개 청크 상한), 문서는 중복 없이 청크 id 순. `snippet`은 300자 이하 **일반 텍스트**(화면이 이스케이프). `external_id`는 문서 링크(`doc.html?eid=&st=`)용 |
| `GET /confirmed` | 공개 | 현재 확정 상태 `[{kind,subject,value,domain_key,proposal_id}]` (`value`는 수정 확정이면 최종 값) |
| `GET /metrics` | 공개 | 분야별 상태별 건수·담당자 수, `domains_without_experts`, `totals` |
| `GET /proposals/{id}/nonce` | 해당 분야 담당자 | 단회 nonce 발급 `{nonce,expires_at,ttl_seconds}`. 인증 꺼짐이면 쿼리 `decided_by` 필수 |
| `POST /proposals/{id}/verdict` | 해당 분야 담당자 | 본문 `verdict`(confirm\|reject\|modify), `nonce`, `decided_by`(인증 꺼짐일 때만 의미), `final_value`(modify), `rationale`(reject/modify 필수) |
| `POST /proposals/{id}/revoke` | 해당 분야 담당자 | 본문 `nonce`, `rationale`(필수), `decided_by`. 확정된 제안만 |
| `POST /proposals` | author+ | 사람 제안(분야 이관용): `kind, subject, value, domain_key, rationale[, proposed_by]`. `proposed_by`는 **인증이 꺼져 있을 때만** 쓰이고, 켜져 있으면 항상 인증된 이름이다 |
| `GET /experts/mine` | 인증된 누구나 | 내 담당 분야 `[{domain_key, principal_name}]`(활성 명단 행만, 이름은 `normalize_name`으로 대조, 남의 행은 절대 반환하지 않음). 인증 켜짐: 토큰의 `principal.name`을 쓰고 `name` 쿼리는 무시(익명이면 401). 인증 꺼짐: 쿼리 `name` 필수(자기 신고, 비면 400). 화면의 ★·기본 탭이 이것을 쓴다 |
| `GET /experts` | admin | 담당자 명단 (`domain`, `include_inactive`) |
| `POST /experts` | admin | `{domain_key, principal_name}` 등록(비활성이면 재활성) |
| `DELETE /experts?domain_key=&principal_name=` | admin | 비활성화(이력 유지) |
| `POST /generate?dry_run=&llm=&retry_llm=` | admin | 제안기 실행. `dry_run=true`는 저장 없이 같은 보고서만 반환(**LLM을 호출하지 않는다**). `llm=false`는 이번 실행만 규칙 전용(생략·`true`는 `ONTOLOGY_LLM_ENABLED`를 따른다). `retry_llm=true`는 이미 물어본 컴포넌트도 다시 묻는다. LLM 제안기가 구성된 경우에만 응답에 `llm` 객체가 추가된다 |

`/proposals/{id}/context`의 `limit`: 정수가 아니면(`abc`) **422**(pydantic, `detail`은 목록), 정수지만 1..5 밖이거나 bool이면 **400**(서비스 검증, `detail`은 문자열). 본문·쿼리의 형식 위반은 422, 서비스가 값을 검증해 거부하면 400이다.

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

CLI는 `apps/api`에서 실행한다: `python -m app.ontology_review.cli {generate [--dry-run] [--no-llm|--llm] [--retry-llm] | experts add <domain> <name> [--by NAME] | experts remove <domain> <name> | experts list [<domain>]}`.
종료 코드 0 성공, 1 `OntologyError`(메시지는 stderr), 2 사용법 오류.

## 화면

- **`/ontology.html` (전문가용, 내비 "온톨로지 확정")** — 분야 탭(`GET /domains` + `GET /metrics`의 대기 건수 배지, 담당자 없는 분야는 ⚠). 기본 탭과 ★는 `GET /experts/mine`으로 확인한 내 담당 분야(인증 꺼짐이면 저장된 이름, 이름을 바꾸면 다시 조회), 없거나 조회에 실패하면 대기 건이 있는 첫 분야. 401이면 오류 옆에 `/login.html` 링크가 붙는다. 담당자 없는 분야는 상단 경고를 띄우고 그 분야의 판정 버튼을 끈다.
  - **검수 대기**: 문서 언급순 큐(30건씩, "더 보기"). 카드에 제안(`subject → 분야 X` / `subject ⊂ 상위 X`), 제안자 배지(규칙/LLM/사람, 신뢰도), 근거(맞은 키워드, `문서 언급 n` — 상한이면 `≥ n (상한)`, 포함 관계·주 분야). "근거 문서·이력"을 펼치면 `GET /proposals/{id}/context`로 문서 3건(제목은 `doc.html` 링크, 발췌 포함)을 지연 로드한다.
  - **확정 / 반려 / 수정**: 카드 안 인라인 입력(브라우저 대화상자 없음). 반려·수정·철회는 사유 필수, 수정은 `component_broader`에서만이며 같은 분야에서 제안 중·확정된 컴포넌트 중 자신과 원래 값을 뺀 후보를 고른다. `Enter` 제출(한글 입력 중 제외), `Esc` 취소.
  - 흐름: `GET /proposals/{id}/nonce?decided_by=` → `POST …/verdict`. 인증이 꺼져 있으면 "내 이름"이 필수(자기 신고, `localStorage` `citec_decider`에 저장 — `decision.html`과 공유)이고 nonce와 판정에 **같은 이름**을 보낸다. 인증이 켜져 있으면 이름 입력이 숨겨지고 서버가 토큰의 name을 쓴다.
  - 오류: 403(비담당자 / 담당자 미등록 / nonce 만료) · 409(이미 판정됨 → 목록 새로고침) · 422(사이클 등) · 400 · pydantic 목록 `detail`을 한국어로 보여 준다. 정확히 `ontology review disabled`(404)이면 "기능이 꺼져 있습니다(ONTOLOGY_REVIEW_ENABLED)" 패널만 보인다.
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
- LLM 제안은 `proposer_kind='llm'`, `kind='component_domain'`인 **제안일 뿐**이다. 상태는 `proposed`이고 자동 확정은 없으며 담당자가 사람 눈으로 확정/반려한다. `confidence`는 모델의 자기 보고값이라 참고용이다. `proposer_detail`에 `{model, prompt_version}`, `evidence`에 `{rule: "llm_domain_classification", model, prompt_version, reason?}`(`reason`은 평문 200자 이내, 선택)가 저장된다.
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
- **검증 범위: LLM 경로는 가짜 클라이언트로만 검증했다.** 실제 모델 호출은 개발 중 한 번도 하지 않았다(자동 테스트·스모크 모두). 따라서 실제 모델의 응답 형식 준수율, 분야 정확도, 과금·지연은 운영에서 처음 관찰된다. 켜기 전 **CLI로** `ONTOLOGY_LLM_ENABLED=true ONTOLOGY_LLM_MAX_CALLS=1 python -m app.ontology_review.cli generate`를 한 번 돌려 `llm.batches_failed`/`discarded_items`를 확인하는 것을 권한다(API가 아니라 CLI: 시간 제한·로그를 직접 볼 수 있다).

## 한계

- **`AUTH_MODE=off`는 자기 신고(honor system)다.** `decided_by`는 이름 문자열이고 명단 대조도 문자열 일치뿐이라 사칭을 막지 못한다. 감사 이력(`auth_via=anonymous`)으로만 의미가 있고, 분야 구분의 실질 강제는 인증을 켜야 한다(결정 확정 층과 동일).
- **`doc_mentions`는 근사치다.** `sort=mentions`는 제안 생성 시 저장한 `evidence.doc_mentions`(활성 청크 일치 상한 내 서로 다른 문서 수, 상한에 닿으면 `doc_mentions_capped`)를 쓴다. 이후 문서가 바뀌어도 갱신되지 않는다(다음 생성에서 새 제안에만 계산).
- **담당자 식별은 `principal.name`에 의존한다.** 인증이 켜져 있을 때 명단과 대조하는 값이 `principal.name`인데, `name`이 없는 토큰(목록 형식 토큰 포함)은 모두 `"user"`가 된다(`app/auth/principal.py`). 담당자에게는 **고유한 `name`이 있는 토큰**(관리자 발급 토큰 등)을 발급해야 서로 다른 사람이 같은 담당자로 취급되지 않는다.
- `AUTH_MODE` 값 `false`/`0`을 `app/auth/deps.py`의 역할 게이트는 "꺼짐"으로 보지만 `principal.py`와 `authz`는 그렇게 보지 않는다(기존 인증 계층의 불일치). 이 값으로는 운영하지 말고 `off` 또는 켜진 모드를 쓴다. 이 기능에서 판정 경로(nonce/verdict/revoke)는 이 경우에도 닫힌 쪽으로 실패한다.
- 담당자가 없는 분야로 라우팅된 제안은 판정할 수 없고 `GET /metrics`의 `domains_without_experts`에서 보이며, 화면은 경고를 띄우고 그 분야의 판정 버튼을 끈다.
- 규칙 제안기(키워드 규칙 + 이름 포함 관계)가 기본이고 LLM 제안기는 선택이다. 정밀도는 키워드 품질에 달려 있어 전문가 반려가 정상 흐름이다.
- `modify`는 `component_broader`만, 분야 변경은 불가(반려 + 새 사람 제안).

## 이후 PR이 추가할 것

- PR 4: Neo4j 투영기(`ONTOLOGY_PROJECT_ENABLED`, `project`/`verify`), 스키마 v2, 감사 규칙 `BROADER_CYCLE`.
- 마지막: 운영 반영 절차(배포·플래그 순서·롤백) 최종본.
