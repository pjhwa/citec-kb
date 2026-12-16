"""Rule proposer + tokenization (pure unit tests, no DB)."""

from __future__ import annotations

import pytest

from app.frames.citec_taxonomy import CITEC_DOMAINS, tag_citec_domains
from app.ontology_review.proposers import (
    Component,
    ProposalDraft,
    Proposer,
    RuleProposer,
    token_contains,
    tokenize,
)
from app.ontology_review.service import fingerprint


def C(canonical, *variants):
    return Component(canonical, tuple(variants))


def propose(*components):
    return RuleProposer().propose(list(components))


def domains(drafts, subject):
    return [d.value for d in drafts if d.kind == "component_domain" and d.subject == subject]


def broader(drafts, subject):
    return [d for d in drafts if d.kind == "component_broader" and d.subject == subject]


# ---------------------------------------------------------------- tokenization

@pytest.mark.parametrize("name,tokens", [
    ("Oracle RAC", ("oracle", "rac")),
    ("  ORACLE\tRAC ", ("oracle", "rac")),
    ("Oraclevm", ("oraclevm",)),
    ("Oracle19c", ("oracle19c",)),
    ("k8s", ("k8s",)),
    ("3PAR", ("3par",)),
    ("DB2", ("db2",)),
    ("Cisco_IOS", ("cisco", "ios")),
    ("HPE_AOS-CX", ("hpe", "aos", "cx")),
    ("오라클 RAC", ("오라클", "rac")),
    ("오라클RAC", ("오라클", "rac")),
    ("Oracle을", ("oracle", "을")),
    ("오라클클러스터", ("오라클클러스터",)),
    ("Windows Server (2019)", ("windows", "server", "2019")),
    ("", ()),
    ("  --  ", ()),
])
def test_tokenize(name, tokens):
    assert tokenize(name) == tokens


def test_tokenize_normalizes_unicode_forms():
    import unicodedata
    assert tokenize(unicodedata.normalize("NFD", "오라클 RAC")) == ("오라클", "rac")


@pytest.mark.parametrize("small,big,expected", [
    ("Oracle", "Oracle RAC", True),
    ("RAC", "Oracle RAC", True),                 # trailing contiguous match counts
    ("oracle", "ORACLE RAC", True),              # case-insensitive
    ("Oracle", "Oraclevm", False),               # no substring matching
    ("Oracle", "Oracle19c", False),
    ("Oracle", "Non Oraclevm Node", False),
    ("Oracle RAC", "Oracle One RAC", False),     # must be contiguous
    ("RAC Oracle", "Oracle RAC", False),         # and in order
    ("Oracle", "Oracle", False),                 # equal is not "contained in"
    ("Oracle RAC", "Oracle", False),
    ("오라클", "오라클 RAC", True),
    ("오라클", "오라클클러스터", False),
    ("Oracle", "Oracle을", True),
    ("", "Oracle", False),
    ("Oracle", "", False),
])
def test_token_contains_is_strict_whole_token_containment(small, big, expected):
    assert token_contains(tokenize(small), tokenize(big)) is expected


# ---------------------------------------------------------------- domain rules

@pytest.mark.parametrize("name,domain", [
    ("RHEL", "Linux"),
    ("Windows Server", "Windows"),
    ("vSphere", "VMware"),
    ("Neutron", "OpenStack"),
    ("k8s", "Kubernetes"),
    ("Tomcat", "Middleware"),
    ("BGP", "Network"),
    ("NetApp", "Storage"),
    ("Ceph", "Ceph"),
    ("PostgreSQL", "Database"),
])
def test_one_representative_per_domain(name, domain):
    out = propose(C(name))
    assert domains(out, name) == [domain]
    d = [x for x in out if x.subject == name][0]
    assert d.kind == "component_domain" and d.domain_key == domain and d.value == domain
    assert d.proposer_kind == "rule" and d.confidence is None
    assert d.proposer_detail == {"rule": f"citec_taxonomy:{domain}"}
    assert d.evidence["rule"] == f"citec_taxonomy:{domain}"
    assert d.evidence["matched_keywords"] == [name.casefold()]


