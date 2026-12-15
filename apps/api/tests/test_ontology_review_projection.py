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
        if "count(r) AS copies" in text:
            rel = "IN_DOMAIN" if "r:IN_DOMAIN" in text else "BROADER"
            return [{"child": c, "target": t, "copies": n} for r, c, t, n in self.d.existing if r == rel]
        return []

    def execute_write(self, fn, *a, **kw):
        self.d.log.append(("WRITE-TX", fn.__name__, {}))
        return fn(FakeTx(self.d.log), *a, **kw)


class FakeDriver:
    def __init__(self, present=(), existing=()):
        self.log = []
        self.present = list(present)
        self.existing = list(existing)  # (rel, child, target, copies)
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


# ------------------------------------------------------------------ removal guard

def test_removal_guard_thresholds_are_the_documented_constants():
    assert proj.REMOVAL_FLOOR == 10 and proj.REMOVAL_FRACTION == 0.5


@pytest.mark.parametrize("existing,removals,desired,blocked", [
    (0, 0, 0, False),      # nothing exists: an empty desired set is fine
    (3, 3, 0, True),       # desired empty while edges exist
    (1, 1, 0, True),       # revoking the very last fact needs the override
    (20, 10, 5, False),    # removals == floor: not blocked
    (20, 11, 5, True),     # floor + 1 and > 50%
    (100, 11, 5, False),   # above the floor but not > 50%
    (100, 50, 5, False),   # exactly 50% is not "more than"
    (100, 51, 5, True),
    (21, 11, 5, True),     # 11 > 10.5
    (50, 0, 50, False),    # no removals never blocked
])
def test_removal_guard_boundaries(existing, removals, desired, blocked):
    assert proj._removal_blocked(existing, removals, desired) is blocked


def _edges(n, rel="BROADER"):
    return [(rel, f"c{i}", "p", 1) for i in range(n)]


def test_empty_desired_state_aborts_before_any_write():
    d = FakeDriver(existing=_edges(3))
    with pytest.raises(proj.ProjectionGuardError, match=r"제거 3건 / 기존 3건"):
        proj.project_state(d, _state())
    assert [m for m, *_ in d.log if m in ("WRITE-TX", "tx", "WRITE")] == []
    assert {m for m, *_ in d.log} == {"READ"}


def test_guard_override_allows_the_removal():
    d = FakeDriver(existing=_edges(3))
    rep = proj.project_state(d, _state(), allow_large_removal=True)
    assert rep.removed == 3 and rep.guard_blocked is False
    assert [q for m, q, _ in d.log if m == "WRITE-TX" and q != "_ensure_constraints_tx"]  # the apply tx ran


def test_guard_ignores_additions_and_floor_sized_removals():
    d = FakeDriver(present=["a", "b", "p"] + [f"c{i}" for i in range(20)], existing=_edges(20))
    keep = [DesiredEdge("BROADER", f"c{i}", "p", "x") for i in range(10, 20)]  # 10 removals == floor
    rep = proj.project_state(d, _state(*keep))
    assert rep.removed == 10
    d2 = FakeDriver(present=["a", "b"])
    assert proj.project_state(d2, _state(DesiredEdge("BROADER", "a", "b", "x"))).added == 1


def test_dry_run_never_raises_but_reports_the_block():
    d = FakeDriver(existing=_edges(3))
    rep = proj.project_state(d, _state(), dry_run=True)
    assert rep.guard_blocked is True and "제거 3건 / 기존 3건" in rep.guard_message
    assert "잘못된 DB" in rep.guard_message
    ok = proj.project_state(FakeDriver(), _state(), dry_run=True)
    assert ok.guard_blocked is False and ok.guard_message == ""


def test_project_passes_allow_large_removal_through(monkeypatch):
    monkeypatch.setattr(proj, "get_settings", lambda: SimpleNamespace(ontology_project_enabled=True))
    seen = {}

    def fake_state(driver, state, *, dry_run=False, allow_large_removal=False, now=None):
        seen["allow"] = allow_large_removal
        return ProjectionReport()

    monkeypatch.setattr(proj, "project_state", fake_state)
    monkeypatch.setattr(proj, "read_desired_state", lambda f=None: _state())
    proj.project(FakeDriver(), None, dry_run=True, allow_large_removal=True)
    assert seen == {"allow": True}


# ------------------------------------------------------------------ transaction timeout, target redaction

