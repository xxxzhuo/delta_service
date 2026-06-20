"""In-memory artifact sink for tests and API debug responses."""

from __future__ import annotations

from copy import deepcopy
from typing import Any


class MemoryArtifactSink:
    """Store artifacts in a dict and return stable memory references."""

    def __init__(self) -> None:
        self.records: dict[str, Any] = {}

    def record(self, name: str, payload: Any) -> str:
        """Store a deep copy so later workflow mutation cannot alter artifacts."""

        self.records[name] = deepcopy(payload)
        return f"memory://{name}"