def test_domain_table_covers_every_taxonomy_domain_except_cross_cutting():
    assert set(CITEC_DOMAINS) - {"성능"} == {
        "Linux", "Windows", "VMware", "OpenStack", "Kubernetes", "Middleware", "Network", "Storage", "Ceph", "Database"}


def test_performance_domain_is_never_proposed():
    for name in ("latency", "timeout", "Hang", "응답시간", "성능 저하"):
        assert tag_citec_domains(name) == ["성능"]  # the taxonomy does tag it ...
        assert propose(C(name)) == []               # ... but a component never belongs to it


def test_performance_is_dropped_but_other_domains_of_the_same_component_stay():
    out = propose(C("DB timeout"))
    assert domains(out, "DB timeout") == []  # "DB timeout" matches only 성능 (DB alone is not a keyword)
    out = propose(C("Oracle latency"))
    assert domains(out, "Oracle latency") == ["Database"]


def test_variants_are_scanned_and_keywords_come_from_the_matching_name():
    out = propose(C("Foo", "리눅스 서버", "bar"))
    d = out[0]
    assert d.subject == "Foo" and d.value == "Linux"
    assert d.evidence["matched_keywords"] == ["리눅스"]


def test_multi_domain_component_yields_one_draft_per_domain_in_taxonomy_order():
    out = propose(C("Oracle on Linux"))
    assert domains(out, "Oracle on Linux") == ["Linux", "Database"]
    assert [d.evidence["matched_keywords"] for d in out] == [["linux"], ["oracle"]]


def test_matched_keywords_are_casefolded_deduplicated_and_sorted():
    out = propose(C("Oracle", "oracle", "MySQL", "ORACLE DB"))
    assert out[0].evidence["matched_keywords"] == ["mysql", "oracle"]


def test_case_variants_do_not_change_the_evidence_or_fingerprint():
    a = propose(C("Oracle"))[0]
    b = propose(C("Oracle", "oracle", "ORACLE"))[0]
    assert a.evidence == b.evidence
    assert fingerprint(a.kind, a.subject, a.value, a.evidence) == fingerprint(b.kind, b.subject, b.value, b.evidence)


def test_no_domain_no_proposal_and_blank_names_ignored():
    assert propose(C("Zzzz"), C(""), C("   ", "Linux")) == []


def test_domain_rule_agrees_with_tag_citec_domains():
    names = ["RHEL", "Oracle on Linux", "vSphere", "Nuri", "SCP v2", "SCP", "Docker", "WAS", "NAS", "DNS", "Zzz"]
    for n in names:
        expected = [d for d in tag_citec_domains(n) if d != "성능"]
        assert domains(propose(C(n)), n) == expected


# ---------------------------------------------------------------- broader

def test_broader_by_whole_token_containment():
    out = propose(C("Oracle"), C("Oracle RAC"))
    (b,) = broader(out, "Oracle RAC")
    assert (b.kind, b.value, b.domain_key) == ("component_broader", "Oracle", "Database")
    assert b.proposer_kind == "rule" and b.confidence is None
    assert b.proposer_detail == {"rule": "name_containment"}
    assert b.evidence["rule"] == "name_containment"
    assert b.evidence["contained"] == "Oracle"
    assert b.evidence["primary_domain"] == "Database"
    assert "shared_domains" not in b.evidence
    assert broader(out, "Oracle") == []


def test_oracle_does_not_match_oraclevm():
    out = propose(C("Oracle"), C("Oraclevm DB", "DBMS"))
    assert domains(out, "Oraclevm DB") == ["Database"]
    assert broader(out, "Oraclevm DB") == []


