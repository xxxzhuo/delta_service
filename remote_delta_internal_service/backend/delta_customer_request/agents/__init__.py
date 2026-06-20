"""Agent adapters exposed by the service package."""

from __future__ import annotations

from .contract import IssueAnalysisAgent
from .deterministic import DeterministicIssueAnalysisAgent

__all__ = ["DeterministicIssueAnalysisAgent", "IssueAnalysisAgent"]
