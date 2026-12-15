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
        "DOMAIN_RANGE:IN_DOMAIN", "DOMAIN_RANGE:BROADER",
        "MISSING_KEY:Domain", "DUPLICATE_KEY:Domain", "BROADER_CYCLE",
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
    assert by["C-DOC-SOURCE-TYPE"].severity == "info"
    assert "n.source_type IS NULL" in by["C-DOC-SOURCE-TYPE"].count_query
    assert by["C-REL-TAG"].params == {"values": ["EXTRACTED", "INFERRED", "CONFIRMED"]}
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
    def __init__(self, driver, index=0):
        self._driver = driver
        self._index = index

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self._index in self._driver.fail_exit_on:
            raise ConnectionError("session close failed")
        return False

    def run(self, query, params=None, **kwargs):
        self._driver.raw.append(query)
        text = getattr(query, "text", query)
        self._driver.queries.append(text)
        self._driver.params.append(dict(params or {}))
        return _Result(self._driver.responder(text, params or {}))


class _FakeDriver:
    def __init__(self, responder):
        self.responder = responder
        self.queries = []
        self.params = []
        self.access_modes = []
        self.raw = []
        self.fail_exit_on = set()  # 0부터 센 세션 순번

    def session(self, **kwargs):
        self.access_modes.append(kwargs.get("default_access_mode"))
        return _Session(self, len(self.access_modes) - 1)


def test_run_rules_fetches_samples_only_when_count_positive(rules):
    counts = {r.count_query: 0 for r in rules}
    target = _by_id(rules)["DOMAIN_RANGE:HAS_COMPONENT"]
    counts[target.count_query] = 3
    sample_queries = {r.sample_query for r in rules}

    def responder(text, params):
        if text in counts:
            return [{"c": counts[text]}]
        assert text == target.sample_query
        return [{"src": "a", "dst": "b"}, {"src": "c", "dst": "d"}, {"src": "e", "dst": "f"}]

    driver = _FakeDriver(responder)
    results = {r.id: r for r in run_rules(driver, rules, sample_limit=5)}

    assert results["DOMAIN_RANGE:HAS_COMPONENT"].count == 3
    assert results["DOMAIN_RANGE:HAS_COMPONENT"].samples == [
        {"src": "a", "dst": "b"}, {"src": "c", "dst": "d"}, {"src": "e", "dst": "f"},
    ]
    assert results["DOMAIN_RANGE:HAS_COMPONENT"].severity == target.severity
    assert results["UNDECLARED_LABEL"].count == 0
    assert results["UNDECLARED_LABEL"].samples == []
    assert results["UNDECLARED_LABEL"].error is None
    # count 쿼리 N개 + 위반 1건의 sample 쿼리 1개, sample은 count 직후에 실행된다
    assert len(driver.queries) == len(rules) + 1
    assert driver.queries.count(target.sample_query) == 1
    assert [q for q in driver.queries if q in sample_queries] == [target.sample_query]
    assert driver.access_modes == ["READ"] * len(rules)  # 규칙마다 READ 세션 하나


def test_run_rules_passes_limit_and_rule_params(rules, schema):
    seen = {}

    def responder(text, params):
        seen[text] = params
        return [{"c": 1}] if "AS c" in text else [{"x": 1}]

    run_rules(_FakeDriver(responder), rules, sample_limit=7)
    by = _by_id(rules)
    label = by["UNDECLARED_LABEL"]
    assert seen[label.count_query]["limit"] == 7
    assert seen[label.sample_query]["limit"] == 7
    assert seen[label.sample_query]["declared"] == schema.declared_labels()
    dr = by["DOMAIN_RANGE:HAS_COMPONENT"]
    assert seen[dr.sample_query]["from_labels"] == dr.params["from_labels"]
    assert seen[dr.sample_query]["to_labels"] == dr.params["to_labels"]


def test_run_rules_default_sample_limit_is_20(rules):
    driver = _FakeDriver(lambda text, params: [{"c": 1}])
    run_rules(driver, rules)
    assert driver.params and all(p["limit"] == 20 for p in driver.params)


def test_run_rules_count_query_without_row_means_zero(rules):
    driver = _FakeDriver(lambda text, params: [])
    results = run_rules(driver, rules)
    assert all(r.count == 0 and r.error is None and r.samples == [] for r in results)
    assert len(driver.queries) == len(rules)


def test_run_rules_session_close_failure_is_isolated_per_rule(rules):
    driver = _FakeDriver(lambda text, params: [{"c": 0}])
    driver.fail_exit_on = {2}
    out = run_rules(driver, rules)
    assert [r.id for r in out] == [r.id for r in rules]
    assert out[2].error == "ConnectionError: session close failed"
    assert out[2].count == 0 and out[2].severity == rules[2].severity
    assert all(r.error is None for i, r in enumerate(out) if i != 2)
    assert driver.access_modes == ["READ"] * len(rules)


def test_run_rules_wraps_every_query_with_server_side_timeout(rules, monkeypatch):
    import sys
    import types

    class FakeQuery:
        def __init__(self, text, timeout=None):
            self.text, self.timeout = text, timeout

    fake = types.ModuleType("neo4j")
    fake.Query = FakeQuery
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    target = _by_id(rules)["C-REL-TAG"]

    driver = _FakeDriver(lambda text, params: (
        [{"c": 2}] if "AS c" in text else [{"x": 1}]))
    run_rules(driver, [target], timeout_s=7.5)
    assert len(driver.raw) == 2
    assert all(isinstance(q, FakeQuery) and q.timeout == 7.5 for q in driver.raw)
    assert [q.text for q in driver.raw] == [target.count_query, target.sample_query]


