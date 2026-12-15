"""Ontology expert review API: per-domain expert verdicts on component domain / broader proposals.

Every route is 404 ("ontology review disabled") unless ONTOLOGY_REVIEW_ENABLED. Reads are public; nonce/verdict/revoke
are authorized per domain (app.ontology_review.authz); human proposals need author+; experts and generate need admin.
The resolved ActorDecision.name is used for BOTH the nonce and the verdict (the nonce is bound to that actor).
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth.deps import require_roles
from app.auth.principal import Principal
from app.db.session import session_scope
from app.ontology_review import service as svc
from app.ontology_review.authz import ActorDecision, auth_enabled, authorize_domain_action
from app.ontology_review.factory import build_proposers
from app.ontology_review.proposers import generate_proposals
from app.ontology_review.service import OntologyError
from app.settings import get_settings


def _require_enabled() -> None:
    if not get_settings().ontology_review_enabled:
        raise HTTPException(status_code=404, detail="ontology review disabled")


router = APIRouter(prefix="/v1/ontology", tags=["ontology-review"], dependencies=[Depends(_require_enabled)])

_AUTHOR = require_roles("author", "senior", "admin")
_SENIOR = require_roles("senior", "admin")
_ADMIN = require_roles("admin")
_ANY = require_roles("viewer", "author", "senior", "admin")  # any authenticated principal


class VerdictIn(BaseModel):
    verdict: Literal["confirm", "reject", "modify"]
    nonce: str = Field(..., min_length=1, max_length=64)
    decided_by: Optional[str] = Field(default=None, max_length=128)
    final_value: Optional[str] = Field(default=None, max_length=256)
    rationale: Optional[str] = Field(default=None, max_length=4000)


class RevokeIn(BaseModel):
    nonce: str = Field(..., min_length=1, max_length=64)
    rationale: str = Field(..., min_length=1, max_length=4000)
    decided_by: Optional[str] = Field(default=None, max_length=128)


class CorrectIn(BaseModel):
    nonce: str = Field(..., min_length=1, max_length=64)
    rationale: str = Field(..., min_length=1, max_length=4000)
    new_value: str = Field(..., min_length=1, max_length=256)
    new_domain_key: str = Field(..., min_length=1, max_length=64)
    decided_by: Optional[str] = Field(default=None, max_length=128)  # only honoured when auth is off


class ProposalIn(BaseModel):
    kind: Literal["component_domain", "component_broader"]
    subject: str = Field(..., min_length=1, max_length=256)
    value: str = Field(..., min_length=1, max_length=256)
    domain_key: str = Field(..., min_length=1, max_length=64)
    rationale: str = Field(..., min_length=1, max_length=4000)
    proposed_by: Optional[str] = Field(default=None, max_length=128)  # only honoured when auth is off


class ExpertIn(BaseModel):
    domain_key: str = Field(..., min_length=1, max_length=64)
    principal_name: str = Field(..., min_length=1, max_length=128)


def _call(fn, *a, **kw):
    try:
        return fn(*a, **kw)
    except OntologyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


def _actor(principal: Principal, domain_key: str, decided_by: Optional[str]) -> ActorDecision:
    settings = get_settings()
    return _call(
        authorize_domain_action, principal, auth_mode=settings.auth_mode, domain_key=domain_key,
        decided_by=decided_by, admin_override=settings.ontology_admin_override)


def _domain_of(proposal_id: str) -> str:
    return _call(svc.get_proposal, proposal_id)["domain_key"]


# ---------------------------------------------------------------- public reads

@router.get("/domains")
def get_domains() -> list[dict[str, Any]]:
    return _call(svc.list_domains)


@router.get("/proposals")
def get_proposals(
    domain: Optional[str] = None, status: Optional[str] = None, kind: Optional[str] = None,
    sort: str = "recent", limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0),
    proposer_kind: Optional[str] = None, q: Optional[str] = None,
) -> dict[str, Any]:
    return _call(svc.list_proposals, domain=domain, status=status, kind=kind, sort=sort, limit=limit, offset=offset,
                 proposer_kind=proposer_kind, q=q)


@router.get("/components")
def get_components(q: Optional[str] = None, limit: str = "20") -> list[dict[str, Any]]:
    """Lexicon name search for the proposal form (limit 1..50, bad input -> 400 from the service)."""
    return _call(svc.search_components, q, limit)


@router.get("/proposals/{proposal_id}")
def get_one(proposal_id: str) -> dict[str, Any]:
    return _call(svc.get_proposal, proposal_id)


@router.get("/proposals/{proposal_id}/context")
def get_context(proposal_id: str, limit: int = 3) -> list[dict[str, Any]]:
    """Evidence documents mentioning the proposal's subject (limit 1..5, validated by the service -> 400)."""
    return _call(svc.proposal_context, proposal_id, limit)


@router.get("/confirmed")
def get_confirmed() -> list[dict[str, Any]]:
    return _call(svc.confirmed_state)


@router.get("/metrics")
def get_metrics() -> dict[str, Any]:
    return _call(svc.metrics)


# ---------------------------------------------------------------- domain-authorized actions

