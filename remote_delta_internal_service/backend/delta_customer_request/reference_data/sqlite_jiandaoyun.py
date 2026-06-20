"""SQLite-backed Jiandaoyun reference-data snapshots.

This module keeps the live request path independent from Jiandaoyun network
availability. A scheduled sync writes full Jiandaoyun payloads plus the mapped
``ReferenceDataSnapshot`` into a local SQLite database; the runtime provider only
reads the latest successful snapshot.
"""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, Mapping

from jdy_client import JdyClient, JdyCredentials

from .jiandaoyun_loader import JiandaoyunReferenceDataProvider
from .models import ReferenceDataSnapshot


SCHEMA_VERSION = "jdy-reference-sqlite.v1"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _json_dumps(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _json_loads(payload: str | bytes | None, default: Any) -> Any:
    if not payload:
        return default
    return json.loads(payload)


def _snapshot_from_payload(payload: Mapping[str, Any]) -> ReferenceDataSnapshot:
    sources = {
        "vehicles": payload.get("vehicles", {}),
        "customers": payload.get("customers", {}),
        "parts_catalog": payload.get("parts_catalog", {}),
        "material_codes": payload.get("material_codes", {}),
        "pricing": payload.get("pricing", {}),
        "inventory": payload.get("inventory", {}),
        "distance_matrix": payload.get("distance_matrix", {}),
        "senior_skills": payload.get("senior_skills", {}),
        "staff_schedule": payload.get("staff_schedule", {}),
        "history_cases": payload.get("history_cases", []),
    }
    return ReferenceDataSnapshot.from_sources(
        sources=sources,
        snapshot_id=str(payload.get("snapshot_id") or "jiandaoyun_sqlite:unknown"),
        source=str(payload.get("source") or "jiandaoyun_sqlite"),
        fetched_at=payload.get("fetched_at"),
        expires_at=payload.get("expires_at"),
        engineer_userids=payload.get("engineer_userids") or {},
        validation_warnings=payload.get("validation_warnings") or [],
    )


def connect_reference_db(path: str | Path) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS jdy_sync_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            finished_at TEXT,
            duration_seconds REAL,
            app_id TEXT NOT NULL DEFAULT '',
            forms_json TEXT NOT NULL DEFAULT '{}',
            row_counts_json TEXT NOT NULL DEFAULT '{}',
            validation_warnings_json TEXT NOT NULL DEFAULT '[]',
            snapshot_id TEXT NOT NULL DEFAULT '',
            error_message TEXT NOT NULL DEFAULT '',
            schema_version TEXT NOT NULL DEFAULT 'jdy-reference-sqlite.v1'
        );

        CREATE TABLE IF NOT EXISTS jdy_raw_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            form_name TEXT NOT NULL,
            entry_id TEXT NOT NULL,
            record_index INTEGER NOT NULL,
            record_id TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES jdy_sync_runs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_jdy_raw_records_run_form
            ON jdy_raw_records(run_id, form_name);

        CREATE TABLE IF NOT EXISTS jdy_logical_records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            group_name TEXT NOT NULL,
            record_key TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES jdy_sync_runs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_jdy_logical_records_run_group
            ON jdy_logical_records(run_id, group_name);

        CREATE TABLE IF NOT EXISTS jdy_reference_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER NOT NULL,
            snapshot_id TEXT NOT NULL UNIQUE,
            source TEXT NOT NULL,
            fetched_at TEXT NOT NULL,
            row_counts_json TEXT NOT NULL DEFAULT '{}',
            validation_warnings_json TEXT NOT NULL DEFAULT '[]',
            snapshot_json TEXT NOT NULL,
            is_current INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            FOREIGN KEY(run_id) REFERENCES jdy_sync_runs(id)
        );
        CREATE INDEX IF NOT EXISTS idx_jdy_reference_snapshots_current
            ON jdy_reference_snapshots(is_current, id);
        """
    )
    conn.commit()


def _record_id(record: Mapping[str, Any]) -> str:
    for key in ("_id", "id", "record_id", "data_id"):
        value = record.get(key)
        if value:
            return str(value)
    return ""


def _iter_logical_records(sources: Mapping[str, Any], engineer_userids: Mapping[str, str]):
    for group_name, payload in sources.items():
        if group_name == "engineer_userids":
            continue
        if isinstance(payload, dict):
            for key, value in payload.items():
                yield group_name, str(key), value
        elif isinstance(payload, list):
            for index, value in enumerate(payload):
                if isinstance(value, Mapping):
                    key = str(value.get("request_id") or value.get("id") or index)
                else:
                    key = str(index)
                yield group_name, key, value
    for name, userid in engineer_userids.items():
        yield "engineer_userids", str(name), {"engineer_name": name, "wecom_userid": userid}


def sync_jiandaoyun_to_sqlite(
    *,
    db_path: str | Path,
    api_key: str,
    app_id: str,
    forms: Mapping[str, str],
    field_map: Mapping[str, Mapping[str, str]],
    host: str = "https://api.jiandaoyun.com/api",
    page_size: int = 100,
    strict_validation: bool = False,
) -> ReferenceDataSnapshot:
    """Fetch all configured Jiandaoyun forms and store a local snapshot."""

    conn = connect_reference_db(db_path)
    ensure_schema(conn)
    started_at = _utc_now_iso()
    start_monotonic = time.monotonic()
    cursor = conn.execute(
        """
        INSERT INTO jdy_sync_runs (status, started_at, app_id, forms_json, schema_version)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("running", started_at, app_id, _json_dumps(dict(forms)), SCHEMA_VERSION),
    )
    run_id = int(cursor.lastrowid)
    conn.commit()

    try:
        provider = JiandaoyunReferenceDataProvider(
            api_key=api_key,
            app_id=app_id,
            forms=forms,
            field_map=field_map,
            host=host,
            page_size=page_size,
            strict_validation=strict_validation,
        )
        missing_forms = sorted(provider.REQUIRED_FORMS - set(k for k, v in provider.forms.items() if v))
        if missing_forms:
            raise RuntimeError(f"missing Jiandaoyun forms: {', '.join(missing_forms)}")
        missing_fields = provider._missing_required_field_map()
        if missing_fields:
            raise RuntimeError(f"missing Jiandaoyun field mappings: {', '.join(missing_fields)}")
        if not api_key.strip():
            raise RuntimeError("missing JDY_API_KEY")
        if not app_id.strip():
            raise RuntimeError("missing JDY_APP_ID")

        raw: dict[str, list[dict[str, Any]]] = {}
        form_warnings: list[str] = []
        credentials = JdyCredentials(api_key=api_key, host=host)
        with JdyClient(credentials) as client:
            for name, entry_id in provider.forms.items():
                if not entry_id:
                    continue
                try:
                    raw[name] = list(client.iter_records(app_id, entry_id, page_size=page_size))
                except Exception as exc:
                    if name in provider.REQUIRED_FORMS:
                        raise RuntimeError(f"failed to fetch required Jiandaoyun form `{name}`: {exc}") from exc
                    raw[name] = []
                    form_warnings.append(f"optional Jiandaoyun form `{name}` was skipped after fetch failure: {exc}")

        sources = provider._map_sources(raw)
        warnings = [*form_warnings, *provider._validate_sources(sources)]
        if warnings and strict_validation:
            raise RuntimeError("Jiandaoyun reference-data validation failed: " + "; ".join(warnings[:10]))

        source_snapshot = ReferenceDataSnapshot.from_sources(
            sources=sources,
            snapshot_id=f"jiandaoyun:{app_id}:{_utc_now_iso()}",
            source="jiandaoyun",
            engineer_userids=sources.get("engineer_userids", {}),
            validation_warnings=warnings,
        )
        snapshot = replace(
            source_snapshot,
            snapshot_id=f"jiandaoyun_sqlite:{run_id}:{source_snapshot.snapshot_id}",
            source="jiandaoyun_sqlite",
        )
        snapshot_payload = asdict(snapshot)
        now = _utc_now_iso()

        with conn:
            for form_name, records in raw.items():
                entry_id = str(provider.forms.get(form_name) or "")
                conn.executemany(
                    """
                    INSERT INTO jdy_raw_records
                        (run_id, form_name, entry_id, record_index, record_id, payload_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (run_id, form_name, entry_id, index, _record_id(record), _json_dumps(record), now)
                        for index, record in enumerate(records)
                    ],
                )
            conn.executemany(
                """
                INSERT INTO jdy_logical_records
                    (run_id, group_name, record_key, payload_json, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (run_id, group_name, record_key, _json_dumps(payload), now)
                    for group_name, record_key, payload in _iter_logical_records(sources, snapshot.engineer_userids)
                ],
            )
            conn.execute("UPDATE jdy_reference_snapshots SET is_current = 0 WHERE is_current = 1")
            conn.execute(
                """
                INSERT INTO jdy_reference_snapshots
                    (run_id, snapshot_id, source, fetched_at, row_counts_json,
                     validation_warnings_json, snapshot_json, is_current, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    run_id,
                    snapshot.snapshot_id,
                    snapshot.source,
                    snapshot.fetched_at,
                    _json_dumps(snapshot.row_counts),
                    _json_dumps(snapshot.validation_warnings),
                    _json_dumps(snapshot_payload),
                    now,
                ),
            )
            finished_at = _utc_now_iso()
            conn.execute(
                """
                UPDATE jdy_sync_runs
                SET status = ?, finished_at = ?, duration_seconds = ?, row_counts_json = ?,
                    validation_warnings_json = ?, snapshot_id = ?, error_message = ''
                WHERE id = ?
                """,
                (
                    "success",
                    finished_at,
                    round(time.monotonic() - start_monotonic, 3),
                    _json_dumps(snapshot.row_counts),
                    _json_dumps(snapshot.validation_warnings),
                    snapshot.snapshot_id,
                    run_id,
                ),
            )
        return snapshot
    except Exception as exc:
        finished_at = _utc_now_iso()
        with conn:
            conn.execute(
                """
                UPDATE jdy_sync_runs
                SET status = ?, finished_at = ?, duration_seconds = ?, error_message = ?
                WHERE id = ?
                """,
                ("failed", finished_at, round(time.monotonic() - start_monotonic, 3), str(exc), run_id),
            )
        raise
    finally:
        conn.close()


class SqliteJiandaoyunReferenceDataProvider:
    """Read the latest successful Jiandaoyun snapshot from local SQLite."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    def current_snapshot(self) -> ReferenceDataSnapshot:
        conn = connect_reference_db(self.db_path)
        ensure_schema(conn)
        try:
            row = conn.execute(
                """
                SELECT snapshot_json
                FROM jdy_reference_snapshots
                WHERE is_current = 1
                ORDER BY id DESC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                row = conn.execute(
                    """
                    SELECT snapshot_json
                    FROM jdy_reference_snapshots
                    ORDER BY id DESC
                    LIMIT 1
                    """
                ).fetchone()
            if row is None:
                raise RuntimeError("No local Jiandaoyun reference snapshot available")
            return _snapshot_from_payload(_json_loads(row["snapshot_json"], {}))
        finally:
            conn.close()


def latest_sync_status(db_path: str | Path) -> dict[str, Any]:
    """Return a compact status summary for scripts and health checks."""

    conn = connect_reference_db(db_path)
    ensure_schema(conn)
    try:
        run = conn.execute(
            """
            SELECT *
            FROM jdy_sync_runs
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        current = conn.execute(
            """
            SELECT snapshot_id, source, fetched_at, row_counts_json,
                   validation_warnings_json, created_at
            FROM jdy_reference_snapshots
            WHERE is_current = 1
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
        return {
            "latest_run": dict(run) if run is not None else None,
            "current_snapshot": {
                **dict(current),
                "row_counts": _json_loads(current["row_counts_json"], {}),
                "validation_warnings": _json_loads(current["validation_warnings_json"], []),
            }
            if current is not None
            else None,
        }
    finally:
        conn.close()
