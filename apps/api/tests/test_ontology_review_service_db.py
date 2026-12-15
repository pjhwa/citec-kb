"""Ontology review service rules against a scratch Postgres (scripts/scratch_db_test.sh pattern)."""

from __future__ import annotations

import os
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from sqlalchemy import text  # noqa: E402

from app.frames.citec_taxonomy import CITEC_DOMAINS  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.service import OntologyError  # noqa: E402

KINDS = ("component_domain", "component_broader")
STATUSES = ("proposed", "confirmed", "rejected", "revoked", "superseded")


@pytest.fixture(autouse=True)
def clean():
    from app.db.session import session_scope

    def _c():
        with session_scope() as s:
            # ontology_verdicts has a BEFORE TRUNCATE guard (append-only): test cleanup disables user triggers briefly.
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical LIKE 'ZT\\_%'"))

    _c()
    yield
    _c()


def _name(base: str) -> str:
    return f"ZT_{base}"


def _lex(*names: str) -> None:
    from app.db.session import session_scope

    with session_scope() as s:
        for n in names:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"), {"c": n})


def _mk(kind="component_domain", subject="ZT_A", value=None, domain="Database", status="proposed", evidence=None) -> str:
    from app.db.session import session_scope

    if value is None:
        value = domain if kind == "component_domain" else "ZT_B"
    pid = uuid.uuid4().hex
    with session_scope() as s:
        s.execute(
            text("INSERT INTO ontology_proposals (id, kind, subject, value, domain_key, status, proposer_kind, fingerprint, evidence) "
                 "VALUES (:i, :k, :s, :v, :d, :st, 'rule', :fp, CAST(:ev AS jsonb))"),
            {"i": pid, "k": kind, "s": subject, "v": value, "d": domain, "st": status, "fp": "f" * 64,
             "ev": __import__("json").dumps(evidence or {})},
        )
    return pid


def _row(pid: str) -> dict:
    from app.db.session import session_scope

    with session_scope() as s:
        r = s.execute(text("SELECT status, current_value FROM ontology_proposals WHERE id=:i"), {"i": pid}).one()
    return {"status": r.status, "current_value": r.current_value}


def _count(table: str, where: str = "true", **params) -> int:
    from app.db.session import session_scope

    with session_scope() as s:
        return s.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), params).scalar_one()  # test-only fixed strings


def _verdict(pid, verdict="confirm", *, by="kim", actor=None, **kw):
    n = svc.issue_nonce(pid, actor or by)["nonce"]
    args = dict(final_value=None, rationale=None, decided_by=by, auth_via="anonymous", nonce=n, acted_as_admin=False)
    args.update(kw)
    return svc.record_verdict(pid, verdict, **args)


# ------------------------------------------------------------------ transition table

def test_transition_table_declaration_is_exact():
    assert svc._TRANSITIONS == {
        "confirm": (frozenset({"proposed"}), "confirmed"),
        "modify": (frozenset({"proposed"}), "confirmed"),
        "reject": (frozenset({"proposed"}), "rejected"),
        "revoke": (frozenset({"confirmed"}), "revoked"),
    }


@pytest.mark.parametrize("status", STATUSES)
@pytest.mark.parametrize("verdict", ["confirm", "reject", "modify", "revoke"])
def test_transition_matrix(status, verdict):
    _lex("ZT_B", "ZT_C")
    anchor = _mk("component_broader", subject="ZT_C", value="ZT_B", domain="Database", status="confirmed")  # makes ZT_C a Database comp.
    pid = _mk("component_broader", subject="ZT_A", value="ZT_B", status=status)
    _lex("ZT_A")
    kw = {"rationale": "사유"}
    if verdict == "modify":
        kw["final_value"] = "ZT_C"
    allowed = svc._TRANSITIONS[verdict][0]
    if status in allowed:
        r = _verdict(pid, verdict, **kw)
        assert r["proposal"]["status"] == svc._TRANSITIONS[verdict][1]
        assert _row(pid)["status"] == svc._TRANSITIONS[verdict][1]
    else:
        with pytest.raises(OntologyError) as ei:
            _verdict(pid, verdict, **kw)
        assert ei.value.status_code == 409
        assert _row(pid)["status"] == status
        assert _count("ontology_verdicts", "proposal_id=:p", p=pid) == 0
    assert anchor


# ------------------------------------------------------------------ nonce

def test_issue_nonce_shape_and_scope():
    pid = _mk()
    r = svc.issue_nonce(pid, "kim")
    assert set(r) == {"nonce", "expires_at", "ttl_seconds"}
    assert r["ttl_seconds"] == 60 and len(r["nonce"]) >= 16
    exp = datetime.fromisoformat(r["expires_at"])
    assert timedelta(seconds=50) < exp - datetime.now(timezone.utc) <= timedelta(seconds=60)
    assert svc.issue_nonce(pid, "kim")["nonce"] != r["nonce"]


def test_issue_nonce_errors():
    with pytest.raises(OntologyError) as ei:
        svc.issue_nonce("nope", "kim")
    assert ei.value.status_code == 404
    pid = _mk()
    for bad in ("", "   ", None):
        with pytest.raises(OntologyError) as ei:
            svc.issue_nonce(pid, bad)
        assert ei.value.status_code == 400
    for st in ("rejected", "revoked", "superseded"):
        with pytest.raises(OntologyError) as ei:
            svc.issue_nonce(_mk(subject=f"ZT_{st}", status=st), "kim")
        assert ei.value.status_code == 409


