"""Unit tests for environment variable configuration overlays."""

from __future__ import annotations

import json
import os

import pytest

from app.core.config import DeltaProcessorSettings
from app.core.env_overrides import (
    ENV_DELTAEV_PUBLIC_ORIGIN,
    ENV_JWT_SECRET,
    ENV_DELTA_ENABLED,
    ENV_DELTA_MODE,
    ENV_DELTA_REFERENCE_DATA_DIR,
    ENV_LLM_API_KEY,
    ENV_LLM_BASE_URL,
    ENV_LLM_MODEL,
    ENV_LLM_PROVIDER,
    ENV_NOTIFICATIONS_PROVIDER,
    ENV_SEMANTIC_EMBEDDING_MODEL,
    ENV_SEMANTIC_EMBEDDING_PROVIDER,
    ConfigSecretError,
    apply_env_overrides,
    validate_required_secrets,
)


def _minimal_raw() -> dict:
    return {
        'server': {'public_origin': ''},
        'security': {
            'jwt_secret': '',
            'internal_users': [
                {'userid': 'u1', 'name': 'User', 'role': 'admin', 'password': ''},
            ],
        },
        'wechat_miniprogram': {'app_id': '', 'app_secret': ''},
        'notifications': {'provider': 'mock'},
        'delta_processor': {'enabled': False, 'mode': 'mock', 'reference_data_dir': '', 'semantic': {}, 'llm': {}},
    }


def test_apply_env_overrides_sets_nested_fields(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(ENV_DELTAEV_PUBLIC_ORIGIN, 'http://203.0.113.10')
    monkeypatch.setenv(ENV_JWT_SECRET, 'jwt-from-env')
    monkeypatch.setenv(
        'REPAIR_INTERNAL_USER_PASSWORDS',
        json.dumps({'u1': 'pass-from-env'}),
    )
    monkeypatch.setenv('REPAIR_WECHAT_APP_ID', 'wx-from-env')
    monkeypatch.setenv('REPAIR_WECHAT_APP_SECRET', 'secret-from-env')

    raw = _minimal_raw()
    apply_env_overrides(raw)

    assert raw['server']['public_origin'] == 'http://203.0.113.10'
    assert raw['security']['jwt_secret'] == 'jwt-from-env'
    assert raw['security']['internal_users'][0]['password'] == 'pass-from-env'
    assert raw['wechat_miniprogram']['app_id'] == 'wx-from-env'
    assert raw['wechat_miniprogram']['app_secret'] == 'secret-from-env'


def test_apply_env_overrides_can_force_local_mock_notifications(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local Python runner can avoid real ServerChan/WeCom secrets."""

    monkeypatch.setenv(ENV_NOTIFICATIONS_PROVIDER, 'mock')
    raw = _minimal_raw()
    raw['notifications']['provider'] = 'serverchan'

    apply_env_overrides(raw)

    assert raw['notifications']['provider'] == 'mock'


def test_apply_env_overrides_can_enable_delta_reference_data(monkeypatch: pytest.MonkeyPatch) -> None:
    """Local runner can switch the default mock config into Delta fixture mode."""

    monkeypatch.setenv(ENV_DELTA_ENABLED, 'true')
    monkeypatch.setenv(ENV_DELTA_MODE, 'delta')
    monkeypatch.setenv(ENV_DELTA_REFERENCE_DATA_DIR, '/tmp/delta-reference')
    raw = _minimal_raw()

    apply_env_overrides(raw)

    assert raw['delta_processor']['enabled'] is True
    assert raw['delta_processor']['mode'] == 'delta'
    assert raw['delta_processor']['reference_data_dir'] == '/tmp/delta-reference'


def test_apply_env_overrides_can_configure_semantic_and_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    """Operators can provide shared model and Qwen-compatible LLM settings."""

    monkeypatch.setenv(ENV_SEMANTIC_EMBEDDING_PROVIDER, 'sentence_transformers')
    monkeypatch.setenv(ENV_SEMANTIC_EMBEDDING_MODEL, 'BAAI/bge-m3')
    monkeypatch.setenv(ENV_LLM_PROVIDER, 'openai_compatible')
    monkeypatch.setenv(ENV_LLM_BASE_URL, 'https://dashscope-compatible.example/v1')
    monkeypatch.setenv(ENV_LLM_API_KEY, 'qwen-key')
    monkeypatch.setenv(ENV_LLM_MODEL, 'qwen3.7')
    raw = _minimal_raw()

    apply_env_overrides(raw)

    assert raw['delta_processor']['semantic']['embedding_provider'] == 'sentence_transformers'
    assert raw['delta_processor']['semantic']['embedding_model'] == 'BAAI/bge-m3'
    assert raw['delta_processor']['llm']['provider'] == 'openai_compatible'
    assert raw['delta_processor']['llm']['base_url'] == 'https://dashscope-compatible.example/v1'
    assert raw['delta_processor']['llm']['api_key'] == 'qwen-key'
    assert raw['delta_processor']['llm']['model'] == 'qwen3.7'


def test_delta_processor_settings_rejects_legacy_strategy_field() -> None:
    """Stale deployment YAML should fail fast instead of hiding old selectors."""

    stale_selector = 'analysis_' + 'strategy'
    with pytest.raises(ValueError) as exc:
        DeltaProcessorSettings.model_validate({stale_selector: 'obsolete'})
    assert stale_selector in str(exc.value)


def test_validate_required_secrets_reports_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_JWT_SECRET, raising=False)
    raw = _minimal_raw()
    with pytest.raises(ConfigSecretError) as exc:
        validate_required_secrets(raw)
    assert ENV_JWT_SECRET in str(exc.value)


def test_validate_serverchan_send_key_when_provider_serverchan() -> None:
    raw = _minimal_raw()
    raw['notifications']['provider'] = 'serverchan'
    raw['security']['jwt_secret'] = 'jwt'
    raw['wechat_miniprogram'] = {'app_id': 'wx', 'app_secret': 'sec'}
    raw['security']['internal_users'][0]['password'] = 'p'
    raw['server']['public_origin'] = 'http://example.test'
    with pytest.raises(ConfigSecretError) as exc:
        validate_required_secrets(raw)
    assert 'REPAIR_SERVERCHAN_SEND_KEY' in str(exc.value)
