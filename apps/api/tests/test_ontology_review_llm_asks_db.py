"""Asked-record, restructured generate (no DB lock during LLM calls), retry flags. Scratch Postgres, FAKE clients only."""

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
from sqlalchemy.exc import IntegrityError  # noqa: E402

from app.db.models import OntologyLlmAsk, OntologyProposal  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.ontology_review import cli, factory  # noqa: E402
from app.ontology_review.llm_proposer import LLMProposer, LLMUnavailable  # noqa: E402
from app.ontology_review.proposers import Component, RuleProposer, generate_proposals  # noqa: E402
from app.settings import get_settings  # noqa: E402

P = "/v1/ontology"
PFX = "Zzask"


class Fake:
    def __init__(self, domain="Storage", conf=0.6, script=None):
        self.domain, self.conf, self.script = domain, conf, script
        self.seen: list[str] = []
        self.calls = 0
        self.on_call = None
        self.model_id = "fake-model"

    def complete(self, system, user, *, temperature, max_tokens):
        self.calls += 1
        if self.on_call:
            self.on_call()
        if self.script:
            r = self.script[min(self.calls - 1, len(self.script) - 1)]
            if isinstance(r, Exception):
                raise r
            if isinstance(r, str):
                return r
        m = re.search(r"^BEGIN_DATA\n(.*)\nEND_DATA$", user, re.S | re.M)
        names = [c["component"] for c in json.loads(m.group(1))]
        self.seen += names
        return json.dumps([{"component": n, "domain": self.domain, "confidence": self.conf} for n in names])


def llm(f, **kw):
    kw.setdefault("max_calls", 10)
    kw.setdefault("batch_size", 20)
    kw.setdefault("prompt_version", "v1")
    return LLMProposer(f, model_id="fake-model", **kw)


@pytest.fixture(autouse=True)
def clean():
    def _c():
        with session_scope() as s:
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts, "
                           "ontology_llm_asks CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical LIKE :p"), {"p": PFX + "%"})
            s.execute(text("UPDATE ontology_domains SET active = true"))

    _c()
    yield
    _c()


def cs(n):
    return [Component(f"{PFX} {i:03d}") for i in range(n)]


def run(proposers, comps, **kw):
    with session_scope() as s:
        return generate_proposals(s, proposers, components=comps, **kw)


def asks():
    with session_scope() as s:
        return {(a.subject, a.prompt_version): (a.outcome, a.model) for a in s.scalars(select(OntologyLlmAsk))}


def reject_all():
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status='rejected'"))


# ------------------------------------------------------------------ table

def test_table_check_and_primary_key():
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(OntologyLlmAsk(subject="x", prompt_version="v", model="m", outcome="weird"))
    with session_scope() as s:
        s.add(OntologyLlmAsk(subject="x", prompt_version="v", model="m", outcome="null"))
    with pytest.raises(IntegrityError):
        with session_scope() as s:
            s.add(OntologyLlmAsk(subject="x", prompt_version="v", model="m2", outcome="proposed"))
    with session_scope() as s:  # same subject, other prompt_version: allowed
        s.add(OntologyLlmAsk(subject="x", prompt_version="v2", model="m", outcome="null"))


# ------------------------------------------------------------------ reviewer scenario

def test_47_components_all_rejected_second_run_makes_zero_calls():
    comps = cs(47)
    f = Fake()
    rep = run([llm(f, batch_size=20)], comps)
    assert f.calls == 3 and rep.created == 47
    assert rep.llm["skipped_already_asked"] == 0 and len(asks()) == 47
    assert all(v[0] == "proposed" for v in asks().values())
    reject_all()
    f2 = Fake()
    rep = run([llm(f2, batch_size=20)], comps)
    assert f2.calls == 0 and rep.created == 0
    assert rep.llm["skipped_already_asked"] == 47 and rep.llm["calls"] == 0