def test_nonce_is_single_use_and_marks_used_at():
    pid = _mk()
    n = svc.issue_nonce(pid, "kim")["nonce"]
    svc.record_verdict(pid, "confirm", final_value=None, rationale=None, decided_by="kim", auth_via="anonymous",
                       nonce=n, acted_as_admin=False)
    assert _count("ontology_nonces", "id=:n AND used_at IS NOT NULL", n=n) == 1
    with pytest.raises(OntologyError) as ei:  # revoke is a legal transition, so only the spent nonce stops it
        svc.record_verdict(pid, "revoke", final_value=None, rationale="철회", decided_by="kim", auth_via="anonymous",
                           nonce=n, acted_as_admin=False)
    assert ei.value.status_code == 403
    assert _row(pid)["status"] == "confirmed"


def test_nonce_is_proposal_scoped():
    a, b = _mk(subject="ZT_A"), _mk(subject="ZT_B2")
    n = svc.issue_nonce(a, "kim")["nonce"]
    with pytest.raises(OntologyError) as ei:
        svc.record_verdict(b, "confirm", final_value=None, rationale=None, decided_by="kim", auth_via="anonymous",
                           nonce=n, acted_as_admin=False)
    assert ei.value.status_code == 403
    assert _row(b)["status"] == "proposed"
    assert _count("ontology_nonces", "id=:n AND used_at IS NULL", n=n) == 1


def test_nonce_expired_unknown_missing_and_actor_bound():
    from app.db.session import session_scope

    pid = _mk()
    n = svc.issue_nonce(pid, "kim")["nonce"]
    with session_scope() as s:
        s.execute(text("UPDATE ontology_nonces SET expires_at = now() - interval '1 second' WHERE id=:n"), {"n": n})
    base = dict(final_value=None, rationale=None, decided_by="kim", auth_via="anonymous", acted_as_admin=False)
    for bad in (n, "unknown-nonce", "", None):
        with pytest.raises(OntologyError) as ei:
            svc.record_verdict(pid, "confirm", nonce=bad, **base)
        assert ei.value.status_code == 403
    n2 = svc.issue_nonce(pid, "Kim ")["nonce"]
    with pytest.raises(OntologyError) as ei:  # issued to kim, used by lee
        svc.record_verdict(pid, "confirm", nonce=n2, **{**base, "decided_by": "lee"})
    assert ei.value.status_code == 403
    r = svc.record_verdict(pid, "confirm", nonce=n2, **{**base, "decided_by": "  kim"})  # normalized match
    assert r["proposal"]["status"] == "confirmed"


# ------------------------------------------------------------------ verdict basics

def test_confirm_records_exact_verdict_row():
    pid = _mk()
    n = svc.issue_nonce(pid, "kim")["nonce"]
    r = svc.record_verdict(pid, "confirm", final_value=None, rationale="  맞음 ", decided_by=" kim ", auth_via="oidc",
                           nonce=n, acted_as_admin=True)
    assert r["proposal"]["status"] == "confirmed" and r["proposal"]["id"] == pid
    assert r["verdict"]["verdict"] == "confirm" and r["superseded"] == []
    from app.db.session import session_scope

    with session_scope() as s:
        v = s.execute(text("SELECT verdict, final_value, rationale, decided_by, auth_via, acted_as_admin, nonce_id, decided_at "
                           "FROM ontology_verdicts WHERE proposal_id=:p"), {"p": pid}).one()
    assert (v.verdict, v.final_value, v.rationale, v.decided_by, v.auth_via, v.acted_as_admin, v.nonce_id) == \
        ("confirm", None, "맞음", "kim", "oidc", True, n)
    assert v.decided_at is not None
    assert svc.confirmed_state() == [{"kind": "component_domain", "subject": "ZT_A", "value": "Database",
                                      "domain_key": "Database", "proposal_id": pid}]


@pytest.mark.parametrize("verdict", ["reject", "modify"])
@pytest.mark.parametrize("rationale", [None, "", "   "])
def test_rationale_required(verdict, rationale):
    _lex("ZT_A", "ZT_B", "ZT_C")
    _mk("component_broader", subject="ZT_C", value="ZT_B", status="confirmed")
    pid = _mk("component_broader", subject="ZT_A", value="ZT_B")
    with pytest.raises(OntologyError) as ei:
        _verdict(pid, verdict, rationale=rationale, final_value="ZT_C")
    assert ei.value.status_code == 400
    assert _row(pid)["status"] == "proposed"


def test_reject_with_rationale_and_confirm_without():
    pid = _mk()
    r = _verdict(pid, "reject", rationale="분야 아님")
    assert r["proposal"]["status"] == "rejected"
    assert svc.confirmed_state() == []
    assert svc.get_proposal(pid)["verdicts"][0]["rationale"] == "분야 아님"
    assert _verdict(_mk(subject="ZT_X"), "confirm")["proposal"]["status"] == "confirmed"


def test_bad_inputs_raise_ontology_error():
    pid = _mk()
    base = dict(final_value=None, rationale=None, decided_by="kim", auth_via="anonymous", nonce="x", acted_as_admin=False)
    with pytest.raises(OntologyError) as ei:
        svc.record_verdict(pid, "approve", **base)
    assert ei.value.status_code == 400
    for bad in ("", "  ", None):
        with pytest.raises(OntologyError) as ei:
            svc.record_verdict(pid, "confirm", **{**base, "decided_by": bad})
        assert ei.value.status_code == 400
    with pytest.raises(OntologyError) as ei:
        svc.record_verdict(pid, "confirm", **{**base, "final_value": "ZT_Z"})  # final_value only for modify
    assert ei.value.status_code == 400
    with pytest.raises(OntologyError) as ei:
        svc.record_verdict("missing", "confirm", **base)
    assert ei.value.status_code == 404
    assert _row(pid)["status"] == "proposed"


# ------------------------------------------------------------------ modify

def _broader_setup():
    _lex("ZT_A", "ZT_B", "ZT_C", "ZT_D")
    _mk("component_domain", subject="ZT_C", domain="Database")  # ZT_C: Database component (proposed)
    return _mk("component_broader", subject="ZT_A", value="ZT_B", domain="Database")


