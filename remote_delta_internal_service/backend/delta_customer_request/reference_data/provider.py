"""Provider protocol for current reference-data snapshots."""

from __future__ import annotations

from typing import Protocol

from .models import ReferenceDataSnapshot


class ReferenceDataProvider(Protocol):
    """Object that can provide the current workflow reference-data snapshot."""

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Return the currently active reference-data snapshot."""

