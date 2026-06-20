"""Run observability helpers for Delta v2."""

from __future__ import annotations

from pathlib import Path

from .io.json_io import write_json
from .schemas import ArtifactManifest


def write_manifest(path: Path, manifest: ArtifactManifest) -> None:
    """Write the artifact manifest for a workflow run."""

    write_json(path, manifest.to_dict())

