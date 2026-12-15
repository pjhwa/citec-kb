"""/v1/ontology/* HTTP API against a scratch Postgres (scripts/scratch_db_test.sh pattern).

Skips without CONFLUENCE_SYNC_TEST_DATABASE_URL; the module still imports without a DB.
"""

from __future__ import annotations

import json
import os

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.db.session import session_scope  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.proposers import RuleProposer, generate_proposals  # noqa: E402
from app.settings import get_settings  # noqa: E402

P = "/v1/ontology"
LEX = ("Oracle", "Oracle RAC", "MySQL")
TOKENS = {
    "tok-viewer": {"sub": "v", "name": "viewer1", "roles": ["viewer"]},
    "tok-author": {"sub": "a", "name": "author1", "roles": ["author"]},
    "tok-kim": {"sub": "k", "name": "kim", "roles": ["senior"]},
    "tok-lee": {"sub": "l", "name": "lee", "roles": ["senior"]},
    "tok-admin": {"sub": "r", "name": "root", "roles": ["admin"]},
    "tok-kimadmin": {"sub": "ka", "name": "kim", "roles": ["admin"]},
}


def H(tok):
    return {"X-API-Key": tok}


def _wipe():
    with session_scope() as s:
        # ontology_verdicts has a BEFORE TRUNCATE guard (append-only): test cleanup disables user triggers briefly.
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
        s.execute(text("DELETE FROM lexicon_terms WHERE canonical = ANY(:n)"), {"n": list(LEX)})
        s.execute(text("UPDATE ontology_domains SET active = true"))


@pytest.fixture(autouse=True)
def clean():
    _wipe()
    yield
    _wipe()


@pytest.fixture()
def mk(monkeypatch):
    """client factory: mk(auth='off'|'apikey', enabled=True, override=False)."""
    from app.db import session as db_session
    from app.main import app

    def make(auth="off", enabled=True, override=False):
        monkeypatch.setenv("AUTH_MODE", auth)
        monkeypatch.setenv("AUTH_TOKENS_JSON", json.dumps(TOKENS))
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true" if enabled else "false")
        monkeypatch.setenv("ONTOLOGY_ADMIN_OVERRIDE", "true" if override else "false")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        return TestClient(app)

    yield make
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture()
def seeded():
    """Oracle / Oracle RAC / MySQL in the lexicon, rule proposals generated, Kim registered for Database."""
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    svc.add_expert("Database", "Kim", "root")
    with session_scope() as s:
        rep = generate_proposals(s, [RuleProposer()])
    assert rep.created == 4 and rep.per_domain == {"Database": 4}
    out = {}
    for it in svc.list_proposals(limit=50)["items"]:
        out[(it["kind"], it["subject"])] = it["id"]
    return out