@router.get("/proposals/{proposal_id}/nonce")
def get_nonce(proposal_id: str, decided_by: Optional[str] = Query(None, max_length=128),
              principal: Principal = Depends(_SENIOR)) -> dict[str, Any]:
    actor = _actor(principal, _domain_of(proposal_id), decided_by)
    return _call(svc.issue_nonce, proposal_id, actor.name)


@router.post("/proposals/{proposal_id}/verdict")
def post_verdict(proposal_id: str, body: VerdictIn, principal: Principal = Depends(_SENIOR)) -> dict[str, Any]:
    actor = _actor(principal, _domain_of(proposal_id), body.decided_by)
    return _call(svc.record_verdict, proposal_id, body.verdict, final_value=body.final_value,
                 rationale=body.rationale, decided_by=actor.name, auth_via=actor.auth_via, nonce=body.nonce,
                 acted_as_admin=actor.acted_as_admin)


@router.post("/proposals/{proposal_id}/revoke")
def post_revoke(proposal_id: str, body: RevokeIn, principal: Principal = Depends(_SENIOR)) -> dict[str, Any]:
    actor = _actor(principal, _domain_of(proposal_id), body.decided_by)
    return _call(svc.record_verdict, proposal_id, "revoke", rationale=body.rationale, decided_by=actor.name,
                 auth_via=actor.auth_via, nonce=body.nonce, acted_as_admin=actor.acted_as_admin)


@router.post("/proposals/{proposal_id}/correct")
def post_correct(proposal_id: str, body: CorrectIn, principal: Principal = Depends(_SENIOR)) -> dict[str, Any]:
    """Reject/revoke a wrong proposal and file the right one in one transaction. Authorized (and the nonce
    bound) as an expert of the OLD proposal's domain; the replacement goes to `new_domain_key`'s experts."""
    actor = _actor(principal, _domain_of(proposal_id), body.decided_by)
    return _call(svc.correct_proposal, proposal_id, new_value=body.new_value, new_domain_key=body.new_domain_key,
                 rationale=body.rationale, decided_by=actor.name, auth_via=actor.auth_via, nonce=body.nonce,
                 acted_as_admin=actor.acted_as_admin)


@router.post("/proposals")
def post_proposal(body: ProposalIn, principal: Principal = Depends(_AUTHOR)) -> dict[str, Any]:
    if auth_enabled(get_settings().auth_mode):
        by = principal.name
    else:
        by = body.proposed_by or principal.name or "anonymous"
    return _call(svc.create_human_proposal, body.kind, body.subject, body.value, body.domain_key,
                 body.rationale, by)


# ---------------------------------------------------------------- admin

@router.get("/experts/mine")
def get_my_domains(name: Optional[str] = None, principal: Principal = Depends(_ANY)) -> list[dict[str, Any]]:
    """Domains where the caller is an active expert. Auth on: the principal's name (the `name` param is ignored,
    so nobody can look up another person); auth off: the self-reported `name` (required)."""
    if auth_enabled(get_settings().auth_mode):
        if principal.auth_via == "anonymous":
            raise HTTPException(status_code=401, detail="authentication required (Bearer token or X-API-Key)",
                                headers={"WWW-Authenticate": "Bearer"})
        name = principal.name
    return _call(svc.list_domains_of_expert, name)


@router.get("/experts")
def get_experts(domain: Optional[str] = Query(None, max_length=64), include_inactive: bool = False,
                principal: Principal = Depends(_ADMIN)) -> list[dict[str, Any]]:
    return _call(svc.list_experts, domain, include_inactive)


@router.post("/experts")
def post_expert(body: ExpertIn, principal: Principal = Depends(_ADMIN)) -> dict[str, Any]:
    return _call(svc.add_expert, body.domain_key, body.principal_name, principal.name or "anonymous")


@router.delete("/experts")
def delete_expert(domain_key: str = Query(..., min_length=1, max_length=64),
                  principal_name: str = Query(..., min_length=1, max_length=128),
                  principal: Principal = Depends(_ADMIN)) -> dict[str, Any]:
    return _call(svc.remove_expert, domain_key, principal_name)


@router.post("/generate")
def post_generate(dry_run: bool = False, llm: Optional[bool] = None, retry_llm: bool = False,
                  llm_broader: Optional[bool] = None, principal: Principal = Depends(_ADMIN)) -> dict[str, Any]:
    """`llm=false` forces rules only; omitted/true follow ONTOLOGY_LLM_ENABLED (the flag is the master switch).
    `llm_broader=false` skips only the LLM broader stage (it also needs ONTOLOGY_LLM_BROADER_ENABLED; true cannot
    enable it). The response gains an `llm` object only when the LLM stage was configured (dry_run never calls the
    LLM); its `broader` sub-object appears only when the broader stage was configured."""
    settings = get_settings()
    kwargs = {k: v for k, v in (("use_llm", llm), ("use_llm_broader", llm_broader)) if v is not None}
    proposers = build_proposers(settings, **kwargs)

    def run() -> dict[str, Any]:
        with session_scope() as s:
            rep = generate_proposals(s, proposers, dry_run=dry_run, retry_llm=retry_llm)
        out = {"dry_run": dry_run, **asdict(rep)}
        if out["llm"] is None:
            del out["llm"]
        return out

    return _call(run)
