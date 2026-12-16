# citec-kb MCP 서버

Claude Desktop / Claude Code / Cursor 등 MCP 클라이언트에서  
CI-TEC 지식베이스(검색·기간조회·집계·문서·RAG·통합질의·티켓·사람 확정 결정)를 tool로 사용합니다.

구조: **경량 프록시** → citec-kb REST (`/api/*`, `/v1/*`). 검색·LLM 로직은 API에 두고 MCP는 프로토콜 어댑터만 담당합니다.

> **AI 에이전트(Claude 등)용 상세 가이드:** [AI_AGENT_GUIDE.md](./AI_AGENT_GUIDE.md)  
> 도구 선택 트리 · 파라미터 · 시나리오 · 안티패턴 · REST 요약

---

## 도구 목록

### 자연어 통합 (권장 엔트리)

| Tool | 설명 | 백엔드 |
|------|------|--------|
| **`kb_query`** | 의도 자동 분기: 기간 목록·집계·유사장애·체크리스트·용량·검색 | `POST /v1/query` |
| `kb_tools_help` | 도구 선택 가이드 | (로컬) |

### 문서 검색 · 원문

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_search` / `wiki_search` | 하이브리드 FTS+vector. 후보 제외·필터는 아래 「검색 필터 파라미터」 참고. `total` 은 이번 페이지에 반환된 건수(=`returned_count`, deprecated 별칭)이고 `total_candidates` 는 중복 제거 후 `top_k` 로 자르기 전 후보 수 — 코퍼스 전체 매칭 수가 아니다. 텍스트 출력은 두 값을 나란히 표시 | `POST /v1/search` (기본) |
| `kb_get_document` / `wiki_get_document` | 문서 본문 | `GET /api/wiki/file` |
| `kb_ask` / `wiki_ask` | RAG 답변 (SSE) | `POST /api/query` |

### 기간 조회 · 티켓 목록

| Tool | 설명 | 백엔드 |
|------|------|--------|
| **`kb_list_tickets`** | `relative` / `date_from`·`date_to` 기간 목록 | `GET /v1/tickets` |
| `kb_ticket` | 티켓 전체 본문 | `GET /v1/tickets/{id}` |
| **`kb_recent_changes`** | Confluence(map/docs/tech_repo) 최근 수정·신규 문서 목록 (`relative`·`date_from`/`date_to`, `change_type`, `space_key`) | `GET /v1/documents/recent-changes` |

### 집계 · 분석

| Tool | 설명 | 백엔드 |
|------|------|--------|
| **`kb_analytics`** | year/month/component/issue_type 등 그룹 집계 | `GET /v1/analytics/tickets` |
| `kb_entity_share` | 키워드 점유율 | `GET /v1/analytics/entity_share` |
| `kb_title_tokens` | 제목 토큰 빈도 | `GET /v1/analytics/title_tokens` |

### 유사장애 · 체크리스트 · 용량

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_similar_incident` | 증상 기반 SI | `POST /v1/similar-incident` |
| `kb_list_checkitems` | PISA 항목 검색 | `GET /v1/checkitems` |
| `kb_get_checkitem` | PISA 항목 상세 | `GET /v1/checkitems/{code}` |
| `kb_capacity_estimate` | 공수/용량 규칙 추정 | `POST /v1/capacity/estimate` |

