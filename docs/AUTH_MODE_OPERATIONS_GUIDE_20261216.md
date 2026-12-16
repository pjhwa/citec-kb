# AUTH_MODE 켜기 — 동작 원리와 부서 운영 안내서 (2026-12-16)

대상: citec-kb 운영자(admin)와 부서원 전체.
짝 문서: 서버 쪽 명령 절차는 [AUTH_ENABLEMENT.md](./AUTH_ENABLEMENT.md), IdP(SSO) 연동은 [OIDC_IDP_SETUP.md](./OIDC_IDP_SETUP.md).
이 문서는 위 두 문서가 다루지 않는 **"켜면 사람들에게 무슨 일이 생기고, 부서가 무엇을 해야 하나"** 를 다룬다.

> 이 문서의 동작 설명은 2026-12-16 시점 코드(`apps/api/app/auth/*`, `routers/*`, `masking/policy.py`)를 읽고 쓴 것이다.
> **운영 서버에서 켜 본 결과가 아니다.** 운영 인증 경로는 아직 한 번도 실행되지 않았다
> (`SECURITY_UPDATE_DEPLOY_CHECKLIST_20261119.md` §AUTH_MODE 항목). 그래서 §7의 사전 점검과 §8의 리허설을 반드시 거친다.

---

## 1. 한 장 요약

| 질문 | 답 |
|---|---|
| AUTH_MODE가 뭔가 | API 서버가 "요청한 사람이 누구인지, 무슨 권한인지"를 따질지 말지 정하는 스위치(`.env`의 환경변수) |
| 지금 상태 | `off` — 아무도 신원을 확인하지 않고, **모두가 모든 권한(viewer·author·senior·admin)을 가진 익명 사용자**로 취급 |
| 켜면 | 토큰이 없는 요청은 **viewer(읽기 전용, 가장 강하게 마스킹)** 로 떨어진다. 쓰기·판정·관리 API는 롤이 맞는 토큰이 있어야 한다 |
| 권장 모드 | 1단계 `apikey`(개인별 토큰). SSO가 준비되면 `oidc` |
| 되돌리기 | `.env`에서 `AUTH_MODE=off` → `docker compose up -d api`. 즉시 이전 상태 |
| **가장 중요한 부작용** | 토큰 없이 쓰던 부서원은 **고객사명·호스트명까지 마스킹된 화면**을 보게 된다(§4). 쓰기는 401 |
| **켜도 안 막히는 것** | 업로드·인제스트·번들 편집 등 일부 쓰기 API는 코드상 롤 게이트가 없다(§5). 네트워크 통제는 별도 |

---

## 2. 어떻게 동작하나 (쉬운 설명)

### 2.1 비유
건물 출입에 비유한다.

- **off** = 경비실이 없는 건물. 누구든 들어와 어느 방이든 연다. (대신 로비 모니터엔 민감 정보가 일부 가려져 있다.)
- **apikey** = 출입증(토큰) 제도. 출입증 없이도 로비(읽기)는 들어올 수 있지만 **방문객 취급**이라 보이는 정보가 가장 적다. 사무실·서버실(쓰기·판정·관리)은 롤이 적힌 출입증이 있어야 한다.
- **oidc** = 사원증 제도. 회사 로그인(Keycloak/Entra 등)으로 본인 확인 후 임시 출입증(JWT)이 나온다.

### 2.2 요청 한 건이 처리되는 과정 (`resolve_principal`)

```
요청 도착 ── 헤더에 X-API-Key 또는 Authorization: Bearer 가 있나?
   │
   ├─ AUTH_MODE=off
   │     └─ 토큰이 있든 없든 전부 통과. 신원은 "anonymous", 롤은 4개 전부.
   │        (토큰을 보냈고 유효하면 이름만 기록되고 롤은 여전히 전부)
   │
   └─ AUTH_MODE=apikey | oidc_stub | oidc  ("켜진" 상태)
         ├─ 토큰 없음 ─────────────→ "anonymous", 롤 = viewer 하나뿐
         ├─ 토큰이 토큰표에 있음 ──→ 그 토큰의 이름·롤 (auth_via=apikey)
         ├─ 토큰이 유효한 JWT ────→ JWT의 사용자·롤 (apikey/oidc 모드)
         └─ 그 외(틀린 토큰) ─────→ "anonymous", viewer (에러가 아니라 익명 취급)
```

그다음 각 API마다 붙은 **롤 게이트**(`require_roles(...)`)가 판정한다.

| 상황 | 결과 |
|---|---|
| 켜진 모드 + 익명 + 게이트가 있는 API | **401** (`authentication required`) |
| 켜진 모드 + 토큰은 유효하나 롤 부족 | **403** (`requires one of roles: [...]; have [...]`) |
| 롤이 맞음 | 통과. 요청자 이름이 감사 이력·`decided_by`·`created_by` 등에 **서버가 확인한 이름**으로 기록 |
| off | 게이트 없음 — 401/403이 절대 나오지 않는다 |

> **틀린/만료된 토큰도 401이 아니라 "익명"으로 처리된다.** 읽기 API는 그대로 열려 있고 마스킹만 viewer 수준이 된다.
> 그래서 "토큰이 틀렸는데 검색은 되네?"는 정상이다. 쓰기를 시도해야 401이 나온다.

### 2.3 네 가지 롤

| 롤 | 누가 | 할 수 있는 것 (켜진 상태) |
|---|---|---|
| `viewer` | 토큰 없는 모든 사람 | 읽기(검색·질의·문서 보기), 마스킹 최대(pii·ip·고객사/호스트명 모두 가림), 피드백 등 viewer 이상 요구 API에는 **토큰이 있어야** 함 |
| `author` | 일반 부서원, 시스템 연동 토큰 | 위 + 실패 버킷 등록·보완, 결정(decision) 등록·근거 추가, 온톨로지 사람 제안. 고객사명·호스트명(biz)은 보임 |
| `senior` | 선임·검수자 | 위 + 결정 판정(확정/반려)·폐기·복원, 버킷 retire/restore, 동의어 승인, **마스킹 원본 보기 토글** |
| `admin` | KB 운영자(소수) | 위 + 잡 실행, 토큰 발급·회수, 담당자 명단, 온톨로지 generate, 동의어 마이닝, 크론·백업 화면, 체크아이템 관리 |

롤은 포함 관계가 아니라 **API마다 허용 목록**이다(예: 어떤 API는 `senior`·`admin`만 허용). admin이라고 모든 API가 자동 통과되는 구조가 아니므로, 사람 토큰은 필요한 롤을 명시해서 발급한다.

### 2.4 모드별 차이

| 모드 | 인증 수단 | 용도 |
|---|---|---|
| `off` | 없음 | 파일럿(현재) |
| `apikey` | `config/auth.json`·`data/auth_tokens.json`(admin 화면 발급)·`AUTH_TOKENS_JSON`의 토큰, 그리고 JWT도 검증 | **1단계 권장.** 코드·절차서·자동 테스트가 가장 정리돼 있음 |
| `oidc_stub` | `stub:이름:롤` 형태의 가짜 토큰(dev/local/test 환경에서만) | 개발·시험 전용. **운영 금지** |
| `oidc` | IdP 로그인 → JWT 필수(API 키도 서비스 계정용으로 허용) | SSO가 준비된 뒤. 운영 IdP 연동은 **미검증** |

값은 정확히 `apikey`(소문자)로 쓴다. **`false`·`0`은 쓰지 않는다** — `deps.py`는 "꺼짐"으로, `principal.py`는 "켜짐(모르는 모드)"으로 해석해 서로 어긋난다(`ONTOLOGY_REVIEW.md` §알려진 한계).

---

## 3. 켜면 무엇이 달라지나 — 기능별 영향표

