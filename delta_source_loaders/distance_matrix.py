"""Loader for the staged location distance matrix."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from ..io.excel_io import safe_float


def load_distance_matrix(inputs_dir: Path) -> dict[str, dict[str, float]]:
    """Load location-to-location distances keyed by origin and destination."""

    path = inputs_dir / "地理位置.xlsx"
    sheet = load_workbook(path, data_only=True, read_only=True).worksheets[0]
    rows = list(sheet.iter_rows(values_only=True))
    header = [str(cell).strip() if cell is not None else "" for cell in rows[0]]
    matrix: dict[str, dict[str, float]] = {}
    for row in rows[1:]:
        origin = str(row[0] or "").strip()
        if not origin:
            continue
        matrix[origin] = {}
        for idx in range(1, min(len(row), len(header))):
            dest = header[idx]
            if dest and row[idx] is not None:
                matrix[origin][dest] = safe_float(row[idx])
    return matrix

