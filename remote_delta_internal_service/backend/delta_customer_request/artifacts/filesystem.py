"""Filesystem artifact sink for local debugging outside the case runner."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class FilesystemArtifactSink:
    """Write JSON-serializable artifacts to a configured directory.

    This sink is intentionally an adapter.  The service core remains file-free,
    while local development can still inspect analysis/order/fallback payloads.
    """

    def __init__(self, output_dir: Path) -> None:
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def record(self, name: str, payload: Any) -> str:
        """Write one artifact as `<name>.json` and return its path."""

        path = self.output_dir / f"{name}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(path)
