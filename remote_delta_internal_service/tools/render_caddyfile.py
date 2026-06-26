"""Render the Caddyfile from the shared MVP YAML configuration.

The deployment keeps one operator-managed public origin in
`deploy/config/app-config.yaml`. The value is used exactly as configured; this
script does not derive `sslip.io` or any other alternate hostname.
Static routing splits the dispatcher portal (`ops_base_path`), the administrator
portal (`admin_base_path`), the engineer SPA, and the browser customer portal
(`customer_base_path`) so each surface can keep its own browser session.
"""

from __future__ import annotations

from pathlib import Path
import sys
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from app.core.config_loader import load_raw_config_dict  # noqa: E402


def _extract_hostname(origin: str) -> str:
    """Extract the hostname part from one configured public origin."""

    parsed = urlparse(origin)
    return parsed.hostname or ''


def _normalize_path(path: str) -> str:
    """Normalize one configured URL path for use in Caddy matchers."""

    normalized = (path or '/').strip()
    if not normalized.startswith('/'):
        normalized = '/' + normalized
    return normalized.rstrip('/') or '/'


def _child_path(base: str, child: str) -> str:
    """Join a configured base path with one child segment."""

    return f"{_normalize_path(base).rstrip('/')}/{child.strip('/')}"


def _glob_path(base: str) -> str:
    """Return the Caddy wildcard matcher for a configured base path."""

    normalized = _normalize_path(base)
    return f"{normalized.rstrip('/')}/*" if normalized != '/' else '/*'


def _portal_styles_handler(path: str, stylesheet: str = 'styles.css') -> list[str]:
    """Render a Caddy handler that maps one portal-local stylesheet path."""

    return [
        f"  handle {_child_path(path, 'styles.css')} {{",
        "    root * /srv/ops-web",
        f"    rewrite * /{stylesheet.lstrip('/')}",
        "    file_server",
        "  }",
    ]


def _shared_portal_js_handler(path: str) -> list[str]:
    """Render a handler for the shared dispatcher/admin JavaScript bundle."""

    js_path = _child_path(path, 'js')
    return [
        f"  handle {_glob_path(js_path)} {{",
        "    root * /srv/ops-web/js",
        f"    uri strip_prefix {js_path}",
        "    file_server",
        "  }",
    ]


