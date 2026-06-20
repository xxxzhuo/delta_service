"""Loader for `一料多码.xlsx` with old/new-code lookup support."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import sheet_header_map


def load_material_code_map(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load material-code mappings keyed by both old and latest codes."""

    path = inputs_dir / "一料多码.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True).worksheets[0]
    header = sheet_header_map(sheet, header_row=1)
    mapping: dict[str, dict[str, Any]] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        old_code = str(row[header["物料编号"]] or "").strip()
        if not old_code:
            continue
        new_code = str(row[header["最新通用编号"]] or "").strip() or old_code
        payload = {
            "old_code": old_code,
            "description": str(row[header["物料描述"]] or "").strip() or None,
            "new_code": new_code,
        }
        mapping[old_code] = payload
        mapping[new_code] = payload
    return mapping

