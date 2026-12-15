"""authorize_domain_action with the real roster (ontology_experts) on a scratch Postgres."""

from __future__ import annotations

import os

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from sqlalchemy import text  # noqa: E402

from app.auth.principal import Principal  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.authz import ActorDecision, authorize_domain_action, db_roster  # noqa: E402
from app.ontology_review.service import OntologyError  # noqa: E402


@pytest.fixture(autouse=True)
def clean():
    def _c():
        with session_scope() as s:
            # ontology_verdicts has a BEFORE TRUNCATE guard (append-only): test cleanup disables user triggers briefly.
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical = 'ZAuthz Oracle'"))

    _c()
    yield
    _c()


def _auth(mode, domain, decided_by=None, principal=None, override=False):
    return authorize_domain_action(principal, auth_mode=mode, domain_key=domain, decided_by=decided_by,
                                   admin_override=override)


def test_db_roster_lists_only_active_experts_of_the_domain():
    svc.add_expert("Linux", "Kim", "root")
    svc.add_expert("Linux", "Lee", "root")
    svc.add_expert("Network", "Park", "root")
    svc.remove_expert("Linux", "Lee")
    assert db_roster("Linux") == ["Kim"]
    assert db_roster("Ceph") == []


def test_auth_off_uses_db_roster_with_normalization():
    svc.add_expert("Linux", "Hong Gildong", "root")
    assert _auth("off", "Linux", "  hong gildong ") == ActorDecision("hong gildong", "anonymous", False)
    with pytest.raises(OntologyError) as ei:
        _auth("off", "Network", "hong gildong")
    assert ei.value.status_code == 403 and "담당자 미등록" in ei.value.detail
    with pytest.raises(OntologyError) as ei:
        _auth("off", "Linux", "someone else")
    assert ei.value.status_code == 403


def test_deactivated_expert_is_refused_and_reactivation_restores():
    svc.add_expert("Linux", "Kim", "root")
    svc.remove_expert("Linux", "Kim")
    with pytest.raises(OntologyError) as ei:
        _auth("off", "Linux", "Kim")
    assert ei.value.status_code == 403 and "담당자 미등록" in ei.value.detail  # no active experts left
    svc.add_expert("Linux", "Kim", "root")
    assert _auth("off", "Linux", "kim").name == "kim"


def test_auth_on_with_db_roster_and_admin_override():
    svc.add_expert("Linux", "kim", "root")
    senior = Principal(sub="s", name="kim", roles=frozenset({"senior"}), auth_via="apikey")
    admin = Principal(sub="a", name="root", roles=frozenset({"admin"}), auth_via="apikey")
    assert _auth("apikey", "Linux", principal=senior) == ActorDecision("kim", "apikey", False)
    with pytest.raises(OntologyError):
        _auth("apikey", "Linux", principal=admin)
    assert _auth("apikey", "Linux", principal=admin, override=True) == ActorDecision("root", "apikey", True)


def test_resolved_actor_name_works_for_nonce_and_verdict_round_trip():
    """The ActorDecision name is accepted by both issue_nonce and record_verdict (the service binds them)."""

    svc.add_expert("Database", "Hong Gildong", "root")
    with session_scope() as s:
        s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES ('ZAuthz Oracle', '{}') ON CONFLICT DO NOTHING"))
    p = svc.create_human_proposal("component_domain", "ZAuthz Oracle", "Database", "Database", "why", "kim")
    actor = _auth("off", "Database", "  hong gildong  ")
    n = svc.issue_nonce(p["id"], actor.name)["nonce"]
    out = svc.record_verdict(p["id"], "confirm", decided_by=actor.name, auth_via=actor.auth_via, nonce=n,
                             acted_as_admin=actor.acted_as_admin)
    assert out["proposal"]["status"] == "confirmed" and out["verdict"]["decided_by"] == "hong gildong"
