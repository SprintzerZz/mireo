from __future__ import annotations

import base64
import hashlib
import secrets
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.models import ExternalConnection, utc_now
from app.security.crypto import decrypt_secret, encrypt_secret


def generate_pkce_pair() -> tuple[str, str]:
    """Generate RFC 7636 PKCE (code_verifier, S256 code_challenge) matching anyujia OpenOAuthService."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


class BoxIMClient:
    """Async HTTP client for anyujia Open Platform OAuth2 + 4D read-only rental APIs."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._http = httpx.AsyncClient(timeout=15.0)
        # In-memory PKCE state cache for Phase 2 dev/single-node (production can store in Redis)
        self._pkce_states: dict[str, dict[str, Any]] = {}

    async def aclose(self) -> None:
        await self._http.aclose()

    def create_pkce_state(self, user_id: int) -> tuple[str, str, str]:
        verifier, challenge = generate_pkce_pair()
        state = f"u{user_id}_{secrets.token_hex(8)}"
        self._pkce_states[state] = {"user_id": user_id, "verifier": verifier}
        return state, verifier, challenge

    def pop_pkce_verifier(self, state: str, user_id: int) -> str | None:
        item = self._pkce_states.pop(state, None)
        if item and item.get("user_id") == user_id:
            return str(item["verifier"])
        return None

    async def exchange_code(
        self,
        *,
        code: str,
        redirect_uri: str | None = None,
        code_verifier: str | None = None,
    ) -> dict[str, Any]:
        url = f"{self._settings.boxim_base_url.rstrip('/')}/open/oauth/token"
        resp = await self._http.post(
            url,
            json={
                "grantType": "authorization_code",
                "clientId": self._settings.boxim_oauth_client_id,
                "clientSecret": self._settings.boxim_oauth_client_secret,
                "code": code,
                "redirectUri": redirect_uri or self._settings.boxim_oauth_redirect_uri,
                "codeVerifier": code_verifier or "",
            },
        )
        resp.raise_for_status()
        return _unwrap_boxim_result(resp.json())

    async def refresh_access_token(self, refresh_token: str) -> dict[str, Any]:
        url = f"{self._settings.boxim_base_url.rstrip('/')}/open/oauth/token"
        resp = await self._http.post(
            url,
            json={
                "grantType": "refresh_token",
                "clientId": self._settings.boxim_oauth_client_id,
                "clientSecret": self._settings.boxim_oauth_client_secret,
                "refreshToken": refresh_token,
            },
        )
        resp.raise_for_status()
        return _unwrap_boxim_result(resp.json())

    async def list_contracts(self, access_token: str) -> list[dict[str, Any]]:
        url = f"{self._settings.boxim_base_url.rstrip('/')}/open/v1/rent/contracts"
        resp = await self._http.get(url, headers={"Authorization": f"Bearer {access_token}"})
        resp.raise_for_status()
        data = _unwrap_boxim_result(resp.json())
        return data if isinstance(data, list) else []

    async def get_evidence_bundle(
        self, access_token: str, contract_id: int, chat_limit: int = 200
    ) -> dict[str, Any]:
        url = f"{self._settings.boxim_base_url.rstrip('/')}/open/v1/rent/contracts/{contract_id}/evidence-bundle"
        resp = await self._http.get(
            url,
            params={"chatLimit": chat_limit},
            headers={"Authorization": f"Bearer {access_token}"},
        )
        resp.raise_for_status()
        data = _unwrap_boxim_result(resp.json())
        return data if isinstance(data, dict) else {}

    async def list_appointments(self, access_token: str) -> list[dict[str, Any]]:
        url = f"{self._settings.boxim_base_url.rstrip('/')}/open/v1/rent/appointments"
        resp = await self._http.get(url, headers={"Authorization": f"Bearer {access_token}"})
        resp.raise_for_status()
        data = _unwrap_boxim_result(resp.json())
        return data if isinstance(data, list) else []


async def get_valid_boxim_token(
    db: AsyncSession, user_id: int, client: BoxIMClient
) -> tuple[ExternalConnection | None, str | None]:
    """Decrypt user's anyujia OAuth token and auto-rotate via refresh_token if expiring soon."""
    conn = await db.scalar(
        select(ExternalConnection).where(
            ExternalConnection.user_id == user_id,
            ExternalConnection.provider == "boxim",
            ExternalConnection.status == "ACTIVE",
        )
    )
    if conn is None:
        return None, None

    now = utc_now()
    expires = conn.token_expires_at
    if expires is not None and expires.tzinfo is None:
        expires = expires.replace(tzinfo=now.tzinfo)

    if expires is not None and expires <= now + timedelta(minutes=2):
        if not conn.refresh_token_enc:
            conn.status = "EXPIRED"
            await db.flush()
            return conn, None
        try:
            refreshed = await client.refresh_access_token(decrypt_secret(conn.refresh_token_enc))
            new_access = str(refreshed["access_token"])
            new_refresh = refreshed.get("refresh_token")
            expires_in = int(refreshed.get("expires_in", 7200))
            conn.access_token_enc = encrypt_secret(new_access)
            if new_refresh:
                conn.refresh_token_enc = encrypt_secret(str(new_refresh))
            conn.token_expires_at = now + timedelta(seconds=expires_in)
            conn.updated_at = now
            await db.flush()
            return conn, new_access
        except Exception:
            conn.status = "EXPIRED"
            await db.flush()
            return conn, None

    return conn, decrypt_secret(conn.access_token_enc)


def _unwrap_boxim_result(body: Any) -> Any:
    if isinstance(body, dict) and "code" in body and "data" in body:
        if body["code"] != 200:
            raise RuntimeError(body.get("message") or f"anyujia error code {body['code']}")
        return body["data"]
    return body
