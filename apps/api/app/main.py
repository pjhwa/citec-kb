from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

import redis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app import __version__
from app.audit.api_access import ApiAccessLogMiddleware
from app.audit.mcp_access import McpAccessLogMiddleware
from app.llm import check_llm
from app.masking.dictionary import get_dictionary
from app.masking.middleware import MaskingMiddleware
from app.settings import get_settings

# routers
from app.routers import bundles as bundles_router  # noqa: E402
from app.routers import chat as chat_router  # noqa: E402
from app.routers import checkitems as checkitems_router  # noqa: E402
from app.routers import frames as frames_router  # noqa: E402
from app.routers import ingest as ingest_router  # noqa: E402
from app.routers import search as search_router  # noqa: E402
from app.routers import similar_incident as si_router  # noqa: E402
from app.routers import analytics as analytics_router  # noqa: E402
from app.routers import capacity as capacity_router  # noqa: E402
from app.routers import entities as entities_router  # noqa: E402
from app.routers import failure_buckets as failure_buckets_router  # noqa: E402
from app.routers import citec_dashboard as citec_dashboard_router  # noqa: E402
from app.routers import confluence as confluence_router  # noqa: E402
from app.routers import confluence_map as confluence_map_router  # noqa: E402
from app.auth import mock_idp as mock_idp_router  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.routers import auth_tokens as auth_tokens_router  # noqa: E402
from app.routers import insights as insights_router  # noqa: E402
from app.routers import feedback as feedback_router  # noqa: E402
from app.routers import decisions as decisions_router  # noqa: E402
from app.routers import ontology_review as ontology_review_router  # noqa: E402
from app.routers import jobs as jobs_router  # noqa: E402
from app.routers import lexicon as lexicon_router  # noqa: E402
from app.routers import synonym_candidates as synonym_candidates_router  # noqa: E402
from app.routers import ops as ops_router  # noqa: E402
from app.routers import documents as documents_router  # noqa: E402
from app.routers import tickets as tickets_router  # noqa: E402
from app.routers import external_compat as external_compat_router  # noqa: E402
from app.routers import graph as graph_router  # noqa: E402
from app.graph.neo4j_client import close_shared_client  # noqa: E402

_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format=_LOG_FORMAT)

logger = logging.getLogger("citec.api")

try:
    log_dir = Path(os.getenv("LOG_DIR", "/app/logs"))
    log_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(log_dir / "api.log", maxBytes=10_000_000, backupCount=5)
    file_handler.setFormatter(logging.Formatter(_LOG_FORMAT))
    logging.getLogger().addHandler(file_handler)
except OSError as e:
    logger.warning("file logging disabled (%s): %s", log_dir, e)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    logger.info(
        "starting api version=%s env=%s llm_backend=%s",
        __version__,
        settings.app_env,
        settings.llm_backend,
    )
    yield
    close_shared_client()
    logger.info("shutting down api")


