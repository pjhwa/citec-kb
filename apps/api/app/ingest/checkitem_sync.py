"""체크아이템 JSON 갱신: 폴더의 새 KO/EN JSON ↔ DB 비교, 인제스트 → 임베딩 → 삭제 항목 폐기.

admin 화면(데이터 수집 > 체크아이템 갱신)과 CLI(scripts/retire_removed_checkitems.py)가 공유한다.

- compute_diff(): 폴더 JSON과 DB를 비교해 추가/변경/동일/삭제를 센다 (DB 쓰기 없음).
- check_guards(): 파일 누락·잘못된 폴더로 대량 삭제가 나는 사고를 막는 검사.
- retire_removed(): 새 JSON에 없는 (code, lang)을 폐기한다
  (Document archived + chunk 비활성 + 임베딩 삭제 + checkitems 행 삭제).
- run_full_sync(): 위 세 단계를 한 번에 — advisory lock으로 동시 실행 방지.
"""

from __future__ import annotations

import json
import logging
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from sqlalchemy import delete, select, text

from app.db.models import Checkitem, Chunk, Document, Embedding
from app.db.session import get_engine, session_scope

logger = logging.getLogger("citec.ingest.checkitem_sync")

DEFAULT_MAX_DROP_RATIO = 0.2
_LOCK_KEY = 0x63697465635F6369  # "citec_ci" — pg_advisory_lock 은 bigint 1개
_BATCH = 500
_REMOVED_PREVIEW_CAP = 500


class SyncAborted(Exception):
    """안전장치에 걸려 아무것도 바꾸지 않고 중단."""


def _checkitem_dir(raw_dir: str | Path) -> Path:
    return Path(raw_dir) / "checkitems"


def scan_files(raw_dir: str | Path) -> list[dict[str, Any]]:
    """폴더의 *.json 목록과 파일별 언어별 건수. 파싱 실패는 error 로 표시."""
    out: list[dict[str, Any]] = []
    for p in sorted(_checkitem_dir(raw_dir).glob("*.json")):
        st = p.stat()
        row: dict[str, Any] = {
            "name": p.name,
            "size": st.st_size,
            "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
            "counts": {},
            "error": None,
        }
        try:
            data = json.loads(p.read_text(encoding="utf-8", errors="ignore"))
            if not isinstance(data, list):
                raise ValueError("최상위가 배열이 아님")
            for it in data:
                if isinstance(it, dict) and (it.get("Code") or it.get("code")):
                    lang = str(it.get("LANG") or "KO").upper()
                    row["counts"][lang] = row["counts"].get(lang, 0) + 1
        except Exception as exc:  # noqa: BLE001
            row["error"] = str(exc)[:200]
        out.append(row)
    return out


def _json_index(raw_dir: str | Path) -> dict[tuple[str, str], str]:
    """{(external_id, LANG): content_hash} — 어댑터와 같은 규칙(같은 키는 나중 파일이 이김)."""
    from app.ingest.adapters import iter_checkitems_json

    idx: dict[tuple[str, str], str] = {}
    for d in iter_checkitems_json(Path(raw_dir)):
        idx[(d.external_id, (d.lang or "ko").upper())] = d.content_hash
    return idx


def compute_diff(raw_dir: str | Path) -> dict[str, Any]:
    """폴더 JSON 과 DB(checkitems + documents.content_hash)를 비교한다. DB 쓰기 없음."""
    files = scan_files(raw_dir)
    bad = [f for f in files if f["error"]]
    if bad:
        raise SyncAborted("JSON 파싱 실패: " + ", ".join(f"{f['name']}({f['error']})" for f in bad))
    new = _json_index(raw_dir)

    with session_scope() as s:
        rows = s.execute(
            select(Checkitem.code, Checkitem.lang, Document.content_hash, Document.status)
            .select_from(Checkitem)
            .outerjoin(Document, Document.id == Checkitem.document_id)
        ).all()
    db: dict[tuple[str, str], tuple[Optional[str], Optional[str]]] = {
        (r.code, r.lang.upper()): (r.content_hash, r.status) for r in rows
    }

    langs = sorted({k[1] for k in new} | {k[1] for k in db})
    per_lang: dict[str, dict[str, int]] = {
        l: {"json": 0, "db": 0, "added": 0, "changed": 0, "unchanged": 0, "removed": 0} for l in langs
    }
    removed: list[dict[str, str]] = []
    for (code, lang), h in new.items():
        c = per_lang[lang]
        c["json"] += 1
        if (code, lang) not in db:
            c["added"] += 1
        elif db[(code, lang)][0] != h or db[(code, lang)][1] != "active":
            c["changed"] += 1
        else:
            c["unchanged"] += 1
    for (code, lang) in db:
        per_lang[lang]["db"] += 1
        if (code, lang) not in new:
            per_lang[lang]["removed"] += 1
            removed.append({"code": code, "lang": lang})
    removed.sort(key=lambda r: (r["lang"], r["code"]))
    return {
        "files": files,
        "per_lang": per_lang,
        "removed": removed[:_REMOVED_PREVIEW_CAP],
        "removed_total": len(removed),
        "removed_truncated": len(removed) > _REMOVED_PREVIEW_CAP,
    }


