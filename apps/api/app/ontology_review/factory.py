"""Builds the list of proposers a generation run uses (shared by the API router and the CLI)."""

from __future__ import annotations

import logging
from typing import Any, Optional

from app.ontology_review.llm_broader import BROADER_PROMPT_VERSION, LLMBroaderProposer
from app.ontology_review.llm_proposer import MAX_MODEL_ID_LEN, PROMPT_VERSION, LLMProposer, build_llm_client
from app.ontology_review.proposers import Proposer, RuleProposer

logger = logging.getLogger("citec.ontology_review.factory")


def build_proposers(settings: Any, *, use_llm: Optional[bool] = None,
                    use_llm_broader: Optional[bool] = None) -> list[Proposer]:
    """Rule proposer, plus the LLM proposer only when ONTOLOGY_LLM_ENABLED is on AND `use_llm` is not False
    AND an LLM client can be constructed (a configured backend). The flag is the master switch: `use_llm=True`
    cannot enable it. Nothing is called here; the client is only built.

    The broader LLM proposer (spec 14.4) follows the domain LLM proposer when ONTOLOGY_LLM_BROADER_ENABLED is on
    too; `use_llm_broader=False` skips just that stage (`use_llm=False` skips both, `use_llm_broader=True` cannot
    enable a disabled flag). Both stages share ONTOLOGY_LLM_MAX_CALLS / BATCH_SIZE / DEADLINE per run."""
    proposers: list[Proposer] = [RuleProposer()]
    if not settings.ontology_llm_enabled or use_llm is False:
        return proposers
    client = build_llm_client(settings)
    if client is None:
        logger.warning("ONTOLOGY_LLM_ENABLED is on but no LLM backend is configured; running rules only")
        return proposers
    model_id = str(getattr(client, "model_id", "unknown"))[:MAX_MODEL_ID_LEN]
    proposers.append(LLMProposer(
        client, max_calls=settings.ontology_llm_max_calls, batch_size=settings.ontology_llm_batch_size,
        deadline_seconds=settings.ontology_llm_deadline_seconds, model_id=model_id, prompt_version=PROMPT_VERSION))
    if getattr(settings, "ontology_llm_broader_enabled", False) and use_llm_broader is not False:
        proposers.append(LLMBroaderProposer(
            client, max_calls=settings.ontology_llm_max_calls, batch_size=settings.ontology_llm_batch_size,
            deadline_seconds=settings.ontology_llm_deadline_seconds, model_id=model_id,
            prompt_version=BROADER_PROMPT_VERSION))
    return proposers