def nonce(c, pid, who="Kim", headers=None):
    params = {"decided_by": who} if who is not None else {}
    r = c.get(f"{P}/proposals/{pid}/nonce", params=params, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["nonce"]


def verdict(c, pid, verdict="confirm", who="Kim", headers=None, nn=None, **kw):
    nn = nn or nonce(c, pid, who, headers)
    body = {"verdict": verdict, "nonce": nn, **({"decided_by": who} if who is not None else {}), **kw}
    return c.post(f"{P}/proposals/{pid}/verdict", json=body, headers=headers)


# ------------------------------------------------------------------ flag off

ROUTES = [
    ("GET", "/domains", None), ("GET", "/proposals", None), ("GET", "/proposals/x", None),
    ("GET", "/proposals/x/context", None), ("GET", "/confirmed", None), ("GET", "/metrics", None), ("GET", "/proposals/x/nonce?decided_by=Kim", None),
    ("POST", "/proposals/x/verdict", {"verdict": "confirm", "nonce": "n", "decided_by": "Kim"}),
    ("POST", "/proposals/x/revoke", {"nonce": "n", "rationale": "r", "decided_by": "Kim"}),
    ("POST", "/proposals", {"kind": "component_domain", "subject": "a", "value": "Linux", "domain_key": "Linux",
                            "rationale": "r"}),
    ("GET", "/components?q=a", None), ("GET", "/components", None), ("GET", "/proposals?proposer_kind=human&q=a", None),
    ("POST", "/proposals/x/correct", {"nonce": "n", "rationale": "r", "new_value": "Linux", "new_domain_key": "Linux",
                                      "decided_by": "Kim"}),
    ("GET", "/experts", None), ("GET", "/experts/mine?name=Kim", None), ("POST", "/experts", {"domain_key": "Linux", "principal_name": "Kim"}),
    ("DELETE", "/experts?domain_key=Linux&principal_name=Kim", None),
    ("POST", "/generate", None), ("POST", "/generate?dry_run=true", None),
]


@pytest.mark.parametrize("method,path,body", ROUTES, ids=[f"{m} {p}" for m, p, _ in ROUTES])
@pytest.mark.parametrize("auth", ["off", "apikey"])
def test_flag_off_every_route_is_404(mk, method, path, body, auth):
    c = mk(auth=auth, enabled=False)
    r = c.request(method, P + path, json=body)  # apikey: no credentials; the flag check comes first (not 401)
    assert r.status_code == 404
    assert r.json() == {"detail": "ontology review disabled"}


def test_flag_off_with_admin_token_is_still_404(mk):
    c = mk(auth="apikey", enabled=False)
    assert c.post(f"{P}/generate", headers=H("tok-admin")).json() == {"detail": "ontology review disabled"}


def test_flag_defaults_are_off(monkeypatch):
    from app.settings import Settings

    monkeypatch.delenv("ONTOLOGY_REVIEW_ENABLED", raising=False)
    monkeypatch.delenv("ONTOLOGY_ADMIN_OVERRIDE", raising=False)
    s = Settings(_env_file=None)
    assert s.ontology_review_enabled is False and s.ontology_admin_override is False


# ------------------------------------------------------------------ happy path (auth off)

def test_full_happy_path_auth_off(mk):
    c = mk()
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    r = c.post(f"{P}/experts", json={"domain_key": "Database", "principal_name": "Kim"})
    assert r.status_code == 200
    e = r.json()
    assert (e["domain_key"], e["principal_name"], e["active"], e["added_by"]) == ("Database", "Kim", True, "anonymous")

    r = c.post(f"{P}/generate")
    assert r.status_code == 200
    assert r.json() == {"dry_run": False, "created": 4, "skipped_duplicate": 0, "skipped_rejected": 0,
                        "skipped_unknown_domain": 0, "per_domain": {"Database": 4}}

    r = c.get(f"{P}/proposals", params={"domain": "Database", "status": "proposed"})
    body = r.json()
    assert body["total"] == 4 and body["limit"] == 50 and body["offset"] == 0 and len(body["items"]) == 4
    item = next(i for i in body["items"] if i["kind"] == "component_broader")
    assert (item["subject"], item["value"], item["status"], item["proposer_kind"]) == (
        "Oracle RAC", "Oracle", "proposed", "rule")
    pid = item["id"]

    d = c.get(f"{P}/proposals/{pid}").json()
    assert d["id"] == pid and d["verdicts"] == [] and d["evidence"]["rule"] == "name_containment"

    n = c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "kim"})
    assert n.status_code == 200 and n.json()["ttl_seconds"] == 60 and set(n.json()) == {"nonce", "expires_at", "ttl_seconds"}
    r = c.post(f"{P}/proposals/{pid}/verdict",
               json={"verdict": "confirm", "decided_by": "kim", "nonce": n.json()["nonce"]})
    assert r.status_code == 200
    out = r.json()
    assert out["proposal"]["status"] == "confirmed" and out["superseded"] == []
    v = out["verdict"]
    assert (v["verdict"], v["decided_by"], v["auth_via"], v["acted_as_admin"], v["proposal_id"]) == (
        "confirm", "kim", "anonymous", False, pid)

    assert c.get(f"{P}/confirmed").json() == [
        {"kind": "component_broader", "subject": "Oracle RAC", "value": "Oracle", "domain_key": "Database",
         "proposal_id": pid}]
    detail = c.get(f"{P}/proposals/{pid}").json()
    assert [x["verdict"] for x in detail["verdicts"]] == ["confirm"]

    n2 = c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "Kim"}).json()["nonce"]
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Kim", "nonce": n2, "rationale": "wrong parent"})
    assert r.status_code == 200
    assert r.json()["proposal"]["status"] == "revoked"
    assert r.json()["verdict"]["verdict"] == "revoke" and r.json()["verdict"]["rationale"] == "wrong parent"
    assert c.get(f"{P}/confirmed").json() == []
    assert [x["verdict"] for x in c.get(f"{P}/proposals/{pid}").json()["verdicts"]] == ["confirm", "revoke"]


# ------------------------------------------------------------------ reads

def test_domains_list(mk):
    c = mk()
    r = c.get(f"{P}/domains")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 11 and {"key", "label", "sort_order", "active"} == set(items[0])
    assert "Database" in {i["key"] for i in items}