### 3.1 토큰 없이 그대로 되는 것 (읽기)
검색·질의·문서 보기·그래프 탐색·실패 버킷 조회와 `match`·결정/온톨로지 목록 조회. 웹의 `search.html`, `doc.html`, MCP의 `kb_search` 등.
**단, 마스킹이 viewer 수준으로 강해진다(§4).**

### 3.2 토큰이 필요해지는 것

| 기능 | 필요 롤 |
|---|---|
| 실패 버킷 등록 `POST /v1/failure-buckets`, `…/refine` | author·senior·admin |
| 버킷 `retire`·`restore` | senior·admin |
| 버킷 `retire-batch` | admin |
| 결정 등록·근거 추가·근거 철회 | author·senior·admin |
| 결정 nonce·판정(verdict)·supersede·retire·restore·incident 선택 | senior·admin |
| 결정 스캔·스캔 설정 조회 | senior·admin (설정 변경은 admin) |
| 온톨로지: 사람 제안 `POST /proposals` | author+ |
| 온톨로지: 판정·바로잡기·확정 취소 | **해당 분야 담당자 명단에 오른 사람**(명단은 admin이 관리) |
| 온톨로지: `GET /experts/mine` 등 | 토큰이 있는 누구나 |
| 동의어 후보 승인·거부·비활성 | senior·admin (마이닝 실행은 admin) |
| 피드백 `POST /v1/feedback` | viewer 이상 — **토큰이 있어야** 함(익명은 401) |
| 토큰 발급/회수, 크론·백업·잡·체크아이템·Confluence 매핑 | admin |

### 3.3 "사칭"이 막힌다 — 켜는 가장 큰 이유
off에서는 `decided_by`·`created_by`·`proposed_by`가 **본문에 적은 문자열**이라 누가 누구 이름으로든 판정할 수 있다(자기 신고). 켜면 서버가 **토큰의 이름**을 쓰고 본문 값은 무시/경고한다. 결정 확정 층·온톨로지 분야 담당자 규칙이 비로소 실질적으로 강제된다. 감사 이력의 `auth_via`도 `anonymous` → `apikey`로 바뀐다.

---

## 4. 가장 큰 사용자 영향: 마스킹 단계 변화

`masking/policy.py` 기준.

| 상태 | 단계 | 가려지는 것 | 원본 보기 |
|---|---|---|---|
| **off (현재)** | 모두 author 수준 | pii(개인정보)·net(IP) | 불가 (토글도 숨김) |
| 켜짐 + **토큰 없음** | viewer | **pii·net·biz(고객사명·호스트명)** | 불가 |
| 켜짐 + author 토큰 | author | pii·net | 불가 |
| 켜짐 + senior/admin 토큰 | senior | 기본은 pii·net, **원본 보기 토글을 켜면 해제** | 가능(열람마다 감사 로그 기록) |

즉:
- **토큰 없이 쓰던 부서원은 켜는 순간 고객사명·호스트명이 `[CUST-n]` 등으로 가려진다.** 업무에 지장이 크므로 **부서원 전원에게 최소 author 토큰을 먼저 나눠 준 뒤** 켠다.
- 반대로 off에서는 아무도 원본을 못 보던 것이, 켜면 senior/admin만 보게 된다(권한 상향이 아니라 "통제된 열람"의 시작). 열람 이력은 `unmask_audit_log`에 남는다.
- 마스킹 상태는 `/v1/health`의 `checks.masking`에서 확인한다.

---

## 5. 켜도 보호되지 않는 것 (알려진 공백) — 반드시 읽을 것

코드에서 `require_roles`가 붙지 않은 쓰기성 API를 확인했다(2026-12-16 `grep` 기준, 개별 동작 검증은 하지 않음).

| 경로 | 위험 |
|---|---|
| `POST /api/upload`, `/api/upload-multiple` | 누구나 파일 업로드 → 백그라운드 인제스트 |
| `POST /v1/ingest/run` | 누구나 인제스트 실행 |
| `POST·PUT·DELETE /v1/bundles…` | 번들 시드 파일 생성·덮어쓰기·삭제 |
| `POST /v1/lexicon/seed`, `/v1/entities/seed`, `/v1/capacity/seed` | 시드 재실행 |
| `PUT /v1/confluence/pages/{id}/diagrams/{name}` | Confluence 다이어그램 쓰기 |
| `POST /v1/embed/document`, `/v1/frames/extract…` | 임베딩·프레임 추출 실행 |

대응(둘 중 하나는 반드시):
1. **네트워크 통제**: API 포트(8573)·웹(8572)·MCP(8100)를 사내 대역/방화벽으로 제한하고, 업로드·인제스트가 필요한 호출자(ToolBox, MCP 업로드 도구 등)만 허용한다.
2. **코드 보강**(별도 PR): 위 라우트에 `require_roles("author","senior","admin")` 또는 `admin`을 붙인다. 이 경우 §6.4의 내부 호출자(업로드 도구·스크립트)가 토큰을 보내야 한다.

> "인증을 켰으니 안전하다"고 공지하지 않는다. **켜면 신원 확인·판정 권한·마스킹 통제가 생기는 것이지, 모든 쓰기가 막히는 것이 아니다.**

그 밖의 주의:
- **`APP_ENV`**: `.env.example` 기본값이 `dev`다. `dev`/`local`/`test`면 `/v1/auth/dev/token`(HS256 임시 JWT 발급)과 mock IdP 경로가 열릴 수 있다. 켠 뒤에는 admin만 발급 가능하고 `OIDC_JWT_SECRET`이 있어야 하지만, **운영 `.env`의 `APP_ENV`와 `OIDC_JWT_SECRET`을 사전 점검에서 확인**한다(§7).
- `/v1/ops/`(MCP 질의 원문·클라이언트 IP)는 마스킹하지 않는다. 켜면 admin만 볼 수 있다(off에서는 누구나).
- 토큰은 **해시 없이** `config/auth.json`에 평문 저장된다(admin 화면 발급분은 sha256 해시만 저장). 파일 권한 `600`.

---

## 6. 운영 설계 (부서 기준)

### 6.1 누구에게 어떤 롤을 주나 — 권장안

| 대상 | 롤 | 토큰 종류 | 이름 규칙 |
|---|---|---|---|
| 부서원 전원 | `author` | 개인 토큰 | **영문** 식별자(한글·공백 불가), 예 `hong.gildong` — §6.2.1 ③ |
| 검수·판정 담당(선임) | `senior` | 개인 토큰 | 동일 |
| KB 운영자 2명 이상 | `admin` | 개인 토큰 | 동일. **최소 2명**(잠김 방지) |
| 시스템·자동화(insight-ops, agent-room, ToolBox) | `author` 하나만 | 시스템 토큰 | `<시스템>@<판>` 예 `insight-ops@v1.4` |
| MCP로 연결하는 부서원 | 본인 롤 | **본인 개인 토큰**(웹 로그인과 같은 토큰) | 위 "부서원 전원" 행과 동일 |
| 크론 중 `/v1/jobs` 호출 | `admin` | 전용 토큰 | `decision-scan@cron` 등. 시스템 이름 형식에는 admin을 줄 수 없으므로 §6.3 참고 |

원칙:
- **사람 토큰은 개인 단위, 공유 금지.** 공유 토큰은 감사 이력이 무의미해지고 퇴사·이동 시 회수가 어렵다.
- **최소 롤.** 대부분은 author면 충분. senior/admin은 업무상 필요한 사람만.
- **온톨로지 분야 담당자의 토큰 이름은 담당자 명단의 `principal_name`과 같아야 한다**(이름 정규화 후 일치 비교). 이름이 다르면 판정이 거부된다. 명단 등록 시 토큰 이름을 기준으로 맞춘다.
- 시스템 토큰이 `author`뿐인 이유: 자동화가 자기가 등록한 건을 스스로 retire/판정하지 못하게 하기 위함.

