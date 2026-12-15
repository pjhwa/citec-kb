"""checkitem_sync: 순수 로직(파일 스캔·안전장치) + DB 통합(비교·폐기·전체 실행).

DB 테스트는 scratch DB 가 필요하다: scripts/scratch_db_test.sh tests/test_checkitem_sync.py
"""

from __future__ import annotations

import json
import os

import pytest

from app.ingest import checkitem_sync as cs

_DSN = os.environ.get("CONFLUENCE_SYNC_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not _DSN, reason="set CONFLUENCE_SYNC_TEST_DATABASE_URL")


def _item(code, lang="KO", subject="s", **kw):
    d = {"Code": code, "LANG": lang, "Area": "Linux", "Subject": subject, "점검방법": "m", "점검기준": "c",
         "취약시 문제점": "r", "개선방안": "f"}
    d.update(kw)
    return d


def _write(raw, name, items):
    d = raw / "checkitems"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(items, ensure_ascii=False), encoding="utf-8")


def test_scan_files_counts_per_lang_and_flags_bad_json(tmp_path):
    _write(tmp_path, "a_KO.json", [_item("A1"), _item("A2")])
    _write(tmp_path, "a_EN.json", [_item("A1", "EN")])
    (tmp_path / "checkitems" / "broken.json").write_text("{not json", encoding="utf-8")
    rows = {r["name"]: r for r in cs.scan_files(tmp_path)}
    assert rows["a_KO.json"]["counts"] == {"KO": 2}
    assert rows["a_EN.json"]["counts"] == {"EN": 1}
    assert rows["broken.json"]["error"]


def _diff(**per_lang):
    return {"files": [{"name": "x"}], "per_lang": per_lang, "removed": [], "removed_total": 0}


def test_guards():
    ok = {"json": 100, "db": 100, "added": 0, "changed": 0, "unchanged": 100, "removed": 0}
    assert cs.check_guards(_diff(KO=ok)) is None
    assert "폴더" in cs.check_guards({"files": [], "per_lang": {}, "removed": [], "removed_total": 0})
    assert "EN" in cs.check_guards(_diff(KO=ok, EN={**ok, "json": 0, "removed": 100}))
    assert "삭제" in cs.check_guards(_diff(KO={**ok, "json": 70, "removed": 30}))
    assert cs.check_guards(_diff(KO={**ok, "json": 70, "removed": 30}), max_drop_ratio=0.5) is None


# ---------------- DB ----------------
@pytest.fixture
def db(tmp_path):
    if not _DSN:
        pytest.skip("no scratch db")
    os.environ["DATABASE_URL"] = _DSN
    from app.db import session as s
    from app.settings import get_settings

    for f in (s.get_engine, s.get_session_factory, get_settings):
        f.cache_clear()
    yield tmp_path
    from app.db.models import Checkitem, Document
    from app.db.session import session_scope

    with session_scope() as ses:
        ses.query(Checkitem).delete()
        ses.query(Document).filter(Document.source_type == "checkitem").delete()
    for f in (s.get_engine, s.get_session_factory, get_settings):
        f.cache_clear()


def _ingest(raw):
    from app.ingest.pipeline import run_ingest

    return run_ingest(raw, sources=["checkitem"])


@needs_db
def test_diff_added_changed_unchanged_removed(db):
    _write(db, "old_KO.json", [_item("A"), _item("B"), _item("C")])
    _write(db, "old_EN.json", [_item("A", "EN"), _item("B", "EN"), _item("C", "EN")])
    _ingest(db)
    (db / "checkitems" / "old_KO.json").unlink()
    (db / "checkitems" / "old_EN.json").unlink()
    _write(db, "new_KO.json", [_item("A"), _item("B", subject="changed"), _item("D")])
    _write(db, "new_EN.json", [_item("A", "EN"), _item("B", "EN", subject="changed"), _item("D", "EN")])
    d = cs.compute_diff(db)
    ko = d["per_lang"]["KO"]
    assert (ko["added"], ko["changed"], ko["unchanged"], ko["removed"]) == (1, 1, 1, 1)
    assert [r["code"] for r in d["removed"] if r["lang"] == "KO"] == ["C"]
    assert [r["code"] for r in d["removed"] if r["lang"] == "EN"] == ["C#EN"]


