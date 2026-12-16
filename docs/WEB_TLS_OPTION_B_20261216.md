# citec-kb HTTPS 제공 — B안(웹 컨테이너 nginx에서 TLS 종단) 설계·분석·구현

작성: 2026-12-16 · 상태: **구현 완료(옵트인), 운영 적용 절차 정리됨(§6–7), 운영 서버 미적용** · 기본 동작은 바뀌지 않는다.

## 1. 요약

- 웹 컨테이너의 nginx가 `443`에서 TLS를 종단하고, 같은 주소에서 **웹·API(`/v1`)·MCP(`/mcp`)를 모두 HTTPS로** 제공한다.
- 사용자와 Claude Code는 `https://<도메인>/…` 하나만 쓴다. 기존 포트 `8572/8573/8577` 평문 경로는 호스트 내부 전용으로 돌릴 수 있다.
- 기본 `docker-compose.yml`과 `nginx.conf`는 그대로 두고, **오버레이 파일(`docker-compose.tls.yml`)을 `.env`의 `COMPOSE_FILE`로 켜는** 방식이라 켜고 끄기가 `.env` 한 줄이다.
- 인증서·키는 저장소에 넣지 않는다(`certs/`는 `.gitignore`).

## 2. 분석 — 현재 구조와 B안이 필요한 이유

| 항목 | 현재 | 문제 |
|---|---|---|
| 웹 nginx | `listen 80`만, `/v1/`만 api로 프록시 | TLS 없음 |
| 외부 포트 | 웹 8572, API 8573, MCP 8577 모두 `0.0.0.0` | 토큰(`Authorization`)이 평문으로 다닌다 |
| MCP | 별도 포트 8577, 웹 nginx를 거치지 않음 | 웹만 HTTPS로 해도 MCP는 평문 |
| 배포 스크립트 | `git_pull_deploy.sh`가 `http://127.0.0.1:8572/v1/health`로 헬스체크 | 8572를 HTTPS 리다이렉트로 바꾸면 헬스체크가 깨진다 |
| `index.html` | MCP 주소를 `http://<host>:8577/mcp`로 생성 | HTTPS 접속 시 안내가 틀린다 |

B안을 고른 이유(A안 호스트 프록시, C안 사내 LB와 비교)는 다음과 같다. **프록시 설정이 저장소에서 버전 관리되고**, 호스트에 별도 nginx 설치·권한이 필요 없으며, 폐쇄망 코드 배포(`git_pull_deploy.sh`)로 함께 반영된다. 대가로 **인증서 갱신 시 웹 컨테이너 재시작이 필요**하고, 호스트 80/443을 다른 프로세스가 점유하면 포트를 바꿔야 한다.

## 3. 설계

```
클라이언트 ──https:443──▶ web(nginx) ─┬─ /            정적 파일
                                     ├─ /v1/, /api/*  → api:8000
                                     └─ /mcp          → mcp:8100 (스트리밍)
호스트 내부 ──http:127.0.0.1:8572──▶ web(nginx :80)  (헬스체크·배포 스크립트용, 동일 내용)
(선택)  ──http:80──▶ web :81 → 301 https://<host>/…
```

설계 결정:

1. **`apps/web/nginx-tls.conf` 신규, `nginx.conf` 무변경.** TLS 켠 서버는 이 파일을 같은 경로(`/etc/nginx/conf.d/default.conf`)에 마운트해 기본 설정을 대체한다. 기본 `nginx.conf`를 쓰는 기존 운영은 영향이 없다.
2. **컨테이너 안 `:80` 서버는 유지**한다(평문, 앱 전체 제공). 호스트에서는 `WEB_BIND_ADDR=127.0.0.1`로 publish해 배포 스크립트 헬스체크가 계속 동작하게 한다.
3. **`/mcp`는 버퍼링 끔**(`proxy_buffering off`, `proxy_request_buffering off`, 읽기 타임아웃 1시간). MCP streamable-http는 SSE 스트림을 쓰므로 버퍼링하면 응답이 막힌다. `Authorization`/`X-API-Key`는 nginx가 그대로 전달하므로 `MCP_REQUIRE_AUTH`의 게이트가 변함없이 동작한다.
4. **`X-Forwarded-Proto: https`와 `proxy_redirect`** : 백엔드가 `http://` 절대 주소로 리다이렉트(예: 슬래시 보정 307)해도 접속한 `scheme://host:port`로 되돌려 https가 유지된다.
5. **포트 바인딩 파라미터화**: `docker-compose.yml`의 `8572/8573/8577`을 `${WEB_BIND_ADDR}`, `${API_BIND_ADDR}`, `${MCP_BIND_ADDR}`(기본 `0.0.0.0`)로 바꿨다. 기본값이라 **미설정 시 동작 동일**하고, HTTPS 적용 후 `127.0.0.1`로 두면 평문 외부 경로가 닫힌다.
6. **TLS 프로토콜**: TLS 1.2/1.3만. 세션 티켓 끔. **HSTS는 주석 처리**(켠 뒤 되돌리기 어렵다 — §9).
7. **인증서**: `certs/tls.crt`(서버+중간 CA 체인), `certs/tls.key`를 읽기 전용 마운트. 경로는 `TLS_CERT_DIR`로 변경 가능.

