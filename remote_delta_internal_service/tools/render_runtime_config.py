"""Render runtime config artifacts from the single shared YAML file.

The backend reads YAML through the shared Settings model, while the mini program
needs a generated JavaScript runtime config plus a synchronized
`project.config.json`. The script intentionally stays light on dependencies so
operators can run it on fresh machines without installing the full backend
Python environment.

The script uses `server.public_origin` exactly as configured. It does not infer
temporary hostnames; if a deployment wants an `sslip.io` address, write that full
origin into the YAML or `DELTAEV_PUBLIC_ORIGIN`.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from app.core.config_loader import load_raw_config_dict  # noqa: E402

def _normalize_path(path: str) -> str:
    """Normalize URL path fragments used in derived runtime settings."""

    path = (path or '/').strip()
    if not path.startswith('/'):
        path = '/' + path
    return path.rstrip('/') or '/'


def _join_url(base: str, path: str) -> str:
    """Join a public origin with a relative path without duplicate slashes."""

    return f"{base.rstrip('/')}{_normalize_path(path)}"


def build_runtime_config_payload(server_config: dict) -> dict[str, str]:
    """Return runtime config using the exact configured public origin."""

    origin = server_config['public_origin']

    return {
        'browserOrigin': origin,
        'publicOrigin': origin,
        'apiBaseUrl': _join_url(origin, server_config.get('api_base_path', '/api')),
        'opsBaseUrl': _join_url(origin, server_config.get('ops_base_path', '/ops')),
        'adminBaseUrl': _join_url(origin, server_config.get('admin_base_path', '/admin')),
        'engineerBaseUrl': _join_url(origin, server_config.get('engineer_base_path', '/engineer')),
        'customerBaseUrl': _join_url(origin, server_config.get('customer_base_path', '/customer')),
    }


def build_project_config_payload(existing_config: dict, wechat_config: dict) -> dict:
    """Return a project config with AppID synchronized from shared YAML.

    The WeChat developer tool stores many local editor preferences in
    `project.config.json`, so this helper only updates the fields that are part
    of the shared deployment contract. That keeps the single source of truth in
    `app-config.yaml` without wiping unrelated IDE settings each time we render.
    """

    payload = dict(existing_config)
    payload['appid'] = wechat_config['app_id']
    return payload


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tools/render_runtime_config.py <config-path>')

    config_path = Path(sys.argv[1]).resolve()
    root = ROOT
    config = load_raw_config_dict(config_path)
    server_config = config['server']
    wechat_config = config['wechat_miniprogram']
    runtime_config = build_runtime_config_payload(server_config)
    runtime_target_path = root / 'miniprogram' / 'utils' / 'runtime-config.generated.js'
    runtime_target_path.write_text(
        "// Generated from deploy/config/app-config.yaml.\n"
        f"// browserOrigin mirrors the configured public entry: {runtime_config['browserOrigin']}\n"
        f"// publicOrigin mirrors the configured public entry: {runtime_config['publicOrigin']}\n"
        "module.exports = {\n"
        f"  browserOrigin: '{runtime_config['browserOrigin']}',\n"
        f"  publicOrigin: '{runtime_config['publicOrigin']}',\n"
        f"  apiBaseUrl: '{runtime_config['apiBaseUrl']}',\n"
        f"  opsBaseUrl: '{runtime_config['opsBaseUrl']}',\n"
        f"  adminBaseUrl: '{runtime_config['adminBaseUrl']}',\n"
        f"  engineerBaseUrl: '{runtime_config['engineerBaseUrl']}',\n"
        f"  customerBaseUrl: '{runtime_config['customerBaseUrl']}',\n"
        "};\n",
        encoding='utf-8',
    )
    print(f'Wrote runtime config to {runtime_target_path}')

    project_target_path = root / 'miniprogram' / 'project.config.json'
    existing_project_config: dict[str, object] = {}
    if project_target_path.exists():
        with project_target_path.open('r', encoding='utf-8') as handle:
            existing_project_config = json.load(handle)
    project_config = build_project_config_payload(existing_project_config, wechat_config)
    project_target_path.write_text(
        json.dumps(project_config, ensure_ascii=False, indent=2) + '\n',
        encoding='utf-8',
    )
    print(f'Wrote mini program project config to {project_target_path}')


if __name__ == '__main__':
    main()
