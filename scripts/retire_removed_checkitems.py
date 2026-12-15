"""새 checkitem JSON에서 빠진 코드를 DB에서 폐기 처리한다 (기본 dry-run).

운영 서버에서 (신규 JSON 적재가 끝난 뒤):
  docker compose exec -T api python3 - --raw-dir /data/raw < scripts/retire_removed_checkitems.py          # dry-run
  docker compose exec -T api python3 - --raw-dir /data/raw --apply < scripts/retire_removed_checkitems.py  # 실제 반영

폐기 = Document.status='archived' + chunk 비활성 + 임베딩 삭제 + checkitems 행 삭제.
복구: 해당 코드가 JSON에 다시 들어 있는 채로 `ingest_and_embed.sh --sources checkitem` 실행.
"""
import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import delete, select

from app.db.models import Checkitem, Chunk, Document, Embedding
from app.db.session import session_scope

ap = argparse.ArgumentParser()
ap.add_argument("--raw-dir", default="/data/raw")
ap.add_argument("--apply", action="store_true")
ap.add_argument("--max-drop-ratio", type=float, default=0.2, help="언어별 삭제 비율이 이를 넘으면 중단")
args = ap.parse_args()

# 1) 새 JSON의 (external_id, LANG) 집합 — 어댑터(iter_checkitems_json)와 같은 규칙
new_keys: set[tuple[str, str]] = set()
files = sorted((Path(args.raw_dir) / "checkitems").glob("*.json"))
for p in files:
    for it in json.loads(p.read_text(encoding="utf-8", errors="ignore")):
        if not isinstance(it, dict):
            continue
        code = str(it.get("Code") or it.get("code") or "")
        if not code:
            continue
        lang = str(it.get("LANG") or "KO").upper()
        new_keys.add((code if lang == "KO" else f"{code}#{lang}", lang))
print(f"JSON 파일 {len(files)}개: " + ", ".join(p.name for p in files))
by_lang_new: dict[str, int] = {}
for _, l in new_keys:
    by_lang_new[l] = by_lang_new.get(l, 0) + 1
print("신규 JSON 건수:", by_lang_new)

with session_scope() as s:
    rows = s.execute(select(Checkitem.id, Checkitem.code, Checkitem.lang, Checkitem.document_id)).all()
    by_lang_db: dict[str, int] = {}
    for r in rows:
        by_lang_db[r.lang.upper()] = by_lang_db.get(r.lang.upper(), 0) + 1
    print("DB 현재 건수:", by_lang_db)

    gone = [r for r in rows if (r.code, r.lang.upper()) not in new_keys]
    gone_by_lang: dict[str, int] = {}
    for r in gone:
        gone_by_lang[r.lang.upper()] = gone_by_lang.get(r.lang.upper(), 0) + 1
    print("삭제 대상:", gone_by_lang)

    # 안전장치: 파일 누락/잘못된 폴더로 전체가 날아가는 사고 방지
    for l, n in gone_by_lang.items():
        if n > args.max_drop_ratio * by_lang_db[l]:
            sys.exit(f"중단: {l} 삭제 {n}/{by_lang_db[l]} 가 {args.max_drop_ratio:.0%} 초과 — 파일/경로 확인 (--max-drop-ratio 로 조정)")
    for l in by_lang_db:
        if l not in by_lang_new:
            sys.exit(f"중단: DB에는 {l} 이 있는데 신규 JSON에 {l} 항목이 없음")

    for r in sorted(gone, key=lambda r: (r.lang, r.code))[:200]:
        print(f"  - {r.code} [{r.lang}]")
    if len(gone) > 200:
        print(f"  ... 외 {len(gone) - 200}건")

    if not args.apply:
        print("\n[dry-run] 변경 없음. 반영하려면 --apply")
        s.rollback()
        sys.exit(0)

    doc_ids = [r.document_id for r in gone if r.document_id]
    if doc_ids:
        chunk_ids = list(s.scalars(select(Chunk.id).where(Chunk.document_id.in_(doc_ids))))
        if chunk_ids:
            s.execute(delete(Embedding).where(Embedding.chunk_id.in_(chunk_ids)))
            s.execute(Chunk.__table__.update().where(Chunk.id.in_(chunk_ids)).values(is_active=False))
        s.execute(Document.__table__.update().where(Document.id.in_(doc_ids)).values(status="archived"))
    s.execute(delete(Checkitem).where(Checkitem.id.in_([r.id for r in gone])))
    print(f"\n반영 완료: checkitems {len(gone)}행 삭제, documents {len(doc_ids)}건 archived")
