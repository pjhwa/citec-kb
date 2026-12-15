"""LLM proposer hardening round 2 (unit, fake clients only): asked-record outcomes, deadline, circuit breaker,
NFC collisions, logging, adapter error wording, settings, and kill-tests for earlier surviving mutants."""

from __future__ import annotations

import json
import logging
import re
import unicodedata

import pytest

from app.ontology_review import factory
from app.ontology_review.llm_proposer import (
    MAX_CONSECUTIVE_FAILURES,
    ChatCompleteClient,
    LLMProposer,
    LLMUnavailable,
    build_prompt,
    parse_response,
)
from app.ontology_review.proposers import Component

ALLOWED = ("Linux", "Windows", "VMware", "OpenStack", "Kubernetes", "Middleware", "Network", "Storage", "Ceph",
           "Database")


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def complete(self, system, user, *, temperature, max_tokens):
        self.calls.append({"system": system, "user": user})
        r = self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]
        if isinstance(r, Exception):
            raise r
        return r(system, user) if callable(r) else r


def names_of(user):
    m = re.search(r"^BEGIN_DATA\n(.*)\nEND_DATA$", user, re.S | re.M)
    return [c["component"] for c in json.loads(m.group(1))]


def answer_all(domain="Linux", conf=0.5):
    return lambda s, u: json.dumps([{"component": n, "domain": domain, "confidence": conf} for n in names_of(u)],
                                   ensure_ascii=False)


def reply(*items):
    return json.dumps([{"component": c, "domain": d, "confidence": k} for c, d, k in items], ensure_ascii=False)


def mk(client, **kw):
    kw.setdefault("max_calls", 20)
    kw.setdefault("batch_size", 20)
    return LLMProposer(client, model_id="m", prompt_version="v1", **kw)


def comps(*n):
    return [Component(x) for x in n]


# ---------------------------------------------------------------- asked-record outcomes

def test_outcomes_proposed_null_discarded():
    raw = reply(("A1", "Linux", 0.5), ("A2", None, 0.5), ("A3", "Hacking", 0.5), ("A4", "Linux", 7))
    p = mk(FakeClient([raw]))
    drafts = p.propose(comps("A1", "A2", "A3", "A4", "A5"))
    assert [d.subject for d in drafts] == ["A1"]
    # A5 got no answer item at all: not recorded, it will be asked again
    assert p.last_asks == {"A1": "proposed", "A2": "null", "A3": "discarded", "A4": "discarded"}


def test_outcome_proposed_wins_over_earlier_invalid_item_for_same_component():
    p = mk(FakeClient([reply(("A1", "Hacking", 0.5), ("A1", "Linux", 0.5))]))
    assert [d.value for d in p.propose(comps("A1"))] == ["Linux"]
    assert p.last_asks == {"A1": "proposed"}


def test_failed_batches_are_not_recorded():
    p = mk(FakeClient([answer_all(), "garbage", RuntimeError("boom")]), batch_size=1)
    p.propose(comps("A1", "A2", "A3"))
    assert p.last_asks == {"A1": "proposed"}


def test_unavailable_batch_is_not_recorded():
    p = mk(FakeClient([answer_all(), LLMUnavailable("x")]), batch_size=1)
    p.propose(comps("A1", "A2"))
    assert p.last_asks == {"A1": "proposed"}


def test_asked_subjects_are_skipped_and_counted_and_never_sent():
    c = FakeClient([answer_all()])
    p = mk(c)
    p.propose(comps("A1", "A2", "A3"), asked_subjects=frozenset({"A2"}))
    assert names_of(c.calls[0]["user"]) == ["A1", "A3"]
    assert p.last_stats["skipped_already_asked"] == 1 and p.last_stats["excluded"] == 0