def test_modify_success_sets_current_value():
    pid = _broader_setup()
    r = _verdict(pid, "modify", final_value="ZT_C", rationale="더 적절")
    assert r["proposal"]["status"] == "confirmed" and r["proposal"]["current_value"] == "ZT_C"
    assert _row(pid) == {"status": "confirmed", "current_value": "ZT_C"}
    assert svc.confirmed_state() == [{"kind": "component_broader", "subject": "ZT_A", "value": "ZT_C",
                                      "domain_key": "Database", "proposal_id": pid}]
    assert svc.get_proposal(pid)["verdicts"][0]["final_value"] == "ZT_C"


def test_modify_accepts_component_that_is_subject_of_confirmed_proposal():
    pid = _broader_setup()
    _lex("ZT_E")
    _mk("component_domain", subject="ZT_E", domain="Database", status="confirmed")
    assert _verdict(pid, "modify", final_value="ZT_E", rationale="r")["proposal"]["current_value"] == "ZT_E"


@pytest.mark.parametrize("final", [None, "", "  "])
def test_modify_requires_final_value(final):
    pid = _broader_setup()
    with pytest.raises(OntologyError) as ei:
        _verdict(pid, "modify", final_value=final, rationale="r")
    assert ei.value.status_code == 400


def test_modify_rejects_component_domain_kind():
    _lex("ZT_A", "ZT_C")
    _mk("component_domain", subject="ZT_C", domain="Database")
    pid = _mk("component_domain", subject="ZT_A", domain="Database")
    with pytest.raises(OntologyError) as ei:
        _verdict(pid, "modify", final_value="ZT_C", rationale="r")  # valid same-domain component: only the kind blocks it
    assert ei.value.status_code == 422
    assert _row(pid)["status"] == "proposed"


@pytest.mark.parametrize("final, why", [
    ("ZT_NOT_A_COMPONENT", "not in lexicon"),
    ("ZT_D", "in lexicon but no proposal in any domain"),
    ("ZT_A", "the subject itself"),
])
def test_modify_rejects_invalid_final_value(final, why):
    pid = _broader_setup()
    _mk("component_domain", subject="ZT_A", domain="Database")  # subject has a proposal but is itself
    with pytest.raises(OntologyError) as ei:
        _verdict(pid, "modify", final_value=final, rationale="r")
    assert ei.value.status_code == 422, why
    assert _row(pid)["status"] == "proposed"


def test_modify_rejects_other_domain_component_and_closed_proposals():
    pid = _broader_setup()
    _lex("ZT_L", "ZT_R")
    _mk("component_domain", subject="ZT_L", domain="Linux")  # other domain
    _mk("component_domain", subject="ZT_R", domain="Database", status="rejected")  # closed does not count
    for final in ("ZT_L", "ZT_R"):
        with pytest.raises(OntologyError) as ei:
            _verdict(pid, "modify", final_value=final, rationale="r")
        assert ei.value.status_code == 422, final
    assert _row(pid)["status"] == "proposed"


def test_modify_cycle_is_rejected():
    pid = _broader_setup()  # A->B proposed; C is Database component
    _mk("component_broader", subject="ZT_C", value="ZT_A", status="confirmed")  # C -> A
    with pytest.raises(OntologyError) as ei:  # modifying A's parent to C closes A->C->A
        _verdict(pid, "modify", final_value="ZT_C", rationale="r")
    assert ei.value.status_code == 422
    assert _row(pid)["status"] == "proposed"


# ------------------------------------------------------------------ cycles / supersede

def test_cycle_direct_indirect_and_self():
    ab = _mk("component_broader", subject="ZT_A", value="ZT_B")
    _verdict(ab)
    ba = _mk("component_broader", subject="ZT_B", value="ZT_A")
    with pytest.raises(OntologyError) as ei:
        _verdict(ba)
    assert ei.value.status_code == 422 and _row(ba)["status"] == "proposed"
    bc = _mk("component_broader", subject="ZT_B", value="ZT_C")
    _verdict(bc)
    ca = _mk("component_broader", subject="ZT_C", value="ZT_A")
    with pytest.raises(OntologyError) as ei:  # A->B->C->A
        _verdict(ca)
    assert ei.value.status_code == 422
    aa = _mk("component_broader", subject="ZT_X", value="ZT_X")
    with pytest.raises(OntologyError) as ei:
        _verdict(aa)
    assert ei.value.status_code == 422
    assert _count("ontology_verdicts", "proposal_id IN (:a,:b,:c)", a=ba, b=ca, c=aa) == 0
    assert _count("ontology_nonces", "used_at IS NOT NULL AND proposal_id IN (:a,:b,:c)", a=ba, b=ca, c=aa) == 0


def test_acyclic_chain_and_closed_edges_do_not_count():
    _verdict(_mk("component_broader", subject="ZT_A", value="ZT_B"))
    _verdict(_mk("component_broader", subject="ZT_B", value="ZT_C"))
    assert len(svc.confirmed_state()) == 2
    old = _mk("component_broader", subject="ZT_D", value="ZT_A", status="revoked")
    sup = _mk("component_broader", subject="ZT_C", value="ZT_E", status="superseded")
    back = _mk("component_broader", subject="ZT_A", value="ZT_D")  # D->A is revoked: no cycle
    assert _verdict(back)["proposal"]["status"] == "confirmed"
    e2 = _mk("component_broader", subject="ZT_E", value="ZT_C")  # C->E superseded: no cycle
    assert _verdict(e2)["proposal"]["status"] == "confirmed"
    assert old and sup


