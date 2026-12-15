"""새 checkitem JSON에서 빠진 코드를 DB에서 폐기 처리한다 (기본 dry-run).

admin 화면의 "체크아이템 갱신" 탭이 같은 로직(app.ingest.checkitem_sync)을 쓴다.
CLI 로 삭제 단계만 따로 돌리고 싶을 때:
  docker compose exec -T api python3 - --raw-dir /data/raw [--apply] [--max-drop-ratio 0.2] < scripts/retire_removed_checkitems.py

폐기 = Document.status='archived' + chunk 비활성 + 임베딩 삭제 + checkitems 행 삭제.
복구: 해당 코드가 JSON에 다시 들어 있는 채로 `ingest_and_embed.sh --sources checkitem` 실행.
"""
import argparse
import sys

from app.ingest.checkitem_sync import SyncAborted, compute_diff, retire_removed

ap = argparse.ArgumentParser()
ap.add_argument("--raw-dir", default="/data/raw")
ap.add_argument("--apply", action="store_true")
ap.add_argument("--max-drop-ratio", type=float, default=0.2, help="언어별 삭제 비율이 이를 넘으면 중단")
args = ap.parse_args()

try:
    diff = compute_diff(args.raw_dir)
    print("파일:", ", ".join(f["name"] for f in diff["files"]))
    for lang, c in diff["per_lang"].items():
        print(f"[{lang}] json={c['json']} db={c['db']} 추가={c['added']} 변경={c['changed']} 동일={c['unchanged']} 삭제={c['removed']}")
    for r in diff["removed"][:200]:
        print(f"  - {r['code']} [{r['lang']}]")
    res = retire_removed(args.raw_dir, apply=args.apply, max_drop_ratio=args.max_drop_ratio)
except SyncAborted as exc:
    sys.exit(f"중단: {exc}")
print(res if args.apply else "\n[dry-run] 변경 없음. 반영하려면 --apply")