def test_oracle_digit_suffix_is_one_token_and_does_not_match():
    out = propose(C("Oracle"), C("Oracle19c Database", "Oracle DB"))
    assert broader(out, "Oracle19c Database") == []


def test_longest_match_wins():
    out = propose(C("Oracle"), C("Oracle RAC"), C("Oracle RAC One Node"))
    assert [b.value for b in broader(out, "Oracle RAC One Node")] == ["Oracle RAC"]
    assert [b.value for b in broader(out, "Oracle RAC")] == ["Oracle"]


def test_longest_match_does_not_depend_on_input_order():
    a = propose(C("Oracle RAC One Node"), C("Oracle RAC"), C("Oracle"))
    assert [b.value for b in broader(a, "Oracle RAC One Node")] == ["Oracle RAC"]


def test_tie_between_equally_long_candidates_is_deterministic():
    comps = [C("Gamma", "리눅스"), C("Alpha", "리눅스"), C("Gamma Alpha Box", "리눅스")]
    for order in (comps, list(reversed(comps))):
        out = RuleProposer().propose(order)
        assert [b.value for b in broader(out, "Gamma Alpha Box")] == ["Alpha"]


def test_self_is_excluded_and_equal_token_names_are_not_broader_of_each_other():
    out = propose(C("Oracle"), C("oracle"), C("ORACLE "))
    assert [d for d in out if d.kind == "component_broader"] == []


def test_candidate_must_share_a_domain_with_the_subject():
    out = propose(C("Hub", "스위치"), C("Hub Oracle"))
    assert domains(out, "Hub") == ["Network"] and domains(out, "Hub Oracle") == ["Database"]
    assert broader(out, "Hub Oracle") == []


def test_longer_candidate_in_other_domain_is_skipped_for_shorter_same_domain_one():
    out = propose(C("Oracle"), C("Oracle Hub", "스위치"), C("Oracle Hub Node", "DBMS"))
    # "Oracle Hub" is Network(+Database via 'Oracle'); it shares Database with the subject and is longest
    (b,) = broader(out, "Oracle Hub Node")
    assert b.value == "Oracle Hub"
    out = propose(C("Oracle"), C("Hub Node", "스위치"), C("Oracle Hub Node"))
    assert [x.value for x in broader(out, "Oracle Hub Node")] == ["Oracle"]


def test_no_rule_domain_for_subject_means_no_broader():
    out = propose(C("Foo", "리눅스"), C("Foo Bar"))
    assert domains(out, "Foo Bar") == [] and broader(out, "Foo Bar") == []


def test_oracle_linux_is_not_linked_to_oracle_because_its_primary_domain_is_linux():
    out = propose(C("Oracle"), C("Oracle Linux"))
    assert domains(out, "Oracle Linux") == ["Linux", "Database"]
    assert broader(out, "Oracle Linux") == []


def test_primary_domain_candidates_link_and_set_domain_key():
    out = propose(C("Oracle"), C("Oracle RAC"), C("NetApp"), C("NetApp Cluster"))
    (b,) = broader(out, "Oracle RAC")
    assert (b.value, b.domain_key, b.evidence["primary_domain"]) == ("Oracle", "Database", "Database")
    (b,) = broader(out, "NetApp Cluster")
    assert (b.value, b.domain_key, b.evidence["primary_domain"]) == ("NetApp", "Storage", "Storage")


def test_two_domain_subject_links_when_candidate_has_its_primary_domain():
    out = propose(C("Oracle Linux"), C("Oracle Linux Node"))
    (b,) = broader(out, "Oracle Linux Node")
    assert (b.value, b.domain_key, b.evidence["primary_domain"]) == ("Oracle Linux", "Linux", "Linux")
    out = propose(C("Linux"), C("Oracle Linux Node"))   # candidate only has the subject's primary (Linux)
    assert [(b.value, b.domain_key) for b in broader(out, "Oracle Linux Node")] == [("Linux", "Linux")]


