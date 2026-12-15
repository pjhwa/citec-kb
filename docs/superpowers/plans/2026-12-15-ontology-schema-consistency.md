# 온톨로지 스키마 공식화 + 일관성 검증 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Neo4j 지식 그래프의 클래스·관계·제약을 `ontology/schema.yaml` 한 곳에 선언하고, 읽기 전용 감사 CLI로 위반을 리포트한다(sync는 막지 않음).

**Architecture:** YAML 스키마를 로더가 검증된 dataclass로 바꾸고, `validator.py`가 스키마에서 읽기 전용 Cypher 규칙(count + sample 쿼리)을 생성한다. 러너가 규칙을 `READ` 세션으로 실행해 결과를 모으고, `report.py`가 JSON/마크다운으로 만든다. 코드-스키마 일치는 `app/graph/*.py`를 `ast`로 읽는 테스트가 CI에서 강제한다.

**Tech Stack:** Python, PyYAML, neo4j 5.26 driver(지연 import), pytest. 테스트 실행은 `cd apps/api && ../../.venv/bin/python -m pytest ...` (시스템 python에는 sqlalchemy가 없다).

**Spec:** `docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md`

---

## 코드 조사로 확인된 스펙 보정 사항

스펙의 `확인필요` 항목을 코드로 확인한 결과다. Task 1에서 스펙 문서에도 반영한다.

| 스펙 초안 | 코드 사실 | 근거 |
|---|---|---|
| `IssueFrame`, `HAS_FRAME`이 그래프 노드/관계 | **그래프에 없다.** IssueFrame은 Postgres 전용이고 노드로 승격하지 않기로 결정됨 | `docs/superpowers/specs/2026-10-07-knowledge-graph-design.md:197,336`, `app/graph/extract.py`에 `HAS_FRAME` 없음 |
| 관계 속성 이름 `provenance` | 실제 이름은 **`tag`** (`EXTRACTED`/`INFERRED`). 그 외 `extractor_version`, `generation` | `neo4j_client.py` `_merge_edges` |
| `PARENT_OF: Document → Document\|UnresolvedPage` | 저장 방향이 뒤집혀 있다. 실제로는 **(부모)-[:PARENT_OF]->(자식 Document)**, 부모는 `Document` 또는 `UnresolvedPage` | `neo4j_client.py` `_FLIPPED_REL_TYPES`, `_merge_edges` |
| `HAS_COMPONENT`의 시작이 `Document`/`FailureBucket` | **`Document`만.** FailureBucket은 `HAS_COMPONENT`를 갖지 않는다 | `_BUCKET_OWNED_OUTGOING = ["HAS_EVIDENCE","SIMILAR_TO","REFERENCES"]` |
| 제약 `C-FB-COMPONENT` | 위 이유로 **삭제**. 코드로 뒷받침되는 `required_property` 제약으로 대체 | 위와 동일 |
| 관계 목록 5개 | `HAS_EVIDENCE`(FailureBucket→Document), `SIMILAR_TO`(FailureBucket→FailureBucket)가 빠져 있었다. `GraphMeta` 노드(메타)도 있다 | `app/graph/failure_bucket.py`, `neo4j_client.py` |
| 고유 키 | `UnresolvedPage`의 키는 `external_id` | `neo4j_client.py` `_CONSTRAINTS` |

`required_relation` 제약 종류는 구현하지만(스펙 6-4), 코드로 뒷받침되는 불변식이 아직 없어서 v1 스키마에서는 쓰지 않는다.

## 파일 구조

| 파일 | 책임 |
|---|---|
| `ontology/schema.yaml` (Create) | 클래스, 관계, 제약 선언 — 단일 출처 |
| `apps/api/app/ontology/__init__.py` (Create) | 패키지 마커 |
| `apps/api/app/ontology/loader.py` (Create) | YAML → 검증된 `Schema` dataclass. 식별자 검증(Cypher 삽입 방지) |
| `apps/api/app/ontology/validator.py` (Create) | `Schema` → 읽기 전용 Cypher `Rule` 목록, 러너 `run_rules` |
| `apps/api/app/ontology/report.py` (Create) | 결과 → 리포트 dict, 마크다운 |
| `scripts/verify/ontology_audit.py` (Create) | CLI. 스키마 로드, 감사 실행, 파일 출력 |
| `apps/api/tests/test_ontology_loader.py` (Create) | 로더 단위 테스트 |
| `apps/api/tests/test_ontology_code_consistency.py` (Create) | 코드-스키마 일치 테스트 |
| `apps/api/tests/test_ontology_validator.py` (Create) | 규칙 생성, 읽기 전용, 러너 테스트(가짜 driver) |
| `apps/api/tests/test_ontology_report.py` (Create) | 리포트 테스트 |
| `apps/api/tests/test_ontology_audit_cli.py` (Create) | CLI 테스트(가짜 driver) |
| `apps/api/tests/test_ontology_audit_db.py` (Create) | 실제 Neo4j DB 테스트(환경변수 없으면 skip) |
| `docs/ONTOLOGY_AUDIT.md` (Create) | 사용법, 스키마 변경 방법 |
| `apps/api/requirements.txt`, `apps/api/requirements-ci.txt` (Modify) | `PyYAML` 추가 |
| `docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md` (Modify) | 위 보정 사항 반영 |

기존 `scripts/verify/ghost_node_audit.py`는 **수정하지 않는다**(호환 유지). 유령 판정 쿼리는 `validator.py`에 같은 조건으로 다시 두고 DB 테스트로 동작을 검증한다.

---

### Task 0: 사전 점검과 (선택) 실제 그래프 분포 조회

**Files:** 없음 (조회만)

- [ ] **Step 1: 브랜치와 작업 트리 확인**

Run: `cd /home/citec/dev/citec-kb && git branch --show-current && git status --short`
Expected: `feat/ontology-schema-consistency`, 상태에는 `?? artifacts/citec-kb-improvement-review-20260930/`만 나온다.

- [ ] **Step 2: 테스트 러너 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_graph_identity.py -q`
Expected: `7 passed`

- [ ] **Step 3: (Neo4j에 접근 가능할 때만) 읽기 전용으로 실제 분포 조회**

접근할 수 없으면 이 스텝은 건너뛴다. 스키마 v1은 코드에서 도출했고, Task 7에서 감사 CLI 기준선으로 같은 확인을 한다.

Run:
```bash
cd /home/citec/dev/citec-kb/apps/api && GRAPH_NEO4J_TEST_URI=<uri> GRAPH_NEO4J_TEST_PASSWORD=<pw> ../../.venv/bin/python - <<'PY'
import os
from neo4j import GraphDatabase
d = GraphDatabase.driver(os.environ["GRAPH_NEO4J_TEST_URI"], auth=("neo4j", os.environ["GRAPH_NEO4J_TEST_PASSWORD"]))
with d.session(default_access_mode="READ") as s:
    print("LABELS")
    for r in s.run("MATCH (n) UNWIND labels(n) AS l RETURN l, count(*) AS c ORDER BY c DESC"):
        print(" ", r["l"], r["c"])
    print("REL TRIPLES")
    for r in s.run("MATCH (a)-[r]->(b) RETURN type(r) AS t, labels(a) AS f, labels(b) AS o, count(*) AS c ORDER BY t, c DESC"):
        print(" ", r["t"], r["f"], "->", r["o"], r["c"])
