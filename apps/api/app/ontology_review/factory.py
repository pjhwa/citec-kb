"""Builds the list of proposers a generation run uses (shared by the API router and the CLI)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.ontology_review.llm_proposer import MAX_MODEL_ID_LEN, PROMPT_VERSION, LLMProposer, build_llm_client
from app.ontology_review.proposers import Proposer, RuleProposer

logger = logging.getLogger("citec.ontology_review.factory")


def build_proposers(settings: Any, *, use_llm: Optional[bool] = None) -> list[Proposer]:
    """Rule proposer, plus the LLM proposer only when ONTOLOGY_LLM_ENABLED is on AND `use_llm` is not False
    AND an LLM client can be constructed (a configured backend). The flag is the master switch: `use_llm=True`
    cannot enable it. Nothing is called here; the client is only built."""
    proposers: list[Proposer] = [RuleProposer()]
    if not settings.ontology_llm_enabled or use_llm is False:
        return proposers
    client = build_llm_client(settings)
    if client is None:
        logger.warning("ONTOLOGY_LLM_ENABLED is on but no LLM backend is configured; running rules only")
        return proposers
    proposers.append(LLMProposer(
        client, max_calls=settings.ontology_llm_max_calls, batch_size=settings.ontology_llm_batch_size,
        deadline_seconds=settings.ontology_llm_deadline_seconds,
        model_id=str(getattr(client, "model_id", "unknown"))[:MAX_MODEL_ID_LEN], prompt_version=PROMPT_VERSION))
    return proposers
