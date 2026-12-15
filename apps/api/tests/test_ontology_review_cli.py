"""ontology_review CLI: argument parsing (no DB) and behaviour against a scratch Postgres (DB tests skip without it)."""

from __future__ import annotations

import os

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

needs_db = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from app.ontology_review import cli  # noqa: E402

LEX = ("Oracle", "Oracle RAC", "MySQL")


# ------------------------------------------------------------------ parsing (no DB)

def test_parser_generate_flags():
    p = cli.build_parser()
    a = p.parse_args(["generate"])
    assert (a.cmd, a.dry_run) == ("generate", False)
    assert p.parse_args(["generate", "--dry-run"]).dry_run is True


def test_parser_experts_subcommands():
    p = cli.build_parser()
    a = p.parse_args(["experts", "add", "Linux", "Kim Min", "--by", "root"])
    assert (a.cmd, a.experts_cmd, a.domain, a.name, a.by) == ("experts", "add", "Linux", "Kim Min", "root")
    a = p.parse_args(["experts", "add", "Linux", "Kim"])
    assert a.by is None
    a = p.parse_args(["experts", "remove", "Linux", "Kim"])
    assert (a.experts_cmd, a.domain, a.name) == ("remove", "Linux", "Kim")
    assert p.parse_args(["experts", "list"]).domain is None
    assert p.parse_args(["experts", "list", "Linux"]).domain == "Linux"


@pytest.mark.parametrize("argv", [[], ["bogus"], ["experts"], ["experts", "add", "Linux"], ["experts", "remove"],
                                  ["generate", "--no-such-flag"], ["generate", "extra"]])
def test_parser_rejects_bad_usage(argv):
    with pytest.raises(SystemExit) as ei:
        cli.build_parser().parse_args(argv)
    assert ei.value.code == 2


# ------------------------------------------------------------------ behaviour (DB)

@pytest.fixture()
def db():
    from sqlalchemy import text

    from app.db.session import session_scope

    def _c():
        with session_scope() as s:
            s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
            s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
            s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))
            s.execute(text("DELETE FROM lexicon_terms WHERE canonical = ANY(:n)"), {"n": list(LEX)})

    _c()
    with session_scope() as s:
        for n in LEX:
            s.execute(text("INSERT INTO lexicon_terms (canonical, variants) VALUES (:c, '{}') ON CONFLICT DO NOTHING"),
                      {"c": n})
    yield
    _c()


def _count():
    from app.ontology_review import service as svc

    return svc.list_proposals()["total"]


@needs_db
def test_generate_dry_run_prints_counts_and_writes_nothing(db, capsys):
    assert cli.main(["generate", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry-run" in out and "created=4" in out and "Database=4" in out
    assert _count() == 0


@needs_db
def test_generate_writes_then_is_idempotent(db, capsys):
    assert cli.main(["generate"]) == 0
    out = capsys.readouterr().out
    assert "dry-run" not in out and "created=4" in out and "skipped_duplicate=0" in out
    assert _count() == 4
    assert cli.main(["generate"]) == 0
    out = capsys.readouterr().out
    assert "created=0" in out and "skipped_duplicate=4" in out and _count() == 4


@needs_db
def test_experts_add_list_remove(db, capsys):
    from app.ontology_review import service as svc

    assert cli.main(["experts", "add", "Linux", "Kim", "--by", "root"]) == 0
    assert "Linux" in capsys.readouterr().out
    e = svc.list_experts("Linux")
    assert [(x["principal_name"], x["added_by"]) for x in e] == [("Kim", "root")]
    assert cli.main(["experts", "add", "Network", "Lee"]) == 0
    capsys.readouterr()
    assert svc.list_experts("Network")[0]["added_by"] != ""  # default actor, never empty

    assert cli.main(["experts", "list"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert any(l.split("\t")[:2] == ["Linux", "Kim"] for l in lines)
    assert any(l.split("\t")[:2] == ["Network", "Lee"] for l in lines)
    assert cli.main(["experts", "list", "Linux"]) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1 and lines[0].split("\t")[:2] == ["Linux", "Kim"]

    assert cli.main(["experts", "remove", "Linux", "kim"]) == 0
    capsys.readouterr()
    assert svc.list_experts("Linux") == []


@needs_db
@pytest.mark.parametrize("argv,needle", [
    (["experts", "add", "NoSuchDomain", "Kim"], "NoSuchDomain"),
    (["experts", "remove", "Linux", "Ghost"], "expert not found"),
    (["experts", "add", "Linux", "bad\x00name"], "control characters"),
    (["experts", "add", "Linux", "n" * 500], "too long"),
    (["experts", "list", "D" * 500], "too long"),
])
def test_ontology_error_exits_1_with_message_on_stderr(db, capsys, argv, needle):
    assert cli.main(argv) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and needle in cap.err
    assert "Traceback" not in cap.err