### 6.2 토큰 발급·전달 흐름

**(a) 최초 admin 토큰 — 호스트 서버에서 운영자가 직접** (켜기 전에)
```bash
cd /home/citec/dev/citec-kb
python3 scripts/issue_system_token.py --name <운영자1> --roles admin --allow-privileged
python3 scripts/issue_system_token.py --name <운영자2> --roles admin --allow-privileged
chmod 600 config/auth.json
```
토큰은 **출력 한 번뿐**이다. 비밀번호 관리자 등 승인된 보관소에 즉시 저장한다.

**(b) 부서원 개인 토큰 — admin 화면에서 발급** (한 명씩, 또는 **일괄 발급**으로 여러 명) → 아래 §6.2.1에 화면 단위로 자세히 설명한다.

**(c) 전달**: 사내 메신저의 1:1 DM·티켓·메일 본문에 **평문으로 보내지 않는다.** 승인된 보안 채널(비밀번호 관리자 공유, 대면)로 전달하고 받은 쪽이 보관 위치를 회신한다. 대량 발급은 운영자가 대장(이름·롤·발급일·전달 확인)만 별도 기록하고 **토큰 값은 대장에 적지 않는다**(§6.2.1 ⑦).

#### 6.2.1 admin 화면(`admin.html`)으로 부서원 개인 토큰 발급 — 상세 절차

**한 줄 요약**: admin 토큰으로 로그인 → `admin.html`의 **"접근 제어 → API 토큰 발급"** 카드에서 이름·롤을 넣고 **발급**(1명) 또는 그 아래 **"일괄 발급"**에 이름 목록을 붙여넣고 **검증 → 일괄 발급**(여러 명) → 화면에 **딱 한 번** 나오는 토큰을 복사/CSV로 받아 각자에게 전달. 부서원이 여러 명이면 **⑩ 일괄 발급**을 쓴다.

**① 사전 요건**
| 요건 | 확인 방법 |
|---|---|
| `AUTH_MODE`가 켜져 있음 | 카드 오른쪽 뱃지가 **"인증 강제"**여야 한다. **"AUTH_MODE=off (발급 불가)"**면 발급 버튼이 비활성(서버도 409). 즉 **켠 뒤에만** 이 화면으로 발급한다 |
| 운영자 본인이 admin 토큰으로 로그인 | 아래 ② |
| 부서원 목록 확정 | 이름(영문 식별자)·필요한 롤 표(§6.1) 준비 |

**② 운영자 로그인**
1. `http://<서버>:8572/login.html` → "수동 Bearer / API key"에 **§6.2(a)에서 호스트에서 발급한 admin 토큰**을 붙여넣고 저장.
2. `http://<서버>:8572/admin.html` 접속. 화면이 "관리자 권한 필요"라고 나오면 로그인 토큰의 롤이 admin이 아니거나 토큰이 틀린 것이다(`auth/me`로 확인).
3. 화면을 아래로 내려 **"접근 제어 — API 토큰 발급·회수"** 섹션(앵커 `#access`)을 연다. 현재 서버가 인정하는 **모든 토큰의 목록**(이름·롤·출처·지문·발급자/시각/메모)이 보인다.

**③ 이름 정하기 — 가장 많이 실수하는 부분**
- 허용 문자: **영문/숫자로 시작**, 이후 `영문 숫자 . _ @ -`만, 최대 128자. **한글·공백은 불가.** 예: `hong.gildong`, `kim.cs`.
- 한 사람 = 한 이름 = 한 토큰. 같은 이름을 다시 발급하려면 "기존 토큰 교체"가 필요하다(④).
- `senior`·`admin`은 **이름에 `@`를 쓸 수 없다**(`<시스템>@<판>`은 시스템 토큰 이름 형식이라서). 사람 이름은 `hong.gildong`처럼 `@` 없이 짓는다.
- **이 이름이 곧 감사·판정 기록의 이름이 된다**(`decided_by`, `created_by`, `unmask_audit_log.sub`). 퇴사·동명이인을 구분할 수 있게 정한 규칙(예: `성.이름` 영문, 동명이인은 숫자 접미)을 부서에서 하나로 통일한다.
- **온톨로지 분야 담당자**는 담당자 명단(`/v1/ontology/experts`)의 `principal_name`과 **토큰 이름이 같아야** 판정이 된다(대소문자·공백은 무시). 담당자 명단 이름도 같은 영문 규칙으로 등록한다. 이미 한글로 등록돼 있다면 명단을 영문 이름으로 다시 등록해야 한다.

**④ 한 명 발급하기 (화면 조작)**
| 순서 | 조작 | 입력 예 |
|---|---|---|
| 1 | **이름** 칸 | `hong.gildong` |
| 2 | **롤** 드롭다운 (한 토큰에 한 롤) | 일반 부서원 `author`, 검수 담당 `senior`, 운영자 `admin` |
| 3 | **메모**(선택, 300자) — 소속·사번 뒷자리·요청 티켓 등 **추적용 정보**. 토큰·비밀번호는 쓰지 않는다 | `인프라파트 홍길동, 요청 #1234` |
| 4 | (교체 시에만) **기존 토큰 교체** 체크 | 분실·유출·갱신 |
| 5 | **발급** 클릭. `senior`/`admin`을 고르면 "사람용 권한입니다. 정말 발급할까요?" 확인창 → 확인 | |
| 6 | 화면 하단 박스에 **토큰이 나타난다**. **복사** 버튼으로 복사(실패하면 값을 직접 선택해 복사) | |
| 7 | 토큰을 안전하게 전달한 뒤 **닫기** 클릭(값이 화면에서 지워짐) | |

- **토큰은 이 순간에만 보인다.** 서버에는 sha256 해시만 저장되므로 목록·재조회·파일 열람으로 복구할 수 없다. 못 전달했거나 놓쳤으면 **같은 이름으로 "기존 토큰 교체"하여 재발급**한다(기존 토큰은 즉시 폐기되고 지문이 바뀐다).
- 롤은 포함 관계가 아니다(§2.3). 한 사람이 author 작업과 senior 작업을 모두 하는 경우 **senior** 롤 하나면 author용 API도 통과한다(해당 API들이 senior를 허용). 반대로 admin 전용 API는 admin만 된다. 롤을 2개 이상 주는 UI는 없다.
- 발급이 실패하면 메시지가 화면에 표시된다.
  | 메시지 요지 | 원인·조치 |
  |---|---|
  | 이름은 영문/숫자로 시작… | 한글·공백·특수문자 사용 → 이름 수정 |
  | 이미 있습니다. 교체하려면 rotate | 같은 이름 존재 → "기존 토큰 교체" 체크(기존 토큰 즉시 폐기됨) |
  | config/auth.json 또는 환경변수에 이미 있음 | 호스트에서 만든 토큰과 이름 충돌 → 다른 이름을 쓰거나 호스트에서 `--revoke` 후 진행 |
  | senior/admin은 사람용… / 시스템 형식 이름에는… | `@` 포함 이름에 senior/admin 시도 → `@` 없는 이름 사용 |
  | AUTH_MODE=off 에서는 발급할 수 없습니다(409) | 인증이 아직 안 켜짐 |
  | 관리자 권한 필요 | 로그인 토큰이 admin이 아님 |

**⑤ 전달 직후 부서원에게 안내할 것** (공지 §10에 포함)
1. 받은 토큰을 `login.html`에 붙여넣어 저장 → 상단/`auth/me`에서 본인 **이름·롤**이 맞는지 확인.
2. Claude Code MCP 재등록(§6.4).
3. 토큰을 다른 사람에게 주거나 채팅·위키에 적지 않기.