def test_write_transaction_carries_the_timeout(monkeypatch):
    import functools

    def unit_of_work(timeout=None, metadata=None):
        def deco(fn):
            @functools.wraps(fn)
            def wrapper(*a, **kw):
                return fn(*a, **kw)
            wrapper._timeout = timeout
            return wrapper
        return deco

    monkeypatch.setitem(sys.modules, "neo4j", SimpleNamespace(unit_of_work=unit_of_work))
    wrapped = proj._timed_tx(proj._apply_tx)
    assert wrapped is not proj._apply_tx and wrapped._timeout == proj._TIMEOUT_S == 60.0
    seen = []

    class Rec(FakeDriver):
        def session(self, **kw):
            sess = super().session(**kw)
            orig = sess.execute_write

            def ew(fn, *a, **k):
                seen.append((fn.__name__, getattr(fn, "_timeout", None)))
                return orig(fn, *a, **k)

            sess.execute_write = ew
            return sess

    proj.project_state(Rec(present=["a"]), _state(DesiredEdge("IN_DOMAIN", "a", "Database", "p")))
    assert ("_apply_tx", 60.0) in seen


@pytest.mark.parametrize("uri,expected", [
    ("bolt://neo4j:secret@db.example.com:7687", "db.example.com:7687"),
    ("neo4j+s://user:p%40ss@h.example/?password=secret&x=1", "h.example:7687"),
    ("bolt://[::1]:7687", "[::1]:7687"),
    ("bolt://user:pw@[2001:db8::5]", "[2001:db8::5]:7687"),
    ("bolt://localhost", "localhost:7687"),
    ("bolt://localhost:8579", "localhost:8579"),
    ("bolt://localhost:8579?token=abc#frag", "localhost:8579"),
    ("not a uri", "unparseable"),
    ("", "unparseable"),
])
def test_neo4j_target_is_host_and_port_only(uri, expected):
    out = proj.neo4j_target(uri)
    assert out == expected
    for secret in ("secret", "p%40ss", "pw", "abc", "frag", "neo4j:"):
        assert secret not in out


@pytest.mark.parametrize("url,expected", [
    ("postgresql+psycopg://citec:pw@postgres:5432/citec_knowledge", "postgres:5432/citec_knowledge"),
    ("postgresql://u:p%40ss@db.example/kb?password=zzz&sslmode=require", "db.example:5432/kb"),
    ("postgresql+psycopg://u:pw@[::1]:5433/kb", "[::1]:5433/kb"),
    ("postgresql+psycopg://u:pw@h", "h:5432/"),
    ("", "unparseable"),
])
def test_postgres_target_has_no_credentials(url, expected):
    out = proj.postgres_target(url)
    assert out == expected
    for secret in ("pw", "p%40ss", "zzz", "sslmode"):
        assert secret not in out


# ------------------------------------------------------------------ verify: invalid confirmed rows

def test_verify_reports_invalid_confirmed_rows_capped():
    edges = [DesiredEdge("BROADER", "a", "b", "1"), DesiredEdge("BROADER", "b", "a", "2"),
             DesiredEdge("BROADER", "c", "d", "3"), DesiredEdge("BROADER", "c", "e", "4"),
             DesiredEdge("IN_DOMAIN", "f", "Nope", "5")]
    edges += [DesiredEdge("IN_DOMAIN", f"x{i}", "Nope", f"n{i}") for i in range(30)]
    v = proj.verify_state(FakeDriver(present=list("abcdefg")), _state(*edges))
    assert v.invalid_count == 2 + 2 + 31  # cycle + conflict + unknown domain
    assert len(v.unprojectable_invalid) == proj.INVALID_LIST_CAP == 20
    assert {r for *_, r in v.unprojectable_invalid} <= {"cycle", "conflict", "unknown_domain"}
    assert v.ok is True  # invalid rows are reported; they do not make the graph diff "not ok"


def test_verify_without_invalid_rows_reports_zero():
    v = proj.verify_state(FakeDriver(present=["a"]), _state(DesiredEdge("IN_DOMAIN", "a", "Database", "p")))
    assert v.invalid_count == 0 and v.unprojectable_invalid == []


# ------------------------------------------------------------------ CLI

NEO_URI = "bolt://neo4j:SUPERSECRET@neo.example:7687/?pw=SUPERSECRET"
PG_URL = "postgresql+psycopg://citec:SUPERSECRET@pg.example:5432/kbdb"


def _settings(flag=True):
    return SimpleNamespace(ontology_project_enabled=flag, neo4j_uri=NEO_URI, database_url=PG_URL)