def test_proposals_filters_paging_and_sort(mk, seeded):
    c = mk()
    allp = c.get(f"{P}/proposals", params={"limit": 2}).json()
    assert allp["total"] == 4 and len(allp["items"]) == 2 and allp["limit"] == 2
    page2 = c.get(f"{P}/proposals", params={"limit": 2, "offset": 2}).json()
    assert len(page2["items"]) == 2 and not ({i["id"] for i in allp["items"]} & {i["id"] for i in page2["items"]})
    assert c.get(f"{P}/proposals", params={"kind": "component_broader"}).json()["total"] == 1
    assert c.get(f"{P}/proposals", params={"status": "confirmed"}).json() == {
        "items": [], "total": 0, "limit": 50, "offset": 0}
    assert c.get(f"{P}/proposals", params={"domain": "Linux"}).json()["total"] == 0

    broader = seeded[("component_broader", "Oracle RAC")]
    mysql = seeded[("component_domain", "MySQL")]
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET evidence = evidence || '{\"doc_mentions\": 9}' WHERE id=:i"), {"i": broader})
        s.execute(text("UPDATE ontology_proposals SET evidence = evidence || '{\"doc_mentions\": 5}' WHERE id=:i"), {"i": mysql})
    top = c.get(f"{P}/proposals", params={"sort": "mentions", "limit": 2}).json()["items"]
    assert [i["id"] for i in top] == [broader, mysql]


@pytest.mark.parametrize("params,code", [
    ({"kind": "nope"}, 400), ({"status": "nope"}, 400), ({"sort": "nope"}, 400), ({"domain": "NoSuchDomain"}, 404),
    ({"domain": "a\x00b"}, 400), ({"limit": 0}, 422), ({"limit": 501}, 422), ({"offset": -1}, 422),
    ({"limit": "abc"}, 422), ({"domain": "D" * 5000}, 400),
])
def test_proposals_bad_query(mk, params, code):
    r = mk().get(f"{P}/proposals", params=params)
    assert r.status_code == code, r.text


@pytest.mark.parametrize("pid,code", [("nope", 404), ("x" * 65, 400), ("%00", 400), ("a%00b", 400)])
def test_proposal_detail_and_nonce_bad_ids(mk, seeded, pid, code):
    c = mk()
    assert c.get(f"{P}/proposals/{pid}").status_code == code
    assert c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "Kim"}).status_code == code
    r = c.post(f"{P}/proposals/{pid}/verdict", json={"verdict": "confirm", "nonce": "n", "decided_by": "Kim"})
    assert r.status_code == code


def test_metrics_shows_domains_without_experts(mk, seeded):
    c = mk()
    m = c.get(f"{P}/metrics").json()
    assert set(m) == {"domains", "domains_without_experts", "totals"}
    assert "Database" not in m["domains_without_experts"] and "Linux" in m["domains_without_experts"]
    assert len(m["domains_without_experts"]) == 10
    db = next(d for d in m["domains"] if d["key"] == "Database")
    assert db["experts"] == 1 and db["counts"]["proposed"] == 4 and db["active"] is True
    assert m["totals"]["proposed"] == 4 and m["totals"]["confirmed"] == 0
    assert set(db["counts"]) == {"proposed", "confirmed", "rejected", "revoked", "superseded"}


# ------------------------------------------------------------------ nonce / verdict errors (auth off)

def test_nonce_auth_off_requires_decided_by_and_roster(mk, seeded):
    c = mk()
    pid = seeded[("component_domain", "Oracle")]
    r = c.get(f"{P}/proposals/{pid}/nonce")
    assert r.status_code == 400 and "decided_by" in r.json()["detail"]
    assert c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "   "}).status_code == 400
    assert c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "Mallory"}).status_code == 403
    assert c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "  kim  "}).status_code == 200
    # a domain with no experts at all
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET domain_key='Linux' WHERE id=:i"), {"i": pid})
    r = c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "Kim"})
    assert r.status_code == 403 and "담당자 미등록" in r.json()["detail"]
    assert c.post(f"{P}/proposals/{pid}/verdict", json={
        "verdict": "confirm", "nonce": "whatever", "decided_by": "Kim"}).status_code == 403


