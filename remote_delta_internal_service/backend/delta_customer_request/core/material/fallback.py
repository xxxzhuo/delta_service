"""Human fallback artifact rendering for unknown spare evidence."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..io.json_io import write_json


def write_human_fallback(
    path: Path,
    *,
    analysis: dict[str, Any],
    spare_unknow: dict[str, dict[str, Any]],
) -> None:
    """Write `human_fallback.json` and terminate material-dependent workflow."""

    payload = dict(analysis)
    payload["status"] = "human_fallback"
    payload["spare_unknow"] = spare_unknow
    write_json(path, payload)