def test_null_answers_recorded_and_not_asked_again():
    comps = cs(5)
    f = Fake(domain=None)
    f.complete  # noqa: B018
    rep = run([llm(f)], comps)
    assert rep.created == 0 and {v[0] for v in asks().values()} == {"null"} and len(asks()) == 5
    f2 = Fake(domain=None)
    run([llm(f2)], comps)
    assert f2.calls == 0


def test_starvation_first_batch_null_then_later_names_reached():
    comps = cs(60)  # batch 20, max_calls 1: run1 asks 0..19 (all null), run2 20..39, run3 40..59
    seen = []
    for _ in range(3):
        f = Fake(domain=None)
        rep = run([llm(f, max_calls=1)], comps)
        seen += f.seen
        assert f.calls == 1
    assert seen == [c.canonical for c in comps]
    f = Fake(domain=None)
    rep = run([llm(f, max_calls=1)], comps)
    assert f.calls == 0 and rep.llm["skipped_already_asked"] == 60 and rep.llm["truncated"] is False


def test_failed_and_unavailable_batches_not_recorded_and_retried():
    comps = cs(4)
    f = Fake(script=["garbage", LLMUnavailable("x")])
    rep = run([llm(f, batch_size=2)], comps)
    assert asks() == {} and rep.llm["batches_failed"] == 1 and rep.llm["unavailable"] is True
    f2 = Fake()
    rep = run([llm(f2, batch_size=2)], comps)
    assert f2.calls == 2 and len(asks()) == 4 and rep.created == 4


def test_partially_answered_batch_records_only_answered_subjects():
    comps = cs(2)
    only_first = json.dumps([{"component": comps[0].canonical, "domain": "Storage", "confidence": 0.5}])
    f = Fake(script=[only_first])
    run([llm(f)], comps)
    assert set(a[0] for a in asks()) == {comps[0].canonical}


def test_dry_run_writes_no_asks_and_makes_no_calls():
    f = Fake()
    rep = run([RuleProposer(), llm(f)], cs(5), dry_run=True)
    assert f.calls == 0 and asks() == {} and rep.llm == {"skipped_dry_run": True}


def test_retry_llm_ignores_asked_records():
    comps = cs(3)
    run([llm(Fake(domain=None))], comps)
    f = Fake(domain=None)
    run([llm(f)], comps)
    assert f.calls == 0
    f = Fake(domain=None)
    rep = run([llm(f)], comps, retry_llm=True)
    assert f.calls == 1 and f.seen == [c.canonical for c in comps] and rep.llm["skipped_already_asked"] == 0


def test_retry_does_not_ask_subjects_with_open_proposals():
    comps = cs(2)
    run([llm(Fake())], comps)
    f = Fake()
    rep = run([llm(f)], comps, retry_llm=True)
    assert f.calls == 0 and rep.llm["excluded"] == 2


def test_prompt_version_bump_asks_again_and_keeps_both_rows():
    comps = cs(3)
    run([llm(Fake(domain=None), prompt_version="v1")], comps)
    f = Fake(domain=None)
    run([llm(f, prompt_version="v2")], comps)
    assert f.calls == 1
    assert {k[1] for k in asks()} == {"v1", "v2"} and len(asks()) == 6


def test_upsert_is_idempotent_and_updates_model_and_outcome():
    comps = cs(2)
    run([llm(Fake(domain=None))], comps)
    assert {v for v in asks().values()} == {("null", "fake-model")}
    f = Fake(domain="Network")
    p = LLMProposer(f, max_calls=5, batch_size=20, model_id="other-model", prompt_version="v1")
    run([p], comps, retry_llm=True)
    run([p], comps, retry_llm=True)  # again: still exactly one row per subject
    assert {v for v in asks().values()} == {("proposed", "other-model")} and len(asks()) == 2


