"""Vehicle-specific parts-sheet selection and CSV caching."""

from __future__ import annotations

from pathlib import Path
from collections.abc import Callable
from typing import Any

from ..history.similarity import normalize_token_text
from ..io.csv_io import write_dict_rows
from ..schemas import ArtifactManifest


PARTS_SHEET_ALIAS_MAP = {
    "WLR-10": ("WLR-10BE标准版",),
    "WLR-19": ("19人车随车备件清单",),
    "WLR-11": ("WLR-11CF标准版", "WLR-11CE标准版", "WLR-11人双向车随车备件清单"),
    "WLR-5": ("WLR-5CF标准版", "WLR-5CE标准版", "5人车随车备件清单"),
    "WLR-8": ("8吨车随车备件清单",),
    "WLR-2": ("WLR-2CF标准版",),
    "WLL-19": ("WLL-19J(罐笼）版",),
    "WLL-5": ("WLL-5J(罐笼）版",),
    "19": ("19人车随车备件清单",),
    "8": ("8吨车随车备件清单",),
    "5": ("5人车随车备件清单",),
}


def resolve_parts_sheet_name(
    car_type: str,
    parts_catalog: dict[str, list[dict[str, Any]]],
    warn: Callable[[str], None] | None = None,
) -> str:
    """Resolve the current car type to a parts sheet."""

    normalized = normalize_token_text(car_type)
    if car_type in parts_catalog:
        return car_type
    for prefix, sheet_names in PARTS_SHEET_ALIAS_MAP.items():
        if not normalized.startswith(normalize_token_text(prefix)):
            continue
        for sheet_name in sheet_names:
            if sheet_name in parts_catalog:
                if warn and prefix != car_type:
                    warn(f"Used staged parts-sheet alias `{prefix} -> {sheet_name}` for car type `{car_type}`.")
                return sheet_name
    for sheet_name, rows in parts_catalog.items():
        if normalized and normalized in normalize_token_text(sheet_name):
            if warn:
                warn(f"Used fuzzy parts-sheet match `{sheet_name}` for car type `{car_type}`.")
            return sheet_name
    raise ValueError(f"No parts sheet could be resolved for car type `{car_type}`.")


def select_parts_sheet(
    car_type: str,
    parts_catalog: dict[str, list[dict[str, Any]]],
    manifest: ArtifactManifest,
) -> tuple[str, list[dict[str, Any]]]:
    """Resolve the current car type and return its parts rows."""

    sheet_name = resolve_parts_sheet_name(car_type, parts_catalog, manifest.warn)
    return sheet_name, parts_catalog[sheet_name]


def write_car_specific_spares_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write the statement-required `car_specific_spares.csv` artifact."""

    write_dict_rows(path, rows, fieldnames=["code", "name", "quantity", "sheet"])
