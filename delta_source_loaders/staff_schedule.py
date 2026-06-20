"""Loaders for senior-technician skills and schedules."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import parse_iso_date, sheet_header_map


def load_senior_skill_matrix(inputs_dir: Path) -> dict[str, dict[str, bool]]:
    """Load senior-technician skill eligibility by issue type.

    `statement_1.md` says an `X` means the technician cannot handle that issue
    type.  Any explicit non-`X` marker is treated as eligible, which keeps this
    logic aligned with the statement rather than only accepting one glyph.
    """

    path = inputs_dir / "一车一档_一矿一档_大工技能_排班.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True)["大工技能表"]
    header = sheet_header_map(sheet, header_row=1)
    skills: dict[str, dict[str, bool]] = {}
    columns = {
        "机械": "机械维修排查",
        "电气": "强电维修排查",
        "液压": "液压维修排查",
        "软件": "软件维修排查",
    }
    for row in sheet.iter_rows(min_row=2, values_only=True):
        name = str(row[header["姓名"]] or "").strip()
        if not name:
            continue
        skills[name] = {}
        for issue_type, column in columns.items():
            marker = str(row[header[column]] or "").strip()
            skills[name][issue_type] = bool(marker) and marker.upper() != "X"
    return skills


def load_staff_schedule(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load senior staff's first available date and previous task."""

    path = inputs_dir / "一车一档_一矿一档_大工技能_排班.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True)["维修人员排班"]
    rows = list(sheet.iter_rows(values_only=True))
    date_cells = rows[2][3:]
    dates = [parse_iso_date(str(cell).split("（")[0].replace("/", "-")) for cell in date_cells if cell]
    schedule: dict[str, dict[str, Any]] = {}
    for row in rows[3:]:
        staff_name = str(row[1] or "").strip()
        position = str(row[2] or "").strip()
        if not staff_name or "大工" not in position:
            continue
        tasks = list(row[3 : 3 + len(dates)])
        first_open_index = None
        for idx, task in enumerate(tasks):
            if task in {None, "", "待定"}:
                first_open_index = idx
                break
        if first_open_index is None:
            available_date = (dates[-1] + timedelta(days=1)).isoformat() if dates else None
            last_task = str(tasks[-1] or "").strip() or None
        else:
            available_date = dates[first_open_index].isoformat()
            previous_tasks = [str(task).strip() for task in tasks[:first_open_index] if str(task or "").strip()]
            last_task = previous_tasks[-1] if previous_tasks else None
        schedule[staff_name] = {"available_date": available_date, "last_task": last_task}
    return schedule

