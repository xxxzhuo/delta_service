"""Standalone worker loop for processing database-backed jobs.

The worker intentionally reuses the same services as the HTTP API. This keeps
business behavior consistent between local test runs, one-off manual triggers,
the API embedded worker, and the long-running background process used in larger
deployments.
"""

from __future__ import annotations

import time

from app.core.config import get_settings
from app.db.session import get_session_factory, init_db
from app.services.notifications import NotificationService
from app.services.plans import build_plan_generator
from app.services.request_flow import WorkerService


def run_once() -> int:
    """Process one batch of pending jobs and return how many were handled."""

    settings = get_settings()
    init_db()
    session = get_session_factory()()
    try:
        worker = WorkerService(build_plan_generator(settings), NotificationService(settings), max_retry=settings.worker.max_retry)
        return worker.process_pending_jobs(session, limit=settings.worker.batch_size)
    finally:
        session.close()


def main() -> None:
    """Run the polling loop used by the deployed worker container.

    When the shared config selects `worker.mode: embedded`, the API process owns
    polling and this standalone entry exits cleanly. That prevents accidental
    double consumption when an old compose file still starts a worker container.
    """

    settings = get_settings()
    if settings.worker.mode == 'embedded':
        print('worker.mode=embedded; standalone worker is disabled because the API process owns job polling.')
        return
    if settings.worker.mode == 'manual':
        print('worker.mode=manual; standalone worker is disabled. Use /api/internal/worker/run-once for debugging.')
        return
    while True:
        processed = run_once()
        if processed == 0:
            time.sleep(settings.worker.poll_interval_seconds)


if __name__ == '__main__':
    main()
