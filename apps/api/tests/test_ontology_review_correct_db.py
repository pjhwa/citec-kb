"""POST /v1/ontology/proposals/{id}/correct (spec 14.2): reject/revoke a wrong proposal and file the right one, atomically.

Service + HTTP (auth off and auth on with real principals). Skips without CONFLUENCE_SYNC_TEST_DATABASE_URL; the
module still imports without a DB.
"""

from __future__ import annotations

import json
import os
import threading
import unicodedata
from datetime import datetime, timedelta, timezone

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session import session_scope  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.service import OntologyError  # noqa: E402
from app.settings import get_settings  # noqa: E402

P = "/v1/ontology"
TOKENS = {
    "tok-viewer": {"sub": "v", "name": "viewer1", "roles": ["viewer"]},
    "tok-author": {"sub": "a", "name": "author1", "roles": ["author"]},
    "tok-kim": {"sub": "k", "name": "kim", "roles": ["senior"]},
    "tok-lee": {"sub": "l", "name": "lee", "roles": ["senior"]},
    "tok-mal": {"sub": "m", "name": "mallory", "roles": ["senior"]},
    "tok-admin": {"sub": "r", "name": "root", "roles": ["admin"]},
}
LEX = ("ZR_A", "ZR_B", "ZR_C", "ZR_D", "ZR_E")


def H(tok):
    return {"X-API-Key": tok}


def _wipe():
    with session_scope() as s:
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
        s.execute(text("DELETE FROM lexicon_terms WHERE canonical LIKE 'ZR\\_%'"))
        s.execute(text("UPDATE ontology_domains SET active = true"))


@pytest.fixture(autouse=True)
def clean():
    _wipe()
    yield
    _wipe()


@pytest.fixture()
def mk(monkeypatch):
    from app.db import session as db_session
    from app.main import app

    def make(auth="off", override=False):
        monkeypatch.setenv("AUTH_MODE", auth)
        monkeypatch.setenv("AUTH_TOKENS_JSON", json.dumps(TOKENS))
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true")
        monkeypatch.setenv("ONTOLOGY_ADMIN_OVERRIDE", "true" if override else "false")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        return TestClient(app)

    yield make
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture()
def world():
    """ZR_* components in the lexicon; Kim = Database expert, Lee = Linux expert."""
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    svc.add_expert("Database", "Kim", "root")
    svc.add_expert("Linux", "Lee", "root")
    svc.add_expert("Network", "Park", "root")


# ------------------------------------------------------------------ helpers

def human(kind, subject, value, domain, by="tester"):
    return svc.create_human_proposal(kind, subject, value, domain, "seed", by)["id"]


def _nonce(pid, who="Kim"):
    return svc.issue_nonce(pid, who)["nonce"]


def confirm(pid, who="Kim", **kw):
    return svc.record_verdict(pid, "confirm", decided_by=who, auth_via="anonymous", nonce=_nonce(pid, who), **kw)


def modify(pid, final, who="Kim"):
    return svc.record_verdict(pid, "modify", final_value=final, rationale="m", decided_by=who, auth_via="anonymous",
                              nonce=_nonce(pid, who))


def reject(pid, who="Kim"):
    return svc.record_verdict(pid, "reject", rationale="no", decided_by=who, auth_via="anonymous", nonce=_nonce(pid, who))


def correct(pid, new_value="Linux", new_domain="Linux", *, who="Kim", rationale="틀렸음", nonce=None, **kw):
    args = dict(new_value=new_value, new_domain_key=new_domain, rationale=rationale, decided_by=who,
                auth_via="anonymous", nonce=nonce or _nonce(pid, who), acted_as_admin=False)
    args.update(kw)
    return svc.correct_proposal(pid, **args)


def err(fn, *a, **kw) -> OntologyError:
    with pytest.raises(OntologyError) as ei:
        fn(*a, **kw)
    return ei.value


def status(pid):
    return svc.get_proposal(pid)["status"]


def count(table, where="true", **params):
    with session_scope() as s:
        return s.execute(text(f"SELECT count(*) FROM {table} WHERE {where}"), params).scalar_one()  # fixed test strings


# ------------------------------------------------------------------ service: happy paths

