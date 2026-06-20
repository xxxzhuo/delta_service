"""Waiting-spare artifact renderer."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..io.json_io import write_json


def write_waiting_spare(
    path: Path,
    *,
    analysis: dict[str, Any],
    pending_reasons: list[str],
) -> None:
    """Write `waiting_spare.json` for pending-spare dispatch."""

    payload = dict(analysis)
    payload["status"] = "waiting_spare"
    payload["dispatch_status"] = "pending_spare"
    payload["pending_spare_reasons"] = pending_reasons
    payload["estimated_reorder_days"] = "15-45"
    write_json(path, payload)

