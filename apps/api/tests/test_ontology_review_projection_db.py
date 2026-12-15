"""Ontology projection (Postgres confirmed state -> Neo4j) against the SCRATCH Neo4j + scratch Postgres.

Skipped unless both GRAPH_NEO4J_TEST_URI (scratch Neo4j only, never the dev/prod instance) and
CONFLUENCE_SYNC_TEST_DATABASE_URL are set. Every node the tests create carries `_ontology_test`;
Domain nodes the projector MERGEs are removed again (only the ones that did not exist before the
test), and each test asserts that global node/relationship counts are unchanged afterwards.
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace

import pytest

_NEO4J_URI = os.environ.get("GRAPH_NEO4J_TEST_URI")
_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(
    not (_NEO4J_URI and _DSN), reason="needs scratch Neo4j (GRAPH_NEO4J_TEST_URI) and scratch DB"
)

from sqlalchemy import text  # noqa: E402

from app.graph.sync_cli import _ADVISORY_LOCK_KEY  # noqa: E402
from app.ontology_review import projector as proj  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402

_SCHEMA = None


@pytest.fixture(scope="module")
def driver():
    neo4j = pytest.importorskip("neo4j")
    assert "8579" not in _NEO4J_URI, "never run against the dev Neo4j"
    d = neo4j.GraphDatabase.driver(
        _NEO4J_URI,
        auth=(os.environ.get("GRAPH_NEO4J_TEST_USER", "neo4j"),
              os.environ.get("GRAPH_NEO4J_TEST_PASSWORD", "citecgraph")),
    )
    with d.session() as s:
        before = {r["name"] for r in s.run("SHOW CONSTRAINTS YIELD name, labelsOrTypes WHERE 'Domain' IN labelsOrTypes RETURN name")}
    yield d
    with d.session() as s:  # drop the Domain constraint only if this module created it
        after = {r["name"] for r in s.run("SHOW CONSTRAINTS YIELD name, labelsOrTypes WHERE 'Domain' IN labelsOrTypes RETURN name")}
        for name in after - before:
            s.run(f"DROP CONSTRAINT `{name}` IF EXISTS").consume()  # name read back from the server
    d.close()


def _totals(driver) -> tuple[int, int]:
    with driver.session(default_access_mode="READ") as s:
        return (s.run("MATCH (n) RETURN count(n) AS c").single()["c"],
                s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"])


class Graph:
    def __init__(self, driver):
        self.driver = driver
        self.tag = uuid.uuid4().hex
        self.p = f"ZT_{self.tag[:8]}_"

    def n(self, name: str) -> str:
        return self.p + name

    def comp(self, *names: str) -> None:
        with self.driver.session() as s:
            for name in names:
                s.run("MERGE (c:Component {canonical_name: $n}) SET c._ontology_test = $tag",
                      n=self.n(name), tag=self.tag).consume()

    def run(self, cypher: str, **params):
        with self.driver.session() as s:
            return [r.data() for r in s.run(cypher, tag=self.tag, **params)]

    def confirmed(self) -> set[tuple[str, str, str]]:
        """(rel, child-without-prefix, target-without-prefix) of CONFIRMED projection edges of this test."""
        rows = self.run(
            "MATCH (a:Component {_ontology_test: $tag})-[r:IN_DOMAIN|BROADER]->(b) WHERE r.tag = 'CONFIRMED' "
            "RETURN type(r) AS rel, a.canonical_name AS a, coalesce(b.canonical_name, b.key) AS b"
        )
        return {(r["rel"], r["a"].removeprefix(self.p), r["b"].removeprefix(self.p)) for r in rows}

    def rel_snapshot(self) -> list:
        return sorted(
            (r["rel"], r["a"], r["b"], sorted(r["props"].items())) for r in self.run(
                "MATCH (a {_ontology_test: $tag})-[r]->(b) "
                "RETURN type(r) AS rel, a.canonical_name AS a, coalesce(b.canonical_name, b.key, b.id) AS b, "
                "properties(r) AS props"
            )
        )


@pytest.fixture()
def g(driver):
    nodes0, rels0 = _totals(driver)
    with driver.session() as s:
        domains0 = {r["k"] for r in s.run("MATCH (d:Domain) RETURN d.key AS k")}
        leftovers = s.run("MATCH (n) WHERE n._ontology_test IS NOT NULL RETURN count(n) AS c").single()["c"]
    assert leftovers == 0, "leftover _ontology_test nodes in scratch graph"
    graph = Graph(driver)
    try:
        yield graph
    finally:
        with driver.session() as s:
            s.run("MATCH (n {_ontology_test: $tag}) DETACH DELETE n", tag=graph.tag).consume()
            s.run("MATCH (d:Domain) WHERE NOT d.key IN $keep DETACH DELETE d", keep=sorted(domains0)).consume()
    assert _totals(driver) == (nodes0, rels0), "scratch graph global counts changed"


@pytest.fixture(autouse=True)
def pg_clean():
    from app.db.session import session_scope

    def _c():
        with session_scope() as s:
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical LIKE 'ZT\\_%'"))
            s.execute(text("DELETE FROM ontology_domains WHERE key LIKE 'ZZ\\_TEST\\_%'"))

    _c()
    yield
    _c()


@pytest.fixture()
def enabled(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=True))


@pytest.fixture()
def disabled(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=False))


# ----------------------------------------------------------------- PG seeding helpers

def _mk(g: Graph, kind: str, subject: str, value: str, *, domain: str = "Database", status: str = "confirmed") -> str:
    from app.db.session import session_scope

    pid = uuid.uuid4().hex
    with session_scope() as s:
        s.execute(
            text("INSERT INTO ontology_proposals (id, kind, subject, value, domain_key, status, proposer_kind, fingerprint) "
                 "VALUES (:i, :k, :s, :v, :d, :st, 'rule', :fp)"),
            {"i": pid, "k": kind, "s": g.n(subject), "v": value if kind == "component_domain" else g.n(value),
             "d": domain, "st": status, "fp": "f" * 64},
        )
    return pid


def _lex(g: Graph, *names: str) -> None:
    from app.db.session import session_scope

    with session_scope() as s:
        for n in names:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": g.n(n)})


def _verdict(pid, verdict="confirm", *, by="kim", **kw):
    n = svc.issue_nonce(pid, by)["nonce"]
    args = dict(final_value=None, rationale=None, decided_by=by, auth_via="anonymous", nonce=n, acted_as_admin=False)
    args.update(kw)
    return svc.record_verdict(pid, verdict, **args)


def _project(driver, **kw) -> proj.ProjectionReport:
    return proj.project(driver, **kw)


# ----------------------------------------------------------------- tests

def test_projects_confirmed_in_domain_and_broader(driver, g, enabled):
    g.comp("A", "B", "C")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    _mk(g, "component_domain", "A", "Linux", domain="Linux")  # multi-valued
    _mk(g, "component_broader", "A", "B")
    _mk(g, "component_broader", "C", "B")
    rep = _project(driver)
    assert g.confirmed() == {
        ("IN_DOMAIN", "A", "Database"), ("IN_DOMAIN", "A", "Linux"),
        ("BROADER", "A", "B"), ("BROADER", "C", "B"),
    }
    assert (rep.added, rep.removed, rep.unchanged) == (4, 0, 0)
    assert rep.skipped_lock is False and rep.skipped_missing_component == 0
    props = g.run(
        "MATCH (a:Component {canonical_name: $n})-[r:BROADER]->(b) "
        "RETURN r.tag AS tag, r.proposal_id AS pid, r.projected_at AS at, keys(r) AS keys", n=g.n("A"))
    assert len(props) == 1 and props[0]["tag"] == "CONFIRMED" and props[0]["at"]
    assert sorted(props[0]["keys"]) == ["projected_at", "proposal_id", "tag"]
    assert props[0]["pid"] is not None
    from app.db.session import session_scope
    with session_scope() as s:
        n_domains = s.execute(text("SELECT count(*) FROM ontology_domains")).scalar_one()
    assert rep.domains_merged == n_domains
    with driver.session() as s:
        row = s.run("MATCH (d:Domain {key: 'Database'}) RETURN d.label AS label, d.sort_order AS so, d.active AS act").single()
        assert row["label"] and isinstance(row["so"], int) and row["act"] is True
        assert s.run("MATCH (d:Domain) RETURN count(d) AS c").single()["c"] >= n_domains


def test_second_run_is_a_no_op(driver, g, enabled):
    g.comp("A", "B")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    _mk(g, "component_broader", "A", "B")
    _project(driver)
    snap = g.rel_snapshot()
    rep = _project(driver)
    assert (rep.added, rep.removed, rep.unchanged, rep.domains_merged) == (0, 0, 2, 0)
    assert g.rel_snapshot() == snap  # projected_at etc. untouched


@pytest.mark.parametrize("status", ["proposed", "rejected", "revoked", "superseded"])
def test_only_confirmed_is_projected(driver, g, enabled, status):
    g.comp("A", "B")
    _mk(g, "component_domain", "A", "Database", domain="Database", status=status)
    _mk(g, "component_broader", "A", "B", status=status)
    rep = _project(driver)
    assert g.confirmed() == set() and (rep.added, rep.removed, rep.unchanged) == (0, 0, 0)


def test_revoke_removes_edges(driver, g, enabled):
    g.comp("A", "B")
    _lex(g, "A", "B")
    pid = _mk(g, "component_broader", "A", "B", status="proposed")
    dom = _mk(g, "component_domain", "A", "Database", domain="Database", status="proposed")
    _verdict(pid)
    _verdict(dom)
    _project(driver)
    assert g.confirmed() == {("BROADER", "A", "B"), ("IN_DOMAIN", "A", "Database")}
    _verdict(pid, "revoke", rationale="철회")
    rep = _project(driver)
    assert g.confirmed() == {("IN_DOMAIN", "A", "Database")}
    assert (rep.added, rep.removed, rep.unchanged) == (0, 1, 1)
    assert _project(driver).removed == 0
    # components stay (never delete nodes)
    assert len(g.run("MATCH (c:Component {_ontology_test: $tag}) RETURN c")) == 2


def test_new_parent_replaces_old_parent(driver, g, enabled):
    g.comp("A", "B", "C")
    first = _mk(g, "component_broader", "A", "B", status="proposed")
    _verdict(first)
    _project(driver)
    assert g.confirmed() == {("BROADER", "A", "B")}
    second = _mk(g, "component_broader", "A", "C", status="proposed")
    assert _verdict(second)["superseded"] == [first]
    rep = _project(driver)
    assert g.confirmed() == {("BROADER", "A", "C")}  # exactly one parent
    assert (rep.added, rep.removed) == (1, 1)


def test_modified_final_value_is_projected(driver, g, enabled):
    g.comp("A", "B", "C")
    _lex(g, "A", "B", "C")
    _mk(g, "component_domain", "C", "Database", domain="Database", status="proposed")  # makes C a Database component
    pid = _mk(g, "component_broader", "A", "B", status="proposed")
    _verdict(pid, "modify", final_value=g.n("C"), rationale="더 적절")
    _project(driver)
    assert g.confirmed() == {("BROADER", "A", "C")}


def test_non_confirmed_relationships_are_never_touched(driver, g, enabled):
    g.comp("A", "B", "C")
    g.run(
        "MATCH (a:Component {canonical_name: $a}), (b:Component {canonical_name: $b}), (c:Component {canonical_name: $c}) "
        "CREATE (a)-[:BROADER {tag: 'EXTRACTED', note: 'keep'}]->(b), "
        "(a)-[:BROADER {tag: 'INFERRED'}]->(c), "
        "(a)-[:IN_DOMAIN {tag: 'EXTRACTED'}]->(:Domain {key: $dk, _ontology_test: $tag}), "
        "(:Document {id: $d, source_type: 'x', _ontology_test: $tag})-[:HAS_COMPONENT {tag: 'EXTRACTED', extractor_version: 'v', generation: 'g'}]->(a), "
        "(a)-[:CUSTOM_OTHER]->(b)",
        a=g.n("A"), b=g.n("B"), c=g.n("C"), dk=g.n("DK"), d=g.n("DOC"))
    before = g.rel_snapshot()
    assert len(before) == 5
    # nothing confirmed in PG: no CONFIRMED edges exist, so nothing may be removed
    rep = _project(driver)
    assert (rep.added, rep.removed) == (0, 0) and g.rel_snapshot() == before
    # a CONFIRMED edge between the same pair is added next to the EXTRACTED one (EXTRACTED stays byte-identical)
    pid = _mk(g, "component_broader", "A", "B")
    _project(driver)
    after = g.rel_snapshot()
    assert [r for r in after if r not in before] and set(map(str, before)) <= set(map(str, after))
    assert g.confirmed() == {("BROADER", "A", "B")}
    # revoke it again: only the CONFIRMED one disappears, the same-pair EXTRACTED edge survives
    from app.db.session import session_scope
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status='revoked' WHERE id=:i"), {"i": pid})
    rep = _project(driver, allow_large_removal=True)  # last confirmed fact: needs the override
    assert rep.removed == 1 and g.rel_snapshot() == before


def test_missing_component_is_skipped_listed_and_not_created(driver, g, enabled):
    g.comp("A")
    _mk(g, "component_domain", "GHOST", "Database", domain="Database")
    _mk(g, "component_broader", "A", "NOPARENT")
    _mk(g, "component_broader", "NOCHILD", "A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    rep = _project(driver)
    assert g.confirmed() == {("IN_DOMAIN", "A", "Database")}
    assert rep.added == 1 and rep.skipped_missing_component == 3
    assert rep.missing_components == sorted([g.n("GHOST"), g.n("NOPARENT"), g.n("NOCHILD")])
    names = [g.n("GHOST"), g.n("NOPARENT"), g.n("NOCHILD")]
    assert g.run("MATCH (c:Component) WHERE c.canonical_name IN $names RETURN c", names=names) == []


def test_dry_run_writes_nothing_and_matches_the_real_run(driver, g, enabled):
    g.comp("A", "B", "C")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    _mk(g, "component_broader", "A", "B")
    _mk(g, "component_domain", "GHOST", "Database", domain="Database")
    with driver.session() as s:
        s.run("MERGE (c:Component {canonical_name: $n}) SET c._ontology_test = $tag", n=g.n("OLD"), tag=g.tag).consume()
        s.run("MATCH (a:Component {canonical_name: $a}), (b:Component {canonical_name: $b}) "
              "CREATE (a)-[:BROADER {tag: 'CONFIRMED'}]->(b)", a=g.n("OLD"), b=g.n("C")).consume()
        totals = _totals(driver)
        domains = s.run("MATCH (d:Domain) RETURN count(d) AS c").single()["c"]
    dry = _project(driver, dry_run=True)
    assert _totals(driver) == totals and g.confirmed() == {("BROADER", "OLD", "C")}
    with driver.session() as s:
        assert s.run("MATCH (d:Domain) RETURN count(d) AS c").single()["c"] == domains
    real = _project(driver)
    for field in ("added", "removed", "unchanged", "skipped_missing_component", "domains_merged"):
        assert getattr(dry, field) == getattr(real, field), field
    assert dry.dry_run is True and real.dry_run is False
    assert (real.added, real.removed) == (2, 1)


def test_dry_run_issues_no_write_statements(driver, g, enabled):
    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    spy = _SpyDriver(driver)
    proj.project(spy, dry_run=True)
    assert spy.statements and spy.modes == {"READ"}
    assert not any(w in q.upper() for q in spy.statements for w in ("MERGE", "DELETE", "CREATE", "SET "))


def test_lock_held_by_another_connection_skips_without_writes(driver, g, enabled):
    from app.db.session import get_engine

    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    other = get_engine().connect()
    try:
        assert other.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,)).scalar()
        totals = _totals(driver)
        rep = _project(driver)
        assert rep.skipped_lock is True and (rep.added, rep.removed, rep.unchanged) == (0, 0, 0)
        assert _totals(driver) == totals and g.confirmed() == set()
        # dry-run does not need the lock
        assert _project(driver, dry_run=True).skipped_lock is False
    finally:
        other.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
        other.close()
    rep = _project(driver)
    assert rep.skipped_lock is False and rep.added == 1


def test_lock_is_released_after_success_and_after_failure(driver, g, enabled):
    from app.db.session import get_engine

    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")

    def can_lock() -> bool:
        c = get_engine().connect()
        try:
            got = c.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,)).scalar()
            if got:
                c.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
            return bool(got)
        finally:
            c.close()

    with pytest.raises(proj.ProjectionError):
        proj.project(_SpyDriver(driver, fail_on="MERGE (a)-[r:IN_DOMAIN"))
    assert can_lock() and g.confirmed() == set()
    _project(driver)
    assert can_lock() and g.confirmed() == {("IN_DOMAIN", "A", "Database")}


def test_flag_off_refuses_writes_but_allows_dry_run_and_verify(driver, g, disabled):
    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    totals = _totals(driver)
    with pytest.raises(proj.ProjectionDisabled):
        _project(driver)
    assert _totals(driver) == totals and g.confirmed() == set()
    assert _project(driver, dry_run=True).added == 1
    v = proj.verify(driver)
    assert v.ok is False and v.missing_in_graph == [("IN_DOMAIN", g.n("A"), "Database")]


def test_verify_reports_missing_and_extra_edges(driver, g, enabled):
    g.comp("A", "B", "C")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    _mk(g, "component_broader", "A", "B")
    v = proj.verify(driver)
    assert v.ok is False and v.extra_in_graph == []
    assert sorted(v.missing_in_graph) == sorted([("IN_DOMAIN", g.n("A"), "Database"), ("BROADER", g.n("A"), g.n("B"))])
    _project(driver)
    v = proj.verify(driver)
    assert v.ok is True and v.missing_in_graph == [] and v.extra_in_graph == []
    g.run("MATCH (a:Component {canonical_name: $a}), (c:Component {canonical_name: $c}) "
          "CREATE (a)-[:BROADER {tag: 'CONFIRMED'}]->(c)", a=g.n("A"), c=g.n("C"))
    g.run("MATCH (a:Component {canonical_name: $a})-[r:IN_DOMAIN]->() DELETE r", a=g.n("A"))
    v = proj.verify(driver)
    assert v.ok is False
    assert v.extra_in_graph == [("BROADER", g.n("A"), g.n("C"))]
    assert v.missing_in_graph == [("IN_DOMAIN", g.n("A"), "Database")]
    # verify is read-only and non-CONFIRMED edges are not "extra"
    g.run("MATCH (a:Component {canonical_name: $a}), (c:Component {canonical_name: $c}) "
          "CREATE (a)-[:BROADER {tag: 'EXTRACTED'}]->(c)", a=g.n("C"), c=g.n("A"))
    assert proj.verify(driver).extra_in_graph == [("BROADER", g.n("A"), g.n("C"))]


def test_verify_uses_read_sessions_only(driver, g, enabled):
    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    spy = _SpyDriver(driver)
    proj.verify(spy)
    assert spy.statements and spy.modes == {"READ"}


def test_verify_lists_unprojectable_confirmed_facts_without_failing(driver, g, enabled):
    g.comp("A")
    _mk(g, "component_domain", "A", "Database", domain="Database")
    _mk(g, "component_domain", "GHOST", "Database", domain="Database")
    _project(driver)
    v = proj.verify(driver)
    assert v.ok is True and v.unprojectable == [("IN_DOMAIN", g.n("GHOST"), "Database")]


def test_cycles_in_confirmed_state_are_skipped_and_audited_clean(driver, g, enabled):
    from app.ontology.loader import load_schema
    from app.ontology.validator import build_rules, run_rules
    from pathlib import Path

    g.comp("A", "B", "C", "D", "E", "S")
    (rule,) = [r for r in build_rules(load_schema(Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml"))
               if r.id == "BROADER_CYCLE"]
    (base,) = run_rules(driver, [rule])
    _mk(g, "component_broader", "A", "B")
    _mk(g, "component_broader", "B", "A")   # 2-cycle (PG normally prevents; defense in depth)
    _mk(g, "component_broader", "S", "S")   # self loop
    _mk(g, "component_broader", "D", "C")   # innocent chain, projected
    _mk(g, "component_broader", "E", "A")   # tail into a cycle is fine
    rep = _project(driver)
    assert g.confirmed() == {("BROADER", "D", "C"), ("BROADER", "E", "A")}
    assert rep.added == 2
    assert sorted(rep.skipped_cycle) == sorted([g.n("A"), g.n("B"), g.n("S")])
    (res,) = run_rules(driver, [rule])
    assert res.error is None and res.count == base.count  # nothing cyclic reached the graph


def test_child_with_two_confirmed_parents_is_skipped_as_conflict(driver, g, enabled):
    g.comp("A", "B", "C", "D")
    _mk(g, "component_broader", "A", "B")
    _mk(g, "component_broader", "A", "C")
    _mk(g, "component_broader", "D", "C")
    rep = _project(driver)
    assert g.confirmed() == {("BROADER", "D", "C")}
    assert rep.skipped_conflict == [g.n("A")]


def test_unknown_domain_value_is_skipped(driver, g, enabled):
    g.comp("A")
    _mk(g, "component_domain", "A", "NoSuchDomain", domain="Database")
    rep = _project(driver)
    assert g.confirmed() == set() and rep.skipped_unknown_domain == 1 and rep.added == 0


def test_domain_nodes_are_merged_and_updated_from_postgres(driver, g, enabled):
    from app.db.session import session_scope

    key = f"ZZ_TEST_{uuid.uuid4().hex[:8]}"
    with session_scope() as s:
        s.execute(text("INSERT INTO ontology_domains (key, label, sort_order, active) VALUES (:k, '라벨', 77, true)"), {"k": key})
    _project(driver)
    q = "MATCH (d:Domain {key: $k}) RETURN d.label AS l, d.sort_order AS so, d.active AS a"
    assert g.run(q, k=key) == [{"l": "라벨", "so": 77, "a": True}]
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET label='바뀜', sort_order=5, active=false WHERE key=:k"), {"k": key})
    rep = _project(driver)
    assert g.run(q, k=key) == [{"l": "바뀜", "so": 5, "a": False}]
    assert rep.domains_merged == 1
    assert g.run("MATCH (d:Domain {key: $k}) RETURN count(d) AS c", k=key) == [{"c": 1}]


def test_domain_constraint_is_created_and_idempotent(driver, g, enabled):
    _project(driver)
    _project(driver)
    with driver.session() as s:
        rows = s.run("SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties "
                     "WHERE 'Domain' IN labelsOrTypes RETURN type, properties").data()
    assert rows == [{"type": "UNIQUENESS", "properties": ["key"]}]


def test_duplicate_confirmed_edges_are_collapsed(driver, g, enabled):
    g.comp("A", "B")
    _mk(g, "component_broader", "A", "B")
    _project(driver)
    for _ in range(2):  # add two more parallel CONFIRMED copies
        g.run("MATCH (a:Component {canonical_name: $a}), (b:Component {canonical_name: $b}) "
              "CREATE (a)-[:BROADER {tag: 'CONFIRMED'}]->(b)", a=g.n("A"), b=g.n("B"))
    assert len(g.run("MATCH (:Component {canonical_name: $a})-[r:BROADER]->() RETURN r", a=g.n("A"))) == 3
    rep = _project(driver)
    assert (rep.added, rep.removed, rep.unchanged) == (0, 2, 1)
    assert len(g.run("MATCH (:Component {canonical_name: $a})-[r:BROADER]->() RETURN r", a=g.n("A"))) == 1


def test_apply_never_duplicates_an_existing_edge(driver, g, enabled):
    """Even when handed an edge that already exists (stale plan), the write is a MERGE, not a CREATE."""
    g.comp("A", "B")
    edge = proj.DesiredEdge("BROADER", g.n("A"), g.n("B"), "pid-1")
    state = proj.DesiredState(edges=[edge], domains=[])
    proj.project_state(driver, state)
    plan = proj.Plan(add=[edge], remove=[], dedupe=[], domains=[])
    with driver.session() as s:
        s.execute_write(proj._apply_tx, plan, "2026-01-01T00:00:00+00:00")
    assert len(g.run("MATCH (:Component {canonical_name: $a})-[r:BROADER]->() RETURN r", a=g.n("A"))) == 1


def test_apply_matches_components_and_never_creates_them(driver, g, enabled):
    """Defense in depth: even a stale plan that names absent Components must not create nodes or edges."""
    g.comp("A")
    ghost_child, ghost_parent = g.n("GHOSTC"), g.n("GHOSTP")
    plan = proj.Plan(
        add=[proj.DesiredEdge("BROADER", g.n("A"), ghost_parent, "p1"), proj.DesiredEdge("BROADER", ghost_child, g.n("A"), "p2"),
             proj.DesiredEdge("IN_DOMAIN", ghost_child, "Database", "p3")],
        remove=[], dedupe=[], domains=[{"key": "Database", "label": "DB", "sort_order": 1, "active": True}],
    )
    with driver.session() as s:
        s.execute_write(proj._apply_tx, plan, "2026-01-01T00:00:00+00:00")
    assert g.run("MATCH (c:Component) WHERE c.canonical_name IN $n RETURN c", n=[ghost_child, ghost_parent]) == []
    assert g.confirmed() == set()


def test_parent_swap_is_one_transaction(driver, g, enabled):
    g.comp("A", "B", "C")
    first = _mk(g, "component_broader", "A", "B", status="proposed")
    _verdict(first)
    _project(driver)
    second = _mk(g, "component_broader", "A", "C", status="proposed")
    _verdict(second)
    with pytest.raises(proj.ProjectionError):
        proj.project(_SpyDriver(driver, fail_on="MERGE (a)-[r:BROADER"))  # adding the new parent fails ...
    assert g.confirmed() == {("BROADER", "A", "B")}  # ... so the old parent must still be there (rolled back)
    _project(driver)
    assert g.confirmed() == {("BROADER", "A", "C")}


def test_hostile_names_are_inert(driver, g, enabled):
    hostile = [
        "x' RETURN 1 //", 'x" OR 1=1 //', "x`) DETACH DELETE n //", "x}) MATCH (m) DETACH DELETE m //",
        "x\\' ; MATCH (n) DETACH DELETE n", "한글 \n줄바꿈 $param {a: 1}", "A" * 5000,
    ]
    names = [g.n(f"H{i}_") + h for i, h in enumerate(hostile)]
    parent = g.n("P")
    g.comp("P")
    with driver.session() as s:
        for n in names:
            s.run("CREATE (c:Component {canonical_name: $n, _ontology_test: $tag})", n=n, tag=g.tag).consume()
    totals = _totals(driver)
    edges = [proj.DesiredEdge("BROADER", n, parent, "p") for n in names] + \
            [proj.DesiredEdge("IN_DOMAIN", n, "Database", "p") for n in names]
    rep = proj.project_state(driver, proj.DesiredState(edges=edges, domains=[
        {"key": "Database", "label": "x' }) DETACH DELETE n //", "sort_order": 1, "active": True}]))
    assert rep.added == 2 * len(names) and rep.skipped_missing_component == 0
    nodes_after, rels_after = _totals(driver)
    assert rep.domains_merged == 1 and nodes_after == totals[0] + 1  # only the Domain node; no Component created
    assert rels_after == totals[1] + 2 * len(names)
    got = g.run("MATCH (a:Component {_ontology_test: $tag})-[r:BROADER]->(b {canonical_name: $p}) RETURN a.canonical_name AS a",
                p=parent)
    assert sorted(r["a"] for r in got) == sorted(names)
    with driver.session() as s:
        assert s.run("MATCH (d:Domain {key: 'Database'}) RETURN d.label AS l").single()["l"] == "x' }) DETACH DELETE n //"


def test_end_to_end_service_confirm_project_audit(driver, g, enabled):
    from pathlib import Path

    from app.ontology.loader import load_schema
    from app.ontology.validator import build_rules, run_rules

    schema = load_schema(Path(__file__).resolve().parents[3] / "ontology" / "schema.yaml")

    def audit() -> dict[str, int]:
        results = run_rules(driver, build_rules(schema), sample_limit=0)
        assert all(r.error is None for r in results), [r.error for r in results if r.error]
        return {r.id: r.count for r in results}

    g.comp("Oracle", "Oracle RAC", "Postgres")
    _lex(g, "Oracle", "Oracle RAC", "Postgres")
    d1 = _mk(g, "component_domain", "Oracle", "Database", domain="Database", status="proposed")
    d2 = _mk(g, "component_domain", "Oracle RAC", "Database", domain="Database", status="proposed")
    d3 = _mk(g, "component_domain", "Postgres", "Database", domain="Database", status="proposed")
    b1 = _mk(g, "component_broader", "Oracle RAC", "Oracle", status="proposed")
    for pid in (d1, d2, d3, b1):
        _verdict(pid)
    base = audit()
    _project(driver)
    after = audit()
    assert g.confirmed() == {
        ("IN_DOMAIN", "Oracle", "Database"), ("IN_DOMAIN", "Oracle RAC", "Database"),
        ("IN_DOMAIN", "Postgres", "Database"), ("BROADER", "Oracle RAC", "Oracle"),
    }
    for rule_id in ("UNDECLARED_LABEL", "UNDECLARED_REL", "C-REL-TAG", "DOMAIN_RANGE:IN_DOMAIN",
                    "DOMAIN_RANGE:BROADER", "BROADER_CYCLE", "DUPLICATE_KEY:Domain", "MISSING_KEY:Domain"):
        assert after[rule_id] == base[rule_id], rule_id
    with driver.session() as s:
        projected = s.run("MATCH ()-[r:IN_DOMAIN|BROADER]->() WHERE r.tag = 'CONFIRMED' RETURN count(r) AS c").single()["c"]
    assert projected == 4 and after["DOMAIN_RANGE:IN_DOMAIN"] == 0 and after["DOMAIN_RANGE:BROADER"] == 0
    assert proj.verify(driver).ok is True


# ----------------------------------------------------------------- driver spy

class _SpyDriver:
    """Wraps a real driver: records statements/access modes; optionally fails a write statement."""

    def __init__(self, inner, fail_on: str | None = None):
        self._inner = inner
        self.statements: list[str] = []
        self.modes: set[str] = set()
        self._fail_on = fail_on

    def session(self, **kw):
        self.modes.add(kw.get("default_access_mode", "WRITE"))
        return _SpySession(self, self._inner.session(**kw))

    def close(self):  # pragma: no cover
        pass


class _SpySession:
    def __init__(self, spy, inner):
        self._spy, self._inner = spy, inner

    def __enter__(self):
        self._inner.__enter__()
        return self

    def __exit__(self, *a):
        return self._inner.__exit__(*a)

    def _text(self, q) -> str:
        return getattr(q, "text", q)

    def run(self, q, *a, **kw):
        self._spy.statements.append(self._text(q))
        return self._inner.run(q, *a, **kw)

    def execute_write(self, fn, *a, **kw):
        return self._inner.execute_write(lambda tx: fn(_SpyTx(self._spy, tx), *a, **kw))

    def execute_read(self, fn, *a, **kw):
        return self._inner.execute_read(lambda tx: fn(_SpyTx(self._spy, tx), *a, **kw))


class _SpyTx:
    def __init__(self, spy, tx):
        self._spy, self._tx = spy, tx

    def run(self, q, *a, **kw):
        t = getattr(q, "text", q)
        self._spy.statements.append(t)
        if self._spy._fail_on and self._spy._fail_on in t:
            raise RuntimeError("injected failure")
        return self._tx.run(q, *a, **kw)


def test_revoking_an_in_domain_only_fact_removes_the_edge(driver, g, enabled):
    g.comp("A", "B")
    _lex(g, "A", "B")
    keep = _mk(g, "component_domain", "B", "Database", domain="Database", status="proposed")
    gone = _mk(g, "component_domain", "A", "Linux", domain="Linux", status="proposed")
    _verdict(keep)
    _verdict(gone)
    _project(driver)
    assert g.confirmed() == {("IN_DOMAIN", "B", "Database"), ("IN_DOMAIN", "A", "Linux")}
    _verdict(gone, "revoke", rationale="철회")
    rep = _project(driver)
    assert (rep.added, rep.removed, rep.unchanged) == (0, 1, 1)
    assert g.confirmed() == {("IN_DOMAIN", "B", "Database")}


def test_subject_matching_is_exact_string_not_case_or_nfc_folded(driver, g, enabled):
    import unicodedata

    nfc = "한글컴포넌트"
    assert unicodedata.normalize("NFD", nfc) != nfc
    with driver.session() as s:
        for name in (g.n("Oracle"), g.n(nfc)):
            s.run("CREATE (:Component {canonical_name: $n, _ontology_test: $tag})", n=name, tag=g.tag).consume()
    _mk(g, "component_domain", "oracle", "Database", domain="Database")  # case differs
    _mk(g, "component_domain", unicodedata.normalize("NFD", nfc), "Database", domain="Database")  # NFD vs NFC
    rep = _project(driver)
    assert rep.added == 0 and rep.skipped_missing_component == 2
    assert sorted(rep.missing_components) == sorted([g.n("oracle"), g.n(unicodedata.normalize("NFD", nfc))])
    assert g.confirmed() == set()
    assert g.run("MATCH (c:Component) WHERE c.canonical_name IN $n RETURN c",
                 n=[g.n("oracle"), g.n(unicodedata.normalize("NFD", nfc))]) == []


def test_empty_postgres_state_cannot_wipe_the_graph_without_override(driver, g, enabled):
    g.comp("A", "B")
    pid = _mk(g, "component_broader", "A", "B")
    _project(driver)
    snap = g.rel_snapshot()
    from app.db.session import session_scope
    with session_scope() as s:  # simulate an empty / wrong Postgres
        s.execute(text("UPDATE ontology_proposals SET status='proposed' WHERE id=:i"), {"i": pid})
    with pytest.raises(proj.ProjectionGuardError):
        _project(driver)
    assert g.rel_snapshot() == snap
    dry = _project(driver, dry_run=True)
    assert dry.guard_blocked is True and g.rel_snapshot() == snap
    rep = _project(driver, allow_large_removal=True)
    assert rep.removed == 1 and g.confirmed() == set()


def test_verify_reports_invalid_confirmed_rows_against_real_graph(driver, g, enabled):
    g.comp("A", "B", "C")
    _mk(g, "component_broader", "A", "B")
    _mk(g, "component_broader", "B", "A")
    _mk(g, "component_broader", "C", "B")
    v = proj.verify(driver)
    assert v.invalid_count == 2
    assert sorted((c, t, r) for _rel, c, t, r in v.unprojectable_invalid) == sorted(
        [(g.n("A"), g.n("B"), "cycle"), (g.n("B"), g.n("A"), "cycle")])
