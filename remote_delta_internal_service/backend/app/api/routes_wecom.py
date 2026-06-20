"""Enterprise WeCom callback routes used for MVP callback/IP-whitelist testing.

These endpoints are active only when ``notifications.provider`` is ``wecom``,
so operators do not maintain a second boolean toggle. ``app.main`` mounts this
router under ``server.api_base_path``; a nested deployment therefore exposes the
callback at ``/custom_request/api/wecom/callback`` without duplicating routes.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status

from app.api.deps import get_app_settings
from app.core.config import Settings
from app.services.wecom_callback import WeComCallbackError, WeComCallbackService

router = APIRouter(tags=['wecom'])


def _get_callback_service(settings: Settings = Depends(get_app_settings)) -> WeComCallbackService:
    """Build the WeCom callback service after basic config validation."""

    if settings.notifications.provider != 'wecom':
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail='企业微信回调仅在 notifications.provider 为 wecom 时可用',
        )
    if not settings.wecom.token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='缺少 wecom.token 配置')
    if not settings.wecom.aes_key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='缺少 wecom.aes_key 配置')
    return WeComCallbackService(settings)


@router.get('/wecom/callback')
def verify_wecom_callback_url(
    msg_signature: str = Query(...),
    timestamp: str = Query(...),
    nonce: str = Query(...),
    echostr: str = Query(...),
    service: WeComCallbackService = Depends(_get_callback_service),
) -> Response:
    """Return the decrypted `echostr` so WeCom can validate this callback URL."""

    try:
        plaintext = service.verify_url(
            msg_signature=msg_signature,
            timestamp=timestamp,
            nonce=nonce,
            echostr=echostr,
        )
    except WeComCallbackError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(content=plaintext, media_type='text/plain; charset=utf-8')


@router.post('/wecom/callback')
async def receive_wecom_callback(
    request: Request,
    msg_signature: str = Query(...),
    timestamp: str = Query(...),
    nonce: str = Query(...),
    service: WeComCallbackService = Depends(_get_callback_service),
) -> Response:
    """Accept one encrypted WeCom callback and acknowledge it with `success`."""

    body = await request.body()
    try:
        service.handle_event(
            msg_signature=msg_signature,
            timestamp=timestamp,
            nonce=nonce,
            body=body,
        )
    except WeComCallbackError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(content='success', media_type='text/plain; charset=utf-8')
