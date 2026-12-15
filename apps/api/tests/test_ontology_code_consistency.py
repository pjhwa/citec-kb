"""코드(app/graph/*.py)가 쓰는 라벨·관계가 ontology/schema.yaml에 선언돼 있는지 강제한다.

import 없이 ast로만 읽으므로 neo4j/sqlalchemy가 없는 CI에서도 돈다. 새 관계를
코드에 추가하고 스키마에 안 넣으면 여기서 실패한다.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from app.ontology.loader import load_schema

_REPO = Path(__file__).resolve().parents[3]
_GRAPH_DIR = _REPO / "apps" / "api" / "app" / "graph"
_SCHEMA = _REPO / "ontology" / "schema.yaml"

# 현재 코드가 내보내는 (출발 라벨, 관계, 타깃 라벨) 전체. 바뀌면 의도된 변경인지 확인하고 갱신한다.
EXPECTED_TRIPLES: set[tuple[str, str, str]] = {
    ("Document", "HAS_COMPONENT", "Component"),
    ("Document", "MENTIONS_ENTITY", "BusinessEntity"),
    ("Document", "PARENT_OF", "Document"),
    ("Document", "PARENT_OF", "UnresolvedPage"),
    ("Document", "REFERENCES", "Document"),
    ("FailureBucket", "HAS_EVIDENCE", "Document"),
    ("FailureBucket", "REFERENCES", "Document"),
    ("FailureBucket", "SIMILAR_TO", "FailureBucket"),
}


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


# Edge를 만드는 파일 -> 그 파일이 만드는 모든 Edge의 출발(source) 라벨.
_EMITTER_SOURCE_LABEL = {
    "extract.py": "Document",
    "failure_bucket.py": "FailureBucket",
}
_EDGE_FIELDS = ("rel_type", "target_label")  # dataclass 필드 순서 앞 두 개


class UnresolvableEdge(AssertionError):
    pass


def _edge_calls(source: str, filename: str = "<src>") -> list[tuple[str, str, int]]:
    """source의 모든 Edge(...) 호출에서 (rel_type, target_label, lineno)를 뽑는다.

    위치 인자 0/1과 키워드 인자를 모두 지원한다. 두 값이 문자열 상수로 해석되지
    않는 호출은 조용히 건너뛰지 않고 UnresolvableEdge로 실패한다.
    """
    out: list[tuple[str, str, int]] = []
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "Edge"
        ):
            continue
        vals: dict[str, ast.expr] = {}
        for i, arg in enumerate(node.args[: len(_EDGE_FIELDS)]):
            vals[_EDGE_FIELDS[i]] = arg
        for k in node.keywords:
            if k.arg in _EDGE_FIELDS:
                vals[k.arg] = k.value
        resolved = []
        for field in _EDGE_FIELDS:
            v = vals.get(field)
            if not (isinstance(v, ast.Constant) and isinstance(v.value, str)):
                raise UnresolvableEdge(
                    f"{filename}:{node.lineno}: Edge() {field} is not a string constant"
                )
            resolved.append(v.value)
        out.append((resolved[0], resolved[1], node.lineno))
    return out


def _edge_triples() -> tuple[set[tuple[str, str, str]], int]:
    """(source_label, rel_type, target_label) 집합과 본 Edge 호출 수. 새 emitter 파일은 실패."""
    emitters = set()
    triples: set[tuple[str, str, str]] = set()
    calls = 0
    for path in sorted(_GRAPH_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        found = _edge_calls(text, path.name)
        if not found:
            continue
        emitters.add(path.name)
        assert path.name in _EMITTER_SOURCE_LABEL, (
            f"{path.name} emits Edge() but has no source label in _EMITTER_SOURCE_LABEL"
        )
        calls += len(found)
        for rel, target, _ in found:
            triples.add((_EMITTER_SOURCE_LABEL[path.name], rel, target))
    assert emitters == set(_EMITTER_SOURCE_LABEL), (
        f"emitter files {sorted(emitters)} != {sorted(_EMITTER_SOURCE_LABEL)}"
    )
    return triples, calls


def _check_triple(schema, flipped: set[str], source: str, rel: str, target: str) -> None:
    assert rel in schema.relations, f"relation {rel} emitted by code but not in schema"
    for label in (source, target):
        assert label in schema.classes, f"label {label} not in schema"
    rel_def = schema.relations[rel]
    # 뒤집혀 저장되는 관계는 (target)-[rel]->(source) 로 저장되므로 from/to가 바뀐다.
    from_ok, to_ok = (
        (rel_def.to_labels, rel_def.from_labels) if rel in flipped
        else (rel_def.from_labels, rel_def.to_labels)
    )
    assert source in from_ok and target in to_ok, (
        f"({source})-[{rel}]->({target}){' flipped' if rel in flipped else ''}: "
        f"schema from={rel_def.from_labels} to={rel_def.to_labels}"
    )


def test_ast_actually_finds_edges():
    triples, calls = _edge_triples()
    # 해석된 호출 수가 원시 Edge Call 노드 수와 같아야 한다(누락 방지).
    raw = sum(
        isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "Edge"
        for f in _EMITTER_SOURCE_LABEL
        for n in ast.walk(ast.parse((_GRAPH_DIR / f).read_text(encoding="utf-8")))
    )
    assert calls == raw > 0
    assert triples == EXPECTED_TRIPLES


def test_every_emitted_triple_is_declared(schema):
    flipped = set(_module_literal(_parse("neo4j_client.py"), "_FLIPPED_REL_TYPES"))
    triples, _ = _edge_triples()
    for source, rel, target in sorted(triples):
        _check_triple(schema, flipped, source, rel, target)


# --- 합성 소스로 검사기가 드리프트를 잡는지 확인(파일 쓰기 없음) ---


def test_positional_edge_is_resolved():
    assert _edge_calls('Edge("REFERENCES", "Document", "id", t, "EXTRACTED")') == [
        ("REFERENCES", "Document", 1)
    ]


def test_positional_edge_with_undeclared_relation_is_caught(schema):
    (rel, target, _), = _edge_calls('Edge("NOPE", "Document", "id", t, "X")')
    with pytest.raises(AssertionError, match="not in schema"):
        _check_triple(schema, set(), "Document", rel, target)


def test_wrong_source_label_is_caught(schema):
    # HAS_COMPONENT는 Document에서만 출발한다.
    with pytest.raises(AssertionError, match="HAS_COMPONENT"):
        _check_triple(schema, set(), "FailureBucket", "HAS_COMPONENT", "Component")


@pytest.mark.parametrize(
    "src",
    [
        "Edge(rel, 'Document', 'id', t, 'X')",
        "Edge(rel_type=f'{x}', target_label='Document')",
        "Edge(rel_type='REFERENCES')",
        "Edge()",
    ],
)
def test_unresolvable_edge_fails_loudly(src):
    with pytest.raises(UnresolvableEdge, match=r"<src>:1"):
        _edge_calls(src)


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


# --- 스키마 v2: 투영기(app/ontology_review/projector.py)가 쓰는 라벨·관계 ---

_PROJECTOR = _REPO / "apps" / "api" / "app" / "ontology_review" / "projector.py"
_LABEL_RE = re.compile(r"\(\s*\w*\s*:\s*([A-Za-z_][A-Za-z0-9_]*)")
_REL_RE = re.compile(r"\[\s*\w*\s*:\s*([A-Za-z_][A-Za-z0-9_]*(?:\s*\|\s*[A-Za-z_][A-Za-z0-9_]*)*)")


def _cypher_strings(source: str) -> list[str]:
    """모듈의 모든 문자열 상수(독스트링 제외) 중 Cypher 키워드가 든 것."""
    tree = ast.parse(source)
    doc_ids = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef)) and ast.get_docstring(node):
            doc_ids.add(id(node.body[0].value))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in doc_ids:
            if re.search(r"\b(MATCH|MERGE|UNWIND|CREATE)\b", node.value):
                out.append(node.value)
    return out


def _labels_and_rels(strings: list[str]) -> tuple[set[str], set[str]]:
    labels: set[str] = set()
    rels: set[str] = set()
    for text in strings:
        labels.update(_LABEL_RE.findall(text))
        for group in _REL_RE.findall(text):
            rels.update(part.strip() for part in group.split("|"))
    return labels, rels


def test_projector_cypher_scan_actually_finds_things():
    labels, rels = _labels_and_rels(_cypher_strings(_PROJECTOR.read_text(encoding="utf-8")))
    # 빈 결과로 통과하는 거짓 음성을 막는다: 투영기는 정확히 이 라벨·관계를 쓴다.
    assert labels == {"Component", "Domain"}
    assert rels == {"IN_DOMAIN", "BROADER"}


def test_projector_labels_and_relations_are_declared(schema):
    labels, rels = _labels_and_rels(_cypher_strings(_PROJECTOR.read_text(encoding="utf-8")))
    assert labels and rels
    for label in labels:
        assert label in schema.classes, f"projector uses undeclared label {label}"
    for rel in rels:
        assert rel in schema.relations, f"projector uses undeclared relation {rel}"


def test_projector_cypher_has_no_interpolated_data():
    tree = ast.parse(_PROJECTOR.read_text(encoding="utf-8"))
    kw = re.compile(r"\b(MATCH|MERGE|UNWIND|CREATE|DELETE|RETURN|WHERE)\b")
    fstrings = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.JoinedStr)
        and any(isinstance(v, ast.Constant) and kw.search(str(v.value)) for v in n.values)
    ]
    assert not fstrings, "projector must not build Cypher with f-strings (all values are query parameters)"
    assert not [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("format", "replace")
        and isinstance(n.func.value, ast.Constant) and isinstance(n.func.value.value, str)
        and re.search(r"\bMATCH\b", n.func.value.value)
    ]


def test_scan_helpers_catch_a_synthetic_undeclared_name(schema):
    labels, rels = _labels_and_rels(["MATCH (a:Component)-[r:NOPE_REL {tag:'X'}]->(b:Ghost) RETURN r"])
    assert labels == {"Component", "Ghost"} and rels == {"NOPE_REL"}
    assert "Ghost" not in schema.classes and "NOPE_REL" not in schema.relations


def test_schema_v2_declares_projection_vocabulary(schema):
    assert schema.version == 2
    assert schema.classes["Domain"].key == "key"
    assert schema.relations["IN_DOMAIN"].from_labels == ("Component",)
    assert schema.relations["IN_DOMAIN"].to_labels == ("Domain",)
    assert schema.relations["BROADER"].from_labels == ("Component",)
    assert schema.relations["BROADER"].to_labels == ("Component",)
    (tag,) = [c for c in schema.constraints if c.id == "C-REL-TAG"]
    assert tuple(tag.values) == ("EXTRACTED", "INFERRED", "CONFIRMED")


def test_domain_has_a_unique_constraint():
    constraints = _module_literal(_parse("neo4j_client.py"), "_CONSTRAINTS")
    assert ("Domain", "key") in constraints


def test_no_sync_path_owns_the_projected_relations():
    """sync가 지우는 관계(소유 목록)에 IN_DOMAIN/BROADER가 들어가면 재sync가 투영 결과를 지운다."""
    tree = _parse("neo4j_client.py")
    for var in ("_DOCUMENT_OWNED_OUTGOING", "_DOCUMENT_OWNED_INCOMING", "_BUCKET_OWNED_OUTGOING"):
        owned = set(_module_literal(tree, var))
        assert owned, var
        assert not owned & {"IN_DOMAIN", "BROADER"}, f"{var} would let a sync delete projected edges"


def test_graph_code_has_no_unscoped_relationship_delete():
    """app/graph의 DELETE는 소유 관계 교체(_replace_owned_edges_tx)와 레거시 PARENT_OF 정리뿐이어야 한다."""
    deleters = {}
    for path in sorted(_GRAPH_DIR.glob("*.py")):
        n = len(re.findall(r"\bDELETE\b", path.read_text(encoding="utf-8")))
        if n:
            deleters[path.name] = n
    assert set(deleters) == {"neo4j_client.py"}, deleters
