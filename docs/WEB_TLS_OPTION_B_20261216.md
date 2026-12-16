# citec-kb HTTPS 제공 — B안(웹 컨테이너 nginx에서 TLS 종단) 설계·분석·구현

작성: 2026-12-16 · 상태: **구현 완료(옵트인), 운영 서버 미적용** · 기본 동작은 바뀌지 않는다.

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

## 6. 적용 전 준비 (운영자)

1. **도메인/주소**와 **인증서 종류**를 정한다. 사내 CA 발급 권장. IP로 접속하는 사용자가 있으면 인증서 SAN에 그 IP도 넣는다(없으면 브라우저 경고).
2. 인증서 파일 준비: 서버 인증서+중간 CA를 이어 붙인 `tls.crt`, 키 `tls.key`.
3. **호스트 포트 확인**: `ss -ltn | grep -E ':(80|443)\b'`. 443이 점유돼 있으면 `.env`에 `WEB_TLS_PORT=8443` 같이 바꾸고(사용자 URL에 포트가 붙는다), 호스트 80이 점유 중이면 리다이렉트는 쓰지 않는다. 현재 개발 서버는 호스트 80을 다른 프로세스가 쓰고 있다.
4. **8573/8577을 직접 쓰는 호출자 조사**: API(8573)나 MCP(8577)에 직접 붙는 스크립트·시스템이 있으면 닫기 전에 `https://<도메인>/v1`·`/mcp`로 옮긴다. 모르겠으면 §7의 5단계(평문 포트 닫기)를 **마지막에, 별도로** 한다.
5. 이 변경은 `docker-compose.yml`을 건드리므로 `git_pull_deploy.sh`에 `--force-image-diff`가 필요하다(`DEPLOY.md`).

## 7. 적용 절차 (운영)

```bash
# 1) 코드 반영(포트 변수 도입 포함). 아직 TLS는 꺼져 있다 — 동작 변화 없음.
scripts/git_pull_deploy.sh --dry-run
scripts/git_pull_deploy.sh --force-image-diff

# 2) 인증서 배치 (키는 600/640)
mkdir -p certs && cp <fullchain.pem> certs/tls.crt && cp <key.pem> certs/tls.key
chmod 644 certs/tls.crt && chmod 640 certs/tls.key
#   시험용: scripts/make_tls_cert.sh kb.example.internal 10.0.0.5

# 3) 설정 문법 확인(컨테이너 안 nginx -t 대신 오버레이 병합 + 테스트 기동)
echo 'COMPOSE_FILE=docker-compose.yml:docker-compose.tls.yml' >> .env   # 이미 있으면 수정
docker compose config >/dev/null && echo OK
docker compose up -d web          # restart가 아니라 up -d (포트·마운트 변경은 재생성 필요)
docker compose logs --tail 20 web # [emerg] 가 없어야 한다

# 4) 확인
curl -sS --cacert <CA.pem> https://<도메인>/v1/health
curl -sS --cacert <CA.pem> -o /dev/null -w '%{http_code}\n' -X POST https://<도메인>/mcp
curl -sf http://127.0.0.1:8572/v1/health          # 배포 스크립트 헬스체크 경로 유지 확인
```

5단계(평문 외부 경로 닫기, 호출자 조사 후):

```bash
cat >> .env <<'EOF'
WEB_BIND_ADDR=127.0.0.1
API_BIND_ADDR=127.0.0.1
MCP_BIND_ADDR=127.0.0.1
EOF
docker compose up -d web api mcp     # 포트 바인딩 변경은 재생성이 필요. api 재시작이 진행 중 응답을 끊을 수 있으니 한가한 시간에
ss -ltn | grep -E ':(8572|8573|8577)\b'   # 127.0.0.1 로만 보여야 한다
```

AUTH_MODE를 켤 계획이면 **HTTPS 적용·확인 후 AUTH_MODE 개시** 순서를 권장한다(`AUTH_MODE_OPERATIONS_GUIDE_20261216.md` §7).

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
