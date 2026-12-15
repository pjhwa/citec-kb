"""Builds the list of proposers a generation run uses (shared by the API router and the CLI)."""

from __future__ import annotations

from typing import Any

from app.ontology_review.proposers import Proposer, RuleProposer


def build_proposers(settings: Any) -> list[Proposer]:
    """Deterministic rule proposer only for now; the LLM proposer is added here (behind its flag) later."""
    return [RuleProposer()]