def _patch_cli(monkeypatch, *, project=None, verify=None, flag=True):
    monkeypatch.setattr(proj, "get_settings", lambda: _settings(flag))
    d = FakeDriver()
    monkeypatch.setattr(proj, "build_driver", lambda: d)
    if project is not None:
        monkeypatch.setattr(proj, "project", project)
    if verify is not None:
        monkeypatch.setattr(proj, "verify", verify)
    return d


class Recorder:
    def __init__(self, dry=None, real=None):
        self.calls = []
        self.dry = dry or ProjectionReport(added=1, dry_run=True)
        self.real = real or ProjectionReport(added=1)

    def __call__(self, driver, *, dry_run=False, allow_large_removal=False):
        self.calls.append((dry_run, allow_large_removal))
        if isinstance(self.real, Exception) and not dry_run:
            raise self.real
        return self.dry if dry_run else self.real


def _no_secret(capsys):
    cap = capsys.readouterr()
    assert "SUPERSECRET" not in cap.out + cap.err
    return cap


def test_cli_parser_accepts_project_and_verify():
    p = cli.build_parser()
    a = p.parse_args(["project"])
    assert (a.cmd, a.dry_run, a.yes, a.allow_large_removal) == ("project", False, False, False)
    a = p.parse_args(["project", "--yes", "--allow-large-removal"])
    assert a.yes is True and a.allow_large_removal is True
    assert p.parse_args(["project", "--dry-run"]).dry_run is True
    assert p.parse_args(["verify"]).strict is False and p.parse_args(["verify", "--strict"]).strict is True
    for bad in (["project", "--force"], ["verify", "--dry-run"], ["project", "x"], ["verify", "--yes"]):
        with pytest.raises(SystemExit) as ei:
            p.parse_args(bad)
        assert ei.value.code == 2


def test_cli_project_without_yes_prints_plan_and_targets_and_exits_2_without_writing(monkeypatch, capsys):
    rec = Recorder(dry=ProjectionReport(added=3, removed=2, unchanged=5, dry_run=True))
    d = _patch_cli(monkeypatch, project=rec)
    assert cli.main(["project"]) == 2
    assert rec.calls == [(True, False)]  # only the read-only plan ran
    cap = _no_secret(capsys)
    assert "neo4j: neo.example:7687" in cap.out and "postgres: pg.example:5432/kbdb" in cap.out
    assert "plan: added=3 removed=2 unchanged=5" in cap.out
    assert "--yes" in cap.err and d.closed is True


def test_cli_project_with_yes_writes_and_prints_result(monkeypatch, capsys):
    rec = Recorder(real=ProjectionReport(added=3, removed=2, unchanged=5, domains_merged=1,
                                          skipped_missing_component=1, missing_components=["Ghost"]))
    d = _patch_cli(monkeypatch, project=rec)
    assert cli.main(["project", "--yes"]) == 0
    assert rec.calls == [(True, False), (False, False)] and d.closed is True
    out = _no_secret(capsys).out
    assert ("added=3 removed=2 unchanged=5 domains_merged=1 skipped_missing_component=1 "
            "skipped_unknown_domain=0 skipped_cycle=0 skipped_conflict=0") in out.splitlines()
    assert "  missing_component\tGhost" in out
    assert out.index("neo4j: neo.example:7687") < out.index("added=3 removed=2 unchanged=5 domains_merged")


def test_cli_guard_blocks_with_exit_5_even_with_yes_and_override_passes_through(monkeypatch, capsys):
    msg = proj._guard_message(3, 3)
    rec = Recorder(dry=ProjectionReport(removed=3, dry_run=True, guard_blocked=True, guard_message=msg),
                   real=proj.ProjectionGuardError(msg))
    _patch_cli(monkeypatch, project=rec)
    assert cli.main(["project", "--yes"]) == 5
    cap = _no_secret(capsys)
    assert msg in cap.err and "--allow-large-removal" in cap.err
    assert rec.calls == [(True, False), (False, False)]
    rec2 = Recorder(dry=ProjectionReport(removed=3, dry_run=True, guard_blocked=True, guard_message=msg))
    _patch_cli(monkeypatch, project=rec2)
    assert cli.main(["project", "--yes", "--allow-large-removal"]) == 0
    assert rec2.calls == [(True, True), (False, True)]


def test_cli_without_yes_and_guard_warns_and_still_exits_2(monkeypatch, capsys):
    msg = "제거 3건 / 기존 3건 — x"
    _patch_cli(monkeypatch, project=Recorder(dry=ProjectionReport(removed=3, dry_run=True, guard_blocked=True,
                                                                  guard_message=msg)))
    assert cli.main(["project"]) == 2
    cap = _no_secret(capsys)
    assert msg in cap.out + cap.err


