"""LLM proposer end to end against a scratch Postgres, with FAKE clients only (no network, no credentials).

Skips without CONFLUENCE_SYNC_TEST_DATABASE_URL; the module still imports without a DB.
"""

from __future__ import annotations

import json
import os
import re

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

pytestmark = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select, text  # noqa: E402

from app.db.models import OntologyProposal  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.ontology_review import cli, factory  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.llm_proposer import LLMProposer, LLMUnavailable  # noqa: E402
from app.ontology_review.proposers import Component, RuleProposer, _rule_domains, generate_proposals, load_components  # noqa: E402
from app.settings import get_settings  # noqa: E402

LEX = ("Oracle Gllm", "Zzqx Gllm A", "Zzqx Gllm B")
P = "/v1/ontology"


class Fake:
    """Classifies every component it is sent as `domain`; records what it saw."""

    def __init__(self, domain="Storage", conf=0.6, reason=None, exc=None):
        self.domain, self.conf, self.reason, self.exc = domain, conf, reason, exc
        self.seen: list[str] = []
        self.calls = 0
        self.model_id = "fake-model"

    def complete(self, system, user, *, temperature, max_tokens):
        self.calls += 1
        if self.exc:
            raise self.exc
        m = re.search(r"^BEGIN_DATA\n(.*)\nEND_DATA$", user, re.S | re.M)
        names = [c["component"] for c in json.loads(m.group(1))]
        self.seen += names
        items = []
        for n in names:
            it = {"component": n, "domain": self.domain, "confidence": self.conf}
            if self.reason:
                it["reason"] = self.reason
            items.append(it)
        return json.dumps(items, ensure_ascii=False)


def llm(fake, **kw):
    kw.setdefault("max_calls", 5)
    kw.setdefault("batch_size", 20)
    return LLMProposer(fake, model_id="fake-model", prompt_version="v1", **kw)


@pytest.fixture(autouse=True)
def clean():
    def _c():
        with session_scope() as s:
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts, ontology_llm_asks CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical = ANY(:n)"), {"n": list(LEX)})
            s.execute(text("UPDATE ontology_domains SET active = true"))

    _c()
    yield
    _c()


COMPS = [Component("Oracle Gllm"), Component("Zzqx Gllm A"), Component("Zzqx Gllm B", ("zqb",))]


def run(proposers, **kw):
    kw.setdefault("components", COMPS)
    with session_scope() as s:
        return generate_proposals(s, proposers, **kw)


def rows():
    with session_scope() as s:
        return [(p.kind, p.subject, p.value, p.domain_key, p.status, p.proposer_kind, p.confidence,
                 p.proposer_detail, p.evidence, p.fingerprint)
                for p in s.scalars(select(OntologyProposal).order_by(OntologyProposal.subject, OntologyProposal.value))]


# ------------------------------------------------------------------ generate_proposals

def test_llm_proposals_stored_with_exact_fields_and_rule_covered_not_sent():
    f = Fake("Storage", 0.6, reason="looks like storage")
    rep = run([RuleProposer(), llm(f)])
    assert f.seen == ["Zzqx Gllm A", "Zzqx Gllm B"]  # Oracle Gllm is covered by the rules: never sent
    assert rep.created == 3 and rep.per_domain == {"Database": 1, "Storage": 2}
    assert rep.llm is not None and rep.llm["calls"] == 1 and rep.llm["proposed"] == 2
    got = {r[1]: r for r in rows()}
    assert got["Oracle Gllm"][5] == "rule" and got["Oracle Gllm"][2] == "Database"
    for name in ("Zzqx Gllm A", "Zzqx Gllm B"):
        kind, subj, value, dom, status, pk, conf, detail, ev, fp = got[name]
        assert (kind, value, dom, status, pk, conf) == ("component_domain", "Storage", "Storage", "proposed", "llm", 0.6)
        assert detail == {"model": "fake-model", "prompt_version": "v1"}
        assert ev["rule"] == "llm_domain_classification" and ev["model"] == "fake-model"
        assert ev["prompt_version"] == "v1" and ev["reason"] == "looks like storage"
        assert ev["doc_mentions"] == 0 and ev["doc_mentions_capped"] is False
        assert len(fp) == 64


