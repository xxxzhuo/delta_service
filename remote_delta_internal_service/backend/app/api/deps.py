"""FastAPI dependencies used across API routers.

The internal APIs share one lightweight auth model: tokens identify operators by
their enterprise WeCom ``userid``, while the **activated session role** lives in
the signed payload under ``role`` / ``active_role``. Role checks happen close to
the route layer so service code stays focused on business rules.
"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.security import verify_token
from app.db.session import get_db_session
from app.services.internal_users import find_internal_user


def get_db(session: Session = Depends(get_db_session)) -> Session:
    return session


def get_app_settings(settings: Settings = Depends(get_settings)) -> Settings:
    return settings


def get_current_identity(
    authorization: str | None = Header(default=None),
    settings: Settings = Depends(get_app_settings),
) -> dict[str, Any]:
    """Resolve the current internal operator from the Bearer token."""

    if not authorization:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='缺少访问令牌')

    try:
        token_type, token_value = authorization.split(' ', 1)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='访问令牌格式错误') from exc
    if token_type.lower() != 'bearer':
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='不支持的认证方式')
    payload = verify_token(settings.security.jwt_secret, token_value)
    active_role = payload.get('active_role') or payload.get('role')
    if not active_role:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='访问令牌缺少角色信息')
    person = find_internal_user(settings, str(payload.get('sub', '')))
    if not person or not person.has_role(active_role):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='访问令牌对应账号已失效')
    return {
        'sub': person.userid,
        'role': active_role,
        'name': person.name,
    }


def require_roles(*allowed_roles: str):
    """Create a dependency that accepts only the provided internal roles."""

    def _dependency(identity: dict[str, Any] = Depends(get_current_identity)) -> dict[str, Any]:
        if identity['role'] not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='当前账号无权访问该资源')
        return identity

    return _dependency


def get_admin_identity(
    identity: dict[str, Any] = Depends(require_roles('admin')),
) -> dict[str, Any]:
    """Resolve an internal user with administrator-only permissions."""

    return identity


def get_engineer_identity(
    identity: dict[str, Any] = Depends(require_roles('engineer')),
) -> dict[str, Any]:
    """Resolve an engineer who can view only self-owned work orders."""

    return identity
