"""generate_proposals against a scratch Postgres (scripts/scratch_db_test.sh pattern)."""

from __future__ import annotations

import os
import uuid

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from sqlalchemy import select, text  # noqa: E402

from app.db.models import OntologyProposal  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.proposers import (  # noqa: E402
    Component,
    GenerationReport,
    ProposalDraft,
    RuleProposer,
    count_doc_mentions,
    generate_proposals,
    load_components,
)
from app.ontology_review.service import OntologyError, fingerprint  # noqa: E402

LEX = ("Oracle Gtest", "Oracle Gtest RAC")
HLEX = ("Oracle", "Foo Oracle")  # subjects of human proposals created below (must exist in lexicon_terms)


@pytest.fixture(autouse=True)
def clean():
    def _c():
        with session_scope() as s:
            # ontology_verdicts has a BEFORE TRUNCATE guard (append-only): test cleanup disables user triggers briefly.
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical = ANY(:n)"), {"n": list(LEX) + list(HLEX)})
            s.execute(text("DELETE FROM documents WHERE external_id LIKE 'GT-%'"))
            s.execute(text("UPDATE ontology_domains SET active = true"))

    _c()
    yield
    _c()


def run(proposers=None, **kw):
    with session_scope() as s:
        return generate_proposals(s, proposers if proposers is not None else [RuleProposer()], **kw)


def rows():
    with session_scope() as s:
        return [(p.kind, p.subject, p.value, p.domain_key, p.status) for p in
                s.scalars(select(OntologyProposal).order_by(OntologyProposal.kind, OntologyProposal.subject, OntologyProposal.value))]


def row(kind, subject, value):
    with session_scope() as s:
        p = s.scalar(select(OntologyProposal).where(
            OntologyProposal.kind == kind, OntologyProposal.subject == subject, OntologyProposal.value == value))
        return {c: getattr(p, c) for c in ("id", "status", "proposer_kind", "proposer_detail", "confidence",
                                           "evidence", "fingerprint", "domain_key")}


def set_status(kind, subject, value, status):
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status=:st WHERE kind=:k AND subject=:s AND value=:v"),
                  {"st": status, "k": kind, "s": subject, "v": value})


def doc(body, title="GT doc"):
    from app.ingest.adapters import DocumentDraft
    from app.ingest.pipeline import upsert_document_from_draft

    eid = f"GT-{uuid.uuid4().hex[:8]}"
    d = DocumentDraft(source_type="tech_repo", external_id=eid, title=title, body_md=body,
                      evidence_grade="A", source_uri=f"test://{eid}").finalize()
    return upsert_document_from_draft(d)["document_id"]


COMPS = [Component("Oracle"), Component("Oracle RAC")]


def test_first_run_creates_domain_and_broader_proposals_with_exact_report():
    rep = run(components=COMPS)
    assert rep == GenerationReport(created=3, skipped_duplicate=0, skipped_rejected=0, per_domain={"Database": 3})
    assert rows() == [
        ("component_broader", "Oracle RAC", "Oracle", "Database", "proposed"),
        ("component_domain", "Oracle", "Database", "Database", "proposed"),
        ("component_domain", "Oracle RAC", "Database", "Database", "proposed"),
    ]


def test_stored_columns_and_fingerprint_exclude_volatile_doc_mentions():
    run(components=COMPS)
    r = row("component_domain", "Oracle", "Database")
    assert r["proposer_kind"] == "rule" and r["confidence"] is None
    assert r["proposer_detail"] == {"rule": "citec_taxonomy:Database"}
    assert r["evidence"] == {"rule": "citec_taxonomy:Database", "matched_keywords": ["oracle"],
                             "doc_mentions": 0, "doc_mentions_capped": False}
    base = {"rule": "citec_taxonomy:Database", "matched_keywords": ["oracle"]}
    assert r["fingerprint"] == fingerprint("component_domain", "Oracle", "Database", base)
    b = row("component_broader", "Oracle RAC", "Oracle")
    assert b["evidence"]["contained"] == "Oracle" and b["proposer_detail"] == {"rule": "name_containment"}
    assert b["fingerprint"] == fingerprint("component_broader", "Oracle RAC", "Oracle",
                                           {"rule": "name_containment", "contained": "Oracle",
                                            "primary_domain": "Database"})