def test_open_exclusion_and_asked_exclusion_are_counted_separately():
    c = FakeClient([answer_all()])
    p = mk(c)
    p.propose(comps("A1", "A2", "A3"), exclude_subjects=frozenset({"A1"}), asked_subjects=frozenset({"A2"}))
    assert names_of(c.calls[0]["user"]) == ["A3"]
    assert (p.last_stats["excluded"], p.last_stats["skipped_already_asked"]) == (1, 1)


def test_truncation_walks_forward_when_asked_subjects_are_excluded():
    allc = comps(*[f"N{i:02d}" for i in range(6)])
    asked: set[str] = set()
    seen: list[str] = []
    for _ in range(3):
        c = FakeClient([lambda s, u: json.dumps([{"component": n, "domain": None, "confidence": 0} for n in names_of(u)])])
        p = mk(c, max_calls=1, batch_size=2)
        p.propose(allc, asked_subjects=frozenset(asked))
        seen += names_of(c.calls[0]["user"])
        asked |= set(p.last_asks)
    assert seen == [f"N{i:02d}" for i in range(6)]


# ---------------------------------------------------------------- collision / sanitising / limits

def test_nfc_nfd_collision_keeps_first_and_counts():
    nfc = "카카오"
    nfd = unicodedata.normalize("NFD", nfc)
    assert nfc != nfd
    c = FakeClient([lambda s, u: reply((nfc, "Linux", 0.5))])
    p = mk(c)
    drafts = p.propose([Component(nfd), Component(nfc)])
    assert len(names_of(c.calls[0]["user"])) == 1
    assert p.last_stats["skipped_collision"] == 1
    assert [d.subject for d in drafts] == [sorted([nfd, nfc])[0]]


def test_nfd_canonical_matches_nfc_reply_and_draft_keeps_input_spelling():
    nfd = unicodedata.normalize("NFD", "카카오뱅크")
    p = mk(FakeClient([reply(("카카오뱅크", "Linux", 0.5))]))
    [d] = p.propose([Component(nfd)])
    assert d.subject == nfd


def test_line_separators_and_nel_escaped_in_user_message():
    _, user = build_prompt([Component("a b\x85c d")], ALLOWED)
    for ch in (" ", " ", "\x85"):
        assert ch not in user
    assert "\\u2028" in user and "\\u0085" in user and "\\u2029" in user
    assert names_of(user) == ["a b\x85c d"]


def test_parse_response_rejects_just_over_the_size_limit():
    with pytest.raises(ValueError):
        parse_response(" " * 1_000_001, {"A": "A"}, ALLOWED)
    assert parse_response(" [] " + " " * 100, {"A": "A"}, ALLOWED) == ([], 0, 0)
    assert parse_response("[]" + "\t" * (1_000_000 - 2), {"A": "A"}, ALLOWED) == ([], 0, 0)  # exactly at the limit


def test_reason_angle_brackets_removed():
    p = mk(FakeClient([json.dumps([{"component": "A", "domain": "Linux", "confidence": 1, "reason": "a<b>c"}])]))
    assert p.propose(comps("A"))[0].evidence["reason"] == "abc"


def test_at_most_eight_variants_sent():
    c = FakeClient([answer_all()])
    mk(c).propose([Component("A", tuple(f"v{i}" for i in range(12)))])
    m = re.search(r"^BEGIN_DATA\n(.*)\nEND_DATA$", c.calls[0]["user"], re.S | re.M)
    assert json.loads(m.group(1))[0]["variants"] == [f"v{i}" for i in range(8)]


# ---------------------------------------------------------------- circuit breaker

def test_breaker_stops_after_three_consecutive_failures():
    assert MAX_CONSECUTIVE_FAILURES == 3
    c = FakeClient([RuntimeError("429")])
    p = mk(c, batch_size=1)
    p.propose(comps(*[f"A{i}" for i in range(10)]))
    assert len(c.calls) == 3
    st = p.last_stats
    assert st["aborted_after_failures"] is True and st["batches_failed"] == 3 and st["truncated"] is True


