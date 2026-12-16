"""Ontology proposal generation: swappable proposers + an idempotent `generate_proposals`.

Tokenization rule used for "whole-word" name containment (RuleProposer, broader proposals)
------------------------------------------------------------------------------------------
A name is NFC-normalized, case-folded and split into tokens: a token is a maximal run of ASCII letters/digits
(`k8s`, `3PAR`, `DB2`, `Oracle19c` stay ONE token), or a maximal run of Hangul syllables, or a maximal run of
any other letters; everything else (spaces, `_`, `-`, punctuation) is a separator. Script changes also split
(`오라클RAC` -> 오라클, rac; `Oracle을` -> oracle, 을). Name A is contained in name B when A's tokens occur as a
CONTIGUOUS subsequence of B's tokens and B has strictly more tokens (so equal names never contain each other
and containment is acyclic). Consequences: "Oracle" does not match "Oraclevm" or "Oracle19c"; "Oracle" matches
"Oracle RAC", "Cisco_IOS" matches "Cisco"; a Hangul word is never matched as a prefix of a longer Hangul word
("오라클" is not in "오라클클러스터"). Candidates are other components' canonical names only; the subject side is
its canonical name only.

Broader link domain rule: the subject's PRIMARY domain is the first of its rule domains in taxonomy order
(`성능` excluded). A candidate qualifies only if the primary domain is among ITS rule domains; the draft's
`domain_key` is the subject's primary domain (so "Oracle Linux", primary Linux, is not linked to the
Database component "Oracle"; "Oracle RAC" is). Among qualifying candidates the winner has the most tokens, then the
most characters, then the alphabetically first casefolded name (deterministic regardless of input order).

doc_mentions
------------
`evidence["doc_mentions"]` (an int; the service sorts by it) is the number of distinct documents among the first
DOC_MENTION_CAP active chunks (ordered by chunk id, so the value is deterministic) whose GIN-indexed `chunks.tsv` matches the subject's canonical name or variants
(phrase match, 'simple' config, same technique as app.synonyms.mine.make_term_df). Cost per subject is bounded by
the cap, not by corpus size. When the cap is hit the value is a lower bound and `doc_mentions_capped` is true.
It is volatile, so it is NOT part of the fingerprint. When `doc_mentions_capped` is true the value is only a lower
bound and is meant for approximate sorting, nothing more. Only the canonical name and its first
_MENTION_NAME_LIMIT-1 = 7 variants are queried (intended: bounds the tsquery size).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import reduce
from typing import Any, Callable, Optional, Protocol, Sequence, runtime_checkable

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Chunk, LexiconTerm, OntologyDomain, OntologyLlmAsk, OntologyProposal
from app.frames.citec_taxonomy import domain_hints
from app.ontology_review.service import OntologyError, fingerprint

CROSS_CUTTING_DOMAINS = frozenset({"성능"})
DOC_MENTION_CAP = 1000
_MENTION_NAME_LIMIT = 8
_GENERATE_LOCK_NAME = "ontology_review.generate"
_OPEN_STATUSES = ("proposed", "confirmed")

_TOKEN_RE = re.compile(r"[a-z0-9]+|[가-힣]+|[^\W\d_a-z가-힣]+")


# ---------------------------------------------------------------- data types

@dataclass(frozen=True)
class Component:
    canonical: str
    variants: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "variants", tuple(self.variants or ()))


@dataclass(frozen=True)
class ProposalDraft:
    kind: str
    subject: str
    value: str
    domain_key: str
    proposer_kind: str
    proposer_detail: dict[str, Any]
    confidence: Optional[float]
    evidence: dict[str, Any]
    # When set, the fingerprint is computed from this instead of `evidence` (stable part only: used by the LLM
    # proposer so confidence / reason / model changes cannot revive a rejected proposal).
    fingerprint_evidence: Optional[dict[str, Any]] = None


@runtime_checkable
class Proposer(Protocol):
    def propose(self, components: Sequence[Component]) -> list[ProposalDraft]: ...


@dataclass
class GenerationReport:
    created: int = 0
    skipped_duplicate: int = 0
    skipped_rejected: int = 0
    per_domain: dict[str, int] = field(default_factory=dict)
    skipped_unknown_domain: int = 0
    # LLM stage statistics (calls, batches_failed, discarded_items, truncated, unavailable, ...); None = no LLM stage.
    llm: Optional[dict[str, Any]] = None


# ---------------------------------------------------------------- tokenization

def tokenize(name: Optional[str]) -> tuple[str, ...]:
    s = unicodedata.normalize("NFC", unicodedata.normalize("NFC", name or "").casefold())
    return tuple(_TOKEN_RE.findall(s))


def token_contains(small: Sequence[str], big: Sequence[str]) -> bool:
    """True when `small` is a contiguous run inside `big` and `big` is strictly longer."""
    n, m = len(small), len(big)
    if n == 0 or n >= m:
        return False
    return any(tuple(big[i:i + n]) == tuple(small) for i in range(m - n + 1))


# ---------------------------------------------------------------- rule proposer

def _fold(s: str) -> str:
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", s).casefold())


def _rule_domains(component: Component) -> dict[str, list[str]]:
    """domain -> sorted, casefolded, de-duplicated matched keywords, in taxonomy order, cross-cutting excluded.

    Keywords are casefolded so that a case-only variant added to the lexicon cannot change the evidence (and
    hence the fingerprint), which would re-propose a rejected item."""
    names = [n for n in (component.canonical, *component.variants) if n and n.strip()]
    out: dict[str, list[str]] = {}
    for pat, domain in domain_hints():
        if domain in CROSS_CUTTING_DOMAINS:
            continue
        hits = {_fold(m.group(0)) for n in names for m in [pat.search(n)] if m}
        if hits:
            out.setdefault(domain, [])
            out[domain] = sorted(set(out[domain]) | hits)
    return out


MIN_ALIAS_CHARS = 3  # a VARIANT used as a parent alias needs >= 3 letters/digits (>= 2 for non-ASCII words)


def _alias_ok(tokens: tuple[str, ...]) -> bool:
    """Safeguard for variants used as aliases: not blank, not digits-only, not a 1-2 letter ASCII abbreviation
    (`go`, `db`, `fs`, `rx` would match far too many names). Canonical names are never filtered."""
    joined = "".join(tokens)
    if not joined or joined.isdigit():
        return False
    if joined.isascii():
        return len(joined) >= MIN_ALIAS_CHARS
    return len(joined) >= 2


def _alias_table(comps: Sequence[Component]) -> dict[str, tuple[tuple[str, tuple[str, ...]], ...]]:
    """canonical -> ((alias string, alias tokens), ...): the canonical name first, then usable variants.

    A variant is dropped when it is unsafe (`_alias_ok`), when it tokenizes like the canonical name (the canonical
    match is preferred and counts once) or like an earlier alias of the same component, or when ANOTHER component
    also owns those tokens as canonical or variant (ambiguous: it would not say which component is the parent)."""
    owners: dict[tuple[str, ...], set[str]] = {}
    for c in comps:
        for n in (c.canonical, *c.variants):
            t = tokenize(n)
            if t:
                owners.setdefault(t, set()).add(c.canonical)
    out: dict[str, tuple[tuple[str, tuple[str, ...]], ...]] = {}
    for c in comps:
        ctoks = tokenize(c.canonical)
        seen = {ctoks}
        lst = [(c.canonical, ctoks)]
        for v in c.variants:
            t = tokenize(v)
            if not t or t in seen or not _alias_ok(t) or owners.get(t, set()) - {c.canonical}:
                continue
            seen.add(t)
            lst.append((v, t))
        out[c.canonical] = tuple(lst)
    return out


def _best_alias_hit(otoks: tuple[str, ...], aliases: Sequence[tuple[str, tuple[str, ...]]],
                    subject_toks: tuple[str, ...], *, canonical: bool) -> Optional[tuple[tuple[str, ...], str]]:
    """The candidate's longest matching name inside the subject's tokens (tokens, then chars).

    `canonical=True` looks at the canonical name only (exactly the pre-alias rule). `canonical=False` looks at the
    variant aliases only and additionally needs the candidate's canonical name to be strictly shorter (in tokens)
    than the subject, which keeps every alias link strictly decreasing in length: no cycles can arise from aliases."""
    best: Optional[tuple[Any, tuple[str, ...], str]] = None
    for i, (alias, atoks) in enumerate(aliases):
        if (i == 0) != canonical or not token_contains(atoks, subject_toks):
            continue
        if not canonical and len(otoks) >= len(subject_toks):
            continue
        key = (-len(atoks), -len(alias))
        if best is None or key < best[0]:
            best = (key, atoks, alias)
    return None if best is None else (best[1], best[2])


def _norm_alias(alias: str) -> str:
    return " ".join(unicodedata.normalize("NFC", alias).split())


class RuleProposer:
    """Deterministic proposer: domain keyword rules + whole-token name containment (canonical names and, for the
    candidate side only, its variants as aliases)."""

    def propose(self, components: Sequence[Component]) -> list[ProposalDraft]:
        comps = [c for c in components if c.canonical and c.canonical.strip()]
        info = [(c, _rule_domains(c), tokenize(c.canonical)) for c in comps]
        drafts: list[ProposalDraft] = []
        for c, doms, _ in info:
            for domain, keywords in doms.items():
                rule = f"citec_taxonomy:{domain}"
                drafts.append(ProposalDraft(
                    kind="component_domain", subject=c.canonical, value=domain, domain_key=domain,
                    proposer_kind="rule", proposer_detail={"rule": rule}, confidence=None,
                    evidence={"rule": rule, "matched_keywords": keywords}))
        aliases = _alias_table(comps)
        for c, doms, toks in info:
            if not doms or not toks:
                continue
            primary = next(iter(doms))  # the subject's PRIMARY domain: first rule domain in taxonomy order
            best: Optional[tuple[Any, Component, str]] = None
            # Canonical precedence: a parent matched through its canonical name (the pre-alias rule) always beats
            # an alias match; aliases are only consulted when the subject has no canonical candidate at all, so a
            # subject that had a parent before the alias rule keeps exactly that parent.
            for canonical_pass in (True, False):
                for other, odoms, otoks in info:
                    if other.canonical == c.canonical or primary not in odoms:
                        continue
                    hit = _best_alias_hit(otoks, aliases.get(other.canonical, ()), toks, canonical=canonical_pass)
                    if hit is None:
                        continue
                    atoks, alias = hit
                    key = (-len(atoks), -len(alias), other.canonical.casefold(), other.canonical)
                    if best is None or key < best[0]:
                        best = (key, other, alias)
                if best is not None:
                    break
            if best is not None:
                other, alias = best[1], best[2]
                base = {"rule": "name_containment", "contained": other.canonical, "primary_domain": primary}
                drafts.append(ProposalDraft(
                    kind="component_broader", subject=c.canonical, value=other.canonical, domain_key=primary,
                    proposer_kind="rule", proposer_detail={"rule": "name_containment"}, confidence=None,
                    evidence={**base, "matched_alias": _norm_alias(alias)},
                    # `matched_alias` is descriptive only: the fingerprint stays the pre-alias one so a proposal
                    # rejected before the alias rule existed is still recognised as rejected.
                    fingerprint_evidence=base))
        return drafts


# ---------------------------------------------------------------- doc mentions

def count_doc_mentions(session, component: Component, cap: int = DOC_MENTION_CAP) -> tuple[int, bool]:
    """(distinct documents among the first `cap` matching active chunks, hit-cap flag). Never scans the corpus."""
    names: list[str] = []
    for n in (component.canonical, *component.variants):
        if n and n.strip() and n not in names:
            names.append(n)
    names = names[:_MENTION_NAME_LIMIT]
    if not names:
        return 0, False
    tsq = reduce(lambda a, b: a.op("||")(b), [func.phraseto_tsquery("simple", n) for n in names])
    hits = (select(Chunk.document_id).where(Chunk.is_active.is_(True), Chunk.tsv.op("@@")(tsq))
            .order_by(Chunk.id).limit(cap).subquery())
    docs, rows = session.execute(select(func.count(func.distinct(hits.c.document_id)), func.count())
                                 .select_from(hits)).one()
    return int(docs or 0), int(rows or 0) >= cap


# ---------------------------------------------------------------- generation

def load_components(session) -> list[Component]:
    rows = session.execute(select(LexiconTerm.canonical, LexiconTerm.variants).order_by(LexiconTerm.canonical)).all()
    return [Component(c, tuple(v for v in (vs or []) if v and v.strip())) for c, vs in rows if c and c.strip()]


def _draft_fingerprint(d: ProposalDraft) -> str:
    return fingerprint(d.kind, d.subject, d.value,
                       d.fingerprint_evidence if d.fingerprint_evidence is not None else d.evidence)


def _claimed_broader(drafts: Sequence[ProposalDraft], open_subjects: set, open_keys: set, rejected: set,
                     active_domains: set) -> list[tuple[str, str]]:
    """(subject, value) of the broader drafts the write phase would insert, first draft per subject wins."""
    claimed: dict[str, str] = {}
    for d in drafts:
        if d.kind != "component_broader" or d.subject in claimed or d.subject in open_subjects:
            continue
        if d.domain_key not in active_domains or (d.kind, d.subject, d.value) in open_keys:
            continue
        if _draft_fingerprint(d) in rejected:
            continue
        claimed[d.subject] = d.value
    return list(claimed.items())


def generate_proposals(
    session, proposers: Sequence[Proposer], *, components: Optional[Sequence[Component]] = None,
    dry_run: bool = False, mention_counter: Optional[Callable[[Any, Component], tuple[int, bool]]] = None,
    retry_llm: bool = False,
) -> GenerationReport:
    """Run proposers and store new proposals in the caller's session (one transaction; the caller commits).

    Skips drafts whose (kind, subject, value) is already open (proposed/confirmed, or produced earlier in this
    run) and drafts whose fingerprint equals a rejected proposal's. Idempotent: a second run creates nothing.
    `dry_run` computes the same report without inserting. Serialised against concurrent generation by an
    advisory transaction lock; a lost race with a human proposal surfaces as OntologyError(409).
    """
    llm_active = not dry_run and any(getattr(p, "uses_llm", False) for p in proposers)
    drafts: list[ProposalDraft] = []
    llm_stats: Optional[dict[str, Any]] = None
    llm_runs: list[Any] = []
    if not llm_active:
        session.execute(select(func.pg_advisory_xact_lock(func.hashtext(_GENERATE_LOCK_NAME))))
        comps = list(components) if components is not None else load_components(session)
        for p in proposers:
            if not getattr(p, "uses_llm", False):
                drafts.extend(p.propose(comps))
            else:  # dry run: never spends LLM calls; LLM proposals are not part of its counts
                llm_stats = {"skipped_dry_run": True}
    else:
        # Phase 1: short read in its own session (nothing is held on the caller's session or the advisory lock).
        with Session(bind=session.get_bind()) as rs:
            comps = list(components) if components is not None else load_components(rs)
            have_open = frozenset(rs.scalars(
                select(OntologyProposal.subject).where(OntologyProposal.kind == "component_domain",
                                                       OntologyProposal.status.in_(_OPEN_STATUSES))).all())
            asked_by_version: dict[str, frozenset[str]] = {}
            contexts: dict[int, Any] = {}  # domain-scoped (broader) stages read their own context here
            for p in proposers:
                if getattr(p, "uses_llm", False) and getattr(p, "domain_scoped", False):
                    contexts[id(p)] = p.load_context(rs, retry=retry_llm)
            if contexts:  # what the write phase will accept, to know which subjects earlier stages claim
                p1_domains = set(rs.scalars(select(OntologyDomain.key).where(OntologyDomain.active.is_(True))).all())
                p1_open = set(rs.execute(select(OntologyProposal.kind, OntologyProposal.subject, OntologyProposal.value)
                                         .where(OntologyProposal.status.in_(_OPEN_STATUSES))).all())
                p1_rejected = set(rs.scalars(
                    select(OntologyProposal.fingerprint).where(OntologyProposal.status == "rejected")).all())
            if not retry_llm:
                for p in proposers:
                    v = getattr(p, "prompt_version", None)
                    if (getattr(p, "uses_llm", False) and not getattr(p, "domain_scoped", False)
                            and v not in asked_by_version):
                        asked_by_version[v] = frozenset(rs.scalars(
                            select(OntologyLlmAsk.subject).where(OntologyLlmAsk.prompt_version == v)).all())
        # Phase 2: proposers run with no DB connection held (the LLM calls can take minutes).
        calls_used = 0
        elapsed_used = 0.0
        unavailable = False
        for p in proposers:
            if not getattr(p, "uses_llm", False):
                drafts.extend(p.propose(comps))
                continue
            if getattr(p, "domain_scoped", False):
                # The broader stage shares the run's LLM budget (calls, wall clock) with the stages before it and
                # does not even start when one of them found the backend unusable.
                # Subjects that an earlier stage of THIS run already gets a parent proposal for (it would be
                # inserted by the write phase) are not asked: exactly one open parent per subject.
                claimed = {s for s, _ in _claimed_broader(drafts, {s for k, s, _ in p1_open if k == "component_broader"},
                                                          p1_open, p1_rejected, p1_domains)}
                drafts.extend(p.propose(comps, context=contexts[id(p)], calls_used=calls_used,
                                        elapsed_used=elapsed_used, prior_unavailable=unavailable,
                                        claimed_subjects=frozenset(claimed)))
                broader_stats = dict(getattr(p, "last_stats", None) or {})
                llm_stats = {**(llm_stats or {}), "broader": broader_stats}
            else:
                drafts.extend(p.propose(comps, exclude_subjects=have_open,
                                        asked_subjects=asked_by_version.get(getattr(p, "prompt_version", None),
                                                                            frozenset())))
                llm_stats = dict(getattr(p, "last_stats", None) or {})
            st = getattr(p, "last_stats", None) or {}
            calls_used += int(st.get("calls", 0))
            elapsed_used += float(getattr(p, "elapsed", 0.0) or 0.0)
            unavailable = unavailable or bool(st.get("unavailable"))
            llm_runs.append(p)
        # Phase 3: the write transaction (advisory lock, duplicate/rejected checks, inserts) starts here.
        session.execute(select(func.pg_advisory_xact_lock(func.hashtext(_GENERATE_LOCK_NAME))))
    by_name = {c.canonical: c for c in comps}
    counter = mention_counter or count_doc_mentions

    active_domains = set(session.scalars(select(OntologyDomain.key).where(OntologyDomain.active.is_(True))).all())
    open_keys = set(session.execute(
        select(OntologyProposal.kind, OntologyProposal.subject, OntologyProposal.value)
        .where(OntologyProposal.status.in_(_OPEN_STATUSES))).all())
    rejected = set(session.scalars(
        select(OntologyProposal.fingerprint).where(OntologyProposal.status == "rejected")).all())

    report = GenerationReport(llm=llm_stats)
    mentions: dict[str, tuple[int, bool]] = {}
    # One open parent per subject: a draft (rule, alias or LLM) for a subject that already has an open
    # (proposed/confirmed) component_broader with ANY value, or got one earlier in this run, is skipped.
    broader_subjects = {s for k, s, _ in open_keys if k == "component_broader"}
    for d in drafts:
        if d.domain_key not in active_domains:
            report.skipped_unknown_domain += 1
            continue
        key = (d.kind, d.subject, d.value)
        if key in open_keys or (d.kind == "component_broader" and d.subject in broader_subjects):
            report.skipped_duplicate += 1
            continue
        fp = _draft_fingerprint(d)
        if fp in rejected:
            report.skipped_rejected += 1
            continue
        open_keys.add(key)
        if d.kind == "component_broader":
            broader_subjects.add(d.subject)
        report.created += 1
        report.per_domain[d.domain_key] = report.per_domain.get(d.domain_key, 0) + 1
        if dry_run:
            continue
        if d.subject not in mentions:
            mentions[d.subject] = counter(session, by_name.get(d.subject) or Component(d.subject))
        n, capped = mentions[d.subject]
        evidence = {**d.evidence, "doc_mentions": n, "doc_mentions_capped": capped}
        session.add(OntologyProposal(
            kind=d.kind, subject=d.subject, value=d.value, domain_key=d.domain_key, proposer_kind=d.proposer_kind,
            proposer_detail=dict(d.proposer_detail), confidence=d.confidence, evidence=evidence, fingerprint=fp))
    if not dry_run:
        for p in llm_runs:
            if getattr(p, "domain_scoped", False):  # last_asks keys are (subject, domain): version encodes the domain
                rows = [{"subject": subj, "prompt_version": p.ask_version(dom), "model": p.model_id, "outcome": out}
                        for (subj, dom), out in sorted((getattr(p, "last_asks", None) or {}).items())]
            else:
                rows = [{"subject": subj, "prompt_version": p.prompt_version, "model": p.model_id, "outcome": out}
                        for subj, out in sorted((getattr(p, "last_asks", None) or {}).items())]
            if rows:
                ins = pg_insert(OntologyLlmAsk).values(rows)
                session.execute(ins.on_conflict_do_update(
                    index_elements=["subject", "prompt_version"],
                    set_={"model": ins.excluded.model, "outcome": ins.excluded.outcome, "asked_at": func.now()}))
        try:
            session.flush()
        except IntegrityError as e:
            raise OntologyError(409, "concurrent proposal for the same (kind, subject, value)") from e
    return report
