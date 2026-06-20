"""Enterprise WeCom callback verification and minimal event handling helpers.

The current MVP only needs enough callback support to let WeCom validate the
public URL and to acknowledge encrypted callback events. This is intentionally a
minimal implementation: it verifies signatures, decrypts the payload for basic
observability, and returns `success` without attaching business side effects yet.
"""

from __future__ import annotations

from base64 import b64decode
import hashlib
import logging
import os
from struct import pack, unpack
import xml.etree.ElementTree as ET

from Crypto.Cipher import AES

from app.core.config import Settings

logger = logging.getLogger(__name__)


class WeComCallbackError(ValueError):
    """Raised when a callback cannot be verified or decrypted safely."""


class WeComCallbackService:
    """Verify and decrypt Enterprise WeCom callbacks for MVP testing.

    The service uses the WeCom token, EncodingAESKey, and CorpId from config to:
    - verify the SHA1 signature sent by WeCom;
    - decrypt the encrypted callback body or URL verification payload; and
    - confirm the decrypted message belongs to the configured enterprise.
    """

    block_size = 32

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def verify_url(self, *, msg_signature: str, timestamp: str, nonce: str, echostr: str) -> str:
        """Return the decrypted `echostr` for WeCom URL verification.

        WeCom sends `echostr` in encrypted form during callback URL setup. The
        backend must first validate the request signature and then return the
        decrypted plaintext exactly as expected by WeCom.
        """

        self._assert_signature(msg_signature=msg_signature, timestamp=timestamp, nonce=nonce, encrypted=echostr)
        return self._decrypt(encrypted=echostr)

    def handle_event(self, *, msg_signature: str, timestamp: str, nonce: str, body: bytes) -> dict[str, str]:
        """Decrypt and minimally acknowledge one WeCom callback event.

        The current MVP only needs to prove the callback endpoint works, so the
        event body is decrypted and logged for troubleshooting, then the route
        replies with `success`.
        """

        encrypted = self._extract_encrypt_field(body)
        self._assert_signature(msg_signature=msg_signature, timestamp=timestamp, nonce=nonce, encrypted=encrypted)
        plaintext = self._decrypt(encrypted=encrypted)
        logger.info('WeCom callback received: %s', plaintext)
        return {'result': 'success'}

    def _assert_signature(self, *, msg_signature: str, timestamp: str, nonce: str, encrypted: str) -> None:
        expected = self._build_signature(timestamp=timestamp, nonce=nonce, encrypted=encrypted)
        if expected != (msg_signature or ''):
            raise WeComCallbackError('企业微信回调签名校验失败')

    def _build_signature(self, *, timestamp: str, nonce: str, encrypted: str) -> str:
        parts = [self.settings.wecom.token or '', timestamp or '', nonce or '', encrypted or '']
        parts.sort()
        return hashlib.sha1(''.join(parts).encode('utf-8')).hexdigest()

    def _decrypt(self, *, encrypted: str) -> str:
        aes_key = self._get_aes_key()
        cipher = AES.new(aes_key, AES.MODE_CBC, aes_key[:16])
        encrypted_bytes = b64decode(encrypted)
        padded_plaintext = cipher.decrypt(encrypted_bytes)
        plaintext = self._unpad(padded_plaintext)
        if len(plaintext) < 20:
            raise WeComCallbackError('企业微信回调解密结果长度非法')

        xml_length = unpack('!I', plaintext[16:20])[0]
        xml_end = 20 + xml_length
        xml_bytes = plaintext[20:xml_end]
        receive_id = plaintext[xml_end:].decode('utf-8')
        if receive_id != self.settings.wecom.corp_id:
            raise WeComCallbackError('企业微信回调 CorpId 校验失败')
        return xml_bytes.decode('utf-8')

    def _get_aes_key(self) -> bytes:
        raw_key = (self.settings.wecom.aes_key or '').strip()
        if len(raw_key) != 43:
            raise WeComCallbackError('企业微信 EncodingAESKey 长度非法，应为 43 位')
        return b64decode(f'{raw_key}=')

    def _extract_encrypt_field(self, body: bytes) -> str:
        try:
            root = ET.fromstring(body)
        except ET.ParseError as exc:
            raise WeComCallbackError('企业微信回调 XML 解析失败') from exc
        encrypted = root.findtext('Encrypt', default='').strip()
        if not encrypted:
            raise WeComCallbackError('企业微信回调缺少 Encrypt 字段')
        return encrypted

    def _unpad(self, plaintext: bytes) -> bytes:
        pad_count = plaintext[-1]
        if pad_count < 1 or pad_count > self.block_size:
            raise WeComCallbackError('企业微信回调填充非法')
        return plaintext[:-pad_count]

    @classmethod
    def encrypt_for_test(
        cls,
        *,
        token: str,
        aes_key: str,
        corp_id: str,
        plaintext: str,
        nonce: str,
        timestamp: str,
    ) -> tuple[str, str]:
        """Build one encrypted WeCom test payload plus its signature.

        Tests use this helper to generate realistic encrypted payloads without
        depending on external official SDK code.
        """

        key = b64decode(f'{aes_key}=')
        random_bytes = b'0123456789ABCDEF'
        payload = random_bytes + pack('!I', len(plaintext.encode('utf-8'))) + plaintext.encode('utf-8') + corp_id.encode('utf-8')
        pad_count = cls.block_size - (len(payload) % cls.block_size)
        payload += bytes([pad_count]) * pad_count
        cipher = AES.new(key, AES.MODE_CBC, key[:16])
        encrypted = cipher.encrypt(payload)
        encrypted_text = b64decode(b'').decode('utf-8') if False else None
        encrypted_text = __import__('base64').b64encode(encrypted).decode('utf-8')
        signature_parts = [token, timestamp, nonce, encrypted_text]
        signature_parts.sort()
        signature = hashlib.sha1(''.join(signature_parts).encode('utf-8')).hexdigest()
        return encrypted_text, signature