### 실패 버킷 (장애 패턴, 다중 플러그인 — network/cluster/windows 등)

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_register_failure_bucket` | 실패 버킷(장애 패턴) 등록 — 판별 신호 포함. `fb_domain`/`evidence_ref` 필수, `source_plugin` 권장 | `POST /v1/failure-buckets` |
| `kb_refine_failure_bucket` | 신호 추가/확인/반박, 신뢰도 자동 재계산 | `POST /v1/failure-buckets/{id}/refine` |
| `kb_match_failure_bucket` | 관찰 신호로 후보 버킷 순위화. `fb_domain` 선택 필터 | `POST /v1/failure-buckets/match` |
| `kb_list_failure_buckets` | 등록된 버킷 목록. `fb_domain` 선택 필터. 기본은 활성(active)만 — `include_retired=true`면 retire·시험(`-test`) 포함 | `GET /v1/failure-buckets` |
| `kb_get_failure_bucket` | 버킷 상세(신호/원인/조치). retire된 건도 조회되며 `status`/사유가 보인다 | `GET /v1/failure-buckets/{id}` |
| `kb_retire_failure_bucket` | **[쓰기]** 잘못 등록한 버킷을 되돌림(`bucket_id`, `reason` 8자 이상). **삭제가 아니라 숨김** — 목록·매칭·`kb_search`·그래프 이웃·집계에서 빠진다. `senior` 이상(인증 켜진 경우) | `POST /v1/failure-buckets/{id}/retire` |
| `kb_restore_failure_bucket` | **[쓰기]** retire된 버킷(또는 `-test` 시험 등록)을 활성으로 복구 | `POST /v1/failure-buckets/{id}/restore` |

잘못 등록했으면 새로 등록해서 덮지 말고 retire한다. 등록 응답의 `registrant_kind`, `created_by_warning`, `evidence_ref_note`는 안내이며 거부가 아니다.
MCP 서버는 환경 변수 `CITEC_KB_API_KEY`가 있을 때만 `X-API-Key`를 보낸다([AUTH_ENABLEMENT.md](./AUTH_ENABLEMENT.md)).

`fb_domain` 값 목록은 [failure-bucket-domains.md](../references/failure-bucket-domains.md) 참고.
플러그인 개발자용 상세 지침은 [FAILURE_BUCKET_PLUGIN_GUIDE.md](./FAILURE_BUCKET_PLUGIN_GUIDE.md).

### 문서 업로드 (쓰기)

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_upload_document` | 문서 1건 업로드 → 즉시 ingest 큐 등록(백그라운드 처리). `kb_register_failure_bucket`과 같은 급의 **쓰기** 도구 — 코퍼스에 반영됨. 주 용도: SWIM 증분 반영(`source_type` 기본값 `incident_reports`) | `POST /api/upload` |

### 사람 확정 (Confirmed Decision)

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_list_decisions` | 결정 목록 (`status`, `topic`, `domain`, `include_superseded`) | `GET /v1/decisions` |
| `kb_get_decision` | 질문·선택지·선택지별 근거·충돌·판정 이력 | `GET /v1/decisions/{id}` |
| `kb_propose_decision` | 판정할 질문 제안(proposed). **쓰기** — 판정은 못 함 | `POST /v1/decisions` |
| `kb_add_decision_evidence` | 근거 추가(내부 인용은 원문에 글자 그대로 있어야 함) | `POST /v1/decisions/{id}/evidence` |

판정·대체·보류 도구는 **없다**. 사람이 웹 `/decisions.html`에서 판정한다. `kb_search(section="confirmed_decision")`로 확정 문서만 검색하고, `include_superseded=true`로 대체된 결정도 본다.

### 상태

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_list_insights` / `wiki_list_synthesis` | **폐기됨**(안내 스텁, 다음 릴리스에서 제거) → `kb_list_decisions` | — |
| `kb_get_insight` / `wiki_get_synthesis` | **폐기됨**(안내 스텁) → `kb_get_decision` | — |
| `kb_health` | API 헬스 | `/api/health` + `/v1/health` |
| `kb_stats` | 코퍼스 통계 | `GET /api/wiki-stats` |

### Confluence draw.io 다이어그램

| Tool | 설명 | 백엔드 |
|------|------|--------|
| `kb_confluence_find_pages` | 공간(space)명으로 페이지 검색해 page_id 조회 (CQL) — 공간명이 바뀌어도 매번 인자로 지정 | `GET /v1/confluence/spaces/{space_key}/pages` |
| `kb_confluence_list_diagrams` | 페이지의 draw.io 다이어그램 목록(매크로+첨부) | `GET /v1/confluence/pages/{id}/diagrams` |
| `kb_confluence_get_diagram` | 다이어그램 원본 XML 조회 | `GET /v1/confluence/pages/{id}/diagrams/{name}` |
| `kb_confluence_put_diagram` | 다이어그램 XML 업로드/갱신 | `PUT /v1/confluence/pages/{id}/diagrams/{name}` |