def test_cli_dry_run_prints_targets_and_guard_warning_but_exits_0(monkeypatch, capsys):
    msg = "제거 3건 / 기존 3건 — x"
    rec = Recorder(dry=ProjectionReport(removed=3, dry_run=True, guard_blocked=True, guard_message=msg))
    _patch_cli(monkeypatch, project=rec)
    assert cli.main(["project", "--dry-run"]) == 0
    assert rec.calls == [(True, False)]
    out = _no_secret(capsys).out
    assert "neo4j: neo.example:7687" in out and msg in out and "exit 5" in out
    assert "[dry-run] added=0 removed=3" in out


def test_cli_project_lock_busy_exits_3(monkeypatch, capsys):
    d = _patch_cli(monkeypatch, project=Recorder(real=ProjectionReport(skipped_lock=True)))
    assert cli.main(["project", "--yes"]) == 3
    assert "lock" in capsys.readouterr().err and d.closed is True


def test_cli_project_disabled_exits_4_first_and_error_exits_1(monkeypatch, capsys):
    rec = Recorder()
    _patch_cli(monkeypatch, project=rec, flag=False)
    assert cli.main(["project", "--yes"]) == 4  # flag beats --yes, nothing is even read
    assert rec.calls == []
    assert "ONTOLOGY_PROJECT_ENABLED" in _no_secret(capsys).err

    _patch_cli(monkeypatch, project=Recorder(real=proj.ProjectionError("ServiceUnavailable: nope")))
    assert cli.main(["project", "--yes"]) == 1
    assert capsys.readouterr().err == "error: ServiceUnavailable: nope\n"


def test_cli_project_flag_off_exits_4_before_building_a_driver(monkeypatch, capsys):
    monkeypatch.setattr(proj, "get_settings", lambda: _settings(False))
    monkeypatch.setitem(sys.modules, "neo4j", None)
    assert cli.main(["project"]) == 4
    err = capsys.readouterr().err
    assert "ONTOLOGY_PROJECT_ENABLED" in err and "neo4j package" not in err


def test_cli_dry_run_with_flag_off_is_allowed(monkeypatch, capsys):
    rec = Recorder()
    _patch_cli(monkeypatch, project=rec, flag=False)
    assert cli.main(["project", "--dry-run"]) == 0 and rec.calls == [(True, False)]
    _no_secret(capsys)


def test_cli_project_without_driver_exits_1(monkeypatch, capsys):
    def no_driver():
        raise proj.ProjectionError("neo4j package not installed")

    monkeypatch.setattr(proj, "get_settings", lambda: _settings(True))
    monkeypatch.setattr(proj, "build_driver", no_driver)
    assert cli.main(["project", "--dry-run"]) == 1
    assert "neo4j package not installed" in capsys.readouterr().err


def test_cli_verify_exit_codes_targets_and_invalid_rows(monkeypatch, capsys):
    clean = proj.VerifyReport()
    dirty = proj.VerifyReport(missing_in_graph=[("BROADER", "a", "b")], extra_in_graph=[("IN_DOMAIN", "c", "Linux")],
                              unprojectable=[("IN_DOMAIN", "g", "Linux")], ok=False)
    invalid = proj.VerifyReport(invalid_count=2, unprojectable_invalid=[("BROADER", "a", "b", "cycle")])
    _patch_cli(monkeypatch, verify=lambda driver: clean)
    assert cli.main(["verify", "--strict"]) == 0
    out = _no_secret(capsys).out
    assert "neo4j: neo.example:7687" in out
    assert "ok=true missing_in_graph=0 extra_in_graph=0 unprojectable=0 unprojectable_invalid=0" in out.splitlines()
    d = _patch_cli(monkeypatch, verify=lambda driver: dirty)
    assert cli.main(["verify"]) == 0
    out = capsys.readouterr().out
    assert "ok=false missing_in_graph=1 extra_in_graph=1 unprojectable=1 unprojectable_invalid=0" in out.splitlines()
    assert "  missing_in_graph\tBROADER\ta\tb" in out and "  extra_in_graph\tIN_DOMAIN\tc\tLinux" in out
    assert cli.main(["verify", "--strict"]) == 1 and d.closed is True
    capsys.readouterr()
    _patch_cli(monkeypatch, verify=lambda driver: invalid)
    assert cli.main(["verify"]) == 0
    out = capsys.readouterr().out
    assert "unprojectable_invalid=2" in out and "  unprojectable_invalid\tBROADER\ta\tb\tcycle" in out
    assert cli.main(["verify", "--strict"]) == 1