**⑥ 발급 후 운영자 확인**
- 목록에 해당 이름·롤·**출처 `admin`**·발급자(운영자 본인 이름)·시각·메모가 생겼는지 본다.
- 부서원이 실제로 로그인했는지는 토큰 사용 로그가 아니라 **본인 회신**(`auth/me` 결과의 이름·롤)으로 확인한다. (서버는 토큰 최근 사용 시각을 기록하지 않는다.)

**⑦ 발급 대장(운영자가 별도 보관)** — 파일 서버/위키에 **토큰 값 없이** 아래 열만 기록한다.
| 이름 | 실명 | 롤 | 발급일 | 발급자 | 전달 방식·확인일 | 퇴사/회수일 |
|---|---|---|---|---|---|---|
| hong.gildong | 홍길동 | author | 2026-MM-DD | <운영자> | 대면·확인 MM-DD | |

**⑧ 일상 관리 (같은 카드에서)**
| 상황 | 조작 | 효과 |
|---|---|---|
| 분실·유출·갱신 | 같은 이름 + **기존 토큰 교체** + 발급 | 기존 토큰 즉시 401, 새 토큰 1회 표시 |
| 롤 변경(author→senior 등) | 같은 이름 + 새 롤 + **기존 토큰 교체** | 새 롤 토큰 발급, 기존 토큰 폐기. 부서원은 새 토큰으로 재로그인·MCP 재등록 |
| 퇴사·이동 | 목록의 해당 행 **회수** 버튼 → 확인 | 다음 API 요청부터 401. MCP는 캐시 때문에 최대 약 1분 지연(급하면 `docker compose restart mcp`) |
| 정기 점검(분기 1회 권장) | 목록과 발급 대장 대조 | 대장에 없는 토큰·퇴사자 토큰 회수 |

- **회수 버튼은 출처가 `admin`인 토큰에만** 나온다. `config`(호스트 `config/auth.json`·환경변수) 토큰은 목록 조회만 되고 회수는 호스트에서 `python3 scripts/issue_system_token.py --revoke <이름>`.
- **자기 자신의 토큰은 회수할 수 없다**(잠김 방지, 409). 다른 admin이 회수한다 → **admin은 항상 2명 이상**.
- 토큰 표는 파일(`data/auth_tokens.json`) 변경을 다음 요청에서 읽으므로 **재시작이 필요 없다**. 이 파일은 해시만 들어 있지만 `data/`를 백업·권한 관리 대상에 포함한다(`600`).

**⑩ 일괄 발급 (admin.html → "일괄 발급 (부서원 여러 명)" 펼치기)**

| 순서 | 조작 |
|---|---|
| 1 | 입력창에 **한 줄에 한 명**: `이름` / `이름,롤` / `이름,롤,메모`. 쉼표 또는 탭 구분이라 **스프레드시트에서 열을 복사해 붙여넣을 수 있다**. `#`으로 시작하는 줄은 무시. 롤을 비우면 "기본 롤"(기본 author) |
| 2 | **검증** 클릭 — 발급 없이 모든 줄을 검사한다(이름 형식, 롤, 요청 안 중복, 이미 있는 이름, 호스트 토큰과의 충돌). 결과표에 줄마다 "발급 가능"/"오류 + 사유"가 나온다. 오류 줄을 입력창에서 고치고 다시 검증 |
| 3 | **일괄 발급** 클릭 → 확인창(senior/admin이 섞여 있으면 한 번 더 경고). 줄마다 독립적으로 처리되어 **일부가 오류여도 나머지는 발급된다** |
| 4 | 결과표에 줄별 **토큰이 한 번만** 표시된다. **토큰 전체 복사**(이름⇥토큰, 탭 구분) 또는 **CSV 저장**(`name,role,token`)으로 받는다 |
| 5 | 입력창에는 **오류 줄만 남는다**(성공한 줄은 지워짐). 이름을 고쳐 다시 발급한다 |
| 6 | 개별 전달이 끝나면 **닫기(토큰 지움)**. 화면을 닫거나 새로고침하면 토큰은 복구할 수 없다 |

- 규칙은 개별 발급과 같다: 이름 영문 규칙(§6.2.1 ③), 이미 있는 이름은 **"이미 있는 이름은 기존 토큰 교체"**를 체크해야 교체(기존 토큰 즉시 폐기), senior/admin 줄이 있으면 확인창 후 발급(이름에 `@`가 있으면 오류).
- **CSV·복사본에는 토큰 원문이 들어 있다.** 전달에 쓴 뒤 즉시 삭제(`shred -u`)하고 메일·메신저·위키에 올리지 않는다. CSV는 사용한 PC의 다운로드 폴더에 남으므로 운영자 개인 PC에서만 받는다.
- 토큰은 서버에 해시만 저장되고, 서버 로그에는 이름과 건수만 남는다(토큰은 남지 않음). 발급자(운영자)·시각·메모는 토큰 목록에 기록된다.
- 권장 흐름: ⑦ 발급 대장 시트에서 `이름,롤,메모` 열을 복사 → 검증 → 일괄 발급 → CSV 저장 → 시트의 "전달 방식·확인일" 열을 채우며 개별 전달 → CSV 삭제.
- 한도: 한 번에 최대 200명(넘으면 나눠서). API로 직접 호출하려면 `POST /v1/auth/tokens/bulk`(admin) `{"entries":[{"name","role","note"}],"allow_privileged":false,"rotate":false,"dry_run":false}`.

**⑨ 규모가 클 때 / 켜는 순간의 공백 줄이기**
- **부서원이 여러 명이면 §6.2.1 ⑩ 일괄 발급을 쓴다**(한 번에 최대 200명). 그래도 켠 직후부터 토큰을 받기 전까지 그 사람은 **viewer(마스킹 강화)** 상태이므로 아래 중 하나로 공백을 줄인다.
  1. **(권장) 공지된 개시 시간대에 운영자 2명이 분담**: 한 명은 켜기·확인, 한 명은 화면 발급·전달. 롤이 같은 부서원은 `author`로 먼저 일괄 발급하고, senior·admin은 나중에 처리한다. 발급 직후 토큰을 보관소에 올리고 대장에 전달 상태를 바로 기록한다.
  2. **켜기 전 호스트에서 미리 일괄 발급(예외적)**: 호스트 스크립트는 인증이 꺼져 있어도 쓸 수 있다.
     ```bash
     cd /home/citec/dev/citec-kb
     # members.txt: 한 줄에 하나, 영문 이름(예: hong.gildong). 출력은 파일로 받아 즉시 보안 보관소로 옮기고 삭제한다.
     umask 077
     while read -r n; do
       t=$(python3 scripts/issue_system_token.py --name "$n" --roles author 2>/dev/null)
       printf '%s\t%s\n' "$n" "$t"
     done < members.txt > /dev/shm/issued_tokens.tsv
     chmod 600 config/auth.json
     ```
     단점: 이 토큰은 **`config/auth.json`에 평문**으로 저장되고(화면 발급분은 해시), 화면 목록에서는 `config` 출처라 **화면에서 회수할 수 없다**(호스트 `--revoke`만). 그래서 부서 일괄 배포의 **편의용 예외**로만 쓰고, 이후 교체 시점에 화면 발급(해시) 방식으로 옮기는 것을 권장한다. 출력 파일(`/dev/shm/...`)은 전달 후 `shred -u`로 삭제한다.
  3. 켜기 직전 준비 시간에 §10의 목록을 미리 정리해 두고, 켠 직후 **일괄 발급 한 번**으로 끝낸다(수 분). 이 방식이 가장 단순하다.

