# 온톨로지 일관성 감사

지식 그래프(Neo4j)의 클래스·관계·제약은 `ontology/schema.yaml`이 단일 출처다.
`scripts/verify/ontology_audit.py`가 이 선언과 실제 그래프를 비교해 위반을 리포트한다.
**읽기 전용이며 sync를 막지 않는다.**

설계: `docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md`
구현 계획: `docs/superpowers/plans/2026-12-15-ontology-schema-consistency.md`

## 실행

```bash
GRAPH_NEO4J_TEST_URI=bolt://... GRAPH_NEO4J_TEST_PASSWORD=... \
  python scripts/verify/ontology_audit.py
# → artifacts/ontology_audit_<ts>.json 과 같은 이름의 .md
```

`neo4j` 드라이버가 필요하다(`requirements.txt`, CI용 `requirements-ci.txt`에는 없다).
`NEO4J_URI` / `NEO4J_USERNAME` / `NEO4J_PASSWORD`도 인식하며, 둘 다 있으면
`GRAPH_NEO4J_TEST_*`가 우선한다(운영/dev URI가 스크래치 설정을 덮어쓰지 않게 하려는 것).

| 옵션 | 설명 |
|---|---|
| `--schema <path>` | 기본 `<저장소>/ontology/schema.yaml`. 저장소 구조 밖에서 스크립트만 복사해 실행할 때는 **필수** |
| `--out <path>` | JSON 리포트 경로. **기본값은 현재 디렉터리 기준** `artifacts/ontology_audit_<ts>.json` (`apps/api`에서 실행하면 `apps/api/artifacts/...`). `.md` 확장자는 거부한다 — 같은 이름의 마크다운 리포트가 함께 생성되기 때문이다 |
| `--sample-limit N` | 규칙당 샘플 상한 (기본 20) |
| `--timeout S` | 쿼리당 서버측 타임아웃(초, 기본 60) |

**종료 코드:** 위반이 있어도 0이다. 1은 스키마 오류, 연결 설정/연결 실패, 모든 규칙 실행 실패일 때만이다
(마지막 경우에도 리포트는 남긴다). 규칙 일부만 실패하면(예: 타임아웃) 0이고, 실패한 규칙은 리포트의 `error` 필드와 `errored_rules`에 기록된다.

리포트(`artifacts/ontology_audit_*`)는 `.gitignore`에 들어 있다. 샘플에 문서 id 등이 들어갈 수 있으니 공유 전에 확인한다.

## 운영 서버(컨테이너)에서 실행

운영 컨테이너에는 `scripts/`와 `ontology/`가 마운트되어 있지 않다(`apps/api/app`만 마운트).
`app.ontology` 패키지는 마운트된 `apps/api/app` 안에 있으므로 코드 배포(`git pull`) 후 컨테이너에서
바로 import된다. 스크립트와 스키마 두 파일만 복사해서 실행한다. api 이미지에는 PyYAML과
neo4j 드라이버가 이미 들어 있어 이미지 재빌드는 필요 없다.

```bash
cd ~/citec-kb
C=$(docker compose ps -q api)
docker cp scripts/verify/ontology_audit.py $C:/tmp/ontology_audit.py
docker cp ontology/schema.yaml             $C:/tmp/ontology_schema.yaml

docker compose exec -T -e PYTHONPATH=/app api \
  python /tmp/ontology_audit.py --schema /tmp/ontology_schema.yaml \
  --out /tmp/ontology_audit.json --sample-limit 10 --timeout 120

mkdir -p ~/ontology_baseline_$(date +%Y%m%d)
docker cp $C:/tmp/ontology_audit.json ~/ontology_baseline_$(date +%Y%m%d)/
docker cp $C:/tmp/ontology_audit.md   ~/ontology_baseline_$(date +%Y%m%d)/
docker compose exec -T api rm -f /tmp/ontology_audit.py /tmp/ontology_schema.yaml /tmp/ontology_audit.json /tmp/ontology_audit.md
```