범위 밖: Keycloak(8576)·Postgres·Redis·Neo4j 포트(원래 외부 노출 대상이 아님 — 방화벽 확인 권장), HTTP/3, 클라이언트 인증서(mTLS), 인증서 자동 갱신(ACME).

## 4. 구현 (변경 파일)

| 파일 | 내용 |
|---|---|
| `apps/web/nginx-tls.conf` | 신규. `:80`(평문), `:443`(TLS, `/mcp` 포함), `:81`(리다이렉트 전용) |
| `docker-compose.tls.yml` | 신규 오버레이. `443` publish, TLS 설정·인증서 마운트 |
| `docker-compose.yml` | `ports`에 `*_BIND_ADDR` 변수 도입(기본값 동일) |
| `scripts/make_tls_cert.sh` | 시험용 자체 서명 인증서 생성(SAN 지원, 덮어쓰기 거부) |
| `apps/web/public/index.html` | HTTPS 접속이면 MCP 안내 주소를 `https://<origin>/mcp`로 |
| `apps/api/tests/test_web_tls_conf.py` | 두 nginx 설정의 location 일치·TLS 핵심 설정 정적 검사 |
| `docs/MCP.md`, `docs/AUTH_MODE_OPERATIONS_GUIDE_20261216.md` | HTTPS 주소·CA 안내, 사전 점검에 HTTPS 항목 |
| `.gitignore` | `certs/` |

`nginx-tls.conf`는 기본 설정의 location을 **복제**한다(include로 공유하려면 기본 `nginx.conf`를 고쳐야 해서 피했다). 한쪽만 고치면 어긋나므로 테스트가 location 목록 일치(차이는 `/mcp`뿐)를 검사한다. 단 location 안의 세부 지시어 일치까지는 검사하지 않는다.

## 5. 검증 결과 (개발 서버, 가짜 백엔드 + 실제 `nginx:1.30.7-alpine`)

| 확인 | 결과 |
|---|---|
| `/` HTTPS, 인증서 검증, HTTP/2 | 200, verify OK, HTTP/2 |
| `/v1/health` 경유 시 `Authorization`, `X-Forwarded-Proto` | 백엔드에 `Bearer …`, `https`로 도착 |
| `/mcp` POST 경유 시 `Authorization` | 그대로 도착 |
| 백엔드의 `http://` 307 리다이렉트 | `https://kb.test:18443/…`(포트 유지)로 재작성(`/v1`, `/mcp` 둘 다) |
| SSE 스트림 `/mcp` | 0.7초 간격 청크가 **지연 없이** 도착(버퍼링 안 됨) |
| TLS 1.1 | 거부 |
| CA 미신뢰 클라이언트 | 연결 실패(curl exit 60) |
| 컨테이너 `:80` 평문, `:81` 리다이렉트 | 앱 응답 / `301 https://<host>/…` |
| `docker compose config`(오버레이 병합) | 443·마운트 정상 |
| `pytest tests/test_web_tls_conf.py` | 3 passed |

**검증하지 못한 것**: 실제 api/mcp 컨테이너와 연결한 end-to-end(가짜 백엔드로 대체), 실제 Claude Code의 HTTPS MCP 연결, 사내 CA 체인 인증서, 운영 서버. 운영 반영 때 §7 체크로 확인한다.

## 6. 적용 전 준비 (운영자 결정·확인)

적용 전에 아래를 **모두 정하거나 확인**한다. 하나라도 비면 §7로 가지 않는다.

