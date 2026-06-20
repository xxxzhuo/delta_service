"""Loader for the after-sales material pricing workbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import safe_float, sheet_header_map


def load_pricing_catalog(inputs_dir: Path) -> dict[str, dict[str, Any]]:
    """Load pricing rows keyed by new material code."""

    path = inputs_dir / "售后物料清单报价单.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True).worksheets[0]
    header = sheet_header_map(sheet, header_row=2)
    pricing: dict[str, dict[str, Any]] = {}
    for row in sheet.iter_rows(min_row=3, values_only=True):
        code = str(row[header["新物料编号"]] or "").strip()
        if not code:
            continue
        pricing[code] = {
            "new_name": str(row[header["新物料名称"]] or "").strip() or None,
            "car_type": str(row[header["使用车型"]] or "").strip() or None,
            "subsystem": str(row[header["隶属子系统"]] or "").strip() or None,
            "unit_cost": safe_float(row[header["单个成本"]]),
            "labor_cost": safe_float(row[header["人工成本"]]),
            "unit_price": safe_float(row[header["物料对外含税单价"]]),
            "labor_price": safe_float(row[header["维修标准工时含税总价"]]),
            "total_price": safe_float(row[header["维修料工含税总价合计"]]),
        }
    return pricing