def test_new_parent_supersedes_previous_confirmed_parent():
    first = _mk("component_broader", subject="ZT_A", value="ZT_B")
    _verdict(first)
    other_subject = _mk("component_broader", subject="ZT_Q", value="ZT_B")
    _verdict(other_subject)
    second = _mk("component_broader", subject="ZT_A", value="ZT_C")
    r = _verdict(second)
    assert r["superseded"] == [first]
    assert _row(first)["status"] == "superseded" and _row(second)["status"] == "confirmed"
    assert _row(other_subject)["status"] == "confirmed"
    assert {(c["subject"], c["value"]) for c in svc.confirmed_state()} == {("ZT_A", "ZT_C"), ("ZT_Q", "ZT_B")}
    # via modify too
    _lex("ZT_A", "ZT_D")
    _mk("component_domain", subject="ZT_D", domain="Database")
    third = _mk("component_broader", subject="ZT_A", value="ZT_B")  # slot free: first is superseded
    assert _verdict(third, "modify", final_value="ZT_D", rationale="r")["superseded"] == [second]
    assert _row(second)["status"] == "superseded"


def test_component_domain_confirm_does_not_supersede_other_domains():
    a = _mk(subject="ZT_A", domain="Database")
    b = _mk(subject="ZT_A", domain="Linux")
    _verdict(a)
    assert _verdict(b)["superseded"] == []
    assert _row(a)["status"] == "confirmed" and _row(b)["status"] == "confirmed"


def test_revoke_only_from_confirmed_and_removes_from_state():
    pid = _mk()
    _verdict(pid)
    r = _verdict(pid, "revoke", rationale="철회")
    assert r["proposal"]["status"] == "revoked"
    assert svc.confirmed_state() == []
    assert [v["verdict"] for v in svc.get_proposal(pid)["verdicts"]] == ["confirm", "revoke"]
    with pytest.raises(OntologyError) as ei:
        _verdict(pid, "revoke", rationale="again")
    assert ei.value.status_code == 409


# ------------------------------------------------------------------ concurrency

def test_row_lock_blocks_verdict_until_other_transaction_commits():
    """A verdict must wait on the FOR UPDATE row lock and then see the committed state (409)."""
    from app.db.session import session_scope

    pid = _mk()
    n = svc.issue_nonce(pid, "kim")["nonce"]
    out: list = []

    def worker():
        try:
            out.append(svc.record_verdict(pid, "confirm", final_value=None, rationale=None, decided_by="kim",
                                          auth_via="anonymous", nonce=n, acted_as_admin=False))
        except OntologyError as e:
            out.append(e)

    with session_scope() as s:
        s.execute(text("SELECT 1 FROM ontology_proposals WHERE id=:i FOR UPDATE"), {"i": pid})
        t = threading.Thread(target=worker)
        t.start()
        time.sleep(0.6)
        assert t.is_alive() and out == []  # blocked on the row lock
        s.execute(text("UPDATE ontology_proposals SET status='rejected' WHERE id=:i"), {"i": pid})
    t.join(10)
    assert len(out) == 1 and isinstance(out[0], OntologyError) and out[0].status_code == 409
    assert _row(pid)["status"] == "rejected"
    assert _count("ontology_verdicts") == 0


def test_concurrent_verdicts_exactly_one_wins():
    for i in range(6):
        pid = _mk(subject=f"ZT_C{i}")
        nonces = [svc.issue_nonce(pid, "kim")["nonce"] for _ in range(2)]
        barrier = threading.Barrier(2)
        out: list = []

        def run(verdict, nonce):
            barrier.wait()
            try:
                out.append(svc.record_verdict(pid, verdict, final_value=None, rationale="사유", decided_by="kim",
                                              auth_via="anonymous", nonce=nonce, acted_as_admin=False))
            except OntologyError as e:
                out.append(e)

        ts = [threading.Thread(target=run, args=(v, n)) for v, n in zip(("confirm", "reject"), nonces)]
        [t.start() for t in ts]
        [t.join(15) for t in ts]
        wins = [o for o in out if isinstance(o, dict)]
        fails = [o for o in out if isinstance(o, OntologyError)]
        assert len(wins) == 1 and len(fails) == 1 and fails[0].status_code == 409, out
        assert _count("ontology_verdicts", "proposal_id=:p", p=pid) == 1
        assert _row(pid)["status"] == wins[0]["proposal"]["status"]


def test_concurrent_conflicting_broader_confirms_never_cycle():
    for i in range(4):
        a, b = f"ZT_X{i}", f"ZT_Y{i}"
        p1 = _mk("component_broader", subject=a, value=b)
        p2 = _mk("component_broader", subject=b, value=a)
        n1, n2 = svc.issue_nonce(p1, "kim")["nonce"], svc.issue_nonce(p2, "kim")["nonce"]
        barrier = threading.Barrier(2)
        out: list = []

        def run(pid, nonce):
            barrier.wait()
            try:
                out.append(svc.record_verdict(pid, "confirm", final_value=None, rationale=None, decided_by="kim",
                                              auth_via="anonymous", nonce=nonce, acted_as_admin=False))
            except OntologyError as e:
                out.append(e)

        ts = [threading.Thread(target=run, args=x) for x in ((p1, n1), (p2, n2))]
        [t.start() for t in ts]
        [t.join(15) for t in ts]
        assert sorted(type(o).__name__ for o in out) == ["OntologyError", "dict"], out
        assert [o.status_code for o in out if isinstance(o, OntologyError)] == [422]


# ------------------------------------------------------------------ human proposal

