"""Projection logic without any database: planning, flag/lock/exit-code behaviour, parameter handling.

The neo4j package and Postgres are faked, so this runs in the CI venv (no neo4j, no DB).
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from app.ontology_review import cli
from app.ontology_review import projector as proj
from app.ontology_review.projector import DesiredEdge, DesiredState, ProjectionReport

D = {"key": "Database", "label": "데이터베이스", "sort_order": 1, "active": True}


def _state(*edges, domains=(D,)):
    return DesiredState(edges=list(edges), domains=[dict(d) for d in domains])


# ------------------------------------------------------------------ pure planning

def test_cycle_members_exact():
    assert proj._cycle_members({"a": "b", "b": "a"}) == {"a", "b"}
    assert proj._cycle_members({"a": "a"}) == {"a"}
    assert proj._cycle_members({"a": "b", "b": "c", "c": "a", "x": "a"}) == {"a", "b", "c"}  # tail x is not a member
    assert proj._cycle_members({"a": "b", "b": "c"}) == set()
    assert proj._cycle_members({}) == set()


def test_screen_skips_cycles_conflicts_unknown_domains_and_missing_components():
    rep = ProjectionReport()
    edges = [
        DesiredEdge("BROADER", "a", "b", "1"), DesiredEdge("BROADER", "b", "a", "2"),  # cycle
        DesiredEdge("BROADER", "c", "d", "3"), DesiredEdge("BROADER", "c", "e", "4"),  # conflict
        DesiredEdge("BROADER", "f", "g", "5"),                                          # ok
        DesiredEdge("BROADER", "h", "ghost", "6"),                                      # parent missing
        DesiredEdge("IN_DOMAIN", "f", "Database", "7"),                                 # ok
        DesiredEdge("IN_DOMAIN", "f", "Nope", "8"),                                     # unknown domain
        DesiredEdge("IN_DOMAIN", "ghost2", "Database", "9"),                            # child missing
    ]
    present = {"a", "b", "c", "d", "e", "f", "g", "h"}
    kept = proj._screen(_state(*edges), present, rep)
    assert [(e.rel, e.child, e.target) for e in kept] == [("BROADER", "f", "g"), ("IN_DOMAIN", "f", "Database")]
    assert rep.skipped_cycle == ["a", "b"]
    assert rep.skipped_conflict == ["c"]
    assert rep.skipped_unknown_domain == 1
    assert rep.skipped_missing_component == 2
    assert rep.missing_components == ["ghost", "ghost2"]


def test_make_plan_diff_counts_and_dedupe():
    rep = ProjectionReport()
    desired = [DesiredEdge("BROADER", "a", "p2", "n"), DesiredEdge("BROADER", "k", "q", "n"),
               DesiredEdge("IN_DOMAIN", "a", "Database", "n")]
    existing = {("BROADER", "a", "p1"): 1, ("BROADER", "k", "q"): 3, ("IN_DOMAIN", "a", "Database"): 1}
    plan = proj._make_plan(desired, existing, [D, {**D, "key": "Linux"}], {"Database": dict(D)}, rep)
    assert [(e.rel, e.child, e.target) for e in plan.add] == [("BROADER", "a", "p2")]
    assert plan.remove == [("BROADER", "a", "p1")]
    assert plan.dedupe == [("BROADER", "k", "q", 3)]
    assert [d["key"] for d in plan.domains] == ["Linux"]
    assert (rep.added, rep.removed, rep.unchanged, rep.domains_merged) == (1, 1 + 2, 2, 1)


def test_make_plan_changed_domain_row_is_merged_again():
    rep = ProjectionReport()
    plan = proj._make_plan([], {}, [D], {"Database": {**D, "label": "old"}}, rep)
    assert plan.domains == [D] and rep.domains_merged == 1


# ------------------------------------------------------------------ fakes

class FakeTx:
    def __init__(self, log):
        self.log = log

    def run(self, q, **params):
        self.log.append(("tx", q if isinstance(q, str) else q.text, params))
        return []


class FakeSession:
    def __init__(self, driver, mode):
        self.d, self.mode = driver, mode

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, q, **params):
        text = q if isinstance(q, str) else q.text
        self.d.log.append((self.mode, text, params))
        if "RETURN c.canonical_name AS name" in text:
            return [{"name": n} for n in self.d.present]
        return []

    def execute_write(self, fn, *a, **kw):
        self.d.log.append(("WRITE-TX", fn.__name__, {}))
        return fn(FakeTx(self.d.log), *a, **kw)


class FakeDriver:
    def __init__(self, present=()):
        self.log = []
        self.present = list(present)
        self.closed = False

    def session(self, **kw):
        return FakeSession(self, kw.get("default_access_mode", "WRITE"))

    def close(self):
        self.closed = True


def _factory(rows=(), domains=()):
    class S:
        def __init__(self):
            self.calls = []

        def execute(self, stmt, *a, **kw):
            self.calls.append(str(stmt))
            if len(self.calls) == 1:
                assert str(stmt) == "SET TRANSACTION READ ONLY"
                return SimpleNamespace(all=lambda: [])
            return SimpleNamespace(all=lambda: list(rows) if len(self.calls) == 2 else list(domains))

        def rollback(self):
            pass

        def close(self):
            pass

    return S


def _prow(kind, subject, v, pid="p1"):
    return SimpleNamespace(kind=kind, subject=subject, v=v, id=pid)


def _drow(key="Database", label="DB", sort_order=1, active=True):
    return SimpleNamespace(key=key, label=label, sort_order=sort_order, active=active)


# ------------------------------------------------------------------ read side

def test_read_desired_state_is_read_only_and_maps_kinds():
    state = proj.read_desired_state(_factory(
        rows=[_prow("component_domain", "a", "Database"), _prow("component_broader", "b", "a", "p2")],
        domains=[_drow()],
    ))
    assert state.edges == [DesiredEdge("IN_DOMAIN", "a", "Database", "p1"), DesiredEdge("BROADER", "b", "a", "p2")]
    assert state.domains == [{"key": "Database", "label": "DB", "sort_order": 1, "active": True}]


# ------------------------------------------------------------------ flag, dry-run, params, lock

def test_flag_off_refuses_before_touching_anything(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=False))

    def boom(*a, **k):
        raise AssertionError("must not touch Postgres or Neo4j")

    monkeypatch.setattr(proj, "read_desired_state", boom)
    d = FakeDriver()
    with pytest.raises(proj.ProjectionDisabled):
        proj.project(d)
    assert d.log == []


def test_dry_run_and_verify_work_with_flag_off_and_use_read_sessions_only(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=False))
    factory = _factory(rows=[_prow("component_domain", "a", "Database")], domains=[_drow()])
    d = FakeDriver(present=["a"])
    rep = proj.project(d, factory, dry_run=True)
    assert rep.dry_run is True and rep.added == 1 and rep.domains_merged == 1
    assert {m for m, *_ in d.log} == {"READ"}
    d2 = FakeDriver(present=["a"])
    v = proj.verify(d2, factory)
    assert v.ok is False and v.missing_in_graph == [("IN_DOMAIN", "a", "Database")]
    assert {m for m, *_ in d2.log} == {"READ"}


def test_lock_busy_means_no_neo4j_traffic(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=True))
    calls = []

    class Conn:
        def exec_driver_sql(self, sql, params=()):
            calls.append((sql, params))
            return SimpleNamespace(scalar=lambda: False)

        def close(self):
            calls.append(("close",))

    bind = SimpleNamespace(connect=lambda: Conn())
    factory = _factory(rows=[_prow("component_domain", "a", "Database")], domains=[_drow()])
    factory.kw = {"bind": bind}
    d = FakeDriver(present=["a"])
    rep = proj.project(d, factory)
    assert rep.skipped_lock is True and (rep.added, rep.removed, rep.unchanged) == (0, 0, 0)
    assert d.log == []
    assert calls[0][0] == "SELECT pg_try_advisory_lock(%s)"
    from app.graph.sync_cli import _ADVISORY_LOCK_KEY
    assert calls[0][1] == (_ADVISORY_LOCK_KEY,)
    assert calls[-1] == ("close",)
    assert not any("unlock" in c[0] for c in calls if len(c) > 1)  # never unlock a lock we do not hold


def test_lock_is_released_even_when_projection_fails(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=True))
    calls = []

    class Conn:
        def exec_driver_sql(self, sql, params=()):
            calls.append(sql)
            return SimpleNamespace(scalar=lambda: True)

        def close(self):
            calls.append("close")

    class BadDriver(FakeDriver):
        def session(self, **kw):
            raise RuntimeError("neo4j down")

    factory = _factory(rows=[], domains=[_drow()])
    factory.kw = {"bind": SimpleNamespace(connect=lambda: Conn())}
    with pytest.raises(proj.ProjectionError, match="RuntimeError: neo4j down"):
        proj.project(BadDriver(), factory)
    assert calls == ["SELECT pg_try_advisory_lock(%s)", "SELECT pg_advisory_unlock(%s)", "close"]


def test_hostile_values_travel_only_as_parameters():
    hostile = ["x' RETURN 1 //", "x`) DETACH DELETE n //", "x}) MATCH (m) DETACH DELETE m //", "A" * 5000, "한글 $p {a:1}"]
    edges = [DesiredEdge("BROADER", h, "P", "pid") for h in hostile] + [DesiredEdge("IN_DOMAIN", h, "Database", "pid") for h in hostile]
    d = FakeDriver(present=hostile + ["P"])
    hostile_domain = {"key": "Database", "label": "x' }) DETACH DELETE n //", "sort_order": 1, "active": True}
    hostile_key = {"key": "k' }) DETACH DELETE n //", "label": "L", "sort_order": 2, "active": True}
    rep = proj.project_state(d, _state(*edges, domains=(hostile_key, hostile_domain)))
    assert rep.added == 10 and rep.domains_merged == 2
    queries = [q for _m, q, _p in d.log]
    for h in hostile:
        assert not any(h in q for q in queries), h
    writes = [(q, p) for m, q, p in d.log if m == "tx" and "MERGE (a)-[r:" in q]
    assert len(writes) == 2
    for q, p in writes:
        assert sorted(r["child"] for r in p["rows"]) == sorted(hostile)
        assert "projected_at" in p and "proposal_id" in p["rows"][0]
    domain_writes = [p for m, q, p in d.log if m == "tx" and "MERGE (d:Domain" in q]
    assert [r["key"] for r in domain_writes[0]["rows"]] == [hostile_key["key"], "Database"] or \
        sorted(r["key"] for r in domain_writes[0]["rows"]) == sorted([hostile_key["key"], "Database"])
    assert not any(hostile_key["key"] in q or hostile_domain["label"] in q for q in queries)
    names_param = [p["names"] for m, q, p in d.log if "canonical_name IN $names" in q][0]
    assert set(names_param) == set(hostile) | {"P"}


def test_every_delete_statement_is_guarded_to_confirmed():
    for q in (proj._DELETE_IN_DOMAIN, proj._DELETE_BROADER, proj._DEDUPE_IN_DOMAIN, proj._DEDUPE_BROADER):
        assert "r.tag = 'CONFIRMED'" in q and q.index("r.tag = 'CONFIRMED'") < q.index("DELETE")
    for q in (proj._MERGE_IN_DOMAIN, proj._MERGE_BROADER):
        assert "{tag: 'CONFIRMED'}" in q and "CREATE (" not in q and "MERGE (b" not in q and "MERGE (a:" not in q
    assert "DELETE" not in proj._MERGE_DOMAINS and "DETACH" not in "".join(
        [proj._DELETE_IN_DOMAIN, proj._DELETE_BROADER, proj._DEDUPE_IN_DOMAIN, proj._DEDUPE_BROADER])


def test_build_driver_without_neo4j_is_a_typed_error(monkeypatch):
    monkeypatch.setitem(sys.modules, "neo4j", None)  # makes `from neo4j import ...` raise ImportError
    with pytest.raises(proj.ProjectionError, match="neo4j package not installed"):
        proj.build_driver()


def test_projection_is_not_enabled_by_default():
    from app.settings import Settings

    assert Settings.model_fields["ontology_project_enabled"].default is False
    assert Settings.model_fields["ontology_project_enabled"].alias == "ONTOLOGY_PROJECT_ENABLED"


# ------------------------------------------------------------------ CLI

def _patch_cli(monkeypatch, *, project=None, verify=None, flag=True):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=flag))
    d = FakeDriver()
    monkeypatch.setattr(proj, "build_driver", lambda: d)
    if project is not None:
        monkeypatch.setattr(proj, "project", project)
    if verify is not None:
        monkeypatch.setattr(proj, "verify", verify)
    return d


def test_cli_parser_accepts_project_and_verify():
    p = cli.build_parser()
    assert (p.parse_args(["project"]).cmd, p.parse_args(["project"]).dry_run) == ("project", False)
    assert p.parse_args(["project", "--dry-run"]).dry_run is True
    assert p.parse_args(["verify"]).strict is False and p.parse_args(["verify", "--strict"]).strict is True
    for bad in (["project", "--force"], ["verify", "--dry-run"], ["project", "x"]):
        with pytest.raises(SystemExit) as ei:
            p.parse_args(bad)
        assert ei.value.code == 2


def test_cli_project_success_output_and_driver_closed(monkeypatch, capsys):
    seen = {}

    def fake_project(driver, *, dry_run=False):
        seen["dry_run"] = dry_run
        return ProjectionReport(added=3, removed=2, unchanged=5, domains_merged=1, skipped_missing_component=1,
                                missing_components=["Ghost"])

    d = _patch_cli(monkeypatch, project=fake_project)
    assert cli.main(["project", "--dry-run"]) == 0
    assert seen == {"dry_run": True} and d.closed is True
    out = capsys.readouterr().out
    assert out.splitlines()[0] == (
        "[dry-run] added=3 removed=2 unchanged=5 domains_merged=1 skipped_missing_component=1 "
        "skipped_unknown_domain=0 skipped_cycle=0 skipped_conflict=0")
    assert "  missing_component\tGhost" in out
    cli.main(["project"])
    assert seen == {"dry_run": False}


def test_cli_project_lock_busy_exits_3(monkeypatch, capsys):
    d = _patch_cli(monkeypatch, project=lambda driver, *, dry_run=False: ProjectionReport(skipped_lock=True))
    assert cli.main(["project"]) == 3
    assert "lock" in capsys.readouterr().err and d.closed is True


def test_cli_project_disabled_exits_4_and_error_exits_1(monkeypatch, capsys):
    def disabled(driver, *, dry_run=False):
        raise proj.ProjectionDisabled("ONTOLOGY_PROJECT_ENABLED is off")

    d = _patch_cli(monkeypatch, project=disabled)
    assert cli.main(["project"]) == 4
    assert "ONTOLOGY_PROJECT_ENABLED" in capsys.readouterr().err and d.closed is True

    def broken(driver, *, dry_run=False):
        raise proj.ProjectionError("ServiceUnavailable: nope")

    _patch_cli(monkeypatch, project=broken)
    assert cli.main(["project"]) == 1
    assert capsys.readouterr().err == "error: ServiceUnavailable: nope\n"


def test_cli_project_flag_off_exits_4_before_building_a_driver(monkeypatch, capsys):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=False))
    monkeypatch.setitem(sys.modules, "neo4j", None)  # CI venv: no driver; the refusal must still be exit 4, not 1
    assert cli.main(["project"]) == 4
    err = capsys.readouterr().err
    assert "ONTOLOGY_PROJECT_ENABLED" in err and "neo4j package" not in err


def test_cli_dry_run_with_flag_off_is_allowed(monkeypatch, capsys):
    seen = {}

    def fake_project(driver, *, dry_run=False):
        seen["dry_run"] = dry_run
        return ProjectionReport(dry_run=dry_run)

    _patch_cli(monkeypatch, project=fake_project, flag=False)
    assert cli.main(["project", "--dry-run"]) == 0 and seen == {"dry_run": True}


def test_cli_project_without_driver_exits_1(monkeypatch, capsys):
    def no_driver():
        raise proj.ProjectionError("neo4j package not installed")

    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=True))
    monkeypatch.setattr(proj, "build_driver", no_driver)
    assert cli.main(["project", "--dry-run"]) == 1
    assert "neo4j package not installed" in capsys.readouterr().err


def test_cli_verify_exit_codes_and_output(monkeypatch, capsys):
    clean = proj.VerifyReport()
    dirty = proj.VerifyReport(missing_in_graph=[("BROADER", "a", "b")], extra_in_graph=[("IN_DOMAIN", "c", "Linux")],
                              unprojectable=[("IN_DOMAIN", "g", "Linux")], ok=False)
    _patch_cli(monkeypatch, verify=lambda driver: clean)
    assert cli.main(["verify", "--strict"]) == 0
    assert capsys.readouterr().out == "ok=true missing_in_graph=0 extra_in_graph=0 unprojectable=0\n"
    d = _patch_cli(monkeypatch, verify=lambda driver: dirty)
    assert cli.main(["verify"]) == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "ok=false missing_in_graph=1 extra_in_graph=1 unprojectable=1"
    assert "  missing_in_graph\tBROADER\ta\tb" in out and "  extra_in_graph\tIN_DOMAIN\tc\tLinux" in out
    assert cli.main(["verify", "--strict"]) == 1 and d.closed is True
