"""Contract for the open-ended issue-analysis step."""

from __future__ import annotations

from typing import Any, Protocol

from ..schemas import RequestPayload


class IssueAnalysisAgent(Protocol):
    """Interface implemented by deterministic and future LLM agents."""

    def analyze(
        self,
        *,
        request: RequestPayload,
        car_info: dict[str, Any],
        similar_cases: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Return a statement_1-compatible initial analysis payload."""