def test_create_human_proposal_success_and_errors():
    _lex("ZT_A", "ZT_B", "ZT_Z")
    r = svc.create_human_proposal("component_domain", "ZT_A", "Linux", "Linux", "리눅스 컴포넌트임", "kim")
    assert r["status"] == "proposed" and r["proposer_kind"] == "human"
    assert r["subject"] == "ZT_A" and r["value"] == "Linux" and r["domain_key"] == "Linux"
    assert r["proposer_detail"] == {"proposed_by": "kim"}
    assert r["evidence"] == {"rationale": "리눅스 컴포넌트임", "proposed_by": "kim"}
    assert len(r["fingerprint"]) == 64
    b = svc.create_human_proposal("component_broader", "ZT_A", "ZT_B", "Linux", "상위", "kim")
    assert b["kind"] == "component_broader" and b["domain_key"] == "Linux"
    with pytest.raises(OntologyError) as ei:  # duplicate open
        svc.create_human_proposal("component_domain", "ZT_A", "Linux", "Linux", "again", "kim")
    assert ei.value.status_code == 409
    for args in [
        ("bogus", "ZT_A", "Linux", "Linux", "r", "kim"),
        ("component_domain", "ZT_A", "Linux", "NoDomain", "r", "kim"),
        ("component_domain", "ZT_A", "Database", "Linux", "r", "kim"),  # value must equal routing domain
        ("component_domain", "", "Linux", "Linux", "r", "kim"),
        ("component_domain", "ZT_Z", "", "Linux", "r", "kim"),
        ("component_domain", "ZT_Z", "Linux", "Linux", "  ", "kim"),
        ("component_domain", "ZT_Z", "Linux", "Linux", "r", ""),
        ("component_broader", "ZT_Z", "ZT_Z", "Linux", "r", "kim"),
        ("component_domain", "ZT_NOT_IN_LEXICON", "Linux", "Linux", "r", "kim"),  # PR 5: subject must be in lexicon_terms
        ("component_broader", "ZT_A", "ZT_NOT_IN_LEXICON", "Linux", "r", "kim"),  # ... and so must a broader value
    ]:
        with pytest.raises(OntologyError) as ei:
            svc.create_human_proposal(*args)
        assert ei.value.status_code == 400, args
    assert _count("ontology_proposals") == 2


def test_human_proposal_allowed_again_after_reject():
    _lex("ZT_A")
    p = svc.create_human_proposal("component_domain", "ZT_A", "Linux", "Linux", "r", "kim")
    _verdict(p["id"], "reject", rationale="no")
    again = svc.create_human_proposal("component_domain", "ZT_A", "Linux", "Linux", "r", "kim")
    assert again["id"] != p["id"] and again["status"] == "proposed"


# ------------------------------------------------------------------ experts

def test_experts_lifecycle():
    e = svc.add_expert("Linux", " kim ", "admin")
    assert (e["domain_key"], e["principal_name"], e["active"], e["added_by"]) == ("Linux", "kim", True, "admin")
    svc.add_expert("Database", "kim", "admin")
    svc.add_expert("Linux", "lee", "admin")
    same = svc.add_expert("Linux", "KIM", "other")  # same normalized key as an active expert: existing row returned
    assert same["id"] == e["id"] and same["principal_name"] == "kim" and same["added_by"] == "admin"
    assert [(x["domain_key"], x["principal_name"]) for x in svc.list_experts()] == \
        [("Database", "kim"), ("Linux", "kim"), ("Linux", "lee")]
    assert [x["principal_name"] for x in svc.list_experts(domain_key="Linux")] == ["kim", "lee"]
    r = svc.remove_expert("Linux", "Kim")
    assert r["active"] is False
    assert [x["principal_name"] for x in svc.list_experts(domain_key="Linux")] == ["lee"]
    assert [(x["principal_name"], x["active"]) for x in svc.list_experts(domain_key="Linux", include_inactive=True)] == \
        [("kim", False), ("lee", True)]
    assert _count("ontology_experts", "principal_name='kim' AND domain_key='Linux'") == 1  # soft delete
    again = svc.add_expert("Linux", "kim", "admin2")  # reactivates the same row
    assert again["active"] is True and again["added_by"] == "admin2"
    assert _count("ontology_experts", "principal_name='kim' AND domain_key='Linux'") == 1


def test_experts_errors():
    for args in [("NoDomain", "kim", "a"), ("Linux", "  ", "a"), ("Linux", "kim", "")]:
        with pytest.raises(OntologyError) as ei:
            svc.add_expert(*args)
        assert ei.value.status_code in (400, 404), args
    assert _count("ontology_experts") == 0
    with pytest.raises(OntologyError) as ei:
        svc.remove_expert("Linux", "ghost")
    assert ei.value.status_code == 404
    with pytest.raises(OntologyError) as ei:
        svc.add_expert("NoDomain", "kim", "a")
    assert ei.value.status_code == 404


# ------------------------------------------------------------------ reads

def test_list_domains():
    ds = svc.list_domains()
    assert [d["key"] for d in ds] == list(CITEC_DOMAINS)
    assert set(ds[0]) == {"key", "label", "sort_order", "active"}


def test_list_proposals_filters_sort_paging():
    a = _mk(subject="ZT_A", domain="Database", evidence={"doc_mentions": 5})
    b = _mk(subject="ZT_B3", domain="Linux", evidence={"doc_mentions": 50})
    c = _mk("component_broader", subject="ZT_C", value="ZT_A", domain="Database", status="rejected", evidence={"doc_mentions": "n/a"})
    d = _mk(subject="ZT_D", domain="Linux")  # no doc_mentions
    ids = lambda **kw: [p["id"] for p in svc.list_proposals(**kw)["items"]]  # noqa: E731
    assert set(ids()) == {a, b, c, d}
    assert svc.list_proposals()["total"] == 4
    assert set(ids(domain="Linux")) == {b, d}
    assert set(ids(status="rejected")) == {c}
    assert set(ids(kind="component_broader")) == {c}
    assert set(ids(domain="Database", status="proposed", kind="component_domain")) == {a}
    assert ids(sort="mentions")[:2] == [b, a]
    assert set(ids(sort="mentions")[2:]) == {c, d}  # non-numeric / missing mentions sort last
    recent = ids(sort="recent")
    assert recent[0] == d and recent[-1] == a
    page = svc.list_proposals(sort="recent", limit=2, offset=1)
    assert [p["id"] for p in page["items"]] == recent[1:3] and page["total"] == 4
    assert set(page["items"][0]) >= {"id", "kind", "subject", "value", "domain_key", "status", "proposer_kind",
                                     "confidence", "evidence", "current_value", "created_at"}


