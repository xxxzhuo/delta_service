"""简道云 reference-data sync adapter.

The workflow should not call 简道云 on every request.  This adapter models the
background refresh boundary: a caller supplies a fetcher for raw API payloads
and a mapper that converts those payloads into `ReferenceDataSnapshot`.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from .cache import InMemoryReferenceDataCache
from .models import ReferenceDataSnapshot


RawFetcher = Callable[[], Mapping[str, Any]]
SnapshotMapper = Callable[[Mapping[str, Any]], ReferenceDataSnapshot]


class JiandaoyunReferenceDataSync:
    """Refresh reference data from 简道云-shaped payloads into a cache."""

    def __init__(
        self,
        *,
        fetcher: RawFetcher,
        mapper: SnapshotMapper,
        cache: InMemoryReferenceDataCache,
    ) -> None:
        self.fetcher = fetcher
        self.mapper = mapper
        self.cache = cache

    def refresh(self) -> ReferenceDataSnapshot:
        """Fetch raw data, map it to a snapshot, cache it, and return it."""

        raw_payload = self.fetcher()
        snapshot = self.mapper(raw_payload)
        self.cache.update(snapshot)
        return snapshot

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Return the latest cached snapshot for request processing."""

        return self.cache.current_snapshot()