def test_asks_roll_back_with_the_transaction():
    comps = cs(2)
    with pytest.raises(RuntimeError):
        with session_scope() as s:
            generate_proposals(s, [llm(Fake())], components=comps)
            raise RuntimeError("caller aborts")
    assert asks() == {}


# ------------------------------------------------------------------ no DB lock / connection during the LLM call

def test_advisory_lock_is_not_held_while_the_llm_is_called():
    probe = {}

    def check():
        with session_scope() as s2:  # another connection tries the SAME lock the write phase uses
            got = s2.execute(text("SELECT pg_try_advisory_xact_lock(hashtext('ontology_review.generate'))")).scalar()
        probe.setdefault("got", []).append(got)

    f = Fake()
    f.on_call = check
    rep = run([llm(f)], cs(3))
    assert probe["got"] == [True] and rep.created == 3


def test_no_open_transaction_from_the_calling_session_during_the_llm_call():
    probe = {}

    def check():
        with session_scope() as s2:
            n = s2.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'")).scalar()
        probe["idle_tx"] = n

    f = Fake()
    f.on_call = check
    run([llm(f)], cs(3))
    assert probe["idle_tx"] == 0


def test_race_with_concurrent_run_during_llm_phase_is_a_duplicate_not_an_error():
    comps = cs(1)

    def interfere():
        with session_scope() as s2:
            s2.add(OntologyProposal(kind="component_domain", subject=comps[0].canonical, value="Storage",
                                    domain_key="Storage", proposer_kind="human", proposer_detail={}, confidence=None,
                                    evidence={}, fingerprint="f" * 64))

    f = Fake()
    f.on_call = interfere
    rep = run([llm(f)], comps)
    assert rep.created == 0 and rep.skipped_duplicate == 1
    with session_scope() as s:
        assert s.scalar(select(text("count(*)")).select_from(OntologyProposal)) == 1


def test_rule_only_path_unchanged_and_report_has_no_llm():
    rep = run([RuleProposer()], [Component("Oracle " + PFX)])
    assert rep.llm is None and rep.created == 1


# ------------------------------------------------------------------ API / CLI

@pytest.fixture()
def wiring(monkeypatch):
    from app.db import session as db_session
    from app.main import app

    fake = Fake(domain=None)
    monkeypatch.setattr(factory, "build_llm_client", lambda s: fake)

    def make():
        monkeypatch.setenv("AUTH_MODE", "off")
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true")
        monkeypatch.setenv("ONTOLOGY_LLM_ENABLED", "true")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        with session_scope() as s:
            for c in cs(3):
                s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                          {"c": c.canonical})
        return TestClient(app)

    yield fake, make
    monkeypatch.undo()
    get_settings.cache_clear()


def _lex_only_fake_calls(fake):
    return fake.calls


def test_api_retry_llm(wiring):
    fake, make = wiring
    c = make()
    r = c.post(f"{P}/generate")
    assert r.status_code == 200 and fake.calls == 1
    r = c.post(f"{P}/generate")
    assert fake.calls == 1 and r.json()["llm"]["skipped_already_asked"] >= 3
    r = c.post(f"{P}/generate", params={"retry_llm": "true"})
    assert r.status_code == 200 and fake.calls == 2 and r.json()["llm"]["skipped_already_asked"] == 0
    assert c.post(f"{P}/generate", params={"retry_llm": "maybe"}).status_code == 422
    r = c.post(f"{P}/generate", params={"retry_llm": "true", "dry_run": "true"})
    assert fake.calls == 2 and r.json()["llm"] == {"skipped_dry_run": True}


def test_cli_retry_llm(wiring, capsys):
    fake, make = wiring
    make()
    assert cli.main(["generate"]) == 0
    assert fake.calls == 1
    capsys.readouterr()
    assert cli.main(["generate"]) == 0
    assert fake.calls == 1 and "skipped_already_asked=" in capsys.readouterr().out
    assert cli.main(["generate", "--retry-llm"]) == 0
    assert fake.calls == 2