| # | 확인 | 방법 / 기준 |
|---|---|---|
| 1 | **접속 주소** 확정 | 도메인(DNS 등록 완료) 권장. IP로만 접속하는 사용자가 있으면 그 IP를 인증서 SAN에 넣어야 한다 |
| 2 | **인증서** 확보 | 사내 CA 발급 `tls.crt`(서버 인증서 + 중간 CA 순서로 이은 파일)와 `tls.key`. SAN에 위 주소가 모두 포함돼야 한다. 자체 서명은 시험용 |
| 3 | **호스트 포트** 점유 확인 | `ss -ltn \| grep -E ':(80\|443)\b'`. 443이 점유면 `.env`에 `WEB_TLS_PORT=8443`처럼 지정(사용자 URL에 `:8443`이 붙고, 방화벽도 그 포트를 열어야 한다). 호스트 80이 점유면 리다이렉트는 쓰지 않는다 |
| 4 | **방화벽** | 사용자 PC → 서버 `443`(또는 `WEB_TLS_PORT`) 허용 |
| 5 | **8573/8577 직접 호출자** 조사 | API(8573)·MCP(8577)에 직접 붙는 스크립트·시스템·부서원 MCP 설정이 있는지. 접속 로그(admin 화면) 또는 `ss -tnp \| grep -E ':(8573\|8577)'`. 있으면 새 주소로 옮길 계획을 세운다. §7의 5단계(포트 닫기)를 하기 전까지는 기존 주소가 계속 동작한다 |
| 6 | **클라이언트 신뢰 설정** | 사내 CA가 PC 신뢰 저장소에 이미 있으면 불필요. 없으면 CA 인증서 배포 방법과 `NODE_EXTRA_CA_CERTS` 안내를 준비(§8) |
| 7 | **운영 서버의 현재 상태** | `git status`가 깨끗한지, `.env` 백업, `docker compose ps`가 모두 healthy인지 |
| 8 | **일정·담당** | 한가한 시간(야간 `restart_api_if_idle.sh` 04:00, 인제스트·마이닝 시간 제외). 적용자와 롤백 가능한 사람이 같은 시간대에 대기. 부서 공지(5단계에서 주소가 바뀌므로) |
| 9 | **AUTH_MODE와의 순서** | AUTH_MODE를 켤 예정이면 **HTTPS 적용·확인 후** 켠다(`AUTH_MODE_OPERATIONS_GUIDE_20261216.md` §7 9-1) |

## 7. 운영 서버 적용 절차

전체는 **두 단계로 나눠** 위험을 줄인다. 1~4단계는 **기존 주소를 그대로 둔 채** HTTPS를 *추가*하고, 5단계에서만 평문 외부 경로를 닫는다. 4단계까지는 문제가 생기면 `.env` 한 줄을 지우는 것으로 원복된다.

| 단계 | 하는 일 | 서비스 영향 |
|---|---|---|
| 0 | 사전 점검·백업 | 없음 |
| 1 | 코드 반영(`git_pull_deploy.sh`) | api/worker/web/mcp **재시작**(수십 초) |
| 2 | 인증서 배치 | 없음 |
| 3 | TLS 켜기(web 재생성) | web **재생성**(수 초). 기존 평문 주소도 계속 동작 |
| 4 | 동작 확인 | 없음 |
| 5 | 평문 외부 경로 닫기·안내(호출자 이전 후) | web/api/mcp 재생성(수십 초) |
| 6 | 사후 점검 | 없음 |

### 0단계. 사전 점검·백업

```bash
cd <운영 프로젝트 디렉터리>
git status --short                         # 깨끗해야 한다(.gitignore 대상 제외)
docker compose ps                          # 전부 Up/healthy
cp -p .env ".env.bak.$(date +%Y%m%d%H%M)"  # 되돌리기용
ss -ltn | grep -E ':(80|443|8572|8573|8577)\b'   # §6 3번 재확인
```

### 1단계. 코드 반영

`docker-compose.yml`이 바뀐 변경이므로 `--force-image-diff`가 필요하다(`DEPLOY.md`). 이 단계의 변경은 포트 변수 도입뿐이고 기본값이 이전과 같아 **동작은 바뀌지 않는다**. 스크립트는 `docker compose restart`를 쓰므로 새 포트·마운트 설정은 이 단계에서 적용되지 않는다(3단계의 `up -d`에서 적용).

```bash
scripts/git_pull_deploy.sh --dry-run                   # 가져올 커밋·재시작 대상 확인
scripts/git_pull_deploy.sh --force-image-diff          # 스크립트가 헬스체크하고 실패 시 롤백
curl -sf http://127.0.0.1:8572/v1/health | head -c 120 # 정상 확인
```

### 2단계. 인증서 배치

**`certs/`가 없는 채로 3단계를 하면** docker가 빈 디렉터리를 만들어 마운트하고 nginx가 기동하지 못한다. 반드시 먼저 배치한다.