- `PYTHONPATH=/app`이 필요하다. 없으면 `app.ontology`를 못 찾는다는 오류와 함께 이 안내가 출력된다.
- `--schema`가 필요하다. 저장소 구조 밖이라 기본 경로를 찾지 못하면 오류로 종료한다.
  (`<root>/scripts/verify/`와 `<root>/ontology/schema.yaml`을 같은 구조로 복사하면 `--schema`는 생략 가능.)
- 컨테이너에는 `NEO4J_URI`/`NEO4J_PASSWORD`가 이미 있고 사용자명은 기본값 `neo4j`다. 다르면 `-e NEO4J_USERNAME=...`.
- 리포트는 컨테이너 밖(홈 디렉터리)에 둔다. 샘플에 문서 id가 들어가므로 공유 전에 확인한다.
- 개발 서버에서 이 절차로 실행해 호스트에서 직접 돌린 결과와 규칙별 건수가 같음을 확인했다.

## 규칙

| id | 의미 | severity |
|---|---|---|
| `UNDECLARED_LABEL` / `UNDECLARED_REL` | 스키마에 없는 노드 라벨 / 관계 타입 | error |
| `DOMAIN_RANGE:<REL>` | 관계의 시작/끝 라벨이 선언과 다름 | warn |
| `MISSING_KEY:<Class>` | 클래스의 키 속성이 없는 노드 | warn |
| `DUPLICATE_KEY:<Class>` | 키 값이 중복. 건수는 **중복된 키 값의 개수**이지 잉여 노드 수가 아니다 | error |
| `C-*` | `schema.yaml`의 `constraints` | 선언된 severity |
| `BROADER_CYCLE` | `(Component)-[:BROADER*1..20]->(자기 자신)`인 컴포넌트(사이클 위의 컴포넌트 수, 자기 참조 포함). 깊이 상한은 `validator.BROADER_CYCLE_MAX_DEPTH`(20)이며 **21단 이상의 사이클은 이 규칙으로 못 잡는다**(투영기는 깊이와 무관하게 사이클을 건너뛴다). 샘플은 컴포넌트 이름. 스키마에 `BROADER`와 `Component`가 선언돼 있을 때만 생긴다 | error |
| `GHOST_NODE` | `source_type` NULL, 단일 `Document` 라벨, 관계 0개 (`ghost_node_audit.py`와 같은 조건 — DB 테스트가 두 정의가 갈라지지 않는지 확인) | warn |

한 노드가 여러 규칙에 걸릴 수 있다. 예를 들어 유령 노드는 `GHOST_NODE`이면서 `C-DOC-SOURCE-TYPE`에도 잡힌다.
`C-DOC-SOURCE-TYPE`은 `info`다: 자리표시 Document(엣지 대상으로 먼저 만들어지고 실제 문서가 sync되면 채워진다)는 정상적인 일시 상태이고, 고립된 유령은 `GHOST_NODE`가 따로 잡는다.
리포트 `summary`의 합계는 규칙별 건수의 단순 합이라 노드 수와 같지 않다.

## 스키마 v2

`ontology/schema.yaml`은 `version: 2`다(리포트 제목 `schema v2`). 추가된 것: 클래스 `Domain`(키 `key`), 관계
`IN_DOMAIN`(Component→Domain)·`BROADER`(Component→Component), `C-REL-TAG` 허용 값에 `CONFIRMED`.
전문가가 확정한 사실을 그래프에 투영하는 `app/ontology_review/projector.py`가 만든다
(`docs/ONTOLOGY_REVIEW.md` "그래프 투영"). 로더는 버전을 정수로만 요구하고 호환성 판정에 쓰지 않으므로,
버전 증가는 리포트 추이를 같은 스키마끼리만 비교하게 하는 표지다. 투영 전의 그래프에는 새 관계가 없어
`DOMAIN_RANGE:IN_DOMAIN`/`DOMAIN_RANGE:BROADER`/`BROADER_CYCLE`은 0건이다.
`UNDECLARED_*`와 `C-REL-TAG`는 투영된 엣지에 대해 0을 유지해야 한다(DB 테스트가 확인한다).
컨테이너에서 스크립트만 복사해 쓸 때는 스키마 파일도 새 것으로 다시 복사한다.