def test_candidate_sharing_only_a_secondary_domain_is_not_linked():
    out = propose(C("Database", "DBMS"), C("Oracle Linux Node"))
    assert broader(out, "Oracle Linux Node") == []


def test_tie_break_is_most_characters_then_casefold_alphabetical_independent_of_input_order():
    comps = [C("Linux RHEL"), C("RHEL Linux"), C("Linux RHEL Linux")]
    for order in (comps, comps[::-1], [comps[1], comps[2], comps[0]]):
        out = RuleProposer().propose(order)
        assert [b.value for b in broader(out, "Linux RHEL Linux")] == ["Linux RHEL"]


def test_more_characters_beat_alphabetical_among_equal_token_counts():
    out = propose(C("Linux"), C("RHEL"), C("RHEL Linux Box"))
    assert [b.value for b in broader(out, "RHEL Linux Box")] == ["Linux"]  # 5 chars > 4 chars


def test_korean_ascii_mixes():
    out = propose(C("오라클", "Oracle"), C("오라클 RAC", "Oracle RAC"), C("오라클클러스터", "Oracle Cluster"))
    assert [b.value for b in broader(out, "오라클 RAC")] == ["오라클"]
    assert broader(out, "오라클클러스터") == []   # one Hangul token, not a prefix match
    out = propose(C("Oracle"), C("Oracle RAC"), C("Oracle을 쓰는 DB", "DBMS"))
    assert [b.value for b in broader(out, "Oracle을 쓰는 DB")] == ["Oracle"]
    assert [b.value for b in broader(propose(C("Cisco", "스위치"), C("Cisco_IOS", "스위치")), "Cisco_IOS")] == ["Cisco"]


def test_broader_never_forms_a_cycle():
    comps = [C("A B", "리눅스"), C("B A", "리눅스"), C("A", "리눅스"), C("B", "리눅스")]
    out = RuleProposer().propose(comps)
    parent = {d.subject: d.value for d in out if d.kind == "component_broader"}
    for start in parent:
        seen, cur = set(), start
        while cur in parent:
            assert cur not in seen
            seen.add(cur)
            cur = parent[cur]


# ---------------------------------------------------------------- protocol / drafts

def test_rule_proposer_satisfies_protocol_and_is_deterministic():
    p = RuleProposer()
    assert isinstance(p, Proposer)
    comps = [C("Oracle"), C("Oracle RAC"), C("RHEL")]
    assert p.propose(comps) == p.propose(list(comps))


def test_drafts_are_frozen_and_fingerprint_stable_for_same_evidence():
    d = propose(C("Oracle"))[0]
    assert isinstance(d, ProposalDraft)
    with pytest.raises(Exception):
        d.value = "x"  # type: ignore[misc]
    assert fingerprint(d.kind, d.subject, d.value, d.evidence) == fingerprint(d.kind, d.subject, d.value, dict(d.evidence))


def test_component_accepts_list_variants():
    assert Component("A", ["x", "y"]).variants == ("x", "y")


def test_tie_break_alphabetical_is_casefolded_not_raw_codepoint_order():
    comps = [C("linux RHEL"), C("RHEL linux"), C("linux RHEL linux")]  # raw order puts 'R' before 'l'
    for order in (comps, comps[::-1]):
        out = RuleProposer().propose(order)
        assert [b.value for b in broader(out, "linux RHEL linux")] == ["linux RHEL"]


def test_tie_break_alphabetical_direction_is_ascending():
    comps = [C("Omega", "리눅스"), C("Alpha", "리눅스"), C("Omega Alpha Box", "리눅스")]
    assert [b.value for b in broader(RuleProposer().propose(comps), "Omega Alpha Box")] == ["Alpha"]


