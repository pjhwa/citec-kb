"""Per-domain authorization for ontology verdicts.

Policy (spec sections 4-6):

* A domain with no active expert is refused for everyone (403, "담당자 미등록").
* Auth enabled (AUTH_MODE anything but off): the principal needs the `senior` or `admin` role, the
  actor name is ``principal.name`` (any client-supplied ``decided_by`` is ignored), and that name must be an
  ACTIVE roster member of the domain. An admin who is not on the roster may act only when
  ``admin_override`` is true; the decision then carries ``acted_as_admin=True``.
* Auth disabled: ``decided_by`` is self-reported and required (blank -> 400); it is matched against the
  roster by normalized name (NFC, casefold, trimmed). This only gives an audit trail, not impersonation
  protection (documented limitation).

Settings flags are passed in explicitly so this module has no dependency on app.settings.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

from app.auth.principal import ROLE_ADMIN, ROLE_SENIOR, Principal
from app.ontology_review.service import OntologyError

_AUTH_OFF_MODES = frozenset({"", "off", "disabled", "none"})  # same set app.auth.principal treats as open

Roster = Callable[[str], Iterable[str]]


@dataclass(frozen=True)
class ActorDecision:
    """The single resolved actor of a domain action.

    ``name`` MUST be used by the caller both for ``issue_nonce(proposal_id, actor=name)`` and for
    ``record_verdict(decided_by=name)``: the service binds a nonce to the actor it was issued to and
    rejects a verdict whose ``decided_by`` differs (trimmed, case-insensitive). Resolve the actor once
    per request (or once per nonce/verdict pair) with ``authorize_domain_action`` and reuse this value;
    never mix the raw client-supplied ``decided_by`` with a resolved one. With auth on, ``name`` is the
    principal's name; with auth off it is the trimmed, NFC-normalized self-reported name.
    ``auth_via`` and ``acted_as_admin`` go to ``record_verdict`` unchanged.
    """

    name: str
    auth_via: str
    acted_as_admin: bool = False


def _norm(name: Optional[str]) -> str:
    s = unicodedata.normalize("NFC", name or "").strip()
    return unicodedata.normalize("NFC", s.casefold()).strip()


def auth_enabled(auth_mode: Optional[str]) -> bool:
    return (auth_mode or "").lower().strip() not in _AUTH_OFF_MODES


def db_roster(domain_key: str) -> list[str]:
    """Active expert names of a domain, read from ontology_experts."""
    from app.ontology_review.service import list_experts

    return [e["principal_name"] for e in list_experts(domain_key, include_inactive=False)]


def authorize_domain_action(
    principal: Optional[Principal], *, auth_mode: Optional[str], domain_key: str,
    decided_by: Optional[str], admin_override: bool, roster: Optional[Roster] = None,
) -> ActorDecision:
    """Resolve who may act on a proposal routed to ``domain_key``, or raise OntologyError (400/403)."""
    enabled = auth_enabled(auth_mode)
    self_reported = ""
    if not enabled:
        self_reported = unicodedata.normalize("NFC", (decided_by or "").strip())
        if not self_reported:
            raise OntologyError(400, "decided_by is required")

    members = {n for n in (_norm(x) for x in (roster or db_roster)(domain_key)) if n}
    if not members:
        raise OntologyError(403, f"분야 {domain_key!r}에 담당자 미등록: 판정할 수 없습니다")

    if not enabled:
        if _norm(self_reported) not in members:
            raise OntologyError(403, f"{self_reported!r} is not a registered expert of domain {domain_key!r} (담당자 아님)")
        return ActorDecision(name=self_reported, auth_via="anonymous", acted_as_admin=False)

    if principal is None or not principal.has_any(ROLE_SENIOR, ROLE_ADMIN):
        raise OntologyError(403, "senior or admin role required")
    name = (principal.name or "").strip()
    if not name or principal.auth_via == "anonymous":
        raise OntologyError(403, "an authenticated principal is required")
    if _norm(name) in members:
        return ActorDecision(name=name, auth_via=principal.auth_via, acted_as_admin=False)
    if admin_override and principal.has_any(ROLE_ADMIN):
        return ActorDecision(name=name, auth_via=principal.auth_via, acted_as_admin=True)
    raise OntologyError(403, f"{name!r} is not a registered expert of domain {domain_key!r} (담당자 아님)")
