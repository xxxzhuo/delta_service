"""Smoke tests for browser portal static mounts and UI contracts.

The application serves customer and internal portals as static assets from the
FastAPI process. These tests keep the no-build HTML/JS contract visible to the
backend test suite so route or script regressions are caught before manual
browser verification.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core.config import reset_settings_cache
from app.db.session import reset_db_cache
from app.main import create_app


PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def custom_subpath_client(test_config_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Create a TestClient whose public pages live under `/custom_request`.

    The default fixture keeps the legacy root-level paths. This focused fixture
    proves the same FastAPI process can also serve a service namespace beneath a
    company home page without relying on Caddy path rewriting.
    """

    with test_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)
    config['server'].update(
        {
            'api_base_path': '/custom_request/api',
            'ops_base_path': '/custom_request/ops',
            'admin_base_path': '/custom_request/admin',
            'engineer_base_path': '/custom_request/engineer',
            'customer_base_path': '/custom_request/customer',
        }
    )
    config['storage']['public_upload_path'] = '/custom_request/public/uploads'
    with test_config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)

    monkeypatch.delenv('DELTAEV_PUBLIC_ORIGIN', raising=False)
    monkeypatch.setenv('APP_CONFIG_PATH', str(test_config_path))
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    with TestClient(app) as client:
        yield client
    reset_settings_cache()
    reset_db_cache()


def test_customer_portal_pages_are_served(client) -> None:
    """Ensure 方案 B customer HTML is exposed beside the API."""

    for path in (
        '/customer/',
        '/customer/submit/',
        '/customer/requests/',
        '/customer/styles.css',
        '/customer/js/api.js',
    ):
        response = client.get(path)
        assert response.status_code == 200, path
        assert response.text.strip(), path


def test_static_portals_are_served_from_custom_subpaths(custom_subpath_client) -> None:
    """Expose every browser portal beneath one configurable service namespace."""

    for path in (
        '/custom_request/customer/',
        '/custom_request/customer/submit/',
        '/custom_request/customer/requests/',
        '/custom_request/customer/styles.css',
        '/custom_request/customer/js/api.js',
        '/custom_request/ops/',
        '/custom_request/ops/styles.css',
        '/custom_request/ops/js/portal-app.js',
        '/custom_request/admin/',
        '/custom_request/admin/styles.css',
        '/custom_request/admin/js/portal-app.js',
        '/custom_request/engineer/',
        '/custom_request/engineer/styles.css',
        '/custom_request/engineer/app.js',
    ):
        response = custom_subpath_client.get(path)
        assert response.status_code == 200, path
        assert response.text.strip(), path

    runtime_config = custom_subpath_client.get('/custom_request/api/public/runtime-config').json()
    assert runtime_config['apiBaseUrl'] == 'http://testserver/custom_request/api'
    assert runtime_config['opsBaseUrl'] == 'http://testserver/custom_request/ops'
    assert runtime_config['adminBaseUrl'] == 'http://testserver/custom_request/admin'
    assert runtime_config['engineerBaseUrl'] == 'http://testserver/custom_request/engineer'
    assert runtime_config['customerBaseUrl'] == 'http://testserver/custom_request/customer'


def test_browser_portal_assets_do_not_depend_on_root_absolute_paths() -> None:
    """Keep no-build HTML pages portable under a nested service base path."""

    html_files = [
        PROJECT_ROOT / 'customer-web/index.html',
        PROJECT_ROOT / 'customer-web/submit/index.html',
        PROJECT_ROOT / 'customer-web/requests/index.html',
        PROJECT_ROOT / 'customer-web/success/index.html',
        PROJECT_ROOT / 'customer-web/contact/index.html',
        PROJECT_ROOT / 'ops-web/dispatcher/index.html',
        PROJECT_ROOT / 'ops-web/admin/index.html',
        PROJECT_ROOT / 'ops-web/engineer/index.html',
    ]
    forbidden_fragments = (
        'href="/customer',
        'src="/customer',
        'href="/ops',
        'src="/ops',
        'href="/admin',
        'src="/admin',
        'href="/engineer',
        'src="/engineer',
    )

    for path in html_files:
        text = path.read_text(encoding='utf-8')
        for fragment in forbidden_fragments:
            assert fragment not in text, f'{path.relative_to(PROJECT_ROOT)} still contains {fragment}'

    customer_api = (PROJECT_ROOT / 'customer-web/js/api.js').read_text(encoding='utf-8')
    portal_app = (PROJECT_ROOT / 'ops-web/js/portal-app.js').read_text(encoding='utf-8')
    engineer_app = (PROJECT_ROOT / 'ops-web/engineer/app.js').read_text(encoding='utf-8')
    assert "fetch('/api/public/runtime-config')" not in customer_api
    assert "fetchJson('/api/public/runtime-config')" not in portal_app
    assert "fetchJson('/api/public/runtime-config')" not in engineer_app
    assert 'apiBaseUrl' in portal_app
    assert 'apiBaseUrl' in engineer_app


def test_ops_review_static_contract_includes_material_editor() -> None:
    """Ensure dispatcher custom-review UI still exposes material editing hooks."""

    script = (PROJECT_ROOT / 'ops-web/js/portal-app.js').read_text(encoding='utf-8')

    assert '/material-options' in script
    assert 'id="add-material-row"' in script
    assert 'name="material_code"' in script
    assert 'name="material_quantity"' in script
    assert 'payload.final_plan' in script
