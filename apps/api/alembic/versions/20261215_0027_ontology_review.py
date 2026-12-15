"""ontology_domains / experts / proposals / verdicts (append-only) / nonces

Revision ID: 20261215_0027
Revises: 20261114_0026

New tables only. ontology_verdicts is immutable: triggers reject UPDATE, DELETE and TRUNCATE.
ontology_domains is seeded with the 11 domain keys of app.frames.citec_taxonomy.CITEC_DOMAINS
(hard-coded here so the migration never depends on app code; a test asserts they are equal).
Downgrade drops trigger, function and tables (verdict history is lost).
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "20261215_0027"
down_revision: Union[str, None] = "20261114_0026"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TS = dict(timezone=True)
_DOMAINS = (
    "Linux", "Windows", "VMware", "OpenStack", "Kubernetes", "Middleware",
    "Network", "Storage", "Ceph", "Database", "성능",
)


def upgrade() -> None:
    domains = op.create_table(
        "ontology_domains",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("created_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
    )
    op.bulk_insert(domains, [{"key": k, "label": k, "sort_order": i, "active": True} for i, k in enumerate(_DOMAINS)])

    op.create_table(
        "ontology_experts",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("domain_key", sa.String(64), sa.ForeignKey("ontology_domains.key"), nullable=False),
        sa.Column("principal_name", sa.String(128), nullable=False),  # display value
        sa.Column("principal_key", sa.String(512), nullable=False),  # normalize_name(principal_name)
        sa.Column("active", sa.Boolean, nullable=False, server_default="true"),
        sa.Column("added_by", sa.String(128), nullable=False),
        sa.Column("added_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("domain_key", "principal_key", name="uq_ontology_expert"),
    )

    op.create_table(
        "ontology_proposals",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(256), nullable=False),
        sa.Column("value", sa.String(256), nullable=False),
        sa.Column("domain_key", sa.String(64), sa.ForeignKey("ontology_domains.key"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="proposed"),
        sa.Column("proposer_kind", sa.String(16), nullable=False),
        sa.Column("proposer_detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("confidence", sa.Float),
        sa.Column("evidence", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("current_value", sa.String(256)),
        # the proposal whose confirmation replaced this one (component_broader supersede audit trail)
        sa.Column("superseded_by", sa.String(64), sa.ForeignKey("ontology_proposals.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("kind IN ('component_domain','component_broader')", name="ck_ontology_proposals_kind"),
        sa.CheckConstraint(
            "status IN ('proposed','confirmed','rejected','revoked','superseded')", name="ck_ontology_proposals_status"
        ),
        sa.CheckConstraint("proposer_kind IN ('rule','llm','human')", name="ck_ontology_proposals_proposer_kind"),
    )
    op.create_index(
        "uq_ontology_open_proposal", "ontology_proposals", ["kind", "subject", "value"], unique=True,
        postgresql_where=sa.text("status IN ('proposed','confirmed')"),
    )
    op.create_index("ix_ontology_proposals_domain_status", "ontology_proposals", ["domain_key", "status"])
    op.create_index("ix_ontology_proposals_subject", "ontology_proposals", ["subject"])

    op.create_table(
        "ontology_verdicts",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("proposal_id", sa.String(64), sa.ForeignKey("ontology_proposals.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("final_value", sa.String(256)),
        sa.Column("rationale", sa.Text),
        sa.Column("decided_by", sa.String(128), nullable=False),
        sa.Column("auth_via", sa.String(16), nullable=False),
        sa.Column("acted_as_admin", sa.Boolean, nullable=False, server_default="false"),
        sa.Column("nonce_id", sa.String(64)),
        sa.Column("decided_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("verdict IN ('confirm','reject','modify','revoke')", name="ck_ontology_verdicts_verdict"),
    )
    op.create_index("ix_ontology_verdicts_proposal", "ontology_verdicts", ["proposal_id", "decided_at"])
    op.execute(
        """
        CREATE FUNCTION ontology_verdicts_immutable() RETURNS trigger AS $$
        BEGIN
          RAISE EXCEPTION 'ontology_verdicts is append-only (% not allowed)', TG_OP;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER trg_ontology_verdicts_immutable BEFORE UPDATE OR DELETE ON ontology_verdicts "
        "FOR EACH ROW EXECUTE FUNCTION ontology_verdicts_immutable()"
    )
    op.execute(
        "CREATE TRIGGER trg_ontology_verdicts_no_truncate BEFORE TRUNCATE ON ontology_verdicts "
        "FOR EACH STATEMENT EXECUTE FUNCTION ontology_verdicts_immutable()"
    )

    op.create_table(
        "ontology_nonces",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("proposal_id", sa.String(64), sa.ForeignKey("ontology_proposals.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issued_to", sa.String(128)),
        sa.Column("issued_at", sa.DateTime(**_TS), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(**_TS), nullable=False),
        sa.Column("used_at", sa.DateTime(**_TS)),
    )


def downgrade() -> None:
    op.drop_table("ontology_nonces")
    op.execute("DROP TRIGGER IF EXISTS trg_ontology_verdicts_no_truncate ON ontology_verdicts")
    op.execute("DROP TRIGGER IF EXISTS trg_ontology_verdicts_immutable ON ontology_verdicts")
    op.drop_index("ix_ontology_verdicts_proposal", table_name="ontology_verdicts")
    op.drop_table("ontology_verdicts")
    op.execute("DROP FUNCTION IF EXISTS ontology_verdicts_immutable()")
    op.drop_index("ix_ontology_proposals_subject", table_name="ontology_proposals")
    op.drop_index("ix_ontology_proposals_domain_status", table_name="ontology_proposals")
    op.drop_index("uq_ontology_open_proposal", table_name="ontology_proposals")
    op.drop_table("ontology_proposals")
    op.drop_table("ontology_experts")
    op.drop_table("ontology_domains")
