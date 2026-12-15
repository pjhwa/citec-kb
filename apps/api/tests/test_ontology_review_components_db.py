"""GET /v1/ontology/components (lexicon search for the proposal form), the new GET /proposals filters
(proposer_kind, q) and the tightened human-proposal validation (spec 14.1).

Skips without CONFLUENCE_SYNC_TEST_DATABASE_URL; the module still imports without a DB.
"""

from __future__ import annotations

import json
import os
import unicodedata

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
}


def _wipe():
    with session_scope() as s:
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
        s.execute(text("DELETE FROM lexicon_terms WHERE canonical LIKE 'ZC\\_%' OR canonical LIKE 'zc\\_%' "
                       "OR canonical LIKE '%ZCK%'"))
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

    def make(auth="off", enabled=True):
        monkeypatch.setenv("AUTH_MODE", auth)
        monkeypatch.setenv("AUTH_TOKENS_JSON", json.dumps(TOKENS))
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true" if enabled else "false")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        return TestClient(app)

    yield make
    monkeypatch.undo()
    get_settings.cache_clear()


def _lex(*names, variants=None):
    with session_scope() as s:
        for n in names:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, :v) ON CONFLICT DO NOTHING"),
                      {"c": n, "v": (variants or {}).get(n, [])})


def _names(r):
    assert r.status_code == 200, r.text
    return [x["canonical"] for x in r.json()]


# ------------------------------------------------------------------ components search

def test_components_substring_case_insensitive_prefix_first_then_alpha(mk):
    c = mk()
    _lex("ZC_Beta", "ZC_alpha", "ZC_Alpha2", "ZCK_alphabet", "ZC_gamma")
    # 'ZC_Alpha2' and 'ZC_alpha' both prefix-match 'zc_alpha'; 'ZCK_alphabet' does not contain 'zc_alpha'
    assert _names(c.get(f"{P}/components", params={"q": "zc_alpha"})) == ["ZC_alpha", "ZC_Alpha2"]
    # substring (not prefix): 'alpha' matches inside; prefix matches come first (none start with 'alpha' -> alphabetical)
    assert _names(c.get(f"{P}/components", params={"q": "ALPHA"})) == ["ZC_alpha", "ZC_Alpha2", "ZCK_alphabet"]
    # a prefix match sorts before an earlier-alphabetical substring match
    _lex("ZC_zeta_ZCK", "ZCK_zeta")
    assert _names(c.get(f"{P}/components", params={"q": "zck"}))[:2] == ["ZCK_alphabet", "ZCK_zeta"]
    assert _names(c.get(f"{P}/components", params={"q": "zck"}))[2:] == ["ZC_zeta_ZCK"]


def test_components_response_shape_and_variants_cap(mk):
    c = mk()
    _lex("ZC_Many", variants={"ZC_Many": ["v1", "v2", "v3", "v4", "v5", "v6", "v7"]})
    _lex("ZC_None")
    r = c.get(f"{P}/components", params={"q": "ZC_"})
    assert r.status_code == 200
    assert r.json() == [{"canonical": "ZC_Many", "variants": ["v1", "v2", "v3", "v4", "v5"]},
                        {"canonical": "ZC_None", "variants": []}]


def test_components_limit_default_and_bounds(mk):
    c = mk()
    _lex(*[f"ZC_n{i:03d}" for i in range(60)])
    assert len(c.get(f"{P}/components", params={"q": "ZC_n"}).json()) == 20  # default
    assert len(c.get(f"{P}/components", params={"q": "ZC_n", "limit": 50}).json()) == 50
    assert _names(c.get(f"{P}/components", params={"q": "ZC_n", "limit": 3})) == ["ZC_n000", "ZC_n001", "ZC_n002"]
    assert len(c.get(f"{P}/components", params={"q": "ZC_n", "limit": 1}).json()) == 1
    for bad in ("0", "51", "-1", "abc", "1.5", "", "99999999999999999999"):
        r = c.get(f"{P}/components", params={"q": "ZC_n", "limit": bad})
        assert r.status_code == 400, (bad, r.text)


def test_components_empty_q_returns_first_alphabetically(mk):
    c = mk()
    _lex("ZC_b", "ZC_a", "ZC_C")
    with session_scope() as s:
        every = [r[0] for r in s.execute(text("SELECT canonical FROM lexicon_terms")).all()]
    expect = sorted(every, key=lambda x: (x.lower(), x))[:5]
    got = _names(c.get(f"{P}/components", params={"limit": 5}))
    assert got == expect
    assert _names(c.get(f"{P}/components", params={"q": "", "limit": 5})) == expect
    assert _names(c.get(f"{P}/components", params={"q": "   ", "limit": 5})) == expect