def test_run_rules_zero_sample_limit_runs_no_sample_query(rules):
    driver = _FakeDriver(lambda text, params: [{"c": 4}])
    results = run_rules(driver, rules, sample_limit=0)
    assert driver.queries == [r.count_query for r in rules]
    assert all(r.count == 4 and r.samples == [] and r.error is None for r in results)


def test_run_rules_isolates_a_failing_rule(rules):
    bad = _by_id(rules)["GHOST_NODE"]

    def responder(text, params):
        if text == bad.count_query:
            raise RuntimeError("boom")
        return [{"c": 0}]

    driver = _FakeDriver(responder)
    out = run_rules(driver, rules)
    results = {r.id: r for r in out}
    assert [r.id for r in out] == [r.id for r in rules]  # 순서 유지, 하나도 빠지지 않음
    assert results["GHOST_NODE"].error == "RuntimeError: boom"
    assert results["GHOST_NODE"].count == 0
    assert results["GHOST_NODE"].samples == []
    assert results["GHOST_NODE"].severity == bad.severity
    assert results["UNDECLARED_REL"].error is None
    assert len(driver.queries) == len(rules)  # 실패 뒤에도 나머지가 모두 실행됐다


def test_run_rules_failing_sample_query_is_reported_with_zero_count(rules):
    target = _by_id(rules)["C-REL-TAG"]

    def responder(text, params):
        if text == target.sample_query:
            raise ValueError("bad sample")
        return [{"c": 2 if text == target.count_query else 0}]

    results = {r.id: r for r in run_rules(_FakeDriver(responder), rules)}
    assert results["C-REL-TAG"].error == "ValueError: bad sample"
    assert results["C-REL-TAG"].count == 0


def test_run_rules_refuses_a_write_query_before_running_anything(rules):
    bad = Rule(id="BAD", severity="warn", count_query="MATCH (n) DETACH DELETE n",
               sample_query="MATCH (n) RETURN n LIMIT $limit")
    driver = _FakeDriver(lambda text, params: [{"c": 0}])
    with pytest.raises(ValueError, match="write keyword"):
        run_rules(driver, [*rules, bad])  # 유효한 규칙이 앞에 있어도 아무것도 실행 안 함
    assert driver.queries == []
    assert driver.access_modes == []  # 세션도 열리지 않았다

    bad_sample = Rule(id="BAD2", severity="warn", count_query="MATCH (n) RETURN count(n) AS c",
                      sample_query="MATCH (n) SET n.a = 1 RETURN n LIMIT $limit")
    with pytest.raises(ValueError, match="write keyword"):
        run_rules(driver, [bad_sample])
    assert driver.queries == []


def test_wrap_falls_back_to_plain_text_without_neo4j_driver(monkeypatch):
    import sys

    from app.ontology import validator

    monkeypatch.setitem(sys.modules, "neo4j", None)  # import neo4j -> ImportError
    assert validator._wrap("MATCH (n) RETURN n", 5.0) == "MATCH (n) RETURN n"


def test_wrap_adds_server_side_timeout_when_driver_present(monkeypatch):
    import sys
    import types

    from app.ontology import validator

    class FakeQuery:
        def __init__(self, text, timeout=None):
            self.text, self.timeout = text, timeout

    fake = types.ModuleType("neo4j")
    fake.Query = FakeQuery
    monkeypatch.setitem(sys.modules, "neo4j", fake)
    wrapped = validator._wrap("MATCH (n) RETURN n", 5.0)
    assert (wrapped.text, wrapped.timeout) == ("MATCH (n) RETURN n", 5.0)


def test_read_generation():
    driver = _FakeDriver(lambda text, params: [{"v": "gen-42"}])
    assert read_generation(driver) == "gen-42"
    assert driver.access_modes == ["READ"]
    assert "GraphMeta" in driver.queries[0] and "'generation'" in driver.queries[0]
    assert read_generation(_FakeDriver(lambda text, params: [])) is None


def test_broader_cycle_rule_structure(rules):
    rule = _by_id(rules)["BROADER_CYCLE"]
    assert rule.severity == "error"
    assert rule.params == {}
    assert rule.count_query == (
        "MATCH (n:Component)-[:BROADER*1..20]->(n) RETURN count(DISTINCT n) AS c"
    )
    assert rule.sample_query == (
        "MATCH (n:Component)-[:BROADER*1..20]->(n) "
        "RETURN DISTINCT coalesce(n.id, n.canonical_name, n.external_id, n.key) AS id "
        "ORDER BY id LIMIT $limit"
    )
    assert_read_only(rule.count_query)
    assert_read_only(rule.sample_query)


def test_broader_cycle_rule_is_skipped_when_schema_has_no_broader():
    schema = parse_schema({
        "version": 1, "classes": {"Component": {"key": "canonical_name"}},
        "relations": {}, "constraints": [],
    })
    assert "BROADER_CYCLE" not in [r.id for r in build_rules(schema)]