def test_domain_key_is_the_subjects_primary_domain_not_the_candidates_first_domain():
    out = propose(C("Oracle Hub", "스위치"), C("Oracle Hub Node"))
    assert domains(out, "Oracle Hub") == ["Network", "Database"]   # candidate's first domain is Network
    (b,) = broader(out, "Oracle Hub Node")
    assert (b.value, b.domain_key, b.evidence["primary_domain"]) == ("Oracle Hub", "Database", "Database")


def test_matched_keywords_are_sorted():
    out = propose(C("Oracle", "MySQL", "PostgreSQL", "MariaDB", "Tibero", "DB2"))
    kw = out[0].evidence["matched_keywords"]
    assert kw == sorted(kw) and len(kw) == 6


# ---------------------------------------------------------------- alias-aware broader (spec 14.3)

OLD_FP_EVIDENCE_KEYS = {"rule", "contained", "primary_domain"}


def test_alias_of_a_candidate_links_the_subject_and_records_matched_alias():
    out = propose(C("Kubernetes", "쿠버네티스", "k8s", "K8s"), C("SKE_K8S", "SKE Kubernetes"))
    (b,) = broader(out, "SKE_K8S")
    assert (b.value, b.domain_key) == ("Kubernetes", "Kubernetes")
    assert b.evidence["matched_alias"] == "k8s" and b.evidence["contained"] == "Kubernetes"
    assert b.evidence["rule"] == "name_containment" and b.proposer_detail == {"rule": "name_containment"}


def test_canonical_match_records_the_canonical_name_as_matched_alias():
    (b,) = broader(propose(C("Oracle", "orcl-db"), C("Oracle RAC")), "Oracle RAC")
    assert b.evidence["matched_alias"] == "Oracle" and b.value == "Oracle"


def test_candidate_matching_through_canonical_and_alias_counts_once_and_prefers_canonical():
    out = propose(C("Oracle", "oracle", "ORACLE", "Oracle DB"), C("Oracle RAC"))
    bs = broader(out, "Oracle RAC")
    assert len(bs) == 1 and bs[0].evidence["matched_alias"] == "Oracle"


def test_fingerprint_is_the_pre_alias_fingerprint_so_rejected_proposals_stay_rejected():
    (b,) = broader(propose(C("Oracle", "orcl-db"), C("Oracle RAC")), "Oracle RAC")
    old = {"rule": "name_containment", "contained": "Oracle", "primary_domain": "Database"}
    assert b.fingerprint_evidence == old
    assert set(b.evidence) == OLD_FP_EVIDENCE_KEYS | {"matched_alias"}
    (b2,) = broader(propose(C("Oracle", "orcl-db"), C("Orcl-DB Node", "DBMS")), "Orcl-DB Node")
    assert b2.evidence["matched_alias"] == "orcl-db" and b2.fingerprint_evidence["contained"] == "Oracle"
    assert fingerprint(b.kind, b.subject, b.value, b.fingerprint_evidence or b.evidence) == \
        fingerprint("component_broader", "Oracle RAC", "Oracle", old)


def test_subjects_own_variants_are_not_used_to_find_a_parent():
    out = propose(C("Oracle"), C("Zed Box", "Oracle Zed Box Pro"))
    assert domains(out, "Zed Box") == ["Database"]
    assert broader(out, "Zed Box") == []


@pytest.mark.parametrize("alias,linked", [
    ("db", False),        # 2 ascii chars
    ("go", False),
    ("1234", False),      # digits only
    ("dbx", True),        # 3 chars
    ("k8s", True),
    ("넷앱", True),        # 2 Hangul chars are a real word
    ("행", False),         # 1 char
])
def test_short_and_numeric_aliases_are_ignored(alias, linked):
    out = propose(C("Oracle", alias), C(f"Pre {alias} Post", "DBMS"))
    assert bool(broader(out, f"Pre {alias} Post")) is linked


def test_canonical_names_keep_working_even_when_short():
    out = propose(C("DB2"), C("DB2 Cluster"))
    assert [b.value for b in broader(out, "DB2 Cluster")] == ["DB2"]