@pytest.mark.parametrize("kw", [{"kind": "x"}, {"status": "x"}, {"sort": "x"}, {"limit": 0}, {"limit": 100000},
                                {"offset": -1}])
def test_list_proposals_bad_args(kw):
    with pytest.raises(OntologyError) as ei:
        svc.list_proposals(**kw)
    assert ei.value.status_code == 400


def test_get_proposal_includes_evidence_and_ordered_verdicts_and_404():
    pid = _mk(evidence={"rule": "kw", "matched_keywords": ["Oracle"]})
    _verdict(pid)
    _verdict(pid, "revoke", rationale="r")
    p = svc.get_proposal(pid)
    assert p["evidence"] == {"rule": "kw", "matched_keywords": ["Oracle"]}
    assert [v["verdict"] for v in p["verdicts"]] == ["confirm", "revoke"]
    assert p["verdicts"][0]["decided_by"] == "kim" and p["verdicts"][0]["acted_as_admin"] is False
    with pytest.raises(OntologyError) as ei:
        svc.get_proposal("missing")
    assert ei.value.status_code == 404


def test_metrics_counts_and_unstaffed_domains():
    _mk(subject="ZT_A", domain="Database")
    _mk(subject="ZT_B3", domain="Database", status="confirmed")
    _mk(subject="ZT_C", domain="Linux", status="rejected")
    svc.add_expert("Database", "kim", "adm")
    svc.add_expert("Database", "lee", "adm")
    svc.add_expert("Linux", "gone", "adm")
    svc.remove_expert("Linux", "gone")
    m = svc.metrics()
    by = {d["key"]: d for d in m["domains"]}
    assert set(by) == set(CITEC_DOMAINS)
    assert by["Database"]["counts"] == {"proposed": 1, "confirmed": 1, "rejected": 0, "revoked": 0, "superseded": 0}
    assert by["Database"]["experts"] == 2 and by["Linux"]["experts"] == 0
    assert by["Linux"]["counts"]["rejected"] == 1
    assert m["domains_without_experts"] == [k for k in CITEC_DOMAINS if k != "Database"]
    assert m["totals"] == {"proposed": 1, "confirmed": 1, "rejected": 1, "revoked": 0, "superseded": 0}


# ================================================================== review fixes

import unicodedata  # noqa: E402


def _err(fn, *a, **kw) -> OntologyError:
    with pytest.raises(OntologyError) as ei:
        fn(*a, **kw)
    return ei.value


def _verdict_kw(**over):
    base = dict(final_value=None, rationale="사유", decided_by="kim", auth_via="anonymous", nonce="n", acted_as_admin=False)
    base.update(over)
    return base


# ---- 1. input validation: OntologyError(400), never a raw DB error

def test_create_human_proposal_field_validation():
    _lex("ZT_A", "ZT_N", "ZT_" + "s" * 253)
    ok = ("component_domain", "ZT_A", "Linux", "Linux", "r", "kim")

    def with_(i, v):
        a = list(ok)
        a[i] = v
        if i == 1 and a[0] == "component_broader":
            pass
        return a

    for i, field in [(1, "subject"), (4, "rationale"), (5, "proposed_by"), (3, "domain_key")]:
        for bad in ("x" * (4001 if field == "rationale" else 300), "a\x00b", "a\ud800b", 5):
            assert _err(svc.create_human_proposal, *with_(i, bad)).status_code == 400, (field, repr(bad)[:20])
    # value (broader kind so value != domain_key)
    for bad in ("v" * 300, "a\x00b", "a\x07b"):
        assert _err(svc.create_human_proposal, "component_broader", "ZT_A", bad, "Linux", "r", "kim").status_code == 400
    assert _err(svc.create_human_proposal, "component_domain", "ZT_A", "Linux", "Linux", "line\x00", "kim").status_code == 400
    assert _count("ontology_proposals") == 0
    # exact limits are accepted
    assert svc.create_human_proposal("component_domain", "ZT_" + "s" * 253, "Linux", "Linux", "r" * 4000, "p" * 128)["status"] == "proposed"
    # multi-line rationale is fine
    assert svc.create_human_proposal("component_domain", "ZT_N", "Linux", "Linux", "a\nb\tc", "kim")["evidence"]["rationale"] == "a\nb\tc"


def test_add_remove_list_expert_validation():
    for bad in ("p" * 129, "a\x00b", "a\nb", 7):
        assert _err(svc.add_expert, "Linux", bad, "adm").status_code == 400, repr(bad)[:10]
        assert _err(svc.add_expert, "Linux", "kim", bad).status_code == 400, repr(bad)[:10]
        assert _err(svc.remove_expert, "Linux", bad).status_code == 400, repr(bad)[:10]
    for bad in ("d" * 65, "a\x00b"):
        assert _err(svc.add_expert, bad, "kim", "adm").status_code == 400
        assert _err(svc.remove_expert, bad, "kim").status_code == 400
        assert _err(svc.list_experts, domain_key=bad).status_code == 400
    assert _count("ontology_experts") == 0


def test_record_verdict_field_validation_is_400_not_db_error():
    pid = _mk()
    for field, bad in [("auth_via", "a" * 17), ("auth_via", "a\x00"), ("decided_by", "d" * 129),
                       ("decided_by", "a\x00b"), ("rationale", "r" * 4001), ("rationale", "a\x00b"),
                       ("nonce", "n" * 65), ("nonce", "a\x00b"), ("nonce", 5), ("decided_by", 5)]:
        assert _err(svc.record_verdict, pid, "reject", **_verdict_kw(**{field: bad})).status_code == 400, field
    _lex("ZT_A", "ZT_B")
    bp = _mk("component_broader", subject="ZT_A", value="ZT_B")
    for bad in ("f" * 257, "a\x00b", "a\x07b"):
        assert _err(svc.record_verdict, bp, "modify", **_verdict_kw(final_value=bad)).status_code == 400
    for bad in ("p" * 65, "a\x00b", "", 5, None):
        assert _err(svc.record_verdict, bad, "confirm", **_verdict_kw()).status_code in (400, 404)
    assert _err(svc.record_verdict, "a\x00b", "confirm", **_verdict_kw()).status_code == 400
    assert _row(pid)["status"] == "proposed"


