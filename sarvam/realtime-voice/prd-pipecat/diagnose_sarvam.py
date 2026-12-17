from __future__ import annotations

import asyncio
import json
import os
import socket
import ssl
import sys
from typing import Any
from urllib.parse import urlparse

import aiohttp
from dotenv import load_dotenv
from sarvamai import AsyncSarvamAI


def _print_result(name: str, ok: bool, detail: str, extra: dict[str, Any] | None = None) -> None:
    payload = {
        "check": name,
        "ok": ok,
        "detail": detail,
    }
    if extra:
        payload["extra"] = extra
    print(json.dumps(payload, ensure_ascii=False))


def _get_env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    if value is None:
        return default
    trimmed = value.strip()
    return trimmed if trimmed else default


def _sarvam_base_url(client: AsyncSarvamAI) -> str:
    return client._client_wrapper.get_environment().production  # type: ignore[attr-defined]


async def _check_dns_and_tls(hostname: str) -> None:
    try:
        ip = socket.gethostbyname(hostname)
        _print_result("dns_lookup", True, f"{hostname} resolved", {"ip": ip})
    except Exception as exc:
        _print_result("dns_lookup", False, f"{hostname} failed to resolve", {"error": repr(exc)})
        return

    context = ssl.create_default_context()
    try:
        with socket.create_connection((hostname, 443), timeout=10) as sock:
            with context.wrap_socket(sock, server_hostname=hostname) as tls_sock:
                cipher = tls_sock.cipher()
                _print_result(
                    "tls_handshake",
                    True,
                    f"TLS handshake with {hostname} succeeded",
                    {"cipher": cipher[0] if cipher else None},
                )
    except Exception as exc:
        _print_result("tls_handshake", False, f"TLS handshake with {hostname} failed", {"error": repr(exc)})


async def _check_https(base_url: str, api_key: str) -> None:
    parsed = urlparse(base_url)
    if parsed.scheme in {"wss", "ws"}:
        scheme = "https" if parsed.scheme == "wss" else "http"
        http_base_url = parsed._replace(scheme=scheme).geturl()
    else:
        http_base_url = base_url

    url = f"{http_base_url.rstrip('/')}/models"
    headers = {"api-subscription-key": api_key}
    timeout = aiohttp.ClientTimeout(total=15)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, headers=headers) as response:
                body = await response.text()
                _print_result(
                    "https_models",
                    response.status < 500,
                    f"GET {url} -> {response.status}",
                    {"status": response.status, "bodyPreview": body[:200]},
                )
    except Exception as exc:
        _print_result("https_models", False, f"GET {url} failed", {"error": repr(exc)})


async def _check_stt_stream(client: AsyncSarvamAI) -> None:
    timeout_seconds = 15
    try:
        connect_cm = client.speech_to_text_streaming.connect(
            language_code="hi-IN",
            model="saaras:v3",
            mode="codemix",
            sample_rate="8000",
            vad_signals="false",
            high_vad_sensitivity="false",
            flush_signal="true",
        )
        async with asyncio.timeout(timeout_seconds):
            async with connect_cm as socket_client:
                _print_result(
                    "stt_stream_connect",
                    True,
                    "Sarvam STT websocket connected",
                    {"socketClientType": type(socket_client).__name__},
                )
    except Exception as exc:
        _print_result(
            "stt_stream_connect",
            False,
            "Sarvam STT websocket failed",
            {"error": repr(exc), "errorType": type(exc).__name__},
        )


async def _check_tts_stream(client: AsyncSarvamAI) -> None:
    timeout_seconds = 15
    try:
        connect_cm = client.text_to_speech_streaming.connect(
            model=os.getenv("PRD_TTS_MODEL", "bulbul:v4-flash"),
        )
        async with asyncio.timeout(timeout_seconds):
            async with connect_cm as socket_client:
                _print_result(
                    "tts_stream_connect",
                    True,
                    "Sarvam TTS websocket connected",
                    {"socketClientType": type(socket_client).__name__},
                )
    except Exception as exc:
        _print_result(
            "tts_stream_connect",
            False,
            "Sarvam TTS websocket failed",
            {"error": repr(exc), "errorType": type(exc).__name__},
        )


async def main() -> int:
    load_dotenv(override=True)
    api_key = _get_env("SARVAM_API_KEY")
    if not api_key:
        _print_result("env", False, "Missing SARVAM_API_KEY in .env")
        return 2

    client = AsyncSarvamAI(api_subscription_key=api_key)
    base_url = _sarvam_base_url(client)
    parsed = urlparse(base_url)
    hostname = parsed.hostname or ""

    _print_result("env", True, "Loaded SARVAM_API_KEY and initialized client", {"baseUrl": base_url})

    if hostname:
        await _check_dns_and_tls(hostname)
    else:
        _print_result("dns_lookup", False, "Could not determine Sarvam hostname from client environment")

    await _check_https(base_url, api_key)
    await _check_stt_stream(client)
    await _check_tts_stream(client)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
