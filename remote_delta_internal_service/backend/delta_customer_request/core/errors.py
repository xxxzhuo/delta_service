"""Typed errors for the Delta statement_1 v2 workflow."""

from __future__ import annotations


class DeltaV2Error(Exception):
    """Raised when a v2 stage cannot continue safely."""

    def __init__(self, message: str, *, stage: str = "unknown") -> None:
        super().__init__(message)
        self.stage = stage

