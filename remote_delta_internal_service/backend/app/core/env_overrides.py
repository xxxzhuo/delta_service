"""Apply secret and machine-specific settings from environment variables.

The shared ``deploy/config/app-config.yaml`` keeps internal-user MVP passwords for
now (moving to the database soon). API keys, JWT signing material, and similar
secrets belong in ``deploy/.env`` (from ``deploy/.env.example``, gitignored).
Docker Compose loads ``env_file`` for those overrides.

Most service-specific environment variable names use the ``REPAIR_`` prefix.
The public entrypoint uses the site-wide ``DELTAEV_PUBLIC_ORIGIN`` so all
repositories can share one deployment origin. A variable is applied only when
it is present and non-empty after stripping, except where noted below.
"""

from __future__ import annotations

import json
import os
from typing import Any


class ConfigSecretError(ValueError):
    """Raised when required secrets are missing after YAML + env merge."""


# Documented for README / .env.example (order matches operator checklist).
ENV_DELTAEV_PUBLIC_ORIGIN = 'DELTAEV_PUBLIC_ORIGIN'
ENV_JWT_SECRET = 'REPAIR_JWT_SECRET'
ENV_INTERNAL_USER_PASSWORDS = 'REPAIR_INTERNAL_USER_PASSWORDS'
ENV_WECHAT_APP_ID = 'REPAIR_WECHAT_APP_ID'
ENV_WECHAT_APP_SECRET = 'REPAIR_WECHAT_APP_SECRET'
ENV_WECOM_CORP_ID = 'REPAIR_WECOM_CORP_ID'
ENV_WECOM_AGENT_ID = 'REPAIR_WECOM_AGENT_ID'
ENV_WECOM_AGENT_SECRET = 'REPAIR_WECOM_AGENT_SECRET'
ENV_WECOM_TOKEN = 'REPAIR_WECOM_TOKEN'
ENV_WECOM_AES_KEY = 'REPAIR_WECOM_AES_KEY'
ENV_SERVERCHAN_SEND_KEY = 'REPAIR_SERVERCHAN_SEND_KEY'
ENV_SERVERCHAN_CHANNEL = 'REPAIR_SERVERCHAN_CHANNEL'
ENV_SERVERCHAN_OPENID = 'REPAIR_SERVERCHAN_OPENID'
ENV_NOTIFICATIONS_PROVIDER = 'REPAIR_NOTIFICATIONS_PROVIDER'
ENV_NOTIFICATION_PROVIDER = 'REPAIR_NOTIFICATION_PROVIDER'
ENV_NOTIFICATION_WORK_ORDER_PROVIDER = 'REPAIR_NOTIFICATION_WORK_ORDER_PROVIDER'
ENV_BUSINESS_DATA_PROVIDER = 'REPAIR_BUSINESS_DATA_PROVIDER'
ENV_BUSINESS_DATA_DIR = 'REPAIR_BUSINESS_DATA_DIR'
ENV_DELTA_ENABLED = 'REPAIR_DELTA_ENABLED'
ENV_DELTA_MODE = 'REPAIR_DELTA_MODE'
ENV_DELTA_REFERENCE_DATA_PROVIDER = 'REPAIR_DELTA_REFERENCE_DATA_PROVIDER'
ENV_DELTA_REFERENCE_DATA_DIR = 'REPAIR_DELTA_REFERENCE_DATA_DIR'
ENV_JDY_API_KEY = 'JDY_API_KEY'
ENV_JDY_HOST = 'JDY_HOST'
ENV_JDY_APP_ID = 'JDY_APP_ID'
ENV_JDY_FORMS_JSON = 'JDY_FORMS_JSON'
ENV_JDY_FIELD_MAP_JSON = 'JDY_FIELD_MAP_JSON'
ENV_JDY_CACHE_PATH = 'JDY_CACHE_PATH'
ENV_JDY_LOCAL_DB_PATH = 'JDY_LOCAL_DB_PATH'
ENV_JDY_SNAPSHOT_DB_PATH = 'JDY_SNAPSHOT_DB_PATH'
ENV_SEMANTIC_EMBEDDING_PROVIDER = 'REPAIR_SEMANTIC_EMBEDDING_PROVIDER'
ENV_SEMANTIC_EMBEDDING_MODEL = 'REPAIR_SEMANTIC_EMBEDDING_MODEL'
ENV_LLM_PROVIDER = 'REPAIR_LLM_PROVIDER'
ENV_LLM_BASE_URL = 'REPAIR_LLM_BASE_URL'
ENV_LLM_API_KEY = 'REPAIR_LLM_API_KEY'
ENV_LLM_MODEL = 'REPAIR_LLM_MODEL'

