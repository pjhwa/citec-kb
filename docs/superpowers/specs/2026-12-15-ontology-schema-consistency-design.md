# 온톨로지 스키마 공식화 + 일관성 검증 설계

- 날짜: 2026-12-15
- 상태: 설계 승인됨, 구현 계획 작성 전
- 상위 목표: 지식 일관성, 설명 가능성, RCA 추적 (이 문서는 그중 **일관성**의 첫 sub-project)

## 1. 배경

citec-kb의 Neo4j 그래프(`apps/api/app/graph/`)에는 암묵적 온톨로지가 이미 있다.

- 노드: `Document`, `FailureBucket`, `Component`, `BusinessEntity`, `UnresolvedPage`, `GraphMeta`(운영 메타)
- 관계: `PARENT_OF`(저장 방향: 부모→자식), `HAS_COMPONENT`, `MENTIONS_ENTITY`, `REFERENCES`, `HAS_EVIDENCE`, `SIMILAR_TO`
- 관계 속성: `tag`(`EXTRACTED`/`INFERRED`), `extractor_version`, `generation`
- `IssueFrame`은 Postgres 전용이며 그래프 노드가 아니다(2026-10-07 지식 그래프 설계).

이 구조는 `extract.py`와 `neo4j_client.py`의 문자열 상수로만 존재한다. 위계, 도메인/레인지 제약, 필수 관계 규칙이 없고, 위반을 검출하는 수단은 `scripts/verify/ghost_node_audit.py`(ghost 노드)뿐이다.

## 2. 결정 사항

| 항목 | 결정 |
|---|---|
| 첫 sub-project | 스키마 공식화 + 일관성 검증 |
| 위반 처리 | **리포트만**. sync는 막지 않음 |
| 접근법 | 선언형 YAML 스키마 + 읽기 전용 검증기 |
| 이후 sub-project | (2) 설명 가능성(근거 경로, `C-NO-UNRESOLVED-LEAK` 포함), (3) RCA 관계 모델 |

기각한 대안: Python 코드만으로 스키마 표현(비개발자 리뷰 어려움), OWL/SHACL(규모 대비 과함, 운영 부담).

## 3. 범위

### 포함
- `ontology/schema.yaml`: 클래스, 관계, 제약 선언
- 로더와 검증기(읽기 전용 Cypher), `ontology_audit.py` CLI, JSON/마크다운 리포트
- 코드-스키마 일치 테스트: `extract.py`가 쓰는 라벨과 관계가 모두 스키마에 있는지 확인
- 기존 ghost 감사를 `GHOST_NODE` 규칙으로 흡수 (기존 CLI는 호환 유지)

### 제외
- sync 차단, enforce 모드 (규칙별 `severity` 필드만 둔다)
- RCA 관계(`CAUSES`, `MITIGATED_BY`), SKOS 위계
- OWL/SHACL, 추론기
- `C-NO-UNRESOLVED-LEAK` (설명 가능성 sub-project로 이관)

## 4. 구조

```
ontology/schema.yaml
apps/api/app/ontology/
  loader.py        # YAML -> 검증된 모델
  validator.py     # 규칙 -> 읽기 전용 Cypher
scripts/verify/ontology_audit.py   # CLI, JSON/마크다운 리포트
```

## 5. 스키마 v1 (코드 조사로 확정)

```yaml
# 지식 그래프(Neo4j) 온톨로지 — 단일 출처.
# 코드(app/graph/*.py)와의 일치는 apps/api/tests/test_ontology_code_consistency.py가 강제한다.
# 변경 방법: docs/ONTOLOGY_AUDIT.md
version: 1

classes:
  Document:       { key: id }
  FailureBucket:  { key: id }
  Component:      { key: canonical_name }
  BusinessEntity: { key: id }
  UnresolvedPage: { key: external_id, kind: placeholder }  # 코퍼스에 없는 부모 페이지 자리표시
  GraphMeta:      { key: key, kind: meta }                 # generation 마커 등 운영 메타

relations:
  # 저장 방향이 뒤집혀 있다: (부모)-[:PARENT_OF]->(자식 Document)
  PARENT_OF:       { from: [Document, UnresolvedPage], to: [Document] }
  HAS_COMPONENT:   { from: [Document], to: [Component] }
  MENTIONS_ENTITY: { from: [Document], to: [BusinessEntity] }
  REFERENCES:      { from: [Document, FailureBucket], to: [Document] }
  HAS_EVIDENCE:    { from: [FailureBucket], to: [Document] }
  SIMILAR_TO:      { from: [FailureBucket], to: [FailureBucket] }

constraints:
  # info: 자리표시 Document는 정상적인 일시 상태다(Neo4jClient._merge_edges가 엣지 대상으로
  # MERGE (t:Document {id})를 만들고, 실제 문서가 sync되면 채워진다). 고립된 유령은
  # GHOST_NODE가 이미 따로 잡으므로 여기서는 이중 집계를 피해 info로 둔다.
  - { id: C-DOC-SOURCE-TYPE, kind: required_property, class: Document,
      property: source_type, severity: info }
  - { id: C-FB-NAME, kind: required_property, class: FailureBucket,
      property: bucket_name, severity: warn }
  # 모든 관계는 tag(EXTRACTED|INFERRED)를 가져야 한다.
  - { id: C-REL-TAG, kind: rel_property_in, property: tag,
      values: [EXTRACTED, INFERRED], severity: warn }
```