def test_breaker_counts_malformed_replies_and_resets_on_success():
    c = FakeClient(["bad", "bad", answer_all(), "bad", "bad", answer_all()])
    p = mk(c, batch_size=1)
    p.propose(comps(*[f"A{i}" for i in range(6)]))
    assert len(c.calls) == 6 and p.last_stats["aborted_after_failures"] is False
    assert p.last_stats["batches_failed"] == 4


def test_breaker_not_triggered_by_two_failures_at_end():
    c = FakeClient([answer_all(), "bad", "bad"])
    p = mk(c, batch_size=1)
    p.propose(comps("A1", "A2", "A3"))
    assert p.last_stats["aborted_after_failures"] is False and p.last_stats["truncated"] is False


# ---------------------------------------------------------------- deadline

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_deadline_stops_new_calls_and_sets_flags():
    clock = Clock()

    def slow(s, u):
        clock.t += 100
        return answer_all()(s, u)

    c = FakeClient([slow])
    p = mk(c, batch_size=1, deadline_seconds=250, clock=clock)
    drafts = p.propose(comps("A1", "A2", "A3", "A4", "A5"))
    assert len(c.calls) == 3  # started at t=0,100,200 (<250); 300 >= 250 stops
    assert len(drafts) == 3
    st = p.last_stats
    assert st["deadline_reached"] is True and st["truncated"] is True and st["calls"] == 3


def test_deadline_not_reached_when_all_batches_done_in_time():
    clock = Clock()
    c = FakeClient([answer_all()])
    p = mk(c, batch_size=1, deadline_seconds=10, clock=clock)
    p.propose(comps("A1", "A2"))
    assert p.last_stats["deadline_reached"] is False and p.last_stats["truncated"] is False


def test_no_deadline_by_default():
    p = mk(FakeClient([answer_all()]))
    assert p.deadline_seconds is None
    p.propose(comps("A1"))
    assert p.last_stats["deadline_reached"] is False


# ---------------------------------------------------------------- logging

def test_exception_message_only_at_debug_and_truncated_never_prompts(caplog):
    secret_prompt_marker = "Zzprompt"
    c = FakeClient([RuntimeError("E" * 500 + "TAIL")])
    p = mk(c)
    with caplog.at_level(logging.DEBUG, logger="citec.ontology_review.llm"):
        p.propose(comps(secret_prompt_marker))
    warn = [r for r in caplog.records if r.levelno >= logging.WARNING]
    dbg = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert warn and all("RuntimeError" in r.getMessage() and "EEEE" not in r.getMessage() for r in warn)
    assert dbg and any("E" * 200 in r.getMessage() and "TAIL" not in r.getMessage() for r in dbg)
    assert all(secret_prompt_marker not in r.getMessage() for r in caplog.records)


# ---------------------------------------------------------------- adapter wording (real Fabrix texts)

class Ready:
    llm_backend = "fabrix"
    company_model_id = "m"
    openrouter_model_id = "m"


@pytest.mark.parametrize("msg,unavailable", [
    ("Fabrix status=FAIL responseCode=401", True),
    ("Fabrix status=FAIL responseCode=403", True),
    ("Fabrix stream status=FAIL responseCode=401", True),
    ("Fabrix status=FAIL responseCode=500", False),
    ("Fabrix status=FAIL responseCode=None", False),
    ("Fabrix HTTP 429: too many", False),
    ("Fabrix HTTP 401 E123: bad key", True),
])
def test_adapter_fabrix_response_code(monkeypatch, msg, unavailable):
    from app import llm_chat

    def f(messages, **kw):
        raise llm_chat.LLMChatError(msg)

    monkeypatch.setattr(llm_chat, "chat_complete", f)
    cl = ChatCompleteClient(Ready())
    if unavailable:
        with pytest.raises(LLMUnavailable):
            cl.complete("s", "u", temperature=0, max_tokens=5)
    else:
        with pytest.raises(llm_chat.LLMChatError):
            cl.complete("s", "u", temperature=0, max_tokens=5)


