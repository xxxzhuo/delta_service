"""Load merged YAML + environment config without importing Pydantic models.

Render scripts and shell preflight checks use this module so operators do not
need the full backend virtualenv just to regenerate Caddy or mini-program files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
import os

import yaml

from app.core.env_overrides import apply_env_overrides


def get_default_config_path() -> Path:
    """Return the default shared YAML path relative to the repository root."""

    return Path(__file__).resolve().parents[3] / 'deploy' / 'config' / 'app-config.yaml'


def load_raw_config_dict(config_path: Path | None = None) -> dict[str, Any]:
    """Load YAML and overlay ``REPAIR_*`` environment variables."""

    path = config_path or Path(os.environ.get('APP_CONFIG_PATH', str(get_default_config_path())))
    with path.open('r', encoding='utf-8') as handle:
        raw: dict[str, Any] = yaml.safe_load(handle) or {}
    return apply_env_overrides(raw)