원칙: 규칙마다 `severity`(info/warn/error)를 둔다. 스키마에 `version`을 둔다. RCA 관계는 이 스키마에 항목만 추가하면 되는 구조로 둔다.

## 6. 검증 규칙

1. 미정의 라벨/관계 (`UNDECLARED_LABEL`, `UNDECLARED_REL`)
2. 도메인/레인지 위반 (`DOMAIN_RANGE:<REL>`)
3. 고유 키 누락/중복
4. 필수 관계/속성 누락 (constraints) (v1 스키마는 `required_relation`을 쓰지 않는다. 코드로 뒷받침되는 불변식이 아직 없다)
5. ghost/Unresolved 노드 (`GHOST_NODE`, 기존 감사 로직 재사용)

## 7. 리포트

JSON이 기준이고 마크다운 요약을 함께 생성한다.

```json
{
  "schema_version": 1,
  "graph_generation": 42,
  "checked_at": "...",
  "summary": {"error": 0, "warn": 17, "info": 3},
  "rules": [
    {"id": "DOMAIN_RANGE:HAS_COMPONENT", "severity": "warn", "count": 5,
     "samples": [{"src": "...", "dst": "..."}]}
  ]
}
```

- 규칙당 샘플 상한(기본 20건)
- `graph_generation`은 `GraphMeta`의 값. 같은 세대끼리만 추이 비교

## 8. 테스트 전략

| 층 | 방식 |
|---|---|
| 스키마 로더 | 순수 단위 테스트 (잘못된 YAML, 알 수 없는 참조) |
| Cypher 생성 | 규칙별 문자열 스냅샷 |
| 검증기 | `test_ghost_node_audit_db.py` 방식으로 실제 Neo4j에 위반 노드를 만들어 탐지 확인 |
| 코드-스키마 일치 | `extract.py`의 라벨/관계가 스키마에 모두 있는지 검사. 어긋나면 CI 실패 |
| 읽기 전용 | 검증기 Cypher에 `MERGE`/`CREATE`/`SET`/`DELETE` 금지 |

## 9. 진행 순서 (단계별 독립 머지 가능)

1. 실제 Neo4j 라벨/관계 분포를 읽기 전용으로 조회, `확인필요` 확정, 스키마 v1 작성
2. 로더 + 코드-스키마 일치 테스트
3. 검증기 규칙을 하나씩 추가 (미정의, 도메인/레인지, 고유 키, 필수 관계, 필수 속성, ghost), 규칙마다 DB 테스트
4. CLI와 리포트, 운영 그래프 첫 기준선 생성
5. 기준선 검토: 위반을 "스키마 오류 / 데이터 오류"로 분류, 이후 enforce 대상과 RCA 모델링의 입력으로 사용

## 10. 위험과 대응

| 위험 | 대응 |
|---|---|
| 스키마와 코드 불일치 | 일치 테스트를 CI에 둠 |
| 초기 위반이 매우 많음 | 예상된 결과. 4~5단계에서 스키마/데이터 중 어느 쪽 오류인지 분류. 건수 자체는 실패 기준이 아님 |
| 운영 Neo4j 부하 | 읽기 전용, 샘플 상한, 필요 시 규칙별 `LIMIT`/타임아웃 |
| 쓰기 쿼리 혼입 | 쓰기 구문 금지 테스트 |
| 범위 확장 | 3절 "제외" 목록을 기준으로 거절 |

## 11. 성공 기준

- 스키마 v1이 현재 그래프의 모든 라벨과 관계를 설명한다. 미정의 라벨/관계는 0건이거나, 남은 것은 의도된 예외로 문서화되어 있다.
- 감사 CLI 한 번으로 규칙별 위반 건수와 샘플이 나온다.
- 코드에 새 관계를 추가하고 스키마에 넣지 않으면 테스트가 실패한다.
- 운영 그래프에 쓰기가 발생하지 않는다.