def test_nonce_is_single_use_and_proposal_and_actor_bound(mk, seeded):
    c = mk()
    svc.add_expert("Database", "Lee", "root")
    a, b = seeded[("component_domain", "Oracle")], seeded[("component_domain", "MySQL")]
    n = nonce(c, a, "Kim")
    # other actor (also on the roster) cannot use Kim's nonce
    r = verdict(c, a, who="Lee", nn=n)
    assert r.status_code == 403 and "nonce" in r.json()["detail"]
    # nonce of proposal a cannot decide proposal b
    assert verdict(c, b, who="Kim", nn=n).status_code == 403
    assert verdict(c, a, who="Kim", nn=n).status_code == 200
    # single use: replay on another proposal and on the same one
    assert verdict(c, b, who="Kim", nn=n).status_code == 403
    assert verdict(c, a, who="Kim", nn=n).status_code in (403, 409)
    assert svc.get_proposal(b)["status"] == "proposed"
    assert verdict(c, b, who="Kim", nn="no-such-nonce").status_code == 403


def test_verdict_already_decided_is_409(mk, seeded):
    c = mk()
    pid = seeded[("component_domain", "Oracle")]
    n1, n2 = nonce(c, pid), nonce(c, pid)
    assert verdict(c, pid, nn=n1).status_code == 200
    r = verdict(c, pid, verdict="reject", rationale="late", nn=n2)
    assert r.status_code == 409 and "confirmed" in r.json()["detail"]
    # no new nonce for a closed proposal
    assert verdict(c, pid, verdict="reject", rationale="x", nn=n2).status_code == 409
    nn = nonce(c, pid)
    assert verdict(c, pid, verdict="revoke", nn=nn, rationale="oops").status_code == 422  # not a verdict value for this route
    # reject then no nonce
    other = seeded[("component_domain", "MySQL")]
    assert verdict(c, other, verdict="reject", rationale="no").status_code == 200
    r = c.get(f"{P}/proposals/{other}/nonce", params={"decided_by": "Kim"})
    assert r.status_code == 409


def test_verdict_input_validation(mk, seeded):
    c = mk()
    pid = seeded[("component_domain", "Oracle")]
    r = verdict(c, pid, verdict="reject")  # rationale missing
    assert r.status_code == 400 and "rationale" in r.json()["detail"]
    assert verdict(c, pid, verdict="bogus").status_code == 422
    assert verdict(c, pid, verdict="reject", rationale="x" * 4001).status_code == 422
    assert verdict(c, pid, verdict="reject", rationale="a\x00b").status_code == 400
    assert verdict(c, pid, verdict="confirm", final_value="Database").status_code == 400  # final_value only for modify
    assert verdict(c, pid, verdict="confirm", who="Kim" * 100, nn="n").status_code == 422
    # no decided_by at all (auth off)
    r = c.post(f"{P}/proposals/{pid}/verdict", json={"verdict": "confirm", "nonce": nonce(c, pid)})
    assert r.status_code == 400 and "decided_by" in r.json()["detail"]
    assert c.post(f"{P}/proposals/{pid}/verdict", json={"verdict": "confirm"}).status_code == 422
    assert c.post(f"{P}/proposals/{pid}/verdict", content=b"not json",
                  headers={"content-type": "application/json"}).status_code == 422
    assert svc.get_proposal(pid)["status"] == "proposed"


def test_modify_rules_and_confirmed_value(mk, seeded):
    c = mk()
    dom = seeded[("component_domain", "Oracle")]
    r = verdict(c, dom, verdict="modify", final_value="MySQL", rationale="x")
    assert r.status_code == 422 and "component_broader" in r.json()["detail"]
    br = seeded[("component_broader", "Oracle RAC")]
    for fv in ("Nope", "Oracle", "Oracle RAC"):  # unknown / unchanged / the subject itself
        assert verdict(c, br, verdict="modify", final_value=fv, rationale="x").status_code == 422
    assert verdict(c, br, verdict="modify", rationale="x").status_code == 400  # final_value missing
    r = verdict(c, br, verdict="modify", final_value="MySQL", rationale="mysql is the parent")
    assert r.status_code == 200
    assert r.json()["proposal"]["current_value"] == "MySQL" and r.json()["verdict"]["final_value"] == "MySQL"
    assert c.get(f"{P}/confirmed").json() == [
        {"kind": "component_broader", "subject": "Oracle RAC", "value": "MySQL", "domain_key": "Database",
         "proposal_id": br}]


