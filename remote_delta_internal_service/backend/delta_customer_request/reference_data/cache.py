"""Reference-data cache primitives for backend service integration."""

from __future__ import annotations

from threading import RLock

from .models import ReferenceDataSnapshot


class InMemoryReferenceDataCache:
    """Thread-safe in-memory holder for the latest reference-data snapshot."""

    def __init__(self, snapshot: ReferenceDataSnapshot | None = None) -> None:
        self._snapshot = snapshot
        self._lock = RLock()

    def update(self, snapshot: ReferenceDataSnapshot) -> None:
        """Replace the current snapshot after a successful refresh."""

        with self._lock:
            self._snapshot = snapshot

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Return the latest snapshot or fail loudly if none is available."""

        with self._lock:
            if self._snapshot is None:
                raise RuntimeError("No reference data snapshot has been loaded.")
            return self._snapshot
