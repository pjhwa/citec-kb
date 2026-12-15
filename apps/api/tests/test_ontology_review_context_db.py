"""GET /v1/ontology/proposals/{id}/context — evidence documents mentioning a proposal's subject.

Scratch Postgres (scripts/scratch_db_test.sh pattern); skips without CONFLUENCE_SYNC_TEST_DATABASE_URL.
"""

from __future__ import annotations

import os
import uuid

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
LEX = ("Ctxora", "Ctxora RAC", "Ctx<img src=x onerror=alert(1)>", "Ctx'quote\"s")


def _wipe():
    with session_scope() as s:
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
        s.execute(text("DELETE FROM lexicon_terms WHERE canonical = ANY(:n)"), {"n": list(LEX)})
        s.execute(text("DELETE FROM documents WHERE external_id LIKE 'CTX-%'"))


@pytest.fixture(autouse=True)
def clean():
    _wipe()
    yield
    _wipe()


@pytest.fixture()
def mk(monkeypatch):
    from app.db import session as db_session
    from app.main import app

    def make(enabled=True):
        monkeypatch.setenv("AUTH_MODE", "off")
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true" if enabled else "false")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        return TestClient(app)

    yield make
    monkeypatch.undo()
    get_settings.cache_clear()


def doc(body, title="Ctx doc", source_type="tech_repo"):
    from app.ingest.adapters import DocumentDraft
    from app.ingest.pipeline import upsert_document_from_draft

    eid = f"CTX-{uuid.uuid4().hex[:8]}"
    d = DocumentDraft(source_type=source_type, external_id=eid, title=title, body_md=body,
                      evidence_grade="A", source_uri=f"test://{eid}").finalize()
    r = upsert_document_from_draft(d)["document_id"]
    return r, eid


def proposal(subject, kind="component_domain", value="Database", domain="Database", variants=()):
    with session_scope() as s:
        s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, :v) ON CONFLICT DO NOTHING"),
                  {"c": subject, "v": list(variants)})
    if kind == "component_broader":
        with session_scope() as s:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": value})
    return svc.create_human_proposal(kind, subject, value, domain, "r", "tester")["id"]


def test_happy_path_returns_documents_with_snippet_and_link_fields(mk):
    d1, e1 = doc("Intro text. The Ctxora cluster failed over at night. More text.", title="Failover note")
    doc("Nothing relevant here", title="Other")
    pid = proposal("Ctxora")
    r = mk().get(f"{P}/proposals/{pid}/context")
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 1
    it = items[0]
    assert set(it) == {"document_id", "external_id", "title", "source_type", "source_uri", "snippet"}
    assert (it["document_id"], it["external_id"], it["title"], it["source_type"], it["source_uri"]) == (
        d1, e1, "Failover note", "tech_repo", f"test://{e1}")
    assert "Ctxora cluster failed over" in it["snippet"] and len(it["snippet"]) <= 300


def test_default_limit_is_three_and_documents_are_distinct(mk):
    first, _ = doc("Ctxora one. " + "Ctxora again. " * 5)
    with session_scope() as s:  # a second matching chunk of the same document must not duplicate it
        s.execute(text("INSERT INTO chunks (id, document_id, ordinal, text, header_context, token_count, tsv, is_active) "
                       "SELECT :n, document_id, ordinal + 1, text, header_context, token_count, tsv, true "
                       "FROM chunks WHERE document_id = :d LIMIT 1"), {"n": uuid.uuid4().hex, "d": first})
    for i in range(4):
        doc(f"Ctxora doc number {i}")
    c = mk()
    pid = proposal("Ctxora")
    items = c.get(f"{P}/proposals/{pid}/context").json()
    assert len(items) == 3 and len({i["document_id"] for i in items}) == 3
    five = c.get(f"{P}/proposals/{pid}/context", params={"limit": 5}).json()
    assert len(five) == 5 and len({i["document_id"] for i in five}) == 5
    assert c.get(f"{P}/proposals/{pid}/context", params={"limit": 1}).json() == five[:1]  # deterministic order
    assert c.get(f"{P}/proposals/{pid}/context", params={"limit": 5}).json() == five


def test_inactive_chunks_and_non_active_documents_are_excluded(mk):
    d1, _ = doc("Ctxora in an inactive chunk")
    d2, _ = doc("Ctxora in an archived document")
    d3, _ = doc("Ctxora visible")
    with session_scope() as s:
        s.execute(text("UPDATE chunks SET is_active = false WHERE document_id = :d"), {"d": d1})
        s.execute(text("UPDATE documents SET status = 'archived' WHERE id = :d"), {"d": d2})
    pid = proposal("Ctxora")
    assert [i["document_id"] for i in mk().get(f"{P}/proposals/{pid}/context").json()] == [d3]


def test_no_mentions_is_an_empty_list_and_phrase_must_match_in_order(mk):
    doc("RAC of Ctxora is reversed")
    pid = proposal("Ctxora RAC", kind="component_broader", value="Ctxora")
    assert mk().get(f"{P}/proposals/{pid}/context").json() == []


def test_variants_of_the_subject_are_matched(mk):
    d1, _ = doc("the ctxvariant host")
    pid = proposal("Ctxora", variants=("ctxvariant",))
    assert [i["document_id"] for i in mk().get(f"{P}/proposals/{pid}/context").json()] == [d1]


def test_snippet_is_bounded_plain_text_and_centred_on_the_match(mk):
    body = ("lorem ipsum " * 80) + "Ctxora " + ("dolor sit " * 80)
    doc(body)
    pid = proposal("Ctxora")
    sn = mk().get(f"{P}/proposals/{pid}/context").json()[0]["snippet"]
    assert "Ctxora" in sn and len(sn) <= 300 and "\n" not in sn


