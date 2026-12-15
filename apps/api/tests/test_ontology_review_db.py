"""Ontology review tables against a scratch Postgres (migration 0027).

DB tests need CONFLUENCE_SYNC_TEST_DATABASE_URL (scripts/scratch_db_test.sh pattern) and skip without it.
The two schema-only tests at the top need no DB.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from pathlib import Path

import pytest

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
if _DSN:
    os.environ["DATABASE_URL"] = _DSN

needs_db = pytest.mark.skipif(not _DSN, reason="needs scratch DB")

from sqlalchemy import inspect, text  # noqa: E402
from sqlalchemy.exc import DBAPIError, IntegrityError  # noqa: E402

from app.frames.citec_taxonomy import CITEC_DOMAINS  # noqa: E402

_API = Path(__file__).resolve().parents[1]
_MIG = _API / "alembic" / "versions" / "20261215_0027_ontology_review.py"


def _load_migration():
    spec = importlib.util.spec_from_file_location("mig_0027", _MIG)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_seed_equals_taxonomy_and_has_eleven_domains():
    mod = _load_migration()
    assert list(mod._DOMAINS) == list(CITEC_DOMAINS)
    assert len(mod._DOMAINS) == 11
    assert mod.revision == "20261215_0027"
    assert mod.down_revision == "20261114_0026"


def test_0027_is_head_or_an_ancestor_of_head():
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(_API / "alembic.ini"))
    cfg.set_main_option("script_location", str(_API / "alembic"))
    sd = ScriptDirectory.from_config(cfg)
    heads = sd.get_heads()
    assert len(heads) == 1
    ancestry = {r.revision for r in sd.walk_revisions(base="base", head=heads[0])}
    assert "20261215_0027" in ancestry


# ------------------------------------------------------------------ DB

@pytest.fixture()
def db():
    from app.db.session import session_scope

    def _clean(s):
# ontology_verdicts has a BEFORE TRUNCATE guard (append-only): test cleanup disables user triggers briefly.
        s.execute(text("ALTER TABLE ontology_verdicts DISABLE TRIGGER USER"))
        s.execute(text("TRUNCATE ontology_nonces, ontology_verdicts, ontology_proposals, ontology_experts CASCADE"))
        s.execute(text("ALTER TABLE ontology_verdicts ENABLE TRIGGER USER"))

    with session_scope() as s:
        _clean(s)
    yield session_scope
    with session_scope() as s:
        _clean(s)


def _proposal(s, *, kind="component_domain", subject="Oracle", value="Database", domain="Database",
              status="proposed", proposer="rule") -> str:
    pid = uuid.uuid4().hex
    s.execute(
        text("INSERT INTO ontology_proposals (id, kind, subject, value, domain_key, status, proposer_kind, fingerprint) "
             "VALUES (:i, :k, :s, :v, :d, :st, :pk, :fp)"),
        {"i": pid, "k": kind, "s": subject, "v": value, "d": domain, "st": status, "pk": proposer, "fp": "f" * 64},
    )
    return pid


def _verdict(s, pid, verdict="confirm") -> str:
    vid = uuid.uuid4().hex
    s.execute(
        text("INSERT INTO ontology_verdicts (id, proposal_id, verdict, decided_by, auth_via) "
             "VALUES (:i, :p, :v, 'kim', 'anonymous')"),
        {"i": vid, "p": pid, "v": verdict},
    )
    return vid


@needs_db
def test_domains_seeded_exactly(db):
    with db() as s:
        rows = s.execute(text("SELECT key, label, sort_order, active FROM ontology_domains ORDER BY sort_order")).all()
    assert [(r.key, r.sort_order, r.active) for r in rows] == [(k, i, True) for i, k in enumerate(CITEC_DOMAINS)]
    assert [r.label for r in rows] == list(CITEC_DOMAINS)


@needs_db
@pytest.mark.parametrize("stmt", ["UPDATE ontology_verdicts SET rationale = 'x' WHERE id = :v",
                                  "DELETE FROM ontology_verdicts WHERE id = :v"])
def test_verdicts_are_immutable(db, stmt):
    with db() as s:
        pid = _proposal(s)
        vid = _verdict(s, pid)
    with pytest.raises(DBAPIError) as ei:
        with db() as s:
            s.execute(text(stmt), {"v": vid})
    assert "append-only" in str(ei.value)
    with db() as s:
        row = s.execute(text("SELECT rationale, verdict FROM ontology_verdicts WHERE id=:v"), {"v": vid}).one()
    assert (row.rationale, row.verdict) == (None, "confirm")


@needs_db
def test_verdict_insert_allowed_and_proposal_delete_restricted(db):
    with db() as s:
        pid = _proposal(s)
        _verdict(s, pid)
    with pytest.raises(IntegrityError):  # verdict history keeps its proposal (RESTRICT)
        with db() as s:
            s.execute(text("DELETE FROM ontology_proposals WHERE id=:p"), {"p": pid})


@needs_db
@pytest.mark.parametrize("override", [{"kind": "bogus"}, {"status": "bogus"}, {"proposer": "bogus"}])
def test_proposal_check_constraints(db, override):
    with pytest.raises(IntegrityError):
        with db() as s:
            _proposal(s, **override)


@needs_db
def test_verdict_check_constraint(db):
    with db() as s:
        pid = _proposal(s)
    with pytest.raises(IntegrityError):
        with db() as s:
            _verdict(s, pid, verdict="approve")
    for v in ("confirm", "reject", "modify", "revoke"):  # all four allowed values accepted
        with db() as s:
            _verdict(s, pid, verdict=v)
    with db() as s:
        assert s.execute(text("SELECT count(*) FROM ontology_verdicts")).scalar_one() == 4


@needs_db
def test_all_allowed_enum_values_accepted(db):
    with db() as s:
        for i, st in enumerate(("proposed", "rejected", "revoked", "superseded", "confirmed")):
            _proposal(s, subject=f"S{i}", status=st)
        for i, k in enumerate(("llm", "human")):
            _proposal(s, subject=f"P{i}", proposer=k)
        _proposal(s, kind="component_broader", subject="X", value="Oracle")
    with db() as s:
        assert s.execute(text("SELECT count(*) FROM ontology_proposals")).scalar_one() == 8


@needs_db
def test_partial_unique_open_proposal(db):
    with db() as s:
        first = _proposal(s)
    with pytest.raises(IntegrityError):  # second open (proposed) duplicate
        with db() as s:
            _proposal(s)
    with db() as s:
        s.execute(text("UPDATE ontology_proposals SET status='confirmed' WHERE id=:i"), {"i": first})
    with pytest.raises(IntegrityError):  # confirmed still blocks
        with db() as s:
            _proposal(s)
    with db() as s:
        s.execute(text("UPDATE ontology_proposals SET status='rejected' WHERE id=:i"), {"i": first})
    with db() as s:  # closed rows free the slot; many closed duplicates are fine
        _proposal(s)
        _proposal(s, status="rejected")
        _proposal(s, status="revoked")
    with pytest.raises(IntegrityError):  # and the new open one blocks again
        with db() as s:
            _proposal(s)
    with db() as s:  # different value / kind are different slots
        _proposal(s, value="Middleware", domain="Middleware")
        _proposal(s, kind="component_broader", value="Database")


@needs_db
def test_foreign_keys_and_expert_unique(db):
    with pytest.raises(IntegrityError):
        with db() as s:
            _proposal(s, domain="NoSuchDomain")
    with pytest.raises(IntegrityError):
        with db() as s:
            s.execute(text("INSERT INTO ontology_experts (domain_key, principal_name, principal_key, added_by) VALUES ('Nope','a','a','x')"))
    with db() as s:
        s.execute(text("INSERT INTO ontology_experts (domain_key, principal_name, principal_key, added_by) VALUES ('Linux','kim','kim','adm')"))
        s.execute(text("INSERT INTO ontology_experts (domain_key, principal_name, principal_key, added_by) VALUES ('Database','kim','kim','adm')"))
    with pytest.raises(IntegrityError):
        with db() as s:
            s.execute(text("INSERT INTO ontology_experts (domain_key, principal_name, principal_key, added_by) VALUES ('Linux','kim','kim','adm')"))
    with pytest.raises(IntegrityError):  # nonce must reference a proposal
        with db() as s:
            s.execute(text("INSERT INTO ontology_nonces (id, proposal_id, expires_at) VALUES ('n1','missing', now())"))


@needs_db
def test_orm_models_match_migration(db):
    from sqlalchemy import select

    from app.db.base import Base
    from app.db import models  # noqa: F401
    from app.db.models import OntologyDomain, OntologyProposal

    with db() as s:
        p = OntologyProposal(kind="component_domain", subject="Oracle", value="Database", domain_key="Database",
                             proposer_kind="rule", fingerprint="f" * 64)
        s.add(p)
        s.flush()
        pid = p.id
    with db() as s:
        got = s.scalar(select(OntologyProposal).where(OntologyProposal.id == pid))
        assert got.status == "proposed" and got.evidence == {} and got.proposer_detail == {}
        assert got.confidence is None and got.current_value is None and got.created_at is not None
        assert len(s.scalars(select(OntologyDomain)).all()) == 11
    insp = inspect(db().__enter__().get_bind())
    for name in ("ontology_domains", "ontology_experts", "ontology_proposals", "ontology_verdicts", "ontology_nonces"):
        t = Base.metadata.tables[name]
        cols = {c["name"]: c["nullable"] for c in insp.get_columns(name)}
        assert cols == {c.name: c.nullable for c in t.columns}, name


@needs_db
def test_truncate_of_verdicts_is_blocked(db):
    with db() as s:
        pid = _proposal(s)
        vid = _verdict(s, pid)
    for stmt in ("TRUNCATE ontology_verdicts", "TRUNCATE ontology_proposals, ontology_verdicts CASCADE"):
        with pytest.raises(DBAPIError) as ei:
            with db() as s:
                s.execute(text(stmt))
        assert "append-only" in str(ei.value) and "TRUNCATE" in str(ei.value)
    with db() as s:
        assert s.execute(text("SELECT id FROM ontology_verdicts")).scalars().all() == [vid]


@needs_db
def test_expert_unique_on_principal_key_not_name(db):
    ins = ("INSERT INTO ontology_experts (domain_key, principal_name, principal_key, added_by) "
           "VALUES ('Linux', :n, :k, 'a')")
    with db() as s:
        s.execute(text(ins), {"n": "Kim  Lee", "k": "kim lee"})
    with pytest.raises(IntegrityError):  # same key, different display
        with db() as s:
            s.execute(text(ins), {"n": "kim lee", "k": "kim lee"})
    with db() as s:  # same display name, different key is not the old unique anymore
        s.execute(text(ins), {"n": "Kim  Lee", "k": "other"})
    with pytest.raises(IntegrityError):
        with db() as s:
            s.execute(text("INSERT INTO ontology_experts (domain_key, principal_name, added_by) VALUES ('Linux','z','a')"))


@needs_db
def test_superseded_by_fk_nulls_on_delete(db):
    with db() as s:
        new = _proposal(s, subject="N")
        old = _proposal(s, subject="O", status="superseded")
        s.execute(text("UPDATE ontology_proposals SET superseded_by=:n WHERE id=:o"), {"n": new, "o": old})
    with db() as s:
        s.execute(text("DELETE FROM ontology_proposals WHERE id=:n"), {"n": new})
    with db() as s:
        assert s.execute(text("SELECT superseded_by FROM ontology_proposals WHERE id=:o"), {"o": old}).scalar_one() is None
    with pytest.raises(IntegrityError):
        with db() as s:
            s.execute(text("UPDATE ontology_proposals SET superseded_by='missing' WHERE id=:o"), {"o": old})
