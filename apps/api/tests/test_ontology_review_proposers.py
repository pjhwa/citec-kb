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
