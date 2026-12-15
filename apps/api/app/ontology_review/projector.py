"""Projection of the expert-confirmed ontology facts (Postgres) onto Neo4j.

Source of truth: `ontology_proposals` rows with status='confirmed' (value = COALESCE(current_value, value)).
Target: `(Component)-[:IN_DOMAIN {tag:'CONFIRMED'}]->(Domain)` and
`(Component)-[:BROADER {tag:'CONFIRMED'}]->(Component)`. The job computes the difference between the two
and applies only that difference, in ONE Neo4j transaction, so it is idempotent and a changed parent
(old BROADER edge removed, new one added) is never half applied.

Safety rules (each is pinned by tests):
- Only relationships with `r.tag = 'CONFIRMED'` are ever deleted; nodes are never deleted.
- Component nodes are MATCHed, never created; Domain nodes are MERGEd from `ontology_domains`.
- Every value is a query parameter; labels and relation types are literals in this file.
- Writing runs under the same non-blocking Postgres advisory lock as the graph sync, and only when
  ONTOLOGY_PROJECT_ENABLED is on. `dry_run` and `verify` are read-only and need neither.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, NamedTuple, Optional

from sqlalchemy import func, select, text

from app.graph.neo4j_client import _ensure_constraints_tx
from app.graph.sync_cli import _ADVISORY_LOCK_KEY
from app.ontology.validator import _wrap
from app.settings import get_settings

logger = logging.getLogger("citec.ontology_review.projector")

IN_DOMAIN = "IN_DOMAIN"
BROADER = "BROADER"
PROJECTED_RELATIONS = (IN_DOMAIN, BROADER)
_KIND_TO_REL = {"component_domain": IN_DOMAIN, "component_broader": BROADER}
_TIMEOUT_S = 60.0


class ProjectionError(RuntimeError):
    """Postgres/Neo4j failure or missing driver; the message is safe to print."""


class ProjectionDisabled(ProjectionError):
    """ONTOLOGY_PROJECT_ENABLED is off and a write was requested."""


class DesiredEdge(NamedTuple):
    rel: str
    child: str
    target: str  # Domain key for IN_DOMAIN, parent canonical_name for BROADER
    proposal_id: str = ""


@dataclass
class DesiredState:
    edges: list[DesiredEdge]
    domains: list[dict[str, Any]]  # {key, label, sort_order, active}


@dataclass
class Plan:
    add: list[DesiredEdge]
    remove: list[tuple[str, str, str]]  # (rel, child, target) CONFIRMED edges to delete
    dedupe: list[tuple[str, str, str, int]]  # (rel, child, target, copies) keep one copy
    domains: list[dict[str, Any]]  # Domain rows to MERGE (missing or different)


@dataclass
class ProjectionReport:
    added: int = 0
    removed: int = 0
    unchanged: int = 0
    skipped_lock: bool = False
    skipped_missing_component: int = 0
    domains_merged: int = 0
    skipped_unknown_domain: int = 0
    missing_components: list[str] = field(default_factory=list)
    skipped_cycle: list[str] = field(default_factory=list)
    skipped_conflict: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass
class VerifyReport:
    missing_in_graph: list[tuple[str, str, str]] = field(default_factory=list)
    extra_in_graph: list[tuple[str, str, str]] = field(default_factory=list)
    unprojectable: list[tuple[str, str, str]] = field(default_factory=list)  # confirmed, but Component node absent
    ok: bool = True


# ------------------------------------------------------------------ Cypher (fixed text; data only via parameters)

_READ_COMPONENTS = "MATCH (c:Component) WHERE c.canonical_name IN $names RETURN c.canonical_name AS name"
_READ_DOMAINS = "MATCH (d:Domain) RETURN d.key AS key, d.label AS label, d.sort_order AS sort_order, d.active AS active"
_READ_IN_DOMAIN = (
    "MATCH (a:Component)-[r:IN_DOMAIN]->(b:Domain) WHERE r.tag = 'CONFIRMED' "
    "RETURN a.canonical_name AS child, b.key AS target, count(r) AS copies"
)
_READ_BROADER = (
    "MATCH (a:Component)-[r:BROADER]->(b:Component) WHERE r.tag = 'CONFIRMED' "
    "RETURN a.canonical_name AS child, b.canonical_name AS target, count(r) AS copies"
)
_MERGE_DOMAINS = (
    "UNWIND $rows AS row MERGE (d:Domain {key: row.key}) "
    "SET d.label = row.label, d.sort_order = row.sort_order, d.active = row.active"
)
_DELETE_IN_DOMAIN = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child})-[r:IN_DOMAIN]->(b:Domain {key: row.target}) "
    "WHERE r.tag = 'CONFIRMED' DELETE r"
)
_DELETE_BROADER = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child})-[r:BROADER]->(b:Component {canonical_name: row.target}) "
    "WHERE r.tag = 'CONFIRMED' DELETE r"
)
_DEDUPE_IN_DOMAIN = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child})-[r:IN_DOMAIN]->(b:Domain {key: row.target}) "
    "WHERE r.tag = 'CONFIRMED' WITH row, collect(r) AS rs WHERE size(rs) > 1 "
    "FOREACH (x IN tail(rs) | DELETE x)"
)
_DEDUPE_BROADER = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child})-[r:BROADER]->(b:Component {canonical_name: row.target}) "
    "WHERE r.tag = 'CONFIRMED' WITH row, collect(r) AS rs WHERE size(rs) > 1 "
    "FOREACH (x IN tail(rs) | DELETE x)"
)
_MERGE_IN_DOMAIN = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child}) MATCH (b:Domain {key: row.target}) "
    "MERGE (a)-[r:IN_DOMAIN {tag: 'CONFIRMED'}]->(b) "
    "ON CREATE SET r.proposal_id = row.proposal_id, r.projected_at = $projected_at"
)
_MERGE_BROADER = (
    "UNWIND $rows AS row "
    "MATCH (a:Component {canonical_name: row.child}) MATCH (b:Component {canonical_name: row.target}) "
    "MERGE (a)-[r:BROADER {tag: 'CONFIRMED'}]->(b) "
    "ON CREATE SET r.proposal_id = row.proposal_id, r.projected_at = $projected_at"
)

_READ_BY_REL = {IN_DOMAIN: _READ_IN_DOMAIN, BROADER: _READ_BROADER}
_DELETE_BY_REL = {IN_DOMAIN: _DELETE_IN_DOMAIN, BROADER: _DELETE_BROADER}
_DEDUPE_BY_REL = {IN_DOMAIN: _DEDUPE_IN_DOMAIN, BROADER: _DEDUPE_BROADER}
_MERGE_BY_REL = {IN_DOMAIN: _MERGE_IN_DOMAIN, BROADER: _MERGE_BROADER}


# ------------------------------------------------------------------ Postgres side

def read_desired_state(session_factory=None) -> DesiredState:
    """Confirmed facts and domains, read in a READ ONLY transaction (nothing is written to Postgres)."""
    from app.db.models import OntologyDomain, OntologyProposal
    from app.db.session import get_session_factory

    factory = session_factory or get_session_factory()
    session = factory()
    try:
        session.execute(text("SET TRANSACTION READ ONLY"))
        rows = session.execute(
            select(OntologyProposal.kind, OntologyProposal.subject,
                   func.coalesce(OntologyProposal.current_value, OntologyProposal.value).label("v"),
                   OntologyProposal.id)
            .where(OntologyProposal.status == "confirmed")
            .order_by(OntologyProposal.kind, OntologyProposal.subject, OntologyProposal.id)
        ).all()
        domains = session.execute(
            select(OntologyDomain.key, OntologyDomain.label, OntologyDomain.sort_order, OntologyDomain.active)
            .order_by(OntologyDomain.sort_order, OntologyDomain.key)
        ).all()
    finally:
        session.rollback()
        session.close()
    edges = [DesiredEdge(_KIND_TO_REL[r.kind], r.subject, r.v, r.id) for r in rows if r.kind in _KIND_TO_REL]
    return DesiredState(
        edges=edges,
        domains=[{"key": d.key, "label": d.label, "sort_order": d.sort_order, "active": d.active} for d in domains],
    )


# ------------------------------------------------------------------ planning (pure)

def _cycle_members(parents: dict[str, str]) -> set[str]:
    """Children that sit on a BROADER cycle (parents: child -> single parent). Self loops included."""
    members: set[str] = set()
    for start in parents:
        seen = [start]
        cur = parents.get(start)
        while cur is not None and cur not in seen:
            seen.append(cur)
            cur = parents.get(cur)
        if cur == start:
            members.update(seen)
    return members


def _screen(state: DesiredState, present: Optional[set[str]], report: ProjectionReport) -> list[DesiredEdge]:
    """Drop what must not be projected (unknown domain, conflicting parents, cycles, missing Components)."""
    known_domains = {d["key"] for d in state.domains}
    edges: list[DesiredEdge] = []
    for e in state.edges:
        if e.rel == IN_DOMAIN and e.target not in known_domains:
            report.skipped_unknown_domain += 1
            continue
        edges.append(e)

    by_child: dict[str, set[str]] = {}
    for e in edges:
        if e.rel == BROADER:
            by_child.setdefault(e.child, set()).add(e.target)
    conflicts = {c for c, ps in by_child.items() if len(ps) > 1}
    report.skipped_conflict = sorted(conflicts)
    edges = [e for e in edges if not (e.rel == BROADER and e.child in conflicts)]

    parents = {e.child: e.target for e in edges if e.rel == BROADER}
    cyc = _cycle_members(parents)
    report.skipped_cycle = sorted(cyc)
    edges = [e for e in edges if not (e.rel == BROADER and e.child in cyc)]

    if present is None:
        return edges
    kept: list[DesiredEdge] = []
    missing: set[str] = set()
    for e in edges:
        needed = [e.child] + ([e.target] if e.rel == BROADER else [])
        absent = [n for n in needed if n not in present]
        if absent:
            missing.update(absent)
            report.skipped_missing_component += 1
        else:
            kept.append(e)
    report.missing_components = sorted(missing)
    return kept


def _component_names(state: DesiredState) -> list[str]:
    names = {e.child for e in state.edges}
    names.update(e.target for e in state.edges if e.rel == BROADER)
    return sorted(names)


def _make_plan(
    desired: list[DesiredEdge], existing: dict[tuple[str, str, str], int],
    state_domains: list[dict[str, Any]], graph_domains: dict[str, dict[str, Any]],
    report: ProjectionReport,
) -> Plan:
    want = {(e.rel, e.child, e.target): e for e in desired}
    add = [want[k] for k in sorted(want) if k not in existing]
    remove = sorted(k for k in existing if k not in want)
    dedupe = sorted((*k, n) for k, n in existing.items() if k in want and n > 1)
    changed = [d for d in state_domains if graph_domains.get(d["key"]) != d]
    report.added = len(add)
    report.removed = len(remove) + sum(n - 1 for *_, n in dedupe)
    report.unchanged = sum(1 for k in want if k in existing)
    report.domains_merged = len(changed)
    return Plan(add=add, remove=remove, dedupe=dedupe, domains=changed)


# ------------------------------------------------------------------ Neo4j side

def _read_graph(driver, names: list[str]):
    with driver.session(default_access_mode="READ") as s:
        present = {r["name"] for r in s.run(_wrap(_READ_COMPONENTS, _TIMEOUT_S), names=names)}
        graph_domains = {
            r["key"]: {"key": r["key"], "label": r["label"], "sort_order": r["sort_order"], "active": r["active"]}
            for r in s.run(_wrap(_READ_DOMAINS, _TIMEOUT_S))
        }
        existing: dict[tuple[str, str, str], int] = {}
        for rel in PROJECTED_RELATIONS:
            for r in s.run(_wrap(_READ_BY_REL[rel], _TIMEOUT_S)):
                existing[(rel, r["child"], r["target"])] = int(r["copies"])
    return present, graph_domains, existing


def _rows(items) -> list[dict[str, Any]]:
    return [{"child": c, "target": t} for c, t in items]


def _timed_tx(fn):
    """Server-side timeout for a managed transaction (Query objects only work with session.run)."""
    try:
        from neo4j import unit_of_work
    except ImportError:
        return fn
    return unit_of_work(timeout=_TIMEOUT_S)(fn)


def _apply_tx(tx, plan: Plan, projected_at: str) -> None:
    """All writes of one projection, in the caller's transaction (removals before additions)."""
    if plan.domains:
        tx.run(_MERGE_DOMAINS, rows=plan.domains)
    for rel in PROJECTED_RELATIONS:
        gone = [(c, t) for r, c, t in plan.remove if r == rel]
        if gone:
            tx.run(_DELETE_BY_REL[rel], rows=_rows(gone))
        dups = [(c, t) for r, c, t, _n in plan.dedupe if r == rel]
        if dups:
            tx.run(_DEDUPE_BY_REL[rel], rows=_rows(dups))
    for rel in PROJECTED_RELATIONS:
        new = [{"child": e.child, "target": e.target, "proposal_id": e.proposal_id} for e in plan.add if e.rel == rel]
        if new:
            tx.run(_MERGE_BY_REL[rel], rows=new, projected_at=projected_at)


