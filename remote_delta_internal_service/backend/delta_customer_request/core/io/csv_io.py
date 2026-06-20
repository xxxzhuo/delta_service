"""CSV helpers for v2 intermediate artifacts."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any


def write_dict_rows(path: Path, rows: list[dict[str, Any]], *, fieldnames: list[str]) -> None:
    """Write rows to CSV using UTF-8 with BOM for spreadsheet compatibility."""

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field) for field in fieldnames})

