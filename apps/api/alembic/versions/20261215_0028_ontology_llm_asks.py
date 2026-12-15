"""ontology_llm_asks: which components the LLM proposer already asked about (per prompt_version)

Revision ID: 20261215_0028
Revises: 20261215_0027

New table only. A row means "this subject's answer was processed for this prompt_version"; the LLM proposer does
not ask again (CLI --retry-llm / API retry_llm=true, or a prompt_version bump, ask on purpose). Downgrade drops it.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "20261215_0028"
down_revision: Union[str, None] = "20261215_0027"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "ontology_llm_asks",
        sa.Column("subject", sa.String(256), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("asked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("subject", "prompt_version", name="pk_ontology_llm_asks"),
        sa.CheckConstraint("outcome IN ('proposed','null','discarded')", name="ck_ontology_llm_asks_outcome"),
    )


def downgrade() -> None:
    op.drop_table("ontology_llm_asks")
