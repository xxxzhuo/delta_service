"""Tests for YAML WeCom target mapping helpers."""

from __future__ import annotations

from app.services.wecom_targets import (
    WeComTargetSpec,
    build_notify_profile,
    resolve_work_order_target_specs,
    target_spec_from_userids,
)
from wecom_notify import AppChatTarget, UserTarget, WebhookTarget


def test_legacy_userids_map_to_user_target() -> None:
    profile = build_notify_profile(target_spec_from_userids(['SanFeng', 'eng_li']))
    assert len(profile.targets) == 1
    assert isinstance(profile.targets[0], UserTarget)
    assert profile.targets[0].userids == ['SanFeng', 'eng_li']


def test_structured_targets_support_webhook_and_app_chat() -> None:
    specs = [
        WeComTargetSpec(type='webhook', url='https://example.com/hook'),
        WeComTargetSpec(type='app_chat', chatid='CHAT001'),
    ]
    profile = build_notify_profile(specs)
    assert isinstance(profile.targets[0], WebhookTarget)
    assert isinstance(profile.targets[1], AppChatTarget)


def test_work_order_prefers_engineer_userid() -> None:
    specs = resolve_work_order_target_specs(
        'eng_li',
        explicit_specs=[WeComTargetSpec(type='webhook', url='https://example.com/hook')],
        fallback_userids=['SanFeng'],
    )
    assert specs[0].type == 'user'
    assert specs[0].ids == ['eng_li']