def test_cycle_is_422_and_new_parent_supersedes_old(mk, seeded):
    c = mk()
    br = seeded[("component_broader", "Oracle RAC")]
    assert verdict(c, br).status_code == 200  # Oracle RAC -> Oracle
    r = c.post(f"{P}/proposals", json={"kind": "component_broader", "subject": "Oracle", "value": "Oracle RAC",
                                       "domain_key": "Database", "rationale": "reverse"})
    assert r.status_code == 200
    rev = r.json()["id"]
    r = verdict(c, rev)
    assert r.status_code == 422 and "cycle" in r.json()["detail"]
    assert svc.get_proposal(rev)["status"] == "proposed"
    # a second parent for the same subject supersedes the first
    r = c.post(f"{P}/proposals", json={"kind": "component_broader", "subject": "Oracle RAC", "value": "MySQL",
                                       "domain_key": "Database", "rationale": "other parent"})
    new = r.json()["id"]
    r = verdict(c, new)
    assert r.status_code == 200 and r.json()["superseded"] == [br]
    assert svc.get_proposal(br)["status"] == "superseded"


def test_revoke_rules(mk, seeded):
    c = mk()
    pid = seeded[("component_domain", "Oracle")]
    nn = nonce(c, pid)
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Kim", "nonce": nn})
    assert r.status_code == 422  # rationale is required (pydantic)
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Kim", "nonce": nn, "rationale": "r"})
    assert r.status_code == 409  # still only proposed
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Kim", "nonce": nn, "rationale": "  "})
    assert r.status_code == 400
    assert verdict(c, pid).status_code == 200
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Mallory", "nonce": nonce(c, pid), "rationale": "r"})
    assert r.status_code == 403
    r = c.post(f"{P}/proposals/{pid}/revoke", json={"decided_by": "Kim", "nonce": "bad", "rationale": "r"})
    assert r.status_code == 403
    assert svc.get_proposal(pid)["status"] == "confirmed"


# ------------------------------------------------------------------ human proposal

def test_human_proposal_auth_off_and_errors(mk, seeded):
    c = mk()
    good = {"kind": "component_domain", "subject": "Oracle", "value": "Linux", "domain_key": "Linux",
            "rationale": "it is on Linux too"}
    r = c.post(f"{P}/proposals", json=good)
    assert r.status_code == 200
    j = r.json()
    assert (j["proposer_kind"], j["status"], j["domain_key"], j["proposer_detail"]) == (
        "human", "proposed", "Linux", {"proposed_by": "anonymous"})
    assert c.post(f"{P}/proposals", json=good).status_code == 409
    assert c.post(f"{P}/proposals", json={**good, "domain_key": "Nope", "value": "Nope", "subject": "q"}).status_code == 400
    assert c.post(f"{P}/proposals", json={**good, "value": "Network", "subject": "z"}).status_code == 400  # value != domain
    assert c.post(f"{P}/proposals", json={**good, "kind": "bogus"}).status_code == 422
    assert c.post(f"{P}/proposals", json={**good, "subject": "s\x00"}).status_code == 400
    assert c.post(f"{P}/proposals", json={**good, "rationale": ""}).status_code == 422
    assert c.post(f"{P}/proposals", json={**good, "subject": "s" * 300}).status_code == 422
    assert c.post(f"{P}/proposals", json={"kind": "component_domain"}).status_code == 422


# ------------------------------------------------------------------ experts / generate

def test_experts_crud_auth_off(mk):
    c = mk()
    r = c.post(f"{P}/experts", json={"domain_key": "Linux", "principal_name": "  Park  "})
    assert r.status_code == 200 and r.json()["principal_name"] == "Park"
    assert c.post(f"{P}/experts", json={"domain_key": "Linux", "principal_name": "park"}).json()["id"] == r.json()["id"]
    assert [e["principal_name"] for e in c.get(f"{P}/experts", params={"domain": "Linux"}).json()] == ["Park"]
    assert c.get(f"{P}/experts", params={"domain": "Network"}).json() == []
    assert c.post(f"{P}/experts", json={"domain_key": "Nope", "principal_name": "x"}).status_code == 404
    assert c.post(f"{P}/experts", json={"domain_key": "Linux", "principal_name": "a\x00"}).status_code == 400
    assert c.post(f"{P}/experts", json={"domain_key": "Linux", "principal_name": "n" * 200}).status_code == 422
    assert c.post(f"{P}/experts", json={"domain_key": "Linux"}).status_code == 422
    d = c.delete(f"{P}/experts", params={"domain_key": "Linux", "principal_name": "PARK"})
    assert d.status_code == 200 and d.json()["active"] is False
    assert c.delete(f"{P}/experts", params={"domain_key": "Linux", "principal_name": "Park"}).status_code == 404
    assert c.delete(f"{P}/experts", params={"domain_key": "Linux"}).status_code == 422
    assert c.get(f"{P}/experts", params={"domain": "Linux"}).json() == []
    inc = c.get(f"{P}/experts", params={"domain": "Linux", "include_inactive": "true"}).json()
    assert [(e["principal_name"], e["active"]) for e in inc] == [("Park", False)]


