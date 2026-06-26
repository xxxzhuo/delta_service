"""Shared test fixtures for the repair request MVP.

The fixtures create an isolated SQLite database and temporary config file so the
integration tests exercise the real API and worker services without touching the
operator's local deployment data.
"""

from __future__ import annotations

from pathlib import Path
import os

import pytest
import yaml
from fastapi.testclient import TestClient

from app.core.config import get_default_config_path, reset_settings_cache
from app.db.session import reset_db_cache
from app.main import create_app


@pytest.fixture()
def test_config_path(tmp_path: Path) -> Path:
    """Build one isolated config file with explicit root-path browser entries.

    The checked-in deployment YAML may target a nested service namespace such as
    ``/custom_request/*``. Most tests, however, exercise the legacy root-path
    contract unless they explicitly opt into the subpath fixture. The fixture
    therefore pins every public base path here instead of inheriting whichever
    deployment shape the repository currently happens to check in.
    """

    base_config_path = get_default_config_path()
    with base_config_path.open('r', encoding='utf-8') as handle:
        config = yaml.safe_load(handle)

    db_path = tmp_path / 'repair_mvp_test.db'
    config['database']['url'] = f'sqlite:///{db_path}'
    config['storage']['upload_dir'] = str(tmp_path / 'uploads')
    config['security']['jwt_secret'] = 'test-jwt-secret'
    config['wechat_miniprogram']['app_id'] = 'wx-test-app-id'
    config['wechat_miniprogram']['app_secret'] = 'test-wechat-app-secret'
    config['notifications']['provider'] = 'mock'
    # Most tests trigger the worker explicitly through `/run-once`; disabling
    # automatic polling keeps assertions deterministic while a dedicated
    # embedded-worker test covers the single-process deployment mode.
    config['worker']['mode'] = 'manual'
    config['security']['internal_users'] = [
        {'userid': 'admin_owen', 'name': '管理员 Owen', 'role': 'admin', 'password': 'owen_login'},
        {'userid': 'dispatch_admin', 'name': '调度员 王敏', 'role': 'dispatcher', 'password': 'dispatch_login'},
        {'userid': 'both_roles', 'name': '双角色测试', 'roles': ['admin', 'dispatcher'], 'password': 'both_login'},
        {'userid': 'zhanggong', 'name': '张工', 'role': 'engineer', 'password': 'engineer_login'},
        {'userid': 'wanggong', 'name': '王工', 'role': 'engineer', 'password': 'engineer_login'},
    ]
    config['server']['public_origin'] = 'http://testserver'
    config['server']['api_base_path'] = '/api'
    config['server']['ops_base_path'] = '/ops'
    config['server']['admin_base_path'] = '/admin'
    config['server']['engineer_base_path'] = '/engineer'
    config['server']['customer_base_path'] = '/customer'
    config['server']['review_page_hash'] = '#reviews'
    config['storage']['public_upload_path'] = '/public/uploads'

    config_path = tmp_path / 'app-config.yaml'
    with config_path.open('w', encoding='utf-8') as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)
    return config_path


@pytest.fixture()
def client(test_config_path: Path, monkeypatch: pytest.MonkeyPatch):
    old_config_path = os.environ.get('APP_CONFIG_PATH')
    monkeypatch.delenv('DELTAEV_PUBLIC_ORIGIN', raising=False)
    os.environ['APP_CONFIG_PATH'] = str(test_config_path)
    reset_settings_cache()
    reset_db_cache()
    app = create_app()
    with TestClient(app) as client:
        yield client
    if old_config_path is None:
        os.environ.pop('APP_CONFIG_PATH', None)
    else:
        os.environ['APP_CONFIG_PATH'] = old_config_path
    reset_settings_cache()
    reset_db_cache()