```bash
mkdir -p certs
cp <fullchain.pem> certs/tls.crt           # 서버 인증서 → 중간 CA 순서
cp <privkey.pem>   certs/tls.key
chmod 644 certs/tls.crt && chmod 640 certs/tls.key

# 파일 자체 점검(서버 인증서와 키가 짝인지, 만료일, SAN)
diff <(openssl x509 -in certs/tls.crt -noout -pubkey) <(openssl pkey -in certs/tls.key -pubout) && echo "키 일치"
openssl x509 -in certs/tls.crt -noout -enddate -ext subjectAltName
```

시험용으로만: `scripts/make_tls_cert.sh <도메인> <IP>`(자체 서명, 기존 파일은 덮어쓰지 않음).

### 3단계. TLS 켜기

```bash
# .env 에 한 줄 추가(이미 COMPOSE_FILE이 있으면 뒤에 :docker-compose.tls.yml 을 덧붙인다)
echo 'COMPOSE_FILE=docker-compose.yml:docker-compose.tls.yml' >> .env
# 포트가 기본(443)이 아니면:  echo 'WEB_TLS_PORT=8443' >> .env

docker compose config >/dev/null && echo "설정 병합 OK"
docker compose up -d web                    # restart 가 아니라 up -d (포트·마운트 변경은 재생성 필요)
docker compose logs --tail 20 web           # [emerg] 가 없어야 한다
docker compose ps web                       # 443 이 publish 되어 있는지
```

`COMPOSE_FILE`은 `.env`에 두면 `git_pull_deploy.sh` 등 `docker compose`를 쓰는 모든 스크립트가 자동으로 TLS 오버레이를 읽는다. (같은 `.env`가 api 컨테이너에도 전달되지만 이 값은 api가 쓰지 않는다.)

web이 `[emerg] cannot load certificate`로 떠 있지 못하면 → 인증서 경로·권한·짝을 점검하고, 급하면 `.env`의 `COMPOSE_FILE` 줄을 지우고 `docker compose up -d web`으로 원복(§9).

### 4단계. 동작 확인

서버 안과 **사용자 PC에서 각각** 확인한다(PC 확인이 신뢰 설정까지 검증한다).

```bash
# 서버에서 (CA 파일 지정)
curl -sS --cacert <CA.pem> https://<도메인>/v1/health | head -c 120
curl -sS --cacert <CA.pem> -o /dev/null -w '%{http_code}\n' https://<도메인>/                 # 200
curl -sS --cacert <CA.pem> -o /dev/null -w '%{http_code}\n' -X POST https://<도메인>/mcp      # 4xx(MCP 프로토콜 오류)여도 502/504가 아니면 프록시는 정상
openssl s_client -connect <도메인>:443 -servername <도메인> </dev/null 2>/dev/null | openssl x509 -noout -subject -enddate

# 평문 경로가 아직 살아 있는지(5단계 전까지는 살아 있어야 한다)
curl -sf http://127.0.0.1:8572/v1/health >/dev/null && echo "배포 스크립트 헬스체크 경로 OK"
```

사용자 PC에서는 브라우저로 `https://<도메인>/`을 열어 경고 없이 열리는지, 그리고 Claude Code에서 MCP를 실제로 연결해 본다.

```bash
claude mcp add --transport http citec-kb-https https://<도메인>/mcp --header "Authorization: Bearer $CITEC_KB_TOKEN"
claude mcp list        # Connected 여야 한다. 실패하면 NODE_EXTRA_CA_CERTS 와 토큰을 점검
```

(AUTH_MODE가 꺼져 있으면 `--header`는 없어도 된다.) 확인이 끝나면 시험용 항목은 `claude mcp remove citec-kb-https`로 지운다.

여기까지 통과하지 못하면 **5단계로 가지 않는다.**

### 5단계. 평문 외부 경로 닫기

5단계를 해야 비로소 토큰이 평문으로 다니는 경로가 사라진다. 호출자 이전이 끝나기 전에 하면 기존 호출자가 끊긴다.

1. **부서 공지**: 새 주소(`https://<도메인>/`, MCP는 `https://<도메인>/mcp`), 시행 일시, 기존 `http://<서버>:8577/mcp`가 막힌다는 점, CA 신뢰 설정 방법(§8).
2. 8573/8577 직접 호출자를 새 주소로 옮겼는지 재확인(§6 5번).
3. 적용:

```bash
printf '%s\n' 'WEB_BIND_ADDR=127.0.0.1' 'API_BIND_ADDR=127.0.0.1' 'MCP_BIND_ADDR=127.0.0.1' >> .env
docker compose up -d web api mcp            # 포트 바인딩 변경은 재생성이 필요. api 재시작은 진행 중 응답을 끊는다
docker compose ps
ss -ltn | grep -E ':(8572|8573|8577)\b'     # 모두 127.0.0.1 로만 보여야 한다
curl -sf http://127.0.0.1:8572/v1/health >/dev/null && echo "호스트 내부 헬스체크 OK"
```

