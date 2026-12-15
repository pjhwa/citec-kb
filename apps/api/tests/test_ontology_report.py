from __future__ import annotations

from app.ontology.report import build_report, render_markdown
from app.ontology.validator import RuleResult


def _results():
    return [
        RuleResult("UNDECLARED_REL", "error", 0, []),
        RuleResult("DOMAIN_RANGE:HAS_COMPONENT", "warn", 5,
                   [{"src": "doc-1", "dst": "comp-1"}]),
        RuleResult("C-REL-TAG", "warn", 2, []),
        RuleResult("GHOST_NODE", "warn", 0, [], error="RuntimeError: boom"),
        RuleResult("MISSING_KEY:Component", "info", 1, [{"node": "4:x:1"}]),
    ]


def test_build_report_sums_violations_per_severity():
    report = build_report(
        _results(), schema_version=1, graph_generation="gen-42",
        checked_at="2026-12-15T00:00:00+00:00",
    )
    assert report["schema_version"] == 1
    assert report["graph_generation"] == "gen-42"
    assert report["checked_at"] == "2026-12-15T00:00:00+00:00"
    assert report["summary"] == {"info": 1, "warn": 7, "error": 0}
    assert report["errored_rules"] == ["GHOST_NODE"]
    assert [r["id"] for r in report["rules"]] == [r.id for r in _results()]
    by_id = {r["id"]: r for r in report["rules"]}
    assert by_id["DOMAIN_RANGE:HAS_COMPONENT"]["samples"] == [{"src": "doc-1", "dst": "comp-1"}]
    assert by_id["DOMAIN_RANGE:HAS_COMPONENT"]["count"] == 5
    assert by_id["GHOST_NODE"]["error"] == "RuntimeError: boom"
    assert "error" not in by_id["UNDECLARED_REL"]


def test_build_report_error_severity_is_summed_separately():
    report = build_report(
        [RuleResult("A", "error", 3, []), RuleResult("B", "warn", 4, [])],
        schema_version=2, graph_generation=None, checked_at="t",
    )
    assert report["summary"] == {"info": 0, "warn": 4, "error": 3}
    assert report["errored_rules"] == []


def test_render_markdown_lists_violations_errors_first_and_skips_clean_rules():
    report = build_report(_results(), schema_version=1, graph_generation=None,
                          checked_at="2026-12-15T00:00:00+00:00")
    md = render_markdown(report)
    assert "schema v1" in md
    assert "DOMAIN_RANGE:HAS_COMPONENT" in md
    assert "doc-1" in md
    assert "GHOST_NODE" in md and "RuntimeError: boom" in md
    assert "UNDECLARED_REL" not in md          # 위반 0건, 오류 없음 → 생략
    assert md.index("DOMAIN_RANGE:HAS_COMPONENT") < md.index("MISSING_KEY:Component")  # warn > info
    assert "graph generation: n/a" in md
    assert "(4개)" in md  # DOMAIN_RANGE, C-REL-TAG, GHOST_NODE, MISSING_KEY


def test_render_markdown_ordering_severity_then_count_then_id():
    results = [
        RuleResult("Z_INFO_BIG", "info", 100, []),
        RuleResult("B_WARN_SMALL", "warn", 1, []),
        RuleResult("A_WARN_SMALL", "warn", 1, []),
        RuleResult("C_WARN_BIG", "warn", 9, []),
        RuleResult("D_ERROR_TINY", "error", 1, []),
    ]
    md = render_markdown(build_report(
        results, schema_version=1, graph_generation="g", checked_at="t"))
    order = [md.index(i) for i in
             ("D_ERROR_TINY", "C_WARN_BIG", "A_WARN_SMALL", "B_WARN_SMALL", "Z_INFO_BIG")]
    assert order == sorted(order)
    assert "graph generation: g" in md


def test_render_markdown_clean_report_says_none():
    md = render_markdown(build_report(
        [RuleResult("OK", "error", 0, [])], schema_version=1, graph_generation=None,
        checked_at="t"))
    assert "(0개)" in md and "없음" in md
    assert "### OK" not in md


def test_build_report_passes_schema_version_and_all_samples_through():
    rows = [{"n": 1}, {"n": 2}, {"n": 3}]
    report = build_report(
        [RuleResult("R", "warn", 3, rows)], schema_version=7, graph_generation=None,
        checked_at="t")
    assert report["schema_version"] == 7
    assert report["rules"][0]["samples"] == rows


def test_render_markdown_heading_table_order_and_trailing_newline():
    report = build_report(_results(), schema_version=1, graph_generation=None,
                          checked_at="t")
    md = render_markdown(report)
    assert "### DOMAIN_RANGE:HAS_COMPONENT — warn — 5건" in md
    assert md.index("| error |") < md.index("| warn |") < md.index("| info |")
    assert md.endswith("\n") and not md.endswith("\n\n")
    assert "- {'src': 'doc-1', 'dst': 'comp-1'}" in md