def test_second_run_is_idempotent():
    run(components=COMPS)
    before = rows()
    rep = run(components=COMPS)
    assert rep == GenerationReport(created=0, skipped_duplicate=3, skipped_rejected=0, per_domain={})
    assert rows() == before


def test_rejected_fingerprint_is_not_reproposed_but_changed_evidence_is():
    run(components=COMPS)
    set_status("component_domain", "Oracle", "Database", "rejected")
    rep = run(components=COMPS)
    assert (rep.created, rep.skipped_duplicate, rep.skipped_rejected) == (0, 2, 1)
    assert sum(1 for r in rows() if r[1] == "Oracle" and r[0] == "component_domain") == 1
    # a new variant matching another keyword changes the evidence -> new fingerprint -> allowed again
    rep = run(components=[Component("Oracle", ("MySQL",)), Component("Oracle RAC")])  # adds keyword 'mysql'
    assert (rep.created, rep.skipped_rejected, rep.skipped_duplicate) == (1, 0, 2)
    assert row("component_domain", "Oracle", "Database")["status"] in ("proposed", "rejected")
    states = sorted(r[4] for r in rows() if r[:3] == ("component_domain", "Oracle", "Database"))
    assert states == ["proposed", "rejected"]


@pytest.mark.parametrize("closed", ["revoked", "superseded"])
def test_revoked_or_superseded_do_not_block_a_new_proposal(closed):
    run(components=COMPS)
    set_status("component_domain", "Oracle", "Database", closed)
    rep = run(components=COMPS)
    assert (rep.created, rep.skipped_duplicate, rep.skipped_rejected) == (1, 2, 0)
    assert sorted(r[4] for r in rows() if r[:3] == ("component_domain", "Oracle", "Database")) == sorted([closed, "proposed"])


def _seed_human_lex():
    with session_scope() as s:
        for n in HLEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"), {"c": n})


def test_confirmed_and_human_proposals_count_as_open_duplicates():
    _seed_human_lex()
    run(components=COMPS)
    set_status("component_domain", "Oracle", "Database", "confirmed")
    svc.create_human_proposal("component_broader", "Foo Oracle", "Oracle", "Database", "r", "kim")
    rep = run(components=COMPS + [Component("Foo Oracle")])
    # Oracle(domain) confirmed, Oracle RAC x2 proposed, Foo Oracle domain is new, Foo Oracle->Oracle is the human one
    assert (rep.created, rep.skipped_duplicate) == (1, 4)
    assert row("component_domain", "Foo Oracle", "Database")["proposer_kind"] == "rule"
    assert row("component_broader", "Foo Oracle", "Oracle")["proposer_kind"] == "human"


def test_same_draft_from_two_proposers_is_stored_once():
    rep = run([RuleProposer(), RuleProposer()], components=[Component("Oracle")])
    assert (rep.created, rep.skipped_duplicate) == (1, 1)


class _Fixed:
    def __init__(self, *drafts):
        self.drafts = list(drafts)

    def propose(self, components):
        return list(self.drafts)


def _draft(domain_key, subject="Zed", **kw):
    return ProposalDraft("component_domain", subject, kw.get("value", domain_key), domain_key, "rule", {}, None, {"rule": "x"})


def test_unknown_or_inactive_domain_is_skipped_not_an_error():
    rep = run([_Fixed(_draft("Nope"), _draft("Linux"))], components=[])
    assert (rep.created, rep.skipped_unknown_domain) == (1, 1)
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active=false WHERE key='Linux'"))
    rep = run([_Fixed(_draft("Linux", subject="Other"))], components=[])
    assert (rep.created, rep.skipped_unknown_domain) == (0, 1)


