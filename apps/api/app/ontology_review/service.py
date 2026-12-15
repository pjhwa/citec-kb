"""Ontology review store: proposal -> verdict (append-only) -> confirmed state.

All SQL goes through SQLAlchemy with bound parameters. Every failure a caller can cause is an
OntologyError(status_code, detail); a failed verdict rolls back as a whole (verdict row, nonce
consumption, status changes).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.exc import IntegrityError

from app.db.models import (
    LexiconTerm,
    OntologyDomain,
    OntologyExpert,
    OntologyNonce,
    OntologyProposal,
    OntologyVerdict,
)
from app.db.session import session_scope

NONCE_TTL_SECONDS = 60
KINDS = ("component_domain", "component_broader")
STATUSES = ("proposed", "confirmed", "rejected", "revoked", "superseded")
SORTS = ("recent", "mentions")
_MAX_LIMIT = 500
_BROADER_LOCK_NAME = "ontology_review.confirm"

# verdict -> (allowed source statuses, resulting status). `superseded` is never reached by a verdict:
# it is applied by the service to the previous confirmed parent of the same subject (component_broader).
_TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "confirm": (frozenset({"proposed"}), "confirmed"),
    "modify": (frozenset({"proposed"}), "confirmed"),
    "reject": (frozenset({"proposed"}), "rejected"),
    "revoke": (frozenset({"confirmed"}), "revoked"),
}
_RATIONALE_REQUIRED = frozenset({"reject", "modify"})


class OntologyError(Exception):
    """A caller-visible failure (maps to an HTTP status in the router)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(d: Optional[datetime]) -> Optional[str]:
    return d.isoformat() if d else None


def _norm_name(name: Optional[str]) -> str:
    return " ".join((name or "").split()).casefold()


def _clean(value: Optional[str]) -> Optional[str]:
    v = (value or "").strip()
    return v or None