def test_snippet_falls_back_to_chunk_start_when_the_name_is_not_a_literal_substring(mk):
    doc("Ctxora-RAC is hyphenated, so tsquery matches but the literal phrase differs")
    pid = proposal("Ctxora RAC", kind="component_broader", value="Ctxora")
    items = mk().get(f"{P}/proposals/{pid}/context").json()
    assert len(items) == 1 and items[0]["snippet"].startswith("Ctxora-RAC is hyphenated")


@pytest.mark.parametrize("name", ["Ctx<img src=x onerror=alert(1)>", "Ctx'quote\"s"])
def test_hostile_subject_names_are_bound_parameters_and_returned_as_plain_text(mk, name):
    d1, _ = doc(f"before {name} after", title="<script>alert(1)</script>")
    pid = proposal(name)
    r = mk().get(f"{P}/proposals/{pid}/context")
    assert r.status_code == 200
    items = r.json()
    assert [i["document_id"] for i in items] == [d1]
    assert items[0]["title"] == "<script>alert(1)</script>"  # raw text: escaping is the UI's job
    assert r.headers["content-type"].startswith("application/json")
    with session_scope() as s:  # nothing was executed as SQL
        assert s.scalar(text("SELECT count(*) FROM documents WHERE external_id LIKE 'CTX-%'")) == 1


def test_unknown_proposal_is_404_and_bad_ids_are_400(mk):
    c = mk()
    assert c.get(f"{P}/proposals/nope/context").status_code == 404
    assert c.get(f"{P}/proposals/{'x' * 65}/context").status_code == 400


@pytest.mark.parametrize("limit", [0, 6, -1, 100])
def test_limit_out_of_bounds_is_400(mk, limit):
    pid = proposal("Ctxora")
    r = mk().get(f"{P}/proposals/{pid}/context", params={"limit": limit})
    assert r.status_code == 400 and "limit" in r.json()["detail"]


def test_non_integer_limit_is_422_not_500(mk):
    pid = proposal("Ctxora")
    assert mk().get(f"{P}/proposals/{pid}/context", params={"limit": "abc"}).status_code == 422


def test_service_rejects_bool_and_non_int_limits():
    pid = proposal("Ctxora")
    for bad in (True, 0, 6, "3", 2.5, None):
        with pytest.raises(OntologyError) as e:
            svc.proposal_context(pid, bad)
        assert e.value.status_code == 400
    with pytest.raises(OntologyError) as e:
        svc.proposal_context("missing", 3)
    assert e.value.status_code == 404
    assert svc.proposal_context(pid, 5) == []


def test_flag_off_is_404(mk):
    pid = proposal("Ctxora")
    r = mk(enabled=False).get(f"{P}/proposals/{pid}/context")
    assert r.status_code == 404 and r.json() == {"detail": "ontology review disabled"}


def test_closed_proposals_still_have_context(mk):
    d1, _ = doc("Ctxora history")
    pid = proposal("Ctxora")
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status='rejected' WHERE id=:i"), {"i": pid})
    assert [i["document_id"] for i in mk().get(f"{P}/proposals/{pid}/context").json()] == [d1]


# ------------------------------------------------------------------ surviving-mutant killers

def _set_chunk_id(document_id, new_id):
    with session_scope() as s:
        s.execute(text("UPDATE chunks SET id = :n WHERE document_id = :d"), {"n": new_id, "d": document_id})


def test_documents_are_ordered_by_their_first_matching_chunk_id(mk):
    d_late, _ = doc("Ctxora in the late document", title="late")
    d_early, _ = doc("Ctxora in the early document", title="early")
    d_mid, _ = doc("Ctxora in the middle document", title="mid")
    _set_chunk_id(d_late, "ffff0000000000000000000000000003")
    _set_chunk_id(d_early, "00000000000000000000000000000001")
    _set_chunk_id(d_mid, "88880000000000000000000000000002")
    pid = proposal("Ctxora")
    c = mk()
    assert [i["document_id"] for i in c.get(f"{P}/proposals/{pid}/context", params={"limit": 5}).json()] == [
        d_early, d_mid, d_late]
    assert [i["title"] for i in c.get(f"{P}/proposals/{pid}/context", params={"limit": 2}).json()] == ["early", "mid"]


def test_only_the_canonical_name_and_first_seven_variants_are_matched_by_design(mk):
    # Intentional: same bound as proposers.count_doc_mentions (_MENTION_NAME_LIMIT = 8 names: canonical + 7 variants),
    # so the card's "문서 언급 n" and the context documents come from the same name set and tsquery size stays bounded.
    variants = [f"ctxvar{i}" for i in range(1, 10)]  # 9 variants
    d7, _ = doc("mentions the seventh variant ctxvar7")
    d8, _ = doc("mentions the eighth variant ctxvar8")
    d9, _ = doc("mentions the ninth variant ctxvar9")
    pid = proposal("Ctxora", variants=variants)
    got = [i["document_id"] for i in mk().get(f"{P}/proposals/{pid}/context", params={"limit": 5}).json()]
    assert got == [d7]  # only the 7th variant is inside the cap
    assert d8 not in got and d9 not in got


def test_snippet_strips_control_and_zero_width_characters_exactly(mk):
    d1, _ = doc("Ctxora marker")
    with session_scope() as s:  # tsv stays as ingested; only the stored text carries the odd characters
        s.execute(text("UPDATE chunks SET text = :t WHERE document_id = :d"),
                  {"t": "bell\x07 here.\tCtxora zero​width⁠ end\x1b[0m", "d": d1})
    pid = proposal("Ctxora")
    items = mk().get(f"{P}/proposals/{pid}/context").json()
    assert [i["snippet"] for i in items] == ["bell here. Ctxora zerowidth end[0m"]
