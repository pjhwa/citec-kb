"""감사 결과 → 리포트 dict(JSON)와 마크다운."""

from __future__ import annotations

from typing import Any

from app.ontology.loader import SEVERITIES
from app.ontology.validator import RuleResult

_RANK = {"error": 0, "warn": 1, "info": 2}


def build_report(
    results: list[RuleResult], *, schema_version: int, graph_generation: str | None,
    checked_at: str,
) -> dict[str, Any]:
    summary = {s: 0 for s in SEVERITIES}
    for r in results:
        summary[r.severity] += r.count
    rules = []
    for r in results:
        entry: dict[str, Any] = {
            "id": r.id, "severity": r.severity, "count": r.count, "samples": r.samples,
        }
        if r.error:
            entry["error"] = r.error
        rules.append(entry)
    return {
        "schema_version": schema_version,
        "graph_generation": graph_generation,
        "checked_at": checked_at,
        "summary": summary,
        "errored_rules": [r.id for r in results if r.error],
        "rules": rules,
    }


def render_markdown(report: dict[str, Any]) -> str:
    gen = report["graph_generation"] if report["graph_generation"] is not None else "n/a"
    lines = [
        f"# Ontology audit (schema v{report['schema_version']})",
        "",
        f"- checked_at: {report['checked_at']}",
        f"- graph generation: {gen}",
        "",
        "| severity | violations |",
        "|---|---|",
    ]
    for severity in ("error", "warn", "info"):
        lines.append(f"| {severity} | {report['summary'][severity]} |")

    flagged = sorted(
        (r for r in report["rules"] if r["count"] > 0 or r.get("error")),
        key=lambda r: (_RANK[r["severity"]], -r["count"], r["id"]),
    )
    lines += ["", f"## 위반/오류가 있는 규칙 ({len(flagged)}개)", ""]
    if not flagged:
        lines.append("없음")
    for r in flagged:
        lines.append(f"### {r['id']} — {r['severity']} — {r['count']}건")
        if r.get("error"):
            lines.append(f"- 실행 오류: {r['error']}")
        for sample in r["samples"]:
            lines.append(f"- {sample}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