def test_generate_dry_run_writes_nothing(mk):
    c = mk()
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    r = c.post(f"{P}/generate", params={"dry_run": "true"})
    assert r.status_code == 200
    assert r.json() == {"dry_run": True, "created": 4, "skipped_duplicate": 0, "skipped_rejected": 0,
                        "skipped_unknown_domain": 0, "per_domain": {"Database": 4}}
    assert svc.list_proposals()["total"] == 0
    assert c.post(f"{P}/generate").json()["created"] == 4 and svc.list_proposals()["total"] == 4
    again = c.post(f"{P}/generate").json()
    assert again["created"] == 0 and again["skipped_duplicate"] == 4 and svc.list_proposals()["total"] == 4
    assert c.post(f"{P}/generate", params={"dry_run": "maybe"}).status_code == 422


def test_generate_uses_build_proposers(mk, monkeypatch):
    from app.routers import ontology_review as router

    called = []
    monkeypatch.setattr(router, "build_proposers", lambda settings: called.append(settings) or [])
    r = mk().post(f"{P}/generate")
    assert r.status_code == 200 and r.json()["created"] == 0 and len(called) == 1


def test_build_proposers_returns_rule_proposer():
    from app.routers.ontology_review import build_proposers

    ps = build_proposers(get_settings())
    assert len(ps) == 1 and isinstance(ps[0], RuleProposer)


# ------------------------------------------------------------------ auth ON

def test_auth_on_reads_are_public(mk, seeded):
    c = mk("apikey")
    for path in ("/domains", "/proposals", "/confirmed", "/metrics"):
        assert c.get(P + path).status_code == 200, path
    assert c.get(f"{P}/proposals/{seeded[('component_domain', 'Oracle')]}").status_code == 200


def test_auth_on_admin_routes_need_admin(mk, seeded):
    c = mk("apikey")
    calls = [("GET", "/experts", None), ("POST", "/experts", {"domain_key": "Linux", "principal_name": "p"}),
             ("DELETE", "/experts?domain_key=Database&principal_name=Kim", None), ("POST", "/generate", None)]
    for m, p, b in calls:
        assert c.request(m, P + p, json=b).status_code == 401, p
        for tok in ("tok-viewer", "tok-author", "tok-kim"):
            r = c.request(m, P + p, json=b, headers=H(tok))
            assert r.status_code == 403, (p, tok)
    assert svc.list_experts("Linux") == [] and svc.list_experts("Database")[0]["principal_name"] == "Kim"
    assert svc.list_proposals()["total"] == 4
    r = c.post(f"{P}/experts", json={"domain_key": "Linux", "principal_name": "Park"}, headers=H("tok-admin"))
    assert r.status_code == 200 and r.json()["added_by"] == "root"
    assert [e["principal_name"] for e in c.get(f"{P}/experts", headers=H("tok-admin")).json()] == ["Kim", "Park"]
    assert c.delete(f"{P}/experts", params={"domain_key": "Linux", "principal_name": "Park"},
                    headers=H("tok-admin")).status_code == 200


def test_auth_on_generate_admin_and_dry_run(mk):
    c = mk("apikey")
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    assert c.post(f"{P}/generate", headers=H("tok-kim")).status_code == 403
    assert svc.list_proposals()["total"] == 0
    r = c.post(f"{P}/generate", params={"dry_run": "true"}, headers=H("tok-admin"))
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["created"] == 4
    assert svc.list_proposals()["total"] == 0
    r = c.post(f"{P}/generate", headers=H("tok-admin"))
    assert r.json()["created"] == 4 and svc.list_proposals()["total"] == 4


def test_auth_on_human_proposal_needs_author(mk, seeded):
    c = mk("apikey")
    body = {"kind": "component_domain", "subject": "Oracle", "value": "Linux", "domain_key": "Linux",
            "rationale": "r", "proposed_by": "someone else"}
    assert c.post(f"{P}/proposals", json=body).status_code == 401
    assert c.post(f"{P}/proposals", json=body, headers=H("tok-viewer")).status_code == 403
    r = c.post(f"{P}/proposals", json=body, headers=H("tok-author"))
    assert r.status_code == 200
    assert r.json()["proposer_detail"] == {"proposed_by": "author1"}  # principal wins over the body


