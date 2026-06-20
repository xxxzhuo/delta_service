"""Small authentication helpers for the MVP admin interface.

The production system will likely replace this with enterprise SSO, but the MVP
still needs a portable and dependency-light way to protect admin APIs. The token
format uses signed JSON payloads so local deployments do not need an extra auth
service.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any

from fastapi import HTTPException, status


def _b64_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode('ascii').rstrip('=')


def _b64_decode(raw: str) -> bytes:
    padding = '=' * ((4 - len(raw) % 4) % 4)
    return base64.urlsafe_b64decode((raw + padding).encode('ascii'))


def create_token(
    secret: str,
    subject: str,
    role: str,
    *,
    name: str | None = None,
    expires_in_seconds: int = 3600 * 8,
) -> str:
    """Create a signed internal-user token.

    The token is intentionally simple and self-contained because the MVP does
    not yet rely on external identity providers. The ``role`` argument is the
    activated session role (stored as both ``role`` and ``active_role`` in the
    payload) so multi-role operators can switch portals without changing their
    canonical ``userid`` subject.
    """

    payload = {
        'sub': subject,
        'role': role,
        'active_role': role,
        'name': name or subject,
        'exp': int(time.time()) + expires_in_seconds,
    }
    payload_part = _b64_encode(json.dumps(payload, separators=(',', ':')).encode('utf-8'))
    signature = hmac.new(secret.encode('utf-8'), payload_part.encode('ascii'), hashlib.sha256).hexdigest()
    return f'{payload_part}.{signature}'


def verify_token(secret: str, token: str) -> dict[str, Any]:
    """Validate a token and return its decoded payload."""

    try:
        payload_part, signature = token.split('.', 1)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='无效的访问令牌') from exc

    expected = hmac.new(secret.encode('utf-8'), payload_part.encode('ascii'), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='令牌签名校验失败')

    payload = json.loads(_b64_decode(payload_part).decode('utf-8'))
    if int(payload.get('exp', 0)) < int(time.time()):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail='令牌已过期')
    return payload