def project_state(driver, state: DesiredState, *, dry_run: bool = False, now: Optional[datetime] = None) -> ProjectionReport:
    """Diff `state` against the graph and apply the difference (no lock, no flag — see `project`)."""
    report = ProjectionReport(dry_run=dry_run)
    try:
        present, graph_domains, existing = _read_graph(driver, _component_names(state))
        desired = _screen(state, present, report)
        plan = _make_plan(desired, existing, state.domains, graph_domains, report)
        if dry_run:
            return report
        _ensure_constraints(driver)  # Domain.key uniqueness (idempotent) before any Domain MERGE
        if not (plan.add or plan.remove or plan.dedupe or plan.domains):
            return report
        stamp = (now or datetime.now(timezone.utc)).isoformat()
        with driver.session() as s:
            s.execute_write(_timed_tx(_apply_tx), plan, stamp)
    except ProjectionError:
        raise
    except Exception as exc:  # noqa: BLE001 — typed, printable error instead of a raw driver exception
        raise ProjectionError(f"{type(exc).__name__}: {exc}") from exc
    return report


def _ensure_constraints(driver) -> None:
    with driver.session() as s:
        s.execute_write(_ensure_constraints_tx)


def verify_state(driver, state: DesiredState) -> VerifyReport:
    scratch = ProjectionReport()
    try:
        present, _domains, existing = _read_graph(driver, _component_names(state))
        desired = _screen(state, present, scratch)
        every = _screen(state, None, ProjectionReport())
    except ProjectionError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProjectionError(f"{type(exc).__name__}: {exc}") from exc
    want = {(e.rel, e.child, e.target) for e in desired}
    projectable = {(e.rel, e.child, e.target) for e in every} - want
    have = {k for k in existing}
    dup = {k for k, n in existing.items() if n > 1}
    missing = sorted(want - have)
    extra = sorted((have - want) | dup)
    return VerifyReport(
        missing_in_graph=missing, extra_in_graph=extra, unprojectable=sorted(projectable),
        ok=not missing and not extra,
    )


