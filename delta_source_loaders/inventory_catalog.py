"""Loader for the after-sales warehouse inventory workbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import safe_float, sheet_header_map


def load_inventory_catalog(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load inventory rows keyed by material code."""

    path = inputs_dir / "售后服保仓最新安全库存表.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True).worksheets[0]
    header = sheet_header_map(sheet, header_row=1)
    inventory: dict[str, dict[str, Any]] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        code = str(row[header["物料代码"]] or "").strip()
        if not code:
            continue
        inventory[code] = {
            "model": str(row[header["车型"]] or "").strip() or None,
            "warehouses": {
                "深圳仓": {
                    "safety_stock": safe_float(row[header["深圳安全库存"]]),
                    "stock": safe_float(row[header["深圳仓结存数"]]),
                },
                "大柳塔": {
                    "safety_stock": safe_float(row[header["大柳塔安全库存"]]),
                    "stock": safe_float(row[header["大柳塔结存数"]]),
                },
                "宁煤仓": {
                    "safety_stock": safe_float(row[header["宁煤安全库存"]]),
                    "stock": safe_float(row[header["宁煤仓结存数"]]),
                },
            },
        }
    return inventory

