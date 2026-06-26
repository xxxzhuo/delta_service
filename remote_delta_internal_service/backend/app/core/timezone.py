"""Timezone helpers for business timestamps.

The service stores SQLite ``DateTime`` values as naive datetimes. New business
timestamps are written in Beijing time, while older rows may still contain naive
UTC values. Serialization can opt into that legacy conversion without changing
the stored data.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


BEIJING_TZ = ZoneInfo('Asia/Shanghai')
LEGACY_UTC_OFFSET = timedelta(hours=8)
BEIJING_STORAGE_CUTOVER = datetime(2026, 6, 23)


def beijing_now() -> datetime:
    """Return current Beijing time as a naive datetime for SQLite storage."""

    return datetime.now(BEIJING_TZ).replace(tzinfo=None)


def beijing_today() -> date:
    """Return today's date in Beijing."""

    return beijing_now().date()


def beijing_compact_now() -> str:
    """Return a compact Beijing timestamp for request and work-order numbers."""

    return beijing_now().strftime('%Y%m%d%H%M%S')


def serialize_beijing_dt(value: datetime | None, *, legacy_utc: bool = True) -> str | None:
    """Serialize a stored timestamp using the system's Beijing-time contract."""

    if value is None:
        return None
    if value.tzinfo is not None:
        return value.astimezone(BEIJING_TZ).replace(tzinfo=None).isoformat()
    should_convert_legacy = legacy_utc and value < BEIJING_STORAGE_CUTOVER
    display_value = value + LEGACY_UTC_OFFSET if should_convert_legacy else value
    return display_value.isoformat()
