"""Regression tests for SQLite startup compatibility migrations.

The local MVP persists SQLite data across container restarts. These tests make
sure `init_db()` can patch known backward-compatible column additions on older
databases instead of crashing the first write request after a deploy.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sqlalchemy import text

from app.core.config import reset_settings_cache
from app.db.session import get_engine, init_db, reset_db_cache


def test_init_db_adds_service_suspension_to_legacy_sqlite_schema(
    test_config_path: Path,
    monkeypatch,
) -> None:
    """Startup should patch the legacy `repair_requests` table without deleting data."""

    db_path = test_config_path.parent / 'repair_mvp_test.db'
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE repair_requests (
                id INTEGER PRIMARY KEY,
                request_no TEXT NOT NULL,
                customer_name TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                vehicle_plate TEXT NOT NULL DEFAULT '',
                location TEXT NOT NULL,
                problem_type TEXT NOT NULL,
                problem_desc TEXT NOT NULL,
                attachments_json TEXT NOT NULL DEFAULT '[]',
                wechat_openid TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL,
                selected_plan_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO repair_requests (
                id, request_no, customer_name, customer_phone, vehicle_plate,
                location, problem_type, problem_desc, attachments_json,
                wechat_openid, status, selected_plan_code, created_at, updated_at
            ) VALUES (
                1, 'REQ-LEGACY', '旧数据', '13800000000', '',
                '老矿区', '历史问题', '老版本 SQLite 行', '[]',
                '', 'SUBMITTED', NULL, '2026-06-13 00:00:00', '2026-06-13 00:00:00'
            )
            """
        )
        conn.commit()

    monkeypatch.setenv('APP_CONFIG_PATH', str(test_config_path))
    reset_settings_cache()
    reset_db_cache()

    try:
        init_db()

        with get_engine().connect() as conn:
            columns = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info('repair_requests')")).all()
            }
            row = conn.execute(
                text(
                    "SELECT request_no, service_suspension "
                    "FROM repair_requests WHERE id = 1"
                )
            ).one()
    finally:
        monkeypatch.delenv('APP_CONFIG_PATH', raising=False)
        reset_settings_cache()
        reset_db_cache()

    assert 'service_suspension' in columns
    assert row.request_no == 'REQ-LEGACY'
    assert row.service_suspension == 0
