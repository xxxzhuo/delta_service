"""Full Jiandaoyun-to-SQLite reference-data sync command."""

from __future__ import annotations

import argparse
import json
from typing import Any

from app.core.config import get_settings
from app.db.session import get_session_factory, init_db
from app.services.engineer_identity import backfill_engineer_assignments, sync_engineer_identity_map
from delta_customer_request.reference_data.sqlite_jiandaoyun import (
    latest_sync_status,
    sync_jiandaoyun_to_sqlite,
)


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _require_jdy_runtime(settings) -> None:
    missing: list[str] = []
    if not settings.jiandaoyun.api_key.strip():
        missing.append("JDY_API_KEY")
    if not settings.jiandaoyun.app_id.strip():
        missing.append("JDY_APP_ID")
    if not settings.jiandaoyun.forms:
        missing.append("JDY_FORMS_JSON or jiandaoyun.forms")
    if not settings.jiandaoyun.field_map:
        missing.append("JDY_FIELD_MAP_JSON or jiandaoyun.field_map")
    if missing:
        raise RuntimeError("missing Jiandaoyun sync settings: " + ", ".join(missing))


def run_sync() -> dict[str, Any]:
    settings = get_settings()
    _require_jdy_runtime(settings)
    snapshot = sync_jiandaoyun_to_sqlite(
        db_path=settings.jiandaoyun.local_db_path,
        api_key=settings.jiandaoyun.api_key,
        app_id=settings.jiandaoyun.app_id,
        forms=settings.jiandaoyun.forms,
        field_map=settings.jiandaoyun.field_map,
        host=settings.jiandaoyun.host,
        page_size=settings.jiandaoyun.page_size,
        strict_validation=settings.jiandaoyun.strict_validation,
    )
    identity_result = _sync_engineer_identities(settings)
    return {
        "status": "success",
        "local_db_path": settings.jiandaoyun.local_db_path,
        "snapshot_id": snapshot.snapshot_id,
        "row_counts": snapshot.row_counts,
        "validation_warning_count": len(snapshot.validation_warnings),
        "validation_warnings_sample": snapshot.validation_warnings[:20],
        "engineer_identity_map_changed": identity_result["identity_map_changed"],
        "engineer_assignment_backfilled": identity_result["assignment_backfilled"],
    }


def _sync_engineer_identities(settings) -> dict[str, int]:
    init_db()
    with get_session_factory()() as session:
        identity_changed = sync_engineer_identity_map(session, settings)
        assignment_changed = backfill_engineer_assignments(session, settings)
        session.commit()
    return {
        "identity_map_changed": identity_changed,
        "assignment_backfilled": assignment_changed,
    }


def status() -> dict[str, Any]:
    settings = get_settings()
    payload = latest_sync_status(settings.jiandaoyun.local_db_path)
    payload["local_db_path"] = settings.jiandaoyun.local_db_path
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Jiandaoyun reference data into local SQLite.")
    parser.add_argument("--status", action="store_true", help="Only print latest local sync status.")
    args = parser.parse_args()
    if args.status:
        _print_json(status())
        return
    _print_json(run_sync())


if __name__ == "__main__":
    main()