def check_guards(diff: dict[str, Any], max_drop_ratio: float = DEFAULT_MAX_DROP_RATIO) -> Optional[str]:
    """위반 사유 문자열, 없으면 None."""
    if not diff["files"]:
        return "checkitems 폴더에 JSON 파일이 없습니다"
    pl = diff["per_lang"]
    if not any(c["json"] for c in pl.values()):
        return "JSON 에서 읽은 항목이 0건입니다"
    for lang, c in pl.items():
        if c["db"] and not c["json"]:
            return f"DB 에는 {lang} 항목이 {c['db']}건 있는데 새 JSON 에 {lang} 항목이 없습니다"
        if c["db"] and c["removed"] > max_drop_ratio * c["db"]:
            return (
                f"{lang} 삭제 대상 {c['removed']}/{c['db']}건이 {max_drop_ratio:.0%} 를 넘습니다 "
                "— 파일/폴더를 확인하세요 (CLI 의 --max-drop-ratio 로만 조정 가능)"
            )
    return None


def retire_removed(
    raw_dir: str | Path,
    *,
    apply: bool,
    max_drop_ratio: float = DEFAULT_MAX_DROP_RATIO,
) -> dict[str, Any]:
    """새 JSON 에 없는 (code, lang) 폐기. apply=False 면 계산만 한다."""
    diff = compute_diff(raw_dir)
    reason = check_guards(diff, max_drop_ratio)
    if reason:
        raise SyncAborted(reason)
    new_keys = set(_json_index(raw_dir))
    result: dict[str, Any] = {"removed": diff["removed_total"], "applied": False}
    if not apply or not diff["removed_total"]:
        return result

    with session_scope() as s:
        rows = s.execute(select(Checkitem.id, Checkitem.code, Checkitem.lang, Checkitem.document_id)).all()
        gone = [r for r in rows if (r.code, r.lang.upper()) not in new_keys]
        doc_ids = [r.document_id for r in gone if r.document_id]
        for i in range(0, len(doc_ids), _BATCH):
            part = doc_ids[i : i + _BATCH]
            chunk_ids = list(s.scalars(select(Chunk.id).where(Chunk.document_id.in_(part))))
            for j in range(0, len(chunk_ids), _BATCH):
                cp = chunk_ids[j : j + _BATCH]
                s.execute(delete(Embedding).where(Embedding.chunk_id.in_(cp)))
                s.execute(Chunk.__table__.update().where(Chunk.id.in_(cp)).values(is_active=False))
            s.execute(Document.__table__.update().where(Document.id.in_(part)).values(status="archived"))
        ids = [r.id for r in gone]
        for i in range(0, len(ids), _BATCH):
            s.execute(delete(Checkitem).where(Checkitem.id.in_(ids[i : i + _BATCH])))
        result.update(applied=True, removed=len(gone), documents_archived=len(doc_ids))
    return result


@contextmanager
def _sync_lock() -> Iterator[bool]:
    conn = get_engine().connect().execution_options(isolation_level="AUTOCOMMIT")
    try:
        got = bool(conn.execute(text("SELECT pg_try_advisory_lock(:k)"), {"k": _LOCK_KEY}).scalar())
        try:
            yield got
        finally:
            if got:
                conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": _LOCK_KEY})
    finally:
        conn.close()


def run_full_sync(
    raw_dir: str | Path,
    *,
    max_drop_ratio: float = DEFAULT_MAX_DROP_RATIO,
) -> dict[str, Any]:
    """비교 → (안전장치) → 인제스트 → 임베딩 → 삭제 폐기. 안전장치는 아무것도 바꾸기 전에 검사한다."""
    with _sync_lock() as got:
        if not got:
            return {"skipped": True, "reason": "already_running"}
        diff = compute_diff(raw_dir)
        reason = check_guards(diff, max_drop_ratio)
        if reason:
            return {"aborted": True, "reason": reason, "per_lang": diff["per_lang"]}
        out: dict[str, Any] = {"before": diff["per_lang"], "removed_total": diff["removed_total"]}

        from app.embed.job import embed_pending_chunks
        from app.ingest.pipeline import run_ingest

        logger.info("checkitem sync: ingest")
        out["ingest"] = run_ingest(raw_dir, sources=["checkitem"])
        if out["ingest"].get("errors"):
            out["aborted"] = True
            out["reason"] = f"인제스트 오류 {out['ingest']['errors']}건 — 삭제·임베딩 단계로 넘어가지 않음"
            return out
        logger.info("checkitem sync: embed")
        out["embed"] = embed_pending_chunks(source_type="checkitem", batch_size=16)
        if out["embed"].get("errors"):
            out["aborted"] = True
            out["reason"] = f"임베딩 오류 {out['embed']['errors']}건 — 삭제 단계로 넘어가지 않음"
            return out
        logger.info("checkitem sync: retire")
        out["retire"] = retire_removed(raw_dir, apply=True, max_drop_ratio=max_drop_ratio)
        return out