# ---------------------------------------------------------------- settings / factory

def test_deadline_setting_default_and_bounds(monkeypatch):
    from pydantic import ValidationError

    from app.settings import Settings

    monkeypatch.delenv("ONTOLOGY_LLM_DEADLINE_SECONDS", raising=False)
    assert Settings(_env_file=None).ontology_llm_deadline_seconds == 300
    for ok in ("10", "3600"):
        monkeypatch.setenv("ONTOLOGY_LLM_DEADLINE_SECONDS", ok)
        assert Settings(_env_file=None).ontology_llm_deadline_seconds == int(ok)
    for bad in ("9", "3601", "0"):
        monkeypatch.setenv("ONTOLOGY_LLM_DEADLINE_SECONDS", bad)
        with pytest.raises(ValidationError):
            Settings(_env_file=None)


def test_factory_passes_deadline(monkeypatch):
    class S:
        ontology_llm_enabled = True
        ontology_llm_max_calls = 3
        ontology_llm_batch_size = 4
        ontology_llm_deadline_seconds = 77
        llm_backend = "openrouter"

    monkeypatch.setattr(factory, "build_llm_client", lambda s: FakeClient([]))
    p = factory.build_proposers(S())[1]
    assert p.deadline_seconds == 77


def test_cli_parser_retry_flag():
    from app.ontology_review import cli

    p = cli.build_parser()
    assert p.parse_args(["generate"]).retry_llm is False
    assert p.parse_args(["generate", "--retry-llm"]).retry_llm is True


# ---------------------------------------------------------------- closing round

def test_deadline_boundary_exactly_at_deadline_makes_no_call():
    ticks = iter([0.0, 250.0, 250.0, 250.0])
    c = FakeClient([answer_all()])
    p = mk(c, deadline_seconds=250, clock=lambda: next(ticks))
    assert p.propose(comps("A1")) == []
    assert c.calls == [] and p.last_stats["deadline_reached"] is True and p.last_stats["truncated"] is True


def test_deadline_just_below_boundary_still_calls():
    ticks = iter([0.0, 249.999, 249.999, 249.999])
    c = FakeClient([answer_all()])
    p = mk(c, deadline_seconds=250, clock=lambda: next(ticks))
    assert len(p.propose(comps("A1"))) == 1 and p.last_stats["deadline_reached"] is False


def test_unavailable_with_remaining_batches_is_truncated():
    p = mk(FakeClient([LLMUnavailable("x")]), batch_size=1)
    p.propose(comps("A1", "A2"))
    assert p.last_stats["unavailable"] is True and p.last_stats["truncated"] is True


def test_unavailable_on_last_batch_is_not_truncated():
    p = mk(FakeClient([LLMUnavailable("x")]), batch_size=1)
    p.propose(comps("A1"))
    assert p.last_stats["unavailable"] is True and p.last_stats["truncated"] is False


def test_model_id_length_guard():
    LLMProposer(FakeClient([]), max_calls=1, batch_size=1, model_id="m" * 128, prompt_version="v")
    with pytest.raises(ValueError):
        LLMProposer(FakeClient([]), max_calls=1, batch_size=1, model_id="m" * 129, prompt_version="v")
    with pytest.raises(ValueError):
        LLMProposer(FakeClient([]), max_calls=1, batch_size=1, model_id="m", prompt_version="v" * 65)


def test_factory_truncates_overlong_model_id(monkeypatch):
    class Long(FakeClient):
        model_id = "x" * 300

    class S:
        ontology_llm_enabled = True
        ontology_llm_max_calls = 1
        ontology_llm_batch_size = 1
        ontology_llm_deadline_seconds = 30
        llm_backend = "openrouter"

    monkeypatch.setattr(factory, "build_llm_client", lambda s: Long([]))
    assert factory.build_proposers(S())[1].model_id == "x" * 128
