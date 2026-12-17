from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import httpx


class PrudentCpaasError(RuntimeError):
    """Raised when VI CPaaS authentication or Click-to-Call fails."""

    def __init__(self, message: str, *, status_code: int | None = None, response: Any = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class PrudentCpaasClient:
    """Small server-side adapter for VI CPaaS Click-to-Call.

    Credentials stay in the server environment. The VI AuthToken is cached
    in memory until shortly before its documented 24-hour expiry.
    """

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        auth_path: str,
        initiate_path: str,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.auth_path = auth_path
        self.initiate_path = initiate_path
        self.timeout = httpx.Timeout(timeout_seconds)
        self._token: Optional[str] = None
        self._token_expires_at = 0.0
        self._token_lock = asyncio.Lock()

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{path.lstrip('/')}"

    @staticmethod
    def _json_or_text(response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            return response.text

    async def _request_token(self, client: httpx.AsyncClient) -> str:
        response = await client.post(
            self._url(self.auth_path),
            json={"username": self.username, "password": self.password},
        )
        data = self._json_or_text(response)
        if response.status_code >= 400:
            raise PrudentCpaasError(
                f"VI CPaaS authentication failed with HTTP {response.status_code}",
                status_code=response.status_code,
                response=data,
            )

        token = data.get("idToken") if isinstance(data, dict) else None
        if not token:
            raise PrudentCpaasError(
                "VI CPaaS authentication succeeded but idToken was missing from the response.",
                status_code=response.status_code,
                response=data,
            )

        expires_in = 86400
        if isinstance(data, dict):
            try:
                expires_in = int(data.get("expiresIn") or expires_in)
            except (TypeError, ValueError):
                pass
        # Refresh one minute before expiry.
        self._token = str(token)
        self._token_expires_at = time.monotonic() + max(60, expires_in - 60)
        return self._token

    async def _get_token(self, client: httpx.AsyncClient, *, force_refresh: bool = False) -> str:
        async with self._token_lock:
            if not force_refresh and self._token and time.monotonic() < self._token_expires_at:
                return self._token
            return await self._request_token(client)

    async def initiate_call(
        self,
        *,
        cli: str,
        apartyno: str,
        bpartyno: str,
        reference_id: str,
        channelflag: int = 0,
        dtmfflag: int = 0,
        recordingflag: int = 0,
    ) -> dict[str, Any]:
        payload = {
            "cli": str(cli),
            "apartyno": str(apartyno),
            "bpartyno": str(bpartyno),
            "reference_id": str(reference_id),
            "channelflag": int(channelflag),
            "dtmfflag": int(dtmfflag),
            "recordingflag": int(recordingflag),
        }

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            token = await self._get_token(client)
            response = await client.post(
                self._url(self.initiate_path),
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )

            # VI documents 403/406 as token-expired/invalid-token cases.
            if response.status_code in {403, 406}:
                token = await self._get_token(client, force_refresh=True)
                response = await client.post(
                    self._url(self.initiate_path),
                    headers={"Authorization": f"Bearer {token}"},
                    json=payload,
                )

            data = self._json_or_text(response)
            if response.status_code >= 400:
                raise PrudentCpaasError(
                    f"VI CPaaS Click-to-Call failed with HTTP {response.status_code}",
                    status_code=response.status_code,
                    response=data,
                )

            return data if isinstance(data, dict) else {"raw": data}