@pytest.mark.parametrize("q,expect", [
    ("a%b", ["ZC_a%b"]),          # % is literal, not a wildcard
    ("%", ["ZC_a%b"]),
    ("a_b", ["ZC_a_b"]),          # _ is literal: must not match 'ZC_axb'
    ("a\\b", ["ZC_a\\b"]),        # backslash is literal
    ("\\", ["ZC_a\\b"]),
    ("a'b", ["ZC_a'b"]),          # quote: bound parameter, not SQL
    ("'; DROP TABLE lexicon_terms; --", []),
])
def test_components_wildcards_and_quotes_are_literal(mk, q, expect):
    c = mk()
    _lex("ZC_a%b", "ZC_a_b", "ZC_axb", "ZC_a\\b", "ZC_a'b")
    assert _names(c.get(f"{P}/components", params={"q": q, "limit": 50})) == expect
    with session_scope() as s:  # table still there
        assert s.execute(text("SELECT count(*) FROM lexicon_terms")).scalar_one() >= 5


def test_components_hostile_inputs_never_500(mk):
    c = mk()
    _lex("ZC_ok")
    assert c.get(f"{P}/components", params={"q": "a\x00b"}).status_code == 400
    assert c.get(f"{P}/components", params={"q": "a\x1fb"}).status_code == 400
    assert c.get(f"{P}/components", params={"q": "x" * 5000}).status_code == 400
    assert c.get(f"{P}/components", params={"q": "x" * 128}).status_code == 200
    assert c.get(f"{P}/components", params={"q": "x" * 129}).status_code == 400
    assert c.get(f"{P}/components", params={"q": "<img src=x onerror=1>"}).json() == []


def test_components_unicode_nfd_query_finds_nfc_name(mk):
    c = mk()
    nfc = unicodedata.normalize("NFC", "ZC_한글컴포넌트")
    _lex(nfc)
    nfd = unicodedata.normalize("NFD", "한글")
    assert nfd != "한글"
    assert _names(c.get(f"{P}/components", params={"q": nfd})) == [nfc]


def test_components_is_public_even_with_auth_on_and_not_a_proposal_id(mk):
    c = mk("apikey")
    _lex("ZC_pub")
    assert _names(c.get(f"{P}/components", params={"q": "zc_pub"})) == ["ZC_pub"]


def test_components_service_direct():
    _lex("ZC_svc")
    assert svc.search_components("zc_svc") == [{"canonical": "ZC_svc", "variants": []}]
    for bad in (None,):
        assert isinstance(svc.search_components(bad), list)
    for kw in ({"limit": 0}, {"limit": 51}, {"limit": True}, {"limit": "x"}):
        with pytest.raises(OntologyError) as e:
            svc.search_components("a", **kw)
        assert e.value.status_code == 400
    with pytest.raises(OntologyError):
        svc.search_components(123)
    with pytest.raises(OntologyError) as e:
        svc.search_components("a\ud800b")  # lone surrogate
    assert e.value.status_code == 400


# ------------------------------------------------------------------ /proposals filters

def _mkp(kind, subject, value, domain, proposer="rule", status="proposed"):
    import uuid
    pid = uuid.uuid4().hex
    with session_scope() as s:
        s.execute(text("INSERT INTO ontology_proposals (id, kind, subject, value, domain_key, status, proposer_kind, "
                       "fingerprint) VALUES (:i,:k,:s,:v,:d,:st,:pk,:fp)"),
                  {"i": pid, "k": kind, "s": subject, "v": value, "d": domain, "st": status, "pk": proposer,
                   "fp": "f" * 64})
    return pid


def test_proposals_filter_proposer_kind_and_q_combine(mk):
    c = mk()
    a = _mkp("component_domain", "ZC_Oracle", "Database", "Database", "rule")
    b = _mkp("component_domain", "ZC_Oracle2", "Database", "Database", "llm")
    h = _mkp("component_domain", "ZC_MySQL", "Database", "Database", "human")
    d = _mkp("component_broader", "ZC_Oracle", "ZC_Root", "Database", "human")

    def ids(**params):
        r = c.get(f"{P}/proposals", params={"limit": 100, **params})
        assert r.status_code == 200, r.text
        return {i["id"] for i in r.json()["items"]}, r.json()["total"]

    assert ids(proposer_kind="rule")[0] == {a}
    assert ids(proposer_kind="llm")[0] == {b}
    assert ids(proposer_kind="human")[0] == {h, d}
    assert ids(q="zc_oracle")[0] == {a, b, d}  # case-insensitive substring of subject
    assert ids(q="oracle2")[0] == {b}
    assert ids(q="ZC_Root")[0] == set()  # subject only, not value
    assert ids(q="zc_oracle", proposer_kind="human") == ({d}, 1)
    assert ids(q="zc_oracle", proposer_kind="human", kind="component_domain") == (set(), 0)
    assert ids(q="")[0] == {a, b, h, d}  # blank q is no filter
    assert ids(proposer_kind="human", domain="Database", status="proposed")[1] == 2


