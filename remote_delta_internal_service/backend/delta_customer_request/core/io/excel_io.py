"""Excel parsing helpers shared by v2 source loaders."""

from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any

from openpyxl.utils.datetime import from_excel


def sheet_header_map(sheet, *, header_row: int) -> dict[str, int]:
    """Build a header-to-index map for one worksheet row."""

    row = next(sheet.iter_rows(min_row=header_row, max_row=header_row, values_only=True))
    return {str(cell).strip(): idx for idx, cell in enumerate(row) if str(cell or "").strip()}


def history_headers(sheet) -> dict[str, int]:
    """Merge the two-row repair-history header into stable semantic keys."""

    row1 = next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))
    row2 = next(sheet.iter_rows(min_row=2, max_row=2, values_only=True))
    headers: dict[str, int] = {}
    current_parent = ""
    for idx, (parent, child) in enumerate(zip(row1, row2)):
        parent_text = str(parent).strip() if str(parent or "").strip() else ""
        child_text = str(child).strip() if str(child or "").strip() else ""
        if parent_text:
            current_parent = parent_text
        if child_text and current_parent:
            key = f"{current_parent}__{child_text}"
        else:
            key = child_text or parent_text or current_parent or f"column_{idx}"
        headers[key] = idx
    return headers


def bool_from_value(value: Any) -> bool:
    """Interpret mixed workbook/request truthy values."""

    if isinstance(value, bool):
        return value
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in {"true", "1", "yes", "y", "是", "需要", "yes ", "√"}


def safe_int(value: Any, default: int = 0) -> int:
    """Convert mixed workbook values into integers."""

    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def safe_float(value: Any, default: float = 0.0) -> float:
    """Convert mixed workbook values into floats."""

    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def excelish_to_date_string(value: Any) -> str | None:
    """Convert workbook date-like values into ISO `YYYY-MM-DD` strings."""

    if value in {None, ""}:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and value > 20000:
        try:
            converted = from_excel(value)
        except Exception:
            return None
        if isinstance(converted, datetime):
            return converted.date().isoformat()
        if isinstance(converted, date):
            return converted.isoformat()
    text = str(value).strip()
    if not text:
        return None
    text = text.replace(".", "-").replace("/", "-")
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        year, month, day = (int(part) for part in text.split("-"))
        return date(year, month, day).isoformat()
    return text


def parse_iso_date(value: str) -> date:
    """Parse one ISO-like date value into a `date` object."""

    cleaned = str(value).strip().replace("/", "-")
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", cleaned):
        year, month, day = (int(part) for part in cleaned.split("-"))
        return date(year, month, day)
    return date.fromisoformat(cleaned)


def join_location(*parts: Any) -> str:
    """Join province/city/county values, omitting empty pieces."""

    cleaned = [str(part).strip() for part in parts if str(part or "").strip()]
    return "-".join(cleaned)