# ------------------------------------------------------------------ public API

def _bind_of(session_factory):
    from app.db.session import get_engine

    return (getattr(session_factory, "kw", None) or {}).get("bind") or get_engine()


def project(driver, session_factory=None, *, dry_run: bool = False) -> ProjectionReport:
    if not dry_run and not get_settings().ontology_project_enabled:
        raise ProjectionDisabled("ONTOLOGY_PROJECT_ENABLED is off; refusing to write (use --dry-run or verify)")
    try:
        state = read_desired_state(session_factory)
    except Exception as exc:  # noqa: BLE001
        raise ProjectionError(f"Postgres read failed: {type(exc).__name__}: {exc}") from exc
    if dry_run:
        return project_state(driver, state, dry_run=True)

    # Dedicated connection that holds the session-level advisory lock for the whole write (as sync_cli does);
    # Postgres releases it by itself if this process dies.
    try:
        lock_conn = _bind_of(session_factory).connect()
        got = lock_conn.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (_ADVISORY_LOCK_KEY,)).scalar()
    except Exception as exc:  # noqa: BLE001
        raise ProjectionError(f"Postgres lock failed: {type(exc).__name__}: {exc}") from exc
    if not got:
        lock_conn.close()
        return ProjectionReport(skipped_lock=True)
    try:
        return project_state(driver, state)
    finally:
        try:
            lock_conn.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (_ADVISORY_LOCK_KEY,))
        finally:
            lock_conn.close()


def verify(driver, session_factory=None) -> VerifyReport:
    """Read-only comparison; allowed whether or not ONTOLOGY_PROJECT_ENABLED is on."""
    try:
        state = read_desired_state(session_factory)
    except Exception as exc:  # noqa: BLE001
        raise ProjectionError(f"Postgres read failed: {type(exc).__name__}: {exc}") from exc
    return verify_state(driver, state)


def build_driver():
    """Neo4j driver from NEO4J_URI/NEO4J_USERNAME/NEO4J_PASSWORD; the neo4j package is imported lazily."""
    try:
        from neo4j import GraphDatabase
    except ImportError as exc:
        raise ProjectionError("neo4j package not installed (it is in requirements.txt, not requirements-ci.txt)") from exc
    s = get_settings()
    return GraphDatabase.driver(s.neo4j_uri, auth=(s.neo4j_username, s.neo4j_password))