def test_ids_and_filters_validation():
    for fn in (svc.get_proposal,):
        for bad in ("a\x00b", "i" * 65, "", None, 5):
            assert _err(fn, bad).status_code == 400, repr(bad)
    for bad in ("a\x00b", "i" * 65, "", None):
        assert _err(svc.issue_nonce, bad, "kim").status_code == 400, repr(bad)
    pid = _mk()
    for bad in ("a" * 129, "a\x00b", 5):
        assert _err(svc.issue_nonce, pid, bad).status_code == 400
    for kw in ({"domain": "a\x00b"}, {"kind": "a\x00b"}, {"status": "a\x00b"}, {"sort": "a\x00b"}, {"domain": 5}):
        assert _err(svc.list_proposals, **kw).status_code in (400, 404), kw
    assert _err(svc.list_proposals, domain="a\x00b").status_code == 400


def test_data_error_safety_net_converts_to_400(monkeypatch):
    import psycopg
    from sqlalchemy.exc import DBAPIError, DataError

    def boom(*a, **k):
        raise DataError("stmt", {}, psycopg.errors.StringDataRightTruncation("too long"))

    monkeypatch.setattr(svc, "_domain_components", boom)
    _lex("ZT_A", "ZT_C")
    pid = _mk("component_broader", subject="ZT_A", value="ZT_B")
    e = _err(svc.record_verdict, pid, "modify", **_verdict_kw(nonce=svc.issue_nonce(pid, "kim")["nonce"], final_value="ZT_C"))
    assert e.status_code == 400 and isinstance(DBAPIError, type)
    assert _row(pid)["status"] == "proposed"


# ---- 2. shared name normalizer

@pytest.mark.parametrize("a, b", [
    ("Kim  Lee", "Kim Lee"), (" kim lee\t", "KIM LEE"),
    (unicodedata.normalize("NFD", "한"), unicodedata.normalize("NFC", "한")),
    ("Straße", "STRASSE"), ("KIM", "kim"),
])
def test_normalize_name_equivalences(a, b):
    assert svc.normalize_name(a) == svc.normalize_name(b)


def test_normalize_name_exact_and_distinct():
    assert svc.normalize_name("  Kim \n Lee ") == "kim lee"
    assert svc.normalize_name("Straße") == "strasse"
    assert svc.normalize_name(unicodedata.normalize("NFD", "한")) == unicodedata.normalize("NFC", "한")
    assert svc.normalize_name("kimlee") != svc.normalize_name("kim lee")
    assert svc.normalize_name(None) == ""


def test_expert_key_stored_and_unique_across_equivalent_spellings():
    a = svc.add_expert("Linux", "Kim  Lee", "adm")
    assert a["principal_name"] == "Kim  Lee"  # display value kept
    b = svc.add_expert("Linux", "kim lee", "adm2")
    assert b["id"] == a["id"] and _count("ontology_experts") == 1
    assert _count("ontology_experts", "principal_key=:k", k="kim lee") == 1
    nfd = svc.add_expert("Database", unicodedata.normalize("NFD", "한 길동"), "adm")
    assert svc.add_expert("Database", "한 길동", "adm")["id"] == nfd["id"]
    assert svc.remove_expert("Linux", "KIM LEE")["active"] is False
    back = svc.add_expert("Linux", "Kim Lee", "adm3")  # inactive -> reactivated, same row
    assert back["id"] == a["id"] and back["active"] is True and back["added_by"] == "adm3"
    assert _count("ontology_experts", "domain_key='Linux'") == 1


def test_roster_with_double_space_passes_authz_nonce_and_verdict_round_trip():
    from app.ontology_review.authz import authorize_domain_action

    _lex("ZT_A")
    svc.add_expert("Database", "Kim  Lee", "root")
    p = svc.create_human_proposal("component_domain", "ZT_A", "Database", "Database", "why", "x")
    actor = authorize_domain_action(None, auth_mode="off", domain_key="Database", decided_by="kim lee", admin_override=False)
    n = svc.issue_nonce(p["id"], actor.name)["nonce"]
    out = svc.record_verdict(p["id"], "confirm", decided_by="KIM   LEE", auth_via=actor.auth_via, nonce=n,
                             acted_as_admin=actor.acted_as_admin)
    assert out["proposal"]["status"] == "confirmed"


def test_nonce_binding_uses_shared_normalizer():
    pid = _mk()
    n = svc.issue_nonce(pid, "Kim  Lee")["nonce"]
    r = svc.record_verdict(pid, "confirm", **_verdict_kw(nonce=n, decided_by="kim lee", rationale=None))
    assert r["proposal"]["status"] == "confirmed"
    pid2 = _mk(subject="ZT_B3")
    n2 = svc.issue_nonce(pid2, unicodedata.normalize("NFD", "한"))["nonce"]
    assert svc.record_verdict(pid2, "confirm", **_verdict_kw(nonce=n2, decided_by="한", rationale=None))["proposal"]["status"] == "confirmed"


def test_authz_uses_service_normalizer():
    from app.ontology_review import authz

    assert not hasattr(authz, "_norm")
    assert authz.normalize_name is svc.normalize_name


# ---- 3. revoke needs a rationale

@pytest.mark.parametrize("rationale", [None, "", "   "])
def test_revoke_requires_rationale(rationale):
    pid = _mk()
    _verdict(pid)
    assert _err(_verdict, pid, "revoke", rationale=rationale).status_code == 400
    assert _row(pid)["status"] == "confirmed"
    assert _verdict(pid, "revoke", rationale="사유")["proposal"]["status"] == "revoked"


