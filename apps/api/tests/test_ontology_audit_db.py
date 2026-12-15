"""ontology 감사 규칙의 DB-touching 테스트.

Skipped unless GRAPH_NEO4J_TEST_URI is set -- 스크래치 Neo4j에만 쓴다, 운영/dev
공유 인스턴스는 절대 안 됨. 노드를 만들고 지운다(모든 노드에 _ontology_test 태그).
기존 데이터가 있어도 되도록 생성 전/후 건수 차이로 단언한다.
"""

from __future__ import annotations

import importlib.util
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

_ROOT = Path(__file__).resolve().parents[3]
_SCHEMA_PATH = _ROOT / "ontology" / "schema.yaml"
_GHOST_SCRIPT = _ROOT / "scripts" / "verify" / "ghost_node_audit.py"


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
    try:
        with driver.session() as s:
            s.run(cypher, tag=tag, **params).consume()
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


def _graph_totals(driver) -> tuple[int, int]:
    with driver.session(default_access_mode="READ") as s:
        nodes = s.run("MATCH (n) RETURN count(n) AS c").single()["c"]
        rels = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
    return nodes, rels


def test_undeclared_label_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "UNDECLARED_LABEL")
    with _created(driver, "CREATE (:OntologyTestWeird {_ontology_test: $tag})"):
        assert _count(driver, schema, "UNDECLARED_LABEL") == before + 1
    assert _count(driver, schema, "UNDECLARED_LABEL") == before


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
    assert _count(driver, schema, "UNDECLARED_REL") == before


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
    assert _count(driver, schema, "DOMAIN_RANGE:HAS_COMPONENT") == before
    # 올바른 방향(Document -> Component)은 건수를 늘리지 않는다.
    with _created(
        driver,
        "CREATE (:Document {id: $d, source_type: 'x', _ontology_test: $tag})"
        "-[:HAS_COMPONENT {tag: 'EXTRACTED'}]->"
        "(:Component {canonical_name: $c, _ontology_test: $tag})",
        c=uuid.uuid4().hex, d=uuid.uuid4().hex,
    ):
        assert _count(driver, schema, "DOMAIN_RANGE:HAS_COMPONENT") == before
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
    assert _count(driver, schema, "DOMAIN_RANGE:PARENT_OF") == before


def test_missing_key_is_detected(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _count(driver, schema, "MISSING_KEY:Component")
    with _created(driver, "CREATE (:Component {_ontology_test: $tag})"):
        assert _count(driver, schema, "MISSING_KEY:Component") == before + 1
    assert _count(driver, schema, "MISSING_KEY:Component") == before


def test_duplicate_key_is_detected(driver):
    from neo4j.exceptions import ConstraintError

    schema = load_schema(_SCHEMA_PATH)
    rule_id = "DUPLICATE_KEY:Component"
    before = _count(driver, schema, rule_id)
    key = uuid.uuid4().hex
    try:
        with _created(
            driver,
            "CREATE (:Component {canonical_name: $k, _ontology_test: $tag}), "
            "(:Component {canonical_name: $k, _ontology_test: $tag})",
            k=key,
        ):
            assert _count(driver, schema, rule_id) == before + 1
    except ConstraintError:
        pytest.skip("unique constraint prevents duplicates")
    assert _count(driver, schema, rule_id) == before


def test_duplicate_key_is_detected_with_unconstrained_label(driver):
    """실제 클래스에는 고유 제약이 걸려 있어 중복을 만들 수 없을 수 있다. 제약이 없는
    일회용 라벨을 합성 스키마로 선언해 DUPLICATE_KEY 로직 자체를 확실히 검증한다."""
    schema = parse_schema({
        "version": 1,
        "classes": {"OntologyTestDup": {"key": "k"}},
        "relations": {},
        "constraints": [],
    })
    rule_id = "DUPLICATE_KEY:OntologyTestDup"
    before = _count(driver, schema, rule_id)
    key = uuid.uuid4().hex
    with _created(
        driver,
        "CREATE (:OntologyTestDup {k: $k, _ontology_test: $tag}), "
        "(:OntologyTestDup {k: $k, _ontology_test: $tag}), "
        "(:OntologyTestDup {k: $other, _ontology_test: $tag})",
        k=key, other=uuid.uuid4().hex,
    ):
        # count는 중복된 키 값의 개수(distinct)다: 중복 1쌍 = 1, 유일 키는 세지 않는다.
        assert _count(driver, schema, rule_id) == before + 1
    assert _count(driver, schema, rule_id) == before


def _load_ghost_audit_module():
    spec = importlib.util.spec_from_file_location("ghost_node_audit", _GHOST_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_ghost_rule_matches_ghost_node_audit_script(driver):
    """GHOST_NODE 규칙과 ghost_node_audit.py의 판정이 갈라지면 실패한다(드리프트 가드)."""
    schema = load_schema(_SCHEMA_PATH)
    ghost_mod = _load_ghost_audit_module()

    def parity() -> tuple[int, int]:
        return _count(driver, schema, "GHOST_NODE"), ghost_mod._audit(driver)["would_delete_count"]

    rule_before, script_before = parity()
    assert rule_before == script_before
    with _created(driver, "CREATE (:Document {id: $d, _ontology_test: $tag})", d=uuid.uuid4().hex):
        rule_with, script_with = parity()
        assert rule_with == script_with
        assert rule_with == rule_before + 1
    rule_after, script_after = parity()
    assert rule_after == script_after == rule_before


def test_audit_run_leaves_the_graph_unchanged(driver):
    schema = load_schema(_SCHEMA_PATH)
    before = _graph_totals(driver)
    results = run_rules(driver, build_rules(schema), sample_limit=5)
    assert all(r.error is None for r in results), [r.error for r in results if r.error]
    assert _graph_totals(driver) == before
