"""Placeholder adapter for a future LLM-backed issue-analysis agent."""

from __future__ import annotations

from typing import Any

from ..schemas import RequestPayload


class LlmIssueAnalysisAgent:
    """Future production adapter for the open-ended analysis skill.

    The deterministic stub is used in tests and offline execution.  This class
    intentionally raises until credentials, model choice, retry policy, and JSON
    schema validation are wired in a separate integration task.
    """

    def analyze(
        self,
        *,
        request: RequestPayload,
        car_info: dict[str, Any],
        similar_cases: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Raise until the LLM integration is explicitly implemented."""

        raise NotImplementedError("LLM issue analysis is not wired in this offline v2 implementation.")