## 스키마를 바꾸는 법

코드에 새 관계/라벨을 추가했다면 `ontology/schema.yaml`에도 넣는다. 안 넣으면
`apps/api/tests/test_ontology_code_consistency.py`가 CI에서 실패한다. 이 테스트는
`app/graph/*.py`의 `Edge(...)` 호출을 `ast`로 읽어 (출발 라벨, 관계, 도착 라벨)이 선언과 맞는지,
Neo4j 고유 키 제약(`_CONSTRAINTS`)이 스키마의 키와 같은지 확인한다. 투영기(`projector.py`)의 Cypher 문자열에서
쓰인 라벨·관계 이름도 스키마에 선언돼 있어야 한다(아무것도 못 찾으면 테스트가 실패한다).

- 출발 라벨은 방출 파일로 정한다: `extract.py` → `Document`, `failure_bucket.py` → `FailureBucket`.
  새 파일에서 `Edge(...)`를 방출하면 테스트가 실패하므로 `_EMITTER_SOURCE_LABEL`에 등록한다.
- `PARENT_OF`는 **부모→자식**으로 저장된다(코드의 `_FLIPPED_REL_TYPES`). `from`이 부모 쪽이다.
- 클래스/관계/속성 이름은 `[A-Za-z_][A-Za-z0-9_]*`만 허용하고, Cypher 쓰기 키워드
  (`MERGE`, `CREATE`, `SET`, `DELETE`, `DETACH`, `REMOVE`, `DROP`, `CALL`, `LOAD`, `FOREACH`)는 거부한다.
  이 이름들은 Cypher에 직접 들어가므로 로더가 엄격히 검증한다.
- 제약 종류: `required_property`, `required_relation`(`direction: out|in`), `rel_property_in`.
- YAML의 중복 키는 거부된다(같은 클래스를 두 번 선언하면 오류).

## 테스트

```bash
cd apps/api
../../.venv/bin/python -m pytest tests -k ontology -q     # 단위 테스트 + DB 테스트 파일(환경변수가 없으면 DB 테스트는 전부 skip)
```

실제 Neo4j 대상 테스트(`test_ontology_audit_db.py`)는 환경변수가 없으면 전부 skip된다.
**스크래치 Neo4j에서만** 실행한다. 테스트가 태그(`_ontology_test`)를 단 노드를 만들고 지우며,
기존 데이터는 건드리지 않는다(실행 전후 노드/관계 수가 같아야 한다).

```bash
GRAPH_NEO4J_TEST_URI=bolt://localhost:17687 GRAPH_NEO4J_TEST_PASSWORD=... \
  ../../.venv/bin/python -m pytest tests/test_ontology_audit_db.py -v
```

고유 제약이 걸린 DB에서는 `Component` 중복을 만들 수 없어 `test_duplicate_key_is_detected`가 skip되고,
같은 규칙은 제약 없는 임시 라벨로 만든 별도 테스트가 검증한다.

## 이 감사가 하지 않는 것

- 위반 데이터를 고치거나 삭제하지 않는다(유령 노드 삭제는 `ghost_node_audit.py --execute`).
- sync를 막지 않는다. 규칙별 `severity`는 나중에 enforce로 전환할 때를 위한 자리다.
- RCA 관계(`CAUSES` 등), SKOS 위계, 설명 가능성(근거 경로) 규칙은 범위 밖이다(별도 sub-project).