REQUIRED_JDY_FORMS = {
    'history_cases',
    'parts_catalog',
    'material_codes',
    'pricing',
    'inventory',
}
REQUIRED_JDY_FIELD_MAP = {
    'history_cases': {'request_id', 'vehicle_plate', 'problem_desc'},
    'parts_catalog': {'car_type', 'code'},
    'material_codes': {'old_code', 'new_code'},
    'pricing': {'new_code'},
    'inventory': {'code'},
}
OPTIONAL_JDY_FIELD_MAP = {
    'vehicles': {'vehicle_plate', 'car_type', 'customer_name'},
    'customers': {'customer_name'},
    'distance_matrix': {'origin', 'destination', 'distance'},
    'senior_skills': {'engineer_name'},
    'staff_schedule': {'engineer_name'},
    'history_spares': {'spare_code', 'quantity'},
    'mine_engineers': {'mine_name', 'engineer_name'},
}


def _env(name: str) -> str | None:
    """Return a stripped env value, or ``None`` when unset or blank."""

    value = os.environ.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped if stripped else None


def _set_nested(raw: dict[str, Any], key: str, value: Any) -> None:
    """Assign ``value`` into a dotted YAML path.

    Earlier overrides only needed ``section.field`` paths. Semantic/LLM settings
    add deeper paths such as ``delta_processor.llm.model``, so this helper now
    walks and creates intermediate dictionaries while preserving the previous
    one-level behavior.
    """

    parts = key.split('.')
    current = raw
    for section in parts[:-1]:
        current.setdefault(section, {})
        if not isinstance(current[section], dict):
            raise ConfigSecretError(f'配置段 {section!r} 必须是对象才能写入 {key!r}')
        current = current[section]
    current[parts[-1]] = value


def _apply_internal_user_passwords(raw: dict[str, Any], passwords_json: str) -> None:
    """Merge ``REPAIR_INTERNAL_USER_PASSWORDS`` JSON onto ``security.internal_users``."""

    try:
        password_map = json.loads(passwords_json)
    except json.JSONDecodeError as exc:
        raise ConfigSecretError(
            f'{ENV_INTERNAL_USER_PASSWORDS} 必须是 JSON 对象，例如 {{"zhangjunbao":"your-password"}}',
        ) from exc
    if not isinstance(password_map, dict):
        raise ConfigSecretError(f'{ENV_INTERNAL_USER_PASSWORDS} 必须是 JSON 对象（userid -> password）')

    users = raw.get('security', {}).get('internal_users')
    if not isinstance(users, list):
        raise ConfigSecretError('security.internal_users 必须是列表')

    for row in users:
        if not isinstance(row, dict):
            continue
        userid = str(row.get('userid', '')).strip()
        if userid and userid in password_map:
            row['password'] = str(password_map[userid])


def _bool_env_value(value: str) -> bool:
    """Parse a common boolean environment string."""

    return value.strip().lower() in {'1', 'true', 'yes', 'y', 'on'}


def apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Overlay secrets and deployment-specific fields from the process environment."""

    if origin := _env(ENV_DELTAEV_PUBLIC_ORIGIN):
        _set_nested(raw, 'server.public_origin', origin)

    if jwt := _env(ENV_JWT_SECRET):
        _set_nested(raw, 'security.jwt_secret', jwt)

    if passwords_json := _env(ENV_INTERNAL_USER_PASSWORDS):
        _apply_internal_user_passwords(raw, passwords_json)

    if app_id := _env(ENV_WECHAT_APP_ID):
        _set_nested(raw, 'wechat_miniprogram.app_id', app_id)

    if app_secret := _env(ENV_WECHAT_APP_SECRET):
        _set_nested(raw, 'wechat_miniprogram.app_secret', app_secret)

    if corp_id := _env(ENV_WECOM_CORP_ID):
        _set_nested(raw, 'wecom.corp_id', corp_id)

    if agent_id := _env(ENV_WECOM_AGENT_ID):
        _set_nested(raw, 'wecom.agent_id', agent_id)

    if agent_secret := _env(ENV_WECOM_AGENT_SECRET):
        _set_nested(raw, 'wecom.agent_secret', agent_secret)

    if token := _env(ENV_WECOM_TOKEN):
        _set_nested(raw, 'wecom.token', token)

    if aes_key := _env(ENV_WECOM_AES_KEY):
        _set_nested(raw, 'wecom.aes_key', aes_key)

    if send_key := _env(ENV_SERVERCHAN_SEND_KEY):
        _set_nested(raw, 'serverchan.send_key', send_key)

    if provider := (_env(ENV_NOTIFICATION_PROVIDER) or _env(ENV_NOTIFICATIONS_PROVIDER)):
        _set_nested(raw, 'notifications.provider', provider)

    if work_order_provider := _env(ENV_NOTIFICATION_WORK_ORDER_PROVIDER):
        _set_nested(raw, 'notifications.work_order_provider', work_order_provider)

    if business_data_provider := _env(ENV_BUSINESS_DATA_PROVIDER):
        _set_nested(raw, 'business_data.provider', business_data_provider)

    if business_data_dir := _env(ENV_BUSINESS_DATA_DIR):
        _set_nested(raw, 'business_data.dir', business_data_dir)

    if enabled := _env(ENV_DELTA_ENABLED):
        _set_nested(raw, 'delta_processor.enabled', _bool_env_value(enabled))

    if mode := _env(ENV_DELTA_MODE):
        _set_nested(raw, 'delta_processor.mode', mode)

    if reference_data_provider := _env(ENV_DELTA_REFERENCE_DATA_PROVIDER):
        _set_nested(raw, 'delta_processor.reference_data_provider', reference_data_provider)

    if reference_data_dir := _env(ENV_DELTA_REFERENCE_DATA_DIR):
        _set_nested(raw, 'delta_processor.reference_data_dir', reference_data_dir)

    if jdy_api_key := _env(ENV_JDY_API_KEY):
        _set_nested(raw, 'jiandaoyun.api_key', jdy_api_key)

    if jdy_host := _env(ENV_JDY_HOST):
        _set_nested(raw, 'jiandaoyun.host', jdy_host)

    if jdy_app_id := _env(ENV_JDY_APP_ID):
        _set_nested(raw, 'jiandaoyun.app_id', jdy_app_id)

    if jdy_forms_json := _env(ENV_JDY_FORMS_JSON):
        try:
            _set_nested(raw, 'jiandaoyun.forms', json.loads(jdy_forms_json))
        except json.JSONDecodeError as exc:
            raise ConfigSecretError(f'{ENV_JDY_FORMS_JSON} 必须是 JSON 对象') from exc

    if jdy_field_map_json := _env(ENV_JDY_FIELD_MAP_JSON):
        try:
            _set_nested(raw, 'jiandaoyun.field_map', json.loads(jdy_field_map_json))
        except json.JSONDecodeError as exc:
            raise ConfigSecretError(f'{ENV_JDY_FIELD_MAP_JSON} 必须是 JSON 对象') from exc

    if jdy_cache_path := _env(ENV_JDY_CACHE_PATH):
        _set_nested(raw, 'jiandaoyun.cache_path', jdy_cache_path)

    if jdy_local_db_path := _env(ENV_JDY_LOCAL_DB_PATH):
        _set_nested(raw, 'jiandaoyun.local_db_path', jdy_local_db_path)

    if jdy_snapshot_db_path := _env(ENV_JDY_SNAPSHOT_DB_PATH):
        _set_nested(raw, 'jiandaoyun.snapshot_db_path', jdy_snapshot_db_path)

    if embedding_provider := _env(ENV_SEMANTIC_EMBEDDING_PROVIDER):
        _set_nested(raw, 'delta_processor.semantic.embedding_provider', embedding_provider)

    if embedding_model := _env(ENV_SEMANTIC_EMBEDDING_MODEL):
        _set_nested(raw, 'delta_processor.semantic.embedding_model', embedding_model)

    if llm_provider := _env(ENV_LLM_PROVIDER):
        _set_nested(raw, 'delta_processor.llm.provider', llm_provider)

    if llm_base_url := _env(ENV_LLM_BASE_URL):
        _set_nested(raw, 'delta_processor.llm.base_url', llm_base_url)

    if llm_api_key := _env(ENV_LLM_API_KEY):
        _set_nested(raw, 'delta_processor.llm.api_key', llm_api_key)

    if llm_model := _env(ENV_LLM_MODEL):
        _set_nested(raw, 'delta_processor.llm.model', llm_model)

    if channel := _env(ENV_SERVERCHAN_CHANNEL):
        _set_nested(raw, 'serverchan.channel', channel)

    if openid := _env(ENV_SERVERCHAN_OPENID):
        _set_nested(raw, 'serverchan.openid', openid)

    return raw


def validate_required_secrets(raw: dict[str, Any]) -> None:
    """Fail fast when mandatory secrets are still empty after env merge."""

    missing: list[str] = []

    security = raw.get('security') or {}
    if not str(security.get('jwt_secret', '')).strip():
        missing.append(ENV_JWT_SECRET)

    users = security.get('internal_users') or []
    if isinstance(users, list):
        for row in users:
            if not isinstance(row, dict):
                continue
            userid = str(row.get('userid', '')).strip()
            if userid and not str(row.get('password', '')).strip():
                missing.append(f'security.internal_users（userid={userid} 的 password）')

    wechat = raw.get('wechat_miniprogram') or {}
    if not str(wechat.get('app_id', '')).strip():
        missing.append(ENV_WECHAT_APP_ID)
    if not str(wechat.get('app_secret', '')).strip():
        missing.append(ENV_WECHAT_APP_SECRET)

    notifications = raw.get('notifications') or {}
    provider = str(notifications.get('provider', 'mock')).strip()
    work_order_provider = str(notifications.get('work_order_provider', '')).strip()

    if 'wecom' in {provider, work_order_provider}:
        wecom = raw.get('wecom') or {}
        for field, env_name in (
            ('corp_id', ENV_WECOM_CORP_ID),
            ('agent_id', ENV_WECOM_AGENT_ID),
            ('agent_secret', ENV_WECOM_AGENT_SECRET),
        ):
            if not str(wecom.get(field, '')).strip():
                missing.append(env_name)

    delta = raw.get('delta_processor') or {}
    if (
        bool(delta.get('enabled'))
        and str(delta.get('mode', '')).strip() == 'delta'
        and str(delta.get('reference_data_provider', '')).strip() == 'jiandaoyun'
    ):
        jdy = raw.get('jiandaoyun') or {}
        if not str(jdy.get('api_key', '')).strip():
            missing.append(ENV_JDY_API_KEY)
        if not str(jdy.get('app_id', '')).strip():
            missing.append(ENV_JDY_APP_ID)
        forms = jdy.get('forms')
        if not isinstance(forms, dict):
            missing.append('jiandaoyun.forms 或 ' + ENV_JDY_FORMS_JSON)
            forms = {}
        for form_name in sorted(REQUIRED_JDY_FORMS):
            if not str(forms.get(form_name) or '').strip():
                missing.append(f'jiandaoyun.forms.{form_name}')

        field_map = jdy.get('field_map')
        if not isinstance(field_map, dict):
            missing.append('jiandaoyun.field_map 或 ' + ENV_JDY_FIELD_MAP_JSON)
            field_map = {}
        required_field_map = dict(REQUIRED_JDY_FIELD_MAP)
        if str(forms.get('engineer_users') or '').strip():
            required_field_map['engineer_users'] = {'engineer_name', 'wecom_userid'}
        for group, fields in OPTIONAL_JDY_FIELD_MAP.items():
            if str(forms.get(group) or '').strip():
                required_field_map[group] = fields
        for group, fields in required_field_map.items():
            group_map = field_map.get(group)
            if not isinstance(group_map, dict):
                group_map = {}
            for field in sorted(fields):
                if not str(group_map.get(field) or '').strip():
                    missing.append(f'jiandaoyun.field_map.{group}.{field}')

    if missing:
        hint = '请复制 deploy/.env.example 为 deploy/.env 并填写：' + '、'.join(missing)
        raise ConfigSecretError(hint)
