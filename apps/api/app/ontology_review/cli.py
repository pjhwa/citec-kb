"""Operator CLI: python -m app.ontology_review.cli generate [--dry-run] [--no-llm|--llm] [--no-llm-broader] [--retry-llm] | experts add|remove|list
| project [--dry-run] [--yes] [--allow-large-removal] | verify [--strict].

Exit codes: 0 ok, 1 error (message on stderr), 2 usage (argparse), 3 projection lock busy (nothing written),
4 projection disabled (ONTOLOGY_PROJECT_ENABLED off; nothing written),
5 removal guard (nothing written; --allow-large-removal overrides). `project` without --yes prints the targets and the
plan and exits 2 without writing. `verify` exits 0 even when it finds
differences unless --strict is given (then 1).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import asdict
from typing import Optional, Sequence

from app.db.session import session_scope
from app.ontology_review import projector
from app.ontology_review import service as svc
from app.ontology_review.factory import build_proposers
from app.ontology_review.proposers import generate_proposals
from app.ontology_review.service import OntologyError


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.ontology_review.cli", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="run the proposers and store new proposals")
    g.add_argument("--dry-run", action="store_true",
                   help="count what would be created; write nothing (never calls the LLM)")
    g.add_argument("--retry-llm", dest="retry_llm", action="store_true",
                   help="ask the LLM again about components it was already asked (same prompt_version)")
    lg = g.add_mutually_exclusive_group()
    lg.add_argument("--no-llm", dest="llm", action="store_const", const=False, default=None,
                    help="rules only, even when ONTOLOGY_LLM_ENABLED is on")
    lg.add_argument("--llm", dest="llm", action="store_const", const=True,
                    help="use the LLM proposer (the default when ONTOLOGY_LLM_ENABLED is on; cannot enable a "
                         "disabled flag)")
    g.add_argument("--no-llm-broader", dest="no_llm_broader", action="store_true",
                   help="skip only the LLM broader (parent) stage; the domain LLM stage still follows the flags "
                        "(--no-llm skips both)")
    pj = sub.add_parser("project", help="project confirmed facts onto Neo4j (needs ONTOLOGY_PROJECT_ENABLED)")
    pj.add_argument("--dry-run", action="store_true", help="count what would change; read-only, allowed while the flag is off")
    pj.add_argument("--yes", action="store_true", help="apply the plan (without it: print targets and plan, exit 2)")
    pj.add_argument("--allow-large-removal", dest="allow_large_removal", action="store_true",
                    help="allow removing most/all existing CONFIRMED edges (default: abort with exit 5)")
    vf = sub.add_parser("verify", help="compare confirmed facts with the Neo4j CONFIRMED edges (read-only)")
    vf.add_argument("--strict", action="store_true", help="exit 1 when differences or invalid confirmed rows exist")
    ex = sub.add_parser("experts", help="manage the per-domain expert roster")
    es = ex.add_subparsers(dest="experts_cmd", required=True)
    a = es.add_parser("add", help="register (or reactivate) an expert")
    a.add_argument("domain")
    a.add_argument("name")
    a.add_argument("--by", default=None, help="who registers (default: the OS user)")
    r = es.add_parser("remove", help="deactivate an expert (history is kept)")
    r.add_argument("domain")
    r.add_argument("name")
    ls = es.add_parser("list", help="list active experts")
    ls.add_argument("domain", nargs="?", default=None)
    return p


def _default_actor() -> str:
    try:
        return getpass.getuser() or "cli"
    except Exception:  # noqa: BLE001
        return "cli"


def _cmd_generate(dry_run: bool, llm: Optional[bool] = None, retry_llm: bool = False,
                  no_llm_broader: bool = False) -> None:
    from app.settings import get_settings

    proposers = build_proposers(get_settings(), use_llm=llm, use_llm_broader=False if no_llm_broader else None)
    with session_scope() as s:
        rep = generate_proposals(s, proposers, dry_run=dry_run, retry_llm=retry_llm)
    d = asdict(rep)
    per = " ".join(f"{k}={v}" for k, v in sorted(d.pop("per_domain").items())) or "-"
    llm_stats = d.pop("llm")
    head = "[dry-run] " if dry_run else ""
    line = head + " ".join(f"{k}={v}" for k, v in d.items()) + f"  per_domain: {per}"
    if llm_stats is not None:  # only when the LLM stage was configured
        broader = llm_stats.pop("broader", None)
        line += "  llm: " + " ".join(f"{k}={v}" for k, v in sorted(llm_stats.items()))
        if broader is not None:
            line += "  broader: " + " ".join(f"{k}={v}" for k, v in sorted(broader.items()))
    print(line)


EXIT_USAGE = 2
EXIT_LOCK_BUSY = 3
EXIT_DISABLED = 4
EXIT_GUARD = 5


def _print_targets() -> None:
    st = projector.get_settings()
    print(f"neo4j: {projector.neo4j_target(st.neo4j_uri)}")
    print(f"postgres: {projector.postgres_target(st.database_url)}")


def _counts_line(rep, head: str = "") -> str:
    return (head + f"added={rep.added} removed={rep.removed} unchanged={rep.unchanged} "
            f"domains_merged={rep.domains_merged} skipped_missing_component={rep.skipped_missing_component} "
            f"skipped_unknown_domain={rep.skipped_unknown_domain} skipped_cycle={len(rep.skipped_cycle)} "
            f"skipped_conflict={len(rep.skipped_conflict)}")


def _print_skips(rep) -> None:
    for label, names in (("missing_component", rep.missing_components), ("cycle", rep.skipped_cycle),
                         ("conflict", rep.skipped_conflict)):
        for name in names:
            print(f"  {label}\t{name}")


def _cmd_project(dry_run: bool, yes: bool, allow_large_removal: bool) -> int:
    if not dry_run and not projector.get_settings().ontology_project_enabled:
        # Refuse before any connection is attempted, so the answer is the same with or without the neo4j package.
        raise projector.ProjectionDisabled("ONTOLOGY_PROJECT_ENABLED is off; refusing to write (use --dry-run or verify)")
    _print_targets()
    driver = projector.build_driver()
    try:
        plan = projector.project(driver, dry_run=True, allow_large_removal=allow_large_removal)
        if dry_run:
            print(_counts_line(plan, "[dry-run] "))
            _print_skips(plan)
            if plan.guard_blocked:
                print(f"WARNING: {plan.guard_message}")
                print("(a real run would stop with exit 5 unless --allow-large-removal is given)")
            return 0
        print("plan: " + _counts_line(plan))
        if plan.guard_blocked:
            print(f"WARNING: {plan.guard_message}")
        if not yes:
            print("nothing written: re-run with --yes to apply this plan (check the targets above first)", file=sys.stderr)
            return EXIT_USAGE
        rep = projector.project(driver, allow_large_removal=allow_large_removal)
    finally:
        driver.close()
    if rep.skipped_lock:
        print("skipped: another graph sync/projection holds the advisory lock; nothing written", file=sys.stderr)
        return EXIT_LOCK_BUSY
    print(_counts_line(rep))
    _print_skips(rep)
    return 0


def _cmd_verify(strict: bool) -> int:
    _print_targets()
    driver = projector.build_driver()
    try:
        rep = projector.verify(driver)
    finally:
        driver.close()
    print(f"ok={str(rep.ok).lower()} missing_in_graph={len(rep.missing_in_graph)} "
          f"extra_in_graph={len(rep.extra_in_graph)} unprojectable={len(rep.unprojectable)} "
          f"unprojectable_invalid={rep.invalid_count}")
    for label, items in (("missing_in_graph", rep.missing_in_graph), ("extra_in_graph", rep.extra_in_graph),
                         ("unprojectable", rep.unprojectable)):
        for rel, child, target in items:
            print(f"  {label}\t{rel}\t{child}\t{target}")
    for rel, child, target, reason in rep.unprojectable_invalid:
        print(f"  unprojectable_invalid\t{rel}\t{child}\t{target}\t{reason}")
    if rep.invalid_count > len(rep.unprojectable_invalid):
        print(f"  (+{rep.invalid_count - len(rep.unprojectable_invalid)} more invalid rows not listed)")
    return 1 if strict and (not rep.ok or rep.invalid_count > 0) else 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "generate":
            _cmd_generate(args.dry_run, args.llm, args.retry_llm, args.no_llm_broader)
        elif args.cmd == "project":
            return _cmd_project(args.dry_run, args.yes, args.allow_large_removal)
        elif args.cmd == "verify":
            return _cmd_verify(args.strict)
        elif args.experts_cmd == "add":
            e = svc.add_expert(args.domain, args.name, args.by or _default_actor())
            print(f"added\t{e['domain_key']}\t{e['principal_name']}")
        elif args.experts_cmd == "remove":
            e = svc.remove_expert(args.domain, args.name)
            print(f"removed\t{e['domain_key']}\t{e['principal_name']}")
        else:
            for e in svc.list_experts(args.domain):
                print(f"{e['domain_key']}\t{e['principal_name']}\t{e['added_by']}")
    except OntologyError as exc:
        print(f"error: {exc.detail}", file=sys.stderr)
        return 1
    except projector.ProjectionGuardError as exc:
        print(f"aborted: {exc}", file=sys.stderr)
        return EXIT_GUARD
    except projector.ProjectionDisabled as exc:
        print(f"disabled: {exc}", file=sys.stderr)
        return EXIT_DISABLED
    except projector.ProjectionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
