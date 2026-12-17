from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from dotenv import load_dotenv
from google import genai
from google.genai.types import GenerateContentConfig
from sarvamai import AsyncSarvamAI


def _require_env(*names: str) -> str:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    joined = ", ".join(names)
    raise RuntimeError(f"Missing required environment variable. Expected one of: {joined}")


def _result(name: str, ok: bool, started_at: float, detail: str) -> dict[str, object]:
    return {
        "name": name,
        "ok": ok,
        "elapsed_s": round(time.perf_counter() - started_at, 3),
        "detail": detail,
    }


async def _check_health(health_url: str, timeout_s: float) -> dict[str, object]:
    started_at = time.perf_counter()
    try:
        response = await asyncio.to_thread(urlopen, health_url, None, timeout_s)
        try:
            status = int(getattr(response, "status", 200))
            if status != 200:
                return _result("local_health", False, started_at, f"status={status}")
            return _result("local_health", True, started_at, "status=200")
        finally:
            response.close()
    except Exception as exc:
        return _result("local_health", False, started_at, repr(exc))


async def _check_sarvam_dns(api_key: str, timeout_s: float) -> dict[str, object]:
    started_at = time.perf_counter()
    try:
        client = AsyncSarvamAI(api_subscription_key=api_key)
        base_url = client._client_wrapper.get_environment().production  # type: ignore[attr-defined]
        hostname = urlparse(base_url).hostname
        if not hostname:
            return _result("sarvam_dns", False, started_at, f"missing hostname from {base_url}")
        await asyncio.wait_for(asyncio.to_thread(socket.getaddrinfo, hostname, 443), timeout=timeout_s)
        return _result("sarvam_dns", True, started_at, f"host={hostname}")
    except Exception as exc:
        return _result("sarvam_dns", False, started_at, repr(exc))


async def _check_sarvam_stt(api_key: str, model: str, mode: str, timeout_s: float) -> dict[str, object]:
    started_at = time.perf_counter()
    client = AsyncSarvamAI(api_subscription_key=api_key)
    try:
        async def _connect() -> None:
            async with client.speech_to_text_streaming.connect(
                language_code="unknown",
                model=model,
                mode=mode,
                sample_rate="8000",
                vad_signals="false",
                high_vad_sensitivity="false",
                flush_signal="true",
            ):
                return

        await asyncio.wait_for(_connect(), timeout=timeout_s)
        return _result("sarvam_stt", True, started_at, f"model={model} mode={mode}")
    except Exception as exc:
        return _result("sarvam_stt", False, started_at, repr(exc))


async def _check_sarvam_tts(api_key: str, model: str, timeout_s: float) -> dict[str, object]:
    started_at = time.perf_counter()
    client = AsyncSarvamAI(api_subscription_key=api_key)
    try:
        async def _connect() -> None:
            async with client.text_to_speech_streaming.connect(model=model):
                return

        await asyncio.wait_for(_connect(), timeout=timeout_s)
        return _result("sarvam_tts", True, started_at, f"model={model}")
    except Exception as exc:
        return _result("sarvam_tts", False, started_at, repr(exc))


async def _check_google(api_key: str, model: str, timeout_s: float) -> dict[str, object]:
    started_at = time.perf_counter()
    try:
        client = genai.Client(api_key=api_key)

        async def _generate() -> None:
            await client.aio.models.generate_content(
                model=model,
                contents="Reply with only READY.",
                config=GenerateContentConfig(
                    temperature=0,
                    max_output_tokens=8,
                ),
            )

        await asyncio.wait_for(_generate(), timeout=timeout_s)
        return _result("google_llm", True, started_at, f"model={model}")
    except Exception as exc:
        return _result("google_llm", False, started_at, repr(exc))


async def _run_checks(args: argparse.Namespace) -> dict[str, object]:
    health = await _check_health(args.health_url, args.health_timeout)
    if not bool(health["ok"]):
        return {
            "ok": False,
            "elapsed_s": round(time.perf_counter() - args.started_at, 3),
            "checks": [health],
            "failed_checks": ["local_health"],
        }

    sarvam_api_key = _require_env("SARVAM_API_KEY")
    google_api_key = _require_env("GOOGLE_API_KEY", "GEMINI_API_KEY")
    stt_model = os.getenv("PRD_STT_MODEL", "saaras:v3")
    stt_mode = os.getenv("PRD_STT_MODE", "codemix")
    tts_model = os.getenv("PRD_TTS_MODEL", "bulbul:v3")
    llm_model = os.getenv("PRD_LLM_MODEL", "gemini-2.5-flash")

    checks = await asyncio.gather(
        _check_sarvam_dns(sarvam_api_key, args.external_timeout),
        _check_sarvam_stt(sarvam_api_key, stt_model, stt_mode, args.external_timeout),
        _check_sarvam_tts(sarvam_api_key, tts_model, args.external_timeout),
        _check_google(google_api_key, llm_model, args.google_timeout),
    )

    all_checks = [health, *checks]
    failed = [str(check["name"]) for check in all_checks if not bool(check["ok"])]
    return {
        "ok": not failed,
        "elapsed_s": round(time.perf_counter() - args.started_at, 3),
        "checks": all_checks,
        "failed_checks": failed,
    }


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run PRD voice-service watchdog health probes.")
    parser.add_argument("--service-root", required=True)
    parser.add_argument("--health-url", required=True)
    parser.add_argument("--health-timeout", type=float, default=5.0)
    parser.add_argument("--external-timeout", type=float, default=12.0)
    parser.add_argument("--google-timeout", type=float, default=15.0)
    args = parser.parse_args()
    args.started_at = time.perf_counter()
    return args


async def _main_async() -> int:
    args = _parse_args()
    service_root = Path(args.service_root).resolve()
    load_dotenv(service_root / ".env", override=True)
    result = await _run_checks(args)
    print(json.dumps(result, ensure_ascii=True, separators=(",", ":")))
    return 0 if bool(result["ok"]) else 1


def main() -> int:
    return asyncio.run(_main_async())


if __name__ == "__main__":
    raise SystemExit(main())
