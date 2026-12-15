"""Domain authorization policy (pure unit tests: the roster is injected, no DB)."""

from __future__ import annotations

import unicodedata

import pytest

from app.auth.principal import ALL_ROLES, ANON_OPEN, Principal
from app.ontology_review.authz import ActorDecision, authorize_domain_action
from app.ontology_review.service import OntologyError


def _roster(*names):
    calls = []

    def roster(domain_key):
        calls.append(domain_key)
        return list(names)

    roster.calls = calls
    return roster


def P(name="kim", roles=("senior",), via="apikey"):
    return Principal(sub=f"sub-{name}", name=name, roles=frozenset(roles), auth_via=via)


def auth_on(principal, *, roster, decided_by=None, admin_override=False, domain="Linux", mode="apikey"):
    return authorize_domain_action(
        principal, auth_mode=mode, domain_key=domain, decided_by=decided_by,
        admin_override=admin_override, roster=roster)


def auth_off(*, roster, decided_by, domain="Linux", principal=ANON_OPEN):
    return authorize_domain_action(
        principal, auth_mode="off", domain_key=domain, decided_by=decided_by,
        admin_override=False, roster=roster)


def _denied(fn, status=403):
    with pytest.raises(OntologyError) as ei:
        fn()
    assert ei.value.status_code == status
    return ei.value.detail


# ---------------------------------------------------------------- auth on

def test_auth_on_senior_on_roster_is_resolved_to_principal_name():
    r = _roster("kim", "lee")
    d = auth_on(P("kim"), roster=r, decided_by="somebody else")
    assert d == ActorDecision(name="kim", auth_via="apikey", acted_as_admin=False)
    assert r.calls == ["Linux"]


def test_auth_on_decided_by_is_overridden_not_trusted():
    # roster has only "kim"; the caller claims to be kim but the principal is lee -> denied
    _denied(lambda: auth_on(P("lee"), roster=_roster("kim"), decided_by="kim"))


@pytest.mark.parametrize("mode", ["apikey", "oidc_stub", "oidc", "OIDC", " apikey "])
def test_every_mode_but_off_enables_auth(mode):
    assert auth_on(P("kim"), roster=_roster("kim"), mode=mode).name == "kim"
    # and decided_by is NOT required in these modes
    _denied(lambda: auth_on(P("kim", roles=("viewer",)), roster=_roster("kim"), mode=mode))


@pytest.mark.parametrize("mode", ["off", "OFF", "", "disabled", "none", None])
def test_off_modes_use_self_reported_name(mode):
    d = authorize_domain_action(P("kim", roles=("viewer",)), auth_mode=mode, domain_key="Linux",
                                decided_by="lee", admin_override=False, roster=_roster("lee"))
    assert d == ActorDecision(name="lee", auth_via="anonymous", acted_as_admin=False)


@pytest.mark.parametrize("roles", [("viewer",), ("author",), ("viewer", "author"), ()])
def test_auth_on_requires_senior_or_admin_role_even_if_on_roster(roles):
    detail = _denied(lambda: auth_on(P("kim", roles=roles), roster=_roster("kim")))
    assert "senior" in detail and "admin" in detail


def test_auth_on_senior_role_alone_is_enough_and_admin_role_alone_is_enough_when_listed():
    assert auth_on(P("kim", roles=("senior",)), roster=_roster("kim")).acted_as_admin is False
    d = auth_on(P("kim", roles=("admin",)), roster=_roster("kim"))
    assert d.acted_as_admin is False  # on the roster -> acts as an expert, not as admin


def test_auth_on_not_on_roster_is_403_with_domain_in_message():
    detail = _denied(lambda: auth_on(P("park"), roster=_roster("kim"), domain="Network"))
    assert "Network" in detail and "담당자" in detail


def test_auth_on_roster_match_is_normalized():
    assert auth_on(P("  KIM  "), roster=_roster("kim")).name == "KIM"
    assert auth_on(P("kim"), roster=_roster("Kim ")).name == "kim"


def test_auth_on_principal_none_or_blank_name_or_anonymous_is_denied():
    _denied(lambda: auth_on(None, roster=_roster("kim")))
    _denied(lambda: auth_on(P("   "), roster=_roster("")))
    _denied(lambda: auth_on(P("anonymous", roles=ALL_ROLES, via="anonymous"), roster=_roster("anonymous")))


def test_auth_on_returns_principal_auth_via():
    assert auth_on(P("kim", via="oidc"), roster=_roster("kim")).auth_via == "oidc"
    assert auth_on(P("kim", via="oidc_stub"), roster=_roster("kim")).auth_via == "oidc_stub"


