"""Map MVP YAML WeCom target specs to ``wecom_notify`` profile objects."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from wecom_notify import (
    AppChatTarget,
    NotifyProfile,
    PartyTarget,
    TagTarget,
    UserTarget,
    WebhookTarget,
)
from wecom_notify.targets import NotifyTarget


class WeComTargetSpec(BaseModel):
    """One WeCom delivery target as configured in ``app-config.yaml``."""

    type: Literal['user', 'party', 'tag', 'app_chat', 'webhook']
    ids: list[str] = Field(default_factory=list)
    chatid: str = ''
    url: str = ''


def target_spec_from_userids(userids: list[str]) -> list[WeComTargetSpec]:
    """Build legacy ``review_receivers`` style config as user targets."""

    cleaned = [value.strip() for value in userids if value and value.strip()]
    if not cleaned:
        return []
    return [WeComTargetSpec(type='user', ids=cleaned)]


def build_notify_profile(specs: list[WeComTargetSpec]) -> NotifyProfile:
    """Convert YAML target specs into a ``NotifyProfile`` for ``wecom_notify``."""

    targets: list[NotifyTarget] = []
    for spec in specs:
        if spec.type == 'user':
            ids = [value.strip() for value in spec.ids if value.strip()]
            if ids:
                targets.append(UserTarget(userids=ids))
            continue
        if spec.type == 'party':
            ids = [value.strip() for value in spec.ids if value.strip()]
            if ids:
                targets.append(PartyTarget(party_ids=ids))
            continue
        if spec.type == 'tag':
            ids = [value.strip() for value in spec.ids if value.strip()]
            if ids:
                targets.append(TagTarget(tag_ids=ids))
            continue
        if spec.type == 'app_chat' and spec.chatid.strip():
            targets.append(AppChatTarget(chatid=spec.chatid.strip()))
            continue
        if spec.type == 'webhook' and spec.url.strip():
            targets.append(WebhookTarget(url=spec.url.strip()))
    return NotifyProfile(targets=targets)


def resolve_work_order_target_specs(
    engineer_userid: str,
    *,
    explicit_specs: list[WeComTargetSpec],
    fallback_userids: list[str],
) -> list[WeComTargetSpec]:
    """Prefer the assigned engineer userid, otherwise use configured defaults."""

    clean_userid = engineer_userid.strip()
    if clean_userid and not clean_userid.startswith('#'):
        return [WeComTargetSpec(type='user', ids=[clean_userid])]
    if explicit_specs:
        return explicit_specs
    return target_spec_from_userids(fallback_userids)


def load_target_specs_from_raw(rows: list[dict[str, Any]] | None) -> list[WeComTargetSpec]:
    """Parse a list of YAML dicts into ``WeComTargetSpec`` models."""

    if not rows:
        return []
    return [WeComTargetSpec.model_validate(row) for row in rows]
