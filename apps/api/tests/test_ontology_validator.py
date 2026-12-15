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
        "MATCH (n) FOREACH (x IN [1] | n.a)",  # FOREACH가 유일한 키워드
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


def test_undeclared_polarity(rules):
    by = _by_id(rules)
    assert "WHERE any(l IN labels(n) WHERE NOT l IN $declared)" in by["UNDECLARED_LABEL"].count_query
    assert "MATCH ()-[r]->() WHERE NOT type(r) IN $declared" in by["UNDECLARED_REL"].count_query
    assert "WHERE NOT type(r) IN $declared" in by["UNDECLARED_REL"].sample_query


def test_domain_range_structure(rules):
    for rid in ("DOMAIN_RANGE:PARENT_OF", "DOMAIN_RANGE:SIMILAR_TO"):
        r = _by_id(rules)[rid]
        for q in (r.count_query, r.sample_query):
            assert ("WHERE NOT (any(l IN labels(a) WHERE l IN $from_labels) "
                    "AND any(l IN labels(b) WHERE l IN $to_labels))") in q
        assert r.severity == "warn"
    r = _by_id(rules)["DOMAIN_RANGE:HAS_COMPONENT"]
    assert r.params == {"from_labels": ["Document"], "to_labels": ["Component"]}  # asymmetric: catches a swap


def test_duplicate_and_missing_key_structure(rules):
    d = _by_id(rules)["DUPLICATE_KEY:Document"]
    assert "WHERE n.id IS NOT NULL" in d.count_query
    assert "WHERE occurrences > 1 RETURN count(k) AS c" in d.count_query
    assert d.severity == "error"
    m = _by_id(rules)["MISSING_KEY:Document"]
    assert m.severity == "warn"
    assert "MATCH (n:Document) WHERE n.id IS NULL" in m.sample_query


def test_ghost_sample_and_count_share_predicate(rules):
    g = _by_id(rules)["GHOST_NODE"]
    for q in (g.count_query, g.sample_query):
        assert "d.source_type IS NULL AND labels(d) = ['Document']" in q
        assert "OPTIONAL MATCH (d)-[r]-()" in q  # undirected, as in scripts/verify/ghost_node_audit.py
        assert "WHERE degree = 0" in q
    assert g.severity == "warn"


@pytest.mark.parametrize("kind", ["required_property", "required_relation", "rel_property_in"])
def test_constraint_severity_is_taken_from_schema(kind):
    spec = {
        "required_property": {"class": "Document", "property": "p"},
        "required_relation": {"class": "Document", "relation": "HAS_COMPONENT"},
        "rel_property_in": {"property": "tag", "values": ["A"]},
    }[kind]
    schema = parse_schema({
        "version": 1,
        "classes": {"Document": {"key": "id"}, "Component": {"key": "canonical_name"}},
        "relations": {"HAS_COMPONENT": {"from": ["Document"], "to": ["Component"]}},
        "constraints": [{"id": "C-X", "kind": kind, "severity": "error", **spec}],
    })
    assert _by_id(build_rules(schema))["C-X"].severity == "error"


def test_write_keyword_list_is_complete():
    from app.ontology.loader import WRITE_KEYWORDS
    assert set(WRITE_KEYWORDS) == {
        "MERGE", "CREATE", "SET", "DELETE", "DETACH", "REMOVE", "DROP", "CALL", "LOAD", "FOREACH",
    }