def fingerprint(kind: str, subject: str, value: str, evidence: dict[str, Any]) -> str:
    """sha256(kind|subject|value|canonical evidence JSON). Same inputs -> same fingerprint."""
    ev = json.dumps(evidence or {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256("|".join([kind, subject, value, ev]).encode()).hexdigest()


# ---------------------------------------------------------------- serializers

def _proposal_dict(p: OntologyProposal) -> dict[str, Any]:
    return {
        "id": p.id, "kind": p.kind, "subject": p.subject, "value": p.value, "domain_key": p.domain_key,
        "status": p.status, "proposer_kind": p.proposer_kind, "proposer_detail": p.proposer_detail or {},
        "confidence": p.confidence, "evidence": p.evidence or {}, "fingerprint": p.fingerprint,
        "current_value": p.current_value, "created_at": _iso(p.created_at), "updated_at": _iso(p.updated_at),
    }


def _verdict_dict(v: OntologyVerdict) -> dict[str, Any]:
    return {
        "id": v.id, "proposal_id": v.proposal_id, "verdict": v.verdict, "final_value": v.final_value,
        "rationale": v.rationale, "decided_by": v.decided_by, "auth_via": v.auth_via,
        "acted_as_admin": v.acted_as_admin, "nonce_id": v.nonce_id, "decided_at": _iso(v.decided_at),
    }


def _expert_dict(e: OntologyExpert) -> dict[str, Any]:
    return {
        "id": e.id, "domain_key": e.domain_key, "principal_name": e.principal_name, "active": e.active,
        "added_by": e.added_by, "added_at": _iso(e.added_at),
    }


# ---------------------------------------------------------------- reads

def list_domains() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(OntologyDomain).order_by(OntologyDomain.sort_order, OntologyDomain.key)).all()
        return [{"key": d.key, "label": d.label, "sort_order": d.sort_order, "active": d.active} for d in rows]


def list_proposals(
    domain: Optional[str] = None, status: Optional[str] = None, kind: Optional[str] = None,
    sort: str = "recent", limit: int = 50, offset: int = 0,
) -> dict[str, Any]:
    if kind is not None and kind not in KINDS:
        raise OntologyError(400, f"unknown kind {kind!r}")
    if status is not None and status not in STATUSES:
        raise OntologyError(400, f"unknown status {status!r}")
    if sort not in SORTS:
        raise OntologyError(400, f"unknown sort {sort!r}")
    if not isinstance(limit, int) or not 1 <= limit <= _MAX_LIMIT:
        raise OntologyError(400, f"limit must be 1..{_MAX_LIMIT}")
    if not isinstance(offset, int) or offset < 0:
        raise OntologyError(400, "offset must be >= 0")
    conds = []
    if domain is not None:
        conds.append(OntologyProposal.domain_key == domain)
    if status is not None:
        conds.append(OntologyProposal.status == status)
    if kind is not None:
        conds.append(OntologyProposal.kind == kind)
    mentions_txt = OntologyProposal.evidence["doc_mentions"].astext
    mentions = case((mentions_txt.op("~")(r"^\d{1,9}$"), cast(mentions_txt, Integer)), else_=0)
    if sort == "mentions":
        order = [mentions.desc(), OntologyProposal.created_at.desc(), OntologyProposal.id]
    else:
        order = [OntologyProposal.created_at.desc(), OntologyProposal.id]
    with session_scope() as s:
        total = s.scalar(select(func.count()).select_from(OntologyProposal).where(*conds))
        rows = s.scalars(select(OntologyProposal).where(*conds).order_by(*order).limit(limit).offset(offset)).all()
        return {"items": [_proposal_dict(p) for p in rows], "total": total, "limit": limit, "offset": offset}


def get_proposal(proposal_id: str) -> dict[str, Any]:
    with session_scope() as s:
        p = s.get(OntologyProposal, proposal_id)
        if not p:
            raise OntologyError(404, "proposal not found")
        vs = s.scalars(
            select(OntologyVerdict).where(OntologyVerdict.proposal_id == proposal_id)
            .order_by(OntologyVerdict.decided_at, OntologyVerdict.id)
        ).all()
        out = _proposal_dict(p)
        out["verdicts"] = [_verdict_dict(v) for v in vs]
        return out


def confirmed_state() -> list[dict[str, Any]]:
    """Current confirmed facts: status='confirmed' proposals with value = COALESCE(current_value, value)."""
    with session_scope() as s:
        rows = s.execute(
            select(OntologyProposal.kind, OntologyProposal.subject,
                   func.coalesce(OntologyProposal.current_value, OntologyProposal.value).label("v"),
                   OntologyProposal.domain_key, OntologyProposal.id)
            .where(OntologyProposal.status == "confirmed")
            .order_by(OntologyProposal.kind, OntologyProposal.subject, OntologyProposal.id)
        ).all()
        return [{"kind": r.kind, "subject": r.subject, "value": r.v, "domain_key": r.domain_key,
                 "proposal_id": r.id} for r in rows]


def metrics() -> dict[str, Any]:
    with session_scope() as s:
        domains = s.scalars(select(OntologyDomain).order_by(OntologyDomain.sort_order, OntologyDomain.key)).all()
        counts = {(d, st): n for d, st, n in s.execute(
            select(OntologyProposal.domain_key, OntologyProposal.status, func.count())
            .group_by(OntologyProposal.domain_key, OntologyProposal.status)).all()}
        experts = {d: n for d, n in s.execute(
            select(OntologyExpert.domain_key, func.count()).where(OntologyExpert.active.is_(True))
            .group_by(OntologyExpert.domain_key)).all()}
        out_domains = []
        totals = {st: 0 for st in STATUSES}
        for d in domains:
            c = {st: counts.get((d.key, st), 0) for st in STATUSES}
            for st, n in c.items():
                totals[st] += n
            out_domains.append({"key": d.key, "label": d.label, "active": d.active, "counts": c,
                                "experts": experts.get(d.key, 0)})
        return {
            "domains": out_domains,
            "domains_without_experts": [d["key"] for d in out_domains if d["active"] and d["experts"] == 0],
            "totals": totals,
        }


# ---------------------------------------------------------------- nonce

def issue_nonce(proposal_id: str, actor: str) -> dict[str, Any]:
    actor_name = _clean(actor)
    if not actor_name:
        raise OntologyError(400, "actor is required")
    with session_scope() as s:
        p = s.get(OntologyProposal, proposal_id)
        if not p:
            raise OntologyError(404, "proposal not found")
        if p.status not in ("proposed", "confirmed"):
            raise OntologyError(409, f"proposal is {p.status}; no verdict is possible")
        n = OntologyNonce(proposal_id=proposal_id, issued_to=actor_name,
                          expires_at=_now() + timedelta(seconds=NONCE_TTL_SECONDS))
        s.add(n)
        s.flush()
        return {"nonce": n.id, "expires_at": _iso(n.expires_at), "ttl_seconds": NONCE_TTL_SECONDS}


def _consume_nonce(s, proposal_id: str, nonce: Optional[str], actor: str) -> OntologyNonce:
    """Single-use, unexpired, scoped to this proposal and to the actor it was issued to."""
    n = s.get(OntologyNonce, nonce, with_for_update=True) if nonce else None
    if (not n or n.proposal_id != proposal_id or n.used_at is not None or n.expires_at < _now()
            or _norm_name(n.issued_to) != _norm_name(actor)):
        raise OntologyError(403, "invalid, expired or already used nonce")
    n.used_at = _now()
    return n


# ---------------------------------------------------------------- verdict

def _domain_components(s, domain_key: str) -> set[str]:
    """Interpretation of 'existing component of the same domain' (used by `modify`).

    A name counts when it is a lexicon_terms.canonical AND it is the subject of at least one proposal
    (either kind) routed to `domain_key` whose status is proposed or confirmed. Closed proposals
    (rejected/revoked/superseded) do not count; being only the *value* of a broader proposal does not count.
    """
    subjects = select(OntologyProposal.subject).where(
        OntologyProposal.domain_key == domain_key, OntologyProposal.status.in_(("proposed", "confirmed")))
    return set(s.scalars(select(LexiconTerm.canonical).where(LexiconTerm.canonical.in_(subjects))).all())


def _assert_no_cycle(s, subject: str, new_parent: str) -> None:
    parents = dict(s.execute(
        select(OntologyProposal.subject, func.coalesce(OntologyProposal.current_value, OntologyProposal.value))
        .where(OntologyProposal.kind == "component_broader", OntologyProposal.status == "confirmed")).all())
    cur: Optional[str] = new_parent
    seen: set[str] = set()
    while cur is not None and cur not in seen:
        if cur == subject:
            raise OntologyError(422, f"cycle: {new_parent!r} already sits below {subject!r}")
        seen.add(cur)
        cur = parents.get(cur)


def record_verdict(
    proposal_id: str, verdict: str, *, final_value: Optional[str] = None, rationale: Optional[str] = None,
    decided_by: str, auth_via: str, nonce: Optional[str], acted_as_admin: bool = False,
) -> dict[str, Any]:
    if verdict not in _TRANSITIONS:
        raise OntologyError(400, f"unknown verdict {verdict!r}")
    decided_by = _clean(decided_by) or ""
    auth_via = _clean(auth_via) or ""
    if not decided_by:
        raise OntologyError(400, "decided_by is required")
    if not auth_via:
        raise OntologyError(400, "auth_via is required")
    rationale = _clean(rationale)
    final_value = _clean(final_value)
    if verdict in _RATIONALE_REQUIRED and not rationale:
        raise OntologyError(400, f"rationale is required for {verdict}")
    if verdict == "modify" and not final_value:
        raise OntologyError(400, "final_value is required for modify")
    if verdict != "modify" and final_value is not None:
        raise OntologyError(400, "final_value is only allowed for modify")

    with session_scope() as s:
        if verdict in ("confirm", "modify"):
            # Serialise all confirmations so concurrent component_broader confirms can neither close a cycle
            # nor leave two confirmed parents for one subject. Taken before the row lock (fixed order).
            s.execute(select(func.pg_advisory_xact_lock(func.hashtext(_BROADER_LOCK_NAME))))
        p = s.get(OntologyProposal, proposal_id, with_for_update=True)
        if not p:
            raise OntologyError(404, "proposal not found")
        allowed, new_status = _TRANSITIONS[verdict]
        if p.status not in allowed:
            raise OntologyError(409, f"proposal is {p.status}; {verdict} is not allowed")
        nonce_row = _consume_nonce(s, proposal_id, nonce, decided_by)

        if verdict == "modify":
            if p.kind != "component_broader":
                raise OntologyError(422, "modify is only possible for component_broader")
            if final_value == p.subject or final_value not in _domain_components(s, p.domain_key):
                raise OntologyError(
                    422, f"final_value must be an existing component of domain {p.domain_key!r} other than the subject")

        superseded: list[str] = []
        if p.kind == "component_broader" and verdict in ("confirm", "modify"):
            new_parent = final_value if verdict == "modify" else p.value
            _assert_no_cycle(s, p.subject, new_parent)
            old = s.scalars(
                select(OntologyProposal).where(
                    OntologyProposal.kind == "component_broader", OntologyProposal.subject == p.subject,
                    OntologyProposal.status == "confirmed", OntologyProposal.id != p.id)
                .order_by(OntologyProposal.id).with_for_update()).all()
            for o in old:
                o.status = "superseded"
                superseded.append(o.id)
            s.flush()  # free the open-proposal slots before p becomes confirmed

        v = OntologyVerdict(
            proposal_id=p.id, verdict=verdict, final_value=final_value, rationale=rationale,
            decided_by=decided_by, auth_via=auth_via, acted_as_admin=bool(acted_as_admin), nonce_id=nonce_row.id)
        s.add(v)
        p.status = new_status
        if verdict == "modify":
            p.current_value = final_value
        s.flush()
        return {"proposal": _proposal_dict(p), "verdict": _verdict_dict(v), "superseded": superseded}


# ---------------------------------------------------------------- human proposal

def create_human_proposal(
    kind: str, subject: str, value: str, domain_key: str, rationale: str, proposed_by: str,
) -> dict[str, Any]:
    if kind not in KINDS:
        raise OntologyError(400, f"unknown kind {kind!r}")
    subject, value, domain_key = _clean(subject), _clean(value), _clean(domain_key)
    rationale, proposed_by = _clean(rationale), _clean(proposed_by)
    if not subject or not value or not domain_key:
        raise OntologyError(400, "subject, value and domain_key are required")
    if not rationale:
        raise OntologyError(400, "rationale is required")
    if not proposed_by:
        raise OntologyError(400, "proposed_by is required")
    if kind == "component_domain" and value != domain_key:
        raise OntologyError(400, "for component_domain, value must equal domain_key")
    if kind == "component_broader" and value == subject:
        raise OntologyError(400, "a component cannot be its own broader")
    evidence = {"rationale": rationale, "proposed_by": proposed_by}
    with session_scope() as s:
        dom = s.get(OntologyDomain, domain_key)
        if not dom or not dom.active:
            raise OntologyError(400, f"unknown or inactive domain {domain_key!r}")
        exists = s.scalar(select(OntologyProposal.id).where(
            OntologyProposal.kind == kind, OntologyProposal.subject == subject, OntologyProposal.value == value,
            OntologyProposal.status.in_(("proposed", "confirmed"))))
        if exists:
            raise OntologyError(409, "an open proposal for the same (kind, subject, value) already exists")
        p = OntologyProposal(
            kind=kind, subject=subject, value=value, domain_key=domain_key, proposer_kind="human",
            proposer_detail={"proposed_by": proposed_by}, evidence=evidence,
            fingerprint=fingerprint(kind, subject, value, evidence))
        s.add(p)
        try:
            s.flush()
        except IntegrityError as e:  # lost a race against the partial unique index
            raise OntologyError(409, "an open proposal for the same (kind, subject, value) already exists") from e
        return _proposal_dict(p)


# ---------------------------------------------------------------- experts

def _find_expert(s, domain_key: str, name: str) -> Optional[OntologyExpert]:
    return s.scalar(select(OntologyExpert).where(
        OntologyExpert.domain_key == domain_key,
        func.lower(OntologyExpert.principal_name) == name.casefold()))


def add_expert(domain_key: str, principal_name: str, added_by: str) -> dict[str, Any]:
    name, by = _clean(principal_name), _clean(added_by)
    if not name or not by:
        raise OntologyError(400, "principal_name and added_by are required")
    with session_scope() as s:
        if not s.get(OntologyDomain, domain_key):
            raise OntologyError(404, f"domain {domain_key!r} not found")
        e = _find_expert(s, domain_key, name)
        if e is not None:
            if e.active:
                raise OntologyError(409, "expert already registered for this domain")
            e.active, e.added_by, e.added_at = True, by, _now()
        else:
            e = OntologyExpert(domain_key=domain_key, principal_name=name, added_by=by)
            s.add(e)
        try:
            s.flush()
        except IntegrityError as ex:
            raise OntologyError(409, "expert already registered for this domain") from ex
        return _expert_dict(e)


def remove_expert(domain_key: str, principal_name: str) -> dict[str, Any]:
    """Soft delete: active=false (history stays)."""
    name = _clean(principal_name)
    with session_scope() as s:
        e = _find_expert(s, domain_key, name) if name else None
        if e is None or not e.active:
            raise OntologyError(404, "active expert not found")
        e.active = False
        s.flush()
        return _expert_dict(e)


def list_experts(domain_key: Optional[str] = None, include_inactive: bool = False) -> list[dict[str, Any]]:
    q = select(OntologyExpert).order_by(OntologyExpert.domain_key, func.lower(OntologyExpert.principal_name))
    if domain_key is not None:
        q = q.where(OntologyExpert.domain_key == domain_key)
    if not include_inactive:
        q = q.where(OntologyExpert.active.is_(True))
    with session_scope() as s:
        return [_expert_dict(e) for e in s.scalars(q).all()]