@needs_db
def test_retire_dry_run_changes_nothing_then_apply(db):
    _write(db, "KO.json", [_item(f"C{i}") for i in range(10)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(10)])
    _ingest(db)
    _write(db, "KO.json", [_item(f"C{i}") for i in range(9)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(9)])
    from app.db.models import Checkitem, Document
    from app.db.session import session_scope

    r = cs.retire_removed(db, apply=False, max_drop_ratio=0.2)
    assert r == {"removed": 2, "applied": False}
    with session_scope() as s:
        assert s.query(Checkitem).count() == 20
    r = cs.retire_removed(db, apply=True, max_drop_ratio=0.2)
    assert r["applied"] and r["removed"] == 2
    with session_scope() as s:
        assert s.query(Checkitem).count() == 18
        assert s.query(Checkitem).filter(Checkitem.code == "C9").count() == 0
        assert s.query(Document).filter(Document.source_type == "checkitem", Document.status == "archived").count() == 2


@needs_db
def test_retire_guard_blocks_mass_delete(db):
    _write(db, "KO.json", [_item(f"C{i}") for i in range(10)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(10)])
    _ingest(db)
    _write(db, "KO.json", [_item("C0")])  # 90% 삭제
    from app.db.models import Checkitem
    from app.db.session import session_scope

    with pytest.raises(cs.SyncAborted):
        cs.retire_removed(db, apply=True)
    with session_scope() as s:
        assert s.query(Checkitem).count() == 20


@needs_db
def test_full_sync_runs_ingest_embed_retire_in_order(db, monkeypatch):
    _write(db, "KO.json", [_item(f"C{i}") for i in range(10)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(10)])
    _ingest(db)
    _write(db, "KO.json", [_item(f"C{i}", subject="v2") for i in range(9)] + [_item("N1")])
    _write(db, "EN.json", [_item(f"C{i}", "EN", subject="v2") for i in range(9)] + [_item("N1", "EN")])
    calls = []
    import app.embed.job as ej

    monkeypatch.setattr(ej, "embed_pending_chunks", lambda **kw: calls.append(kw) or {"embedded": 5, "errors": 0})
    out = cs.run_full_sync(db)
    assert calls == [{"source_type": "checkitem", "batch_size": 16}]
    assert out["ingest"]["updated"] >= 18 and out["ingest"]["inserted"] == 2
    assert out["retire"]["applied"] and out["retire"]["removed"] == 2
    from app.db.models import Checkitem
    from app.db.session import session_scope

    with session_scope() as s:
        assert s.query(Checkitem).filter(Checkitem.code == "C9").count() == 0
        assert s.query(Checkitem).filter(Checkitem.code == "N1").count() == 1
        assert s.query(Checkitem).filter(Checkitem.code == "C0").one().subject == "v2"


@needs_db
def test_full_sync_embed_errors_skip_retire(db, monkeypatch):
    _write(db, "KO.json", [_item(f"C{i}") for i in range(10)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(10)])
    _ingest(db)
    _write(db, "KO.json", [_item(f"C{i}") for i in range(9)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(9)])
    import app.embed.job as ej

    monkeypatch.setattr(ej, "embed_pending_chunks", lambda **kw: {"embedded": 0, "errors": 3})
    out = cs.run_full_sync(db)
    assert out["aborted"] and "임베딩" in out["reason"] and "retire" not in out
    from app.db.models import Checkitem
    from app.db.session import session_scope

    with session_scope() as s:
        assert s.query(Checkitem).count() == 20


@needs_db
def test_full_sync_guard_aborts_before_any_change(db):
    _write(db, "KO.json", [_item(f"C{i}") for i in range(10)])
    _write(db, "EN.json", [_item(f"C{i}", "EN") for i in range(10)])
    _ingest(db)
    _write(db, "KO.json", [_item("C0")])
    out = cs.run_full_sync(db)
    assert out["aborted"] and "삭제" in out["reason"]


# ---------------- API / job wiring (DB 불필요) ----------------
def test_job_type_allowed():
    from app.jobs.queue import ALLOWED_TYPES

    assert "checkitem_sync" in ALLOWED_TYPES


def test_sync_routes_not_shadowed_by_code_route(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(cs, "compute_diff", lambda raw: {
        "files": [{"name": "k.json", "size": 1, "mtime": "x", "counts": {"KO": 1}, "error": None}],
        "per_lang": {"KO": {"json": 1, "db": 1, "added": 0, "changed": 0, "unchanged": 1, "removed": 0}},
        "removed": [], "removed_total": 0, "removed_truncated": False,
    })
    c = TestClient(app)
    r = c.get("/v1/checkitems/_sync/preview")
    assert r.status_code == 200 and r.json()["ok"] is True
    monkeypatch.setattr(cs, "run_full_sync", lambda raw: {"aborted": True, "reason": "x"})
    r = c.post("/v1/checkitems/_sync/run")
    assert r.status_code == 200 and r.json() == {"aborted": True, "reason": "x"}
