"""Internal operator directory built from fixed admins plus Delta engineers."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
import time
from typing import Any

from pypinyin import lazy_pinyin

from app.core.config import Settings


ADMIN_USERID = 'zhangjunbao'
ADMIN_NAME = '张君宝'
DEFAULT_PASSWORD = '123456'
ENGINEER_CACHE_SECONDS = 60


@dataclass(frozen=True)
class InternalUser:
    """Runtime internal account used for local MVP authentication."""

    userid: str
    name: str
    roles: list[str]
    password: str

    def has_role(self, role: str) -> bool:
        return role in self.roles


_engineer_cache: dict[str, Any] = {
    'loaded_at': 0.0,
    'users': [],
}


def _pinyin_userid(name: str) -> str:
    """Return a lowercase alphanumeric pinyin account for one display name."""

    raw = ''.join(lazy_pinyin(name or ''))
    normalized = re.sub(r'[^a-zA-Z0-9]+', '', raw).lower()
    return normalized or 'engineer'


def _unique_engineer_accounts(names: list[str]) -> list[InternalUser]:
    """Create deterministic engineer accounts, adding numeric suffixes on clashes."""

    accounts: list[InternalUser] = []
    used: dict[str, int] = {}
    for name in sorted({item.strip() for item in names if item and item.strip()}):
        if name == ADMIN_NAME:
            continue
        base = _pinyin_userid(name)
        count = used.get(base, 0) + 1
        used[base] = count
        userid = base if count == 1 else f'{base}{count}'
        accounts.append(
            InternalUser(
                userid=userid,
                name=name,
                roles=['engineer'],
                password=DEFAULT_PASSWORD,
            )
        )
    return accounts


def _load_engineer_names(settings: Settings) -> list[str]:
    """Read engineer names from the current Delta reference-data snapshot."""

    from app.services.delta_reference_data import DeltaReferenceDataService

    snapshot = DeltaReferenceDataService(settings).current_snapshot()
    names: set[str] = set()
    names.update(str(name).strip() for name in snapshot.senior_skills if str(name).strip())
    names.update(str(name).strip() for name in snapshot.staff_schedule if str(name).strip())
    names.update(str(name).strip() for name in snapshot.engineer_userids if str(name).strip())
    return sorted(names)


def _engineer_users(settings: Settings) -> list[InternalUser]:
    """Return cached dynamic engineer accounts.

    Reference data may be unavailable during first local setup. In that case the
    fixed administrator can still log in and the engineer list is temporarily
    empty until the data snapshot becomes readable.
    """

    now = time.monotonic()
    if now - float(_engineer_cache['loaded_at']) < ENGINEER_CACHE_SECONDS:
        return list(_engineer_cache['users'])

    try:
        from app.services.engineer_identity import list_engineer_identities_from_db

        identities = list_engineer_identities_from_db(settings)
        users = [
            InternalUser(
                userid=identity.wecom_userid,
                name=identity.name,
                roles=['engineer'],
                password=DEFAULT_PASSWORD,
            )
            for identity in identities
            if identity.wecom_userid and identity.name
        ]
        if not users:
            users = _unique_engineer_accounts(_load_engineer_names(settings))
    except Exception:
        users = list(_engineer_cache['users'])
    _engineer_cache['loaded_at'] = now
    _engineer_cache['users'] = users
    return list(users)


def reset_internal_user_cache() -> None:
    """Clear dynamic engineer account cache for tests and admin diagnostics."""

    _engineer_cache['loaded_at'] = 0.0
    _engineer_cache['users'] = []
    _static_admin.cache_clear()


@lru_cache(maxsize=1)
def _static_admin() -> InternalUser:
    return InternalUser(
        userid=ADMIN_USERID,
        name=ADMIN_NAME,
        roles=['admin'],
        password=DEFAULT_PASSWORD,
    )


def list_internal_users(settings: Settings) -> list[InternalUser]:
    """Return fixed administrator plus dynamic engineer accounts."""

    return [_static_admin(), *_engineer_users(settings)]


def find_internal_user(settings: Settings, userid: str) -> InternalUser | None:
    """Return an internal user by login id."""

    needle = (userid or '').strip()
    if not needle:
        return None
    if needle == ADMIN_USERID:
        return _static_admin()
    return next((person for person in list_internal_users(settings) if person.userid == needle), None)


def find_internal_user_by_name(settings: Settings, name: str, role: str | None = None) -> InternalUser | None:
    """Return an internal user by display name and optional role."""

    normalized = (name or '').strip()
    if not normalized:
        return None
    admin = _static_admin()
    if normalized == admin.name and (role is None or admin.has_role(role)):
        return admin
    for person in list_internal_users(settings):
        if role and not person.has_role(role):
            continue
        if person.name == normalized:
            return person
    return None


def public_internal_user_payload(settings: Settings) -> list[dict[str, Any]]:
    """Return a password-free internal-user list for authenticated admin clients."""

    return [
        {
            'userid': person.userid,
            'name': person.name,
            'roles': list(person.roles),
        }
        for person in list_internal_users(settings)
    ]