4. 다른 PC에서 `http://<서버>:8577/mcp`, `http://<서버>:8573/v1/health`가 **접속 거부**되는지, `https://<도메인>/…`은 정상인지 확인한다.

Postgres(8574)·Redis(8575)·Keycloak(8576)·Neo4j(8578/8579)는 이번 범위에서 바꾸지 않았다. 외부에 열려 있어야 하는 이유가 없으면 방화벽으로 막을 것을 권장한다(별도 결정).

### 6단계. 사후 점검 (24시간)

- 적용 직후·1시간 후·다음 날: `docker compose ps`, `docker compose logs --tail 100 web`에서 `[error]`(특히 `ssl`, `upstream`), `curl https://<도메인>/v1/health`.
- 사용자 문의(인증서 경고, MCP 연결 실패)를 모아 원인을 구분한다: 신뢰 설정 누락 / 이전 주소 사용 / 토큰.
- 인증서 **만료일을 달력에 등록**한다(만료되면 전 클라이언트가 실패한다). 갱신 방법은 §9.
- `AUTH_MODE` 개시 일정이 있다면 지금부터 진행 가능(`AUTH_MODE_OPERATIONS_GUIDE_20261216.md` §12.5).
- 정상이면 `index.html`의 `mcp-remote` 고정 예시(IP·`--allow-http`)를 새 주소로 정리하는 후속 작업을 잡는다(§8).

### 단계별 롤백 요약

| 시점 | 되돌리는 법 |
|---|---|
| 1단계 이후 | `git_pull_deploy.sh`가 헬스체크 실패 시 자동 롤백. 수동이면 이전 커밋으로 되돌려 재배포 |
| 2~4단계 | `.env`에서 `COMPOSE_FILE` 줄(필요 시 `WEB_TLS_PORT`)을 지우고 `docker compose up -d web`. 기존 평문 주소는 계속 동작 중이었으므로 사용자 영향 없음 |
| 5단계 | `.env`의 `*_BIND_ADDR` 세 줄을 지우고 `docker compose up -d web api mcp`. 기존 평문 주소가 다시 열린다 |
| 전부 | `.env.bak.<시각>`로 복원 후 `docker compose up -d`. 데이터·DB 변경이 없으므로 복구할 데이터는 없다 |

## 8. 클라이언트 안내

- 브라우저: `https://<도메인>/`. 사내 CA 인증서면 경고 없음.
- Claude Code: `claude mcp add --transport http citec-kb https://<도메인>/mcp --header "Authorization: Bearer $CITEC_KB_TOKEN"`. 사내 CA가 OS 신뢰 저장소에 없으면 `export NODE_EXTRA_CA_CERTS=<CA.pem 경로>`.
- 사내 프록시 환경의 `mcp-remote` 설정(index.html의 고정 예시)은 IP·`--allow-http`가 하드코딩돼 있어 이번에 바꾸지 않았다. HTTPS 전환 시 그 예시의 URL을 `https://<도메인>/mcp`로 바꾸고 `--allow-http`를 뺀다.

## 9. 롤백·운영 주의

- **롤백**: `.env`에서 `COMPOSE_FILE`·`*_BIND_ADDR` 줄을 지우고 `docker compose up -d web api mcp`. 데이터·DB 영향 없음. 코드는 되돌릴 필요 없다(기본값이 이전과 동일).
- **인증서 갱신**: `certs/`의 파일 교체 후 `docker compose restart web`(nginx가 시작 시 읽음). 만료일을 달력에 등록한다. 만료되면 모든 클라이언트가 접속 실패한다.
- **HSTS**: 켜면 브라우저가 HTTPS를 강제로 기억한다. 인증서·도메인이 안정된 뒤 `max-age=86400`부터 시작하고 점차 늘린다. 이 설정은 되돌리기 어렵다.
- **클라이언트 IP**: nginx가 `X-Forwarded-For`를 넘기므로 감사 로그 IP는 유지된다. 단 값은 참고용이다(`audit/api_access.py` 주석 참고).
- **업로드 크기**: 기존과 같은 nginx 기본값(`client_max_body_size 1m`)을 그대로 따른다. 큰 업로드를 `/v1`로 보낸다면 별도 점검이 필요하다(이번 범위에서 바꾸지 않음).
- **자체 서명 인증서**는 시험용이다. 전 부서원 PC에 신뢰 설정을 배포해야 해서 운영에는 사내 CA를 권장한다.
