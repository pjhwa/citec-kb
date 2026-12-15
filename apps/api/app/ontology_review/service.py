"""Ontology review store: proposal -> verdict (append-only) -> confirmed state.

All SQL goes through SQLAlchemy with bound parameters. Every failure a caller can cause is an
OntologyError(status_code, detail); a failed verdict rolls back as a whole (verdict row, nonce
consumption, status changes).
"""

from __future__ import annotations

import functools
import hashlib
import json
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.exc import DataError, IntegrityError, StatementError

from app.db.models import (
    Chunk,
    Document,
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
_CONTEXT_MAX_LIMIT = 5
_CONTEXT_SCAN_CAP = 1000  # same bound as proposers.DOC_MENTION_CAP: first N matching chunks by id
_CONTEXT_NAME_LIMIT = 8  # canonical + up to 7 variants, as in proposers.count_doc_mentions
_SNIPPET_MAX = 300
# Advisory-lock names. Postgres hashtext() values on PG16 (a DB test pins them and checks they differ
# from each other and from the other advisory keys in the codebase):
#   hashtext('ontology_review.confirm')  = 1597595853
#   hashtext('ontology_review.generate') = 486951231   (taken in proposers.generate_proposals)
_BROADER_LOCK_NAME = "ontology_review.confirm"

# Column sizes (see migration 0027) + rationale cap. Longer input is a 400, never a DB DataError.
_MAX_ID = 64
_MAX_NAME = 256  # subject / value / final_value
_MAX_DOMAIN = 64
_MAX_PRINCIPAL = 128  # principal_name / decided_by / added_by / proposed_by / actor
_MAX_AUTH_VIA = 16
_MAX_RATIONALE = 4000
_MAX_QUERY = 128  # `q` of GET /components and GET /proposals
_COMPONENTS_DEFAULT_LIMIT = 20
_COMPONENTS_MAX_LIMIT = 50
_COMPONENT_VARIANTS_SHOWN = 5
PROPOSER_KINDS = ("rule", "llm", "human")

# verdict -> (allowed source statuses, resulting status). `superseded` is never reached by a verdict:
# it is applied by the service to the previous confirmed parent of the same subject (component_broader).
_TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "confirm": (frozenset({"proposed"}), "confirmed"),
    "modify": (frozenset({"proposed"}), "confirmed"),
    "reject": (frozenset({"proposed"}), "rejected"),
    "revoke": (frozenset({"confirmed"}), "revoked"),
}
_RATIONALE_REQUIRED = frozenset({"reject", "modify", "revoke"})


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


def normalize_name(name: Optional[str]) -> str:
    """The one name normalizer: NFC, whitespace runs -> single space, strip, casefold.

    Used for expert roster keys, nonce actor binding and authz roster matching.
    """
    s = unicodedata.normalize("NFC", name or "")
    s = " ".join(s.split())
    return unicodedata.normalize("NFC", s.casefold())