def test_dry_run_reports_the_same_numbers_and_stores_nothing():
    called = []
    rep = run(components=COMPS, dry_run=True, mention_counter=lambda s, c: called.append(c) or (0, False))
    assert rep == GenerationReport(created=3, skipped_duplicate=0, skipped_rejected=0, per_domain={"Database": 3})
    assert rows() == [] and called == []
    run(components=COMPS)
    assert run(components=COMPS, dry_run=True).skipped_duplicate == 3


def test_failure_midway_rolls_everything_back():
    calls = []

    def boom(session, comp):
        calls.append(comp.canonical)
        if len(calls) == 2:
            raise RuntimeError("counter failed")
        return 0, False

    with pytest.raises(RuntimeError):
        run(components=COMPS, mention_counter=boom)
    assert len(calls) == 2 and rows() == []
    assert run(components=COMPS).created == 3  # and a clean retry works


def test_components_are_read_from_lexicon_terms_with_variants():
    with session_scope() as s:
        s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES ('Oracle Gtest', ARRAY['오라클 gtest',' ']), "
                       "('Oracle Gtest RAC', '{}')"))
    with session_scope() as s:
        comps = {c.canonical: c for c in load_components(s)}
    assert comps["Oracle Gtest"].variants == ("오라클 gtest",)
    rep_rows = None
    with session_scope() as s:
        generate_proposals(s, [RuleProposer()])
    rep_rows = [r for r in rows() if r[1].startswith("Oracle Gtest")]
    assert ("component_broader", "Oracle Gtest RAC", "Oracle Gtest", "Database", "proposed") in rep_rows
    assert len(rep_rows) == 3


# ---------------------------------------------------------------- doc_mentions

def test_doc_mentions_counts_distinct_documents_not_chunks():
    d1 = doc("Oracle failed over. " + "Oracle again. " * 3)
    with session_scope() as s:  # give that document a second matching chunk
        s.execute(text("INSERT INTO chunks (id, document_id, ordinal, text, header_context, token_count, tsv, is_active) "
                       "SELECT :nid, document_id, ordinal + 1, text, header_context, token_count, tsv, true "
                       "FROM chunks WHERE document_id = :d LIMIT 1"), {"nid": uuid.uuid4().hex, "d": d1})
        assert s.scalar(text("SELECT count(*) FROM chunks WHERE document_id = :d"), {"d": d1}) == 2
    doc("An Oracle RAC node rebooted")
    doc("MySQL only")
    with session_scope() as s:
        assert count_doc_mentions(s, Component("Oracle")) == (2, False)
        assert count_doc_mentions(s, Component("Oracle RAC")) == (1, False)
        assert count_doc_mentions(s, Component("Nothingmatches")) == (0, False)
        assert count_doc_mentions(s, Component("Nothingmatches", ("mysql",))) == (1, False)  # variants count
        assert count_doc_mentions(s, Component("   ")) == (0, False)


def test_doc_mentions_phrase_match_and_inactive_chunks_and_cap():
    for _ in range(3):
        doc("Oracle RAC is clustered")
    doc("RAC of Oracle")  # words present but not adjacent in order
    with session_scope() as s:
        assert count_doc_mentions(s, Component("Oracle RAC")) == (3, False)
        n, capped = count_doc_mentions(s, Component("Oracle"), cap=2)
        assert (n, capped) == (2, True)  # 4 matching chunks, only the first `cap`=2 are inspected
        s.execute(text("UPDATE chunks SET is_active=false"))
        assert count_doc_mentions(s, Component("Oracle")) == (0, False)


def test_generated_doc_mentions_are_stored_and_drive_the_mentions_sort():
    for _ in range(3):
        doc("RHEL patch notes")
    doc("Oracle upgrade")
    rep = run(components=[Component("Oracle"), Component("RHEL")])
    assert rep.created == 2
    assert row("component_domain", "RHEL", "Linux")["evidence"]["doc_mentions"] == 3
    assert row("component_domain", "Oracle", "Database")["evidence"]["doc_mentions"] == 1
    out = svc.list_proposals(sort="mentions")["items"]
    assert [i["subject"] for i in out] == ["RHEL", "Oracle"]
    assert [i["evidence"]["doc_mentions"] for i in out] == [3, 1]


