from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_config_dir() -> Path:
    # /app/config in container; repo root/config when running locally
    candidates: list[Path] = [Path("/app/config"), Path.cwd() / "config"]
    here = Path(__file__).resolve()
    # app/settings.py → parents[0]=app, [1]=..., may be shallow in Docker (/app/app/settings.py)
    for i in range(1, min(6, len(here.parents))):
        candidates.append(here.parents[i] / "config")
    for p in candidates:
        if p.is_dir():
            return p
    return Path("/app/config")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="dev", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")

    # Auth / SSO (default off = open pilot)
    # AUTH_MODE: off | apikey | oidc_stub | oidc
    auth_mode: str = Field(default="off", alias="AUTH_MODE")
    auth_tokens_json: str | None = Field(default=None, alias="AUTH_TOKENS_JSON")
    oidc_issuer: str | None = Field(default=None, alias="OIDC_ISSUER")
    oidc_client_id: str | None = Field(default=None, alias="OIDC_CLIENT_ID")
    oidc_client_secret: str | None = Field(default=None, alias="OIDC_CLIENT_SECRET")
    oidc_audience: str | None = Field(default=None, alias="OIDC_AUDIENCE")
    oidc_redirect_uri: str | None = Field(
        default="http://localhost:8573/v1/auth/callback",
        alias="OIDC_REDIRECT_URI",
    )
    oidc_scopes: str = Field(default="openid profile email", alias="OIDC_SCOPES")
    # Dev/local HS256 secret — validates Bearer JWT without external IdP
    oidc_jwt_secret: str | None = Field(default=None, alias="OIDC_JWT_SECRET")
    oidc_role_claim: str = Field(default="roles", alias="OIDC_ROLE_CLAIM")
    public_web_base: str = Field(
        default="http://localhost:8572",
        alias="PUBLIC_WEB_BASE",
    )
    public_api_base: str = Field(
        default="http://localhost:8573",
        alias="PUBLIC_API_BASE",
    )
    # Dev mock OIDC IdP at /v1/mock-idp (None = enable when APP_ENV=dev|local|test)
    mock_oidc_enabled: bool | None = Field(default=None, alias="MOCK_OIDC_ENABLED")

    # Ontology expert review (docs/ONTOLOGY_REVIEW.md). Off = every /v1/ontology/* route is 404.
    ontology_review_enabled: bool = Field(default=False, alias="ONTOLOGY_REVIEW_ENABLED")
    # On = an admin who is not on a domain's roster may still give verdicts (recorded acted_as_admin).
    ontology_admin_override: bool = Field(default=False, alias="ONTOLOGY_ADMIN_OVERRIDE")
    # LLM proposer (suggests domains for components the rules miss; proposals still need a human). Off by default.
    ontology_llm_enabled: bool = Field(default=False, alias="ONTOLOGY_LLM_ENABLED")
    ontology_llm_max_calls: int = Field(default=20, ge=0, alias="ONTOLOGY_LLM_MAX_CALLS")
    ontology_llm_batch_size: int = Field(default=20, ge=1, le=50, alias="ONTOLOGY_LLM_BATCH_SIZE")
    # Wall-clock budget of the LLM stage of one generate run: no new call starts after it (keep well under the proxy timeout).
    ontology_llm_deadline_seconds: int = Field(default=300, ge=10, le=3600, alias="ONTOLOGY_LLM_DEADLINE_SECONDS")

    # Second LLM stage (spec 14.4): picks a broader (parent) component among the SAME-domain, human-confirmed
    # components. Needs ONTOLOGY_LLM_ENABLED too. Off by default; shares ONTOLOGY_LLM_MAX_CALLS with the domain stage.
    ontology_llm_broader_enabled: bool = Field(default=False, alias="ONTOLOGY_LLM_BROADER_ENABLED")

    # Off = `python -m app.ontology_review.cli project` refuses to write to Neo4j (dry-run/verify stay allowed).
    ontology_project_enabled: bool = Field(default=False, alias="ONTOLOGY_PROJECT_ENABLED")

    database_url: str = Field(
        default="postgresql+psycopg://citec:citec@localhost:5433/citec_knowledge",
        alias="DATABASE_URL",
    )
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL")
    raw_dir: str = Field(default="/data/raw", alias="RAW_DIR")

    neo4j_uri: str = Field(default="bolt://localhost:8579", alias="NEO4J_URI")
    neo4j_username: str = Field(default="neo4j", alias="NEO4J_USERNAME")
    neo4j_password: str = Field(default="citecgraph", alias="NEO4J_PASSWORD")

    confluence_base_url: str | None = Field(default=None, alias="CONFLUENCE_BASE_URL")
    confluence_username: str | None = Field(default=None, alias="CONFLUENCE_USERNAME")
    confluence_password: str | None = Field(default=None, alias="CONFLUENCE_PASSWORD")
    # Incremental sync (app.confluence.sync_cli) — polling rate + CQL cursor timezone.
    # Requests/sec cap for the batch crawl (separate from the retries=2 connection-level
    # retry already on ConfluenceClient — this throttles request pacing, that handles
    # DNS/TCP blips). Confluence instance is KST; lastmodified cursor must be rendered
    # in that timezone or a UTC-stored last_sync_at silently skips ~9h of edits per run.
    # Prod evidence (2026-09-15 dry-run): Confluence's own bucket is
    # X-RateLimit-Limit=10 per X-RateLimit-Interval-Seconds=3 (~3.33 req/s),
    # and a lone crawl at 2.0 still drained it to Remaining=0 and got one 429 —
    # this Confluence account is shared with interactive browsing (박재화) and
    # other automated tools (e.g. MY-OS), not just this crawl. Per 박재화: the
    # cron schedule is once/day at lunchtime (12:00) with no urgency, so there
    # is no reason to compete for the shared budget — go as slow as is
    # comfortable. Raise via env only for an ad-hoc small-scope test run.
    confluence_rate_limit_rps: float = Field(default=0.3, alias="CONFLUENCE_RATE_LIMIT_RPS")
    confluence_timezone: str = Field(default="Asia/Seoul", alias="CONFLUENCE_TIMEZONE")
    # Prod evidence (2026-09-15 full crawl): 1 page out of 5,483 in
    # confluence_docs got a transient 401 — with the original zero-tolerance
    # policy that alone blocked the cursor forever, forcing a full ~90min
    # re-bootstrap of all 5,483 pages on every single daily run regardless
    # of how few pages actually changed. 박재화 confirmed (2026-09-15): allow
    # the cursor to advance when the per-source error rate stays under this
    # fraction — failed page_ids are still logged (error_detail) so they can
    # be checked, but one flaky page must not force endless full recrawls.
    confluence_max_error_rate: float = Field(default=0.01, alias="CONFLUENCE_MAX_ERROR_RATE")
    # 건수 기준 허용(옵트인). 기본 0 = 비율 기준만(기존 동작). 1 이상이면
    # "에러 건수 <= 이 값"도 cursor 전진을 허용한다 — 한 번에 0~수 건만 처리하는
    # 단주기 sync에서 영구히 실패하는 페이지 1건이 cursor를 막는 상황을 풀기 위한
    # 것. 주의: 허용된 페이지 에러는 그 페이지가 다시 수정될 때까지 재시도되지
    # 않는다(유실). 일시 장애는 cursor를 막아 두는 쪽이 오히려 자동 복구되므로
    # 영구 실패 페이지가 확인됐을 때만 켠다. 루트 단위 에러는 항상 cursor를 막는다.
    confluence_max_error_count: int = Field(default=0, ge=0, alias="CONFLUENCE_MAX_ERROR_COUNT")

    openrouter_api_key: str | None = Field(default=None, alias="OPENROUTER_API_KEY")
    openrouter_base_url: str = Field(
        default="https://openrouter.ai/api/v1",
        alias="OPENROUTER_BASE_URL",
    )
    company_model_id: str = Field(default="glm-5.2", alias="COMPANY_MODEL_ID")
    company_model_profile: str | None = Field(default=None, alias="COMPANY_MODEL_PROFILE")

    # Optional Fabrix (prod) — if all set, prefer over OpenRouter later
    company_endpoint_url: str | None = Field(default=None, alias="COMPANY_ENDPOINT_URL")
    company_client_key: str | None = Field(default=None, alias="COMPANY_CLIENT_KEY")
    company_pass_key: str | None = Field(default=None, alias="COMPANY_PASS_KEY")
    company_email: str | None = Field(default=None, alias="COMPANY_EMAIL")

    config_dir: Path = Field(default_factory=_default_config_dir)
    # RW data dir (/app/data in container). Admin-editable overrides live here because
    # config/ is mounted read-only into the api container.
    data_dir: Path = Field(default=Path("data"), alias="DATA_DIR")

    @property
    def model_profile_key(self) -> str:
        return self.company_model_profile or self.company_model_id

    def load_model_config(self) -> dict[str, Any]:
        path = self.config_dir / "models.json"
        if not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data.get(self.model_profile_key, {})

    @property
    def openrouter_model_id(self) -> str:
        cfg = self.load_model_config()
        return str(cfg.get("openrouter_id") or "z-ai/glm-5.2")

    @property
    def max_context_tokens(self) -> int:
        cfg = self.load_model_config()
        return int(cfg.get("max_context_tokens") or 130_000)

    @property
    def llm_backend(self) -> str:
        fabrix_ready = all(
            [
                self.company_endpoint_url,
                self.company_client_key,
                self.company_pass_key,
                self.company_email,
            ]
        )
        if fabrix_ready:
            return "fabrix"
        if self.openrouter_api_key:
            return "openrouter"
        return "none"


@lru_cache
def get_settings() -> Settings:
    return Settings()