d.close()
PY
```
Expected: 라벨은 `Document, FailureBucket, Component, BusinessEntity, UnresolvedPage, GraphMeta` 근처이고, 관계 트리플은 위 "보정 사항" 표와 일치한다. 표에 없는 라벨/관계/트리플이 나오면 Task 1의 `schema.yaml`에 반영하고 이유를 커밋 메시지에 적는다.

---

### Task 1: 스키마 파일, 로더, 스펙 보정

**Files:**
- Create: `apps/api/app/ontology/__init__.py`
- Create: `apps/api/app/ontology/loader.py`
- Create: `ontology/schema.yaml`
- Create: `apps/api/tests/test_ontology_loader.py`
- Modify: `apps/api/requirements.txt`, `apps/api/requirements-ci.txt`
- Modify: `docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md`

- [ ] **Step 1: 실패하는 테스트 작성**

`apps/api/tests/test_ontology_loader.py`:
```python
"""app.ontology.loader — YAML 스키마 파싱/검증 단위 테스트(DB 없음)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ontology.loader import SchemaError, load_schema, parse_schema

_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml"


def _base() -> dict:
    return {
        "version": 1,
        "classes": {
            "Document": {"key": "id"},
            "Component": {"key": "canonical_name"},
        },
        "relations": {
            "HAS_COMPONENT": {"from": ["Document"], "to": ["Component"]},
        },
        "constraints": [],
    }


def test_v1_schema_file_loads_and_matches_expected_shape():
    schema = load_schema(_SCHEMA_PATH)
    assert schema.version == 1
    assert set(schema.classes) == {
        "Document", "FailureBucket", "Component", "BusinessEntity",
        "UnresolvedPage", "GraphMeta",
    }
    assert schema.classes["UnresolvedPage"].key == "external_id"
    assert schema.classes["UnresolvedPage"].kind == "placeholder"
    assert schema.classes["GraphMeta"].kind == "meta"
    assert set(schema.relations) == {
        "PARENT_OF", "HAS_COMPONENT", "MENTIONS_ENTITY", "REFERENCES",
        "HAS_EVIDENCE", "SIMILAR_TO",
    }
    # PARENT_OF는 (부모)-[:PARENT_OF]->(자식 Document)로 저장된다.
    assert set(schema.relations["PARENT_OF"].from_labels) == {"Document", "UnresolvedPage"}
    assert schema.relations["PARENT_OF"].to_labels == ("Document",)
    assert {c.id for c in schema.constraints} == {
        "C-DOC-SOURCE-TYPE", "C-FB-NAME", "C-REL-TAG",
    }


def test_declared_lists_are_sorted():
    schema = parse_schema(_base())
    assert schema.declared_labels() == ["Component", "Document"]
    assert schema.declared_relations() == ["HAS_COMPONENT"]


def test_constraint_defaults_and_fields():
    data = _base()
    data["constraints"] = [
        {"id": "C-1", "kind": "required_property", "class": "Document", "property": "title"},
        {"id": "C-2", "kind": "required_relation", "class": "Document",
         "relation": "HAS_COMPONENT", "direction": "in", "severity": "info"},
        {"id": "C-3", "kind": "rel_property_in", "property": "tag", "values": ["A", "B"],
         "severity": "error"},
    ]
    c1, c2, c3 = parse_schema(data).constraints
    assert (c1.severity, c1.class_name, c1.property) == ("warn", "Document", "title")
    assert (c2.relation, c2.direction, c2.severity) == ("HAS_COMPONENT", "in", "info")
    assert (c3.values, c3.severity) == (("A", "B"), "error")


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda d: d.update(version="1"), "version"),
        (lambda d: d["classes"].update({"Bad Name": {"key": "id"}}), "identifier"),
        (lambda d: d["classes"].update({"X) DETACH DELETE n //": {"key": "id"}}), "identifier"),
        (lambda d: d["classes"]["Document"].update(key="id; DROP"), "identifier"),
        (lambda d: d["classes"]["Document"].update(kind="weird"), "kind"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=["Nope"]), "unknown class"),
        (lambda d: d["relations"]["HAS_COMPONENT"].update(to=[]), "non-empty"),
        (lambda d: d.update(classes={}), "no classes"),
    ],
)
def test_invalid_schema_is_rejected(mutate, message):
    data = _base()
    mutate(data)
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


@pytest.mark.parametrize(
    "constraints, message",
    [
        ([{"id": "C", "kind": "nope"}], "kind"),
        ([{"id": "C", "kind": "required_property", "class": "Document",
           "property": "p", "severity": "fatal"}], "severity"),
        ([{"id": "C", "kind": "required_property", "class": "Missing", "property": "p"}], "class"),
        ([{"id": "C", "kind": "required_relation", "class": "Document",
           "relation": "NOPE"}], "relation"),
        ([{"id": "C", "kind": "required_relation", "class": "Document",
           "relation": "HAS_COMPONENT", "direction": "sideways"}], "direction"),
        ([{"id": "C", "kind": "rel_property_in", "property": "tag", "values": []}], "values"),
        ([{"id": "C", "kind": "required_property", "class": "Document", "property": "p"},
          {"id": "C", "kind": "required_property", "class": "Document", "property": "q"}],
         "duplicate"),
        ([{"kind": "required_property", "class": "Document", "property": "p"}], "id"),
    ],
)
def test_invalid_constraints_are_rejected(constraints, message):
    data = _base()
    data["constraints"] = constraints
    with pytest.raises(SchemaError, match=message):
        parse_schema(data)


def test_load_schema_wraps_yaml_errors(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: [unclosed", encoding="utf-8")
    with pytest.raises(SchemaError, match="YAML"):
        load_schema(bad)
```

- [ ] **Step 2: 실패 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_loader.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.ontology'`

- [ ] **Step 3: 로더 구현**

`apps/api/app/ontology/__init__.py`:
```python
"""지식 그래프 온톨로지 — 스키마 선언(ontology/schema.yaml)과 읽기 전용 일관성 검증."""
```

`apps/api/app/ontology/loader.py`:
```python
"""ontology/schema.yaml 로더.

클래스·관계 이름과 속성 이름은 검증기가 Cypher 문자열에 직접 끼워 넣는다
(라벨/관계 타입은 파라미터로 바인딩할 수 없다). 그래서 여기서 식별자 형태를
엄격히 검사해 Cypher 삽입을 막는다 — 이 검사가 이 모듈의 핵심 안전장치다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
SEVERITIES = ("info", "warn", "error")
CLASS_KINDS = ("entity", "placeholder", "meta")
CONSTRAINT_KINDS = ("required_property", "required_relation", "rel_property_in")
DIRECTIONS = ("out", "in")


class SchemaError(ValueError):
    """스키마 파일이 잘못되었을 때."""


@dataclass(frozen=True)
class ClassDef:
    name: str
    key: str
    kind: str = "entity"


@dataclass(frozen=True)
class RelationDef:
    name: str
    from_labels: tuple[str, ...]
    to_labels: tuple[str, ...]


@dataclass(frozen=True)
class Constraint:
    id: str
    kind: str
    severity: str
    class_name: str | None = None
    property: str | None = None
    relation: str | None = None
    direction: str = "out"
    values: tuple[str, ...] = ()


@dataclass(frozen=True)
class Schema:
    version: int
    classes: dict[str, ClassDef]
    relations: dict[str, RelationDef]
    constraints: tuple[Constraint, ...]

    def declared_labels(self) -> list[str]:
        return sorted(self.classes)

    def declared_relations(self) -> list[str]:
        return sorted(self.relations)


def _ident(value: Any, what: str) -> str:
    if not isinstance(value, str) or not IDENT_RE.match(value):
        raise SchemaError(f"{what}: invalid identifier {value!r}")
    return value


def _severity(raw: dict) -> str:
    severity = raw.get("severity", "warn")
    if severity not in SEVERITIES:
        raise SchemaError(f"constraint {raw.get('id')!r}: invalid severity {severity!r}")
    return severity


def _parse_classes(data: dict) -> dict[str, ClassDef]:
    classes: dict[str, ClassDef] = {}
    for name, spec in (data.get("classes") or {}).items():
        _ident(name, "class name")
        spec = spec or {}
        key = _ident(spec.get("key"), f"class {name} key")
        kind = spec.get("kind", "entity")
        if kind not in CLASS_KINDS:
            raise SchemaError(f"class {name}: invalid kind {kind!r}")
        classes[name] = ClassDef(name=name, key=key, kind=kind)
    if not classes:
        raise SchemaError("no classes declared")
    return classes


def _parse_relations(data: dict, classes: dict[str, ClassDef]) -> dict[str, RelationDef]:
    relations: dict[str, RelationDef] = {}
    for name, spec in (data.get("relations") or {}).items():
        _ident(name, "relation name")
        spec = spec or {}
        ends: dict[str, tuple[str, ...]] = {}
        for side in ("from", "to"):
            labels = spec.get(side)
            if not isinstance(labels, list) or not labels:
                raise SchemaError(f"relation {name}: '{side}' must be a non-empty list")
            for label in labels:
                if label not in classes:
                    raise SchemaError(f"relation {name}: unknown class {label!r} in '{side}'")
            ends[side] = tuple(labels)
        relations[name] = RelationDef(name=name, from_labels=ends["from"], to_labels=ends["to"])
    return relations


def _parse_constraints(
    data: dict, classes: dict[str, ClassDef], relations: dict[str, RelationDef]
) -> tuple[Constraint, ...]:
    seen: set[str] = set()
    out: list[Constraint] = []
    for raw in data.get("constraints") or []:
        if not isinstance(raw, dict):
            raise SchemaError("constraint must be a mapping")
        cid = raw.get("id")
        if not isinstance(cid, str) or not cid:
            raise SchemaError("constraint requires a non-empty string id")
        if cid in seen:
            raise SchemaError(f"duplicate constraint id {cid!r}")
        seen.add(cid)
        kind = raw.get("kind")
        if kind not in CONSTRAINT_KINDS:
            raise SchemaError(f"constraint {cid}: invalid kind {kind!r}")
        severity = _severity(raw)

        if kind in ("required_property", "required_relation"):
            class_name = raw.get("class")
            if class_name not in classes:
                raise SchemaError(f"constraint {cid}: unknown class {class_name!r}")
        else:
            class_name = None

        if kind == "required_property":
            out.append(Constraint(
                id=cid, kind=kind, severity=severity, class_name=class_name,
                property=_ident(raw.get("property"), f"constraint {cid} property"),
            ))
        elif kind == "required_relation":
            relation = raw.get("relation")
            if relation not in relations:
                raise SchemaError(f"constraint {cid}: unknown relation {relation!r}")
            direction = raw.get("direction", "out")
            if direction not in DIRECTIONS:
                raise SchemaError(f"constraint {cid}: invalid direction {direction!r}")
            out.append(Constraint(
                id=cid, kind=kind, severity=severity, class_name=class_name,
                relation=relation, direction=direction,
            ))
        else:
            values = raw.get("values")
            if (
                not isinstance(values, list) or not values
                or not all(isinstance(v, str) for v in values)
            ):
                raise SchemaError(f"constraint {cid}: values must be a non-empty list of strings")
            out.append(Constraint(
                id=cid, kind=kind, severity=severity,
                property=_ident(raw.get("property"), f"constraint {cid} property"),
                values=tuple(values),
            ))
    return tuple(out)