# ---------------------------------------------------------------- admin override

def test_admin_not_on_roster_denied_when_override_off():
    detail = _denied(lambda: auth_on(P("root", roles=("admin",)), roster=_roster("kim"), admin_override=False))
    assert "담당자" in detail


def test_admin_not_on_roster_acts_as_admin_when_override_on():
    d = auth_on(P("root", roles=("admin",)), roster=_roster("kim"), admin_override=True)
    assert d == ActorDecision(name="root", auth_via="apikey", acted_as_admin=True)


def test_senior_cannot_use_admin_override():
    _denied(lambda: auth_on(P("park", roles=("senior",)), roster=_roster("kim"), admin_override=True))
    # senior+author with override on is still not an admin
    _denied(lambda: auth_on(P("park", roles=("senior", "author")), roster=_roster("kim"), admin_override=True))


def test_admin_override_does_not_apply_without_auth():
    # auth off: override has no meaning, only the roster counts
    with pytest.raises(OntologyError) as ei:
        authorize_domain_action(ANON_OPEN, auth_mode="off", domain_key="Linux", decided_by="root",
                                admin_override=True, roster=_roster("kim"))
    assert ei.value.status_code == 403


# ---------------------------------------------------------------- no experts

@pytest.mark.parametrize("override", [False, True])
def test_domain_without_experts_is_refused_for_everyone_with_auth_on(override):
    for roles in (("senior",), ("admin",), ("admin", "senior")):
        detail = _denied(lambda: auth_on(P("root", roles=roles), roster=_roster(), admin_override=override,
                                         domain="Ceph"))
        assert "담당자 미등록" in detail and "Ceph" in detail


def test_domain_without_experts_is_refused_with_auth_off():
    detail = _denied(lambda: auth_off(roster=_roster(), decided_by="kim", domain="Ceph"))
    assert "담당자 미등록" in detail


def test_blank_roster_entries_do_not_count_as_experts():
    _denied(lambda: auth_off(roster=_roster("", "   "), decided_by="   "), status=400)
    _denied(lambda: auth_on(P("kim"), roster=_roster("", "  ")))


# ---------------------------------------------------------------- auth off

def test_auth_off_name_match_returns_trimmed_name_and_anonymous():
    d = auth_off(roster=_roster("홍길동"), decided_by="  홍길동 ")
    assert d == ActorDecision(name="홍길동", auth_via="anonymous", acted_as_admin=False)


@pytest.mark.parametrize("value", [None, "", "   ", "\t\n"])
def test_auth_off_blank_decided_by_is_400(value):
    _denied(lambda: auth_off(roster=_roster("kim"), decided_by=value), status=400)


def test_auth_off_name_not_on_roster_is_403():
    detail = _denied(lambda: auth_off(roster=_roster("kim"), decided_by="lee", domain="Storage"))
    assert "Storage" in detail


def test_auth_off_casefold_and_nfc_normalization():
    assert auth_off(roster=_roster("Kim Minsu"), decided_by="kim minsu").name == "kim minsu"
    nfd = unicodedata.normalize("NFD", "홍길동")
    nfc = unicodedata.normalize("NFC", "홍길동")
    assert nfd != nfc
    d = auth_off(roster=_roster(nfc), decided_by=nfd)
    assert d.name == nfc  # the resolved actor is NFC so nonce issue and verdict agree
    d = auth_off(roster=_roster(nfd), decided_by=nfc)
    assert d.name == nfc


def test_auth_off_internal_whitespace_runs_are_collapsed():
    # shared service.normalize_name: whitespace runs collapse, but a missing space is still a different name
    assert auth_off(roster=_roster("kim minsu"), decided_by="kim  minsu").auth_via == "anonymous"
    assert auth_off(roster=_roster("kim  minsu"), decided_by="kim minsu").auth_via == "anonymous"
    _denied(lambda: auth_off(roster=_roster("kim minsu"), decided_by="kimminsu"))


def test_auth_off_ignores_principal_roles():
    d = auth_off(roster=_roster("kim"), decided_by="kim", principal=P("x", roles=("viewer",)))
    assert d.auth_via == "anonymous" and d.name == "kim"


def test_actor_decision_is_frozen():
    d = ActorDecision(name="a", auth_via="anonymous", acted_as_admin=False)
    with pytest.raises(Exception):
        d.name = "b"  # type: ignore[misc]