def build_caddyfile(server_config: dict, storage_config: dict | None = None) -> str:
    """Build a Caddyfile that serves both direct HTTP and optional HTTPS hosts.

    The generated config always keeps an explicit `:80` site so operators can
    continue testing with a raw IP address from a desktop browser. If
    `public_origin` contains a hostname, a matching host-based site is emitted
    for that exact hostname.

    API, upload, and portal paths come from the same YAML settings consumed by
    the backend. That keeps Caddy deployments aligned with direct FastAPI runs
    and avoids root-path assumptions when this service is mounted below a company
    home page namespace.
    """

    http_port = int(server_config.get('caddy_http_port', 80))
    public_origin = server_config['public_origin']
    public_scheme = urlparse(public_origin).scheme.lower()
    public_host = _extract_hostname(public_origin)
    storage_config = storage_config or {}
    api_path = _normalize_path(server_config.get('api_base_path', '/api'))
    ops_path = _normalize_path(server_config.get('ops_base_path', '/ops'))
    admin_path = _normalize_path(server_config.get('admin_base_path', '/admin'))
    engineer_path = _normalize_path(server_config.get('engineer_base_path', '/engineer'))
    customer_path = _normalize_path(server_config.get('customer_base_path', '/customer'))
    uploads_path = _normalize_path(storage_config.get('public_upload_path', '/public/uploads'))

    lines = [
        "{",
        "  auto_https disable_redirects",
        "  # Emit access logs to stdout so `docker logs repair-mvp-proxy` shows HTTP hits during",
        "  # public reachability and ACME troubleshooting (default Caddy is often quiet).",
        "  log {",
        "    output stdout",
        "  }",
        "}",
        "",
        "# Generated from deploy/config/app-config.yaml. Do not edit manually.",
        f"# Public origin: {public_origin}",
        "",
        "(repair_mvp_site) {",
        "  # Serve the role-selection entry page from FastAPI before the static main-site fallback.",
        "  handle /customer_request {",
        "    redir * /customer_request/ 308",
        "  }",
        "",
        "  handle /customer_request/ {",
        "    root * /srv/ops-web",
        "    rewrite * /index.html",
        "    file_server",
        "  }",
        "",
        "  handle /customer_request/styles.css {",
        "    root * /srv/ops-web",
        "    rewrite * /styles.css",
        "    file_server",
        "  }",
        "",
        "  # Keep the configured API prefix intact because the backend mounts routes under it.",
        f"  handle {_glob_path(api_path)} {{",
        "    reverse_proxy api:18080",
        "  }",
        "",
        "  handle /health {",
        "    reverse_proxy api:18080",
        "  }",
        "",
        f"  handle {_glob_path(uploads_path)} {{",
        "    reverse_proxy api:18080",
        "  }",
        "",
        "  # Portal-specific stylesheets. Dispatcher keeps the shared shell CSS;",
        "  # admin and engineer load their own schedule-board styling.",
        *_portal_styles_handler(ops_path),
        *_portal_styles_handler(admin_path, 'admin/styles.css'),
        *_portal_styles_handler(engineer_path, 'engineer/styles.css'),
        "",
        "  # One shared portal bundle; dispatcher and admin mount the same script directory.",
        *_shared_portal_js_handler(ops_path),
        *_shared_portal_js_handler(admin_path),
        "",
        f"  handle_path {_glob_path(ops_path)} {{",
        "    root * /srv/ops-web/dispatcher",
        "    try_files {path} {path}/ /index.html",
        "    file_server",
        "  }",
        "",
        f"  handle_path {_glob_path(admin_path)} {{",
        "    root * /srv/ops-web/admin",
        "    try_files {path} {path}/ /index.html",
        "    file_server",
        "  }",
        "",
        f"  handle_path {_glob_path(engineer_path)} {{",
        "    root * /srv/ops-web/engineer",
        "    # Mirror the same SPA fallback behavior for the engineer portal.",
        "    try_files {path} {path}/ /index.html",
        "    file_server",
        "  }",
        "",
        f"  handle {customer_path} {{",
        f"    redir * {customer_path}/ 308",
        "  }",
        "",
        f"  handle {_child_path(customer_path, 'styles.css')} {{",
        "    root * /srv/customer-web",
        "    rewrite * /styles.css",
        "    file_server",
        "  }",
        f"  handle {_glob_path(_child_path(customer_path, 'js'))} {{",
        "    root * /srv/customer-web/js",
        f"    uri strip_prefix {_child_path(customer_path, 'js')}",
        "    file_server",
        "  }",
        f"  handle_path {_glob_path(customer_path)} {{",
        "    root * /srv/customer-web",
        "    try_files {path} {path}/ /index.html",
        "    file_server",
        "  }",
        "",
        "  handle {",
        "    root * /srv/main-site",
        "    try_files {path} {path}/ /index.html",
        "    file_server",
        "  }",
        "}",
        "",
    ]

    if public_scheme == 'https' and public_host and public_host not in {'127.0.0.1', '0.0.0.0', 'localhost'}:
        lines.extend(
            [
                f"{public_host} {{",
                "  import repair_mvp_site",
                "}",
                "",
            ]
        )

    lines.extend(
        [
            f":{http_port} {{",
            "  import repair_mvp_site",
            "}",
            "",
        ]
    )
    return '\n'.join(lines)


def main() -> None:
    """Render the Caddyfile beside the deployment compose file."""

    if len(sys.argv) != 2:
        raise SystemExit('Usage: python tools/render_caddyfile.py <config-path>')

    config_path = Path(sys.argv[1]).resolve()
    root = ROOT
    config = load_raw_config_dict(config_path)

    target_path = root / 'deploy' / '.generated' / 'Caddyfile'
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(build_caddyfile(config['server'], config.get('storage')), encoding='utf-8')
    print(f'Wrote Caddyfile to {target_path}')


if __name__ == '__main__':
    main()