def parse_schema(data: Any) -> Schema:
    if not isinstance(data, dict):
        raise SchemaError("schema root must be a mapping")
    version = data.get("version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise SchemaError("version must be an integer")
    classes = _parse_classes(data)
    relations = _parse_relations(data, classes)
    constraints = _parse_constraints(data, classes, relations)
    return Schema(version=version, classes=classes, relations=relations, constraints=constraints)


def load_schema(path: str | Path) -> Schema:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except yaml.YAMLError as exc:
        raise SchemaError(f"invalid YAML in {path}: {exc}") from exc
    return parse_schema(data)
```

- [ ] **Step 4: 스키마 v1 작성**

`ontology/schema.yaml`:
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
  - { id: C-DOC-SOURCE-TYPE, kind: required_property, class: Document,
      property: source_type, severity: warn }
  - { id: C-FB-NAME, kind: required_property, class: FailureBucket,
      property: bucket_name, severity: warn }
  # 모든 관계는 tag(EXTRACTED|INFERRED)를 가져야 한다.
  - { id: C-REL-TAG, kind: rel_property_in, property: tag,
      values: [EXTRACTED, INFERRED], severity: warn }
```

- [ ] **Step 5: 의존성 추가**

`apps/api/requirements.txt`와 `apps/api/requirements-ci.txt` 둘 다 `python-dotenv==1.2.4` 줄 바로 아래에 다음 줄을 추가한다.
```
PyYAML==6.0.3
```

- [ ] **Step 6: 통과 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_loader.py -q`
Expected: 모두 PASS (`passed`, 실패 0)

- [ ] **Step 7: 스펙 문서 보정**

스펙 파일에서 다음 두 곳을 고친다.

(a) "## 1. 배경"의 노드/관계 두 줄을 아래로 바꾼다.
```
- 노드: `Document`, `FailureBucket`, `Component`, `BusinessEntity`, `UnresolvedPage`, `GraphMeta`(운영 메타)
- 관계: `PARENT_OF`(저장 방향: 부모→자식), `HAS_COMPONENT`, `MENTIONS_ENTITY`, `REFERENCES`, `HAS_EVIDENCE`, `SIMILAR_TO`
- 관계 속성: `tag`(`EXTRACTED`/`INFERRED`), `extractor_version`, `generation`
- `IssueFrame`은 Postgres 전용이며 그래프 노드가 아니다(2026-10-07 지식 그래프 설계).
```

(b) "## 5. 스키마 초안"의 yaml 블록 전체와 그 위 `확인필요` 안내 문장을, `ontology/schema.yaml`(Step 4)의 내용으로 바꾸고 "초안" 대신 "v1 (코드 조사로 확정)"이라고 쓴다. `C-FB-COMPONENT`는 삭제하고, `C-REL-PROVENANCE`는 `C-REL-TAG`(속성 이름 `tag`)로 바꾼다. "## 6. 검증 규칙" 4번에 "(v1 스키마는 `required_relation`을 쓰지 않는다. 코드로 뒷받침되는 불변식이 아직 없다)"를 덧붙인다.

- [ ] **Step 8: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add ontology/schema.yaml apps/api/app/ontology apps/api/tests/test_ontology_loader.py \
  apps/api/requirements.txt apps/api/requirements-ci.txt \
  docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md
git commit -m "feat(ontology): 스키마 v1과 로더 — 코드 조사로 스펙 보정

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 2: 코드-스키마 일치 테스트

**Files:**
- Create: `apps/api/tests/test_ontology_code_consistency.py`

`app/graph/*.py`를 import하지 않고 `ast`로 읽는다(neo4j/sqlalchemy 없는 CI에서도 돈다).

- [ ] **Step 1: 테스트 작성**

`apps/api/tests/test_ontology_code_consistency.py`:
```python
"""코드(app/graph/*.py)가 쓰는 라벨·관계가 ontology/schema.yaml에 선언돼 있는지 강제한다.

import 없이 ast로만 읽으므로 neo4j/sqlalchemy가 없는 CI에서도 돈다. 새 관계를
코드에 추가하고 스키마에 안 넣으면 여기서 실패한다.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.ontology.loader import load_schema

_REPO = Path(__file__).resolve().parents[3]
_GRAPH_DIR = _REPO / "apps" / "api" / "app" / "graph"
_SCHEMA = _REPO / "ontology" / "schema.yaml"


@pytest.fixture(scope="module")
def schema():
    return load_schema(_SCHEMA)


def _parse(name: str) -> ast.Module:
    return ast.parse((_GRAPH_DIR / name).read_text(encoding="utf-8"))


def _module_literal(tree: ast.Module, var: str):
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == var:
                    return ast.literal_eval(node.value)
    raise AssertionError(f"{var} not found")


def _edge_pairs() -> set[tuple[str, str]]:
    """app/graph/*.py의 Edge(rel_type=..., target_label=...) 호출에서 (관계, 타깃 라벨) 쌍을 모은다."""
    pairs: set[tuple[str, str]] = set()
    for path in sorted(_GRAPH_DIR.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "Edge"
            ):
                continue
            kw = {
                k.arg: k.value.value
                for k in node.keywords
                if k.arg in ("rel_type", "target_label")
                and isinstance(k.value, ast.Constant) and isinstance(k.value.value, str)
            }
            if "rel_type" in kw and "target_label" in kw:
                pairs.add((kw["rel_type"], kw["target_label"]))
    return pairs


def test_ast_actually_finds_edges():
    # ast 패턴이 코드 변경으로 깨져 "아무것도 못 찾아서 통과"하는 일을 막는다.
    pairs = _edge_pairs()
    assert len(pairs) >= 6
    assert ("HAS_COMPONENT", "Component") in pairs
    assert ("SIMILAR_TO", "FailureBucket") in pairs


def test_every_emitted_relation_and_target_label_is_declared(schema):
    flipped = set(_module_literal(_parse("neo4j_client.py"), "_FLIPPED_REL_TYPES"))
    for rel, target_label in sorted(_edge_pairs()):
        assert rel in schema.relations, f"relation {rel} emitted by code but not in schema"
        assert target_label in schema.classes, f"label {target_label} not in schema"
        rel_def = schema.relations[rel]
        # 뒤집혀 저장되는 관계는 target이 schema의 from 쪽이다.
        allowed = rel_def.from_labels if rel in flipped else rel_def.to_labels
        assert target_label in allowed, (
            f"{rel} -> {target_label}: schema allows {allowed} "
            f"({'flipped, from side' if rel in flipped else 'to side'})"
        )


def test_flipped_relations_are_declared(schema):
    flipped = set(_module_literal(_parse("neo4j_client.py"), "_FLIPPED_REL_TYPES"))
    assert flipped and flipped <= set(schema.relations)


def test_unique_key_constraints_match_schema_keys(schema):
    constraints = _module_literal(_parse("neo4j_client.py"), "_CONSTRAINTS")
    assert constraints
    for label, key in constraints:
        assert label in schema.classes, f"{label} has a Neo4j constraint but is not in schema"
        assert schema.classes[label].key == key, (
            f"{label}: Neo4j unique key {key!r} != schema key {schema.classes[label].key!r}"
        )


def test_owned_relation_lists_are_declared(schema):
    tree = _parse("neo4j_client.py")
    for var in ("_DOCUMENT_OWNED_OUTGOING", "_DOCUMENT_OWNED_INCOMING", "_BUCKET_OWNED_OUTGOING"):
        for rel in _module_literal(tree, var):
            assert rel in schema.relations, f"{var} references undeclared relation {rel}"
```

- [ ] **Step 2: 실행**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_code_consistency.py -v`
Expected: 5개 모두 PASS. 실패하면 메시지가 알려주는 불일치를 **스키마 쪽에서** 고친다(코드를 고치지 않는다). 이유는 Task 0 조사 결과로 확인한다.

- [ ] **Step 3: 일치 테스트가 실제로 잡는지 확인(음성 확인)**

Run:
```bash
cd /home/citec/dev/citec-kb && cp ontology/schema.yaml /tmp/schema.bak && \
sed -i '/^  SIMILAR_TO:/d' ontology/schema.yaml && \
(cd apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_code_consistency.py -q 2>&1 | tail -4); \
cp /tmp/schema.bak ontology/schema.yaml && git diff --stat ontology/schema.yaml
```
Expected: 중간 pytest가 `SIMILAR_TO ... not in schema` 로 FAIL, 마지막 `git diff --stat`은 출력 없음(복원됨).

- [ ] **Step 4: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add apps/api/tests/test_ontology_code_consistency.py
git commit -m "test(ontology): 코드가 쓰는 라벨·관계가 스키마에 선언돼 있는지 ast로 강제

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 3: 검증 규칙 생성 (읽기 전용 Cypher)

**Files:**
- Create: `apps/api/app/ontology/validator.py` (이번 Task에서는 규칙 생성부만, 러너는 Task 4)
- Create: `apps/api/tests/test_ontology_validator.py`

- [ ] **Step 1: 실패하는 테스트 작성**

`apps/api/tests/test_ontology_validator.py`:
```python
"""app.ontology.validator — 규칙 생성과 읽기 전용 보장 (DB 없음)."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.ontology.loader import load_schema, parse_schema
from app.ontology.validator import Rule, assert_read_only, build_rules

_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml"


@pytest.fixture(scope="module")
def schema():
    return load_schema(_SCHEMA_PATH)


@pytest.fixture(scope="module")
def rules(schema):
    return build_rules(schema)


def _by_id(rules: list[Rule]) -> dict[str, Rule]:
    return {r.id: r for r in rules}


def test_expected_rule_ids_exist_and_are_unique(rules):
    ids = [r.id for r in rules]
    assert len(ids) == len(set(ids))
    expected = {
        "UNDECLARED_LABEL", "UNDECLARED_REL", "GHOST_NODE",
        "C-DOC-SOURCE-TYPE", "C-FB-NAME", "C-REL-TAG",
        "DOMAIN_RANGE:PARENT_OF", "DOMAIN_RANGE:HAS_COMPONENT",
        "DOMAIN_RANGE:MENTIONS_ENTITY", "DOMAIN_RANGE:REFERENCES",
        "DOMAIN_RANGE:HAS_EVIDENCE", "DOMAIN_RANGE:SIMILAR_TO",
        "MISSING_KEY:Document", "DUPLICATE_KEY:Document",
        "MISSING_KEY:UnresolvedPage", "DUPLICATE_KEY:UnresolvedPage",
    }
    assert expected <= set(ids)


def test_every_generated_query_is_read_only(rules):
    for rule in rules:
        assert_read_only(rule.count_query)
        assert_read_only(rule.sample_query)


@pytest.mark.parametrize(
    "query",
    [
        "MATCH (n) DETACH DELETE n",
        "MERGE (n:X {id: 1})",
        "match (n) set n.a = 1",
        "CREATE (n:X)",
        "MATCH (n) REMOVE n.a",
        "CALL db.labels()",
        "MATCH (n) FOREACH (x IN [1] | SET n.a = x)",
    ],
)
def test_assert_read_only_rejects_writes(query):
    with pytest.raises(ValueError, match="write keyword"):
        assert_read_only(query)


def test_assert_read_only_accepts_plain_match():
    assert_read_only("MATCH (n:Document) WHERE n.id IS NULL RETURN count(n) AS c")


def test_every_rule_has_count_alias_c_and_a_limit_in_samples(rules):
    for rule in rules:
        assert "AS c" in rule.count_query, rule.id
        assert "$limit" in rule.sample_query, rule.id


def test_undeclared_rules_bind_declared_lists_as_params(rules, schema):
    by = _by_id(rules)
    assert by["UNDECLARED_LABEL"].params == {"declared": schema.declared_labels()}
    assert by["UNDECLARED_REL"].params == {"declared": schema.declared_relations()}
    assert by["UNDECLARED_LABEL"].severity == "error"
    assert by["UNDECLARED_REL"].severity == "error"


def test_domain_range_rule_uses_relation_and_param_labels(rules):
    rule = _by_id(rules)["DOMAIN_RANGE:PARENT_OF"]
    assert "[r:PARENT_OF]" in rule.count_query
    assert rule.params == {
        "from_labels": ["Document", "UnresolvedPage"],
        "to_labels": ["Document"],
    }


def test_key_rules_use_class_label_and_key(rules):
    by = _by_id(rules)
    assert "(n:UnresolvedPage)" in by["MISSING_KEY:UnresolvedPage"].count_query
    assert "n.external_id IS NULL" in by["MISSING_KEY:UnresolvedPage"].count_query
    assert "n.external_id AS k" in by["DUPLICATE_KEY:UnresolvedPage"].count_query


def test_constraint_rules_follow_schema_severity_and_params(rules):
    by = _by_id(rules)
    assert by["C-DOC-SOURCE-TYPE"].severity == "warn"
    assert "n.source_type IS NULL" in by["C-DOC-SOURCE-TYPE"].count_query
    assert by["C-REL-TAG"].params == {"values": ["EXTRACTED", "INFERRED"]}
    assert "r.tag IS NULL OR NOT r.tag IN $values" in by["C-REL-TAG"].count_query


def test_ghost_rule_matches_ghost_audit_predicate(rules):
    q = _by_id(rules)["GHOST_NODE"].count_query
    assert "d.source_type IS NULL" in q
    assert "labels(d) = ['Document']" in q
    assert "degree = 0" in q


@pytest.mark.parametrize(
    "direction, fragment",
    [("out", "NOT (n)-[:HAS_COMPONENT]->()"), ("in", "NOT (n)<-[:HAS_COMPONENT]-()")],
)
def test_required_relation_rule_direction(direction, fragment):
    schema = parse_schema({
        "version": 1,
        "classes": {"Document": {"key": "id"}, "Component": {"key": "canonical_name"}},
        "relations": {"HAS_COMPONENT": {"from": ["Document"], "to": ["Component"]}},
        "constraints": [{
            "id": "C-REQ", "kind": "required_relation", "class": "Document",
            "relation": "HAS_COMPONENT", "direction": direction,
        }],
    })
    rule = _by_id(build_rules(schema))["C-REQ"]
    assert fragment in rule.count_query
    assert_read_only(rule.count_query)
    assert_read_only(rule.sample_query)
```

- [ ] **Step 2: 실패 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_validator.py -q`
Expected: FAIL — `ImportError: cannot import name 'Rule' from 'app.ontology.validator'` (모듈 없음)

- [ ] **Step 3: 규칙 생성 구현**

`apps/api/app/ontology/validator.py`:
```python
"""스키마 → 읽기 전용 Cypher 감사 규칙.

모든 쿼리는 count_query(위반 건수, 별칭 `c`)와 sample_query(`$limit`까지의
위반 샘플)를 한 쌍으로 가진다. 라벨/관계/속성 이름은 loader가 식별자 형태를
검증한 값만 f-string으로 끼워 넣고, 값(리스트 등)은 모두 파라미터로 바인딩한다.
sync를 막지 않는다 — 결과는 리포트로만 쓰인다.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.ontology.loader import Schema


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    count_query: str
    sample_query: str
    params: dict = field(default_factory=dict)


_WRITE_RE = re.compile(
    r"\b(MERGE|CREATE|SET|DELETE|DETACH|REMOVE|DROP|CALL|LOAD|FOREACH)\b", re.IGNORECASE
)


def assert_read_only(query: str) -> None:
    match = _WRITE_RE.search(query)
    if match:
        raise ValueError(f"write keyword {match.group(1)!r} in audit query: {query!r}")


def _ident(var: str) -> str:
    """노드를 사람이 알아볼 수 있게 하는 식별 표현(클래스마다 키 속성이 다르다)."""
    return f"coalesce({var}.id, {var}.canonical_name, {var}.external_id, {var}.key)"


def _undeclared_label_rule(schema: Schema) -> Rule:
    where = "WHERE any(l IN labels(n) WHERE NOT l IN $declared)"
    return Rule(
        id="UNDECLARED_LABEL",
        severity="error",
        count_query=f"MATCH (n) {where} RETURN count(n) AS c",
        sample_query=(
            f"MATCH (n) {where} "
            f"RETURN labels(n) AS labels, {_ident('n')} AS id LIMIT $limit"
        ),
        params={"declared": schema.declared_labels()},
    )


def _undeclared_rel_rule(schema: Schema) -> Rule:
    where = "WHERE NOT type(r) IN $declared"
    return Rule(
        id="UNDECLARED_REL",
        severity="error",
        count_query=f"MATCH ()-[r]->() {where} RETURN count(r) AS c",
        sample_query=(
            f"MATCH (a)-[r]->(b) {where} "
            f"RETURN type(r) AS rel, {_ident('a')} AS src, {_ident('b')} AS dst LIMIT $limit"
        ),
        params={"declared": schema.declared_relations()},
    )


def _domain_range_rules(schema: Schema) -> list[Rule]:
    rules = []
    for name, rel in schema.relations.items():
        match = f"MATCH (a)-[r:{name}]->(b)"
        where = (
            "WHERE NOT (any(l IN labels(a) WHERE l IN $from_labels) "
            "AND any(l IN labels(b) WHERE l IN $to_labels))"
        )
        rules.append(Rule(
            id=f"DOMAIN_RANGE:{name}",
            severity="warn",
            count_query=f"{match} {where} RETURN count(r) AS c",
            sample_query=(
                f"{match} {where} RETURN {_ident('a')} AS src, labels(a) AS src_labels, "
                f"{_ident('b')} AS dst, labels(b) AS dst_labels LIMIT $limit"
            ),
            params={"from_labels": list(rel.from_labels), "to_labels": list(rel.to_labels)},
        ))
    return rules


def _key_rules(schema: Schema) -> list[Rule]:
    rules = []
    for name, cls in schema.classes.items():
        rules.append(Rule(
            id=f"MISSING_KEY:{name}",
            severity="warn",
            count_query=f"MATCH (n:{name}) WHERE n.{cls.key} IS NULL RETURN count(n) AS c",
            sample_query=(
                f"MATCH (n:{name}) WHERE n.{cls.key} IS NULL "
                f"RETURN elementId(n) AS node LIMIT $limit"
            ),
        ))
        dup = (
            f"MATCH (n:{name}) WHERE n.{cls.key} IS NOT NULL "
            f"WITH n.{cls.key} AS k, count(*) AS occurrences WHERE occurrences > 1"
        )
        rules.append(Rule(
            id=f"DUPLICATE_KEY:{name}",
            severity="error",
            count_query=f"{dup} RETURN count(k) AS c",
            sample_query=(
                f"{dup} RETURN k AS key, occurrences ORDER BY occurrences DESC LIMIT $limit"
            ),
        ))
    return rules


def _constraint_rules(schema: Schema) -> list[Rule]:
    rules = []
    for c in schema.constraints:
        if c.kind == "required_property":
            where = f"MATCH (n:{c.class_name}) WHERE n.{c.property} IS NULL"
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(n) AS c",
                sample_query=f"{where} RETURN {_ident('n')} AS id LIMIT $limit",
            ))
        elif c.kind == "required_relation":
            pattern = (
                f"(n)-[:{c.relation}]->()" if c.direction == "out" else f"(n)<-[:{c.relation}]-()"
            )
            where = f"MATCH (n:{c.class_name}) WHERE NOT {pattern}"
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(n) AS c",
                sample_query=f"{where} RETURN {_ident('n')} AS id LIMIT $limit",
            ))
        else:  # rel_property_in
            where = (
                f"MATCH (a)-[r]->(b) WHERE r.{c.property} IS NULL OR NOT r.{c.property} IN $values"
            )
            rules.append(Rule(
                id=c.id, severity=c.severity,
                count_query=f"{where} RETURN count(r) AS c",
                sample_query=(
                    f"{where} RETURN type(r) AS rel, r.{c.property} AS value, "
                    f"{_ident('a')} AS src, {_ident('b')} AS dst LIMIT $limit"
                ),
                params={"values": list(c.values)},
            ))
    return rules


# scripts/verify/ghost_node_audit.py의 판정과 같은 조건이다(source_type NULL,
# Document 단일 라벨, 관계 0개). 그 스크립트는 수정하지 않는다 — 조건이 갈라지지
# 않는지는 tests/test_ontology_audit_db.py가 실제 DB로 확인한다.
_GHOST_MATCH = (
    "MATCH (d:Document) WHERE d.source_type IS NULL AND labels(d) = ['Document'] "
    "OPTIONAL MATCH (d)-[r]-() WITH d, count(r) AS degree WHERE degree = 0"
)


def _ghost_rule() -> Rule:
    return Rule(
        id="GHOST_NODE",
        severity="warn",
        count_query=f"{_GHOST_MATCH} RETURN count(d) AS c",
        sample_query=(
            f"{_GHOST_MATCH} RETURN d.id AS id, d.external_id AS external_id "
            f"ORDER BY d.id LIMIT $limit"
        ),
    )


def build_rules(schema: Schema) -> list[Rule]:
    return [
        _undeclared_label_rule(schema),
        _undeclared_rel_rule(schema),
        *_domain_range_rules(schema),
        *_key_rules(schema),
        *_constraint_rules(schema),
        _ghost_rule(),
    ]
```

- [ ] **Step 4: 통과 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_validator.py -q`
Expected: 모두 PASS

- [ ] **Step 5: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add apps/api/app/ontology/validator.py apps/api/tests/test_ontology_validator.py
git commit -m "feat(ontology): 스키마에서 읽기 전용 Cypher 검증 규칙 생성

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 4: 러너와 리포트

**Files:**
- Modify: `apps/api/app/ontology/validator.py` (러너 추가)
- Create: `apps/api/app/ontology/report.py`
- Modify: `apps/api/tests/test_ontology_validator.py` (러너 테스트 추가)
- Create: `apps/api/tests/test_ontology_report.py`

- [ ] **Step 1: 러너 테스트 추가**

`apps/api/tests/test_ontology_validator.py` 끝에 추가한다.
```python
# ---- 러너 (가짜 driver) -------------------------------------------------------

from app.ontology.validator import read_generation, run_rules  # noqa: E402


class _Rec:
    def __init__(self, row):
        self._row = row

    def __getitem__(self, key):
        return self._row[key]

    def data(self):
        return dict(self._row)


class _Result:
    def __init__(self, rows):
        self._rows = [_Rec(r) for r in rows]

    def single(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Session:
    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, params=None, **kwargs):
        text = getattr(query, "text", query)
        self._driver.queries.append(text)
        return _Result(self._driver.responder(text, params or {}))


class _FakeDriver:
    def __init__(self, responder):
        self.responder = responder
        self.queries = []
        self.access_modes = []

    def session(self, **kwargs):
        self.access_modes.append(kwargs.get("default_access_mode"))
        return _Session(self)


def test_run_rules_fetches_samples_only_when_count_positive(rules):
    counts = {r.count_query: 0 for r in rules}
    target = _by_id(rules)["DOMAIN_RANGE:HAS_COMPONENT"]
    counts[target.count_query] = 3
    sample_queries = {r.sample_query for r in rules}

    def responder(text, params):
        if text in counts:
            return [{"c": counts[text]}]
        assert text in sample_queries
        assert params["limit"] == 5
        return [{"src": "a", "dst": "b"}]

    driver = _FakeDriver(responder)
    results = {r.id: r for r in run_rules(driver, rules, sample_limit=5)}

    assert results["DOMAIN_RANGE:HAS_COMPONENT"].count == 3
    assert results["DOMAIN_RANGE:HAS_COMPONENT"].samples == [{"src": "a", "dst": "b"}]
    assert results["UNDECLARED_LABEL"].count == 0
    assert results["UNDECLARED_LABEL"].samples == []
    # count 쿼리 N개 + 위반 1건의 sample 쿼리 1개
    assert len(driver.queries) == len(rules) + 1
    assert driver.access_modes == ["READ"]


def test_run_rules_isolates_a_failing_rule(rules):
    bad = _by_id(rules)["GHOST_NODE"]

    def responder(text, params):
        if text == bad.count_query:
            raise RuntimeError("boom")
        return [{"c": 0}]

    results = {r.id: r for r in run_rules(_FakeDriver(responder), rules)}
    assert results["GHOST_NODE"].error == "RuntimeError: boom"
    assert results["GHOST_NODE"].count == 0
    assert results["UNDECLARED_REL"].error is None


def test_run_rules_refuses_a_write_query():
    bad = Rule(id="BAD", severity="warn", count_query="MATCH (n) DETACH DELETE n",
               sample_query="MATCH (n) RETURN n LIMIT $limit")
    driver = _FakeDriver(lambda text, params: [{"c": 0}])
    with pytest.raises(ValueError, match="write keyword"):
        run_rules(driver, [bad])
    assert driver.queries == []


def test_read_generation():
    driver = _FakeDriver(lambda text, params: [{"v": "gen-42"}])
    assert read_generation(driver) == "gen-42"
    assert read_generation(_FakeDriver(lambda text, params: [])) is None
```

- [ ] **Step 2: 리포트 테스트 작성**

`apps/api/tests/test_ontology_report.py`:
```python
from __future__ import annotations

from app.ontology.report import build_report, render_markdown
from app.ontology.validator import RuleResult


def _results():
    return [
        RuleResult("UNDECLARED_REL", "error", 0, []),
        RuleResult("DOMAIN_RANGE:HAS_COMPONENT", "warn", 5,
                   [{"src": "doc-1", "dst": "comp-1"}]),
        RuleResult("C-REL-TAG", "warn", 2, []),
        RuleResult("GHOST_NODE", "warn", 0, [], error="RuntimeError: boom"),
        RuleResult("MISSING_KEY:Component", "info", 1, [{"node": "4:x:1"}]),
    ]


def test_build_report_sums_violations_per_severity():
    report = build_report(
        _results(), schema_version=1, graph_generation="gen-42",
        checked_at="2026-12-15T00:00:00+00:00",
    )
    assert report["schema_version"] == 1
    assert report["graph_generation"] == "gen-42"
    assert report["summary"] == {"info": 1, "warn": 7, "error": 0}
    assert report["errored_rules"] == ["GHOST_NODE"]
    by_id = {r["id"]: r for r in report["rules"]}
    assert by_id["DOMAIN_RANGE:HAS_COMPONENT"]["samples"] == [{"src": "doc-1", "dst": "comp-1"}]
    assert by_id["GHOST_NODE"]["error"] == "RuntimeError: boom"
    assert "error" not in by_id["UNDECLARED_REL"]


def test_render_markdown_lists_violations_errors_first_and_skips_clean_rules():
    report = build_report(_results(), schema_version=1, graph_generation=None,
                          checked_at="2026-12-15T00:00:00+00:00")
    md = render_markdown(report)
    assert "schema v1" in md
    assert "DOMAIN_RANGE:HAS_COMPONENT" in md
    assert "doc-1" in md
    assert "GHOST_NODE" in md and "RuntimeError: boom" in md
    assert "UNDECLARED_REL" not in md          # 위반 0건, 오류 없음 → 생략
    assert md.index("DOMAIN_RANGE:HAS_COMPONENT") < md.index("MISSING_KEY:Component")  # warn > info
    assert "graph generation: n/a" in md
```

- [ ] **Step 3: 실패 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_validator.py tests/test_ontology_report.py -q`
Expected: FAIL — `ImportError: cannot import name 'read_generation'` / `No module named 'app.ontology.report'`

- [ ] **Step 4: 러너 구현**

`apps/api/app/ontology/validator.py` 맨 위 import 블록을 다음과 같이 바꾸고(`Any` 추가),
```python
from dataclasses import dataclass, field
from typing import Any

from app.ontology.loader import Schema
```
파일 끝에 추가한다.
```python
@dataclass
class RuleResult:
    id: str
    severity: str
    count: int
    samples: list[dict[str, Any]]
    error: str | None = None


def _wrap(text: str, timeout_s: float):
    """neo4j 드라이버가 있으면 서버측 타임아웃이 걸린 Query로 감싼다(CI엔 드라이버가 없다)."""
    try:
        from neo4j import Query
    except ImportError:
        return text
    return Query(text, timeout=timeout_s)


def run_rules(
    driver, rules: list[Rule], *, sample_limit: int = 20, timeout_s: float = 60.0
) -> list[RuleResult]:
    """규칙을 READ 세션으로 실행한다. 한 규칙이 실패해도 나머지는 계속 돈다
    (실패는 RuleResult.error로 리포트에 남는다 — 조용히 삼키지 않는다)."""
    for rule in rules:  # 하나라도 쓰기 구문이면 아무것도 실행하기 전에 중단한다
        assert_read_only(rule.count_query)
        assert_read_only(rule.sample_query)

    results: list[RuleResult] = []
    with driver.session(default_access_mode="READ") as session:
        for rule in rules:
            params = {**rule.params, "limit": sample_limit}
            try:
                row = session.run(_wrap(rule.count_query, timeout_s), params).single()
                count = int(row["c"]) if row is not None else 0
                samples: list[dict[str, Any]] = []
                if count > 0 and sample_limit > 0:
                    samples = [
                        rec.data()
                        for rec in session.run(_wrap(rule.sample_query, timeout_s), params)
                    ]
                results.append(RuleResult(rule.id, rule.severity, count, samples))
            except Exception as exc:  # noqa: BLE001 — 규칙 단위 격리, error 필드로 표면화
                results.append(
                    RuleResult(rule.id, rule.severity, 0, [], error=f"{type(exc).__name__}: {exc}")
                )
    return results


def read_generation(driver) -> str | None:
    """GraphMeta에 기록된 마지막 쓰기 generation. 같은 세대끼리만 추이를 비교한다."""
    with driver.session(default_access_mode="READ") as session:
        row = session.run("MATCH (m:GraphMeta {key: 'generation'}) RETURN m.value AS v").single()
    return row["v"] if row is not None else None
```

- [ ] **Step 5: 리포트 구현**

`apps/api/app/ontology/report.py`:
```python
"""감사 결과 → 리포트 dict(JSON)와 마크다운."""

from __future__ import annotations

from typing import Any

from app.ontology.loader import SEVERITIES
from app.ontology.validator import RuleResult

_RANK = {"error": 0, "warn": 1, "info": 2}


def build_report(
    results: list[RuleResult], *, schema_version: int, graph_generation: str | None,
    checked_at: str,
) -> dict[str, Any]:
    summary = {s: 0 for s in SEVERITIES}
    for r in results:
        summary[r.severity] += r.count
    rules = []
    for r in results:
        entry: dict[str, Any] = {
            "id": r.id, "severity": r.severity, "count": r.count, "samples": r.samples,
        }
        if r.error:
            entry["error"] = r.error
        rules.append(entry)
    return {
        "schema_version": schema_version,
        "graph_generation": graph_generation,
        "checked_at": checked_at,
        "summary": summary,
        "errored_rules": [r.id for r in results if r.error],
        "rules": rules,
    }


def render_markdown(report: dict[str, Any]) -> str:
    gen = report["graph_generation"] if report["graph_generation"] is not None else "n/a"
    lines = [
        f"# Ontology audit (schema v{report['schema_version']})",
        "",
        f"- checked_at: {report['checked_at']}",
        f"- graph generation: {gen}",
        "",
        "| severity | violations |",
        "|---|---|",
    ]
    for severity in ("error", "warn", "info"):
        lines.append(f"| {severity} | {report['summary'][severity]} |")

    flagged = sorted(
        (r for r in report["rules"] if r["count"] > 0 or r.get("error")),
        key=lambda r: (_RANK[r["severity"]], -r["count"], r["id"]),
    )
    lines += ["", f"## 위반/오류가 있는 규칙 ({len(flagged)}개)", ""]
    if not flagged:
        lines.append("없음")
    for r in flagged:
        lines.append(f"### {r['id']} — {r['severity']} — {r['count']}건")
        if r.get("error"):
            lines.append(f"- 실행 오류: {r['error']}")
        for sample in r["samples"]:
            lines.append(f"- {sample}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
```

- [ ] **Step 6: 통과 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_validator.py tests/test_ontology_report.py -q`
Expected: 모두 PASS

- [ ] **Step 7: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add apps/api/app/ontology apps/api/tests/test_ontology_validator.py apps/api/tests/test_ontology_report.py
git commit -m "feat(ontology): READ 세션 러너와 JSON/마크다운 리포트

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 5: 감사 CLI

**Files:**
- Create: `scripts/verify/ontology_audit.py`
- Create: `apps/api/tests/test_ontology_audit_cli.py`

- [ ] **Step 1: 실패하는 테스트 작성**

`apps/api/tests/test_ontology_audit_cli.py`:
```python
"""scripts/verify/ontology_audit.py — 가짜 driver로 CLI 전체 흐름 검증(DB 없음)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "verify" / "ontology_audit.py"


def _load_cli():
    spec = importlib.util.spec_from_file_location("ontology_audit", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


class _Rec:
    def __init__(self, row):
        self._row = row

    def __getitem__(self, key):
        return self._row[key]

    def data(self):
        return dict(self._row)


class _Result:
    def __init__(self, rows):
        self._rows = [_Rec(r) for r in rows]

    def single(self):
        return self._rows[0] if self._rows else None

    def __iter__(self):
        return iter(self._rows)


class _Session:
    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def run(self, query, params=None, **kwargs):
        text = getattr(query, "text", query)
        return _Result(self._driver.responder(text, params or {}))


class _FakeDriver:
    def __init__(self, responder):
        self.responder = responder
        self.closed = False

    def session(self, **kwargs):
        return _Session(self)

    def close(self):
        self.closed = True


def _responder(text, params):
    if "GraphMeta" in text:
        return [{"v": "gen-7"}]
    if "NOT l IN $declared" in text and "RETURN count(n)" in text:
        return [{"c": 2}]
    if "NOT l IN $declared" in text:
        return [{"labels": ["Weird"], "id": "w-1"}]
    return [{"c": 0}]


def test_main_writes_json_and_markdown_and_keeps_injected_driver_open(tmp_path, capsys):
    cli = _load_cli()
    out = tmp_path / "audit.json"
    driver = _FakeDriver(_responder)

    code = cli.main(["--out", str(out)], driver=driver)

    assert code == 0
    assert driver.closed is False  # 주입된 driver는 CLI가 닫지 않는다
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["graph_generation"] == "gen-7"
    assert report["schema_version"] == 1
    by_id = {r["id"]: r for r in report["rules"]}
    assert by_id["UNDECLARED_LABEL"]["count"] == 2
    assert by_id["UNDECLARED_LABEL"]["samples"] == [{"labels": ["Weird"], "id": "w-1"}]
    assert report["summary"]["error"] == 2
    md = (tmp_path / "audit.md").read_text(encoding="utf-8")
    assert "UNDECLARED_LABEL" in md and "w-1" in md
    assert "UNDECLARED_LABEL" in capsys.readouterr().out


def test_main_returns_1_when_schema_is_invalid(tmp_path, capsys):
    cli = _load_cli()
    bad = tmp_path / "bad.yaml"
    bad.write_text("version: 1\nclasses: {}\n", encoding="utf-8")
    code = cli.main(["--schema", str(bad), "--out", str(tmp_path / "o.json")],
                    driver=_FakeDriver(_responder))
    assert code == 1
    assert "no classes" in capsys.readouterr().err
    assert not (tmp_path / "o.json").exists()


def test_main_returns_1_when_every_rule_errors(tmp_path):
    cli = _load_cli()

    def broken(text, params):
        raise RuntimeError("neo4j down")

    code = cli.main(["--out", str(tmp_path / "o.json")], driver=_FakeDriver(broken))
    assert code == 1
    assert (tmp_path / "o.json").exists()  # 오류 리포트는 그래도 남긴다
```

- [ ] **Step 2: 실패 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_audit_cli.py -q`
Expected: FAIL — 스크립트 파일이 없어서 `FileNotFoundError`

- [ ] **Step 3: CLI 구현**

`scripts/verify/ontology_audit.py`:
```python
#!/usr/bin/env python3
"""지식 그래프 온톨로지 일관성 감사 — 읽기 전용, sync를 막지 않는다.

ontology/schema.yaml 선언과 실제 Neo4j 그래프를 비교해 규칙별 위반 건수와
샘플을 JSON(+같은 이름의 .md)으로 남긴다. 운영/dev 어느 Neo4j를 봐도 쓰기가
없다(READ 세션 + 쓰기 구문 금지 검사). 위반이 있어도 종료 코드는 0이다 —
종료 코드 1은 스키마 오류, 연결 실패, 모든 규칙 실행 실패일 때만이다.

사용법:
    GRAPH_NEO4J_TEST_URI=... GRAPH_NEO4J_TEST_PASSWORD=... \\
        python scripts/verify/ontology_audit.py [--out artifacts/x.json]
    (NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD도 인식한다. ghost_node_audit.py와 동일)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "apps" / "api"))

from app.ontology.loader import SchemaError, load_schema  # noqa: E402
from app.ontology.report import build_report, render_markdown  # noqa: E402
from app.ontology.validator import build_rules, read_generation, run_rules  # noqa: E402


def _connect():
    try:
        from neo4j import GraphDatabase
    except ImportError:
        print("✗ neo4j 패키지가 없습니다 — requirements.txt(not -ci)로 설치된 환경에서 실행하세요",
              file=sys.stderr)
        return None
    uri = os.environ.get("GRAPH_NEO4J_TEST_URI") or os.environ.get("NEO4J_URI")
    user = os.environ.get("GRAPH_NEO4J_TEST_USER") or os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ.get("GRAPH_NEO4J_TEST_PASSWORD") or os.environ.get("NEO4J_PASSWORD")
    if not uri or not password:
        print("✗ GRAPH_NEO4J_TEST_URI/GRAPH_NEO4J_TEST_PASSWORD(또는 NEO4J_URI/NEO4J_PASSWORD)를 설정하세요",
              file=sys.stderr)
        return None
    return GraphDatabase.driver(uri, auth=(user, password))


def main(argv: list[str] | None = None, *, driver=None) -> int:
    p = argparse.ArgumentParser(description="온톨로지 일관성 감사(읽기 전용)")
    p.add_argument("--schema", default=str(_REPO / "ontology" / "schema.yaml"))
    p.add_argument("--out", default=None,
                   help="JSON 리포트 경로 (기본: artifacts/ontology_audit_<timestamp>.json)")
    p.add_argument("--sample-limit", type=int, default=20, help="규칙당 샘플 상한")
    p.add_argument("--timeout", type=float, default=60.0, help="쿼리당 서버측 타임아웃(초)")
    args = p.parse_args(argv)

    try:
        schema = load_schema(args.schema)
    except (SchemaError, OSError) as exc:
        print(f"✗ 스키마를 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 1

    owns_driver = driver is None
    if driver is None:
        driver = _connect()
        if driver is None:
            return 1

    try:
        rules = build_rules(schema)
        results = run_rules(driver, rules, sample_limit=args.sample_limit, timeout_s=args.timeout)
        try:
            generation = read_generation(driver)
        except Exception as exc:  # noqa: BLE001 — generation은 부가 정보
            print(f"⚠ graph generation을 읽지 못했습니다: {exc}", file=sys.stderr)
            generation = None
    finally:
        if owns_driver:
            driver.close()

    now = datetime.now(timezone.utc)
    report = build_report(
        results, schema_version=schema.version, graph_generation=generation,
        checked_at=now.isoformat(),
    )
    out_path = Path(args.out or f"artifacts/ontology_audit_{now.strftime('%Y%m%dT%H%M%SZ')}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md_path = out_path.with_suffix(".md")
    md_path.write_text(render_markdown(report), encoding="utf-8")

    s = report["summary"]
    print(f"규칙 {len(results)}개 실행 — 위반 error {s['error']} / warn {s['warn']} / info {s['info']}")
    for r in sorted(report["rules"], key=lambda r: (-r["count"], r["id"])):
        if r["count"] > 0:
            print(f"  [{r['severity']}] {r['id']}: {r['count']}건")
    if report["errored_rules"]:
        print(f"  ⚠ 실행 오류 규칙: {', '.join(report['errored_rules'])}", file=sys.stderr)
    print(f"리포트: {out_path} / {md_path}")

    if results and len(report["errored_rules"]) == len(results):
        print("✗ 모든 규칙이 실패했습니다(연결/권한 문제일 가능성)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: 통과 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_audit_cli.py -q`
Expected: 3개 PASS

- [ ] **Step 5: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add scripts/verify/ontology_audit.py apps/api/tests/test_ontology_audit_cli.py
git commit -m "feat(ontology): ontology_audit CLI — 읽기 전용 감사와 JSON/마크다운 리포트

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 6: 실제 Neo4j DB 테스트

**Files:**
- Create: `apps/api/tests/test_ontology_audit_db.py`

`GRAPH_NEO4J_TEST_URI`가 없으면 skip된다. **스크래치 Neo4j에만** 쓴다(이 테스트는 노드를 만들고 지운다). 테스트가 만드는 모든 노드에는 `_ontology_test` 속성을 붙여 `finally`에서 지운다. 그래프에 다른 데이터가 있어도 되도록 "생성 전/후 건수 차이"로 단언한다.

- [ ] **Step 1: 테스트 작성**

`apps/api/tests/test_ontology_audit_db.py`:
```python
"""ontology 감사 규칙의 DB-touching 테스트.

Skipped unless GRAPH_NEO4J_TEST_URI is set -- 스크래치 Neo4j에만 쓴다, 운영/dev
공유 인스턴스는 절대 안 됨. 노드를 만들고 지운다(모든 노드에 _ontology_test 태그).
기존 데이터가 있어도 되도록 생성 전/후 건수 차이로 단언한다.
"""

from __future__ import annotations

import os
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

_NEO4J_URI = os.environ.get("GRAPH_NEO4J_TEST_URI")

pytestmark = pytest.mark.skipif(
    not _NEO4J_URI, reason="set GRAPH_NEO4J_TEST_URI (scratch Neo4j only) to run these"
)

from app.ontology.loader import load_schema, parse_schema  # noqa: E402
from app.ontology.validator import build_rules, run_rules  # noqa: E402

_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml"


@pytest.fixture(scope="module")
def driver():
    neo4j = pytest.importorskip("neo4j")
    d = neo4j.GraphDatabase.driver(
        _NEO4J_URI,
        auth=(
            os.environ.get("GRAPH_NEO4J_TEST_USER", "neo4j"),
            os.environ.get("GRAPH_NEO4J_TEST_PASSWORD", "citecgraph"),
        ),
    )
    yield d
    d.close()


@contextmanager
def _created(driver, cypher: str, **params):
    """cypher를 실행하고, 끝나면 이 테스트가 만든 노드(_ontology_test=tag)를 전부 지운다."""
    tag = uuid.uuid4().hex
    with driver.session() as s:
        s.run(cypher, tag=tag, **params).consume()
    try:
        yield tag
    finally:
        with driver.session() as s:
            s.run("MATCH (n {_ontology_test: $tag}) DETACH DELETE n", tag=tag).consume()


def _count(driver, schema, rule_id: str) -> int:
    rules = [r for r in build_rules(schema) if r.id == rule_id]
    assert len(rules) == 1, rule_id
    (result,) = run_rules(driver, rules, sample_limit=5)
    assert result.error is None, result.error
    return result.count


def test_undeclared_label_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "UNDECLARED_LABEL")
    with _created(driver, "CREATE (:OntologyTestWeird {_ontology_test: $tag})"):
        assert _count(driver, schema, "UNDECLARED_LABEL") == before + 1


def test_undeclared_relation_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "UNDECLARED_REL")
    with _created(
        driver,
        "CREATE (:Component {canonical_name: $n, _ontology_test: $tag})"
        "-[:ONTOLOGY_TEST_REL {tag: 'EXTRACTED'}]->"
        "(:Component {canonical_name: $m, _ontology_test: $tag})",
        n=uuid.uuid4().hex, m=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "UNDECLARED_REL") == before + 1


def test_domain_range_violation_is_detected_and_valid_edge_is_not(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "DOMAIN_RANGE:HAS_COMPONENT")
    # 방향이 반대(Component -> Document)인 HAS_COMPONENT는 위반이다.
    with _created(
        driver,
        "CREATE (:Component {canonical_name: $c, _ontology_test: $tag})"
        "-[:HAS_COMPONENT {tag: 'EXTRACTED'}]->"
        "(:Document {id: $d, source_type: 'x', _ontology_test: $tag})",
        c=uuid.uuid4().hex, d=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "DOMAIN_RANGE:HAS_COMPONENT") == before + 1
    # 올바른 방향(Document -> Component)은 건수를 늘리지 않는다.
    with _created(
        driver,
        "CREATE (:Document {id: $d, source_type: 'x', _ontology_test: $tag})"
        "-[:HAS_COMPONENT {tag: 'EXTRACTED'}]->"
        "(:Component {canonical_name: $c, _ontology_test: $tag})",
        c=uuid.uuid4().hex, d=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "DOMAIN_RANGE:HAS_COMPONENT") == before


def test_parent_of_accepts_unresolved_page_parent(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "DOMAIN_RANGE:PARENT_OF")
    with _created(
        driver,
        "CREATE (:UnresolvedPage {external_id: $u, _ontology_test: $tag})"
        "-[:PARENT_OF {tag: 'EXTRACTED'}]->"
        "(:Document {id: $d, source_type: 'x', _ontology_test: $tag})",
        u=uuid.uuid4().hex, d=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "DOMAIN_RANGE:PARENT_OF") == before


def test_missing_key_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "MISSING_KEY:Component")
    with _created(driver, "CREATE (:Component {_ontology_test: $tag})"):
        assert _count(driver, schema, "MISSING_KEY:Component") == before + 1


def test_duplicate_key_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "DUPLICATE_KEY:Component")
    key = uuid.uuid4().hex
    try:
        ctx = _created(
            driver,
            "CREATE (:Component {canonical_name: $k, _ontology_test: $tag}), "
            "(:Component {canonical_name: $k, _ontology_test: $tag})",
            k=key,
        )
        ctx.__enter__()
    except Exception as exc:  # noqa: BLE001 — 고유 제약이 걸린 DB에서는 중복을 만들 수 없다
        pytest.skip(f"unique constraint prevents duplicates here: {type(exc).__name__}")
    try:
        assert _count(driver, schema, "DUPLICATE_KEY:Component") == before + 1
    finally:
        ctx.__exit__(None, None, None)


def test_required_property_and_rel_tag_constraints(driver):
    schema = load_schema(_SCHEMA_PATH)
    before_prop = _count(driver, schema, "C-FB-NAME")
    before_tag = _count(driver, schema, "C-REL-TAG")
    with _created(
        driver,
        "CREATE (:FailureBucket {id: $a, _ontology_test: $tag})"
        "-[:SIMILAR_TO {tag: 'BOGUS'}]->"
        "(:FailureBucket {id: $b, bucket_name: 'n', _ontology_test: $tag})",
        a=uuid.uuid4().hex, b=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "C-FB-NAME") == before_prop + 1   # 첫 버킷만 이름 없음
        assert _count(driver, schema, "C-REL-TAG") == before_tag + 1    # tag='BOGUS'


def test_ghost_rule_counts_isolated_single_label_document_only(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "GHOST_NODE")
    with _created(
        driver,
        "CREATE (:Document {id: $ghost, _ontology_test: $tag}), "          # 유령
        "(:Document:Component {id: $multi, _ontology_test: $tag}), "       # 다중 라벨 → 제외
        "(:Document {id: $typed, source_type: 'x', _ontology_test: $tag})",  # source_type 있음 → 제외
        ghost=uuid.uuid4().hex, multi=uuid.uuid4().hex, typed=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "GHOST_NODE") == before + 1


def test_required_relation_constraint_with_synthetic_schema(driver):
    schema = parse_schema({
        "version": 1,
        "classes": {"Document": {"key": "id"}, "Component": {"key": "canonical_name"}},
        "relations": {"HAS_COMPONENT": {"from": ["Document"], "to": ["Component"]}},
        "constraints": [{
            "id": "C-REQ", "kind": "required_relation", "class": "Component",
            "relation": "HAS_COMPONENT", "direction": "in",
        }],
    })
    before = _count(driver, schema, "C-REQ")
    with _created(driver, "CREATE (:Component {canonical_name: $c, _ontology_test: $tag})",
                  c=uuid.uuid4().hex):
        assert _count(driver, schema, "C-REQ") == before + 1


def test_audit_run_leaves_the_graph_unchanged(driver):
    schema = load_schema(_SCHEMA_PATH)

    def snapshot():
        with driver.session() as s:
            nodes = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
            rels = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
        return nodes, rels

    before = snapshot()
    results = run_rules(driver, build_rules(schema), sample_limit=5)
    assert all(r.error is None for r in results), [r.error for r in results if r.error]
    assert snapshot() == before
```

- [ ] **Step 2: 환경변수 없이 skip 확인**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_audit_db.py -q`
Expected: `9 skipped`

- [ ] **Step 3: (스크래치 Neo4j가 있을 때만) 실제 실행**

Run: `cd /home/citec/dev/citec-kb/apps/api && GRAPH_NEO4J_TEST_URI=<scratch-uri> GRAPH_NEO4J_TEST_PASSWORD=<pw> ../../.venv/bin/python -m pytest tests/test_ontology_audit_db.py -v`
Expected: 9개 PASS (`test_duplicate_key_is_detected`는 고유 제약이 걸린 DB에서는 SKIP이 정상이다). 실패하면 해당 규칙의 Cypher를 `validator.py`에서 고친다 — 테스트 쪽을 약하게 만들지 않는다.
스크래치 Neo4j가 없으면 이 스텝은 건너뛰고, 커밋 메시지와 PR 본문에 "DB 테스트 미실행"이라고 적는다.

- [ ] **Step 4: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add apps/api/tests/test_ontology_audit_db.py
git commit -m "test(ontology): 감사 규칙의 실제 Neo4j DB 테스트(스크래치 전용, 환경변수 없으면 skip)

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

### Task 7: 문서와 첫 기준선

**Files:**
- Create: `docs/ONTOLOGY_AUDIT.md`

- [ ] **Step 1: 문서 작성**

`docs/ONTOLOGY_AUDIT.md`:
```markdown
# 온톨로지 일관성 감사

지식 그래프(Neo4j)의 클래스·관계·제약은 `ontology/schema.yaml`이 단일 출처다.
`scripts/verify/ontology_audit.py`가 이 선언과 실제 그래프를 비교해 위반을 리포트한다.
**읽기 전용이며 sync를 막지 않는다.**

설계: `docs/superpowers/specs/2026-12-15-ontology-schema-consistency-design.md`

## 실행

```bash
GRAPH_NEO4J_TEST_URI=bolt://... GRAPH_NEO4J_TEST_PASSWORD=... \
  python scripts/verify/ontology_audit.py
# → artifacts/ontology_audit_<ts>.json 과 같은 이름의 .md
```

옵션: `--schema <path>`, `--out <path>`, `--sample-limit 20`, `--timeout 60`.
종료 코드 0은 "감사가 돌았다"는 뜻이다(위반이 있어도 0). 1은 스키마 오류, 연결 실패, 모든 규칙 실패.
리포트(`artifacts/`)에는 문서 id 등이 들어갈 수 있으니 커밋/공유 전에 확인한다.

## 규칙

| id | 의미 | severity |
|---|---|---|
| `UNDECLARED_LABEL` / `UNDECLARED_REL` | 스키마에 없는 노드 라벨 / 관계 타입 | error |
| `DOMAIN_RANGE:<REL>` | 관계의 시작/끝 라벨이 선언과 다름 | warn |
| `MISSING_KEY:<Class>` | 클래스의 키 속성이 없는 노드 | warn |
| `DUPLICATE_KEY:<Class>` | 키 값이 중복 | error |
| `C-*` | `schema.yaml`의 `constraints` | 선언된 severity |
| `GHOST_NODE` | `source_type` NULL, 단일 `Document` 라벨, 관계 0개 (`ghost_node_audit.py`와 같은 조건) | warn |

## 스키마를 바꾸는 법

코드에 새 관계/라벨을 추가했다면 `ontology/schema.yaml`에도 넣는다. 안 넣으면
`apps/api/tests/test_ontology_code_consistency.py`가 CI에서 실패한다.

- `PARENT_OF`는 **부모→자식**으로 저장된다(코드의 `_FLIPPED_REL_TYPES`). `from`이 부모 쪽이다.
- 클래스/관계/속성 이름은 `[A-Za-z_][A-Za-z0-9_]*`만 허용한다(Cypher에 직접 들어가므로 로더가 검증).
- 제약 종류: `required_property`, `required_relation`(`direction: out|in`), `rel_property_in`.

## 이 감사가 하지 않는 것

- 위반 데이터를 고치거나 삭제하지 않는다(유령 노드 삭제는 `ghost_node_audit.py --execute`).
- RCA 관계, SKOS 위계, 설명 가능성(근거 경로) 규칙은 범위 밖이다(별도 sub-project).
```

- [ ] **Step 2: 전체 신규 테스트와 인접 그래프 테스트 실행**

Run: `cd /home/citec/dev/citec-kb/apps/api && ../../.venv/bin/python -m pytest tests/test_ontology_loader.py tests/test_ontology_code_consistency.py tests/test_ontology_validator.py tests/test_ontology_report.py tests/test_ontology_audit_cli.py tests/test_ontology_audit_db.py tests/test_graph_extract.py tests/test_graph_neo4j_client.py tests/test_graph_failure_bucket.py -q`
Expected: 실패 0 (DB 테스트 9개는 skipped)

- [ ] **Step 3: (Neo4j 접근 가능 시) 첫 기준선 생성**

Run: `cd /home/citec/dev/citec-kb && GRAPH_NEO4J_TEST_URI=<uri> GRAPH_NEO4J_TEST_PASSWORD=<pw> apps/../.venv/bin/python scripts/verify/ontology_audit.py --out artifacts/ontology_audit_baseline.json`
Expected: `규칙 N개 실행 — 위반 error X / warn Y / info Z` 와 위반 있는 규칙 목록. 종료 코드 0.
접근할 수 없으면 건너뛰고 최종 보고에 "기준선 미생성"이라고 쓴다.

- [ ] **Step 4: 기준선 분류 (사람 판단)**

`artifacts/ontology_audit_baseline.md`를 열어 위반이 있는 규칙마다 다음 중 하나로 분류해 사용자에게 보고한다. 이 결과가 다음 sub-project(enforce 대상 선정, RCA 모델링)의 입력이다.
- **스키마가 틀림** → `schema.yaml`을 고치고 Task 2 일치 테스트를 다시 돌린다(코드가 실제로 그렇게 쓰고 있는 경우).
- **데이터가 틀림** → 고치지 말고 건수와 샘플만 보고한다(데이터 정리는 이번 범위 밖).
- **감사 규칙이 틀림**(오탐) → `validator.py` 규칙과 테스트를 고친다.
`artifacts/`의 리포트는 커밋하지 않는다.

- [ ] **Step 5: 커밋**

```bash
cd /home/citec/dev/citec-kb
git add docs/ONTOLOGY_AUDIT.md
git commit -m "docs(ontology): 감사 사용법과 스키마 변경 방법

Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>"
```

---

## Self-Review (계획 작성자 점검)

**1. 스펙 커버리지**

| 스펙 | 담당 Task |
|---|---|
| 3. 포함: `schema.yaml` | Task 1 |
| 3. 포함: 로더, 검증기(읽기 전용), CLI, JSON/마크다운 | Task 1, 3, 4, 5 |
| 3. 포함: 코드-스키마 일치 테스트 | Task 2 |
| 3. 포함: ghost 감사를 `GHOST_NODE` 규칙으로 흡수, 기존 CLI 호환 유지 | Task 3(`_ghost_rule`), Task 6(동작 검증). 기존 스크립트 무수정 |
| 6. 규칙 1~5 | Task 3 (미정의/도메인레인지/키/제약/ghost) |
| 7. 리포트 형식, 샘플 상한, generation | Task 4, 5 |
| 8. 테스트 전략 5층 | 로더 Task 1, Cypher 생성 Task 3, DB Task 6, 일치 Task 2, 읽기 전용 Task 3·4·6 |
| 9. 진행 순서 1(분포 조회)~5(기준선 분류) | Task 0, 1–5, 7 |
| 11. 성공 기준 | 스키마가 모든 라벨/관계를 설명(Task 2, 7), CLI 한 번으로 리포트(Task 5), 일치 테스트(Task 2), 쓰기 없음(Task 3·4·6) |

스펙 9번의 "1단계 분포 조회로 스키마 확정"은 Task 0(선택)과 Task 7 기준선으로 나눴다. 이유는 스키마 v1이 코드에서 이미 확정 가능했고, 실제 접근 가능 여부가 환경마다 다르기 때문이다. 스펙과 다른 점은 위 "보정 사항" 표와 Task 1 Step 7에서 스펙 문서에 반영한다.

**2. 플레이스홀더 점검:** TBD/TODO 없음. `<uri>`, `<pw>`, `<scratch-uri>`는 사용자가 채우는 접속 정보다.

**3. 타입·이름 일관성:** `Schema.declared_labels()/declared_relations()`, `RelationDef.from_labels/to_labels`, `Constraint.class_name/property/relation/direction/values`, `Rule(id, severity, count_query, sample_query, params)`, `RuleResult(id, severity, count, samples, error)`, `build_rules`, `run_rules(driver, rules, *, sample_limit, timeout_s)`, `read_generation`, `build_report(results, *, schema_version, graph_generation, checked_at)`, `render_markdown` — Task 1~5의 정의와 테스트·CLI 사용처가 일치한다.