def test_second_run_is_idempotent_and_does_not_call_the_llm_again():
    f = Fake()
    run([RuleProposer(), llm(f)])
    f2 = Fake()
    rep = run([RuleProposer(), llm(f2)])
    assert f2.calls == 0 and f2.seen == []  # subjects with an open domain proposal are not asked again
    assert rep.created == 0 and rep.llm["calls"] == 0 and rep.llm["excluded"] == 2
    assert len(rows()) == 3


def test_rejected_llm_proposal_is_not_reproposed_even_with_new_confidence_reason_model():
    run([llm(Fake("Storage", 0.6, reason="r1"))], components=[Component("Zzqx Gllm A")])
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status='rejected'"))
    f = Fake("Storage", 0.95, reason="totally different reason")
    p = LLMProposer(f, max_calls=5, batch_size=20, model_id="another-model", prompt_version="v2")
    rep = run([p], components=[Component("Zzqx Gllm A")])
    assert f.calls == 1  # a new prompt_version asks again (a rejected subject is NOT re-asked under the same one) ...
    assert rep.created == 0 and rep.skipped_rejected == 1  # ... but the same suggestion is blocked
    assert [r[4] for r in rows()] == ["rejected"]
    # a DIFFERENT domain for the same subject is a new suggestion (it was already asked: needs retry_llm)
    rep = run([llm(Fake("Network", 0.5))], components=[Component("Zzqx Gllm A")], retry_llm=True)
    assert rep.created == 1 and sorted((r[2], r[4]) for r in rows()) == [("Network", "proposed"), ("Storage", "rejected")]


def test_open_duplicate_between_proposers_is_skipped():
    f1, f2 = Fake(), Fake()
    rep = run([llm(f1), llm(f2)], components=[Component("Zzqx Gllm A")])
    assert rep.created == 1 and rep.skipped_duplicate == 1 and len(rows()) == 1


def test_human_open_proposal_for_subject_means_no_llm_call():
    with session_scope() as s:
        s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES ('Zzqx Gllm A', '{}') ON CONFLICT DO NOTHING"))
    try:
        _human_open_proposal_body()
    finally:
        with session_scope() as s:
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical = 'Zzqx Gllm A'"))


def _human_open_proposal_body():
    svc.create_human_proposal("component_domain", "Zzqx Gllm A", "Network", "Network", "r", "human")
    f = Fake()
    rep = run([llm(f)], components=[Component("Zzqx Gllm A")])
    assert f.calls == 0 and rep.created == 0
    assert [(r[2], r[5]) for r in rows()] == [("Network", "human")]


def test_dry_run_makes_no_llm_calls_and_stores_nothing():
    f = Fake()
    rep = run([RuleProposer(), llm(f)], dry_run=True)
    assert f.calls == 0
    assert rep.created == 1 and rep.per_domain == {"Database": 1}  # rule proposals only
    assert rep.llm == {"skipped_dry_run": True}
    assert rows() == []


def test_unavailable_llm_does_not_affect_rule_proposals():
    f = Fake(exc=LLMUnavailable("no credits"))
    rep = run([RuleProposer(), llm(f)])
    assert rep.created == 1 and rep.per_domain == {"Database": 1}
    assert rep.llm["unavailable"] is True and rep.llm["calls"] == 1 and rep.llm["proposed"] == 0
    assert [(r[1], r[5]) for r in rows()] == [("Oracle Gllm", "rule")]


def test_garbage_reply_is_counted_and_rules_still_stored():
    class Garbage(Fake):
        def complete(self, *a, **k):
            self.calls += 1
            return "I'm sorry, I cannot help."

    rep = run([RuleProposer(), llm(Garbage())])
    assert rep.created == 1 and rep.llm["batches_failed"] == 1 and rep.llm["proposed"] == 0


def test_llm_suggesting_inactive_domain_is_counted_as_unknown_domain():
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active = false WHERE key = 'Storage'"))
    rep = run([llm(Fake("Storage"))], components=[Component("Zzqx Gllm A")])
    assert rep.created == 0 and rep.skipped_unknown_domain == 1 and rows() == []


