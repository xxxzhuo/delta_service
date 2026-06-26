"""Shared dispatch schedule-window parsing and validation."""

from __future__ import annotations

from datetime import date
import re

from fastapi import HTTPException, status

from app.core.timezone import beijing_today

SCHEDULE_WINDOWS = ('上午', '下午', '晚上')
DEFAULT_SCHEDULE_WINDOW = '上午'


def normalize_schedule_window(value: str) -> str:
    """Return the canonical Chinese schedule window or raise a 400 error."""

    normalized = (value or '').strip()
    if normalized not in SCHEDULE_WINDOWS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='出工时间窗必须为 上午、下午 或 晚上')
    return normalized


def build_scheduled_at(date_value: str | date, window_value: str) -> str:
    """Build the persisted dispatch slot string used by new work orders."""

    if isinstance(date_value, date):
        normalized_date = date_value.isoformat()
    else:
        normalized_date = (date_value or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}$', normalized_date):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='出工日期格式必须为 YYYY-MM-DD')
    return f'{normalized_date} {normalize_schedule_window(window_value)}'


def parse_scheduled_at(value: str) -> tuple[str, str]:
    """Parse new and historical schedule strings into date plus broad window.

    New values are saved as ``YYYY-MM-DD 上午``. Historical records may be
    ``YYYY-MM-DD HH:MM:SS`` or ``YYYY-MM-DD HH:00-HH:00``; those are mapped to
    broad windows for read-only schedule summaries.
    """

    raw = (value or '').strip()
    if not raw:
        return '', ''

    match = re.match(r'^(\d{4}-\d{2}-\d{2})\s+(上午|下午|晚上)$', raw)
    if match:
        return match.group(1), match.group(2)

    match = re.match(r'^(\d{4}-\d{2}-\d{2})[ T](\d{1,2})', raw)
    if not match:
        return '', ''
    hour = int(match.group(2))
    if hour < 12:
        return match.group(1), '上午'
    if hour < 18:
        return match.group(1), '下午'
    return match.group(1), '晚上'


def default_scheduled_at(timezone_name: str = 'Asia/Shanghai') -> str:
    """Return tomorrow morning as a safe default schedule slot."""

    from datetime import timedelta

    scheduled_date = (beijing_today() + timedelta(days=1)).isoformat()
    return build_scheduled_at(scheduled_date, DEFAULT_SCHEDULE_WINDOW)
