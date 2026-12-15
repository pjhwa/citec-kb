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
