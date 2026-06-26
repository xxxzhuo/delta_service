"""Authentication endpoints for internal operator portals.

The router intentionally omits the deployment API prefix. ``app.main`` mounts it
under ``server.api_base_path`` so same-domain subpath deployments can move the
whole API surface without editing every route decorator.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status

from app.api.deps import get_admin_identity, get_app_settings, get_current_identity
from app.core.config import Settings
from app.core.security import create_token
from app.schemas.api import LoginRequest, LoginResponse, PublicInternalUser, SwitchRoleRequest
from app.services.internal_users import find_internal_user, public_internal_user_payload

router = APIRouter(prefix='/auth', tags=['auth'])


def _issue_session(person, active_role: str, settings: Settings) -> LoginResponse:
    """Mint a bearer token scoped to one activated role for this person."""

    token = create_token(
        settings.security.jwt_secret,
        subject=person.userid,
        role=active_role,
        name=person.name,
    )
    return LoginResponse(
        access_token=token,
        user_id=person.userid,
        name=person.name,
        role=active_role,
        need_role_selection=False,
        available_roles=list(person.roles),
    )


@router.post('/login', response_model=LoginResponse)
def login(payload: LoginRequest, settings: Settings = Depends(get_app_settings)) -> LoginResponse:
    """Authenticate one configured internal person and optionally mint a session token.

    Single-role accounts always receive a token immediately. Multi-role accounts
    must either pass ``target_role`` on this request or read ``available_roles``
    and follow up with ``POST /api/auth/switch-role`` after authenticating once.
    """

    person = find_internal_user(settings, payload.user_id)
    if not person or payload.password != person.password:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='用户 ID 或密码错误')

    roles = list(person.roles)
    if payload.target_role:
        if payload.target_role not in roles:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail='当前账号不包含请求的角色，请从可用角色中选择',
            )
        return _issue_session(person, payload.target_role, settings)

    if len(roles) == 1:
        return _issue_session(person, roles[0], settings)

    return LoginResponse(
        access_token='',
        user_id=person.userid,
        name=person.name,
        role='',
        need_role_selection=True,
        available_roles=[str(r) for r in roles],
    )


@router.post('/switch-role', response_model=LoginResponse)
def switch_role(
    body: SwitchRoleRequest,
    settings: Settings = Depends(get_app_settings),
    identity: dict = Depends(get_current_identity),
) -> LoginResponse:
    """Re-issue a token for another role that belongs to the same ``userid``.

    The caller must present any still-valid token for this person; the new token
    replaces the prior role activation for API authorization purposes.
    """

    person = find_internal_user(settings, identity['sub'])
    if not person or not person.has_role(body.role):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail='当前账号无权切换到该角色')
    return _issue_session(person, body.role, settings)


@router.get('/internal-users', response_model=list[PublicInternalUser])
def list_internal_operator_users(
    settings: Settings = Depends(get_app_settings),
    _admin: dict = Depends(get_admin_identity),
) -> list[PublicInternalUser]:
    """Return password-free internal users for administrator UI controls."""

    return [PublicInternalUser.model_validate(item) for item in public_internal_user_payload(settings)]
