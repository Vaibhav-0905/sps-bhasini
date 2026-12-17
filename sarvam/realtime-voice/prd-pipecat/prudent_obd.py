from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import httpx


class PrudentObdError(RuntimeError):
    """Raised when VI CPaaS OBD-with-Flow API calls fail."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        response: Any = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class PrudentObdClient:
    """Server-side adapter for VI CPaaS OBD Campaign API with Flow.

    This is intentionally separate from Click-to-Call. The OBD-with-Flow API
    associates a campaign with an encrypted VI Flow ID and then loads one or
    more MSISDNs into that campaign. It is suitable for UAT/one-shot outbound
    tests, but it is not the same API contract as Click-to-Call.
    """

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        auth_path: str,
        create_campaign_path: str,
        static_data_path: str,
        timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.auth_path = auth_path
        self.create_campaign_path = create_campaign_path
        self.static_data_path = static_data_path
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
            raise PrudentObdError(
                f"VI OBD authentication failed with HTTP {response.status_code}",
                status_code=response.status_code,
                response=data,
            )

        token = data.get("idToken") if isinstance(data, dict) else None
        if not token:
            raise PrudentObdError(
                "VI OBD authentication succeeded but idToken was missing.",
                status_code=response.status_code,
                response=data,
            )

        expires_in = 86400
        if isinstance(data, dict):
            try:
                expires_in = int(data.get("expiresIn") or expires_in)
            except (TypeError, ValueError):
                pass

        self._token = str(token)
        self._token_expires_at = time.monotonic() + max(60, expires_in - 60)
        return self._token

    async def _get_token(
        self,
        client: httpx.AsyncClient,
        *,
        force_refresh: bool = False,
    ) -> str:
        async with self._token_lock:
            if (
                not force_refresh
                and self._token
                and time.monotonic() < self._token_expires_at
            ):
                return self._token
            return await self._request_token(client)

    async def _post_json(
        self,
        client: httpx.AsyncClient,
        path: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        token = await self._get_token(client)
        response = await client.post(
            self._url(path),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json=payload,
        )

        if response.status_code in {401, 403, 406}:
            token = await self._get_token(client, force_refresh=True)
            response = await client.post(
                self._url(path),
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json=payload,
            )

        data = self._json_or_text(response)
        if response.status_code >= 400:
            raise PrudentObdError(
                f"VI OBD request failed with HTTP {response.status_code}",
                status_code=response.status_code,
                response=data,
            )
        return data if isinstance(data, dict) else {"raw": data}

    async def create_campaign(self, payload: dict[str, Any]) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await self._post_json(client, self.create_campaign_path, payload)

    async def ingest_static_record(
        self,
        *,
        campaign_id: str,
        dni: str,
        msisdn: str,
        records: dict[str, Any],
    ) -> dict[str, Any]:
        payload = {
            "campaign_ID": str(campaign_id),
            "dni": str(dni),
            "msisdn": str(msisdn),
            "Records": [records],
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await self._post_json(client, self.static_data_path, payload)
