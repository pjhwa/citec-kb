"""Canonical schema for CI-TEC Knowledge Platform (PR-02).

Tables follow design § data model (Phase 0–1 core + forward stubs).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional
from uuid import uuid4

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base

# multilingual-e5-base dimension (offline cache). Re-embed if model changes.
EMBEDDING_DIM = 768


def _uuid() -> str:
    return str(uuid4())


class Source(Base):
    """Ingestion source registry (fs_raw, jira, confluence, …)."""

    __tablename__ = "sources"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)  # fs_raw | jira | confluence
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")
    last_sync_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    documents: Mapped[list[Document]] = relationship(back_populates="source")


class Document(Base):
    """Canonical normalized document (SoR)."""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("source_type", "external_id", name="uq_documents_source_external"),
        Index("ix_documents_source_type", "source_type"),
        Index("ix_documents_status", "status"),
        Index("ix_documents_updated_at", "updated_at"),
        Index("ix_documents_metadata_gin", "metadata", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    source_id: Mapped[Optional[str]] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    source_type: Mapped[str] = mapped_column(String(64), nullable=False)
    # support_history | tech_repo | checkitem | tuning_ai | insight | …
    external_id: Mapped[str] = mapped_column(String(512), nullable=False)
    title: Mapped[str] = mapped_column(String(1024), nullable=False, server_default="")
    body_md: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="active"
    )  # active | archived | superseded | draft_insight
    source_uri: Mapped[Optional[str]] = mapped_column(String(2048))
    lang: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ko")
    # evidence grade: A | A- | B | draft
    evidence_grade: Mapped[str] = mapped_column(String(16), nullable=False, server_default="B")
    # taxonomy denormalized for filters
    environment: Mapped[Optional[str]] = mapped_column(String(32))  # csp | msp | onprem | hybrid
    domain: Mapped[Optional[str]] = mapped_column(String(64))
    work_type: Mapped[Optional[str]] = mapped_column(String(64))
    path_l2: Mapped[Optional[str]] = mapped_column(String(512))
    path_l3: Mapped[Optional[str]] = mapped_column(String(512))
    ingested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    source: Mapped[Optional[Source]] = relationship(back_populates="documents")
    sections: Mapped[list[DocumentSection]] = relationship(back_populates="document")
    chunks: Mapped[list[Chunk]] = relationship(back_populates="document")


class DocumentSection(Base):
    """Parent section for small-to-big retrieval."""

    __tablename__ = "document_sections"
    __table_args__ = (Index("ix_document_sections_document_id", "document_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    heading_path: Mapped[str] = mapped_column(String(2048), nullable=False, server_default="")
    level: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    body_md: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    document: Mapped[Document] = relationship(back_populates="sections")
    chunks: Mapped[list[Chunk]] = relationship(back_populates="section")


class Chunk(Base):
    """Search unit with contextual header + FTS."""

    __tablename__ = "chunks"
    __table_args__ = (
        Index("ix_chunks_document_id", "document_id"),
        Index("ix_chunks_section_id", "section_id"),
        Index("ix_chunks_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    section_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("document_sections.id", ondelete="SET NULL")
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    header_context: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    token_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    tsv: Mapped[Optional[Any]] = mapped_column(TSVECTOR)
    # soft-delete when rechunking
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    document: Mapped[Document] = relationship(back_populates="chunks")
    section: Mapped[Optional[DocumentSection]] = relationship(back_populates="chunks")
    embedding: Mapped[Optional[Embedding]] = relationship(
        back_populates="chunk", uselist=False
    )


class Embedding(Base):
    """Dense vector for a chunk (model-versioned)."""

    __tablename__ = "embeddings"
    __table_args__ = (
        UniqueConstraint("chunk_id", "model", name="uq_embeddings_chunk_model"),
        Index(
            "ix_embeddings_vector_hnsw",
            "vector",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"vector": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    chunk_id: Mapped[str] = mapped_column(
        ForeignKey("chunks.id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(
        String(128), nullable=False, server_default="intfloat/multilingual-e5-base"
    )
    dim: Mapped[int] = mapped_column(Integer, nullable=False, server_default=str(EMBEDDING_DIM))
    vector: Mapped[Any] = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    chunk: Mapped[Chunk] = relationship(back_populates="embedding")


class IngestJob(Base):
    """Batch / incremental ingest tracking."""

    __tablename__ = "ingest_jobs"
    __table_args__ = (Index("ix_ingest_jobs_source_started", "source_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    source_id: Mapped[Optional[str]] = mapped_column(ForeignKey("sources.id", ondelete="SET NULL"))
    mode: Mapped[str] = mapped_column(String(32), nullable=False)  # full | incremental | reembed | upload
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending"
    )  # pending | running | success | failed
    started_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    stats: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    error: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Checkitem(Base):
    """Normalized PISA diagnostic check item (1 row = 1 item)."""

    __tablename__ = "checkitems"
    __table_args__ = (
        UniqueConstraint("code", "lang", name="uq_checkitems_code_lang"),
        Index("ix_checkitems_area", "area"),
        Index("ix_checkitems_category", "category_1"),
        Index("ix_checkitems_tsv", "tsv", postgresql_using="gin"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    lang: Mapped[str] = mapped_column(String(8), nullable=False, server_default="KO")
    area: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[Optional[str]] = mapped_column(String(64))
    category_1: Mapped[Optional[str]] = mapped_column(String(128))
    subcategory: Mapped[Optional[str]] = mapped_column(String(128))
    subject: Mapped[str] = mapped_column(String(512), nullable=False, server_default="")
    check_method: Mapped[Optional[str]] = mapped_column(Text)
    check_criteria: Mapped[Optional[str]] = mapped_column(Text)
    check_result: Mapped[Optional[str]] = mapped_column(Text)
    risk_if_vulnerable: Mapped[Optional[str]] = mapped_column(Text)
    remediation: Mapped[Optional[str]] = mapped_column(Text)
    raw: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    tsv: Mapped[Optional[Any]] = mapped_column(TSVECTOR)
    document_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("documents.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Entity(Base):
    """Business system / customer entity (e.g. monimo)."""

    __tablename__ = "entities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # e.g. sys:monimo
    canonical_name: Mapped[str] = mapped_column(String(256), nullable=False)
    type: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="business_system"
    )
    customer: Mapped[Optional[str]] = mapped_column(String(256))
    aliases: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    host_patterns: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    env_hints: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DocumentEntity(Base):
    __tablename__ = "document_entities"
    __table_args__ = (
        UniqueConstraint("document_id", "entity_id", name="uq_document_entities"),
        Index("ix_document_entities_entity_id", "entity_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    entity_id: Mapped[str] = mapped_column(
        ForeignKey("entities.id", ondelete="CASCADE"), nullable=False
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default="1.0")


class LexiconTerm(Base):
    """Technical synonym dictionary (GRO, etc.)."""

    __tablename__ = "lexicon_terms"
    __table_args__ = (UniqueConstraint("canonical", name="uq_lexicon_canonical"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    canonical: Mapped[str] = mapped_column(String(256), nullable=False)
    variants: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class IssueFrame(Base):
    """Structured ticket slots for similar-incident / prevention."""

    __tablename__ = "issue_frames"
    __table_args__ = (
        Index("ix_issue_frames_document_id", "document_id"),
        Index("ix_issue_frames_citec_domains", "citec_domains", postgresql_using="gin"),
        Index("ix_issue_frames_severity_tier", "severity_tier"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    symptom: Mapped[Optional[str]] = mapped_column(Text)
    root_cause: Mapped[Optional[str]] = mapped_column(Text)
    resolution: Mapped[Optional[str]] = mapped_column(Text)
    workaround: Mapped[Optional[str]] = mapped_column(Text)
    components: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    environment: Mapped[Optional[str]] = mapped_column(String(32))
    commands: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    quality: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    # CI-TEC's 11-domain lens (app.frames.citec_taxonomy.tag_citec_domains) —
    # deliberately distinct from `components` above (that list is the
    # general-purpose similar-incident hint set used across every
    # source_type; this one only applies where a CI-TEC recurring-pattern
    # batch job has populated it, currently incident_reports/SWIM). Empty
    # array means either "not yet computed" or "no CI-TEC domain applies" —
    # same pre-existing ambiguity as `components`.
    citec_domains: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    # SWIM 최종등급 → tier (app.frames.citec_taxonomy.classify_severity_tier):
    # major | minor | failover_no_impact | customer_fault | vendor_fault |
    # unknown. NULL = not yet computed (only set for incident_reports rows
    # a CI-TEC batch job has processed).
    severity_tier: Mapped[Optional[str]] = mapped_column(String(32))
    raw_extract: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # P0-C (docs/CITEC_KB_RELIABILITY_PERFORMANCE_CLAUDE_PROMPT_20260930.md §6):
    # a frame is a derivative of Document.body_md as of a given extractor
    # version. body_hash is sha256(body_md) at extraction time; extractor_version
    # is app.frames.extract.EXTRACTOR_VERSION. Both NULL means "extracted before
    # this column existed" — extract_frames() treats that as stale-unknown, not
    # as fresh, so pre-existing rows get one regeneration pass rather than being
    # silently trusted forever.
    body_hash: Mapped[Optional[str]] = mapped_column(String(64))
    extractor_version: Mapped[Optional[str]] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class FailureBucket(Base):
    """Self-improving failure-pattern registry (e.g. network packet diagnosis)."""

    __tablename__ = "failure_buckets"
    __table_args__ = (
        Index("ix_failure_buckets_protocol", "protocol"),
        Index("ix_failure_buckets_bucket_name", "bucket_name"),
        Index("ix_failure_buckets_fb_domain", "fb_domain"),
        Index("ix_failure_buckets_fb_domain_protocol", "fb_domain", "protocol"),
        Index("ix_failure_buckets_environment", "environment"),
        Index("ix_failure_buckets_status", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    document_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), unique=True
    )
    bucket_name: Mapped[str] = mapped_column(String(256), nullable=False)
    fb_domain: Mapped[str] = mapped_column(String(32), nullable=False)
    protocol: Mapped[Optional[str]] = mapped_column(String(32))
    # csp | msp | onprem | hybrid — orthogonal to fb_domain (diagnostic area) and
    # protocol (transport sub-type). Nullable: no reliable source to backfill
    # pre-existing rows (see 20260807_0005 migration note). A bucket with
    # environment=None applies to any environment (not yet confirmed either way).
    environment: Mapped[Optional[str]] = mapped_column(String(16))
    evidence_ref: Mapped[str] = mapped_column(Text, nullable=False)
    symptom: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    discriminating_signals: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    counter_signals: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::text[]")
    )
    root_cause: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    recommended_action: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.5")
    support_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    counter_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    evidence_grade: Mapped[str] = mapped_column(String(8), nullable=False, server_default="machine")
    created_by: Mapped[Optional[str]] = mapped_column(String(128))
    # active | retired | test. Every read path filters `status == 'active'` so any
    # other value (retired, test) is hidden by default. Never hard-deleted.
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active", default="active")
    retired_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    retired_by: Mapped[Optional[str]] = mapped_column(String(128))
    retire_reason: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class CapacityRule(Base):
    """Diagnostic capacity standard (e.g. 1-week field units)."""

    __tablename__ = "capacity_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    basis: Mapped[str] = mapped_column(String(64), nullable=False, server_default="1안")
    period_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default="7")
    field: Mapped[str] = mapped_column(String(64), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_kind: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="host"
    )  # host | instance
    mm_per_field_week: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.25")
    source_ref: Mapped[Optional[str]] = mapped_column(String(512))
    metadata_: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")


class PricingRule(Base):
    __tablename__ = "pricing_rules"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    field_group: Mapped[str] = mapped_column(String(64), nullable=False)
    unit_kind: Mapped[str] = mapped_column(String(32), nullable=False, server_default="host")
    unit_price: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, server_default="KRW")
    source_ref: Mapped[Optional[str]] = mapped_column(String(512))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")


class QueryLog(Base):
    __tablename__ = "queries"
    __table_args__ = (Index("ix_queries_created_at", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    user_id: Mapped[Optional[str]] = mapped_column(String(128))
    query: Mapped[str] = mapped_column(Text, nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    mode: Mapped[Optional[str]] = mapped_column(String(64))
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class McpAccessLog(Base):
    """2026-10-14 — 운영자가 "AI가 MCP로 실제로 뭘 조회하는지" 구분해서 볼 수
    있게 모든 MCP 유래 HTTP 요청을 기록한다(QueryLog와 별도: QueryLog는
    audit=True로 명시한 호출만, 그것도 웹/MCP 구분 없이 기록해서, kb_search
    같은 가장 흔한 MCP 조회는 지금껏 전혀 안 남았다 — mcp-server가 항상 보내는
    X-Citec-Client 헤더를 app.middleware.mcp_access가 가로채 여기에 남긴다)."""

    __tablename__ = "mcp_access_log"
    __table_args__ = (Index("ix_mcp_access_log_created_at", "created_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    tool: Mapped[Optional[str]] = mapped_column(String(128))
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(256), nullable=False)
    query_summary: Mapped[Optional[str]] = mapped_column(String(512))
    status_code: Mapped[Optional[int]] = mapped_column(Integer)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer)


class ApiAccessLog(Base):
    """2026-11-05 — non-MCP API usage (the MCP side is mcp_access_log). One row per /v1 request
    from a browser UI, an internal system (worker/scripts/containers) or an external system.
    Written in batches by app.audit.api_access; pruned after API_ACCESS_LOG_RETENTION_DAYS."""

    __tablename__ = "api_access_log"
    __table_args__ = (
        Index("ix_api_access_log_created_at", "created_at"),
        Index("ix_api_access_log_kind_created", "client_kind", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    client_kind: Mapped[str] = mapped_column(String(16), nullable=False)  # web | internal | external
    client_name: Mapped[Optional[str]] = mapped_column(String(128))  # token name / X-Citec-Client / UA product
    client_ip: Mapped[Optional[str]] = mapped_column(String(64))
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(256), nullable=False)  # route template when known
    status_code: Mapped[Optional[int]] = mapped_column(Integer)
    latency_ms: Mapped[Optional[int]] = mapped_column(Integer)


class UnmaskAuditLog(Base):
    """2026-11-09 — who revealed pii/net originals (or tried and was denied). Written synchronously
    before an original response leaves the API; never pruned. Holds counts and ids, never the values."""

    __tablename__ = "unmask_audit_log"
    __table_args__ = (Index("ix_unmask_audit_log_created_at", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    sub: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[Optional[str]] = mapped_column(String(128))
    roles: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(256), nullable=False)
    doc_refs: Mapped[Any] = mapped_column(JSONB, nullable=False, default=list)
    counts: Mapped[Any] = mapped_column(JSONB, nullable=False, default=dict)
    client_ip: Mapped[Optional[str]] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)  # granted | denied | audit_failed


class Answer(Base):
    __tablename__ = "answers"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    query_id: Mapped[str] = mapped_column(
        ForeignKey("queries.id", ondelete="CASCADE"), nullable=False
    )
    answer_md: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    citations: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    model: Mapped[Optional[str]] = mapped_column(String(128))
    token_usage: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    trust: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    groundedness_score: Mapped[Optional[float]] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Feedback(Base):
    __tablename__ = "feedback"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)  # answer | insight | search
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rating: Mapped[int] = mapped_column(Integer, nullable=False)  # -1 | 1
    comment: Mapped[Optional[str]] = mapped_column(Text)
    user_id: Mapped[Optional[str]] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Bundle(Base):
    """War-room incident pack definition."""

    __tablename__ = "bundles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # pack:linux-hang
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    config: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class GraphSyncState(Base):
    """app.graph 패키지가 쓰는 변경감지 테이블 — Neo4j 동기화 여부를 추적한다.

    document_id 1건당 1행. input_hash는 Document.content_hash와 다른 값이다
    (app.graph.hashing.compute_graph_hash 참고) — ancestor_ids 등 content_hash가
    일부러 빼는 필드를 포함해야 PARENT_OF 갱신을 감지할 수 있기 때문이다.
    """

    __tablename__ = "graph_sync_state"

    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    input_hash: Mapped[Optional[str]] = mapped_column(String(64))
    graph_extractor_version: Mapped[Optional[str]] = mapped_column(String(32))
    graph_generation: Mapped[Optional[str]] = mapped_column(String(64))
    synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    last_error: Mapped[Optional[str]] = mapped_column(Text)


class GraphRun(Base):
    """배치 1회 실행 요약 — graph_sync_state의 max(synced_at)만으로는 부분 실패나
    진행 중 상태를 구분할 수 없어(G05) 추가한다. app.graph.sync_cli가 쓴다.
    """

    __tablename__ = "graph_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    # F04(2026-10-13 최종 핸드오프) 선반영 — Postgres의 now()/CURRENT_TIMESTAMP는
    # 같은 트랜잭션 안에서는 항상 같은 값을 돌려준다(clock_timestamp()와 다름).
    # 한 session_scope() 블록에서 GraphRun을 두 번 add하면(테스트가 실제로
    # 이렇게 함) started_at이 같아져서 "최신 run"을 started_at만으로는
    # 안정적으로 못 고른다(실제 재현: test_graph_status_ignores_partial_run_
    # for_generation_matches가 3회 연속 실패). seq는 BIGSERIAL이라 삽입마다
    # 항상 다른, 단조 증가하는 값을 받으므로 "진짜 최신 행"을 결정적으로
    # 가려낸다 — "최신 run" 조회는 이제 started_at이 아니라 seq로 정렬한다.
    seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, unique=True,
        server_default=text("nextval('graph_runs_seq_seq')"),
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    # F04(2026-10-13 최종 핸드오프) §3/4 — advisory lock을 쥔 커넥션의 실제
    # pid를 남겨서, 그 pid가 지금도 락을 쥐고 있는지 pg_locks로 실시간
    # 확인할 수 있게 한다(획득 시도 없이 조회만 — GET 핸들러가 락을
    # 건드리면 막 시작하는 sync_cli와 경합할 수 있다). status='running'인데
    # 이 pid가 더 이상 락을 안 쥐고 있으면 "죽은 게 확실"하다(kill -9여도
    # Postgres가 커넥션 종료 시 세션 수준 advisory lock을 자동 해제하므로).
    lock_holder_pid: Mapped[Optional[int]] = mapped_column(Integer)
    # 문서/버킷 루프 안에서 주기적으로(약 60초 간격) 갱신 — status='running'
    # 인데 heartbeat_at이 한참 전이면 "락은 아직 쥐고 있지만 멈춘 것 같다"는
    # 신호(죽은 것과는 다른 상태 — fencing 쪽에서 구분해 처리한다).
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    extractor_version: Mapped[str] = mapped_column(String(32), nullable=False)
    generation: Mapped[str] = mapped_column(String(64), nullable=False)
    lexicon_version: Mapped[Optional[str]] = mapped_column(String(64))
    documents_synced: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    documents_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    documents_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    buckets_synced: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    buckets_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    unresolved_references: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    hub_recompute_ok: Mapped[Optional[bool]] = mapped_column(Boolean)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="running")
    # R02(2026-10-13 2차 핸드오프) — merge 성공과 상태 기록 성공을 구분한다.
    # mark_synced 실패는 그래프 자체는 이미 반영됐지만 PG의 graph_sync_state가
    # 못 갱신된 경우라, "synced"로 세지만 이 카운트에도 같이 올라간다
    # (sync_cli가 0보다 크면 exit code를 non-zero로 만듦).
    documents_state_write_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # "full"(전체 문서 대상) | "partial"(--source-ids 디버그 실행) — latest_run을
    # "방금 완료된 전체 그래프 스냅샷"으로 오인하지 않게 구분한다(R02.5).
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="full")


class SearchSynonymCandidate(Base):
    """LLM-proposed search synonym group awaiting human approval.

    Search-only: never feeds lexicon_version / graph / embeddings.
    """

    __tablename__ = "search_synonym_candidate"
    __table_args__ = (
        UniqueConstraint("terms_key", name="uq_search_synonym_candidate_terms_key"),
        Index("ix_search_synonym_candidate_status", "status"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    terms: Mapped[list[str]] = mapped_column(ARRAY(String), nullable=False)
    terms_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="proposed")
    # proposed | approved | rejected | disabled
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    run_id: Mapped[Optional[str]] = mapped_column(String(64))
    model: Mapped[Optional[str]] = mapped_column(String(128))
    decided_by: Mapped[Optional[str]] = mapped_column(String(128))
    decided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    note: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DocExpansion(Base):
    """LLM-generated search expansion (summary + practitioner keywords) per document.

    Ranking signal only: never returned as evidence, never feeds embeddings/graph.
    """

    __tablename__ = "doc_expansion"
    __table_args__ = (
        Index("ix_doc_expansion_tsv_all", "tsv_all", postgresql_using="gin"),
        Index("ix_doc_expansion_tsv_grounded", "tsv_grounded", postgresql_using="gin"),
    )

    document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    keywords: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::varchar[]")
    )
    grounded: Mapped[list[str]] = mapped_column(
        ARRAY(String), nullable=False, server_default=text("'{}'::varchar[]")
    )
    tsv_all: Mapped[Optional[Any]] = mapped_column(TSVECTOR)
    tsv_grounded: Mapped[Optional[Any]] = mapped_column(TSVECTOR)
    rule: Mapped[Optional[str]] = mapped_column(String(32))
    model: Mapped[Optional[str]] = mapped_column(String(128))
    run_id: Mapped[Optional[str]] = mapped_column(String(64))
    # documents.content_hash the expansion was generated from; a mismatch means stale.
    source_content_hash: Mapped[Optional[str]] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class Decision(Base):
    """사람이 판정할 질문 한 개. 판정 자체는 DecisionVerdict(추가만 가능)에 있다."""

    __tablename__ = "decisions"
    __table_args__ = (
        Index("ix_decisions_status", "status"),
        Index("ix_decisions_topic", "topic"),
        Index("ix_decisions_domain", "domain"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    question: Mapped[str] = mapped_column(String(300), nullable=False)
    options: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    topic: Mapped[Optional[str]] = mapped_column(String(256))
    domain: Mapped[Optional[str]] = mapped_column(String(64))
    stakes: Mapped[str] = mapped_column(String(8), nullable=False, server_default="mid")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="proposed")
    status_before_retire: Mapped[Optional[str]] = mapped_column(String(16))
    ai_recommendation_key: Mapped[Optional[str]] = mapped_column(String(64))
    current_verdict_id: Mapped[Optional[str]] = mapped_column(String(64))  # FK 없이 순환 방지
    superseded_by: Mapped[Optional[str]] = mapped_column(ForeignKey("decisions.id", ondelete="SET NULL"))
    review_interval_days: Mapped[Optional[int]] = mapped_column(Integer, server_default="180")
    created_by_kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="mcp")
    created_by: Mapped[Optional[str]] = mapped_column(String(128))
    # 스캔이 질문을 도출한 원천의 안정 키(예: fb:<bucket id>). 값이 있으면 유일 — 재실행해도 같은 주제를 두 번 제안하지 않는다.
    source_key: Mapped[Optional[str]] = mapped_column(String(256))
    source_ref: Mapped[Optional[dict[str, Any]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class DecisionEvidence(Base):
    """질문에 붙은 근거. 삭제하지 않고 retracted_at으로 철회한다."""

    __tablename__ = "decision_evidence"
    __table_args__ = (
        Index("ix_decision_evidence_decision", "decision_id"),
        UniqueConstraint(
            "decision_id", "option_key", "document_id", "pinned_content_hash", "quote_hash",
            name="uq_decision_evidence_dedup",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    decision_id: Mapped[str] = mapped_column(ForeignKey("decisions.id", ondelete="CASCADE"), nullable=False)
    option_key: Mapped[Optional[str]] = mapped_column(String(64))  # None = 공통
    document_id: Mapped[Optional[str]] = mapped_column(ForeignKey("documents.id", ondelete="SET NULL"))
    pinned_version: Mapped[Optional[int]] = mapped_column(Integer)
    pinned_content_hash: Mapped[Optional[str]] = mapped_column(String(128))
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    quote_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    quote_locator: Mapped[Optional[str]] = mapped_column(String(256))
    source_modified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    grade_snapshot: Mapped[Optional[str]] = mapped_column(String(16))
    stance: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="internal")
    external_url: Mapped[Optional[str]] = mapped_column(String(2048))
    external_snapshot: Mapped[Optional[str]] = mapped_column(Text)
    retrieved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    added_by: Mapped[Optional[str]] = mapped_column(String(128))
    retracted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class DecisionVerdict(Base):
    """판정 이력. DB 트리거가 UPDATE/DELETE를 막는다(마이그레이션 0021)."""

    __tablename__ = "decision_verdicts"
    __table_args__ = (Index("ix_decision_verdicts_decision", "decision_id", "decided_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    decision_id: Mapped[str] = mapped_column(ForeignKey("decisions.id", ondelete="RESTRICT"), nullable=False)
    option_key: Mapped[str] = mapped_column(String(64), nullable=False)
    free_text: Mapped[Optional[str]] = mapped_column(Text)
    rationale: Mapped[Optional[str]] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(String(128), nullable=False)
    auth_via: Mapped[str] = mapped_column(String(16), nullable=False)
    decided_via: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ui")
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ai_recommendation_key: Mapped[Optional[str]] = mapped_column(String(64))
    time_to_decide_ms: Mapped[Optional[int]] = mapped_column(Integer)
    evidence_snapshot: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    supersedes_verdict_id: Mapped[Optional[str]] = mapped_column(String(64))
    effective_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    external_only_confirmed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")


class DecisionNonce(Base):
    """UI가 발급하는 단회 nonce (판정 요청을 AI가 임의로 보내지 못하게 하는 보조 장치)."""

    __tablename__ = "decision_nonces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    decision_id: Mapped[str] = mapped_column(ForeignKey("decisions.id", ondelete="CASCADE"), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class OntologyDomain(Base):
    """온톨로지 검수 분야(시드: app.frames.citec_taxonomy). 마이그레이션 0027."""

    __tablename__ = "ontology_domains"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OntologyExpert(Base):
    """분야 담당자 명단. 삭제 대신 active=false."""

    __tablename__ = "ontology_experts"
    __table_args__ = (UniqueConstraint("domain_key", "principal_key", name="uq_ontology_expert"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    domain_key: Mapped[str] = mapped_column(ForeignKey("ontology_domains.key"), nullable=False)
    principal_name: Mapped[str] = mapped_column(String(128), nullable=False)  # display value
    principal_key: Mapped[str] = mapped_column(String(512), nullable=False)  # normalize_name(principal_name)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    added_by: Mapped[str] = mapped_column(String(128), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OntologyProposal(Base):
    """컴포넌트의 분야 소속 / 상위(broader) 제안. 열린 제안(proposed·confirmed)은 (kind, subject, value)당 하나."""

    __tablename__ = "ontology_proposals"
    __table_args__ = (
        CheckConstraint("kind IN ('component_domain','component_broader')", name="ck_ontology_proposals_kind"),
        CheckConstraint(
            "status IN ('proposed','confirmed','rejected','revoked','superseded')", name="ck_ontology_proposals_status"
        ),
        CheckConstraint("proposer_kind IN ('rule','llm','human')", name="ck_ontology_proposals_proposer_kind"),
        Index(
            "uq_ontology_open_proposal", "kind", "subject", "value", unique=True,
            postgresql_where=text("status IN ('proposed','confirmed')"),
        ),
        Index("ix_ontology_proposals_domain_status", "domain_key", "status"),
        Index("ix_ontology_proposals_subject", "subject"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    subject: Mapped[str] = mapped_column(String(256), nullable=False)
    value: Mapped[str] = mapped_column(String(256), nullable=False)
    domain_key: Mapped[str] = mapped_column(ForeignKey("ontology_domains.key"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="proposed")
    proposer_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    proposer_detail: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    confidence: Mapped[Optional[float]] = mapped_column(Float)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    current_value: Mapped[Optional[str]] = mapped_column(String(256))
    superseded_by: Mapped[Optional[str]] = mapped_column(ForeignKey("ontology_proposals.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class OntologyVerdict(Base):
    """온톨로지 판정 이력. DB 트리거가 UPDATE/DELETE를 막는다(마이그레이션 0027)."""

    __tablename__ = "ontology_verdicts"
    __table_args__ = (
        CheckConstraint("verdict IN ('confirm','reject','modify','revoke')", name="ck_ontology_verdicts_verdict"),
        Index("ix_ontology_verdicts_proposal", "proposal_id", "decided_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    proposal_id: Mapped[str] = mapped_column(ForeignKey("ontology_proposals.id", ondelete="RESTRICT"), nullable=False)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    final_value: Mapped[Optional[str]] = mapped_column(String(256))
    rationale: Mapped[Optional[str]] = mapped_column(Text)
    decided_by: Mapped[str] = mapped_column(String(128), nullable=False)
    auth_via: Mapped[str] = mapped_column(String(16), nullable=False)
    acted_as_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    nonce_id: Mapped[Optional[str]] = mapped_column(String(64))
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class OntologyNonce(Base):
    """온톨로지 판정용 단회 nonce(60초, 제안 한정, 발급 대상 한정)."""

    __tablename__ = "ontology_nonces"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=_uuid)
    proposal_id: Mapped[str] = mapped_column(ForeignKey("ontology_proposals.id", ondelete="CASCADE"), nullable=False)
    issued_to: Mapped[Optional[str]] = mapped_column(String(128))
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True))


class OntologyLlmAsk(Base):
    """LLM 제안기가 이미 물어본 컴포넌트(prompt_version별). 마이그레이션 0028."""

    __tablename__ = "ontology_llm_asks"
    __table_args__ = (
        CheckConstraint("outcome IN ('proposed','null','discarded')", name="ck_ontology_llm_asks_outcome"),
    )

    subject: Mapped[str] = mapped_column(String(256), primary_key=True)
    prompt_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DogetherSwimMatch(Base):
    """번호 없는 DOgether [장애사례] 글 ↔ SWIM 장애 내용 매칭 결과. 게시글 metadata에는 쓰지 않는다
    (수집기가 같은 글을 다시 올리면 metadata가 새로 만들어져 덮이기 때문)."""

    __tablename__ = "dogether_swim_matches"
    __table_args__ = (
        UniqueConstraint("post_document_id", "incident_document_id", name="uq_dogether_swim_matches_pair"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    post_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    incident_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)  # content | manual
    score: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    rank: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    signals: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # auto | review | confirmed | rejected
    matcher_version: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class DogetherSwimMatchRun(Base):
    """글별 마지막 매칭 실행 기록 — 후보가 0건이어도 남는다(증분 실행 판단용)."""

    __tablename__ = "dogether_swim_match_runs"

    post_document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    matcher_version: Mapped[str] = mapped_column(String(32), nullable=False)
    candidates: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class LookinSwimMatch(Base):
    """LOOKIN 기술지원 문서 ↔ SWIM 장애 내용 매칭 결과(dogether_swim_matches와 같은 구조)."""

    __tablename__ = "lookin_swim_matches"
    __table_args__ = (
        UniqueConstraint("post_document_id", "incident_document_id", name="uq_lookin_swim_matches_pair"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    post_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    incident_document_id: Mapped[str] = mapped_column(ForeignKey("documents.id", ondelete="CASCADE"), nullable=False)
    method: Mapped[str] = mapped_column(String(16), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    rank: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    signals: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default="{}")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    matcher_version: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class LookinSwimMatchRun(Base):
    __tablename__ = "lookin_swim_match_runs"

    post_document_id: Mapped[str] = mapped_column(
        ForeignKey("documents.id", ondelete="CASCADE"), primary_key=True
    )
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    matcher_version: Mapped[str] = mapped_column(String(32), nullable=False)
    candidates: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