def _clean(value: Any, field: str, max_len: int, *, multiline: bool = False) -> Optional[str]:
    """Validate + strip one text input. None/blank -> None; wrong type, overlong, NUL/control chars,
    lone surrogates -> OntologyError(400)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise OntologyError(400, f"{field} must be a string")
    v = value.strip()
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        raise OntologyError(400, f"{field} contains invalid characters") from None
    for ch in v:
        if unicodedata.category(ch) == "Cc" and not (multiline and ch in "\n\r\t"):
            raise OntologyError(400, f"{field} contains control characters")
    if len(v) > max_len:
        raise OntologyError(400, f"{field} is too long (max {max_len})")
    return v or None


def _ident(value: Any, field: str) -> str:
    v = _clean(value, field, _MAX_ID)
    if not v:
        raise OntologyError(400, f"{field} is required")
    return v


def _guard(fn):
    """Safety net: a DB data error caused by odd input becomes OntologyError(400) instead of a 500."""

    @functools.wraps(fn)
    def wrapper(*a, **kw):
        try:
            return fn(*a, **kw)
        except OntologyError:
            raise
        except (DataError, StatementError) as e:
            if isinstance(e, StatementError) and not isinstance(e, DataError) and not isinstance(
                    e.orig, (ValueError, UnicodeError)):
                raise
            raise OntologyError(400, "invalid input") from e

    return wrapper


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
        "current_value": p.current_value, "superseded_by": p.superseded_by, "created_at": _iso(p.created_at), "updated_at": _iso(p.updated_at),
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


def _like_escape(v: str) -> str:
    """Escape LIKE metacharacters (escape char is a backslash) so user text is always a literal."""
    return v.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_contains(v: str) -> str:
    return "%" + _like_escape(v) + "%"


# ---------------------------------------------------------------- reads

@_guard
def search_components(q: Optional[str] = None, limit: Any = _COMPONENTS_DEFAULT_LIMIT) -> list[dict[str, Any]]:
    """lexicon_terms.canonical substring search (case-insensitive, wildcards escaped, bound parameters).

    Order: names that START with q first, then alphabetical (binary collation, so it is the same on every DB).
    Empty/blank q -> the first `limit` names alphabetically. limit 1..50 (an int or a decimal string).
    """
    if isinstance(limit, bool) or not isinstance(limit, (int, str)):
        raise OntologyError(400, f"limit must be an integer 1..{_COMPONENTS_MAX_LIMIT}")
    if isinstance(limit, str):
        if not (limit.isascii() and limit.isdigit() and len(limit) <= 6):
            raise OntologyError(400, f"limit must be an integer 1..{_COMPONENTS_MAX_LIMIT}")
        limit = int(limit)
    if not 1 <= limit <= _COMPONENTS_MAX_LIMIT:
        raise OntologyError(400, f"limit must be an integer 1..{_COMPONENTS_MAX_LIMIT}")
    q = _clean(q, "q", _MAX_QUERY)
    if q:
        q = unicodedata.normalize("NFC", q)
    col = LexiconTerm.canonical
    stmt = select(col, LexiconTerm.variants)
    order = []
    if q:
        stmt = stmt.where(col.ilike(_like_contains(q), escape="\\"))
        order.append(case((col.ilike(_like_escape(q) + "%", escape="\\"), 0), else_=1))
    order += [func.lower(col).collate("C"), col.collate("C")]
    with session_scope() as s:
        rows = s.execute(stmt.order_by(*order).limit(limit)).all()
        return [{"canonical": r[0], "variants": [v for v in (r[1] or []) if isinstance(v, str)][:_COMPONENT_VARIANTS_SHOWN]}
                for r in rows]

@_guard
def list_domains() -> list[dict[str, Any]]:
    with session_scope() as s:
        rows = s.scalars(select(OntologyDomain).order_by(OntologyDomain.sort_order, OntologyDomain.key)).all()
        return [{"key": d.key, "label": d.label, "sort_order": d.sort_order, "active": d.active} for d in rows]


@_guard
def list_proposals(
    domain: Optional[str] = None, status: Optional[str] = None, kind: Optional[str] = None,
    sort: str = "recent", limit: int = 50, offset: int = 0,
    proposer_kind: Optional[str] = None, q: Optional[str] = None,
) -> dict[str, Any]:
    domain = _clean(domain, "domain", _MAX_DOMAIN)
    if proposer_kind is not None and (not isinstance(proposer_kind, str) or proposer_kind not in PROPOSER_KINDS):
        raise OntologyError(400, "unknown proposer_kind")
    q = _clean(q, "q", _MAX_QUERY)
    if kind is not None and (not isinstance(kind, str) or kind not in KINDS):
        raise OntologyError(400, "unknown kind")
    if status is not None and (not isinstance(status, str) or status not in STATUSES):
        raise OntologyError(400, "unknown status")
    if not isinstance(sort, str) or sort not in SORTS:
        raise OntologyError(400, "unknown sort")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _MAX_LIMIT:
        raise OntologyError(400, f"limit must be an integer 1..{_MAX_LIMIT}")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise OntologyError(400, "offset must be an integer >= 0")
    conds = []
    if domain is not None:
        conds.append(OntologyProposal.domain_key == domain)
    if status is not None:
        conds.append(OntologyProposal.status == status)
    if kind is not None:
        conds.append(OntologyProposal.kind == kind)
    if proposer_kind is not None:
        conds.append(OntologyProposal.proposer_kind == proposer_kind)
    if q:
        conds.append(OntologyProposal.subject.ilike(_like_contains(q), escape="\\"))
    mentions_txt = OntologyProposal.evidence["doc_mentions"].astext
    mentions = case((mentions_txt.op("~")(r"^\d{1,9}$"), cast(mentions_txt, Integer)), else_=0)
    if sort == "mentions":
        order = [mentions.desc(), OntologyProposal.created_at.desc(), OntologyProposal.id]
    else:
        order = [OntologyProposal.created_at.desc(), OntologyProposal.id]
    with session_scope() as s:
        if domain is not None and s.get(OntologyDomain, domain) is None:
            raise OntologyError(404, "unknown domain")
        total = s.scalar(select(func.count()).select_from(OntologyProposal).where(*conds))
        rows = s.scalars(select(OntologyProposal).where(*conds).order_by(*order).limit(limit).offset(offset)).all()
        return {"items": [_proposal_dict(p) for p in rows], "total": total, "limit": limit, "offset": offset}


@_guard
def get_proposal(proposal_id: str) -> dict[str, Any]:
    proposal_id = _ident(proposal_id, "proposal_id")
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


def _snippet(text: str, names: list[str]) -> str:
    """Plain-text window (<= _SNIPPET_MAX chars) around the first literal occurrence of any name; falls back to the
    chunk start when the tsquery matched without a literal substring (e.g. punctuation differences)."""
    flat = "".join(ch for ch in " ".join((text or "").split()) if unicodedata.category(ch) not in ("Cc", "Cf"))
    low = flat.casefold()
    hits = [i for i in (low.find(n.casefold()) for n in names) if i >= 0]
    if len(low) != len(flat):  # casefold changed the length (e.g. ß): offsets are unreliable, use the start
        hits = []
    start = max(0, min(hits) - 100) if hits else 0
    out = flat[start:start + _SNIPPET_MAX]
    return out.strip()


@_guard
def list_domains_of_expert(name: str) -> list[dict[str, str]]:
    """The caller's own ACTIVE roster rows (matched with normalize_name), never anybody else's."""
    clean = _clean(name, "name", _MAX_PRINCIPAL)
    if not clean:
        raise OntologyError(400, "name is required")
    with session_scope() as s:
        rows = s.scalars(select(OntologyExpert).where(
            OntologyExpert.principal_key == normalize_name(clean), OntologyExpert.active.is_(True))
            .order_by(OntologyExpert.domain_key)).all()
        return [{"domain_key": e.domain_key, "principal_name": e.principal_name} for e in rows]


@_guard
def proposal_context(proposal_id: str, limit: int = 3) -> list[dict[str, Any]]:
    """Up to `limit` (1..5) distinct active documents whose active chunks mention the proposal's subject
    (canonical name + lexicon variants, same phrase match as proposers.count_doc_mentions)."""
    proposal_id = _ident(proposal_id, "proposal_id")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= _CONTEXT_MAX_LIMIT:
        raise OntologyError(400, f"limit must be an integer 1..{_CONTEXT_MAX_LIMIT}")
    with session_scope() as s:
        p = s.get(OntologyProposal, proposal_id)
        if not p:
            raise OntologyError(404, "proposal not found")
        variants = s.scalar(select(LexiconTerm.variants).where(LexiconTerm.canonical == p.subject)) or []
        names: list[str] = []
        for n in (p.subject, *variants):
            if n and n.strip() and n not in names:
                names.append(n)
        names = names[:_CONTEXT_NAME_LIMIT]
        tsq = functools.reduce(lambda a, b: a.op("||")(b), [func.phraseto_tsquery("simple", n) for n in names])
        hits = (select(Chunk.id, Chunk.document_id).where(Chunk.is_active.is_(True), Chunk.tsv.op("@@")(tsq))
                .order_by(Chunk.id).limit(_CONTEXT_SCAN_CAP).subquery())
        first = (select(hits.c.document_id, func.min(hits.c.id).label("cid")).group_by(hits.c.document_id)
                 .subquery())
        rows = s.execute(
            select(Document.id, Document.external_id, Document.title, Document.source_type, Document.source_uri,
                   Chunk.text)
            .join(first, Document.id == first.c.document_id).join(Chunk, Chunk.id == first.c.cid)
            .where(Document.status == "active").order_by(first.c.cid, Document.id).limit(limit)).all()
        return [{"document_id": r[0], "external_id": r[1], "title": r[2], "source_type": r[3],
                 "source_uri": r[4], "snippet": _snippet(r[5], names)} for r in rows]


@_guard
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


@_guard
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

@_guard
def issue_nonce(proposal_id: str, actor: str) -> dict[str, Any]:
    proposal_id = _ident(proposal_id, "proposal_id")
    actor_name = _clean(actor, "actor", _MAX_PRINCIPAL)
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
            or normalize_name(n.issued_to) != normalize_name(actor)):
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


@_guard
def record_verdict(
    proposal_id: str, verdict: str, *, final_value: Optional[str] = None, rationale: Optional[str] = None,
    decided_by: str, auth_via: str, nonce: Optional[str], acted_as_admin: bool = False,
) -> dict[str, Any]:
    if verdict not in _TRANSITIONS:
        raise OntologyError(400, f"unknown verdict {verdict!r}")
    proposal_id = _ident(proposal_id, "proposal_id")
    decided_by = _clean(decided_by, "decided_by", _MAX_PRINCIPAL) or ""
    auth_via = _clean(auth_via, "auth_via", _MAX_AUTH_VIA) or ""
    if nonce is not None:
        nonce = _clean(nonce, "nonce", _MAX_ID)
    if not decided_by:
        raise OntologyError(400, "decided_by is required")
    if not auth_via:
        raise OntologyError(400, "auth_via is required")
    rationale = _clean(rationale, "rationale", _MAX_RATIONALE, multiline=True)
    final_value = _clean(final_value, "final_value", _MAX_NAME)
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
            if final_value == p.value:
                raise OntologyError(422, "modify with final_value equal to the proposed value is no change; use confirm")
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
                o.superseded_by = p.id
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

def _resolve_component(s, name: str, label: str) -> str:
    """The lexicon_terms.canonical spelled exactly like `name` (an NFC-normalized spelling is accepted and resolved
    to the stored one), or OntologyError(400): typos / free text must not enter the queue or the graph."""
    for cand in dict.fromkeys((name, unicodedata.normalize("NFC", name))):
        found = s.scalar(select(LexiconTerm.canonical).where(LexiconTerm.canonical == cand))
        if found:
            return found
    shown = name if len(name) <= 60 else name[:60] + "..."
    raise OntologyError(400, f"{label} {shown!r}은(는) 컴포넌트 사전(lexicon)에 없습니다. 컴포넌트 검색에서 목록의 이름을 골라 주세요.")


def _active_domain(s, domain_key: str) -> OntologyDomain:
    dom = s.get(OntologyDomain, domain_key)
    if not dom or not dom.active:
        raise OntologyError(400, f"unknown or inactive domain {domain_key!r}")
    return dom


def _open_duplicate_exists(s, kind: str, subject: str, value: str, *, excluding: Optional[str] = None) -> bool:
    q = select(OntologyProposal.id).where(
        OntologyProposal.kind == kind, OntologyProposal.subject == subject, OntologyProposal.value == value,
        OntologyProposal.status.in_(("proposed", "confirmed")))
    if excluding:
        q = q.where(OntologyProposal.id != excluding)
    return s.scalar(q.limit(1)) is not None


_DUP_MSG = "an open proposal for the same (kind, subject, value) already exists"


@_guard
def create_human_proposal(
    kind: str, subject: str, value: str, domain_key: str, rationale: str, proposed_by: str,
) -> dict[str, Any]:
    """A person's proposal. Since PR 5 (spec 14.1) `subject` must be a lexicon_terms.canonical, a broader `value`
    too, and the domain must be active: otherwise 400 (typos never reach the queue or the graph)."""
    if not isinstance(kind, str) or kind not in KINDS:
        raise OntologyError(400, "unknown kind")
    subject, value = _clean(subject, "subject", _MAX_NAME), _clean(value, "value", _MAX_NAME)
    domain_key = _clean(domain_key, "domain_key", _MAX_DOMAIN)
    rationale = _clean(rationale, "rationale", _MAX_RATIONALE, multiline=True)
    proposed_by = _clean(proposed_by, "proposed_by", _MAX_PRINCIPAL)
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
        _active_domain(s, domain_key)
        subject = _resolve_component(s, subject, "컴포넌트")
        if kind == "component_broader":
            value = _resolve_component(s, value, "상위 컴포넌트")
            if value == subject:
                raise OntologyError(400, "a component cannot be its own broader")
        if _open_duplicate_exists(s, kind, subject, value):
            raise OntologyError(409, _DUP_MSG)
        p = OntologyProposal(
            kind=kind, subject=subject, value=value, domain_key=domain_key, proposer_kind="human",
            proposer_detail={"proposed_by": proposed_by}, evidence=evidence,
            fingerprint=fingerprint(kind, subject, value, evidence))
        s.add(p)
        try:
            s.flush()
        except IntegrityError as e:  # lost a race against the partial unique index
            raise OntologyError(409, _DUP_MSG) from e
        return _proposal_dict(p)


# ---------------------------------------------------------------- correct (spec 14.2)

@_guard
def correct_proposal(
    proposal_id: str, *, new_value: str, new_domain_key: str, rationale: Optional[str], decided_by: str,
    auth_via: str, nonce: Optional[str], acted_as_admin: bool = False,
) -> dict[str, Any]:
    """Close a wrong proposal (reject if proposed, revoke if confirmed) and file the right one, in ONE transaction.

    The nonce, the actor and the roster check belong to the OLD proposal's domain (the caller resolves the actor
    with authorize_domain_action on that domain and passes ActorDecision.name as `decided_by`). The replacement is a
    human proposal in status `proposed`, routed to `new_domain_key`: it is never confirmed here, and an expert of
    the old domain cannot confirm it unless he is also an expert of the new one.

    Errors (the whole transaction is rolled back on any of them, including the nonce consumption):
    400 input / unknown component or inactive domain, 403 nonce, 404, 409 old proposal closed or the replacement
    duplicates another open proposal, 422 replacement equals the old (effective) value.
    """
    proposal_id = _ident(proposal_id, "proposal_id")
    decided_by = _clean(decided_by, "decided_by", _MAX_PRINCIPAL) or ""
    auth_via = _clean(auth_via, "auth_via", _MAX_AUTH_VIA) or ""
    if nonce is not None:
        nonce = _clean(nonce, "nonce", _MAX_ID)
    if not decided_by:
        raise OntologyError(400, "decided_by is required")
    if not auth_via:
        raise OntologyError(400, "auth_via is required")
    rationale = _clean(rationale, "rationale", _MAX_RATIONALE, multiline=True)
    new_value = _clean(new_value, "new_value", _MAX_NAME)
    new_domain_key = _clean(new_domain_key, "new_domain_key", _MAX_DOMAIN)
    if not rationale:
        raise OntologyError(400, "rationale is required for a correction")
    if not new_value or not new_domain_key:
        raise OntologyError(400, "new_value and new_domain_key are required")

    with session_scope() as s:
        # Lock order = record_verdict's reject/revoke path: the old proposal's row lock. No confirm advisory lock is
        # needed: nothing here confirms anything (a revoke only removes an edge, the replacement is merely proposed),
        # so a concurrent confirm can neither close a cycle through us nor leave two confirmed parents.
        p = s.get(OntologyProposal, proposal_id, with_for_update=True)
        if not p:
            raise OntologyError(404, "proposal not found")
        if p.status not in ("proposed", "confirmed"):
            raise OntologyError(409, f"proposal is {p.status}; it cannot be corrected")
        verdict = "reject" if p.status == "proposed" else "revoke"
        nonce_row = _consume_nonce(s, proposal_id, nonce, decided_by)

        _active_domain(s, new_domain_key)
        # A replacement nobody can confirm would strand the correction: refuse BEFORE any write (the whole
        # transaction, nonce included, rolls back, so the user can retry once an expert is registered).
        if not s.scalar(select(OntologyExpert.id).where(
                OntologyExpert.domain_key == new_domain_key, OntologyExpert.active.is_(True)).limit(1)):
            raise OntologyError(409, f"분야 {new_domain_key!r}에는 활성 담당자가 없습니다. 먼저 담당자를 등록한 뒤 바로잡으세요")
        if p.kind == "component_domain":
            if new_value != new_domain_key:
                raise OntologyError(400, "for component_domain, new_value must equal new_domain_key")
        else:
            new_value = _resolve_component(s, new_value, "상위 컴포넌트")
            if new_value == p.subject:
                raise OntologyError(400, "a component cannot be its own broader")
        if new_value == (p.current_value or p.value):
            raise OntologyError(422, "the replacement equals the current value; nothing to correct")
        if _open_duplicate_exists(s, p.kind, p.subject, new_value, excluding=p.id):
            raise OntologyError(409, _DUP_MSG)

        v = OntologyVerdict(
            proposal_id=p.id, verdict=verdict, rationale=rationale, decided_by=decided_by, auth_via=auth_via,
            acted_as_admin=bool(acted_as_admin), nonce_id=nonce_row.id)
        s.add(v)
        p.status = _TRANSITIONS[verdict][1]
        s.flush()  # frees p's open-proposal slot (unique index) before the replacement is inserted

        evidence = {"corrects": p.id, "correction_reason": rationale}
        # Deliberately NO check against previously rejected fingerprints: a person explicitly asked for this
        # value (and the fingerprint contains `corrects`, so it never equals a generator's fingerprint anyway).
        new = OntologyProposal(
            kind=p.kind, subject=p.subject, value=new_value, domain_key=new_domain_key, proposer_kind="human",
            proposer_detail={"by": decided_by, "corrects": p.id}, evidence=evidence,
            fingerprint=fingerprint(p.kind, p.subject, new_value, evidence))
        s.add(new)
        try:
            s.flush()
        except IntegrityError as e:  # lost a race against the partial unique index
            raise OntologyError(409, _DUP_MSG) from e
        return {"old": _proposal_dict(p), "replacement": _proposal_dict(new), "verdict": _verdict_dict(v)}


# ---------------------------------------------------------------- experts

def _find_expert(s, domain_key: str, key: str) -> Optional[OntologyExpert]:
    return s.scalar(select(OntologyExpert).where(
        OntologyExpert.domain_key == domain_key, OntologyExpert.principal_key == key))


def _expert_inputs(domain_key: Any, principal_name: Any) -> tuple[str, str, str]:
    dom = _clean(domain_key, "domain_key", _MAX_DOMAIN)
    name = _clean(principal_name, "principal_name", _MAX_PRINCIPAL)
    if not dom or not name:
        raise OntologyError(400, "domain_key and principal_name are required")
    return dom, name, normalize_name(name)


@_guard
def add_expert(domain_key: str, principal_name: str, added_by: str) -> dict[str, Any]:
    """Register (or reactivate) an expert. The roster key is normalize_name(principal_name): an already
    active expert with the same key is returned unchanged; an inactive one is reactivated (same row)."""
    dom, name, key = _expert_inputs(domain_key, principal_name)
    by = _clean(added_by, "added_by", _MAX_PRINCIPAL)
    if not by:
        raise OntologyError(400, "added_by is required")
    with session_scope() as s:
        if not s.get(OntologyDomain, dom):
            raise OntologyError(404, f"domain {dom!r} not found")
        e = _find_expert(s, dom, key)
        if e is None:
            try:
                with s.begin_nested():
                    e = OntologyExpert(domain_key=dom, principal_name=name, principal_key=key, added_by=by)
                    s.add(e)
                    s.flush()
            except IntegrityError:  # lost a race with a concurrent add of the same key
                e = _find_expert(s, dom, key)
                if e is None:
                    raise
        if not e.active:
            e.active, e.principal_name, e.added_by, e.added_at = True, name, by, _now()
        s.flush()
        return _expert_dict(e)


@_guard
def remove_expert(domain_key: str, principal_name: str) -> dict[str, Any]:
    """Soft delete: active=false (history stays). Unknown or already inactive -> 404."""
    dom, _name, key = _expert_inputs(domain_key, principal_name)
    with session_scope() as s:
        e = _find_expert(s, dom, key)
        if e is None or not e.active:
            raise OntologyError(404, "active expert not found")
        e.active = False
        s.flush()
        return _expert_dict(e)


@_guard
def list_experts(domain_key: Optional[str] = None, include_inactive: bool = False) -> list[dict[str, Any]]:
    domain_key = _clean(domain_key, "domain_key", _MAX_DOMAIN)
    q = select(OntologyExpert).order_by(OntologyExpert.domain_key, OntologyExpert.principal_key)
    if domain_key is not None:
        q = q.where(OntologyExpert.domain_key == domain_key)
    if not include_inactive:
        q = q.where(OntologyExpert.active.is_(True))
    with session_scope() as s:
        return [_expert_dict(e) for e in s.scalars(q).all()]