def test_correct_pending_domain_proposal(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    nn = _nonce(old)
    out = svc.correct_proposal(old, new_value="Linux", new_domain_key="Linux", rationale="리눅스 소속이 맞음",
                               decided_by="Kim", auth_via="anonymous", nonce=nn)
    assert set(out) == {"old", "replacement", "verdict"}
    o, r, v = out["old"], out["replacement"], out["verdict"]
    assert (o["id"], o["status"]) == (old, "rejected")
    assert (v["proposal_id"], v["verdict"], v["rationale"], v["decided_by"], v["auth_via"], v["acted_as_admin"],
            v["nonce_id"], v["final_value"]) == (old, "reject", "리눅스 소속이 맞음", "Kim", "anonymous", False, nn, None)
    assert (r["kind"], r["subject"], r["value"], r["domain_key"], r["status"], r["proposer_kind"]) == (
        "component_domain", "ZR_A", "Linux", "Linux", "proposed", "human")
    assert r["proposer_detail"] == {"by": "Kim", "corrects": old}
    assert r["evidence"] == {"corrects": old, "correction_reason": "리눅스 소속이 맞음"}
    assert len(r["fingerprint"]) == 64 and r["confidence"] is None and r["current_value"] is None
    assert r["id"] != old
    # persisted
    assert status(old) == "rejected" and status(r["id"]) == "proposed"
    assert [x["verdict"] for x in svc.get_proposal(old)["verdicts"]] == ["reject"]
    assert svc.get_proposal(r["id"])["verdicts"] == []
    assert count("ontology_nonces", "used_at IS NOT NULL") == 1
    assert svc.confirmed_state() == []  # nothing is auto-confirmed


def test_correct_confirmed_domain_proposal_revokes_and_projection_drops_it(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    confirm(old)
    assert [c["proposal_id"] for c in svc.confirmed_state()] == [old]
    out = correct(old, "Linux", "Linux", rationale="오분류")
    assert out["old"]["status"] == "revoked" and out["verdict"]["verdict"] == "revoke"
    assert out["replacement"]["status"] == "proposed"
    assert svc.confirmed_state() == []  # revoked: gone from the confirmed state until the new one is confirmed
    confirm(out["replacement"]["id"], "Lee")
    assert svc.confirmed_state() == [{"kind": "component_domain", "subject": "ZR_A", "value": "Linux",
                                      "domain_key": "Linux", "proposal_id": out["replacement"]["id"]}]


def test_correct_broader_same_domain_and_cross_domain_routing(world):
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    out = correct(old, "ZR_C", "Database")
    assert out["replacement"]["domain_key"] == "Database" and out["replacement"]["value"] == "ZR_C"
    # move to another domain: the replacement lands in Linux's queue
    old2 = human("component_broader", "ZR_D", "ZR_B", "Database")
    out2 = correct(old2, "ZR_C", "Linux")
    assert out2["replacement"]["domain_key"] == "Linux" and out2["old"]["domain_key"] == "Database"
    m = {d["key"]: d["counts"]["proposed"] for d in svc.metrics()["domains"]}
    assert m["Linux"] == 1
    assert [i["id"] for i in svc.list_proposals(domain="Linux", status="proposed")["items"]] == [out2["replacement"]["id"]]


def test_correct_confirmed_broader_with_modified_value_compares_against_effective_value(world):
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    human("component_domain", "ZR_C", "Database", "Database")  # makes ZR_C a Database component for `modify`
    modify(old, "ZR_C")
    assert svc.get_proposal(old)["current_value"] == "ZR_C"
    e = err(correct, old, "ZR_C", "Database")  # equals the effective (modified) value
    assert e.status_code == 422
    # the ORIGINAL proposed value is a legitimate replacement (it is not the current one): the revoked old row
    # still carries it in `value`, but it no longer counts as open, so no duplicate
    out = correct(old, "ZR_B", "Database")
    assert out["old"]["status"] == "revoked" and out["replacement"]["value"] == "ZR_B"


def test_replacement_equal_to_a_previously_rejected_fingerprint_is_allowed(world):
    # a human explicitly asked for it: unlike the generators, correct does not honour "rejected before" memory
    prev = human("component_domain", "ZR_A", "Linux", "Linux")
    reject(prev, "Lee")
    old = human("component_domain", "ZR_A", "Database", "Database")
    out = correct(old, "Linux", "Linux")
    assert out["replacement"]["value"] == "Linux" and out["replacement"]["status"] == "proposed"
    assert out["replacement"]["fingerprint"] != svc.get_proposal(prev)["fingerprint"]


def test_second_correction_chain(world):
    a = human("component_domain", "ZR_A", "Database", "Database")
    r1 = correct(a, "Linux", "Linux")["replacement"]
    r2 = correct(r1["id"], "Network", "Network", who="Lee")["replacement"]
    assert r2["evidence"]["corrects"] == r1["id"] and r2["domain_key"] == "Network"
    assert [status(x) for x in (a, r1["id"], r2["id"])] == ["rejected", "rejected", "proposed"]


# ------------------------------------------------------------------ service: errors, each rolled back whole

def _assert_nothing_happened(pid, st="proposed", props=1, verdicts=0):
    assert status(pid) == st
    assert count("ontology_proposals") == props
    assert count("ontology_verdicts") == verdicts
    assert count("ontology_nonces", "used_at IS NOT NULL") == 0  # even the nonce is not burned by a failed correction


@pytest.mark.parametrize("bad,code", [
    (dict(new_value="Network", new_domain="Linux"), 400),            # component_domain: value must equal domain
    (dict(new_value="Nope", new_domain="Nope"), 400),                # unknown domain
    (dict(rationale="  "), 400),
    (dict(rationale=None), 400),
    (dict(rationale="x" * 4001), 400),
    (dict(rationale="a\x00b"), 400),
    (dict(new_value=""), 400),
    (dict(new_value="Linux\x00", new_domain="Linux\x00"), 400),
    (dict(new_value="L" * 300, new_domain="L" * 300), 400),
    (dict(new_value="Database", new_domain="Database"), 422),        # equals the old value
])
def test_correct_domain_validation_errors_roll_back_everything(world, bad, code):
    old = human("component_domain", "ZR_A", "Database", "Database")
    kw = dict(bad)
    nv = kw.pop("new_value", "Linux")
    nd = kw.pop("new_domain", "Linux")
    e = err(correct, old, nv, nd, **kw)
    assert e.status_code == code, e.detail
    _assert_nothing_happened(old)


@pytest.mark.parametrize("new_value,new_domain,code", [
    ("ZR_NOT_THERE", "Database", 400),   # not in lexicon_terms
    ("ZR_A", "Database", 400),           # its own broader
    ("zr_b", "Database", 400),           # exact match only
    ("ZR_C", "Nope", 400),               # unknown domain
    ("ZR_B", "Database", 422),           # same as old
])
def test_correct_broader_validation_errors(world, new_value, new_domain, code):
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    e = err(correct, old, new_value, new_domain)
    assert e.status_code == code, e.detail
    _assert_nothing_happened(old)


def test_correct_to_inactive_domain_is_400(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active=false WHERE key='Ceph'"))
    assert err(correct, old, "Ceph", "Ceph").status_code == 400
    _assert_nothing_happened(old)


@pytest.mark.parametrize("closer", ["reject", "revoke", "supersede"])
def test_correct_of_a_closed_proposal_is_409(world, closer):
    if closer == "supersede":
        old = human("component_broader", "ZR_A", "ZR_B", "Database")
        confirm(old)
        newer = human("component_broader", "ZR_A", "ZR_C", "Database")
        confirm(newer)
        assert status(old) == "superseded"
        nn = _nonce(newer)  # a live nonce for the live proposal is useless for the superseded one
        e = err(correct, old, "ZR_D", "Database", nonce=nn)
        assert e.status_code == 409
        assert status(old) == "superseded" and status(newer) == "confirmed"
        assert count("ontology_nonces", "used_at IS NULL AND id=:n", n=nn) == 1  # the live nonce was not burned
        return
    old = human("component_domain", "ZR_A", "Database", "Database")
    nn = _nonce(old)  # issued while open, then the proposal is closed by somebody else
    if closer == "reject":
        reject(old)
    else:
        confirm(old)
        svc.record_verdict(old, "revoke", rationale="x", decided_by="Kim", auth_via="anonymous", nonce=_nonce(old))
    before = (count("ontology_proposals"), count("ontology_verdicts"))
    e = err(correct, old, "Linux", "Linux", nonce=nn)
    assert e.status_code == 409
    assert (count("ontology_proposals"), count("ontology_verdicts")) == before
    # and no nonce can even be issued for a closed proposal
    assert err(svc.issue_nonce, old, "Kim").status_code == 409


def test_correct_unknown_proposal_is_404(world):
    assert err(svc.correct_proposal, "no-such", new_value="Linux", new_domain_key="Linux", rationale="r",
               decided_by="Kim", auth_via="anonymous", nonce="x").status_code == 404
    assert err(svc.correct_proposal, "  ", new_value="Linux", new_domain_key="Linux", rationale="r",
               decided_by="Kim", auth_via="anonymous", nonce="x").status_code == 400


def test_duplicate_replacement_is_409_and_old_stays_untouched_and_nonce_stays_usable(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    dup = human("component_domain", "ZR_A", "Linux", "Linux")  # an open proposal that IS the replacement
    nn = _nonce(old)
    e = err(correct, old, "Linux", "Linux", nonce=nn)
    assert e.status_code == 409
    assert status(old) == "proposed" and status(dup) == "proposed"
    assert count("ontology_proposals") == 2 and count("ontology_verdicts") == 0
    assert count("ontology_nonces", "used_at IS NOT NULL") == 0
    # a confirmed duplicate counts as well
    confirm(dup, "Lee")
    assert err(correct, old, "Linux", "Linux", nonce=nn).status_code == 409
    assert status(old) == "proposed"
    # once the duplicate is gone the very same nonce works
    svc.record_verdict(dup, "revoke", rationale="r", decided_by="Lee", auth_via="anonymous", nonce=_nonce(dup, "Lee"))
    assert correct(old, "Linux", "Linux", nonce=nn)["old"]["status"] == "rejected"


def test_lost_race_on_the_unique_index_is_409_and_rolls_back(world, monkeypatch):
    """The pre-check says "no duplicate" (a concurrent insert committed after it): the unique index raises."""
    old = human("component_domain", "ZR_A", "Database", "Database")
    human("component_domain", "ZR_A", "Linux", "Linux")
    monkeypatch.setattr(svc, "_open_duplicate_exists", lambda *a, **k: False)
    e = err(correct, old, "Linux", "Linux")
    assert e.status_code == 409
    assert status(old) == "proposed" and count("ontology_verdicts") == 0
    assert count("ontology_nonces", "used_at IS NOT NULL") == 0


def test_failure_after_the_old_proposal_was_closed_rolls_everything_back(world, monkeypatch):
    for kind_status in ("proposed", "confirmed"):
        _wipe_props()
        old = human("component_domain", "ZR_A", "Database", "Database")
        if kind_status == "confirmed":
            confirm(old)
        before_v = count("ontology_verdicts")

        def boom(*a, **k):
            raise RuntimeError("injected failure after the old proposal was closed")

        monkeypatch.setattr(svc, "fingerprint", boom)
        nn = _nonce(old)
        with pytest.raises(RuntimeError):
            correct(old, "Linux", "Linux", nonce=nn)
        monkeypatch.undo()
        assert status(old) == kind_status
        assert count("ontology_verdicts") == before_v
        assert count("ontology_proposals") == 1
        assert count("ontology_nonces", "used_at IS NOT NULL AND id=:n", n=nn) == 0
        # the same nonce still works afterwards (nothing was consumed)
        assert correct(old, "Linux", "Linux", nonce=nn)["replacement"]["status"] == "proposed"


def _wipe_props():
    with session_scope() as s:
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))


def test_nonce_rules(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    other = human("component_domain", "ZR_B", "Database", "Database")
    cases = {
        "missing": None,
        "garbage": "no-such-nonce",
        "other proposal": _nonce(other),
        "other actor": _nonce(old, "Lee"),
    }
    for label, nn in cases.items():
        e = err(svc.correct_proposal, old, new_value="Linux", new_domain_key="Linux", rationale="r", decided_by="Kim",
                auth_via="anonymous", nonce=nn)
        assert e.status_code == 403, label
    expired = _nonce(old)
    with session_scope() as s:
        s.execute(text("UPDATE ontology_nonces SET expires_at=:t WHERE id=:i"),
                  {"t": datetime.now(timezone.utc) - timedelta(seconds=1), "i": expired})
    assert err(correct, old, "Linux", "Linux", nonce=expired).status_code == 403
    assert status(old) == "proposed" and count("ontology_proposals") == 2 and count("ontology_verdicts") == 0
    good = _nonce(old, "kim")  # actor binding uses the one name normalizer
    assert correct(old, "Linux", "Linux", nonce=good, who="KIM")["old"]["status"] == "rejected"
    # single use: replay on a fresh pending proposal fails and changes nothing
    again = human("component_domain", "ZR_B", "Linux", "Linux")
    assert err(correct, again, "Database", "Database", who="Lee", nonce=good).status_code == 403
    assert status(again) == "proposed"


def test_a_nonce_is_burned_exactly_once_on_success(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    nn = _nonce(old)
    correct(old, "Linux", "Linux", nonce=nn)
    assert count("ontology_nonces", "used_at IS NOT NULL AND id=:n", n=nn) == 1
    assert err(correct, old, "Network", "Network", nonce=nn).status_code in (403, 409)


def test_concurrent_double_submit_exactly_one_wins(world):
    for _round in range(8):  # the interleaving is timing dependent: repeat so a missing row lock shows up
        _wipe_props()
        old = human("component_domain", "ZR_A", "Database", "Database")
        n1, n2 = _nonce(old), _nonce(old)
        out: list = []
        barrier = threading.Barrier(2)

        def go(nn, nv):
            barrier.wait()
            try:
                out.append(("ok", correct(old, nv, nv, nonce=nn)))
            except OntologyError as e:
                out.append(("err", e.status_code))

        ts = [threading.Thread(target=go, args=(n1, "Linux")), threading.Thread(target=go, args=(n2, "Network"))]
        [t.start() for t in ts]
        [t.join() for t in ts]
        assert sorted(k for k, _ in out) == ["err", "ok"], out
        assert [v for k, v in out if k == "err"] == [409]
        assert status(old) == "rejected"
        assert count("ontology_proposals", "proposer_kind='human' AND evidence ? 'corrects'") == 1
        assert count("ontology_verdicts", "verdict='reject'") == 1


def test_two_different_olds_to_the_same_replacement_one_wins_one_409(world):
    a = human("component_broader", "ZR_A", "ZR_B", "Database")
    # the same (kind, subject) cannot have two olds, so use two olds that both become (broader, ZR_A, ZR_C)
    b = human("component_broader", "ZR_A", "ZR_D", "Database")
    n1, n2 = _nonce(a), _nonce(b)
    out: list = []
    barrier = threading.Barrier(2)

    def go(pid, nn):
        barrier.wait()
        try:
            out.append(("ok", correct(pid, "ZR_C", "Database", nonce=nn)))
        except OntologyError as e:
            out.append(("err", e.status_code))

    ts = [threading.Thread(target=go, args=(a, n1)), threading.Thread(target=go, args=(b, n2))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(k for k, _ in out) == ["err", "ok"] and [v for k, v in out if k == "err"] == [409]
    loser = a if status(a) == "proposed" else b
    assert status(loser) == "proposed"  # the loser's old proposal is untouched
    assert count("ontology_proposals", "evidence ? 'corrects'") == 1


# ------------------------------------------------------------------ HTTP, auth off

def _hn(c, pid, who="Kim", headers=None):
    params = {"decided_by": who} if who is not None else {}
    r = c.get(f"{P}/proposals/{pid}/nonce", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["nonce"]


def post_correct(c, pid, who="Kim", headers=None, nn=None, **kw):
    body = {"nonce": nn or _hn(c, pid, who, headers), "rationale": "바로잡기", "new_value": "Linux",
            "new_domain_key": "Linux"}
    if who is not None:
        body["decided_by"] = who
    body.update(kw)
    return c.post(f"{P}/proposals/{pid}/correct", json=body, headers=headers)


def test_http_happy_path_auth_off(mk, world):
    c = mk()
    old = human("component_domain", "ZR_A", "Database", "Database")
    r = post_correct(c, old)
    assert r.status_code == 200, r.text
    j = r.json()
    assert set(j) == {"old", "replacement", "verdict"}
    assert j["old"]["status"] == "rejected" and j["replacement"]["domain_key"] == "Linux"
    assert j["verdict"]["decided_by"] == "Kim" and j["verdict"]["auth_via"] == "anonymous"
    assert j["replacement"]["proposer_detail"] == {"by": "Kim", "corrects": old}
    # the replacement is in Linux's queue and visible with the new filters
    items = c.get(f"{P}/proposals", params={"domain": "Linux", "status": "proposed", "proposer_kind": "human"}).json()
    assert [i["id"] for i in items["items"]] == [j["replacement"]["id"]]
    assert c.get(f"{P}/proposals/{old}").json()["verdicts"][0]["rationale"] == "바로잡기"


def test_http_cross_domain_replacement_cannot_be_confirmed_by_the_old_domains_expert(mk, world):
    c = mk()
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    rep = post_correct(c, old, new_value="ZR_C", new_domain_key="Linux").json()["replacement"]
    assert rep["domain_key"] == "Linux"
    r = c.get(f"{P}/proposals/{rep['id']}/nonce", params={"decided_by": "Kim"})  # Kim is a Database expert only
    assert r.status_code == 403 and "담당자 아님" in r.json()["detail"]
    # a nonce for Kim cannot be forged for Lee either
    lee = _hn(c, rep["id"], "Lee")
    r = c.post(f"{P}/proposals/{rep['id']}/verdict", json={"verdict": "confirm", "nonce": lee, "decided_by": "Kim"})
    assert r.status_code == 403
    r = c.post(f"{P}/proposals/{rep['id']}/verdict", json={"verdict": "confirm", "nonce": lee, "decided_by": "Lee"})
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "confirmed"


def test_http_errors_auth_off(mk, world):
    c = mk()
    old = human("component_domain", "ZR_A", "Database", "Database")
    # 400: no decided_by; 403: not rostered / roster of the OLD domain (Lee is Linux only)
    n = _hn(c, old)
    assert c.post(f"{P}/proposals/{old}/correct", json={"nonce": n, "rationale": "r", "new_value": "Linux",
                                                         "new_domain_key": "Linux"}).status_code == 400
    assert post_correct(c, old, who="Mallory", nn=n).status_code == 403
    assert post_correct(c, old, who="Lee", nn=n).status_code == 403  # Lee is not an expert of the OLD domain
    # 404 unknown proposal
    assert post_correct(c, "nope", nn="x").status_code == 404
    # 422 pydantic (missing / empty fields)
    for body in ({}, {"nonce": n}, {"nonce": n, "rationale": "r"}, {"nonce": n, "rationale": "", "new_value": "Linux",
                                                                  "new_domain_key": "Linux"},
                 {"nonce": n, "rationale": "r", "new_value": "x" * 257, "new_domain_key": "Linux"}):
        assert c.post(f"{P}/proposals/{old}/correct", json=body | {"decided_by": "Kim"}).status_code == 422, body
    # 400 service validation
    assert post_correct(c, old, nn=n, rationale="   ").status_code == 400
    assert post_correct(c, old, nn=n, new_value="Linux", new_domain_key="Network").status_code == 400
    assert post_correct(c, old, nn=n, new_value="Database", new_domain_key="Database").status_code == 422
    assert status(old) == "proposed" and count("ontology_nonces", "used_at IS NOT NULL") == 0
    # 403 bad nonce
    assert post_correct(c, old, nn="bad").status_code == 403
    # 409 duplicate
    human("component_domain", "ZR_A", "Linux", "Linux")
    assert post_correct(c, old).status_code == 409
    assert status(old) == "proposed"
    # 409 closed
    reject(old)
    nn_closed = n  # issued while open
    assert post_correct(c, old, nn=nn_closed).status_code == 409
    assert c.get(f"{P}/proposals/{old}/nonce", params={"decided_by": "Kim"}).status_code == 409


@pytest.mark.parametrize("hostile", [
    "'; DROP TABLE ontology_proposals; --", "%", "_", "\\", "<img src=x onerror=window.__xss=1>", "a\x00b", "x" * 5000,
    unicodedata.normalize("NFD", "한글"), "‮\u0000",
])
def test_http_hostile_strings_never_500(mk, world, hostile):
    c = mk()
    old = human("component_domain", "ZR_A", "Database", "Database")
    n = _hn(c, old)
    for field in ("new_value", "new_domain_key", "nonce"):
        body = {"nonce": n, "rationale": "r", "new_value": "Linux", "new_domain_key": "Linux", "decided_by": "Kim"}
        body[field] = hostile
        r = c.post(f"{P}/proposals/{old}/correct", json=body)
        assert r.status_code in (400, 403, 422), (field, r.status_code, r.text[:200])
    assert status(old) == "proposed" and count("ontology_proposals") == 1
    # the hostile text as a rationale: stored verbatim and returned as data when valid, a typed 4xx otherwise
    valid = "\x00" not in hostile and len(hostile.strip()) <= 4000
    r = post_correct(c, old, rationale=hostile, nn=n)
    if valid:
        assert r.status_code == 200, r.text
        assert c.get(f"{P}/proposals/{old}").json()["verdicts"][0]["rationale"] == hostile.strip()
        assert count("ontology_proposals") == 2  # table intact
    else:
        assert r.status_code in (400, 422), r.text
        assert status(old) == "proposed"


def test_http_replacement_card_data_for_the_ui(mk, world):
    c = mk()
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    rep = post_correct(c, old, new_value="ZR_C", new_domain_key="Database", rationale="상위가 다름").json()["replacement"]
    d = c.get(f"{P}/proposals/{rep['id']}").json()
    assert d["evidence"] == {"corrects": old, "correction_reason": "상위가 다름"}
    assert d["proposer_kind"] == "human" and d["proposer_detail"]["corrects"] == old
    assert c.get(f"{P}/proposals", params={"q": "zr_a", "proposer_kind": "human", "status": "proposed"}).json()["total"] == 1


# ------------------------------------------------------------------ HTTP, auth on (real principals)

def test_auth_on_roles_and_roster(mk, world):
    c = mk("apikey")
    old = human("component_domain", "ZR_A", "Database", "Database")
    body = {"nonce": "n", "rationale": "r", "new_value": "Linux", "new_domain_key": "Linux"}
    url = f"{P}/proposals/{old}/correct"
    assert c.post(url, json=body).status_code == 401
    for tok in ("tok-viewer", "tok-author"):
        assert c.post(url, json=body, headers=H(tok)).status_code == 403, tok
    for tok in ("tok-lee", "tok-mal"):  # senior, but not on the OLD domain's roster
        r = c.post(url, json=body, headers=H(tok))
        assert r.status_code == 403 and "담당자 아님" in r.json()["detail"], tok
    r = c.post(url, json=body, headers=H("tok-admin"))  # admin without override
    assert r.status_code == 403
    assert status(old) == "proposed" and count("ontology_proposals") == 1


def test_auth_on_actor_is_the_principal_and_nonce_binding_holds(mk, world):
    c = mk("apikey")
    old = human("component_domain", "ZR_A", "Database", "Database")
    svc.add_expert("Database", "lee", "root")  # Lee is now a Database expert too
    nn = c.get(f"{P}/proposals/{old}/nonce", params={"decided_by": "impostor"}, headers=H("tok-kim")).json()["nonce"]
    body = {"nonce": nn, "rationale": "r", "new_value": "Linux", "new_domain_key": "Linux", "decided_by": "impostor"}
    r = c.post(f"{P}/proposals/{old}/correct", json=body, headers=H("tok-lee"))  # kim's nonce used by lee
    assert r.status_code == 403 and "nonce" in r.json()["detail"]
    assert status(old) == "proposed"
    r = c.post(f"{P}/proposals/{old}/correct", json=body, headers=H("tok-kim"))
    assert r.status_code == 200, r.text
    v = r.json()["verdict"]
    assert (v["decided_by"], v["auth_via"], v["acted_as_admin"]) == ("kim", "apikey", False)
    assert r.json()["replacement"]["proposer_detail"] == {"by": "kim", "corrects": old}
    # replay of the burned nonce
    assert c.post(f"{P}/proposals/{old}/correct", json=body, headers=H("tok-kim")).status_code in (403, 409)


def test_auth_on_cross_domain_replacement_goes_to_the_other_domains_expert(mk, world):
    c = mk("apikey")
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    nn = c.get(f"{P}/proposals/{old}/nonce", headers=H("tok-kim")).json()["nonce"]
    r = c.post(f"{P}/proposals/{old}/correct", headers=H("tok-kim"),
               json={"nonce": nn, "rationale": "다른 분야", "new_value": "ZR_C", "new_domain_key": "Linux"})
    assert r.status_code == 200
    rep = r.json()["replacement"]["id"]
    assert c.get(f"{P}/proposals/{rep}/nonce", headers=H("tok-kim")).status_code == 403  # kim: Database only
    ln = c.get(f"{P}/proposals/{rep}/nonce", headers=H("tok-lee"))
    assert ln.status_code == 200
    r = c.post(f"{P}/proposals/{rep}/verdict", headers=H("tok-lee"), json={"verdict": "confirm", "nonce": ln.json()["nonce"]})
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "confirmed"
    # kim cannot confirm it with a nonce he cannot get, nor with lee's
    assert c.post(f"{P}/proposals/{rep}/verdict", headers=H("tok-kim"),
                  json={"verdict": "confirm", "nonce": ln.json()["nonce"]}).status_code in (403, 409)


@pytest.mark.parametrize("override,expect", [(False, 403), (True, 200)])
def test_auth_on_admin_override_matrix(mk, world, override, expect):
    c = mk("apikey", override=override)
    old = human("component_domain", "ZR_A", "Database", "Database")
    nn = c.get(f"{P}/proposals/{old}/nonce", headers=H("tok-admin"))
    if not override:
        assert nn.status_code == 403
        return
    r = c.post(f"{P}/proposals/{old}/correct", headers=H("tok-admin"),
               json={"nonce": nn.json()["nonce"], "rationale": "r", "new_value": "Linux", "new_domain_key": "Linux"})
    assert r.status_code == expect
    assert r.json()["verdict"]["acted_as_admin"] is True and r.json()["verdict"]["decided_by"] == "root"


def test_auth_on_confirmed_proposal_is_revoked(mk, world):
    c = mk("apikey")
    old = human("component_domain", "ZR_A", "Database", "Database")
    confirm(old, "kim")
    nn = c.get(f"{P}/proposals/{old}/nonce", headers=H("tok-kim")).json()["nonce"]
    r = c.post(f"{P}/proposals/{old}/correct", headers=H("tok-kim"),
               json={"nonce": nn, "rationale": "철회하고 교체", "new_value": "Linux", "new_domain_key": "Linux"})
    assert r.status_code == 200 and r.json()["old"]["status"] == "revoked"
    assert r.json()["verdict"]["verdict"] == "revoke"
    assert c.get(f"{P}/confirmed").json() == []


# ------------------------------------------------------------------ review fixes: no-expert target domain, precedence

def test_correct_into_domain_without_active_experts_is_409_and_rolls_back_everything(world):
    old = human("component_domain", "ZR_A", "Database", "Database")
    nn = _nonce(old)
    e = err(correct, old, "Storage", "Storage", nonce=nn)  # Storage has no expert
    assert e.status_code == 409 and "Storage" in e.detail and "활성 담당자가 없습니다" in e.detail
    assert status(old) == "proposed" and count("ontology_proposals") == 1 and count("ontology_verdicts") == 0
    assert count("ontology_nonces", "used_at IS NOT NULL") == 0
    # a deactivated expert does not count
    svc.add_expert("Storage", "Park", "root")
    svc.remove_expert("Storage", "Park")
    assert err(correct, old, "Storage", "Storage", nonce=nn).status_code == 409
    assert status(old) == "proposed" and count("ontology_proposals") == 1
    # after registering an active expert the SAME nonce works
    svc.add_expert("Storage", "Park", "root")
    assert correct(old, "Storage", "Storage", nonce=nn)["replacement"]["domain_key"] == "Storage"


def test_correct_broader_into_domain_without_experts_is_409(world):
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    assert err(correct, old, "ZR_C", "Storage").status_code == 409
    assert status(old) == "proposed" and count("ontology_proposals") == 1
    assert correct(old, "ZR_C", "Database")["old"]["status"] == "rejected"  # same domain: the acting expert is there


def test_http_no_expert_target_auth_off_and_on(mk, world):
    c = mk()
    old = human("component_domain", "ZR_A", "Database", "Database")
    r = post_correct(c, old, new_value="Storage", new_domain_key="Storage")
    assert r.status_code == 409 and "활성 담당자가 없습니다" in r.json()["detail"]
    assert status(old) == "proposed" and count("ontology_nonces", "used_at IS NOT NULL") == 0
    c = mk("apikey")
    nn = c.get(f"{P}/proposals/{old}/nonce", headers=H("tok-kim")).json()["nonce"]
    body = {"nonce": nn, "rationale": "r", "new_value": "Storage", "new_domain_key": "Storage"}
    r = c.post(f"{P}/proposals/{old}/correct", json=body, headers=H("tok-kim"))
    assert r.status_code == 409 and status(old) == "proposed" and count("ontology_proposals") == 1
    svc.add_expert("Storage", "Park", "root")
    assert c.post(f"{P}/proposals/{old}/correct", json=body, headers=H("tok-kim")).status_code == 200


def test_human_proposal_into_domain_without_experts_is_still_allowed(world):
    p = svc.create_human_proposal("component_domain", "ZR_A", "Storage", "Storage", "r", "tester")
    assert p["status"] == "proposed" and p["domain_key"] == "Storage"
    assert {d["key"]: d["experts"] for d in svc.metrics()["domains"]}["Storage"] == 0


def test_same_value_as_current_wins_over_duplicate_409(world):
    old = human("component_broader", "ZR_A", "ZR_B", "Database")
    human("component_domain", "ZR_C", "Database", "Database")
    modify(old, "ZR_C")  # current_value ZR_C, original value ZR_B
    human("component_broader", "ZR_A", "ZR_C", "Database")  # another open (broader, ZR_A, ZR_C)
    assert err(correct, old, "ZR_C", "Database").status_code == 422
    assert status(old) == "confirmed"
