"""Shared data contracts for the Delta statement_1 v2 workflow.

The module keeps the core request, status, and artifact shapes explicit.  Most
stage internals use dictionaries because workbook rows are sparse and evolving,
but public stage boundaries should map back to these contracts.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


WorkflowStatus = Literal["completed", "human_fallback", "waiting_spare", "failed"]


@dataclass(frozen=True)
class RequestPayload:
    """Normalized request payload accepted by v2."""

    request_id: str
    request_date: str
    car_id: str
    description: str
    service_suspension: bool


@dataclass
class ArtifactManifest:
    """Manifest of artifacts produced during one workflow run."""

    artifacts: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)

    def add_artifact(self, name: str, path: Any) -> None:
        """Record one artifact path using a stable artifact name."""

        self.artifacts[name] = str(path)

    def warn(self, message: str) -> None:
        """Record a non-fatal warning."""

        self.warnings.append(message)

    def decide(self, message: str) -> None:
        """Record a notable workflow decision."""

        self.decisions.append(message)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable manifest."""

        return asdict(self)


def request_to_dict(request: RequestPayload) -> dict[str, Any]:
    """Serialize a request dataclass to the statement-shaped dict."""

    return asdict(request)