app = FastAPI(
    title="CI-TEC Knowledge Platform API",
    version=__version__,
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    # Bearer 토큰은 Authorization 헤더로 보낸다. 쿠키 인증이 아니므로
    # credentials 를 켜지 않는다. '*' 와 allow_credentials=True 는 브라우저가
    # 거절하는 조합이다. 나중에 쿠키 SSO 를 쓰면 origin 목록을 명시해야 한다.
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
# 2026-10-14 — MCP(X-Citec-Client: mcp-server 헤더) 유래 요청을 어느
# 엔드포인트든 자동으로 mcp_access_log에 남긴다(app/audit/mcp_access.py).
app.add_middleware(McpAccessLogMiddleware)
# 2026-11-05 — MCP 외 /v1 호출을 웹/내부 시스템/외부 시스템으로 구분해 api_access_log에 남긴다.
app.add_middleware(ApiAccessLogMiddleware)
# 2026-11-09 — pii/net/biz 출력 시점 마스킹 + 원본 보기 토글(docs/superpowers/specs/2026-11-09-pii-masking-design.md).
app.add_middleware(MaskingMiddleware)
app.include_router(ingest_router.router)
app.include_router(search_router.router)
app.include_router(checkitems_router.router)
app.include_router(chat_router.router)
app.include_router(frames_router.router)
app.include_router(si_router.router)
app.include_router(bundles_router.router)
app.include_router(tickets_router.router)
app.include_router(documents_router.router)
app.include_router(analytics_router.router)
app.include_router(capacity_router.router)
app.include_router(entities_router.router)
app.include_router(failure_buckets_router.router)
app.include_router(citec_dashboard_router.router)
app.include_router(confluence_router.router)
app.include_router(confluence_map_router.router)
app.include_router(lexicon_router.router)
app.include_router(synonym_candidates_router.router)
app.include_router(jobs_router.router)
app.include_router(ops_router.router)
app.include_router(insights_router.router)
app.include_router(feedback_router.router)
app.include_router(decisions_router.router)
app.include_router(ontology_review_router.router)
app.include_router(auth_router.router)
app.include_router(auth_tokens_router.router)
app.include_router(mock_idp_router.router)
# wiki-qa compatible /api/* + /v1/external/* for external system integration
app.include_router(external_compat_router.router)
app.include_router(graph_router.router)


class HealthResponse(BaseModel):
    status: str
    version: str
    env: str
    checks: dict[str, Any]


def _masking_health() -> dict[str, Any]:
    status = get_dictionary().status
    return {"ok": status in ("ok", "missing"), "dictionary": status}


@app.get("/v1/health", response_model=HealthResponse)
async def health() -> HealthResponse:
    settings = get_settings()
    checks: dict[str, Any] = {}

    # Redis
    try:
        r = redis.from_url(settings.redis_url, socket_connect_timeout=2)
        checks["redis"] = {"ok": r.ping()}
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = {"ok": False, "error": str(exc)}

    # Postgres + schema revision
    try:
        import psycopg

        dsn = settings.database_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
                cur.execute(
                    "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                    "WHERE table_name = 'alembic_version')"
                )
                has_alembic = bool(cur.fetchone()[0])
                rev = None
                if has_alembic:
                    cur.execute("SELECT version_num FROM alembic_version LIMIT 1")
                    row = cur.fetchone()
                    rev = row[0] if row else None
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
                )
                table_count = int(cur.fetchone()[0])
                docs_count = None
                active_docs_count = None
                if rev:
                    cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM information_schema.tables "
                        "WHERE table_name = 'documents')"
                    )
                    if cur.fetchone()[0]:
                        cur.execute("SELECT COUNT(*) FROM documents")
                        docs_count = int(cur.fetchone()[0])
                        cur.execute(
                            "SELECT COUNT(*) FROM documents WHERE status = 'active'"
                        )
                        active_docs_count = int(cur.fetchone()[0])
        checks["postgres"] = {
            "ok": True,
            "alembic_revision": rev,
            "public_tables": table_count,
            # P1-B (docs/CITEC_KB_RELIABILITY_PERFORMANCE_CLAUDE_PROMPT_20260930.md
            # §9, REVIEW.md item 8): documents_count is every row regardless
            # of status (active/superseded/archived/...) — /api/wiki/stats's
            # `total` counts only status='active', a different scope under a
            # different name. Naming both explicitly here (rather than
            # renaming documents_count, which external clients may already
            # read) so an operator comparing the two endpoints sees the
            # active/total distinction without having to discover it by
            # diffing numbers that don't match.
            "documents_count": docs_count,
            "active_documents_count": active_docs_count,
        }
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = {"ok": False, "error": str(exc)}

    # raw dir presence only. Counting every file (confluence_map alone is
    # ~34k) made /v1/health take ~1s and it is the compose healthcheck.
    raw = Path(settings.raw_dir)
    source_names = (
        sorted(p.name for p in raw.iterdir() if p.is_dir() and not p.name.startswith("."))
        if raw.is_dir()
        else []
    )
    checks["raw_dir"] = {
        "ok": raw.is_dir() and bool(source_names),
        "path": str(raw),
        "exists": raw.exists(),
        "total_files": None,
        "file_counts": "omitted",
        "sources": source_names,
    }

    # LLM config presence (not full probe on every health — use /v1/health/llm)
    checks["llm"] = {
        "ok": settings.llm_backend != "none",
        "backend": settings.llm_backend,
        "profile": settings.model_profile_key,
        "openrouter_model": settings.openrouter_model_id
        if settings.llm_backend == "openrouter"
        else None,
        "max_context_tokens": settings.max_context_tokens,
    }
    checks["masking"] = _masking_health()

    critical_ok = checks["redis"].get("ok") and checks["postgres"].get("ok")
    status = "ok" if critical_ok else "degraded"

    return HealthResponse(
        status=status,
        version=__version__,
        env=settings.app_env,
        checks=checks,
    )


@app.get("/v1/health/llm")
async def health_llm() -> dict[str, Any]:
    """Live LLM probe (OpenRouter ping). Prefer not to hit on liveness every 10s."""
    return await check_llm()


@app.get("/")
async def root() -> dict[str, str]:
    return {
        "service": "citec-knowledge-api",
        "version": __version__,
        "docs": "/docs",
        "health": "/v1/health",
    }