def test_alias_claimed_by_two_components_is_ambiguous_and_ignored():
    out = propose(C("Oracle", "orax"), C("MySQL", "orax"), C("Orax Node", "DBMS"))
    assert broader(out, "Orax Node") == []


def test_alias_equal_to_another_components_canonical_is_ignored_for_the_variant_owner():
    out = propose(C("Oracle"), C("MySQL", "oracle"), C("Oracle Node", "DBMS"))
    assert [b.value for b in broader(out, "Oracle Node")] == ["Oracle"]


def test_alias_repeated_inside_one_component_is_not_ambiguous():
    out = propose(C("Kubernetes", "k8s", "K8S", "K8s"), C("SKE_K8S", "SKE Kubernetes"))
    assert [b.value for b in broader(out, "SKE_K8S")] == ["Kubernetes"]


def test_alias_needs_whole_tokens():
    out = propose(C("Oracle", "orax"), C("Oraxvm Node", "DBMS"), C("Orax19c Node", "DBMS"))
    assert broader(out, "Oraxvm Node") == [] and broader(out, "Orax19c Node") == []


def test_longest_alias_match_wins_by_tokens_then_chars_then_casefold():
    out = propose(C("Oracle", "orcl"), C("Oracle Standby", "orcl standby"), C("Orcl Standby Site Node", "DBMS"))
    (x,) = broader(out, "Orcl Standby Site Node")
    assert (x.value, x.evidence["matched_alias"]) == ("Oracle Standby", "orcl standby")
    comps = [C("Oracle", "orclx"), C("MySQL", "orcl"), C("Orclx Orcl Node", "DBMS")]
    for order in (comps, comps[::-1]):
        (y,) = broader(RuleProposer().propose(order), "Orclx Orcl Node")
        assert (y.value, y.evidence["matched_alias"]) == ("Oracle", "orclx")
    comps = [C("Beta", "shr1", "DBMS"), C("Alpha", "shr2", "DBMS"), C("Shr1 Shr2 Node", "DBMS")]
    for order in (comps, comps[::-1]):
        assert [b.value for b in broader(RuleProposer().propose(order), "Shr1 Shr2 Node")] == ["Alpha"]


def test_canonical_wins_over_an_equally_long_alias_of_the_same_candidate():
    # canonical 'Oracle' and variant 'Orcale' are both 1 token / 6 chars and both occur in the subject
    (b,) = broader(propose(C("Oracle", "Orcale"), C("Orcale Oracle Node", "DBMS")), "Orcale Oracle Node")
    assert b.evidence["matched_alias"] == "Oracle"


def test_alias_candidate_must_have_the_subjects_primary_domain():
    out = propose(C("Oracle", "orx9"), C("Orx9 Box", "리눅스"))
    assert domains(out, "Orx9 Box") == ["Linux"] and broader(out, "Orx9 Box") == []
    out = propose(C("Oracle", "orx9"), C("Orx9 Box", "DBMS"))
    assert [(b.value, b.domain_key) for b in broader(out, "Orx9 Box")] == [("Oracle", "Database")]


def test_alias_link_requires_candidate_canonical_shorter_than_subject_so_no_cycles():
    a = C("Oracle Xaa", "xbk")
    b = C("Xbk Thing", "xaa", "DBMS")
    for order in ([a, b], [b, a]):
        out = RuleProposer().propose(order)
        assert [d for d in out if d.kind == "component_broader"] == []


def test_alias_rule_is_input_order_independent():
    comps = [C("Kubernetes", "k8s"), C("SKE_K8S", "SKE Kubernetes"), C("Oracle", "orcl"), C("Oracle RAC"),
             C("Orcl Standby Site", "DBMS")]

    def key(ds):
        return sorted((d.kind, d.subject, d.value, d.domain_key, repr(sorted(d.evidence.items()))) for d in ds)

    assert key(RuleProposer().propose(comps)) == key(RuleProposer().propose(list(reversed(comps))))