def test_proposals_q_wildcards_literal_and_validation(mk):
    c = mk()
    x = _mkp("component_domain", "ZC_100%_x", "Database", "Database")
    _mkp("component_domain", "ZC_1000ax", "Database", "Database")
    r = c.get(f"{P}/proposals", params={"q": "100%_"})
    assert [i["id"] for i in r.json()["items"]] == [x]
    r = c.get(f"{P}/proposals", params={"q": "\\"})
    assert r.status_code == 200 and r.json()["total"] == 0
    assert c.get(f"{P}/proposals", params={"q": "a\x00"}).status_code == 400
    assert c.get(f"{P}/proposals", params={"q": "z" * 5000}).status_code == 400
    assert c.get(f"{P}/proposals", params={"q": "z" * 129}).status_code == 400
    assert c.get(f"{P}/proposals", params={"proposer_kind": "robot"}).status_code == 400
    assert c.get(f"{P}/proposals", params={"proposer_kind": "RULE"}).status_code == 400
    assert c.get(f"{P}/proposals", params={"proposer_kind": ""}).status_code == 400


def test_list_proposals_service_validation():
    for kw in ({"proposer_kind": "x"}, {"proposer_kind": 3}, {"q": 5}, {"q": "a" * 129}):
        with pytest.raises(OntologyError) as e:
            svc.list_proposals(**kw)
        assert e.value.status_code == 400


# ------------------------------------------------------------------ human proposal validation (spec 14.1)

def _human(c, **kw):
    body = {"kind": "component_domain", "subject": "ZC_sub", "value": "Linux", "domain_key": "Linux",
            "rationale": "r", "proposed_by": "tester"}
    body.update(kw)
    return c.post(f"{P}/proposals", json=body)


def test_human_proposal_subject_must_exist_in_lexicon(mk):
    c = mk()
    r = _human(c)
    assert r.status_code == 400 and "ZC_sub" in r.json()["detail"] and "사전" in r.json()["detail"]
    _lex("ZC_sub")
    r = _human(c)
    assert r.status_code == 200 and r.json()["subject"] == "ZC_sub" and r.json()["proposer_kind"] == "human"
    assert _human(c, subject="zc_sub", value="Network", domain_key="Network").status_code == 400  # exact, case-sensitive


def test_human_proposal_broader_value_must_exist_and_differ(mk):
    c = mk()
    _lex("ZC_sub", "ZC_par")
    kw = {"kind": "component_broader", "subject": "ZC_sub", "domain_key": "Linux"}
    r = _human(c, value="ZC_missing", **kw)
    assert r.status_code == 400 and "ZC_missing" in r.json()["detail"]
    assert _human(c, value="ZC_sub", **kw).status_code == 400
    assert _human(c, value="ZC_par", domain_key="Nope", kind="component_broader", subject="ZC_sub").status_code == 400
    assert _human(c, value="ZC_par", **kw).status_code == 200
    assert _human(c, value="ZC_par", **kw).status_code == 409


def test_human_proposal_domain_must_be_active_and_exist(mk):
    c = mk()
    _lex("ZC_sub")
    assert _human(c, domain_key="Nope", value="Nope").status_code == 400
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active=false WHERE key='Linux'"))
    r = _human(c)
    assert r.status_code == 400 and "Linux" in r.json()["detail"]


def test_human_proposal_nfd_subject_is_resolved_to_lexicon_spelling(mk):
    c = mk()
    nfc = unicodedata.normalize("NFC", "ZC_한글")
    _lex(nfc)
    r = _human(c, subject=unicodedata.normalize("NFD", nfc))
    assert r.status_code == 200 and r.json()["subject"] == nfc


@pytest.mark.parametrize("subject", ["a\x00", "x" * 256, "'; --", "%", "_", "\\", "ZC_sub "])
def test_human_proposal_hostile_subjects_never_500(mk, subject):
    c = mk()
    _lex("ZC_sub")
    r = _human(c, subject=subject)
    assert r.status_code in (200, 400), r.text  # 'ZC_sub ' is trimmed to the exact name


def test_human_proposal_auth_on_still_needs_author(mk):
    c = mk("apikey")
    _lex("ZC_sub")
    body = {"kind": "component_domain", "subject": "ZC_sub", "value": "Linux", "domain_key": "Linux", "rationale": "r"}
    assert c.post(f"{P}/proposals", json=body).status_code == 401
    assert c.post(f"{P}/proposals", json=body, headers={"X-API-Key": "tok-viewer"}).status_code == 403
    assert c.post(f"{P}/proposals", json=body, headers={"X-API-Key": "tok-author"}).status_code == 200


def test_components_order_is_binary_collation_exact(mk):
    c = mk()
    _lex("ZC_Ab", "ZC_a_b", "ZC_A-c", "ZC_aB1")
    # byte order of lower(): zc_a-c < zc_a_b < zc_ab < zc_ab1 ('-' 0x2d < '_' 0x5f < 'b' 0x62); en_US would differ
    want = ["ZC_A-c", "ZC_a_b", "ZC_Ab", "ZC_aB1"]
    assert _names(c.get(f"{P}/components", params={"q": "zc_a"})) == want      # prefix branch (all start with it)
    assert _names(c.get(f"{P}/components", params={"q": "c_a"})) == want       # substring branch (none starts with it)
    assert _names(c.get(f"{P}/components", params={"q": "ZC_", "limit": 4})) == want