### 6.3 시스템·자동화 토큰
- 시스템(ToolBox, insight-ops 등)은 `X-API-Key: <토큰>` 헤더를 보낸다. 토큰 이름을 `created_by`와 같게(`<시스템>@<판>`) 발급하면 일치 경고가 안 뜬다.
- **MCP 서버(개인 토큰 필수 방식, 권장)**: `.env`에 `MCP_REQUIRE_AUTH=true`를 넣고 `docker compose up -d mcp`로 재시작한다(코드 반영은 `server.py` 마운트라 재빌드 불필요, 단 mcp 이미지에 `uvicorn`이 있어야 하며 `mcp` 패키지 의존성에 포함된다).
  - 동작: MCP 연결 요청마다 `Authorization: Bearer <토큰>` 또는 `X-API-Key`를 검사한다. 헤더가 없거나 API가 익명으로 보는 토큰이면 **401**, 인증 확인용 API(`/v1/auth/me`)가 응답하지 않으면 **503**. 통과한 요청은 **그 사람의 토큰 그대로** API로 전달되므로 롤·마스킹 단계·감사 이름이 개인별로 적용된다(검색 결과의 고객사명 노출 여부, 판정 `decided_by`, `unmask_audit_log`의 `sub` 등).
  - 서버 공용 `CITEC_KB_TOKEN`은 이 모드에서 **사용되지 않는다**(토큰 없는 사용자를 공용 신원으로 대신 통과시키지 않기 위함). `MCP_REQUIRE_AUTH`를 끄면 이전처럼 공용 토큰 방식으로 돌아간다.
  - 토큰 검증 결과는 서버가 잠깐 캐시한다(유효 60초, 무효 10초). **토큰을 회수해도 최대 약 1분은 이미 열린 연결이 통과**할 수 있다. 즉시 차단이 필요하면 회수 후 `docker compose restart mcp`.
  - 토큰 값 자체는 MCP 서버에 저장하지 않는다(메모리 캐시에는 해시만).
- **MCP 서버(공용 토큰 방식, 대안)**: `MCP_REQUIRE_AUTH`를 쓰지 않으면 `.env`의 `CITEC_KB_TOKEN`에 `mcp-server@v1` author 토큰을 넣는다. **MCP를 쓰는 모든 사용자가 이 하나의 신원으로 API를 호출**하므로 개인별 감사가 안 되고, 토큰 없이 접속하는 누구나 author 수준(고객사명 보임)을 얻는다. 임시로만 쓴다.
- **`/v1/jobs`를 부르는 크론**(`scripts/decision_scan_cron.sh`): `API_TOKEN`(admin) 환경변수가 필요하다. 이 스크립트의 이름 형식에는 admin을 줄 수 없으니 `decision-scan-cron` 같은 단순 이름으로 `--roles admin --allow-privileged` 발급한다. 크론 환경 파일 권한을 `600`으로.
- 호출자 목록은 켜기 전에 **반드시 전수 조사**한다(§7 체크 6).

### 6.4 부서원이 하는 일 (사용 방법)

**웹 UI**
1. `http://<서버>:8572/login.html` 접속.
2. **"수동 Bearer / API key"** 입력란에 받은 토큰을 붙여넣고 저장. (OIDC를 켠 뒤에는 "OIDC 로그인" 버튼.)
3. 상단 메뉴에서 로그인 상태·롤을 확인한다. senior/admin은 상단바에 **"원본 보기"** 토글이 나타난다(탭 단위로만 유지).
4. 토큰은 **그 브라우저의 localStorage**에 저장된다. **공용 PC·공유 계정 브라우저에서는 사용 후 로그아웃(토큰 삭제)**. 브라우저를 바꾸면 다시 입력한다.

**API/스크립트**
```bash
export KB=http://<서버>:8573
curl -s $KB/v1/auth/me -H "X-API-Key: $CITEC_KB_API_KEY"      # 내 이름·롤 확인
curl -s $KB/v1/auth/me -H "Authorization: Bearer $TOKEN"      # Bearer도 동일
```
`principal.roles`에 기대한 롤이 있고 `auth_via`가 `apikey`이면 정상이다. `anonymous`/`["viewer"]`면 토큰이 인식되지 않은 것이다.

**Claude Code에서 MCP 연결 (`MCP_REQUIRE_AUTH=true`일 때 필수)**
```bash
# 1) 개인 토큰을 환경변수로 (예: chmod 600 ~/.citec-kb.env 에 적고 셸 시작 때 source)
export CITEC_KB_TOKEN='<운영자에게 받은 개인 토큰>'

# 2) MCP 등록 (한 번만)
claude mcp add --transport http citec-kb http://<서버>:8577/mcp \
  --header "Authorization: Bearer $CITEC_KB_TOKEN"

# 3) 확인 — citec-kb가 connected 여야 함. 401이면 토큰 오타·회수
claude mcp list
curl -s http://<서버>:8573/v1/auth/me -H "Authorization: Bearer $CITEC_KB_TOKEN"   # 이름·롤 확인
```
- 프로젝트 공유 `.mcp.json`에는 토큰 값을 적지 않고 `"headers": {"Authorization": "Bearer ${CITEC_KB_TOKEN}"}`처럼 환경변수 확장만 쓴다(자세한 형식은 `docs/MCP.md`). `.mcp.json`을 커밋해도 토큰은 들어가지 않는다.
- `--header` 값은 `~/.claude.json`에 평문으로 저장되니 홈 디렉터리 파일 권한(`chmod 600 ~/.claude.json`)을 지키고, 공용 계정·공용 서버에서는 개인 토큰을 등록하지 않는다.
- 토큰을 교체(rotate)하면 `claude mcp remove citec-kb` 후 새 토큰으로 다시 `add` 한다.
- 이 토큰으로 MCP 도구가 보는 데이터의 마스킹 단계는 **본인 롤**을 따른다(author는 pii·IP 마스킹, senior/admin도 MCP에서는 원본 보기 토글이 없어 기본 마스킹). 업로드·등록 같은 쓰기 도구도 본인 롤로 판정된다.

**토큰 취급 수칙** (부서 전원)
- 토큰을 채팅·티켓·위키·소스코드·스크린샷에 남기지 않는다. `.env`·셸 히스토리는 `chmod 600`.
- 유출·분실 의심 시 **즉시 운영자에게 알린다**. 운영자는 바로 회수한다(§9).
- 퇴사·부서 이동·역할 변경 시 운영자가 토큰을 회수/재발급한다.

---

## 7. 켜기 전 사전 점검 (운영자 체크리스트)

각 항목은 **켜기 전에** 완료한다.

- [ ] 1. **부서 공지 완료**(§10 템플릿) — 켜는 일시·영향·문의처 포함.
- [ ] 2. **운영 `.env` 확인**
  ```bash
  grep -nE '^(AUTH_MODE|APP_ENV|OIDC_JWT_SECRET|MOCK_OIDC_ENABLED|AUTH_TOKENS_JSON|CITEC_KB_TOKEN)' .env
  docker compose exec -T api printenv AUTH_MODE APP_ENV
  ```
  - `AUTH_MODE`는 정확한 값으로 확인한다. `APP_ENV=dev`이면 §5의 dev 경로가 열려 있는지 점검하고 필요하면 `OIDC_JWT_SECRET`을 비워 둔다.
  - `AUTH_TOKENS_JSON`에 `dev-admin` 같은 **예시 토큰이 들어 있지 않은지** 확인한다(`.env.example` 주석의 예시를 그대로 쓰면 공개 admin 토큰이 된다).