# ---------------------------------------------------------------- canonical precedence (review I1a)

def _old_parents(components):
    """The pre-alias rule (PR 2): canonical names only, longest tokens -> chars -> casefold. subject -> parent."""
    from app.ontology_review.proposers import _rule_domains

    info = [(c, _rule_domains(c), tokenize(c.canonical)) for c in components if c.canonical.strip()]
    out = {}
    for c, doms, toks in info:
        if not doms or not toks:
            continue
        primary = next(iter(doms))
        best = None
        for other, odoms, otoks in info:
            if other.canonical == c.canonical or not token_contains(otoks, toks) or primary not in odoms:
                continue
            key = (-len(otoks), -len(other.canonical), other.canonical.casefold(), other.canonical)
            if best is None or key < best[0]:
                best = (key, other.canonical)
        if best:
            out[c.canonical] = best[1]
    return out


def test_canonical_parent_beats_a_longer_alias_match():
    out = propose(C("Oracle"), C("Zeta Suite", "update node", "DBMS"), C("Oracle Zeta Update Node", "DBMS"))
    (b,) = broader(out, "Oracle Zeta Update Node")
    assert b.value == "Oracle" and b.evidence["matched_alias"] == "Oracle"


def test_alias_is_used_only_when_no_canonical_candidate_exists():
    out = propose(C("Kubernetes", "k8s"), C("SKE_K8S", "SKE Kubernetes"))
    assert [(b.value, b.evidence["matched_alias"]) for b in broader(out, "SKE_K8S")] == [("Kubernetes", "k8s")]
    out = propose(C("Kubernetes", "k8s"), C("Docker"), C("Docker K8S Node"))
    assert [b.value for b in broader(out, "Docker K8S Node")] == ["Docker"]  # canonical Docker, not alias k8s


def test_realistic_set_old_parent_subjects_keep_the_identical_parent_and_new_links_are_parentless_only():
    import json
    import pathlib

    raw = json.loads((pathlib.Path(__file__).parent / "data" / "ontology_alias_realistic_set.json").read_text("utf-8"))
    comps = [Component(t["canonical"], tuple(t.get("variants", []))) for t in raw["terms"]]
    old = _old_parents(comps)
    new = {d.subject: d for d in RuleProposer().propose(comps) if d.kind == "component_broader"}
    assert old, "fixture must contain subjects that had a parent before"
    for subject, parent in old.items():
        assert new[subject].value == parent, subject
    added = set(new) - set(old)
    assert added, "fixture must exercise at least one alias-only link"
    for s in added:
        assert new[s].evidence["matched_alias"] != new[s].value  # reached through a variant
    assert set(old) <= set(new)


def test_flag_off_equivalence_with_variants_present_for_every_old_parent_subject():
    # variants everywhere, longer aliases than canonicals: old parents must not move
    comps = [C("Linux", "리눅스", "gnu linux kernel"), C("Linux Kernel", "kernel", "linux kernel"),
             C("RHEL", "Red Hat Enterprise Linux", "redhat linux"), C("RHEL 8 Kernel Update", "리눅스")]
    old = _old_parents(comps)
    new = {d.subject: d.value for d in RuleProposer().propose(comps) if d.kind == "component_broader"}
    for s, p in old.items():
        assert new[s] == p


def test_matched_alias_is_stored_normalized_but_does_not_touch_the_fingerprint():
    import unicodedata

    messy = "  " + unicodedata.normalize("NFD", "넷앱") + "  클러스터 "
    out = propose(C("Oracle", messy), C("Pre 넷앱 클러스터 Post", "DBMS"))
    (b,) = broader(out, "Pre 넷앱 클러스터 Post")
    assert b.evidence["matched_alias"] == unicodedata.normalize("NFC", "넷앱 클러스터")
    assert b.fingerprint_evidence == {"rule": "name_containment", "contained": "Oracle", "primary_domain": "Database"}
