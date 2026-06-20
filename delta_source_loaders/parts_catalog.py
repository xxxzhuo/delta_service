"""Loader for the multi-sheet vehicle parts workbook."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from ..io.excel_io import safe_int, sheet_header_map


def load_parts_catalog(inputs_dir: Path) -> dict[str, list[dict[str, Any]]]:
    """Load parts rows for every model-specific sheet."""

    path = inputs_dir / "售后物料出库_车型到物料.xlsx"
    workbook = load_workbook(path, data_only=True, read_only=True)
    catalogs: dict[str, list[dict[str, Any]]] = {}
    for sheet in workbook.worksheets:
        if sheet.title == "售后各车型出库总表":
            continue
        header = sheet_header_map(sheet, header_row=1)
        code_column = next((name for name in ("物料编码", "料号") if name in header), None)
        name_column = next((name for name in ("物料名称", "物料名称描述", "名称/规格") if name in header), None)
        quantity_column = next((name for name in ("发货数量", "交货数量", "数量") if name in header), None)
        if not code_column or not name_column:
            continue
        rows: list[dict[str, Any]] = []
        for row in sheet.iter_rows(min_row=2, values_only=True):
            code = str(row[header[code_column]] or "").strip()
            if not code:
                continue
            rows.append(
                {
                    "code": code,
                    "name": str(row[header[name_column]] or "").strip() or None,
                    "quantity": safe_int(row[header[quantity_column]]) if quantity_column else 0,
                    "sheet": sheet.title,
                }
            )
        catalogs[sheet.title] = rows
    return catalogs