def test_auth_on_nonce_and_verdict_roles_and_roster(mk, seeded):
    c = mk("apikey")
    pid = seeded[("component_domain", "Oracle")]
    url = f"{P}/proposals/{pid}/nonce"
    assert c.get(url).status_code == 401
    assert c.get(url, headers=H("tok-viewer")).status_code == 403
    assert c.get(url, headers=H("tok-author")).status_code == 403
    r = c.get(url, headers=H("tok-lee"))  # senior but not on the roster
    assert r.status_code == 403 and "담당자 아님" in r.json()["detail"]
    r = c.get(url, headers=H("tok-admin"))  # admin, override off
    assert r.status_code == 403
    vurl = f"{P}/proposals/{pid}/verdict"
    assert c.post(vurl, json={"verdict": "confirm", "nonce": "n"}).status_code == 401
    assert c.post(vurl, json={"verdict": "confirm", "nonce": "n"}, headers=H("tok-lee")).status_code == 403
    assert c.post(vurl, json={"verdict": "confirm", "nonce": "n"}, headers=H("tok-viewer")).status_code == 403
    assert svc.get_proposal(pid)["status"] == "proposed"


def test_auth_on_actor_is_the_principal_not_the_body(mk, seeded):
    c = mk("apikey")
    pid = seeded[("component_domain", "Oracle")]
    h = H("tok-kim")
    # query decided_by is ignored when auth is on
    n = c.get(f"{P}/proposals/{pid}/nonce", params={"decided_by": "impostor"}, headers=h)
    assert n.status_code == 200
    r = c.post(f"{P}/proposals/{pid}/verdict", headers=h,
               json={"verdict": "confirm", "nonce": n.json()["nonce"], "decided_by": "impostor"})
    assert r.status_code == 200
    v = r.json()["verdict"]
    assert (v["decided_by"], v["auth_via"], v["acted_as_admin"]) == ("kim", "apikey", False)
    # a nonce issued to kim is useless to lee even if lee were on the roster
    svc.add_expert("Database", "lee", "root")
    other = seeded[("component_domain", "MySQL")]
    kn = c.get(f"{P}/proposals/{other}/nonce", headers=h).json()["nonce"]
    r = c.post(f"{P}/proposals/{other}/verdict", headers=H("tok-lee"), json={"verdict": "confirm", "nonce": kn})
    assert r.status_code == 403 and "nonce" in r.json()["detail"]
    assert svc.get_proposal(other)["status"] == "proposed"
    # and revoke records the principal too
    rn = c.get(f"{P}/proposals/{pid}/nonce", headers=h).json()["nonce"]
    r = c.post(f"{P}/proposals/{pid}/revoke", headers=h, json={"nonce": rn, "rationale": "r", "decided_by": "impostor"})
    assert r.status_code == 200 and r.json()["verdict"]["decided_by"] == "kim"


@pytest.mark.parametrize("override,tok,expect", [
    (False, "tok-admin", 403), (True, "tok-admin", 200), (True, "tok-lee", 403), (True, "tok-kimadmin", 200)])
def test_auth_on_admin_override_matrix(mk, seeded, override, tok, expect):
    c = mk("apikey", override=override)
    pid = seeded[("component_domain", "Oracle")]
    h = H(tok)
    r = c.get(f"{P}/proposals/{pid}/nonce", headers=h)
    assert r.status_code == expect, r.text
    if expect == 200:
        v = c.post(f"{P}/proposals/{pid}/verdict", headers=h, json={"verdict": "confirm", "nonce": r.json()["nonce"]})
        assert v.status_code == 200
        on_roster = tok == "tok-kimadmin"  # admin named "kim" is on the roster: no admin override needed
        assert v.json()["verdict"]["acted_as_admin"] is (not on_roster)
        assert v.json()["verdict"]["decided_by"] == ("kim" if on_roster else "root")
        stored = svc.get_proposal(pid)["verdicts"][0]
        assert stored["acted_as_admin"] is (not on_roster) and stored["auth_via"] == "apikey"


def test_auth_on_senior_on_roster_full_cycle(mk, seeded):
    c = mk("apikey")
    br = seeded[("component_broader", "Oracle RAC")]
    h = H("tok-kim")
    r = c.post(f"{P}/proposals/{br}/verdict", headers=h,
               json={"verdict": "confirm", "nonce": c.get(f"{P}/proposals/{br}/nonce", headers=h).json()["nonce"]})
    assert r.status_code == 200 and r.json()["proposal"]["status"] == "confirmed"
    assert c.get(f"{P}/confirmed").json()[0]["proposal_id"] == br