def test_truncation_reported_through_generate():
    f = Fake()
    names = [Component(f"Zzqx Gllm {c}") for c in "ABC"]
    rep = run([llm(f, max_calls=1, batch_size=1)], components=names)
    assert f.calls == 1 and rep.created == 1 and rep.llm["truncated"] is True


def test_rule_only_report_has_no_llm_section():
    rep = run([RuleProposer()])
    assert rep.llm is None


# ------------------------------------------------------------------ API and CLI wiring

@pytest.fixture()
def wiring(monkeypatch):
    from app.db import session as db_session
    from app.main import app

    fake = Fake("Storage", 0.7)
    monkeypatch.setattr(factory, "build_llm_client", lambda s: fake)

    def make(llm_enabled=True):
        monkeypatch.setenv("AUTH_MODE", "off")
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true")
        monkeypatch.setenv("ONTOLOGY_LLM_ENABLED", "true" if llm_enabled else "false")
        monkeypatch.setenv("ONTOLOGY_LLM_MAX_CALLS", "3")
        monkeypatch.setenv("ONTOLOGY_LLM_BATCH_SIZE", "7")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        with session_scope() as s:
            for n in LEX:
                s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                          {"c": n})
        return TestClient(app)

    yield fake, make
    monkeypatch.undo()
    get_settings.cache_clear()


def _expected_unclassified():
    with session_scope() as s:
        comps = load_components(s)
    return sorted(c.canonical for c in comps if not _rule_domains(c)), sum(1 for c in comps if _rule_domains(c))


def test_api_generate_default_follows_flag_and_llm_param(wiring):
    fake, make = wiring
    c = make()
    unclassified, _ = _expected_unclassified()
    r = c.post(f"{P}/generate", params={"dry_run": "true"})
    assert r.status_code == 200 and fake.calls == 0 and r.json()["llm"] == {"skipped_dry_run": True}
    r = c.post(f"{P}/generate", params={"llm": "false"})
    assert r.status_code == 200 and "llm" not in r.json() and fake.calls == 0
    assert all(x[5] == "rule" for x in rows())
    r = c.post(f"{P}/generate")
    j = r.json()
    assert r.status_code == 200 and fake.calls >= 1 and j["llm"]["proposed"] == len(unclassified)
    assert sorted(fake.seen) == unclassified
    assert j["per_domain"]["Storage"] == len(unclassified) and j["llm"]["unavailable"] is False
    assert {x[1] for x in rows() if x[5] == "llm"} == set(unclassified)
    assert c.post(f"{P}/generate", params={"llm": "maybe"}).status_code == 422


def test_api_flag_off_is_master_switch(wiring):
    fake, make = wiring
    c = make(llm_enabled=False)
    for q in ({}, {"llm": "true"}):
        r = c.post(f"{P}/generate", params=q)
        assert r.status_code == 200 and "llm" not in r.json()
    assert fake.calls == 0 and all(x[5] == "rule" for x in rows())


def test_api_unavailable_returns_200_with_rule_proposals(wiring):
    fake, make = wiring
    fake.exc = LLMUnavailable("no key")
    c = make()
    r = c.post(f"{P}/generate")
    assert r.status_code == 200 and r.json()["llm"]["unavailable"] is True and r.json()["created"] >= 1


def test_cli_flags(wiring, capsys):
    fake, make = wiring
    make()
    assert cli.main(["generate", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert fake.calls == 0 and "llm:" not in out and "created=1" in out
    assert cli.main(["generate", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert fake.calls == 0 and "llm: skipped_dry_run=True" in out
    assert cli.main(["generate"]) == 0
    out = capsys.readouterr().out
    assert fake.calls >= 1 and "llm: " in out and "unavailable=False" in out and "proposed=2" in out
    calls = fake.calls
    assert cli.main(["generate", "--llm"]) == 0
    assert fake.calls == calls  # nothing new to ask


def test_cli_llm_flag_cannot_enable_a_disabled_feature(wiring, capsys):
    fake, make = wiring
    make(llm_enabled=False)
    assert cli.main(["generate", "--llm"]) == 0
    assert fake.calls == 0 and "llm:" not in capsys.readouterr().out
