"""Runtime switch for routing WeCom notifications during test rollout."""

from __future__ import annotations

from pathlib import Path
import json
import os
from typing import Any, Literal

from app.core.config import Settings
from app.services.wecom_targets import WeComTargetSpec, target_spec_from_userids


NotificationMode = Literal['internal_test', 'public']
INTERNAL_TEST_USERIDS = ['13554763921', '13828712060']
VALID_MODES = {'internal_test', 'public'}


def _state_path(settings: Settings) -> Path:
    business_data = getattr(settings, 'business_data', None)
    business_dir = getattr(business_data, 'dir', None)
    if not business_dir:
        import tempfile

        runtime_dir = Path(tempfile.gettempdir()) / 'repair-mvp-runtime'
    else:
        runtime_dir = Path(business_dir).resolve().parent
    return runtime_dir / 'notification-mode.json'


def get_notification_mode(settings: Settings) -> dict[str, Any]:
    """Return the current notification routing mode.

    The default is intentionally `internal_test` for the current closed beta
    phase. Operators can switch to `public` from the admin portal without
    editing `.env` or restarting the service.
    """

    path = _state_path(settings)
    mode: NotificationMode = 'internal_test'
    updated_at = ''
    updated_by = ''
    if path.exists():
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
            candidate = str(payload.get('mode') or '').strip()
            if candidate in VALID_MODES:
                mode = candidate  # type: ignore[assignment]
            updated_at = str(payload.get('updated_at') or '')
            updated_by = str(payload.get('updated_by') or '')
        except (OSError, json.JSONDecodeError):
            mode = 'internal_test'
    return {
        'mode': mode,
        'label': '内测模式' if mode == 'internal_test' else '公测模式',
        'internal_test_receivers': INTERNAL_TEST_USERIDS,
        'updated_at': updated_at,
        'updated_by': updated_by,
    }


def set_notification_mode(settings: Settings, mode: str, *, updated_by: str = '') -> dict[str, Any]:
    """Persist a new notification mode atomically."""

    normalized = str(mode or '').strip()
    if normalized not in VALID_MODES:
        raise ValueError('notification mode must be internal_test or public')
    path = _state_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    from app.core.timezone import beijing_now

    payload = {
        'mode': normalized,
        'internal_test_receivers': INTERNAL_TEST_USERIDS,
        'updated_at': beijing_now().isoformat(),
        'updated_by': updated_by,
    }
    tmp = path.with_name(f'{path.name}.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(tmp, path)
    return get_notification_mode(settings)


def route_notification_targets(
    settings: Settings,
    biz_type: str,
    target_specs: list[WeComTargetSpec],
    payload: dict[str, Any],
) -> tuple[list[WeComTargetSpec], dict[str, Any]]:
    """Route all notification targets through the beta receivers when enabled."""

    state = get_notification_mode(settings)
    if state['mode'] != 'internal_test':
        return target_specs, payload
    routed_payload = dict(payload)
    title = str(routed_payload.get('title') or '')
    if title and not title.startswith('[内测]'):
        routed_payload['title'] = f'[内测] {title}'
    routed_payload['notification_mode'] = 'internal_test'
    routed_payload['original_biz_type'] = biz_type
    return target_spec_from_userids(INTERNAL_TEST_USERIDS), routed_payload