# ------------------------------------------------------------------ GET /experts/mine

def _mine(c, params=None, headers=None):
    return c.get(f"{P}/experts/mine", params=params, headers=headers)


def test_mine_auth_off_matches_name_with_normalization_and_returns_only_own_rows(mk):
    c = mk()
    svc.add_expert("Database", "Kim", "root")
    svc.add_expert("Linux", "  KIM  ", "root")
    svc.add_expert("Storage", "Lee", "root")
    r = _mine(c, {"name": "kim"})
    assert r.status_code == 200
    assert r.json() == [{"domain_key": "Database", "principal_name": "Kim"},
                        {"domain_key": "Linux", "principal_name": "KIM"}]
    assert _mine(c, {"name": "  KIM "}).json() == r.json()
    assert _mine(c, {"name": "Lee"}).json() == [{"domain_key": "Storage", "principal_name": "Lee"}]
    assert _mine(c, {"name": "nobody"}).json() == []


def test_mine_nfc_normalization(mk):
    c = mk()
    svc.add_expert("Database", "José", "root")  # precomposed
    assert _mine(c, {"name": "José"}).json() == [{"domain_key": "Database", "principal_name": "José"}]


def test_mine_excludes_inactive_rows(mk):
    c = mk()
    svc.add_expert("Database", "Kim", "root")
    svc.add_expert("Linux", "Kim", "root")
    svc.remove_expert("Linux", "Kim")
    assert _mine(c, {"name": "Kim"}).json() == [{"domain_key": "Database", "principal_name": "Kim"}]


@pytest.mark.parametrize("params,code", [
    (None, 400), ({"name": ""}, 400), ({"name": "   "}, 400), ({"name": "a\x00b"}, 400), ({"name": "a\x07b"}, 400),
    ({"name": "N" * 129}, 400), ({"name": "<img src=x onerror=1>' OR 1=1 --"}, 200),
])
def test_mine_auth_off_name_validation(mk, params, code):
    r = _mine(mk(), params)
    assert r.status_code == code, r.text
    if code == 200:
        assert r.json() == []


def test_mine_auth_on_uses_principal_and_ignores_name_param(mk):
    c = mk("apikey")
    svc.add_expert("Database", "kim", "root")
    svc.add_expert("Linux", "Lee", "root")
    r = _mine(c, headers=H("tok-kim"))
    assert r.status_code == 200 and r.json() == [{"domain_key": "Database", "principal_name": "kim"}]
    r = _mine(c, {"name": "Lee"}, headers=H("tok-kim"))  # cannot ask for somebody else's rows
    assert r.json() == [{"domain_key": "Database", "principal_name": "kim"}]
    assert _mine(c, headers=H("tok-lee")).json() == [{"domain_key": "Linux", "principal_name": "Lee"}]
    assert _mine(c, headers=H("tok-viewer")).json() == []  # any authenticated role; no rows


def test_mine_auth_on_anonymous_is_401(mk):
    c = mk("apikey")
    svc.add_expert("Database", "anonymous", "root")
    assert _mine(c).status_code == 401
    assert _mine(c, {"name": "anonymous"}).status_code == 401
    assert _mine(c, headers=H("tok-bogus")).status_code == 401


def test_mine_does_not_collide_with_admin_experts_routes(mk):
    c = mk("apikey")
    svc.add_expert("Database", "kim", "root")
    assert c.get(f"{P}/experts", headers=H("tok-kim")).status_code == 403  # still admin-only
    assert c.get(f"{P}/experts", headers=H("tok-admin")).status_code == 200
    assert _mine(c, headers=H("tok-kim")).status_code == 200


def test_service_list_domains_of_expert_validation():
    for bad in (None, "", "  ", 5, "a\x00", "x" * 129):
        with pytest.raises(svc.OntologyError) as e:
            svc.list_domains_of_expert(bad)
        assert e.value.status_code == 400


@pytest.mark.parametrize("mode", ["false", "0"])
def test_mine_with_inconsistent_auth_mode_values_fails_closed(mk, mode):
    # require_roles treats these as "off" while authz.auth_enabled does not: the route must not fall back to a
    # client-supplied name (it would let anyone read someone else's rows) -> 401.
    c = mk(mode)
    svc.add_expert("Database", "Kim", "root")
    assert _mine(c, {"name": "Kim"}).status_code == 401
