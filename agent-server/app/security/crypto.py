from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import get_settings

_ID_CARD_RE = re.compile(r"(?<!\d)([1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx])(?!\d)")
_PHONE_RE = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
_BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")


def _derive_aes_key() -> bytes:
    settings = get_settings()
    raw = settings.token_encryption_key.strip()
    if raw:
        try:
            decoded = base64.urlsafe_b64decode(raw.encode("ascii"))
            if len(decoded) == 32:
                return decoded
        except Exception:
            pass
        return hashlib.sha256(raw.encode("utf-8")).digest()
    return hashlib.sha256(settings.jwt_secret.encode("utf-8")).digest()


def encrypt_secret(plaintext: str) -> str:
    """Encrypt OAuth tokens or secrets with AES-256-GCM into a compact base64 string."""
    key = _derive_aes_key()
    nonce = os.urandom(12)
    ct = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), None)
    return base64.urlsafe_b64encode(nonce + ct).decode("ascii")


def decrypt_secret(token: str) -> str:
    key = _derive_aes_key()
    raw = base64.urlsafe_b64decode(token.encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(key).decrypt(nonce, ct, None).decode("utf-8")


def mask_pii(text: str) -> str:
    """Mask Chinese ID numbers, mobile numbers, and bank cards before sending to external LLMs."""
    if not text:
        return text
    masked = _ID_CARD_RE.sub(lambda m: f"{m.group(1)[:4]}**********{m.group(1)[-4:]}", text)
    masked = _PHONE_RE.sub(r"\1****\2", masked)
    masked = _BANK_CARD_RE.sub(r"\1********\2", masked)
    return masked


def verify_webhook_signature(secret: str, timestamp: str, raw_body: bytes, signature: str) -> bool:
    """Verify HMAC-SHA256 webhook signature."""
    payload = timestamp.encode("utf-8") + b"." + raw_body
    expected = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip().lower())