- [ ] 3. **admin 토큰 2개 이상 발급·보관** (§6.2 a). 본인 토큰이 실제로 인식되는지 off 상태에서는 확인할 수 없으므로 켠 직후 `auth/me`로 검증한다.
- [ ] 4. **`config/auth.json` 권한 `600`**, `.gitignore` 포함 확인. 서버에서 `git pull`하기 전에 백업(추적 해제 커밋이 파일을 지울 수 있다).
- [ ] 5. **부서원 토큰 발급 준비**: 영문 이름 목록·롤을 확정하고(§6.2.1 ③), 온톨로지 담당자 명단의 이름과 일치하는지 대조한다. 켠 뒤 admin 화면에서 발급할 운영자 2명과 전달 보관소를 정해 둔다. 인원이 많으면 §6.2.1 ⑨의 공백 줄이기 방법을 정한다.
- [ ] 6. **API 호출자 전수 조사 → 각 호출자에 토큰 배정**
  - MCP 연결 부서원(개인 토큰을 Claude Code에 등록해야 함 — 부서 공지에 포함), ToolBox/insight-ops/agent-room 등 시스템 등록자, `decision_scan_cron.sh`(`API_TOKEN`), 문서 업로드 도구·`/api/upload` 호출자, 수동 curl 스크립트, 대시보드/모니터링.
  - 호출 로그에서 찾는다: admin 화면의 접속 로그 또는 `X-Citec-Client` 별 집계(`EXTERNAL_API.md` §로그). 누락된 호출자는 켠 순간 401/마스킹 증가로 나타난다.
- [ ] 7. **§5 공백 대응 결정**(네트워크 제한 확인 또는 코드 보강 PR 일정).
- [ ] 8. **롤백 담당자·절차 확인**(§9). 켠 사람과 되돌릴 수 있는 사람이 같은 시간대에 대기.
- [ ] 9. **백업**: `config/auth.json`, `.env`, 필요 시 DB 백업(`BACKUP_RESTORE.md`). 켜는 작업은 DB 마이그레이션이 없지만 직전 상태를 복원 가능하게 둔다.
- [ ] 9-1. **전송 구간 암호화(HTTPS) 결정**: `AUTH_MODE=apikey`는 토큰을 매 요청 헤더로 보내므로 평문 HTTP에서는 같은 망에서 스니핑될 수 있다. 신뢰할 수 없는 구간이 있으면 켜기 전에 `docs/WEB_TLS_OPTION_B_20261216.md`로 HTTPS를 먼저 적용한다(안 하기로 하면 근거를 기록).
- [ ] 10. **시간대 선정**: 야간 `restart_api_if_idle.sh`(04:00)와 겹치지 않게, 인제스트·동의어 마이닝이 돌지 않는 시간. api 재시작은 진행 중 SSE 응답을 끊을 수 있다.

---

## 8. 개시 절차 (단계별)

### 8.0 권장: 리허설 먼저
운영과 같은 구성의 시험 스택(또는 개발 서버)에서 `AUTH_MODE=apikey`로 한 번 켜 보고 §8.3 확인 항목을 모두 실행한다. 이 저장소의 인증 경로 테스트는 개발 환경에서만 수행됐고 **운영 설정 경로는 미검증**이다.

### 8.1 사전 준비 (켜기 전날까지)
§7 체크리스트 완료. admin 토큰 2개, 시스템 토큰(MCP 등), 크론 토큰 발급 완료.

### 8.2 켜기 (당일, 운영자)
```bash
cd /home/citec/dev/citec-kb

# 1) 백업
cp .env .env.bak.$(date +%Y%m%d%H%M)
cp config/auth.json config/auth.json.bak.$(date +%Y%m%d%H%M)

# 2) MCP 개인 토큰 필수화 + 크론 토큰 반영(해당 시)
echo 'MCP_REQUIRE_AUTH=true' >> .env      # 이미 있으면 값만 수정

# 3) AUTH_MODE 설정
sed -i 's/^AUTH_MODE=.*/AUTH_MODE=apikey/' .env
grep -n '^AUTH_MODE' .env        # AUTH_MODE=apikey 이어야 함

# 4) 재시작 (재빌드 불필요, 환경변수라 재시작은 필수)
docker compose up -d api mcp
docker compose logs --tail=50 api   # 에러 없이 기동되는지
```

### 8.3 즉시 확인 (켠 직후 10분 내)
`$KB`=API 주소, `$ADMIN`=운영자 토큰.

```bash
# (1) 모드 확인
curl -s $KB/v1/auth/status | python3 -m json.tool        # "enforced": true

# (2) 토큰 없는 쓰기 → 401
curl -s -o /dev/null -w '%{http_code}\n' -X POST $KB/v1/failure-buckets -H 'Content-Type: application/json' -d '{}'

# (3) 토큰 없는 읽기 → 200 (마스킹 viewer 수준)
curl -s -o /dev/null -w '%{http_code}\n' $KB/v1/failure-buckets

# (4) 내 신원·롤
curl -s $KB/v1/auth/me -H "X-API-Key: $ADMIN"            # auth_via=apikey, roles에 admin

# (5) 틀린 토큰 → 익명 취급(쓰기 시 401)
curl -s -o /dev/null -w '%{http_code}\n' -X POST $KB/v1/failure-buckets -H 'X-API-Key: wrong' -H 'Content-Type: application/json' -d '{}'

# (6) 롤 부족 → 403: author 토큰으로 admin 전용(예: 토큰 목록)
curl -s -o /dev/null -w '%{http_code}\n' $KB/v1/auth/tokens -H "X-API-Key: $AUTHOR_TOKEN"

# (7) 마스킹 상태
curl -s $KB/v1/health | python3 -m json.tool | grep -A3 masking
```

기대: (2) 401, (3) 200, (4) admin, (5) 401, (6) 403, (7) `ok: true`.
웹: `login.html`에서 토큰 입력 → 로그인 상태 표시 → `search.html` 검색 → senior/admin은 "원본 보기" 토글 노출.
MCP: (a) 토큰 없이 `curl -s -o /dev/null -w '%{http_code}\n' -X POST http://<서버>:8577/mcp` → 401, (b) 본인 토큰으로 등록한 Claude Code에서 `kb_search` 1회 → 결과 정상, 고객사명 노출은 본인 롤(author는 보임·viewer는 가림)과 일치, (c) `unmask_audit_log`·접속 로그에 공용 이름이 아닌 본인 이름이 남는지 확인.
시험 쓰기: `created_by`를 `-test`로 끝낸 시험 버킷을 하나 등록해 200 확인(시험 데이터로 저장되어 목록·검색에서 제외됨).

### 8.4 개시 후 24시간 모니터링
- `docker compose logs -f api | grep -E ' 401 | 403 |failed to load'` — 예상 못한 401/403(= 토큰 없는 호출자) 수집.
- admin 화면의 호출 로그에서 `X-Citec-Client`별 401 증가 확인.
- 부서원 문의 채널 상시 확인(§11 FAQ 참고). 문제가 크면 즉시 롤백(§9).
- **비정상 징후**: 모든 토큰이 갑자기 401 → `config/auth.json`이 깨졌을 수 있다(로그 `failed to load …/auth.json`). 아래 §11 참고.

### 8.5 안정화 (1~2주)
- 토큰 대장과 실제 사용자를 대조해 불필요한 토큰 회수.
- §5 공백을 코드/네트워크로 닫는다.
- SSO(`oidc`) 전환 여부 결정. 전환은 별도 절차(`OIDC_IDP_SETUP.md`)이며, **운영 IdP로는 아직 검증되지 않았다**(Keycloak 로컬 e2e까지 수행).

---

## 9. 롤백·사고 대응