def test_one_mention_query_per_subject_not_per_draft():
    seen = []
    run(components=[Component("Oracle"), Component("Oracle RAC")],
        mention_counter=lambda s, c: seen.append(c.canonical) or (7, True))
    assert sorted(seen) == ["Oracle", "Oracle RAC"]
    ev = row("component_broader", "Oracle RAC", "Oracle")["evidence"]
    assert (ev["doc_mentions"], ev["doc_mentions_capped"]) == (7, True)


def test_generation_lock_is_a_transaction_scoped_advisory_lock():
    # second session cannot take the generation lock while a generation transaction is open
    from sqlalchemy import func

    with session_scope() as s:
        generate_proposals(s, [RuleProposer()], components=COMPS)
        with session_scope() as other:
            got = other.scalar(select(func.pg_try_advisory_xact_lock(func.hashtext("ontology_review.generate"))))
            assert got is False
    with session_scope() as other:
        assert other.scalar(select(func.pg_try_advisory_xact_lock(func.hashtext("ontology_review.generate")))) is True


def test_case_variant_in_lexicon_does_not_resurrect_a_rejected_proposal():
    run(components=COMPS)
    set_status("component_domain", "Oracle", "Database", "rejected")
    rep = run(components=[Component("Oracle", ("oracle", "ORACLE")), Component("Oracle RAC")])
    assert (rep.created, rep.skipped_rejected, rep.skipped_duplicate) == (0, 1, 2)


def _matching_chunks(s):
    return s.execute(text("SELECT id, document_id FROM chunks WHERE tsv @@ phraseto_tsquery('simple', 'Oracle') ORDER BY id")).all()


def test_doc_mentions_is_deterministic_first_chunks_by_id_on_a_corpus_larger_than_the_cap():
    for _ in range(12):          # inserted FIRST: earlier in heap order, but later by id
        doc("Oracle in a late-id document")
    a = doc("Oracle in the early-id document")
    with session_scope() as s:
        s.execute(text("UPDATE chunks SET id = 'zz' || id"))
        s.execute(text("UPDATE chunks SET id = 'aa01' WHERE document_id = :d"), {"d": a})
        for i in range(2, 6):
            s.execute(text("INSERT INTO chunks (id, document_id, ordinal, text, header_context, token_count, tsv, is_active) "
                           "SELECT :nid, document_id, :o, text, header_context, token_count, tsv, true "
                           "FROM chunks WHERE id = 'aa01'"), {"nid": f"aa0{i}", "o": i})
        expected = len({d for _, d in _matching_chunks(s)[:5]})
        assert expected == 1   # first five chunks by id all belong to the early document
        first = count_doc_mentions(s, Component("Oracle"), cap=5)
        second = count_doc_mentions(s, Component("Oracle"), cap=5)
    assert first == second == (1, True)


def test_mention_query_looks_only_at_canonical_and_seven_variants():
    doc("the quokka appears here")
    variants = tuple(f"nomatch{i}" for i in range(7)) + ("quokka", "quokka marsupial")
    assert len(variants) == 9
    with session_scope() as s:
        assert count_doc_mentions(s, Component("Zeta", variants)) == (0, False)         # 8th/9th variants are ignored
        assert count_doc_mentions(s, Component("Zeta", variants[:6] + ("quokka",))) == (1, False)  # 7th is the last used


def test_conflicting_open_proposal_committed_between_read_and_flush_is_a_409():
    _seed_human_lex()

    def counter(session, comp):
        svc.create_human_proposal("component_domain", "Oracle", "Database", "Database", "race", "kim")
        return 0, False

    with pytest.raises(OntologyError) as ei:
        run(components=[Component("Oracle")], mention_counter=counter)
    assert ei.value.status_code == 409
    assert [r[:3] for r in rows()] == [("component_domain", "Oracle", "Database")]
    assert rows()[0][4] == "proposed" and row("component_domain", "Oracle", "Database")["proposer_kind"] == "human"
