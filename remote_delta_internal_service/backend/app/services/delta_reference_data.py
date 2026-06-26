"""Reference-data access for the Delta customer-request processor.

The production data source will eventually be a scheduled 简道云 sync, but the
first deployable integration reads the same Excel snapshot shape that the
vendored `delta_customer_request` package already understands. This service
keeps provider construction and cache policy out of the worker so the worker can
focus on request state transitions.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import time

from app.core.config import Settings
from delta_customer_request import (
    CsvReferenceDataProvider,
    ExcelReferenceDataProvider,
    JiandaoyunReferenceDataProvider,
    ReferenceDataSnapshot,
    SqliteJiandaoyunReferenceDataProvider,
)


class DeltaReferenceDataService:
    """Load and cache the current Delta reference-data snapshot.

    `current_snapshot()` reloads the Excel provider after the configured refresh
    interval. If a refresh fails after a previous snapshot was loaded, the old
    snapshot is returned so a transient file/sync issue does not immediately
    stop all worker processing. If no snapshot has ever loaded, the original
    exception is raised because the processor cannot make a safe decision.
    """

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._snapshot: ReferenceDataSnapshot | None = None
        self._loaded_at_monotonic = 0.0

    def current_snapshot(self) -> ReferenceDataSnapshot:
        """Return the active snapshot, refreshing it when the cache expires."""

        now = time.monotonic()
        ttl = max(0, self.settings.delta_processor.refresh_interval_seconds)
        if self._snapshot and (ttl == 0 or now - self._loaded_at_monotonic < ttl):
            return self._snapshot

        try:
            self._snapshot = self._load_snapshot()
            self._loaded_at_monotonic = now
            return self._snapshot
        except Exception:
            if self._snapshot is not None:
                return self._snapshot
            raise

    def _load_snapshot(self) -> ReferenceDataSnapshot:
        """Load one snapshot from the configured provider."""

        processor_settings = self.settings.delta_processor
        if processor_settings.reference_data_provider == 'jiandaoyun':
            jdy = self.settings.jiandaoyun
            provider = JiandaoyunReferenceDataProvider(
                api_key=jdy.api_key,
                host=jdy.host,
                app_id=jdy.app_id,
                forms=jdy.forms,
                field_map=jdy.field_map,
                cache_path=jdy.cache_path,
                page_size=jdy.page_size,
                strict_validation=jdy.strict_validation,
            )
            return provider.current_snapshot()
        if processor_settings.reference_data_provider == 'jiandaoyun_sqlite':
            db_path = self.settings.jiandaoyun.snapshot_db_path or self.settings.jiandaoyun.local_db_path
            provider = SqliteJiandaoyunReferenceDataProvider(db_path)
            return provider.current_snapshot()
        if processor_settings.reference_data_provider == 'csv':
            data_dir = Path(processor_settings.reference_data_dir)
            provider = CsvReferenceDataProvider(data_dir)
            return provider.current_snapshot()

        data_dir = Path(processor_settings.reference_data_dir)
        provider = ExcelReferenceDataProvider(data_dir, snapshot_id=self._excel_snapshot_id(data_dir))
        return provider.current_snapshot()

    @staticmethod
    def _excel_snapshot_id(data_dir: Path) -> str:
        """Build a snapshot id that changes when reference files are refreshed."""

        digest = hashlib.sha1()
        for path in sorted(data_dir.glob('*')):
            if not path.is_file() or path.name.startswith('.'):
                continue
            stat = path.stat()
            digest.update(path.name.encode('utf-8'))
            digest.update(str(stat.st_size).encode('ascii'))
            digest.update(str(stat.st_mtime_ns).encode('ascii'))
        return f'excel:{data_dir}:{digest.hexdigest()[:12]}'