| 상황 | 조치 |
|---|---|
| 업무 장애(예상 못한 호출자 대량 401, 부서 혼란) | `.env`에서 `AUTH_MODE=off` → `docker compose up -d api mcp`. 토큰 파일은 그대로 둬도 무해(off는 토큰표를 읽지 않음). 원인 정리 후 재시도 |
| 토큰 유출 | `python3 scripts/issue_system_token.py --revoke <이름>` — 다음 요청부터 API는 401(재시작 불필요). MCP는 검증 캐시 때문에 최대 약 1분 지연되므로 급하면 `docker compose restart mcp`. admin 화면에서 발급한 토큰은 화면에서 회수. 이후 `--rotate`로 재발급. 유출된 토큰으로 이뤄진 판정·등록은 감사 이력(`decision_verdicts.auth_via`, `unmask_audit_log`)으로 범위를 확인 |
| senior/admin 토큰 유출 | 위와 동일 + `unmask_audit_log`에서 해당 `sub`의 원본 열람 이력을 즉시 조회 |
| `auth.json`이 깨져 전부 401 | 의도된 동작(회수된 토큰이 캐시에 남지 않게 모든 파일 토큰 거부). 백업으로 복원하거나 JSON 수정. `AUTH_TOKENS_JSON` 환경변수 토큰과 admin 화면 발급 토큰(`data/auth_tokens.json`)은 영향 없음 |
| 마지막 admin 토큰 분실 | 호스트에서 `issue_system_token.py --roles admin --allow-privileged`로 새로 발급(호스트 접근 권한이 곧 최후 수단) |

원본 열람 이력 조회:
```sql
SELECT created_at, sub, roles, path, counts, outcome FROM unmask_audit_log ORDER BY id DESC LIMIT 50;
```

---

## 10. 부서 공지 템플릿

> **[공지] citec-kb 인증(AUTH_MODE) 적용 안내**
> - 일시: YYYY-MM-DD HH:MM (약 N분, api 재시작 포함)
> - 무엇이 바뀌나: 앞으로 쓰기·판정·관리 기능은 개인 토큰이 필요합니다. 읽기(검색·질의)는 토큰 없이도 되지만 **토큰이 없으면 고객사명·호스트명까지 마스킹**되어 보입니다.
> - 해야 할 일: ① 운영자에게 받은 개인 토큰을 `login.html`에서 1회 입력 ② `auth/me`로 이름·롤 확인 ③ **Claude Code에 MCP 재등록**(`claude mcp add … --header "Authorization: Bearer $CITEC_KB_TOKEN"`, 절차는 안내서 §6.4) ④ 토큰 공유·채팅 게시 금지
> - 토큰 신청: <담당자/채널>에 사번·이름·필요한 롤(author/senior)을 알려 주세요.
> - 문제 발생 시: <문의 채널>. "무엇을 했을 때 어떤 코드(401/403)가 나왔는지" 알려 주세요.
> - 되돌림: 장애 시 운영자가 즉시 이전 상태(off)로 복원합니다.

---

## 11. 자주 겪는 문제 (FAQ·트러블슈팅)

| 증상 | 원인 | 조치 |
|---|---|---|
| 웹에서 갑자기 고객사명이 `[CUST-1]`로 보인다 | 토큰 없음 → viewer 마스킹 | `login.html`에서 토큰 입력(author 이상) |
| 쓰기 시 **401** | 토큰 없음·틀림·회수됨·헤더 이름 오류 | `auth/me`로 확인. 헤더는 `X-API-Key` 또는 `Authorization: Bearer` |
| 쓰기 시 **403** `requires one of roles…` | 롤 부족 | 운영자에게 필요한 롤 요청(최소 롤 원칙) |
| `auth/me`가 `anonymous`·`["viewer"]` | 토큰이 표에 없음(오타·줄바꿈 포함 복사·회수) | 토큰 앞뒤 공백 제거, 재발급 |
| 온톨로지 판정이 거부됨 | 토큰 이름이 분야 담당자 명단의 이름과 불일치 | admin이 명단 이름과 토큰 이름을 맞춤 |
| 결정 판정 시 `decided_by`가 내가 입력한 이름과 다르다 | 켜지면 서버가 토큰 이름을 사용(정상) | — |
| `created_by_warning` 응답 | 본문 `created_by`가 토큰 이름과 다름(거부는 아님) | 시스템 토큰 이름을 `created_by`와 맞춤 |
| Claude Code에서 citec-kb MCP가 연결 실패(401) | 토큰 미등록·오타·회수·`$CITEC_KB_TOKEN` 환경변수가 비어 있는 채로 `add` | `auth/me`로 토큰 확인 후 `claude mcp remove citec-kb` → 다시 `add --header` |
| MCP 연결이 503 | MCP가 인증 확인용 API에 닿지 못함(api 다운·재시작 중) | api 상태 확인 후 재시도 |
| MCP 도구 결과가 갑자기 마스킹 | 본인 토큰의 롤이 viewer이거나 토큰 없이 공용 방식(`MCP_REQUIRE_AUTH=false`)으로 접속 | 개인 토큰 롤 확인, `MCP_REQUIRE_AUTH` 값 확인 |
| 크론 `decision_scan_cron.sh`가 실패 | `API_TOKEN`(admin) 없음 | 크론 환경에 토큰 추가 |
| admin 화면에서 토큰 발급이 409 | `AUTH_MODE=off` 상태 | 호스트에서 최초 admin 토큰 발급 후 켠 뒤 사용 |
| 토큰 회수 후에도 접근이 된다 | 읽기는 원래 토큰 없이 열려 있음 | 회수는 쓰기·원본 열람·판정을 막는 것. 읽기는 viewer로 계속 가능 |
| 모든 토큰이 일제히 401 | `config/auth.json` 파손(§9) | 로그 `failed to load` 확인 후 복원 |
| 브라우저를 바꾸니 로그아웃 | 토큰은 브라우저 localStorage에 저장 | 새 브라우저에서 다시 입력 |

---

## 12. 역할별 한눈에 보는 할 일

| 역할 | 켜기 전 | 켠 날 | 켠 뒤 |
|---|---|---|---|
| **운영자(admin)** | 점검 §7, admin 토큰 2개, 시스템 토큰, 공지 | §8.2·8.3 실행, 롤백 대기 | 로그 모니터링, 토큰 대장 관리, §5 공백 처리, 퇴사·이동 시 회수 |
| **선임(senior)** | 판정 업무 범위 확인, 토큰 수령 | 로그인·`auth/me`·원본 보기 토글 확인 | 원본 열람은 업무상 필요할 때만(감사 로그에 남음) |
| **부서원(author)** | 공지 확인, 토큰 신청 | 로그인 후 검색·등록 1회 확인 | 토큰 비공유, 공용 PC 로그아웃, 유출 의심 즉시 신고 |
| **자동화 담당** | 호출자 목록 제출, 토큰 수령·환경변수 반영 | 해당 시스템 호출 테스트 | 401·`created_by_warning` 로그 점검 |

---

## 12.5 운영 서버 반영 절차 (코드 배포 → 인증 개시 → 롤백)

이 문서의 기능(MCP 개인 토큰, 토큰 일괄 발급)을 운영 서버에 올리는 순서다. **코드 배포(1~3단계)와 인증 개시(4단계)는 분리**한다. 코드를 먼저 올려 두어도 `AUTH_MODE=off`·`MCP_REQUIRE_AUTH`가 꺼져 있으면 사용자 동작은 이전과 같다.

> 이 절차는 `scripts/git_pull_deploy.sh`와 `docker-compose.yml`을 읽고 정리한 것이며, 운영 서버에서 실행해 본 결과가 아니다. 1단계의 사전 확인에서 막히는 항목이 있으면 거기서 멈추고 원인을 먼저 푼다.

### 반영 대상

| 구분 | 변경 파일 | 영향 |
|---|---|---|
| API | `apps/api/app/auth/admin_tokens.py`, `routers/auth_tokens.py` | 일괄 발급 `POST /v1/auth/tokens/bulk` 추가. 개별 발급 동작은 동일 |
| 웹 | `apps/web/public/admin.html` | bind-mount라 재빌드 불필요. 브라우저는 강제 새로고침(Ctrl+F5) |
| MCP | `mcp-server/server.py`, `docker-compose.yml` | 개인 토큰 검사(`MCP_REQUIRE_AUTH`) 추가. 꺼져 있으면 기존 동작 |
| 문서 | 이 문서, `docs/MCP.md` | 동작 영향 없음 |

