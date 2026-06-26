"""Tests for shared public entry derivation and generated deployment artifacts.

These checks lock the "single config file" behavior for public URLs. The system
does not infer alternate hostnames: operators must put the exact externally
reachable origin into the shared config so runtime config generation,
attachment URLs, and the Caddy deployment stay aligned.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import yaml

from app.core.config import Settings, get_default_config_path

HTTP_IP_ORIGIN = 'http://203.0.113.10'
HTTPS_DOMAIN_ORIGIN = 'https://repair.example.com'
LOCAL_HTTP_ORIGIN = 'http://127.0.0.1:18080'


def _load_module(module_name: str, relative_path: str):
    """Load one script module from the repository without requiring a package."""

    repo_root = Path(__file__).resolve().parents[2]
    module_path = repo_root / relative_path
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f'无法加载模块: {module_path}')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


render_caddyfile = _load_module('render_caddyfile', 'tools/render_caddyfile.py')
render_runtime_config = _load_module('render_runtime_config', 'tools/render_runtime_config.py')


def _load_base_config() -> dict:
    """Load the shared sample config used by deployment and tests."""

    with get_default_config_path().open('r', encoding='utf-8') as handle:
        return yaml.safe_load(handle)


def _load_compose_config() -> dict:
    """Load the Docker Compose deployment contract for gateway assertions."""

    repo_root = Path(__file__).resolve().parents[2]
    with (repo_root / 'deploy' / 'docker-compose.yml').open('r', encoding='utf-8') as handle:
        return yaml.safe_load(handle)


def _build_http_ip_config() -> dict:
    """Return one config copy pinned to the HTTP public-IP test scenario.

    These tests intentionally exercise the "operator only has an IP" branch.
    Keeping the scenario explicit makes regressions visible even if the checked-in
    deployment config later switches to a custom HTTPS domain.
    """

    config = _load_base_config()
    config['server']['public_origin'] = HTTP_IP_ORIGIN
    _force_root_public_paths(config)
    return config


def _force_root_public_paths(config: dict) -> None:
    """Pin a config dict to the root-path deployment contract used by defaults.

    The repository's checked-in deployment YAML may target a nested namespace
    such as ``/custom_request/*``. Tests that verify the legacy root-path
    defaults must override those values explicitly, otherwise they silently
    inherit the checked-in deployment shape and stop testing what their names
    claim.
    """

    config['server'].update(
        {
            'api_base_path': '/api',
            'ops_base_path': '/ops',
            'admin_base_path': '/admin',
            'engineer_base_path': '/engineer',
            'customer_base_path': '/customer',
        }
    )
    config['storage']['public_upload_path'] = '/public/uploads'


def test_http_ip_origin_is_used_exactly_as_configured() -> None:
    """Use the configured public IP directly instead of deriving another host."""

    config = _build_http_ip_config()
    settings = Settings.model_validate(config)

    assert settings.server.client_origin == HTTP_IP_ORIGIN
    assert settings.server.api_base_url == f'{HTTP_IP_ORIGIN}/api'
    assert settings.server.ops_base_url == f'{HTTP_IP_ORIGIN}/ops'
    assert settings.server.engineer_base_url == f'{HTTP_IP_ORIGIN}/engineer'
    assert settings.server.admin_base_url == f'{HTTP_IP_ORIGIN}/admin'
    assert settings.server.customer_base_url == f'{HTTP_IP_ORIGIN}/customer'
    assert settings.attachment_base_url == f'{HTTP_IP_ORIGIN}/public/uploads'


def test_https_domain_origin_stays_unchanged() -> None:
    """Keep a real HTTPS domain untouched instead of wrapping it again."""

    config = _load_base_config()
    config['server']['public_origin'] = HTTPS_DOMAIN_ORIGIN
    _force_root_public_paths(config)

    settings = Settings.model_validate(config)

    assert settings.server.client_origin == HTTPS_DOMAIN_ORIGIN
    assert settings.server.api_base_url == f'{HTTPS_DOMAIN_ORIGIN}/api'
    assert settings.attachment_base_url == f'{HTTPS_DOMAIN_ORIGIN}/public/uploads'


def test_loopback_http_origin_stays_direct_for_local_browser_clients() -> None:
    """Keep local-only Uvicorn runs on the configured origin."""

    config = _load_base_config()
    config['server']['public_origin'] = LOCAL_HTTP_ORIGIN
    _force_root_public_paths(config)

    settings = Settings.model_validate(config)
    payload = render_runtime_config.build_runtime_config_payload(config['server'])

    assert settings.server.client_origin == LOCAL_HTTP_ORIGIN
    assert settings.server.api_base_url == f'{LOCAL_HTTP_ORIGIN}/api'
    assert settings.attachment_base_url == f'{LOCAL_HTTP_ORIGIN}/public/uploads'
    assert payload['publicOrigin'] == LOCAL_HTTP_ORIGIN
    assert payload['apiBaseUrl'] == f'{LOCAL_HTTP_ORIGIN}/api'


def test_runtime_config_uses_configured_ip_origin_without_rewriting() -> None:
    """Generate runtime config from the exact configured origin."""

    config = _build_http_ip_config()
    payload = render_runtime_config.build_runtime_config_payload(config['server'])

    assert payload == {
        'browserOrigin': HTTP_IP_ORIGIN,
        'publicOrigin': HTTP_IP_ORIGIN,
        'apiBaseUrl': f'{HTTP_IP_ORIGIN}/api',
        'opsBaseUrl': f'{HTTP_IP_ORIGIN}/ops',
        'adminBaseUrl': f'{HTTP_IP_ORIGIN}/admin',
        'engineerBaseUrl': f'{HTTP_IP_ORIGIN}/engineer',
        'customerBaseUrl': f'{HTTP_IP_ORIGIN}/customer',
    }


def test_nested_base_paths_are_reflected_in_runtime_config_and_caddyfile() -> None:
    """Keep same-domain subpath deployments aligned across generated artifacts."""

    config = _load_base_config()
    config['server'].update(
        {
            'public_origin': HTTPS_DOMAIN_ORIGIN,
            'api_base_path': '/custom_request/api',
            'ops_base_path': '/custom_request/ops',
            'admin_base_path': '/custom_request/admin',
            'engineer_base_path': '/custom_request/engineer',
            'customer_base_path': '/custom_request/customer',
        }
    )
    config['storage']['public_upload_path'] = '/custom_request/public/uploads'

    settings = Settings.model_validate(config)
    payload = render_runtime_config.build_runtime_config_payload(config['server'])
    caddyfile = render_caddyfile.build_caddyfile(config['server'], config['storage'])

    assert settings.server.api_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/api'
    assert settings.server.ops_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/ops'
    assert settings.server.admin_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/admin'
    assert settings.server.engineer_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/engineer'
    assert settings.server.customer_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/customer'
    assert settings.attachment_base_url == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/public/uploads'
    assert payload['apiBaseUrl'] == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/api'
    assert payload['customerBaseUrl'] == f'{HTTPS_DOMAIN_ORIGIN}/custom_request/customer'
    assert 'handle /custom_request/api/* {' in caddyfile
    assert 'handle_path /custom_request/ops/* {' in caddyfile
    assert 'handle_path /custom_request/admin/* {' in caddyfile
    assert 'handle_path /custom_request/engineer/* {' in caddyfile
    assert 'handle_path /custom_request/customer/* {' in caddyfile
    assert 'handle /custom_request/public/uploads/* {' in caddyfile


def test_project_config_appid_is_synced_from_shared_yaml() -> None:
    """Keep the WeChat developer tool AppID aligned with the shared config file."""

    payload = render_runtime_config.build_project_config_payload(
        {
            'description': '维修请求处理系统 MVP 小程序',
            'appid': 'old-app-id',
            'projectname': 'repair-request-mvp',
        },
        {
            'app_id': 'wx-new-app-id',
        },
    )

    assert payload == {
        'description': '维修请求处理系统 MVP 小程序',
        'appid': 'wx-new-app-id',
        'projectname': 'repair-request-mvp',
    }


def test_render_runtime_config_applies_wechat_appid_env_override(monkeypatch) -> None:
    """Rendering should match backend env precedence for mini-program AppID."""

    config = _load_base_config()
    config['wechat_miniprogram']['app_id'] = 'wx-from-yaml'
    monkeypatch.setenv('REPAIR_WECHAT_APP_ID', 'wx-from-env')

    repo_root = Path(__file__).resolve().parents[2]
    temp_config = repo_root / '.local' / '.generated' / 'test-render-runtime-config.yaml'
    temp_config.parent.mkdir(parents=True, exist_ok=True)
    temp_config.write_text(yaml.safe_dump(config, allow_unicode=True), encoding='utf-8')

    merged = render_runtime_config.load_raw_config_dict(temp_config)
    payload = render_runtime_config.build_project_config_payload(
        {'appid': 'old-app-id'},
        merged['wechat_miniprogram'],
    )

    assert payload['appid'] == 'wx-from-env'


def test_caddyfile_uses_only_the_configured_public_origin() -> None:
    """Do not add derived host blocks that the homepage service cannot serve."""

    config = _build_http_ip_config()
    caddyfile = render_caddyfile.build_caddyfile(config['server'], config['storage'])

    assert f'# Public origin: {HTTP_IP_ORIGIN}' in caddyfile
    assert '203-0-113-10.sslip.io {' not in caddyfile
    assert 'try_files {path} {path}/ /index.html' in caddyfile
    assert ':80 {' in caddyfile
    assert 'handle_path /ops/* {' in caddyfile
    assert 'handle_path /admin/* {' in caddyfile
    assert 'handle_path /engineer/* {' in caddyfile
    assert 'handle_path /customer/* {' in caddyfile


def test_compose_registers_delta_with_external_gateway_without_stripping_prefix() -> None:
    """Expose Delta through the shared site gateway while preserving base paths."""

    compose = _load_compose_config()
    api = compose['services']['api']
    labels = api['labels']

    assert 'gateway' in api['networks']
    assert api['environment']['DELTAEV_PUBLIC_ORIGIN'] == '${DELTAEV_PUBLIC_ORIGIN:-}'
    assert labels['caddy'] == '${DELTAEV_GATEWAY_SITE_LABEL:-www.deltaev.cn}'
    assert labels['caddy.handle'] == '/customer_request/*'
    assert labels['caddy.handle.reverse_proxy'] == '{{upstreams 18080}}'
    assert 'caddy.handle_path' not in labels
    assert compose['networks']['gateway']['external'] is True


def test_compose_injects_site_origin_into_worker_container() -> None:
    """Keep async jobs on the same public origin as API-generated links."""

    compose = _load_compose_config()
    worker = compose['services']['worker']

    assert worker['environment']['DELTAEV_PUBLIC_ORIGIN'] == '${DELTAEV_PUBLIC_ORIGIN:-}'


def test_compose_keeps_standalone_proxy_out_of_default_gateway_deployments() -> None:
    """Keep Delta's legacy Caddy available without letting it seize 80/443 by default."""

    compose = _load_compose_config()
    proxy = compose['services']['proxy']

    assert proxy['profiles'] == ['standalone-proxy']
    assert proxy['ports'] == ['80:80', '443:443']