page_id를 모를 때는 먼저 `kb_confluence_find_pages(space_key=...)`로 페이지를 찾은 뒤 그 `page_id`로 나머지 도구를 사용하세요.

> **draw.io 다이어그램 읽기/쓰기 상세 가이드:** [CONFLUENCE_DRAWIO_MCP_GUIDE.md](./CONFLUENCE_DRAWIO_MCP_GUIDE.md)
> 워크플로 · mxGraph XML 구조 · 오류 처리 · 안티패턴

`wiki_*` 이름은 [citec-wiki-qa](https://github.com/pjhwa/citec-wiki-qa) MCP와 호환됩니다.

---

## 사용 예 (에이전트)

| 사용자 의도 | 도구 |
|-------------|------|
| “지난 주 지원건 목록” | `kb_list_tickets(relative="지난 주")` 또는 `kb_query("지난 주 지원건")` |
| “2026년 1~3월 장애지원” | `kb_list_tickets(date_from="2026-01-01", date_to="2026-03-31")` + search filter |
| “올해 SCP 유형 분류” | `kb_analytics(group_by="issue_type", relative="올해", entity="SCP")` |
| “연도별 건수” | `kb_analytics(group_by="year")` 또는 `kb_query("연도별 지원 건수")` |
| “Multi-AZ 가용성 테스트 있나” | `kb_search` / `kb_query` / `kb_ask` |
| “Redis timeout 유사 장애” | `kb_similar_incident(symptom="...")` |
| “Linux OOM 체크리스트” | `kb_list_checkitems(q="OOM", area="Linux")` |
| 원문 인용 | 결과의 `path` → `kb_get_document` |
| "LB idle-timeout RST 패턴 등록해줘" | `kb_register_failure_bucket(bucket_name=..., discriminating_signals=[...], fb_domain="network", evidence_ref=...)` |
| "이 RST idle 62초 신호로 어떤 장애 패턴이 유력해?" | `kb_match_failure_bucket(observed_signals=["RST 직전 idle 62초"])` |

에이전트 규칙: 목록만 나열하지 말고 필요 시 `kb_get_document` / `kb_ticket` 으로 원문을 가져와 인용하세요.

---

## Docker로 기동

호스트 포트 **8577** (할당 대역 8572–8580).

```bash
cd ~/dev/citec-kb
docker compose up -d mcp
# server.py 는 호스트 마운트 — code 배포 후 compose restart mcp

CITEC_KB_BASE_URL=http://localhost:8573 python3 mcp-server/test_smoke.py
```

| 변수 | 기본 | 설명 |
|------|------|------|
| `CITEC_KB_BASE_URL` | `http://api:8000` (compose 내부) | API 베이스 |
| `MCP_HOST` / `MCP_PORT` | `0.0.0.0` / `8100` | 컨테이너 리스닝 |
| `MCP_TRANSPORT` | `streamable-http` | 또는 `stdio` |
| `CITEC_KB_TOKEN` | (빈값) | 서버 공용 Bearer. `MCP_REQUIRE_AUTH`가 꺼져 있고 클라이언트가 자격증명을 안 보냈을 때만 쓰인다 |
| `MCP_REQUIRE_AUTH` | `false` | `true`면 연결 시 `Authorization: Bearer <토큰>` 또는 `X-API-Key`가 필수(없거나 틀리면 401, API 장애 시 503). 각 요청의 자격증명을 API로 그대로 전달해 **사용자별 롤·마스킹·감사**가 적용된다. 공용 `CITEC_KB_TOKEN`으로 대체하지 않는다. stdio 전송에는 적용되지 않는다 |
| `CONFLUENCE_BASE_URL` | (빈값, API 서버 설정) | Confluence 베이스 URL — 미설정 시 `kb_confluence_*` 도구는 503 오류 반환 |
| `CONFLUENCE_USERNAME` / `CONFLUENCE_PASSWORD` | (빈값, API 서버 설정) | Confluence Basic Auth 자격 증명 (PAT 아님) |

`CONFLUENCE_BASE_URL`/`CONFLUENCE_USERNAME`/`CONFLUENCE_PASSWORD`는 **API 서버**(`apps/api`) 쪽에 설정합니다 — MCP 컨테이너가 아닙니다. MCP 도구는 그 설정이 없을 때 503을 그대로 전달할 뿐입니다.

---

## Claude Desktop / Claude Code

Streamable HTTP:

```json
{
  "mcpServers": {
    "citec-kb": {
      "url": "http://localhost:8577/mcp",
      "transport": "streamable-http"
    }
  }
}
```

stdio 예시는 `mcp-server/claude_desktop_stdio.example.json` 참고.

```bash
claude mcp add --transport http citec-kb http://localhost:8577/mcp
```

### 개인 토큰으로 연결 (`MCP_REQUIRE_AUTH=true`)

토큰은 운영자에게 받은 **개인 토큰**이다(`docs/AUTH_MODE_OPERATIONS_GUIDE_20261216.md` §6). 환경변수에 두고 헤더로 보낸다.

```bash
export CITEC_KB_TOKEN='<받은 토큰>'     # ~/.bashrc 등 (chmod 600 파일에서 로드 권장)
claude mcp add --transport http citec-kb http://<서버>:8577/mcp \
  --header "Authorization: Bearer $CITEC_KB_TOKEN"
```

또는 프로젝트 `.mcp.json`(토큰 값은 파일에 적지 않고 환경변수로 확장):

```json
{
  "mcpServers": {
    "citec-kb": {
      "type": "http",
      "url": "http://<서버>:8577/mcp",
      "headers": { "Authorization": "Bearer ${CITEC_KB_TOKEN}" }
    }
  }
}
```

**HTTPS를 쓰는 서버**(`docs/WEB_TLS_OPTION_B_20261216.md`)는 주소가 `https://<도메인>/mcp`(포트 없음)이다. 사내 CA 인증서가 아니면 `NODE_EXTRA_CA_CERTS=<CA 인증서 경로>`를 설정해야 Claude Code가 연결된다.

`X-API-Key: <토큰>` 헤더도 같게 동작한다. `claude mcp list`에서 연결 실패(401)가 보이면 토큰 오타·회수 여부를 `curl -s http://<서버>:8573/v1/auth/me -H "Authorization: Bearer $CITEC_KB_TOKEN"`로 확인한다. `--header` 값은 `~/.claude.json`에 저장되므로 파일 권한을 `600`으로 유지하고 `.mcp.json`은 환경변수 확장 형태로만 커밋한다.

## 검색 필터 파라미터 (`kb_search` / `kb_query`, `POST /v1/search`·`/v1/query`·`/api/query`)

| 파라미터 | 동작 |
|----------|------|
| `exclude_page_ids` | 그 `external_id` **한 건만** 제외. 하위 페이지·사본은 남는다 (기존 동작 유지) |
| `exclude_subtree_ids` | 지정한 페이지 **와 모든 하위 페이지** 제외. 정답 누출 방지에는 `exclude_page_ids` 가 아니라 이것을 쓸 것. 하위 관계는 `confluence_map` 색인의 `ancestor_ids` 로 판정하므로 map 재동기화 전 문서에는 적용되지 않고(자기 id 제외만 동작), `confluence_docs` 등 다른 소스는 지정한 id 자체만 제외된다 |
| `exclude_source_types` | 해당 `source_type` 전부 제외 |
| `include_irrelevant_maps` | 기술 무관(`tech_relevant=irrelevant`) `confluence_map` 포함 여부. 미지정이면 `section=confluence_map` 일 때만 포함(= 그 섹션에서는 기술 무관 필터가 **꺼진다**), 그 외에는 제외. 명시한 값이 항상 우선하므로 `section=confluence_map` 에서도 필터를 유지하려면 `false` 를 명시한다 |
| `diversify_copies` | 기본 `true`. 같은 space·같은 정규화 제목(`사본 `/`Copy of `/`백업-`/`백업 ` 접두 제거, 10자 이상)의 `confluence_map` 사본을 최고 점수 1건으로 접고 `duplicate_count` 로 접힌 수를 알린다(텍스트 출력: `사본 N건 접힘`). `false` 면 전부 반환 |