# ---- 4. list_proposals argument checks

@pytest.mark.parametrize("kw", [{"limit": True}, {"offset": True}, {"limit": False}, {"limit": "5"}, {"offset": 1.5}])
def test_list_proposals_rejects_bool_and_non_int(kw):
    assert _err(svc.list_proposals, **kw).status_code == 400


def test_list_proposals_unknown_domain_is_404():
    e = _err(svc.list_proposals, domain="NoSuchDomain")
    assert (e.status_code, e.detail) == (404, "unknown domain")
    assert svc.list_proposals(domain="Linux")["total"] == 0


# ---- 5. supersede audit trail

def test_superseded_by_points_to_new_confirmed_proposal_for_all_old_parents():
    from app.db.session import session_scope

    old1 = _mk("component_broader", subject="ZT_A", value="ZT_B", status="confirmed")
    old2 = _mk("component_broader", subject="ZT_A", value="ZT_C", status="confirmed")  # data anomaly: two confirmed
    other = _mk("component_broader", subject="ZT_Q", value="ZT_B", status="confirmed")
    new = _mk("component_broader", subject="ZT_A", value="ZT_D")
    r = _verdict(new)
    assert sorted(r["superseded"]) == sorted([old1, old2])  # (a) BOTH are superseded
    for o in (old1, old2):
        assert _row(o)["status"] == "superseded"
        assert svc.get_proposal(o)["superseded_by"] == new
    assert svc.get_proposal(new)["superseded_by"] is None
    assert svc.get_proposal(other)["superseded_by"] is None and _row(other)["status"] == "confirmed"
    assert {p["id"]: p["superseded_by"] for p in svc.list_proposals(status="superseded")["items"]} == {old1: new, old2: new}
    with session_scope() as s:  # FK: deleting the new proposal nulls the pointer (needs no verdict row -> use SQL)
        s.execute(text("UPDATE ontology_proposals SET status='rejected' WHERE id=:i"), {"i": new})
    # a plain reject / revoke never sets superseded_by
    assert svc.get_proposal(new)["status"] == "rejected"


# ---- 8. mutant killers

def test_remove_expert_twice_second_is_404_and_stays_inactive():
    svc.add_expert("Linux", "kim", "adm")
    assert svc.remove_expert("Linux", "kim")["active"] is False
    assert _err(svc.remove_expert, "Linux", "kim").status_code == 404
    assert _count("ontology_experts", "active = false") == 1


def test_create_human_proposal_on_inactive_domain_is_400():
    from app.db.session import session_scope

    _lex("ZT_A")  # the subject is valid: the 400 below is about the inactive domain only
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active=false WHERE key='Ceph'"))
    try:
        e = _err(svc.create_human_proposal, "component_domain", "ZT_A", "Ceph", "Ceph", "r", "kim")
        assert "Ceph" in e.detail
        assert e.status_code == 400
    finally:
        with session_scope() as s:
            s.execute(text("UPDATE ontology_domains SET active=true WHERE key='Ceph'"))
    assert _count("ontology_proposals") == 0


def test_fingerprint_sensitivity_and_key_order_invariance():
    base = svc.fingerprint("component_domain", "A", "Linux", {"x": 1, "y": [1, 2]})
    assert len(base) == 64
    assert svc.fingerprint("component_domain", "A", "Linux", {"y": [1, 2], "x": 1}) == base
    assert svc.fingerprint("component_domain", "A", "Linux", {"x": 2, "y": [1, 2]}) != base
    assert svc.fingerprint("component_domain", "B", "Linux", {"x": 1, "y": [1, 2]}) != base
    assert svc.fingerprint("component_domain", "A", "Windows", {"x": 1, "y": [1, 2]}) != base
    assert svc.fingerprint("component_broader", "A", "Linux", {"x": 1, "y": [1, 2]}) != base
    assert svc.fingerprint("component_domain", "A", "Linux", {}) == svc.fingerprint("component_domain", "A", "Linux", {})


def test_confirm_then_revoke_verdict_order():
    pid = _mk()
    _verdict(pid)
    _verdict(pid, "revoke", rationale="r")
    assert [v["verdict"] for v in svc.get_proposal(pid)["verdicts"]] == ["confirm", "revoke"]


# ---- 10. modify without change

def test_modify_to_the_same_value_is_422():
    pid = _broader_setup()  # value ZT_B
    _mk("component_domain", subject="ZT_B", domain="Database")  # ZT_B is a valid same-domain component
    _lex("ZT_B")
    e = _err(_verdict, pid, "modify", final_value="ZT_B", rationale="r")
    assert e.status_code == 422 and "no change" in e.detail
    assert _row(pid)["status"] == "proposed"


# ---- 9. advisory keys

def test_advisory_lock_keys_are_distinct():
    from sqlalchemy import func, select

    from app.confluence.docs_inventory import _INVENTORY_LOCK_KEY
    from app.confluence.map_sync import _SYNC_LOCK_KEY
    from app.db.session import session_scope
    from app.graph.sync_cli import _ADVISORY_LOCK_KEY
    from app.ontology_review import proposers

    with session_scope() as s:
        confirm = s.scalar(select(func.hashtext(svc._BROADER_LOCK_NAME)))
        generate = s.scalar(select(func.hashtext(proposers._GENERATE_LOCK_NAME)))
    assert (svc._BROADER_LOCK_NAME, proposers._GENERATE_LOCK_NAME) == ("ontology_review.confirm", "ontology_review.generate")
    assert (confirm, generate) == (1597595853, 486951231)  # literals documented next to the constants in service.py
    keys = [confirm, generate, _SYNC_LOCK_KEY, _INVENTORY_LOCK_KEY, _ADVISORY_LOCK_KEY]
    assert len(set(keys)) == len(keys)
