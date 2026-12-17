"""VI CPaaS Streaming API client for programmatic IBD streaming.

When an inbound call arrives, VI sends a Pingback event to our server.
This module calls the VI Streaming API to start bidirectional streaming
on that live call, which causes VI to open a WebSocket connection to our
endpoint so the Pipecat pipeline can process the caller's audio.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Optional

import httpx
from loguru import logger


class PrudentStreamingApiError(RuntimeError):
    """Raised when VI CPaaS Streaming API calls fail."""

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


class PrudentStreamingApiClient:
    """Server-side adapter for VI CPaaS Streaming API.

    Uses the documented ``/api/v1/streamingapi`` endpoints to:
    1. Authenticate and obtain a bearer token.
    2. Start bidirectional streaming on a live call.
    3. Stop streaming on a live call.

    The auth token is cached in memory until shortly before its documented
    24-hour expiry.
    """

    def __init__(
        self,
        *,
        base_url: str,
        username: str,
        password: str,
        token_path: str = "/api/v1/streamingapi/RequestToken",
        start_path: str = "/api/v1/streamingapi/Start_Streaming",
        stop_path: str = "/api/v1/streamingapi/Stop_Streaming",
        timeout_seconds: float = 30.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.token_path = token_path
        self.start_path = start_path
        self.stop_path = stop_path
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
        """Authenticate with VI Streaming API and cache the bearer token."""
        response = await client.post(
            self._url(self.token_path),
            json={"username": self.username, "password": self.password},
        )
        data = self._json_or_text(response)
        if response.status_code >= 400:
            raise PrudentStreamingApiError(
                f"VI Streaming API authentication failed with HTTP {response.status_code}",
                status_code=response.status_code,
                response=data,
            )

        token = data.get("idToken") if isinstance(data, dict) else None
        if not token:
            # Some VI endpoints return the token under different keys
            token = (
                data.get("token")
                or data.get("access_token")
                or data.get("authToken")
            ) if isinstance(data, dict) else None
        if not token:
            raise PrudentStreamingApiError(
                "VI Streaming API auth succeeded but token was missing from the response.",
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
        logger.info("VI Streaming API token obtained, expires_in={}s", expires_in)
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
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json=payload,
        )

        # VI documents 401/403/406 as token-expired/invalid-token cases
        if response.status_code in {401, 403, 406}:
            token = await self._get_token(client, force_refresh=True)
            response = await client.post(
                self._url(path),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )

        data = self._json_or_text(response)
        if response.status_code >= 400:
            raise PrudentStreamingApiError(
                f"VI Streaming API request to {path} failed with HTTP {response.status_code}",
                status_code=response.status_code,
                response=data,
            )
        return data if isinstance(data, dict) else {"raw": data}

    async def start_streaming(
        self,
        *,
        call_id: str,
        websocket_url: str,
        streaming_type: str = "Bidirectional",
        custom_parameters: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Start bidirectional streaming on a live VI call.

        Parameters
        ----------
        call_id:
            The VI call identifier (received in the Pingback event).
        websocket_url:
            The WebSocket URL VI should connect to (e.g. wss://host/prd/ws).
        streaming_type:
            "Bidirectional" or "Unidirectional". Default is Bidirectional.
        custom_parameters:
            Optional key-value pairs to pass through to the start event.
        """
        payload: dict[str, Any] = {
            "call_id": str(call_id),
            "websocket_url": websocket_url,
            "streaming_type": streaming_type,
        }
        if custom_parameters:
            payload["custom_parameters"] = custom_parameters

        logger.info(
            "VI Streaming API: Starting {} streaming for call_id={} ws_url={}",
            streaming_type,
            call_id,
            websocket_url,
        )

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            result = await self._post_json(client, self.start_path, payload)

        logger.info(
            "VI Streaming API: Start streaming response for call_id={}: {}",
            call_id,
            result,
        )
        return result

    async def stop_streaming(self, *, call_id: str) -> dict[str, Any]:
        """Stop streaming on a live VI call."""
        payload = {"call_id": str(call_id)}
        logger.info("VI Streaming API: Stopping streaming for call_id={}", call_id)

        async with httpx.AsyncClient(timeout=self.timeout) as client:
            result = await self._post_json(client, self.stop_path, payload)

        logger.info(
            "VI Streaming API: Stop streaming response for call_id={}: {}",
            call_id,
            result,
        )
        return result
