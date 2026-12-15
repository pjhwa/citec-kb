"""Operator CLI: python -m app.ontology_review.cli generate [--dry-run] | experts add|remove|list.

Exit code 0 on success, 1 on OntologyError (message on stderr), 2 on usage errors (argparse).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from dataclasses import asdict
from typing import Optional, Sequence

from app.db.session import session_scope
from app.ontology_review import service as svc
from app.ontology_review.factory import build_proposers
from app.ontology_review.proposers import generate_proposals
from app.ontology_review.service import OntologyError


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app.ontology_review.cli", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("generate", help="run the proposers and store new proposals")
    g.add_argument("--dry-run", action="store_true", help="count what would be created; write nothing")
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


def _cmd_generate(dry_run: bool) -> None:
    from app.settings import get_settings

    proposers = build_proposers(get_settings())
    with session_scope() as s:
        rep = generate_proposals(s, proposers, dry_run=dry_run)
    d = asdict(rep)
    per = " ".join(f"{k}={v}" for k, v in sorted(d.pop("per_domain").items())) or "-"
    head = "[dry-run] " if dry_run else ""
    print(head + " ".join(f"{k}={v}" for k, v in d.items()) + f"  per_domain: {per}")


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "generate":
            _cmd_generate(args.dry_run)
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
    return 0


if __name__ == "__main__":
    sys.exit(main())
