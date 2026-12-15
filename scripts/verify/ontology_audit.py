#!/usr/bin/env python3
"""지식 그래프 온톨로지 일관성 감사 — 읽기 전용, sync를 막지 않는다.

ontology/schema.yaml 선언과 실제 Neo4j 그래프를 비교해 규칙별 위반 건수와
샘플을 JSON(+같은 이름의 .md)으로 남긴다. 운영/dev 어느 Neo4j를 봐도 쓰기가
없다(READ 세션 + 쓰기 구문 금지 검사). 위반이 있어도 종료 코드는 0이다 —
종료 코드 1은 스키마 오류, 연결 실패, 모든 규칙 실행 실패일 때만이다.

사용법:
    GRAPH_NEO4J_TEST_URI=... GRAPH_NEO4J_TEST_PASSWORD=... \\
        python scripts/verify/ontology_audit.py [--out artifacts/x.json]
    (NEO4J_URI / NEO4J_USERNAME / NEO4J_PASSWORD도 인식한다. ghost_node_audit.py와 동일)

기본 --out은 현재 작업 디렉터리(CWD) 기준이다(apps/api에서 실행하면
apps/api/artifacts/... 에 쓰인다). --out은 .md로 끝나면 안 된다 — 같은 이름의
.md 리포트가 함께 생성되어 JSON을 덮어쓰기 때문이다.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path



def _find_repo_root(script: Path) -> Path | None:
    """스크립트 위치에서 가까운 조상 중 `ontology/schema.yaml`이 있는 디렉터리를 저장소 루트로 본다.

    이 스크립트는 `<repo>/scripts/verify/`에 있지만, 운영 컨테이너에는 저장소가 마운트되어
    있지 않아 스크립트만 복사해 실행한다. 고정 깊이(parents[2])를 가정하면 얕은 경로에서
    IndexError가 나거나, 깊은 경로에서는 엉뚱한 디렉터리를 루트로 잘못 계산한다.
    찾지 못하면 None — 호출자가 --schema를 요구한다.
    """
    for parent in script.resolve().parents:
        if (parent / "ontology" / "schema.yaml").is_file():
            return parent
    return None


_REPO = _find_repo_root(Path(__file__))
_API = str(_REPO / "apps" / "api") if _REPO is not None else None
if _API is not None and Path(_API).is_dir() and _API not in sys.path:
    sys.path.insert(0, _API)

try:
    from app.ontology.loader import SchemaError, load_schema  # noqa: E402
    from app.ontology.report import build_report, render_markdown  # noqa: E402
    from app.ontology.validator import build_rules, read_generation, run_rules  # noqa: E402
except ImportError as _exc:  # pragma: no cover - 메시지 경로는 subprocess 테스트가 검증
    print(
        f"✗ app.ontology를 import할 수 없습니다({_exc.name}) — PYTHONPATH에 apps/api를 지정하세요 "
        "(운영 컨테이너에서는 PYTHONPATH=/app)",
        file=sys.stderr,
    )
    raise SystemExit(1) from _exc


def _connect():
    try:
        from neo4j import GraphDatabase
    except ImportError:
        print("✗ neo4j 패키지가 없습니다 — requirements.txt(not -ci)로 설치된 환경에서 실행하세요",
              file=sys.stderr)
        return None
    uri = os.environ.get("GRAPH_NEO4J_TEST_URI") or os.environ.get("NEO4J_URI")
    user = os.environ.get("GRAPH_NEO4J_TEST_USER") or os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ.get("GRAPH_NEO4J_TEST_PASSWORD") or os.environ.get("NEO4J_PASSWORD")
    if not uri or not password:
        print("✗ GRAPH_NEO4J_TEST_URI/GRAPH_NEO4J_TEST_PASSWORD(또는 NEO4J_URI/NEO4J_PASSWORD)를 설정하세요",
              file=sys.stderr)
        return None
    driver = None
    try:
        # UNRECOGNIZED 알림(감사 쿼리가 비어 있는 그래프의 미지 라벨/관계를 조회할 때
        # 나오는 노이즈)을 끈다. 결과는 같고, 서버 5.7+ / Bolt 5.2+가 필요하다.
        driver = GraphDatabase.driver(
            uri, auth=(user, password),
            notifications_disabled_categories=["UNRECOGNIZED"],
        )
        driver.verify_connectivity()
    except Exception as exc:  # noqa: BLE001 — 메시지에 URI/자격증명이 섞일 수 있어 타입만 출력
        if driver is not None:
            try:
                driver.close()
            except Exception:  # noqa: BLE001
                pass
        print(f"✗ Neo4j에 연결할 수 없습니다: {type(exc).__name__} "
              "(URI/계정/비밀번호/네트워크를 확인하세요)", file=sys.stderr)
        return None
    return driver


def main(argv: list[str] | None = None, *, driver=None) -> int:
    p = argparse.ArgumentParser(description="온톨로지 일관성 감사(읽기 전용)")
    p.add_argument("--schema", default=None,
                   help="스키마 YAML 경로 (기본: <저장소>/ontology/schema.yaml — 저장소 구조 밖에서 "
                        "스크립트만 복사해 실행할 때는 필수)")
    p.add_argument("--out", default=None,
                   help="JSON 리포트 경로 (기본: artifacts/ontology_audit_<timestamp>.json)")
    p.add_argument("--sample-limit", type=int, default=20, help="규칙당 샘플 상한")
    p.add_argument("--timeout", type=float, default=60.0, help="쿼리당 서버측 타임아웃(초)")
    args = p.parse_args(argv)

    schema_path = args.schema or (str(_REPO / "ontology" / "schema.yaml") if _REPO is not None else None)
    if schema_path is None:
        print("✗ 저장소 구조 밖에서 실행 중이라 기본 스키마(ontology/schema.yaml)를 찾지 못했습니다 — "
              "--schema <path>로 지정하세요", file=sys.stderr)
        return 1

    try:
        schema = load_schema(schema_path)
    except (SchemaError, OSError) as exc:
        print(f"✗ 스키마를 읽을 수 없습니다: {exc}", file=sys.stderr)
        return 1

    if args.out and Path(args.out).with_suffix(".md") == Path(args.out):
        print("✗ --out은 .md가 아닌 경로여야 합니다 (같은 이름의 .md 리포트가 함께 생성됩니다)",
              file=sys.stderr)
        return 1

    owns_driver = driver is None
    if driver is None:
        driver = _connect()
        if driver is None:
            return 1

    try:
        rules = build_rules(schema)
        results = run_rules(driver, rules, sample_limit=args.sample_limit, timeout_s=args.timeout)
        try:
            generation = read_generation(driver)
        except Exception as exc:  # noqa: BLE001 — generation은 부가 정보
            print(f"⚠ graph generation을 읽지 못했습니다: {type(exc).__name__}", file=sys.stderr)
            generation = None
    finally:
        if owns_driver:
            driver.close()

    now = datetime.now(timezone.utc)
    report = build_report(
        results, schema_version=schema.version, graph_generation=generation,
        checked_at=now.isoformat(),
    )
    out_path = Path(args.out or f"artifacts/ontology_audit_{now.strftime('%Y%m%dT%H%M%SZ')}.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    md_path = out_path.with_suffix(".md")
    md_path.write_text(render_markdown(report), encoding="utf-8")

    s = report["summary"]
    all_failed = bool(results) and len(report["errored_rules"]) == len(results)
    if all_failed:
        print(f"규칙 {len(results)}개 모두 실행 실패")
    else:
        print(f"규칙 {len(results)}개 실행 — 위반 error {s['error']} / warn {s['warn']} / info {s['info']}")
    for r in sorted(report["rules"], key=lambda r: (-r["count"], r["id"])):
        if r["count"] > 0:
            print(f"  [{r['severity']}] {r['id']}: {r['count']}건")
    if report["errored_rules"]:
        print(f"  ⚠ 실행 오류 규칙: {', '.join(report['errored_rules'])}", file=sys.stderr)
    print(f"리포트: {out_path} / {md_path}")

    if all_failed:
        print("✗ 모든 규칙이 실패했습니다(연결/권한 문제일 가능성)", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
