"""LLM broader proposer end to end against a scratch Postgres, with FAKE clients only (no network, no credentials).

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

from app.db.models import OntologyLlmAsk, OntologyProposal  # noqa: E402
from app.db.session import session_scope  # noqa: E402
from app.ontology_review import cli, factory  # noqa: E402
from app.ontology_review import service as svc  # noqa: E402
from app.ontology_review.llm_broader import LLMBroaderProposer  # noqa: E402
from app.ontology_review.llm_proposer import LLMProposer, LLMUnavailable  # noqa: E402
from app.ontology_review.proposers import Component, RuleProposer, generate_proposals  # noqa: E402
from app.ontology_review.service import fingerprint  # noqa: E402
from app.settings import get_settings  # noqa: E402

P = "/v1/ontology"
PFX = "Zzbr"
DBN = [f"{PFX} Oracle", f"{PFX} Oracle RAC", f"{PFX} MySQL"]
STN = [f"{PFX} NetApp", f"{PFX} NetApp Cluster"]
LEX = DBN + STN + [f"{PFX} Pending"]


class Fake:
    """Handles both prompt shapes: a JSON list (domain stage -> 'Storage') and a JSON object (broader stage ->
    `pick(component, candidates, domain)`)."""

    def __init__(self, pick=None, conf=0.7, exc=None):
        self.pick = pick or (lambda comp, cands, dom: None)
        self.conf, self.exc = conf, exc
        self.broader_calls = 0
        self.domain_calls = 0
        self.broader_prompts: list[dict] = []
        self.on_call = None
        self.model_id = "fake-model"

    @property
    def calls(self):
        return self.broader_calls + self.domain_calls

    def complete(self, system, user, *, temperature, max_tokens):
        if self.on_call:
            self.on_call()
        d = json.loads(re.search(r"^BEGIN_DATA\n(.*)\nEND_DATA$", user, re.S | re.M).group(1))
        if isinstance(d, list):
            self.domain_calls += 1
            if self.exc:
                raise self.exc
            return json.dumps([{"component": c["component"], "domain": "Storage", "confidence": 0.5} for c in d])
        self.broader_calls += 1
        self.broader_prompts.append(d)
        if self.exc:
            raise self.exc
        cands = [c["name"] for c in d["candidates"]]
        return json.dumps([{"component": c["component"], "parent": self.pick(c["component"], cands, d["domain"]),
                            "confidence": self.conf} for c in d["components"]])


def comps(*names):
    return [Component(n) for n in names]


def broader(f, **kw):
    kw.setdefault("max_calls", 10)
    kw.setdefault("batch_size", 20)
    return LLMBroaderProposer(f, model_id="fake-model", **kw)


def domain_llm(f, **kw):
    kw.setdefault("max_calls", 10)
    kw.setdefault("batch_size", 20)
    return LLMProposer(f, model_id="fake-model", prompt_version="ontology-domain-v1", **kw)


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


def confirm(kind, subject, value, domain, proposer="human", status="confirmed"):
    with session_scope() as s:
        s.add(OntologyProposal(kind=kind, subject=subject, value=value, domain_key=domain, status=status,
                               proposer_kind=proposer, proposer_detail={}, evidence={},
                               fingerprint=fingerprint(kind, subject, value, {"seed": status})))


def confirm_domains():
    for n in DBN:
        confirm("component_domain", n, "Database", "Database")
    for n in STN:
        confirm("component_domain", n, "Storage", "Storage")
    confirm("component_domain", f"{PFX} Pending", "Database", "Database", status="proposed")


def run(proposers, components=None, **kw):
    components = comps(*LEX) if components is None else components
    with session_scope() as s:
        return generate_proposals(s, proposers, components=components, **kw)


def rows(kind="component_broader"):
    with session_scope() as s:
        return [(p.subject, p.value, p.domain_key, p.status, p.proposer_kind, p.confidence, p.proposer_detail,
                 p.evidence, p.fingerprint)
                for p in s.scalars(select(OntologyProposal).where(OntologyProposal.kind == kind)
                                   .order_by(OntologyProposal.subject, OntologyProposal.value))]


def asks():
    with session_scope() as s:
        return {(a.subject, a.prompt_version): (a.model, a.outcome) for a in s.scalars(select(OntologyLlmAsk))}


def parent_rac(comp, cands, dom):
    return {f"{PFX} Oracle RAC": f"{PFX} Oracle", f"{PFX} NetApp Cluster": f"{PFX} NetApp"}.get(comp)


# ------------------------------------------------------------------ end to end

def test_only_confirmed_domain_subjects_are_asked_with_same_domain_candidates_and_exact_rows():
    confirm_domains()
    f = Fake(parent_rac, conf=0.75)
    rep = run([broader(f)])
    assert f.broader_calls == 2
    by_dom = {d["domain"]: d for d in f.broader_prompts}
    assert sorted(c["component"] for c in by_dom["Database"]["components"]) == sorted(DBN)
    assert sorted(c["name"] for c in by_dom["Database"]["candidates"]) == sorted(DBN)
    assert sorted(c["name"] for c in by_dom["Storage"]["candidates"]) == sorted(STN)
    assert f"{PFX} Pending" not in json.dumps(f.broader_prompts)  # an unconfirmed domain is never asked
    assert rep.created == 2 and rep.per_domain == {"Database": 1, "Storage": 1}
    got = {r[0]: r for r in rows()}
    subj, value, dom, status, pk, conf, detail, ev, fp = got[f"{PFX} Oracle RAC"]
    assert (value, dom, status, pk, conf) == (f"{PFX} Oracle", "Database", "proposed", "llm", 0.75)
    assert detail == {"model": "fake-model", "prompt_version": "broader-v1"}
    assert ev["rule"] == "llm_broader_selection" and ev["model"] == "fake-model" and ev["doc_mentions"] == 0
    assert fp == fingerprint("component_broader", subj, value, {"rule": "llm_broader_selection"})
    assert rep.llm["broader"]["calls"] == 2 and rep.llm["broader"]["proposed"] == 2 and rep.llm["broader"]["null"] == 3


def test_asked_record_is_per_subject_and_domain_and_second_run_makes_no_calls():
    confirm_domains()
    run([broader(Fake(parent_rac))])
    a = asks()
    assert set(a) == {(n, "broader-v1:Database") for n in DBN} | {(n, "broader-v1:Storage") for n in STN}
    assert a[(f"{PFX} Oracle RAC", "broader-v1:Database")] == ("fake-model", "proposed")
    assert a[(f"{PFX} MySQL", "broader-v1:Database")] == ("fake-model", "null")
    f2 = Fake(parent_rac)
    rep = run([broader(f2)])
    assert f2.calls == 0 and rep.created == 0 and rep.llm["broader"]["calls"] == 0
    assert rep.llm["broader"]["skipped_already_asked"] == 3  # the 3 without an open broader proposal


def test_component_confirmed_in_two_domains_is_asked_once_per_domain():
    for n in DBN:
        confirm("component_domain", n, "Database", "Database")
    confirm("component_domain", f"{PFX} Oracle", "Storage", "Storage")
    confirm("component_domain", f"{PFX} NetApp", "Storage", "Storage")
    run([broader(Fake())])
    a = asks()
    assert (f"{PFX} Oracle", "broader-v1:Database") in a and (f"{PFX} Oracle", "broader-v1:Storage") in a
    # a second run asks nothing: both (subject, domain) pairs are recorded
    f = Fake()
    run([broader(f)])
    assert f.calls == 0


def test_retry_flag_asks_again_and_outcome_is_upserted():
    confirm_domains()
    run([broader(Fake())])  # everything answered null
    assert {o for _, o in asks().values()} == {"null"}
    f = Fake(parent_rac)
    rep = run([broader(f)], retry_llm=True)
    assert f.broader_calls == 2 and rep.created == 2
    assert asks()[(f"{PFX} Oracle RAC", "broader-v1:Database")][1] == "proposed"


def test_subject_with_an_open_broader_proposal_is_not_asked():
    confirm_domains()
    with session_scope() as s:
        for n in (f"{PFX} Oracle RAC", f"{PFX} Oracle"):
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"), {"c": n})
    svc.create_human_proposal("component_broader", f"{PFX} Oracle RAC", f"{PFX} Oracle", "Database", "r", "human")
    f = Fake(parent_rac)
    rep = run([broader(f)])
    asked = [c["component"] for d in f.broader_prompts for c in d["components"]]
    assert f"{PFX} Oracle RAC" not in asked and rep.llm["broader"]["excluded"] == 1
    # ... and a CONFIRMED broader proposal counts as open too
    confirm("component_broader", f"{PFX} NetApp Cluster", f"{PFX} Other", "Storage")
    f2 = Fake(parent_rac)
    run([broader(f2)], retry_llm=True)
    assert f"{PFX} NetApp Cluster" not in [c["component"] for d in f2.broader_prompts for c in d["components"]]


def test_domains_with_fewer_than_two_confirmed_components_and_missing_lexicon_entries_are_not_asked():
    confirm("component_domain", f"{PFX} Oracle", "Database", "Database")
    confirm("component_domain", f"{PFX} NetApp", "Storage", "Storage")
    confirm("component_domain", "Zzbr Ghost", "Storage", "Storage")  # confirmed but no longer in the lexicon
    f = Fake()
    rep = run([broader(f)])
    assert f.calls == 0 and rep.llm["broader"]["skipped_small_domain"] == 2
    assert rep.llm["broader"]["skipped_not_in_lexicon"] == 1


def test_dry_run_makes_no_calls_and_writes_nothing():
    confirm_domains()
    f = Fake(parent_rac)
    rep = run([RuleProposer(), broader(f)], dry_run=True)
    assert f.calls == 0 and rep.llm == {"skipped_dry_run": True}
    assert rows() == [] and asks() == {}


def test_no_db_lock_and_no_open_transaction_while_the_llm_is_called():
    confirm_domains()
    probe = {"lock": [], "idle": []}

    def check():
        with session_scope() as s2:
            probe["lock"].append(s2.execute(text(
                "SELECT pg_try_advisory_xact_lock(hashtext('ontology_review.generate'))")).scalar())
        with session_scope() as s3:
            probe["idle"].append(s3.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'")).scalar())

    f = Fake(parent_rac)
    f.on_call = check
    run([broader(f)])
    assert probe["lock"] == [True, True] and probe["idle"] == [0, 0]


def test_open_duplicate_and_rejected_fingerprint_are_skipped():
    confirm_domains()
    # a rule proposal for the subject is created first in the same run: the LLM stage does not even ask about it
    rep = run([RuleProposer(), broader(Fake(parent_rac))])
    rule_rows = [r for r in rows() if r[4] == "rule"]
    assert {(r[0], r[1]) for r in rule_rows} >= {(f"{PFX} Oracle RAC", f"{PFX} Oracle")}
    assert rep.llm["broader"]["excluded_same_run"] >= 1
    assert [r for r in rows() if r[4] == "llm" and r[0] == f"{PFX} Oracle RAC"] == []
    # a rejected LLM proposal with the same fingerprint is not revived (even after a retry with other confidence)
    with session_scope() as s:
        s.execute(text("TRUNCATE ontology_llm_asks"))
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_verdicts"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
        s.execute(text("DELETE FROM ontology_proposals WHERE kind='component_broader'"))
    run([broader(Fake(parent_rac))])
    with session_scope() as s:
        s.execute(text("UPDATE ontology_proposals SET status='rejected' WHERE kind='component_broader'"))
        s.execute(text("TRUNCATE ontology_llm_asks"))
    f = Fake(parent_rac, conf=0.99)
    rep = run([broader(f)], retry_llm=True)
    assert f.broader_calls == 2 and rep.created == 0 and rep.skipped_rejected == 2


def test_llm_choice_that_would_close_a_confirmed_cycle_is_not_proposed():
    confirm_domains()
    confirm("component_broader", f"{PFX} Oracle RAC", f"{PFX} Oracle", "Database")  # confirmed: RAC under Oracle
    f = Fake(lambda comp, cands, dom: f"{PFX} Oracle RAC" if comp == f"{PFX} Oracle" else None)
    rep = run([broader(f)])
    assert rep.llm["broader"]["skipped_cycle"] == 1
    assert [r for r in rows() if r[4] == "llm"] == []
    assert asks()[(f"{PFX} Oracle", "broader-v1:Database")][1] == "discarded"


def test_inactive_domain_is_counted_as_unknown_domain():
    confirm_domains()
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active = false WHERE key = 'Storage'"))
    rep = run([broader(Fake(parent_rac))])
    assert rep.skipped_unknown_domain == 1 and rep.created == 1


# ------------------------------------------------------------------ shared budget across the two LLM stages

def test_max_calls_is_shared_between_domain_and_broader_stages():
    confirm_domains()
    f = Fake(parent_rac)
    unclassified = [Component("Zzqx Br Alpha"), Component("Zzqx Br Beta")]
    # domain stage: 2 unclassified comps, batch 1 => would need 2 calls; cap total at 3 => broader gets what is left
    rep = run([domain_llm(f, batch_size=1, max_calls=3), broader(f, max_calls=3, batch_size=1)],
              components=comps(*LEX) + unclassified)
    assert f.domain_calls == 2 and f.broader_calls == 1 and f.calls == 3
    assert rep.llm["calls"] == 2 and rep.llm["broader"]["calls"] == 1 and rep.llm["broader"]["truncated"] is True


def test_exhausted_budget_leaves_the_broader_stage_without_calls_and_unrecorded():
    confirm_domains()
    f = Fake(parent_rac)
    rep = run([domain_llm(f, max_calls=1, batch_size=1), broader(f, max_calls=1)],
              components=comps(*LEX) + [Component("Zzqx Br Alpha")])
    assert f.domain_calls == 1 and f.broader_calls == 0
    assert rep.llm["broader"]["calls"] == 0 and rep.llm["broader"]["truncated"] is True
    assert [k for k in asks() if "broader-v1" in k[1]] == []


def test_domain_stage_unavailable_stops_the_broader_stage_too():
    confirm_domains()
    f = Fake(parent_rac, exc=LLMUnavailable("no credit"))
    rep = run([domain_llm(f, max_calls=5), broader(f, max_calls=5)], components=comps(*LEX) + [Component("Zzqx Br Alpha")])
    assert f.broader_calls == 0 and rep.llm["unavailable"] is True and rep.llm["broader"]["unavailable"] is True


def test_broader_failures_never_affect_rule_proposals_and_are_not_recorded():
    confirm_domains()
    f = Fake(exc=LLMUnavailable("no credit"))
    rep = run([RuleProposer(), broader(f)])
    assert rep.llm["broader"]["unavailable"] is True and asks() == {}
    assert any(r[4] == "rule" for r in rows())


# ------------------------------------------------------------------ alias-aware rule through generate (spec 14.3)

def test_alias_proposal_is_stored_with_matched_alias_and_a_pre_alias_fingerprint():
    # the candidate's alias 'zzbrora' is a whole token of the subject
    cs = [Component("Zzbr Oracle", ("zzbrora",)), Component("Zzbr Zzbrora Node", ("DBMS",))]
    rep = run([RuleProposer()], components=cs)
    (b,) = [r for r in rows() if r[0] == "Zzbr Zzbrora Node"]
    assert (b[1], b[2], b[4]) == ("Zzbr Oracle", "Database", "rule")
    assert b[7]["matched_alias"] == "zzbrora" and b[7]["contained"] == "Zzbr Oracle"
    old = {"rule": "name_containment", "contained": "Zzbr Oracle", "primary_domain": "Database"}
    assert b[8] == fingerprint("component_broader", "Zzbr Zzbrora Node", "Zzbr Oracle", old)
    assert rep.created >= 1


def test_rejected_name_containment_proposal_from_before_the_alias_rule_stays_rejected():
    old = {"rule": "name_containment", "contained": "Zzbr Oracle", "primary_domain": "Database"}
    with session_scope() as s:
        s.add(OntologyProposal(kind="component_broader", subject="Zzbr Oracle RAC", value="Zzbr Oracle",
                               domain_key="Database", status="rejected", proposer_kind="rule",
                               proposer_detail={"rule": "name_containment"}, evidence=old,
                               fingerprint=fingerprint("component_broader", "Zzbr Oracle RAC", "Zzbr Oracle", old)))
    rep = run([RuleProposer()], components=comps("Zzbr Oracle", "Zzbr Oracle RAC"))
    assert rep.skipped_rejected == 1 and [r for r in rows() if r[3] != "rejected"] == []


def test_previously_open_old_style_proposal_is_not_duplicated_by_the_alias_rule():
    old = {"rule": "name_containment", "contained": "Zzbr Oracle", "primary_domain": "Database"}
    with session_scope() as s:
        s.add(OntologyProposal(kind="component_broader", subject="Zzbr Oracle RAC", value="Zzbr Oracle",
                               domain_key="Database", status="proposed", proposer_kind="rule",
                               proposer_detail={"rule": "name_containment"}, evidence=old,
                               fingerprint=fingerprint("component_broader", "Zzbr Oracle RAC", "Zzbr Oracle", old)))
    rep = run([RuleProposer()], components=comps("Zzbr Oracle", "Zzbr Oracle RAC"))
    assert rep.skipped_duplicate >= 1 and len(rows()) == 1


# ------------------------------------------------------------------ no competing parents (review I1b / I1c)

ALIAS_COMPS = [Component("Zzbr Oracle", ("zzbrora",)), Component("Zzbr Zzbrora Node", ("DBMS",))]
CANON_COMPS = comps("Zzbr Oracle", "Zzbr Oracle RAC")


@pytest.mark.parametrize("status", ["proposed", "confirmed"])
@pytest.mark.parametrize("components,subject", [(ALIAS_COMPS, "Zzbr Zzbrora Node"), (CANON_COMPS, "Zzbr Oracle RAC")])
def test_rule_never_adds_a_second_parent_for_a_subject_with_an_open_or_confirmed_parent(status, components, subject):
    confirm("component_broader", subject, "Zzbr MySQL", "Database", status=status)  # a DIFFERENT value
    rep = run([RuleProposer()], components=components)
    assert [(r[0], r[1], r[3]) for r in rows()] == [(subject, "Zzbr MySQL", status)]
    assert rep.skipped_duplicate >= 1


def test_rule_still_proposes_when_the_only_earlier_parent_was_rejected_or_revoked():
    confirm("component_broader", "Zzbr Oracle RAC", "Zzbr MySQL", "Database", status="rejected")
    confirm("component_broader", "Zzbr Oracle RAC", "Zzbr Other", "Database", status="revoked")
    run([RuleProposer()], components=CANON_COMPS)
    assert [(r[1], r[3]) for r in rows() if r[4] == "rule"] == [("Zzbr Oracle", "proposed")]


def test_same_run_rule_and_llm_leave_exactly_one_open_parent_for_the_subject():
    confirm_domains()
    f = Fake(lambda comp, cands, dom: f"{PFX} MySQL" if comp == f"{PFX} Oracle RAC" else None)
    rep = run([RuleProposer(), broader(f)])
    mine = [r for r in rows() if r[0] == f"{PFX} Oracle RAC" and r[3] in ("proposed", "confirmed")]
    assert [(r[1], r[4]) for r in mine] == [(f"{PFX} Oracle", "rule")]
    asked = [c["component"] for d in f.broader_prompts for c in d["components"]]
    assert f"{PFX} Oracle RAC" not in asked and rep.llm["broader"]["excluded_same_run"] == 2  # RAC and NetApp Cluster


def test_llm_still_asks_when_the_rule_draft_for_the_subject_is_rejected():
    confirm_domains()
    old = {"rule": "name_containment", "contained": f"{PFX} Oracle", "primary_domain": "Database"}
    with session_scope() as s:
        s.add(OntologyProposal(kind="component_broader", subject=f"{PFX} Oracle RAC", value=f"{PFX} Oracle",
                               domain_key="Database", status="rejected", proposer_kind="rule",
                               proposer_detail={}, evidence=old,
                               fingerprint=fingerprint("component_broader", f"{PFX} Oracle RAC", f"{PFX} Oracle", old)))
    f = Fake(lambda comp, cands, dom: f"{PFX} MySQL" if comp == f"{PFX} Oracle RAC" else None)
    rep = run([RuleProposer(), broader(f)])
    assert rep.skipped_rejected >= 1
    assert [(r[0], r[1], r[4]) for r in rows() if r[3] == "proposed" and r[0] == f"{PFX} Oracle RAC"] == [
        (f"{PFX} Oracle RAC", f"{PFX} MySQL", "llm")]


def test_two_drafts_for_one_subject_in_one_run_keep_only_the_first():
    from app.ontology_review.proposers import ProposalDraft

    class Stub:
        def propose(self, comps):
            return [ProposalDraft("component_broader", f"{PFX} Oracle RAC", v, "Database", "rule", {}, None,
                                  {"rule": "stub"}) for v in (f"{PFX} Oracle", f"{PFX} MySQL")]

    rep = run([Stub()], components=CANON_COMPS)
    assert [(r[0], r[1]) for r in rows()] == [(f"{PFX} Oracle RAC", f"{PFX} Oracle")]
    assert rep.created == 1 and rep.skipped_duplicate == 1


def test_llm_still_asks_when_the_rule_draft_of_the_subject_lands_in_an_inactive_domain():
    confirm("component_domain", f"{PFX} Oracle RAC", "Storage", "Storage")
    confirm("component_domain", f"{PFX} NetApp", "Storage", "Storage")
    with session_scope() as s:
        s.execute(text("UPDATE ontology_domains SET active = false WHERE key = 'Database'"))
    f = Fake(lambda comp, cands, dom: f"{PFX} NetApp" if comp == f"{PFX} Oracle RAC" else None)
    rep = run([RuleProposer(), broader(f)], components=comps(f"{PFX} Oracle", f"{PFX} Oracle RAC", f"{PFX} NetApp"))
    assert rep.skipped_unknown_domain >= 1
    assert [(r[0], r[1], r[4]) for r in rows()] == [(f"{PFX} Oracle RAC", f"{PFX} NetApp", "llm")]


def test_subject_with_only_a_confirmed_parent_is_not_asked():
    confirm_domains()
    confirm("component_broader", f"{PFX} MySQL", f"{PFX} Oracle", "Database")
    f = Fake()
    rep = run([broader(f)])
    asked = [c["component"] for d in f.broader_prompts for c in d["components"]]
    assert f"{PFX} MySQL" not in asked and rep.llm["broader"]["excluded"] == 1


def test_cycle_prefilter_follows_a_modified_confirmed_parent_current_value():
    confirm_domains()
    with session_scope() as s:  # confirmed with a modified value: effective parent of RAC is Oracle
        s.add(OntologyProposal(kind="component_broader", subject=f"{PFX} Oracle RAC", value=f"{PFX} MySQL",
                               current_value=f"{PFX} Oracle", domain_key="Database", status="confirmed",
                               proposer_kind="human", proposer_detail={}, evidence={},
                               fingerprint=fingerprint("component_broader", "x", "y", {"s": 1})))
    f = Fake(lambda comp, cands, dom: f"{PFX} Oracle RAC" if comp == f"{PFX} Oracle" else None)
    rep = run([broader(f)])
    assert rep.llm["broader"]["skipped_cycle"] == 1
    assert [r for r in rows() if r[4] == "llm" and r[0] == f"{PFX} Oracle"] == []


def test_domain_stage_elapsed_is_recorded_and_consumed_by_the_broader_deadline():
    class Clock:
        t = 0.0

        def __call__(self):
            return self.t

    clock = Clock()
    names = [f"{PFX} N{i}" for i in range(5)]
    for n in names:
        confirm("component_domain", n, "Database", "Database")
    f = Fake()
    f.on_call = lambda: setattr(clock, "t", clock.t + 100)
    dom = domain_llm(f, deadline_seconds=250, clock=clock)
    br = broader(f, deadline_seconds=250, clock=clock, batch_size=1)
    rep = run([dom, br], components=comps(*names) + [Component("Zzqx Br Alpha")])
    assert dom.elapsed == 100 and f.domain_calls == 1
    assert f.broader_calls == 2  # 100 (domain) + 100 + 100 >= 250: the third broader call is not started
    assert rep.llm["broader"]["deadline_reached"] is True


# ------------------------------------------------------------------ settings, API and CLI wiring

@pytest.fixture()
def wiring(monkeypatch):
    from app.db import session as db_session
    from app.main import app

    fake = Fake(lambda comp, cands, dom: {f"{PFX} MySQL": f"{PFX} Oracle", f"{PFX} NetApp": f"{PFX} NetApp Cluster"}.get(comp))
    monkeypatch.setattr(factory, "build_llm_client", lambda s: fake)

    def make(llm=True, broader_flag=True, max_calls="50"):
        monkeypatch.setenv("AUTH_MODE", "off")
        monkeypatch.setenv("ONTOLOGY_REVIEW_ENABLED", "true")
        monkeypatch.setenv("ONTOLOGY_LLM_ENABLED", "true" if llm else "false")
        monkeypatch.setenv("ONTOLOGY_LLM_BROADER_ENABLED", "true" if broader_flag else "false")
        monkeypatch.setenv("ONTOLOGY_LLM_MAX_CALLS", max_calls)
        monkeypatch.setenv("ONTOLOGY_LLM_BATCH_SIZE", "20")
        db_session.get_engine.cache_clear()
        db_session.get_session_factory.cache_clear()
        get_settings.cache_clear()
        with session_scope() as s:
            for n in LEX:
                s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                          {"c": n})
        confirm_domains()
        return TestClient(app)

    yield fake, make
    monkeypatch.undo()
    get_settings.cache_clear()


def test_api_generate_runs_broader_stage_and_llm_broader_false_skips_only_it(wiring):
    fake, make = wiring
    c = make()
    r = c.post(f"{P}/generate", params={"llm_broader": "false"})
    j = r.json()
    assert r.status_code == 200 and fake.broader_calls == 0 and "broader" not in j["llm"]
    r = c.post(f"{P}/generate", params={"dry_run": "true"})
    assert r.json()["llm"] == {"skipped_dry_run": True} and fake.broader_calls == 0
    r = c.post(f"{P}/generate")
    j = r.json()
    # the earlier rule-only call already proposed RAC->Oracle and NetApp Cluster->NetApp: those subjects are excluded
    assert r.status_code == 200 and fake.broader_calls == 2 and j["llm"]["broader"]["proposed"] == 2
    assert j["llm"]["broader"]["excluded"] == 2
    assert {(x[0], x[1]) for x in rows() if x[4] == "llm"} == {(f"{PFX} MySQL", f"{PFX} Oracle"),
                                                              (f"{PFX} NetApp", f"{PFX} NetApp Cluster")}
    assert c.post(f"{P}/generate", params={"llm_broader": "maybe"}).status_code == 422


def test_api_flag_off_means_no_broader_stage_even_with_llm_broader_true(wiring):
    fake, make = wiring
    c = make(broader_flag=False)
    for q in ({}, {"llm_broader": "true"}):
        r = c.post(f"{P}/generate", params=q)
        assert r.status_code == 200 and "broader" not in r.json().get("llm", {})
    assert fake.broader_calls == 0


def test_api_llm_false_skips_both_stages(wiring):
    fake, make = wiring
    c = make()
    r = c.post(f"{P}/generate", params={"llm": "false"})
    assert r.status_code == 200 and "llm" not in r.json() and fake.calls == 0


def test_cli_flags(wiring, capsys):
    fake, make = wiring
    make()
    assert cli.main(["generate", "--no-llm"]) == 0
    out = capsys.readouterr().out
    assert fake.calls == 0 and "llm:" not in out
    assert cli.main(["generate", "--no-llm-broader"]) == 0
    out = capsys.readouterr().out
    assert fake.broader_calls == 0 and "llm: " in out and "broader:" not in out
    assert cli.main(["generate", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert fake.broader_calls == 0 and "llm: skipped_dry_run=True" in out
    assert cli.main(["generate"]) == 0
    out = capsys.readouterr().out
    assert fake.broader_calls == 2 and "broader: " in out and "calls=2" in out.split("broader: ")[1]
    calls = fake.calls
    assert cli.main(["generate"]) == 0
    assert fake.calls == calls  # everything already asked


def _install_probe(fake):
    probe = {"lock": [], "idle": []}

    def check():
        with session_scope() as s2:
            probe["lock"].append(s2.execute(text(
                "SELECT pg_try_advisory_xact_lock(hashtext('ontology_review.generate'))")).scalar())
        with session_scope() as s3:
            probe["idle"].append(s3.execute(text(
                "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                "AND pid <> pg_backend_pid() AND state LIKE 'idle in transaction%'")).scalar())

    fake.on_call = check
    return probe


def test_no_db_lock_or_open_transaction_during_broader_calls_through_the_cli(wiring):
    fake, make = wiring
    make()
    probe = _install_probe(fake)
    assert cli.main(["generate"]) == 0
    assert fake.broader_calls >= 1 and len(probe["lock"]) == fake.calls
    assert all(probe["lock"]) and probe["idle"] == [0] * len(probe["idle"])


def test_no_db_lock_or_open_transaction_during_broader_calls_through_the_api(wiring):
    fake, make = wiring
    c = make()
    probe = _install_probe(fake)
    assert c.post(f"{P}/generate").status_code == 200
    assert fake.broader_calls >= 1 and len(probe["lock"]) == fake.calls
    assert all(probe["lock"]) and probe["idle"] == [0] * len(probe["idle"])


def test_cli_shared_budget_is_visible_in_the_report(wiring, capsys):
    fake, make = wiring
    make(max_calls="1")
    assert cli.main(["generate"]) == 0
    out = capsys.readouterr().out
    assert fake.calls == 1
    assert "truncated=True" in out.split("broader: ")[1]
