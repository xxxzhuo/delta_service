"""Artifact sink protocol for optional workflow audit outputs."""

from __future__ import annotations

from typing import Any, Protocol


class ArtifactSink(Protocol):
    """Protocol implemented by artifact sinks.

    Production API calls usually do not need intermediate files.  Sinks let the
    service record selected artifacts in memory, on disk, or in external object
    storage without coupling the workflow to one storage mechanism.
    """

    def record(self, name: str, payload: Any) -> str | None:
        """Store one artifact payload and return an optional reference."""


class NoopArtifactSink:
    """Artifact sink used when service calls should not persist intermediates."""

    def record(self, name: str, payload: Any) -> str | None:
        """Ignore the artifact and return no reference."""

        return None