DB 마이그레이션 없음 · 이미지 재빌드 없음 · 이 반영만으로 `AUTH_MODE`는 켜지지 않는다.

### 1단계. 반영 전 확인 (운영 서버)

```bash
cd ~/citec-kb                                   # git_pull_deploy.sh의 PROJECT_DIR 기본값
git status --porcelain                          # 비어 있어야 함(dirty면 배포 스크립트가 중단)
git remote -v                                   # origin 이 사내 GitHub(code.sdsdev.co.kr)인지
docker compose exec -T mcp python -c "import mcp, uvicorn; print('ok')"   # MCP 이미지에 필요한 라이브러리
cp .env .env.bak.$(date +%Y%m%d%H%M)
```

- [ ] GitHub.com `pjhwa/citec-kb`의 `main`이 사내 원격에 반영돼 있다(미러 방식은 이 문서가 확인하지 못했다. 반영 전이면 담당자에게 요청).
- [ ] 서버가 git에 연결돼 있지 않다면 이 절차 대신 `scripts/out.sh`(개발) + `scripts/in.sh`(운영) 번들 배포를 쓴다.
- [ ] 04:00 `restart_api_if_idle.sh`와 겹치지 않는 시간이다. 인제스트·동의어 마이닝·백필이 도는 중이 아니다(배포 스크립트도 api가 바쁘면 막는다).
- [ ] 이 시점에 사용자에게 "api·mcp 재시작 약 1~3분, 진행 중 질의 끊김"을 공지했다.

### 2단계. 코드 반영

```bash
./scripts/git_pull_deploy.sh --dry-run            # 가져올 커밋·변경 파일 목록만 확인
./scripts/git_pull_deploy.sh --force-image-diff   # pull(--ff-only) → api/worker/web/mcp 재시작 → 헬스체크
```

- **`--force-image-diff`가 필요한 이유**: 스크립트는 `docker-compose.yml` 변경을 "이미지 재빌드 필요"로 보고 기본적으로 중단한다. 이번 변경은 mcp 환경변수 한 줄이라 재빌드가 필요 없으므로 확인 후 강제 진행한다. 이 플래그로 무시되는 변경이 **compose의 그 한 줄뿐인지** `--dry-run` 출력으로 확인한다(Dockerfile·`requirements*.txt`가 섞여 있으면 중단하고 번들 배포로 전환).
- 재시작 후 헬스체크가 실패하면 스크립트가 직전 커밋으로 자동 롤백한다(`--no-rollback`을 쓰지 않는다).
- **알아둘 점**: 스크립트의 `docker compose restart`는 compose 파일의 **새 환경변수를 읽지 않는다.** 그래서 이 단계만으로는 `MCP_REQUIRE_AUTH` 설정이 mcp 컨테이너에 들어가지 않는다. 4단계에서 `up -d mcp`로 적용한다.

### 3단계. 반영 확인 (인증은 아직 꺼진 상태)

```bash
curl -s http://127.0.0.1:8573/v1/health | head -c 300
docker compose ps                                  # api, worker, web, mcp 모두 Up/healthy
docker compose logs --tail=30 api mcp              # 에러 없는지

# 일괄 발급 API가 올라왔는지 — AUTH_MODE=off면 409(정상). 404면 코드가 반영되지 않은 것
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8573/v1/auth/tokens/bulk \
  -H 'Content-Type: application/json' -d '{"entries":[{"name":"x.y"}],"dry_run":true}'
```

- [ ] 브라우저에서 `admin.html`을 강제 새로고침 → "접근 제어"에 **"일괄 발급 (부서원 여러 명)"** 펼침이 보인다(`AUTH_MODE=off`이면 발급 버튼이 비활성인 것이 정상).
- [ ] 기존 기능 회귀 확인: 검색(`search.html`), MCP `kb_search` 1회, `login.html` 열림.
- [ ] 여기까지가 **코드 배포 완료**다. 인증을 켜는 날까지 이 상태로 둘 수 있다.

### 4단계. 인증 개시 (개시일, §7·§8과 연결)

사전: §7 체크리스트 전체 완료, 부서 공지(§10) 완료, 호스트에서 admin 토큰 2개 발급(§6.2 a).

```bash
cd ~/citec-kb
sed -i 's/^AUTH_MODE=.*/AUTH_MODE=apikey/' .env
grep -q '^MCP_REQUIRE_AUTH=' .env && sed -i 's/^MCP_REQUIRE_AUTH=.*/MCP_REQUIRE_AUTH=true/' .env || echo 'MCP_REQUIRE_AUTH=true' >> .env
grep -nE '^(AUTH_MODE|MCP_REQUIRE_AUTH)=' .env                 # 두 줄 확인

docker compose up -d api mcp          # restart가 아니라 up -d — 환경변수 변경을 반영해 컨테이너를 재생성
docker compose exec -T api printenv AUTH_MODE                  # apikey
docker compose exec -T mcp printenv MCP_REQUIRE_AUTH           # true

curl -s http://127.0.0.1:8573/v1/auth/status | python3 -m json.tool        # "enforced": true
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8577/mcp  # 401 (토큰 없는 MCP 연결 거부)
```

이어서 **§8.3 즉시 확인 7항목**을 실행하고, admin 토큰으로 `admin.html`에 로그인해 **일괄 발급(§6.2.1 ⑩)**으로 부서원 토큰을 발급·전달한다. 전달이 끝날 때까지는 토큰 없는 사용자가 viewer 마스킹으로 보이므로(§4) 발급은 개시 직후 바로 이어서 한다.

### 5단계. 롤백

| 대상 | 방법 | 비고 |
|---|---|---|
| MCP 개인 토큰 필수만 해제 | `.env`에서 `MCP_REQUIRE_AUTH=false` → `docker compose up -d mcp` | 코드는 그대로 둬도 됨 |
| 인증 전체 해제 | `.env`에서 `AUTH_MODE=off`, `MCP_REQUIRE_AUTH=false` → `docker compose up -d api mcp` | 토큰 파일은 그대로 둬도 무해 |
| 코드 되돌리기 | 2단계에서 자동 롤백됐으면 이미 완료. 수동이면 `git revert <머지 커밋>` 후 재배포 | DB 변경이 없어 DB 되돌림 순서 문제는 없음 |
| `.env` 복원 | `cp .env.bak.<시각> .env` → `docker compose up -d api mcp` | 1단계의 백업 |

### 반영 후 점검 (24시간)
- `docker compose logs -f api mcp | grep -E ' 401 | 403 |ERROR'`로 예상 못한 호출자·토큰 오류를 수집한다(§8.4).
- 안내서 §7 체크 6의 호출자 목록과 대조해 누락 호출자에 토큰을 배정한다.

---

## 13. 이 문서가 확인하지 못한 것

- **운영 환경에서 켠 실적 없음.** 모든 동작 설명은 코드 열람과 기존 문서에 근거한다. 개발 환경 자동 테스트는 있으나 운영 설정(`APP_ENV`, 프록시, 실제 IdP) 경로는 미검증이다.
- §5의 "롤 게이트 없음"은 `require_roles` 부재를 `grep`으로 확인한 것이며, 각 라우트의 다른 보호 수단(프록시·네트워크)은 확인하지 않았다.
- 운영 `.env`·`config/auth.json`·실제 호출자 목록은 보지 못했다. §7의 점검으로 확인해야 한다.
- 웹 UI의 개별 페이지가 토큰을 모든 호출에 붙이는지는 화면 단위로 시험하지 않았다(`auth.js`의 공용 헬퍼를 쓰는 것은 확인). 리허설에서 `search`·`doc`·`decision`·`ontology`·`admin` 화면을 각각 열어 본다.
- 다중 부서원 동시 로그인·토큰 수백 개 규모에서의 성능은 측정하지 않았다(토큰표는 파일 변경 시에만 재적재).
