"""One-shot waiting-spare reprocess enqueue command.

This module is intended for cron or a cloud scheduler that runs after the daily
inventory/reference-data refresh. It only enqueues due requests; the regular
worker loop still owns actual Delta processing.
"""

from __future__ import annotations

from app.core.config import get_settings
from app.db.session import get_session_factory, init_db
from app.services.delta_reference_data import DeltaReferenceDataService
from app.services.request_flow import WaitingSpareReprocessService


def run_once() -> dict[str, object]:
    """Enqueue waiting-spare requests whose latest snapshot is stale."""

    settings = get_settings()
    init_db()
    snapshot = DeltaReferenceDataService(settings).current_snapshot()
    session = get_session_factory()()
    try:
        return WaitingSpareReprocessService().enqueue_due_requests(
            session,
            current_snapshot_id=snapshot.snapshot_id,
            reason='scheduled_inventory_refresh',
            limit=settings.worker.batch_size,
        )
    finally:
        session.close()


def main() -> None:
    """Print the enqueue summary for scheduler logs."""

    print(run_once())


if __name__ == '__main__':
    main()
