import asyncio
import ast
import base64
import binascii
import html
import inspect
import json
import numpy as np
import os
import re
import secrets
import socket
import time
import traceback
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from functools import lru_cache
from json import JSONDecodeError
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional
from urllib.parse import parse_qs
from urllib.parse import urlencode
from urllib.parse import urlparse

from dotenv import load_dotenv
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, WebSocket
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field
from twilio.rest import Client
from twilio.twiml.voice_response import Connect, Stream, VoiceResponse

from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADAnalyzer, VADParams
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    ErrorFrame,
    InterimTranscriptionFrame,
    LLMRunFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregatorParams,
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.serializers.twilio import TwilioFrameSerializer

from prudent_streaming import PrudentStreamingFrameSerializer, wait_for_prudent_start
from prudent_ibd import PrudentStreamingApiClient, PrudentStreamingApiError
from prudent_ctc import PrudentCpaasClient, PrudentCpaasError
from prudent_obd import PrudentObdClient, PrudentObdError
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.google.utils import update_google_client_http_options
from pipecat.services.sarvam._sdk import sdk_headers
from pipecat.services.sarvam.stt import MODEL_CONFIGS, SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService, State, websocket_connect
from pipecat.services.stt_latency import SARVAM_TTFS_P99
from pipecat.services.stt_service import STTService
from pipecat.services.tts_service import TTSService, TextAggregationMode
from pipecat.turns.user_mute import MuteUntilFirstBotCompleteUserMuteStrategy
from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies
from pipecat.transports.websocket.fastapi import (
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.utils.context.llm_context_summarization import (
    LLMAutoContextSummarizationConfig,
    LLMContextSummaryConfig,
)

from agent_catalog import (
    agent_waits_for_caller,
    build_agent_system_prompt,
    get_agent as get_prd_agent,
    has_real_debt_context,
    load_prd_agents,
    render_opening_line,
    resolve_caller_speech_warmup_line,
    resolve_preferred_language,
    resolve_speaker,
    strip_agent_for_detail,
    strip_agent_for_summary,
)
from analysis_compat import (
    build_overview,
    get_classification_type,
    list_call_summaries,
    load_or_generate_analysis,
)
from call_control import (
    AssistantEndCallTagProcessor,
    CallEndAfterSpeechProcessor,
    PendingCallEndState,
    PrudentCallControlAfterSpeechProcessor,
)
from call_capture import (
    AssistantTranscriptTapProcessor,
    AudioTapProcessor,
    CallRecorder,
    FrameDebugTraceProcessor,
    UserTranscriptTapProcessor,
)
from compat_store import (
    ACCEPTED_LANGUAGE_CODES,
    CALL_STATUS_MAP,
    TERMINAL_STATUSES,
    build_call_customer_context,
    call_log_path,
    canonicalize_language_code,
    create_user_from_payload,
    delete_user,
    ensure_runtime_dirs,
    fire_callback,
    get_api_agent,
    get_classification_id,
    get_user,
    is_supported_language,
    load_persisted_call_statuses,
    load_analysis_types,
    load_api_agents,
    now_iso,
    persist_call_statuses,
    read_users_data,
    read_call_log,
    recording_path,
    resolve_call_log_path,
    resolve_recording_path,
    strip_api_agent_detail,
    strip_api_agent_summary,
    update_api_agent,
    update_user,
    write_call_log,
)
from conversation_controls import (
    BackchannelAwareMinWordsUserTurnStartStrategy,
    DynamicSarvamReplyLanguageProcessor,
    LanguageLockDetectorProcessor,
    LanguageLockState,
    ReplyLanguageInstructionProcessor,
    build_audio_in_filter,
)
from disaster_dispatch import (
    DEFAULT_INBOUND_AGENT_ID,
    ALLOWED_DISASTER_INCIDENT_TYPES,
    ALLOWED_DISASTER_SEVERITIES,
    SERVICE_LABELS,
    build_disaster_dispatch_payload,
    build_disaster_sms_body,
    build_reference_id,
    finalize_disaster_dispatch_payload,
    is_disaster_helpline_agent,
)
from disaster_schema import (
    DISASTER_CALLBACK_SCHEMA_VERSION,
    build_disaster_dispatch_payload_schema,
    build_disaster_terminal_callback_schema,
)
from livekit_outbound import LiveKitOutboundStepError, place_livekit_outbound_call
from livekit_worker_manager import LiveKitWorkerManager
from agent_profiles import (
    TELEPHONY_TTS_PACE,
    is_bulbul_v4,
    map_speaker_to_v4,
    is_supported_telephony_speaker,
    normalize_speaker_name,
)
from sarvamai.core.api_error import ApiError
from sarvamai.core.events import EventType
from sarvamai import AsyncSarvamAI
from google import genai
from google.genai.types import GenerateContentConfig

load_dotenv(override=os.getenv("PRD_DOTENV_OVERRIDE", "true").strip().lower() not in {"0", "false", "no", "off"})

DEFAULT_SYSTEM_PROMPT = """
You are a helpful voice assistant for Feat Systems.
Use the current system-selected reply language as a sticky default.
Do not change reply language just because ASR detects another language or the caller code-mixes.
Switch only when the system provides a new reply-language instruction or the caller explicitly asks for a supported language.
In every language, use simple everyday spoken wording, not formal, bookish, or textbook phrasing.
Keep responses short and conversational because this is a live phone call.
Use one or two sentences per turn.
Ask only one question at a time.
Do not use bullet points or long explanations.
If the caller interrupts, respond to the newest thing they said.
""".strip()

STREAM_CALL_CONFIG_PARAM = "callConfigId"
CALL_CONFIGS: dict[str, dict[str, Any]] = {}
APP_STARTED_AT = time.monotonic()
RUNTIME_AGENT_ALIASES = {}
CALL_CONFIG_TTL_SECONDS = 60 * 60 * 6
SARVAM_TTS_OPEN_TIMEOUT_SECONDS = 4.0
SARVAM_TTS_CONNECT_RETRY_COUNT = 2
SARVAM_TTS_CONNECT_RETRY_DELAY_SECONDS = 0.25
_SHARED_GOOGLE_CLIENT = None
_WARM_SILERO_SESSION = None
DISASTER_DEBUG_CALLBACK_PATH = "/prd/debug/disaster-dispatch"
DISASTER_DEBUG_STORE_PATH = Path(__file__).resolve().parent / "data" / "disaster_dispatch_debug.json"


@dataclass(frozen=True)
class AppSettings:
    sarvam_api_key: str
    google_api_key: str
    twilio_account_sid: Optional[str]
    twilio_auth_token: Optional[str]
    public_base_url: Optional[str]
    twilio_from_number: Optional[str]
    disaster_dispatch_callback_url: Optional[str]
    actionabl_callback_url: Optional[str]
    actionabl_auth_id: Optional[str]
    actionabl_auth_token: Optional[str]
    system_prompt: str
    llm_model: str
    llm_temperature: float
    llm_max_output_tokens: int
    stt_model: str
    stt_mode: str
    tts_model: str
    tts_speaker: str
    tts_pace: float
    target_language_code: str
    stt_vad_signals: bool
    stt_high_vad_sensitivity: bool
    vad_start_secs: float
    vad_stop_secs: float
    interruption_min_words: int
    user_speech_timeout: float
    user_turn_stop_timeout: float
    ignore_backchannels: bool
    mute_until_first_bot_complete: bool
    audio_in_filter: Optional[str]
    enable_live_summarization: bool
    summary_llm_model: Optional[str]
    summary_max_context_tokens: int
    summary_max_unsummarized_messages: int
    summary_target_context_tokens: int
    summary_min_messages_after: int
    summary_timeout: float
    dialer_provider: str = "twilio"
    livekit_url: Optional[str] = None
    livekit_api_key: Optional[str] = None
    livekit_api_secret: Optional[str] = None
    livekit_outbound_trunk_id: Optional[str] = None
    livekit_from_number: Optional[str] = None
    livekit_ringing_timeout_seconds: int = 45
    livekit_agent_name: str = "inbound-agent"
    prudent_base_url: Optional[str] = None
    prudent_username: Optional[str] = None
    prudent_password: Optional[str] = None
    prudent_cli: Optional[str] = None
    prudent_dni: Optional[str] = None
    prudent_ctc_auth_path: str = "/api/v1/clicktocall/AuthToken"
    prudent_ctc_initiate_path: str = "/api/v1/clicktocall/initiate-call"
    prudent_call_mode: str = "ctc"
    prudent_obd_flow_id: Optional[str] = None
    prudent_obd_auth_path: str = "/api/v1/obdcampaignapi/AuthToken"
    prudent_obd_create_campaign_path: str = "/api/v1/obdcampaignapi/createCampaign"
    prudent_obd_static_data_path: str = "/api/v1/obdcampaignapi/staticCampaignDataIngestion"
    prudent_obd_window_minutes: int = 10
    prudent_obd_dial_timeout: int = 30
    prudent_obd_retry_interval_type: str = "0"
    prudent_obd_retry_interval_value: str = "1"
    prudent_obd_retry_count: int = 1
    prudent_ibd_flow_id: Optional[str] = None
    prudent_ibd_dni: Optional[str] = None
    prudent_ibd_agent_id: Optional[str] = None
    prudent_ibd_language: Optional[str] = None
    prudent_ibd_opening_line: Optional[str] = None
    prudent_ibd_company: Optional[str] = "BMC"
    prudent_streaming_token_path: str = "/api/v1/streamingapi/RequestToken"
    prudent_streaming_start_path: str = "/api/v1/streamingapi/Start_Streaming"
    prudent_streaming_stop_path: str = "/api/v1/streamingapi/Stop_Streaming"
    prudent_forwarding_agent_number: str = "7977937805"


class OutboundCallRequest(BaseModel):
    name: str = Field(..., description="Customer name.")
    phone_number: Optional[str] = Field(default=None, description="Destination number in E.164 format.")
    to: Optional[str] = Field(default=None, description="Legacy alias for phone_number.")
    agent_name: Optional[str] = Field(default=None, description="Agent id, display name, or persona name.")
    agent_id: Optional[str] = Field(default=None, description="Legacy alias for agent_name.")
    company: Optional[str] = Field(default=None, description="Optional company for the introduction.")
    language: str = Field(default="dynamic", description="Language preference. Use dynamic by default.")
    from_number: Optional[str] = Field(
        default=None,
        description="Optional caller ID. Falls back to the active provider's configured from number.",
    )

    def resolved_phone_number(self) -> Optional[str]:
        return self.phone_number or self.to

    def resolved_agent_reference(self) -> Optional[str]:
        return self.agent_name or self.agent_id


class TwilioInitiateRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    agentId: Optional[str] = None
    name: Optional[str] = None
    phone: Optional[str] = None
    company: Optional[str] = None
    language: Optional[str] = None
    callbackUrl: Optional[str] = None

    def user_payload(self) -> dict[str, Any]:
        payload = self.model_dump(
            exclude_none=True,
            exclude={"agentId", "language", "callbackUrl"},
        )
        payload.update(self.model_extra or {})
        return payload


class A1RoutesInitiateRequest(TwilioInitiateRequest):
    pass


class PrudentInitiateRequest(BaseModel):
    name: str = Field(..., description="Customer name.")
    phone: str = Field(..., description="Customer/B-party phone number.")
    agentId: Optional[str] = None
    company: Optional[str] = None
    language: Optional[str] = None
    openingLine: Optional[str] = None
    opening_line: Optional[str] = None


class EndCallRequest(BaseModel):
    callSid: Optional[str] = None


class AnalyzeCallRequest(BaseModel):
    callSid: Optional[str] = None
    classificationId: Optional[str] = None


class VoiceLabSessionRequest(BaseModel):
    agentId: str
    name: str = "Local Tester"
    phone: str = "+910000000000"
    company: Optional[str] = None
    language: str = "dynamic"


@dataclass(frozen=True)
class CallOptions:
    agent_id: Optional[str]
    speaker: str
    target_language_code: str
    opening_line: Optional[str]
    customer_context: dict[str, Any]
    wait_for_user_first_turn: bool
    caller_speech_warmup_line: Optional[str]


@dataclass(frozen=True)
class InitialBotAction:
    mode: str
    payload: Optional[str] = None


def _require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _first_env(*names: str) -> Optional[str]:
    for name in names:
        value = os.getenv(name)
        if value:
            return value
    return None


def _require_any_env(*names: str) -> str:
    value = _first_env(*names)
    if not value:
        joined = ", ".join(names)
        raise RuntimeError(f"Missing required environment variable. Expected one of: {joined}")
    return value


def _default_speaker() -> str:
    explicit = normalize_speaker_name(os.getenv("PRD_TTS_SPEAKER"))
    if explicit and is_supported_telephony_speaker(explicit):
        return explicit

    profile = (os.getenv("VOICE_TTS_PROFILE") or "").strip().lower()
    if profile == "male":
        return "shubh"

    return "simran"


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _cors_allowed_origins() -> list[str]:
    raw_value = _first_env("PRD_CORS_ALLOWED_ORIGINS", "CORS_ALLOWED_ORIGINS")
    if not raw_value:
        return ["*"]

    origins = [item.strip() for item in raw_value.split(",") if item.strip()]
    return origins or ["*"]


async def read_json_object(request: Request) -> tuple[Optional[dict[str, Any]], Optional[JSONResponse]]:
    try:
        payload = await request.json()
    except JSONDecodeError:
        return None, JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    except Exception:
        return None, JSONResponse({"error": "Invalid JSON body"}, status_code=400)

    if payload is None:
        return {}, None
    if not isinstance(payload, dict):
        return None, JSONResponse({"error": "JSON body must be an object"}, status_code=400)
    return payload, None


def register_call_config(config: dict[str, Any]) -> str:
    now_ts = time.time()
    expired = [
        key
        for key, value in CALL_CONFIGS.items()
        if now_ts - float(value.get("_createdAt", now_ts)) > CALL_CONFIG_TTL_SECONDS
    ]
    for key in expired:
        CALL_CONFIGS.pop(key, None)

    config_id = secrets.token_urlsafe(12)
    CALL_CONFIGS[config_id] = {**config, "_createdAt": now_ts}
    return config_id


def get_call_config(config_id: Optional[str]) -> Optional[dict[str, Any]]:
    if not config_id:
        return None
    config = CALL_CONFIGS.get(config_id)
    if not config:
        return None
    if time.time() - float(config.get("_createdAt", time.time())) > CALL_CONFIG_TTL_SECONDS:
        CALL_CONFIGS.pop(config_id, None)
        return None
    return config


def resolve_runtime_agent(agent_reference: Optional[str]) -> Optional[dict[str, Any]]:
    if not agent_reference:
        return None
    resolved_reference = str(agent_reference).strip()
    resolved_reference = RUNTIME_AGENT_ALIASES.get(resolved_reference, resolved_reference)
    return get_api_agent(resolved_reference) or get_prd_agent(resolved_reference)


def runtime_agents() -> list[dict[str, Any]]:
    agents = load_api_agents()
    return agents if agents else load_prd_agents()


def server_base_url(settings: AppSettings) -> str:
    if not settings.public_base_url:
        raise RuntimeError("SERVER_URL is not configured.")
    return settings.public_base_url


def active_dialer_name() -> str:
    raw = os.getenv("DIALER_PROVIDER", "twilio").strip().lower()
    if raw in {"livekit", "a1routes", "a1routes-livekit"}:
        return "livekit"
    if raw in {"prudent", "vi", "vicpaas", "vi-cpaas"}:
        return "prudent"
    return "twilio"


def livekit_sip_error_details(exc: Exception) -> dict[str, Any]:
    metadata = getattr(exc, "metadata", None) or {}
    if callable(metadata):
        try:
            metadata = metadata() or {}
        except Exception:
            metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    return {
        "message": str(exc),
        "sipStatus": metadata.get("sip_status") or metadata.get("sipStatus"),
        "sipStatusText": metadata.get("sip_status_text") or metadata.get("sipStatusText"),
        "metadata": metadata,
    }


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    dialer = active_dialer_name()
    return AppSettings(
        sarvam_api_key=_require_any_env("SARVAM_API_KEY"),
        google_api_key=_require_any_env("GOOGLE_API_KEY", "GEMINI_API_KEY"),
        dialer_provider=dialer,
        twilio_account_sid=_require_env("TWILIO_ACCOUNT_SID") if dialer == "twilio" else os.getenv("TWILIO_ACCOUNT_SID"),
        twilio_auth_token=_require_env("TWILIO_AUTH_TOKEN") if dialer == "twilio" else os.getenv("TWILIO_AUTH_TOKEN"),
        public_base_url=_first_env("PRD_PUBLIC_BASE_URL", "SERVER_URL"),
        twilio_from_number=_first_env("PRD_TWILIO_FROM_NUMBER", "TWILIO_FROM_NUMBER"),
        livekit_url=os.getenv("LIVEKIT_URL"),
        livekit_api_key=os.getenv("LIVEKIT_API_KEY"),
        livekit_api_secret=os.getenv("LIVEKIT_API_SECRET"),
        livekit_outbound_trunk_id=os.getenv("LIVEKIT_OUTBOUND_TRUNK_ID"),
        livekit_from_number=_first_env("LIVEKIT_FROM_NUMBER"),
        livekit_ringing_timeout_seconds=int(os.getenv("LIVEKIT_RINGING_TIMEOUT_SECONDS", "45")),
        livekit_agent_name=(os.getenv("LIVEKIT_AGENT_NAME") or "inbound-agent").strip() or "inbound-agent",
        prudent_base_url=_first_env("PRUDENT_BASE_URL"),
        prudent_username=_first_env("PRUDENT_USERNAME"),
        prudent_password=os.getenv("PRUDENT_PASSWORD"),
        prudent_cli=_first_env("PRUDENT_CLI"),
        prudent_dni=_first_env("PRUDENT_DNI"),
        prudent_ctc_auth_path=(os.getenv("PRUDENT_CTC_AUTH_PATH") or "/api/v1/clicktocall/AuthToken").strip(),
        prudent_ctc_initiate_path=(os.getenv("PRUDENT_CTC_INITIATE_PATH") or "/api/v1/clicktocall/initiate-call").strip(),
        prudent_call_mode=(os.getenv("PRUDENT_CALL_MODE") or "ctc").strip().lower(),
        prudent_obd_flow_id=(os.getenv("PRUDENT_OBD_FLOW_ID") or "").strip() or None,
        prudent_obd_auth_path=(os.getenv("PRUDENT_OBD_AUTH_PATH") or "/api/v1/obdcampaignapi/AuthToken").strip(),
        prudent_obd_create_campaign_path=(os.getenv("PRUDENT_OBD_CREATE_CAMPAIGN_PATH") or "/api/v1/obdcampaignapi/createCampaign").strip(),
        prudent_obd_static_data_path=(os.getenv("PRUDENT_OBD_STATIC_DATA_PATH") or "/api/v1/obdcampaignapi/staticCampaignDataIngestion").strip(),
        prudent_obd_window_minutes=int(os.getenv("PRUDENT_OBD_WINDOW_MINUTES", "10")),
        prudent_obd_dial_timeout=int(os.getenv("PRUDENT_OBD_DIAL_TIMEOUT", "30")),
        prudent_obd_retry_interval_type=(os.getenv("PRUDENT_OBD_RETRY_INTERVAL_TYPE") or "0").strip(),
        prudent_obd_retry_interval_value=(os.getenv("PRUDENT_OBD_RETRY_INTERVAL_VALUE") or "1").strip(),
        prudent_obd_retry_count=int(os.getenv("PRUDENT_OBD_RETRY_COUNT", "1")),
        prudent_ibd_flow_id=(os.getenv("PRUDENT_IBD_FLOW_ID") or os.getenv("IBD_FLOW_ID") or "").strip() or None,
        prudent_ibd_dni=_first_env("PRUDENT_IBD_DNI", "IBD_DNI") or _first_env("PRUDENT_DNI"),
        prudent_ibd_agent_id=_first_env("PRUDENT_IBD_AGENT_ID", "IBD_AGENT_ID") or DEFAULT_INBOUND_AGENT_ID,
        prudent_ibd_language=((_first_env("PRUDENT_IBD_LANGUAGE", "IBD_LANGUAGE") or "").strip() or None),
        prudent_ibd_opening_line=((_first_env("PRUDENT_IBD_OPENING_LINE", "IBD_OPENING_LINE") or "").strip() or None),
        prudent_ibd_company=((_first_env("PRUDENT_IBD_COMPANY", "IBD_COMPANY") or "").strip() or None),
        prudent_streaming_token_path=(os.getenv("PRUDENT_STREAMING_TOKEN_PATH") or "/api/v1/streamingapi/RequestToken").strip(),
        prudent_streaming_start_path=(os.getenv("PRUDENT_STREAMING_START_PATH") or "/api/v1/streamingapi/Start_Streaming").strip(),
        prudent_forwarding_agent_number=(
            re.sub(r"\D", "", _first_env("PRUDENT_FORWARDING_AGENT_NUMBER", "FORWARDING_AGENT_NUMBER") or "")[-10:]
            or "7977937805"
        ),
        disaster_dispatch_callback_url=_first_env("PRD_DISASTER_DISPATCH_CALLBACK_URL"),
        actionabl_callback_url=_first_env("PRD_ACTIONABL_CALLBACK_URL"),
        actionabl_auth_id=_first_env("PRD_ACTIONABL_AUTH_ID"),
        actionabl_auth_token=_first_env("PRD_ACTIONABL_AUTH_TOKEN"),
        system_prompt=os.getenv("PRD_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
        llm_model=os.getenv("PRD_LLM_MODEL", "gemini-2.5-flash"),
        llm_temperature=float(os.getenv("PRD_LLM_TEMPERATURE", os.getenv("VOICE_LLM_TEMPERATURE", "0.3"))),
        llm_max_output_tokens=int(
            os.getenv("PRD_LLM_MAX_OUTPUT_TOKENS", os.getenv("VOICE_LLM_MAX_OUTPUT_TOKENS", "256"))
        ),
        stt_model=os.getenv("PRD_STT_MODEL", "saaras:v3"),
        stt_mode=os.getenv("PRD_STT_MODE", "codemix"),
        tts_model=os.getenv("PRD_TTS_MODEL", "bulbul:v3"),
        tts_speaker=_default_speaker(),
        tts_pace=TELEPHONY_TTS_PACE,
        target_language_code=os.getenv("PRD_TARGET_LANGUAGE_CODE", "hi-IN"),
        stt_vad_signals=_env_bool("PRD_STT_VAD_SIGNALS", False),
        stt_high_vad_sensitivity=_env_bool("PRD_STT_HIGH_VAD_SENSITIVITY", False),
        vad_start_secs=float(os.getenv("PRD_VAD_START_SECS", "0.35")),
        vad_stop_secs=float(os.getenv("PRD_VAD_STOP_SECS", "0.8")),
        interruption_min_words=int(os.getenv("PRD_INTERRUPT_MIN_WORDS", "4")),
        user_speech_timeout=float(os.getenv("PRD_USER_SPEECH_TIMEOUT", "0.8")),
        user_turn_stop_timeout=float(os.getenv("PRD_USER_TURN_STOP_TIMEOUT", "2.4")),
        ignore_backchannels=_env_bool("PRD_IGNORE_BACKCHANNELS", True),
        mute_until_first_bot_complete=_env_bool("PRD_MUTE_UNTIL_FIRST_BOT_COMPLETE", True),
        audio_in_filter=(
            None
            if (os.getenv("PRD_AUDIO_IN_FILTER", "none").strip().lower() in {"none", "off", "disabled", ""})
            else os.getenv("PRD_AUDIO_IN_FILTER", "none").strip()
        ),
        enable_live_summarization=_env_bool("PRD_ENABLE_LIVE_SUMMARIZATION", False),
        summary_llm_model=(os.getenv("PRD_SUMMARY_LLM_MODEL", "gemini-2.0-flash").strip() or None),
        summary_max_context_tokens=int(os.getenv("PRD_SUMMARY_MAX_CONTEXT_TOKENS", "1200")),
        summary_max_unsummarized_messages=int(os.getenv("PRD_SUMMARY_MAX_UNSUMMARIZED_MESSAGES", "6")),
        summary_target_context_tokens=int(os.getenv("PRD_SUMMARY_TARGET_CONTEXT_TOKENS", "260")),
        summary_min_messages_after=int(os.getenv("PRD_SUMMARY_MIN_MESSAGES_AFTER", "2")),
        summary_timeout=float(os.getenv("PRD_SUMMARY_TIMEOUT", "10")),
    )


def build_http_url(base_url: str, path: str) -> str:
    return f"{base_url.rstrip('/')}{path}"


def _first_header_value(value: Optional[str]) -> str:
    return str(value or "").split(",", 1)[0].strip()


def _request_base_url(request: Optional[Request]) -> Optional[str]:
    if request is None:
        return None

    headers = getattr(request, "headers", {}) or {}
    host = _first_header_value(headers.get("x-forwarded-host") or headers.get("host"))
    if not host:
        host = str(getattr(getattr(request, "url", None), "netloc", "") or "").strip()
    if not host:
        return None

    parsed_host = urlparse(host)
    host = parsed_host.netloc or parsed_host.path
    if not host:
        return None

    proto = _first_header_value(headers.get("x-forwarded-proto"))
    if not proto:
        proto = str(getattr(getattr(request, "url", None), "scheme", "") or "").strip()
    if proto not in {"http", "https"}:
        proto = "http"

    return f"{proto}://{host}".rstrip("/")


def public_base_url_for_request(settings: AppSettings, request: Optional[Request] = None) -> str:
    return _request_base_url(request) or str(settings.public_base_url or "").rstrip("/")


def _call_recording_path(call_sid: str, tracked: Optional[dict[str, Any]] = None) -> str:
    tracked = tracked or {}
    provider = str(tracked.get("provider") or tracked.get("dialer") or "").strip().lower()
    transport_provider = str(tracked.get("transportProvider") or "").strip().lower()
    is_livekit_call = provider in {"a1routes", "livekit"} or transport_provider == "livekit"
    if is_livekit_call or (call_sid and not call_sid.upper().startswith("CA")):
        return f"/api/a1routes/recording/{call_sid}"
    return f"/api/twilio/recording/{call_sid}"


def build_recording_url(base_url: str, call_sid: str, tracked: Optional[dict[str, Any]] = None) -> str:
    path = _call_recording_path(call_sid, tracked=tracked)
    return build_http_url(base_url, path) if base_url else path


def build_websocket_url(base_url: str, path: str) -> str:
    return build_http_url(base_url, path).replace("https://", "wss://", 1).replace(
        "http://", "ws://", 1
    )


def disaster_debug_callback_url(settings: AppSettings) -> Optional[str]:
    if not settings.public_base_url:
        return None
    return build_http_url(server_base_url(settings), DISASTER_DEBUG_CALLBACK_PATH)


def resolve_disaster_dispatch_callback_url(settings: AppSettings) -> Optional[str]:
    return settings.disaster_dispatch_callback_url or disaster_debug_callback_url(settings)


def resolve_actionabl_callback_delivery(settings: AppSettings) -> Optional[dict[str, Any]]:
    callback_url = str(settings.actionabl_callback_url or "").strip()
    if not callback_url:
        return None

    headers: dict[str, str] = {}
    auth_token = str(settings.actionabl_auth_token or "").strip()
    if auth_token:
        headers["Authorization"] = (
            auth_token if auth_token.lower().startswith("bearer ") else f"Bearer {auth_token}"
        )

    auth_id = str(settings.actionabl_auth_id or "").strip()
    if auth_id:
        headers["auth-id"] = auth_id

    return {"url": callback_url, "headers": headers}


def build_actionabl_callback_payload(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "method": "server.createInstance",
        "data": payload,
    }


def _load_disaster_debug_store() -> dict[str, Any]:
    if not DISASTER_DEBUG_STORE_PATH.exists():
        return {"updatedAt": None, "totalReceived": 0, "history": []}
    try:
        return json.loads(DISASTER_DEBUG_STORE_PATH.read_text(encoding="utf-8"))
    except Exception:
        logger.warning("Failed to read disaster debug store from {}", DISASTER_DEBUG_STORE_PATH)
        return {"updatedAt": None, "totalReceived": 0, "history": []}


def _write_disaster_debug_store(store: dict[str, Any]) -> None:
    DISASTER_DEBUG_STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    DISASTER_DEBUG_STORE_PATH.write_text(
        json.dumps(store, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _approx_base64_bytes(value: str) -> int:
    text = str(value or "").strip()
    if not text:
        return 0
    padding = len(text) - len(text.rstrip("="))
    return max(0, (len(text) * 3) // 4 - padding)


def _build_debug_links(*, call_sid: Optional[str], settings: AppSettings) -> dict[str, Optional[str]]:
    base_url = settings.public_base_url or ""
    relative_debug_call = f"/prd/debug/disaster-dispatch/calls/{call_sid}" if call_sid else None
    relative_analysis = f"/api/analysis/calls/{call_sid}" if call_sid else None
    relative_recording = f"/api/twilio/recording/{call_sid}" if call_sid else None
    relative_status = f"/api/twilio/call-status/{call_sid}" if call_sid else None
    if not base_url:
        return {
            "debugCall": relative_debug_call,
            "analysis": relative_analysis,
            "recording": relative_recording,
            "callStatus": relative_status,
        }
    return {
        "debugCall": build_http_url(base_url, relative_debug_call) if relative_debug_call else None,
        "analysis": build_http_url(base_url, relative_analysis) if relative_analysis else None,
        "recording": build_http_url(base_url, relative_recording) if relative_recording else None,
        "callStatus": build_http_url(base_url, relative_status) if relative_status else None,
    }


def _sanitize_debug_value(value: Any, *, include_recording: bool) -> Any:
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for key, item in value.items():
            if key == "recording" and isinstance(item, str):
                if include_recording:
                    sanitized[key] = item
                else:
                    sanitized[key] = None
                sanitized["recordingInfo"] = {
                    "available": bool(item),
                    "base64Length": len(item),
                    "approxBytes": _approx_base64_bytes(item),
                }
                continue
            sanitized[key] = _sanitize_debug_value(item, include_recording=include_recording)
        return sanitized
    if isinstance(value, list):
        return [_sanitize_debug_value(item, include_recording=include_recording) for item in value]
    return value


def _build_disaster_debug_entry_view(
    entry: dict[str, Any],
    *,
    settings: AppSettings,
    include_recording: bool,
) -> dict[str, Any]:
    payload = dict(entry.get("payload") or {})
    sanitized_payload = _sanitize_debug_value(payload, include_recording=include_recording)
    dispatch_payload = dict((sanitized_payload or {}).get("dispatchPayload") or {})
    call_sid = str(entry.get("callSid") or payload.get("callSid") or "").strip() or None
    transcript_full = list((sanitized_payload or {}).get("transcriptFull") or [])
    raw_recording = payload.get("recording")
    return {
        "receivedAt": entry.get("receivedAt"),
        "referenceId": entry.get("referenceId")
        or dispatch_payload.get("reference_id")
        or (sanitized_payload or {}).get("referenceId"),
        "callSid": call_sid,
        "summary": {
            "agentId": (sanitized_payload or {}).get("agentId"),
            "callStatus": (sanitized_payload or {}).get("callStatus"),
            "incidentType": dispatch_payload.get("incident_type"),
            "severity": dispatch_payload.get("severity"),
            "servicesAlerted": dispatch_payload.get("service_labels") or dispatch_payload.get("services_alerted") or [],
            "transcriptTurns": len(transcript_full),
            "recordingAvailable": bool(raw_recording),
        },
        "links": _build_debug_links(call_sid=call_sid, settings=settings),
        "payload": sanitized_payload,
    }


def _find_disaster_debug_entry(store: dict[str, Any], call_sid: str) -> Optional[dict[str, Any]]:
    requested = str(call_sid or "").strip().lower()
    if not requested:
        return None
    for entry in list(store.get("history") or []):
        payload = dict(entry.get("payload") or {})
        candidate = str(entry.get("callSid") or payload.get("callSid") or "").strip().lower()
        if candidate == requested:
            return dict(entry)
    last_payload = dict(store.get("lastPayload") or {})
    candidate = str(last_payload.get("callSid") or "").strip().lower()
    if candidate == requested:
        return {
            "receivedAt": store.get("updatedAt"),
            "referenceId": last_payload.get("referenceId")
            or (last_payload.get("dispatchPayload") or {}).get("reference_id"),
            "callSid": last_payload.get("callSid"),
            "payload": last_payload,
        }
    return None


def _build_disaster_debug_call_view(
    entry: dict[str, Any],
    *,
    settings: AppSettings,
    include_recording: bool = False,
) -> dict[str, Any]:
    entry_view = _build_disaster_debug_entry_view(
        entry,
        settings=settings,
        include_recording=include_recording,
    )
    payload = dict(entry_view.get("payload") or {})
    return {
        "receivedAt": entry_view.get("receivedAt"),
        "referenceId": entry_view.get("referenceId"),
        "callSid": entry_view.get("callSid"),
        "summary": entry_view.get("summary"),
        "dispatchPayload": payload.get("dispatchPayload") or {},
        "transcriptFull": payload.get("transcriptFull") or [],
        "analysisSummary": payload.get("analysisSummary"),
        "sms": payload.get("sms"),
        "recordingInfo": payload.get("recordingInfo"),
        "links": entry_view.get("links"),
        "rawPayload": payload,
    }


def _build_disaster_debug_store_view(
    store: dict[str, Any],
    *,
    settings: AppSettings,
    include_recording: bool = False,
) -> dict[str, Any]:
    history = list(store.get("history") or [])
    history_views = [
        _build_disaster_debug_entry_view(
            entry,
            settings=settings,
            include_recording=include_recording,
        )
        for entry in history
    ]
    raw_last_payload = store.get("lastPayload")
    last_payload_view = _sanitize_debug_value(raw_last_payload, include_recording=include_recording)
    selected_entry = history_views[0] if history_views else None
    return {
        "updatedAt": store.get("updatedAt"),
        "totalReceived": int(store.get("totalReceived") or 0),
        "configuredCallbackUrl": settings.disaster_dispatch_callback_url,
        "effectiveCallbackUrl": resolve_disaster_dispatch_callback_url(settings),
        "lastPayload": last_payload_view,
        "lastPayloadSummary": (selected_entry or {}).get("summary"),
        "history": history_views,
    }


def _render_disaster_debug_page() -> str:
    return """<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>Disaster Dispatch Debug</title>
    <style>
      :root {
        color-scheme: dark;
        --bg: #0b1220;
        --panel: #111b2e;
        --panel-2: #18243b;
        --border: #26344d;
        --text: #edf2ff;
        --muted: #9eb0d1;
        --accent: #67b3ff;
        --good: #59d499;
        --warn: #f6b56b;
      }
      * { box-sizing: border-box; }
      body {
        margin: 0;
        font-family: Inter, Segoe UI, Arial, sans-serif;
        background: var(--bg);
        color: var(--text);
      }
      .layout {
        display: grid;
        grid-template-columns: 320px minmax(0, 1fr);
        min-height: 100vh;
      }
      .sidebar, .content {
        padding: 20px;
      }
      .sidebar {
        border-right: 1px solid var(--border);
        background: rgba(17, 27, 46, 0.92);
      }
      .content {
        display: flex;
        flex-direction: column;
        gap: 16px;
      }
      .title {
        margin: 0 0 8px;
        font-size: 22px;
      }
      .subtle {
        color: var(--muted);
        font-size: 13px;
      }
      .meta, .panel {
        background: var(--panel);
        border: 1px solid var(--border);
        border-radius: 8px;
      }
      .meta {
        padding: 14px;
        display: grid;
        gap: 8px;
      }
      .call-list {
        margin-top: 16px;
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .call-card {
        width: 100%;
        border: 1px solid var(--border);
        background: var(--panel);
        border-radius: 8px;
        padding: 12px;
        color: inherit;
        text-align: left;
        cursor: pointer;
      }
      .call-card.active {
        border-color: var(--accent);
        background: var(--panel-2);
      }
      .call-card small {
        display: block;
        color: var(--muted);
        margin-top: 6px;
      }
      .badge-row {
        display: flex;
        flex-wrap: wrap;
        gap: 8px;
        margin-top: 8px;
      }
      .badge {
        padding: 4px 8px;
        border-radius: 999px;
        background: rgba(103, 179, 255, 0.12);
        color: var(--accent);
        font-size: 12px;
      }
      .badge.good {
        background: rgba(89, 212, 153, 0.14);
        color: var(--good);
      }
      .badge.warn {
        background: rgba(246, 181, 107, 0.14);
        color: var(--warn);
      }
      .toolbar {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
        align-items: center;
        justify-content: space-between;
      }
      .toolbar-links {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
      }
      .toolbar a, .toolbar button, .tab {
        appearance: none;
        border: 1px solid var(--border);
        background: var(--panel);
        color: var(--text);
        padding: 9px 12px;
        border-radius: 8px;
        text-decoration: none;
        cursor: pointer;
      }
      .toolbar button:hover, .toolbar a:hover, .tab:hover {
        border-color: var(--accent);
      }
      .tabs {
        display: flex;
        gap: 10px;
        flex-wrap: wrap;
      }
      .tab.active {
        border-color: var(--accent);
        color: var(--accent);
        background: rgba(103, 179, 255, 0.08);
      }
      .tab-panel {
        display: none;
      }
      .tab-panel.active {
        display: block;
      }
      .grid {
        display: grid;
        gap: 14px;
        grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      }
      .panel {
        padding: 14px;
      }
      .panel h3 {
        margin: 0 0 10px;
        font-size: 14px;
        color: var(--muted);
        font-weight: 600;
      }
      .metric {
        font-size: 18px;
        line-height: 1.35;
      }
      dl {
        margin: 0;
        display: grid;
        grid-template-columns: 150px 1fr;
        gap: 10px 14px;
      }
      dt {
        color: var(--muted);
      }
      dd {
        margin: 0;
        word-break: break-word;
      }
      .list {
        display: flex;
        flex-direction: column;
        gap: 10px;
      }
      .list-item {
        padding: 10px 12px;
        border: 1px solid var(--border);
        border-radius: 8px;
        background: rgba(255,255,255,0.02);
      }
      pre {
        margin: 0;
        white-space: pre-wrap;
        word-break: break-word;
        font-family: ui-monospace, SFMono-Regular, Consolas, monospace;
        font-size: 12px;
        line-height: 1.45;
      }
      .empty {
        padding: 24px;
        text-align: center;
        color: var(--muted);
        border: 1px dashed var(--border);
        border-radius: 8px;
      }
      @media (max-width: 980px) {
        .layout {
          grid-template-columns: 1fr;
        }
        .sidebar {
          border-right: 0;
          border-bottom: 1px solid var(--border);
        }
      }
    </style>
  </head>
  <body>
    <div class="layout">
      <aside class="sidebar">
        <h1 class="title">Disaster Debug</h1>
        <div class="subtle">Readable call logs for dispatch payloads, transcripts, and raw data.</div>
        <div class="meta" id="meta"></div>
        <div class="call-list" id="call-list"></div>
      </aside>
      <main class="content">
        <div class="toolbar">
          <div class="toolbar-links" id="quick-links"></div>
          <button id="refresh-btn" type="button">Refresh</button>
        </div>
        <div class="tabs" id="tabs">
          <button class="tab active" data-tab="overview" type="button">Overview</button>
          <button class="tab" data-tab="dispatch" type="button">Dispatch</button>
          <button class="tab" data-tab="transcript" type="button">Transcript</button>
          <button class="tab" data-tab="raw" type="button">Raw JSON</button>
        </div>
        <section class="tab-panel active" id="panel-overview"></section>
        <section class="tab-panel" id="panel-dispatch"></section>
        <section class="tab-panel" id="panel-transcript"></section>
        <section class="tab-panel" id="panel-raw"></section>
      </main>
    </div>
    <script>
      const state = { data: null, selectedIndex: 0, activeTab: "overview" };

      function escapeHtml(value) {
        return String(value ?? "")
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;")
          .replace(/"/g, "&quot;")
          .replace(/'/g, "&#39;");
      }

      function pretty(value) {
        return escapeHtml(JSON.stringify(value ?? null, null, 2));
      }

      function renderMeta() {
        const meta = document.getElementById("meta");
        const data = state.data;
        meta.innerHTML = `
          <div><strong>Total payloads</strong><div class="subtle">${escapeHtml(data?.totalReceived ?? 0)}</div></div>
          <div><strong>Updated at</strong><div class="subtle">${escapeHtml(data?.updatedAt ?? "Not yet")}</div></div>
          <div><strong>Configured callback</strong><div class="subtle">${escapeHtml(data?.configuredCallbackUrl || "Using local debug fallback")}</div></div>
          <div><strong>Effective callback</strong><div class="subtle">${escapeHtml(data?.effectiveCallbackUrl || "Not configured")}</div></div>
        `;
      }

      function renderCallList() {
        const list = document.getElementById("call-list");
        const history = state.data?.history || [];
        if (!history.length) {
          list.innerHTML = '<div class="empty">No call payloads captured yet.</div>';
          return;
        }
        list.innerHTML = history.map((entry, index) => {
          const summary = entry.summary || {};
          const tags = [
            summary.callStatus,
            summary.incidentType,
            summary.severity,
          ].filter(Boolean).map((label) => `<span class="badge">${escapeHtml(label)}</span>`).join("");
          return `
            <button class="call-card ${index === state.selectedIndex ? "active" : ""}" data-index="${index}" type="button">
              <div><strong>${escapeHtml(entry.referenceId || entry.callSid || "Unknown call")}</strong></div>
              <small>${escapeHtml(entry.receivedAt || "")}</small>
              <small>${escapeHtml(entry.callSid || "")}</small>
              <div class="badge-row">${tags}</div>
            </button>
          `;
        }).join("");
        Array.from(list.querySelectorAll(".call-card")).forEach((button) => {
          button.addEventListener("click", () => {
            state.selectedIndex = Number(button.dataset.index || 0);
            render();
          });
        });
      }

      function currentEntry() {
        return (state.data?.history || [])[state.selectedIndex] || null;
      }

      function renderLinks() {
        const links = document.getElementById("quick-links");
        const entry = currentEntry();
        const linkMap = entry?.links || {};
        const items = [
          { label: "Compact JSON", href: "./disaster-dispatch/data" },
          { label: "This Call JSON", href: linkMap.debugCall },
          { label: "Raw JSON", href: "./disaster-dispatch?format=json" },
          { label: "Analysis", href: linkMap.analysis },
          { label: "Call Status", href: linkMap.callStatus },
          { label: "Recording", href: linkMap.recording },
        ].filter((item) => item.href);
        links.innerHTML = items.map((item) => `<a href="${escapeHtml(item.href)}" target="_blank" rel="noreferrer">${escapeHtml(item.label)}</a>`).join("");
      }

      function renderOverview() {
        const panel = document.getElementById("panel-overview");
        const entry = currentEntry();
        if (!entry) {
          panel.innerHTML = '<div class="empty">No payload selected.</div>';
          return;
        }
        const payload = entry.payload || {};
        const dispatch = payload.dispatchPayload || {};
        const recordingInfo = payload.recordingInfo || {};
        const summary = entry.summary || {};
        const badges = [
          summary.callStatus ? `<span class="badge">${escapeHtml(summary.callStatus)}</span>` : "",
          dispatch.call_incomplete ? '<span class="badge warn">call incomplete</span>' : "",
          dispatch.callback_recommended ? '<span class="badge warn">callback recommended</span>' : "",
          dispatch.sms_required ? '<span class="badge good">sms eligible</span>' : "",
        ].join("");
        panel.innerHTML = `
          <div class="panel">
            <div class="metric"><strong>${escapeHtml(entry.referenceId || "No reference ID")}</strong></div>
            <div class="subtle">${escapeHtml(entry.callSid || "")}</div>
            <div class="badge-row">${badges}</div>
          </div>
          <div class="grid">
            <div class="panel"><h3>Incident</h3><div class="metric">${escapeHtml(dispatch.incident_type || "Unknown")}</div></div>
            <div class="panel"><h3>Severity</h3><div class="metric">${escapeHtml(dispatch.severity || "Unknown")}</div></div>
            <div class="panel"><h3>Services Alerted</h3><div class="metric">${escapeHtml((dispatch.service_labels || dispatch.services_alerted || []).join(", ") || "None")}</div></div>
            <div class="panel"><h3>Recording</h3><div class="metric">${recordingInfo.available ? `${escapeHtml(recordingInfo.approxBytes || 0)} bytes hidden` : "No recording blob"}</div></div>
          </div>
          <div class="panel">
            <h3>Summary</h3>
            <dl>
              <dt>Short summary</dt><dd>${escapeHtml(dispatch.summary_short || payload.analysisSummary || "No summary")}</dd>
              <dt>Location</dt><dd>${escapeHtml((dispatch.location || {}).full_address || (dispatch.location || {}).locality || "Not captured")}</dd>
              <dt>Caller phone</dt><dd>${escapeHtml(dispatch.caller_phone || "Not captured")}</dd>
              <dt>Reference ID</dt><dd>${escapeHtml(dispatch.reference_id || entry.referenceId || "Not available")}</dd>
              <dt>Transcript turns</dt><dd>${escapeHtml(summary.transcriptTurns || 0)}</dd>
            </dl>
          </div>
        `;
      }

      function renderDispatch() {
        const panel = document.getElementById("panel-dispatch");
        const entry = currentEntry();
        if (!entry) {
          panel.innerHTML = '<div class="empty">No dispatch payload available.</div>';
          return;
        }
        panel.innerHTML = `<div class="panel"><pre>${pretty((entry.payload || {}).dispatchPayload || {})}</pre></div>`;
      }

      function renderTranscript() {
        const panel = document.getElementById("panel-transcript");
        const entry = currentEntry();
        const transcript = (entry?.payload || {}).transcriptFull || [];
        if (!transcript.length) {
          panel.innerHTML = '<div class="empty">No transcript available.</div>';
          return;
        }
        panel.innerHTML = `
          <div class="list">
            ${transcript.map((turn) => `
              <div class="list-item">
                <div><strong>${escapeHtml(turn.speaker || "unknown")}</strong> <span class="subtle">${escapeHtml(turn.language || "")}</span></div>
                <div>${escapeHtml(turn.text || "")}</div>
              </div>
            `).join("")}
          </div>
        `;
      }

      function renderRaw() {
        const panel = document.getElementById("panel-raw");
        const entry = currentEntry();
        if (!entry) {
          panel.innerHTML = '<div class="empty">No payload selected.</div>';
          return;
        }
        panel.innerHTML = `<div class="panel"><pre>${pretty(entry.payload || {})}</pre></div>`;
      }

      function renderTabs() {
        document.querySelectorAll(".tab").forEach((button) => {
          button.classList.toggle("active", button.dataset.tab === state.activeTab);
        });
        document.querySelectorAll(".tab-panel").forEach((panel) => {
          panel.classList.toggle("active", panel.id === `panel-${state.activeTab}`);
        });
      }

      function render() {
        renderMeta();
        renderCallList();
        renderLinks();
        renderTabs();
        renderOverview();
        renderDispatch();
        renderTranscript();
        renderRaw();
      }

      async function loadData() {
        const response = await fetch("./disaster-dispatch/data", { headers: { "Accept": "application/json" } });
        state.data = await response.json();
        if (!state.data.history || !state.data.history.length) {
          state.selectedIndex = 0;
        } else if (state.selectedIndex >= state.data.history.length) {
          state.selectedIndex = 0;
        }
        render();
      }

      document.getElementById("refresh-btn").addEventListener("click", loadData);
      document.querySelectorAll(".tab").forEach((button) => {
        button.addEventListener("click", () => {
          state.activeTab = button.dataset.tab;
          renderTabs();
        });
      });

      loadData().catch((error) => {
        document.getElementById("panel-overview").innerHTML = `<div class="empty">${escapeHtml(error.message || String(error))}</div>`;
      });
    </script>
  </body>
</html>"""


def resolve_default_inbound_agent_id(agent_id: Optional[str]) -> Optional[str]:
    requested = str(agent_id or "").strip()
    return requested or DEFAULT_INBOUND_AGENT_ID


def _normalize_incoming_caller_name(raw_name: Optional[str]) -> Optional[str]:
    lowered = str(raw_name or "").strip().lower()
    if not lowered or lowered in {"unknown", "anonymous", "private", "unavailable"}:
        return None
    return str(raw_name).strip()


async def _read_twilio_voice_request_params(request: Request) -> dict[str, str]:
    params = {str(key): str(value) for key, value in request.query_params.multi_items()}
    if request.method.upper() != "POST":
        return params

    try:
        form = await request.form()
    except Exception:
        return params

    for key, value in form.multi_items():
        if value is None:
            continue
        params[str(key)] = str(value)
    return params


def build_inbound_call_config(
    *,
    settings: AppSettings,
    agent_id: Optional[str],
    name: Optional[str],
    company: Optional[str],
    target_language_code: Optional[str],
    opening_line: Optional[str],
    twilio_params: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    params = twilio_params or {}
    resolved_agent_id = resolve_default_inbound_agent_id(agent_id)
    if resolved_agent_id and not resolve_runtime_agent(resolved_agent_id):
        raise ValueError(f"Unknown PRD agent: {resolved_agent_id}")
    caller_phone = str(params.get("From") or "").strip() or None
    caller_name = _normalize_incoming_caller_name(params.get("CallerName") or params.get("callerName"))
    called_number = str(params.get("To") or params.get("Called") or "").strip() or None
    call_sid_hint = str(params.get("CallSid") or "").strip() or None

    call_config = build_call_config(
        settings=settings,
        agent_id=resolved_agent_id,
        user_id=None,
        name=name or caller_name,
        phone_number=caller_phone,
        company=company,
        target_language_code=target_language_code,
        opening_line=opening_line,
    )
    customer_context = dict(call_config.get("customer_context") or {})
    customer_context["call_direction"] = "inbound"
    if caller_phone:
        customer_context.setdefault("phone_number", caller_phone)
        customer_context.setdefault("phone", caller_phone)
    if caller_name and not name:
        customer_context.setdefault("name", caller_name)
    if called_number:
        customer_context.setdefault("helpline_number", called_number)
    if call_sid_hint:
        customer_context.setdefault("call_sid_hint", call_sid_hint)
    call_config["customer_context"] = customer_context
    if caller_phone:
        call_config["phone_number"] = caller_phone
    if called_number:
        call_config["inbound_number"] = called_number
    return call_config


def build_terminal_callback_payload(
    *,
    call_sid: str,
    tracked: dict[str, Any],
    record: Optional[dict[str, Any]],
    analysis: Optional[dict[str, Any]],
    recording_base64: Optional[str],
) -> dict[str, Any]:
    safe_record = dict(record or {})
    classification_id = get_classification_id(
        ((get_api_agent(str(tracked.get("agentId") or "")) or get_prd_agent(str(tracked.get("agentId") or ""))) or {}).get("category")
    )
    payload: dict[str, Any] = {
        "callSid": call_sid,
        "agentId": tracked.get("agentId") or safe_record.get("agentId"),
        "callStatus": tracked.get("status") or safe_record.get("endReason"),
        "recording": recording_base64,
        "classificationId": classification_id,
        "recordingReady": bool(tracked.get("recordingReady") or safe_record.get("recordingReady")),
        "analysisSummary": (analysis or {}).get("summary"),
        "transcriptFull": list(safe_record.get("dialogue") or []),
    }

    if is_disaster_helpline_agent(payload["agentId"]):
        dispatch_payload = build_disaster_dispatch_payload(
            safe_record,
            tracked=tracked,
            analysis=analysis,
            reference_id=tracked.get("referenceId") or safe_record.get("referenceId"),
            classification_id=classification_id,
            call_status=payload["callStatus"],
        )
        payload["referenceId"] = dispatch_payload["reference_id"]
        payload["dispatchPayload"] = dispatch_payload

    return payload


async def send_sms_via_twilio(
    *,
    settings: AppSettings,
    to_number: Optional[str],
    body: str,
    from_number: Optional[str] = None,
) -> dict[str, Any]:
    resolved_to = str(to_number or "").strip()
    resolved_from = str(from_number or settings.twilio_from_number or "").strip()
    if not resolved_to:
        return {"attempted": False, "sent": False, "reason": "missing_to_number"}
    if not resolved_from:
        return {"attempted": False, "sent": False, "reason": "missing_from_number"}

    def _send() -> dict[str, Any]:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        message = client.messages.create(to=resolved_to, from_=resolved_from, body=body)
        return {
            "attempted": True,
            "sent": True,
            "messageSid": message.sid,
            "to": resolved_to,
            "from": resolved_from,
        }

    try:
        return await asyncio.to_thread(_send)
    except Exception as exc:
        logger.warning("SMS send failed to {} from {}: {}", resolved_to, resolved_from, exc)
        return {
            "attempted": True,
            "sent": False,
            "to": resolved_to,
            "from": resolved_from,
            "error": str(exc),
        }


def _build_vad_params(settings: AppSettings) -> VADParams:
    return VADParams(
        start_secs=settings.vad_start_secs,
        stop_secs=settings.vad_stop_secs,
    )


def _get_or_create_shared_google_client(api_key: str, http_options: Optional[Any] = None):
    global _SHARED_GOOGLE_CLIENT
    if _SHARED_GOOGLE_CLIENT is None:
        _SHARED_GOOGLE_CLIENT = genai.Client(
            api_key=api_key,
            http_options=update_google_client_http_options(http_options),
        )
    return _SHARED_GOOGLE_CLIENT


def _disaster_dispatch_response_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "incident_type": {"type": "string", "enum": list(ALLOWED_DISASTER_INCIDENT_TYPES)},
            "severity": {"type": "string", "enum": sorted(ALLOWED_DISASTER_SEVERITIES)},
            "caller_name": {"type": ["string", "null"]},
            "caller_phone": {"type": ["string", "null"]},
            "injuries_reported": {"type": "boolean"},
            "trapped_people_reported": {"type": "boolean"},
            "people_at_risk_count": {"type": ["integer", "null"]},
            "location": {
                "type": "object",
                "properties": {
                    "full_address": {"type": ["string", "null"]},
                    "landmark": {"type": ["string", "null"]},
                    "locality": {"type": ["string", "null"]},
                    "ward": {"type": ["string", "null"]},
                    "ward_confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "pincode": {"type": ["string", "null"]},
                },
                "required": ["full_address", "landmark", "locality", "ward", "ward_confidence", "pincode"],
            },
            "services_alerted": {
                "type": "array",
                "items": {"type": "string", "enum": sorted(SERVICE_LABELS.keys())},
            },
            "summary_short": {"type": "string"},
            "dispatcher_notes": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "incident_type",
            "severity",
            "caller_name",
            "caller_phone",
            "injuries_reported",
            "trapped_people_reported",
            "people_at_risk_count",
            "location",
            "services_alerted",
            "summary_short",
            "dispatcher_notes",
        ],
    }


def _render_disaster_dispatch_transcript(dialogue: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    for turn in dialogue:
        speaker = str(turn.get("speaker") or "unknown").strip().upper()
        language = str(turn.get("language") or "").strip()
        text = str(turn.get("text") or "").strip()
        if not text:
            continue
        prefix = f"{speaker} ({language})" if language else speaker
        lines.append(f"{prefix}: {text}")
    return "\n".join(lines)


def _extract_json_object_text(raw_text: str) -> str:
    text = (
        str(raw_text or "")
        .replace("\ufeff", "")
        .replace("“", '"')
        .replace("”", '"')
        .replace("’", "'")
        .replace("‘", "'")
        .strip()
    )
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end >= start:
        return text[start : end + 1]
    return text


def _quote_bare_json_keys(text: str) -> str:
    return re.sub(
        r'([{,]\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*:)',
        lambda match: f'{match.group(1)}"{match.group(2)}"{match.group(3)}',
        text,
    )


def _remove_trailing_json_commas(text: str) -> str:
    return re.sub(r",(\s*[}\]])", r"\1", text)


def _to_python_literal_json_text(text: str) -> str:
    pythonish = re.sub(r"\btrue\b", "True", text)
    pythonish = re.sub(r"\bfalse\b", "False", pythonish)
    pythonish = re.sub(r"\bnull\b", "None", pythonish)
    return pythonish


def _llm_json_preview(raw_text: str, *, limit: int = 600) -> Optional[str]:
    preview = _extract_json_object_text(raw_text).strip()
    if not preview:
        return None
    if len(preview) > limit:
        return f"{preview[:limit].rstrip()}..."
    return preview


def _parse_disaster_dispatch_llm_json(
    raw_text: str,
    *,
    parsed_hint: Any = None,
) -> tuple[dict[str, Any], str, bool]:
    if isinstance(parsed_hint, BaseModel):
        return parsed_hint.model_dump(mode="python"), "sdk_parsed", False
    if isinstance(parsed_hint, dict):
        return dict(parsed_hint), "sdk_parsed", False

    extracted = _extract_json_object_text(raw_text)
    repaired_json = _remove_trailing_json_commas(_quote_bare_json_keys(extracted))
    python_literal = _to_python_literal_json_text(extracted)
    repaired_python_literal = _to_python_literal_json_text(repaired_json)

    attempts: list[tuple[str, str, Any]] = [
        ("raw_json", extracted, json.loads),
        ("json_repair", repaired_json, json.loads),
        ("python_literal", python_literal, ast.literal_eval),
        ("python_literal_repair", repaired_python_literal, ast.literal_eval),
    ]

    seen_attempts: set[tuple[str, str]] = set()
    last_error: Optional[Exception] = None

    for parse_mode, candidate_text, loader in attempts:
        normalized_candidate = str(candidate_text or "").strip()
        if not normalized_candidate:
            continue
        dedupe_key = (normalized_candidate, getattr(loader, "__name__", str(loader)))
        if dedupe_key in seen_attempts:
            continue
        seen_attempts.add(dedupe_key)
        try:
            parsed = loader(normalized_candidate)
        except Exception as exc:
            last_error = exc
            continue
        if isinstance(parsed, dict):
            return dict(parsed), parse_mode, parse_mode not in {"sdk_parsed", "raw_json"}
        last_error = ValueError("Disaster dispatch refinement did not return a JSON object")

    raise last_error or ValueError("Disaster dispatch refinement did not return valid JSON")


def _attach_disaster_dispatch_extraction(
    payload: dict[str, Any],
    *,
    method: str,
    llm_attempted: bool,
    llm_succeeded: bool,
    model: Optional[str] = None,
    error: Optional[Exception] = None,
    reason: Optional[str] = None,
    parse_mode: Optional[str] = None,
    repair_applied: Optional[bool] = None,
    raw_preview: Optional[str] = None,
) -> dict[str, Any]:
    updated = dict(payload or {})
    metadata: dict[str, Any] = {
        "method": method,
        "llm_attempted": llm_attempted,
        "llm_succeeded": llm_succeeded,
    }
    if model:
        metadata["model"] = model
    if reason:
        metadata["reason"] = reason
    if parse_mode:
        metadata["parse_mode"] = parse_mode
    if repair_applied is not None:
        metadata["repair_applied"] = repair_applied
    if error is not None:
        metadata["error_type"] = type(error).__name__
        metadata["error_message"] = str(error)[:300]
    if raw_preview:
        metadata["raw_preview"] = raw_preview
    metadata["completed_at"] = now_iso()
    updated["dispatch_extraction"] = metadata
    return updated


def _merge_disaster_dispatch_llm_result(base_payload: dict[str, Any], llm_result: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base_payload or {})
    refined = dict(llm_result or {})

    incident_type = str(refined.get("incident_type") or "").strip()
    if incident_type in ALLOWED_DISASTER_INCIDENT_TYPES:
        merged["incident_type"] = incident_type

    severity = str(refined.get("severity") or "").strip().lower()
    if severity in ALLOWED_DISASTER_SEVERITIES:
        merged["severity"] = severity

    caller_name = refined.get("caller_name")
    if isinstance(caller_name, str) and caller_name.strip():
        merged["caller_name"] = caller_name.strip()

    caller_phone = refined.get("caller_phone")
    if isinstance(caller_phone, str) and caller_phone.strip():
        merged["caller_phone"] = caller_phone.strip()
        merged["sms_target"] = caller_phone.strip()
        merged["callback_target"] = caller_phone.strip()

    for field in ("injuries_reported", "trapped_people_reported"):
        if isinstance(refined.get(field), bool):
            merged[field] = refined[field]

    people_at_risk_count = refined.get("people_at_risk_count")
    if people_at_risk_count is None:
        merged["people_at_risk_count"] = None
    elif isinstance(people_at_risk_count, int) and people_at_risk_count >= 0:
        merged["people_at_risk_count"] = people_at_risk_count

    location = dict(merged.get("location") or {})
    refined_location = dict(refined.get("location") or {})
    for field in ("full_address", "landmark", "locality", "ward", "pincode"):
        value = refined_location.get(field)
        if isinstance(value, str) and value.strip():
            location[field] = value.strip()
    ward_confidence = str(refined_location.get("ward_confidence") or "").strip().lower()
    if ward_confidence in {"low", "medium", "high"}:
        location["ward_confidence"] = ward_confidence
    merged["location"] = location

    services_alerted = refined.get("services_alerted")
    if isinstance(services_alerted, list):
        merged["services_alerted"] = [
            str(service).strip()
            for service in services_alerted
            if str(service).strip() in SERVICE_LABELS
        ]

    summary_short = refined.get("summary_short")
    if isinstance(summary_short, str) and summary_short.strip():
        merged["summary_short"] = summary_short.strip()

    dispatcher_notes = refined.get("dispatcher_notes")
    if isinstance(dispatcher_notes, list):
        merged["dispatcher_notes"] = [
            str(note).strip()
            for note in dispatcher_notes
            if str(note).strip()
        ][:6]

    return finalize_disaster_dispatch_payload(merged)


async def refine_disaster_dispatch_payload_with_llm(
    *,
    settings: AppSettings,
    dispatch_payload: dict[str, Any],
    record: dict[str, Any],
) -> dict[str, Any]:
    dialogue = list(record.get("dialogue") or dispatch_payload.get("transcript_full") or [])
    if not dialogue:
        fallback_payload = finalize_disaster_dispatch_payload(dispatch_payload)
        return _attach_disaster_dispatch_extraction(
            fallback_payload,
            method="fallback",
            llm_attempted=False,
            llm_succeeded=False,
            model=settings.llm_model,
            reason="no_transcript",
        )

    transcript = _render_disaster_dispatch_transcript(dialogue)
    client = _get_or_create_shared_google_client(settings.google_api_key)
    prompt = (
        "You are an emergency dispatch analyst for Mumbai Mahanagarpalika Disaster Helpline.\n"
        "Read the full transcript and infer the real incident from natural caller speech, including Hindi, Marathi, Gujarati, English, and mixed speech.\n"
        "Do not rely on literal keyword matching. Use the transcript meaning.\n"
        "Return only JSON matching the schema.\n"
        "If the caller speaks their name or phone number, put those values in caller_name and caller_phone. Do not hide them only inside notes.\n"
        "For Indian mobile numbers spoken as ten digits, return caller_phone as plus nine one followed by the ten digits, with no spaces.\n"
        "Important classification rules:\n"
        "- If a drain, nala, manhole, open drain, or sewer is open but nobody fell in, classify as manhole_hazard.\n"
        "- If a person fell into a drain, nala, manhole, gutter, sewer, pit, or similar opening and rescue is needed, classify as stranded_persons.\n"
        "- If someone is still inside, cannot get out, is visible but trapped, or caller asks to pull them out, treat it as critical and trapped_people_reported true.\n"
        "- If the situation is rescue-like or life-threatening, include fire_101 and ambulance_108 in services_alerted.\n"
        "- Keep location fields as specific as the transcript allows.\n"
        "- Stay within the allowed incident types and service ids.\n\n"
        f"Allowed incident types: {', '.join(ALLOWED_DISASTER_INCIDENT_TYPES)}\n"
        f"Allowed service ids: {', '.join(SERVICE_LABELS.keys())}\n\n"
        f"Transcript:\n{transcript}\n"
    )

    try:
        response = await client.aio.models.generate_content(
            model=settings.llm_model,
            contents=prompt,
            config=GenerateContentConfig(
                temperature=0,
                max_output_tokens=900,
                response_mime_type="application/json",
                response_json_schema=_disaster_dispatch_response_schema(),
            ),
        )
        raw_text = getattr(response, "text", None) or ""
        parsed, parse_mode, repair_applied = _parse_disaster_dispatch_llm_json(
            raw_text,
            parsed_hint=getattr(response, "parsed", None),
        )
        refined_payload = _merge_disaster_dispatch_llm_result(dispatch_payload, parsed)
        return _attach_disaster_dispatch_extraction(
            refined_payload,
            method="llm",
            llm_attempted=True,
            llm_succeeded=True,
            model=settings.llm_model,
            parse_mode=parse_mode,
            repair_applied=repair_applied,
            raw_preview=_llm_json_preview(raw_text) if repair_applied else None,
        )
    except Exception as exc:
        logger.warning(
            "Falling back to deterministic disaster dispatch payload for call_sid={}: {}",
            record.get("callSid") or dispatch_payload.get("call_sid") or "unknown",
            exc,
        )
        fallback_payload = finalize_disaster_dispatch_payload(dispatch_payload)
        return _attach_disaster_dispatch_extraction(
            fallback_payload,
            method="fallback",
            llm_attempted=True,
            llm_succeeded=False,
            model=settings.llm_model,
            error=exc,
            raw_preview=_llm_json_preview(raw_text) if "raw_text" in locals() else None,
        )


class SharedClientGoogleLLMService(GoogleLLMService):
    def create_client(self):
        self._client = _get_or_create_shared_google_client(self._api_key, self._http_options)

    async def _close_client(self):
        return None


class SharedSessionSileroOnnxModel:
    def __init__(self, session):
        self.session = session
        self.sample_rates = [8000, 16000]
        self.reset_states()

    def _validate_input(self, x, sr: int):
        if np.ndim(x) == 1:
            x = np.expand_dims(x, 0)
        if np.ndim(x) > 2:
            raise ValueError(f"Too many dimensions for input audio chunk {np.ndim(x)}")
        if sr not in self.sample_rates:
            raise ValueError(f"Supported sampling rates: {self.sample_rates} (or multiple of 16000)")
        if sr / np.shape(x)[1] > 31.25:
            raise ValueError("Input audio chunk is too short")
        return x, sr

    def reset_states(self, batch_size=1):
        self._state = np.zeros((2, batch_size, 128), dtype="float32")
        self._context = np.zeros((batch_size, 0), dtype="float32")
        self._last_sr = 0
        self._last_batch_size = 0

    def __call__(self, x, sr: int):
        x, sr = self._validate_input(x, sr)
        num_samples = 512 if sr == 16000 else 256
        if np.shape(x)[-1] != num_samples:
            raise ValueError(
                f"Provided number of samples is {np.shape(x)[-1]} (Supported values: 256 for 8000 sample rate, 512 for 16000)"
            )

        batch_size = np.shape(x)[0]
        context_size = 64 if sr == 16000 else 32
        if not self._last_batch_size:
            self.reset_states(batch_size)
        if self._last_sr and self._last_sr != sr:
            self.reset_states(batch_size)
        if self._last_batch_size and self._last_batch_size != batch_size:
            self.reset_states(batch_size)
        if not np.shape(self._context)[1]:
            self._context = np.zeros((batch_size, context_size), dtype="float32")

        x = np.concatenate((self._context, x), axis=1)
        ort_inputs = {"input": x, "state": self._state, "sr": np.array(sr, dtype="int64")}
        out, state = self.session.run(None, ort_inputs)
        self._state = state
        self._context = x[..., -context_size:]
        self._last_sr = sr
        self._last_batch_size = batch_size
        return out


class PrewarmedSileroVADAnalyzer(VADAnalyzer):
    def __init__(self, *, session, sample_rate: Optional[int] = None, params: Optional[VADParams] = None):
        super().__init__(sample_rate=sample_rate, params=params)
        self._model = SharedSessionSileroOnnxModel(session)
        self._last_reset_time = 0

    def set_sample_rate(self, sample_rate: int):
        if sample_rate not in {8000, 16000}:
            raise ValueError(
                f"Silero VAD sample rate needs to be 16000 or 8000 (sample rate: {sample_rate})"
            )
        super().set_sample_rate(sample_rate)

    def num_frames_required(self) -> int:
        return 512 if self.sample_rate == 16000 else 256

    def voice_confidence(self, buffer) -> float:
        try:
            audio_int16 = np.frombuffer(buffer, np.int16)
            audio_float32 = np.frombuffer(audio_int16, dtype=np.int16).astype(np.float32) / 32768.0
            new_confidence = self._model(audio_float32, self.sample_rate)[0]
            curr_time = time.time()
            if curr_time - self._last_reset_time >= 5.0:
                self._model.reset_states()
                self._last_reset_time = curr_time
            return new_confidence
        except Exception as exc:
            logger.error(f"Error analyzing audio with shared Silero VAD: {exc}")
            return 0


class InitialGreetingTranscriptionGuard(FrameProcessor):
    def __init__(
        self,
        *,
        enabled: bool,
        on_release: Optional[Callable[[], Awaitable[Optional[bool]]]] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._suppress_transcripts = enabled
        self._released = not (enabled or on_release is not None)
        self._suppressed_count = 0
        self._on_release = on_release
        self._release_hook_ran = False

    async def _run_release_hook(self) -> bool:
        if self._release_hook_ran or self._on_release is None:
            return True

        started_at = time.perf_counter()
        try:
            should_release = await self._on_release()
        except Exception:
            logger.exception(
                "Initial greeting release hook failed after {:.3f}s",
                time.perf_counter() - started_at,
            )
            should_release = True
        else:
            if should_release is False:
                logger.warning(
                    "Initial greeting release hook deferred release in {:.3f}s",
                    time.perf_counter() - started_at,
                )
                return False
            logger.info(
                "Initial greeting release hook completed in {:.3f}s",
                time.perf_counter() - started_at,
            )
        finally:
            if "should_release" not in locals() or should_release is not False:
                self._release_hook_ran = True
        return True

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if not self._released and isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
            should_release = await self._run_release_hook()
            if not should_release:
                await self.push_frame(frame, direction)
                return
            self._released = True
            logger.info(
                "Released initial greeting transcript guard after first bot turn; suppressed {} early transcript frames",
                self._suppressed_count,
            )
            await self.push_frame(frame, direction)
            return

        if (
            not self._released
            and self._suppress_transcripts
            and direction == FrameDirection.DOWNSTREAM
            and isinstance(frame, (TranscriptionFrame, InterimTranscriptionFrame))
        ):
            self._suppressed_count += 1
            logger.debug(
                "Suppressing early transcript before first bot turn completes: {}",
                str(getattr(frame, "text", "") or "").strip(),
            )
            return

        await self.push_frame(frame, direction)


class CallerSpeechWarmupProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        enabled: bool,
        warmup_text: Optional[str],
        tts_service: "DeferredStartSarvamTTSService",
        call_sid: str,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._enabled = enabled and bool(str(warmup_text or "").strip())
        self._warmup_text = str(warmup_text or "").strip()
        self._tts_service = tts_service
        self._call_sid = call_sid
        self._triggered = False
        self._task: Optional[PipelineTask] = None

    def attach_task(self, task: PipelineTask) -> None:
        self._task = task

    async def process_frame(self, frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if (
            self._enabled
            and not self._triggered
            and direction == FrameDirection.DOWNSTREAM
            and isinstance(frame, TranscriptionFrame)
        ):
            text = str(getattr(frame, "text", "") or "").strip()
            if text and self._task is not None:
                self._triggered = True
                tts_ready = await self._tts_service.prepare_for_first_tts(call_sid=self._call_sid)
                if tts_ready:
                    await self._task.queue_frames(
                        [
                            TTSSpeakFrame(
                                text=self._warmup_text,
                                append_to_context=False,
                            ),
                            frame,
                        ]
                    )
                    logger.info(
                        "Queued caller-speech warmup line for call_sid={} before replaying first user turn",
                        self._call_sid,
                    )
                    return
                logger.warning(
                    "Skipping caller-speech warmup for call_sid={} because Sarvam TTS was unavailable",
                    self._call_sid,
                )

        await self.push_frame(frame, direction)


async def wait_for_call_artifacts(
    call_sid: str,
    *,
    timeout_seconds: float = 12.0,
    poll_interval: float = 0.5,
) -> tuple[bool, bool]:
    deadline = time.monotonic() + max(0.5, timeout_seconds)
    analysis_ready = resolve_call_log_path(call_sid).exists()
    recording_ready = resolve_recording_path(call_sid).exists()

    while time.monotonic() < deadline and not (analysis_ready and recording_ready):
        await asyncio.sleep(poll_interval)
        analysis_ready = resolve_call_log_path(call_sid).exists()
        recording_ready = resolve_recording_path(call_sid).exists()

    return analysis_ready, recording_ready


async def process_terminal_call_artifacts(
    call_sid: str,
    *,
    tracked: Optional[dict[str, Any]] = None,
    delay_seconds: float = 2.0,
) -> None:
    if delay_seconds > 0:
        await asyncio.sleep(delay_seconds)

    settings = get_settings()
    current = tracked or CALL_STATUS_MAP.get(call_sid) or {}
    analysis_ready, recording_ready = await wait_for_call_artifacts(call_sid)
    analysis = load_or_generate_analysis(call_sid, force_refresh=True) if analysis_ready else None
    wav_path = resolve_recording_path(call_sid)

    current["analysisReady"] = analysis_ready
    current["recordingReady"] = recording_ready
    current["updatedAt"] = now_iso()
    CALL_STATUS_MAP[call_sid] = current
    persist_call_statuses()

    recording_base64 = None
    if recording_ready:
        import base64

        recording_base64 = base64.b64encode(wav_path.read_bytes()).decode("utf-8")

    record = read_call_log(call_sid) or {
        "callSid": call_sid,
        "agentId": current.get("agentId"),
        "userId": current.get("userId"),
        "userName": current.get("name") or "Customer",
        "language": current.get("language"),
        "startedAt": current.get("startedAt"),
        "endReason": current.get("status"),
        "dialogue": [],
        "customerContext": current.get("customerContext") or {},
    }
    payload = build_terminal_callback_payload(
        call_sid=call_sid,
        tracked=current,
        record=record,
        analysis=analysis,
        recording_base64=recording_base64,
    )

    sms_result: Optional[dict[str, Any]] = None
    dispatch_payload = payload.get("dispatchPayload")
    if isinstance(dispatch_payload, dict):
        dispatch_payload = await refine_disaster_dispatch_payload_with_llm(
            settings=settings,
            dispatch_payload=dispatch_payload,
            record=record,
        )
        payload["dispatchPayload"] = dispatch_payload
        payload["referenceId"] = dispatch_payload.get("reference_id") or payload.get("referenceId")
        current["referenceId"] = current.get("referenceId") or dispatch_payload.get("reference_id")
        sms_target = dispatch_payload.get("sms_target")
        if sms_target:
            sms_body = build_disaster_sms_body(dispatch_payload)
            sms_result = await send_sms_via_twilio(
                settings=settings,
                to_number=str(sms_target),
                from_number=current.get("inboundNumber") or settings.twilio_from_number,
                body=sms_body,
            )
            payload["sms"] = sms_result

    if dispatch_payload is not None or sms_result is not None or current.get("referenceId"):
        updated_record = dict(record)
        if current.get("referenceId"):
            updated_record["referenceId"] = current.get("referenceId")
        if dispatch_payload is not None:
            updated_record["dispatchPayload"] = dispatch_payload
        if sms_result is not None:
            updated_record["sms"] = sms_result
        write_call_log(call_sid, updated_record)
        analysis = load_or_generate_analysis(call_sid, force_refresh=True)
        payload["analysisSummary"] = (analysis or {}).get("summary")

    callback_url = current.get("callbackUrl")
    if not callback_url and isinstance(dispatch_payload, dict):
        callback_url = resolve_disaster_dispatch_callback_url(settings)
    if callback_url:
        await fire_callback(str(callback_url), payload)
    if isinstance(dispatch_payload, dict):
        actionabl_delivery = resolve_actionabl_callback_delivery(settings)
        if actionabl_delivery:
            await fire_callback(
                str(actionabl_delivery["url"]),
                build_actionabl_callback_payload(payload),
                headers=actionabl_delivery.get("headers"),
            )

    current["terminalProcessingCompleted"] = True
    current["updatedAt"] = now_iso()
    CALL_STATUS_MAP[call_sid] = current
    persist_call_statuses()


def resolve_call_options(
    *,
    settings: AppSettings,
    agent_id: Optional[str] = None,
    target_language_code: Optional[str] = None,
    opening_line: Optional[str] = None,
    customer_context: Optional[dict[str, Any]] = None,
) -> CallOptions:
    agent = resolve_runtime_agent(agent_id)
    resolved_language = resolve_preferred_language(agent, target_language_code, settings.target_language_code).strip()
    resolved_speaker = resolve_speaker(agent, settings.tts_speaker)
    wait_for_user_first_turn = agent_waits_for_caller(agent)
    caller_speech_warmup_line = (
        resolve_caller_speech_warmup_line(agent, language_code=resolved_language)
        if wait_for_user_first_turn
        else None
    )
    resolved_opening_line = None
    if not wait_for_user_first_turn:
        resolved_opening_line = (opening_line or "").strip() or render_opening_line(
            agent,
            language_code=resolved_language,
            customer_context=customer_context,
        )
    return CallOptions(
        agent_id=agent_id,
        speaker=resolved_speaker,
        target_language_code=resolved_language,
        opening_line=resolved_opening_line,
        customer_context=customer_context or {},
        wait_for_user_first_turn=wait_for_user_first_turn,
        caller_speech_warmup_line=caller_speech_warmup_line,
    )


def build_opening_instruction(call_options: CallOptions) -> str:
    if call_options.wait_for_user_first_turn:
        return (
            "Stay silent until the caller speaks first. "
            "After the caller's first real utterance, identify yourself once and ask whether they need election information or want to report a local issue. "
            "Do not waste the opening on dead air, auto-answer pickup, or a placeholder greeting."
        )

    agent = resolve_runtime_agent(call_options.agent_id)
    exact_opening_supported = call_options.target_language_code in {"en-IN", "hi-IN"}

    if call_options.opening_line:
        if agent and agent.get("id") == "debt-collection" and not has_real_debt_context(
            call_options.customer_context
        ):
            opener_rule = (
                "Your first spoken sentence must be exactly: "
                f"{call_options.opening_line} "
                if exact_opening_supported
                else (
                    f"Open naturally in {call_options.target_language_code}. "
                    "The meaning of your first spoken sentence should be: "
                    f"{call_options.opening_line} "
                )
            )
            return (
                "Start the outbound call now. "
                f"{opener_rule}"
                "After that, confirm you are speaking to the right person and ask if this is a good time to talk. "
                "Do not mention any balance, payment status, due date, loan type, or account issue because those facts were not provided."
            )
        opener_rule = (
            "Your first spoken sentence must be exactly: "
            f"{call_options.opening_line} "
            if exact_opening_supported
            else (
                f"Open naturally in {call_options.target_language_code}. "
                "The meaning of your first spoken sentence should be: "
                f"{call_options.opening_line} "
            )
        )
        return (
            "Start the outbound call now. "
            f"{opener_rule}"
            "After that, continue from the first unfinished workflow step for this job. "
            "Do not repeat your introduction once the caller has answered. "
            "Do not keep repeating the customer's name or honorifics in every sentence. "
            "Use the case file naturally, one fact at a time, and do not dump the whole scenario."
        )

    return (
        "Start the phone call now with a short greeting. "
        f"Default to {call_options.target_language_code} or natural Hinglish, "
        "and ask if this is a good time to talk."
    )


def resolve_initial_bot_action(call_options: CallOptions) -> InitialBotAction:
    if call_options.wait_for_user_first_turn:
        return InitialBotAction(mode="wait_for_user")
    if call_options.opening_line:
        return InitialBotAction(mode="direct_tts", payload=call_options.opening_line)
    return InitialBotAction(mode="llm_instruction", payload=build_opening_instruction(call_options))


async def wait_for_twilio_start(websocket: WebSocket) -> dict[str, Any]:
    while True:
        raw_message = await websocket.receive_text()
        payload = json.loads(raw_message)
        event = payload.get("event")

        if event == "connected":
            continue
        if event == "start":
            return payload
        if event == "stop":
            raise RuntimeError("Twilio sent stop before start.")

        logger.debug("Ignoring unexpected pre-start Twilio event: {}", event)


def build_stream_parameters(
    call_config_id: str,
    agent_id: Optional[str],
    *,
    user_id: Optional[str] = None,
    language: Optional[str] = None,
) -> dict[str, str]:
    params = {STREAM_CALL_CONFIG_PARAM: call_config_id}
    if agent_id:
        params["agentId"] = agent_id
    if user_id:
        params["userId"] = user_id
    if language:
        params["language"] = language
    return params


def call_options_from_start_event(start_event: dict[str, Any], settings: AppSettings) -> CallOptions:
    start_payload = start_event.get("start") or {}
    custom_params = start_payload.get("customParameters") or {}
    stored_config = get_call_config(custom_params.get(STREAM_CALL_CONFIG_PARAM)) or {}

    # VI's Streaming Object does not guarantee that the Twilio-style custom
    # parameters are present. For Prudent calls, the CTC initiate endpoint
    # stores the agent/user/language metadata against the VI callid. Recover
    # that metadata here so a stream can start without a callConfigId.
    call_sid = str(
        start_payload.get("callSid")
        or start_payload.get("call_id")
        or start_payload.get("callId")
        or ""
    ).strip()
    tracked = CALL_STATUS_MAP.get(call_sid, {}) if call_sid else {}

    agent_id = (
        stored_config.get("agent_id")
        or custom_params.get("agentId")
        or tracked.get("agentId")
    )
    user_id = (
        stored_config.get("user_id")
        or custom_params.get("userId")
        or tracked.get("userId")
    )
    requested_language = (
        stored_config.get("target_language_code")
        or custom_params.get("language")
        or tracked.get("language")
    )
    agent = resolve_runtime_agent(agent_id)
    user = get_user(agent, user_id) if agent and user_id else None
    customer_context = stored_config.get("customer_context")
    if not customer_context:
        customer_context = build_call_customer_context(
            agent=agent,
            user=user,
            name=stored_config.get("name") or tracked.get("name"),
            phone_number=stored_config.get("phone_number") or tracked.get("phoneNumber"),
            company=stored_config.get("company") or tracked.get("company"),
        )
    return resolve_call_options(
        settings=settings,
        agent_id=agent_id,
        target_language_code=requested_language,
        opening_line=stored_config.get("opening_line"),
        customer_context=customer_context or {},
    )


def build_call_config(
    *,
    settings: AppSettings,
    agent_id: Optional[str],
    user_id: Optional[str] = None,
    name: Optional[str],
    phone_number: Optional[str],
    company: Optional[str],
    target_language_code: Optional[str],
    opening_line: Optional[str],
) -> dict[str, Any]:
    agent = resolve_runtime_agent(agent_id)
    user = get_user(agent, user_id) if agent and user_id else None
    resolved_customer_context = build_call_customer_context(
        agent=agent,
        user=user,
        name=name,
        phone_number=phone_number,
        company=company,
    )
    call_options = resolve_call_options(
        settings=settings,
        agent_id=agent_id,
        target_language_code=target_language_code,
        opening_line=opening_line,
        customer_context=resolved_customer_context,
    )
    return {
        "agent_id": call_options.agent_id,
        "user_id": user_id,
        "name": name or (resolved_customer_context.get("name") if resolved_customer_context else None),
        "phone_number": phone_number or resolved_customer_context.get("phone_number"),
        "company": company or resolved_customer_context.get("company"),
        "speaker": call_options.speaker,
        "target_language_code": call_options.target_language_code,
        "opening_line": call_options.opening_line,
        "customer_context": call_options.customer_context,
        "wait_for_user_first_turn": call_options.wait_for_user_first_turn,
        "caller_speech_warmup_line": call_options.caller_speech_warmup_line,
    }


def build_transport(
    websocket: WebSocket,
    *,
    settings: AppSettings,
    stream_sid: str,
    call_sid: str,
    serializer: Any | None = None,
) -> FastAPIWebsocketTransport:
    if serializer is None:
        serializer = TwilioFrameSerializer(
            stream_sid=stream_sid,
            call_sid=call_sid,
            account_sid=settings.twilio_account_sid,
            auth_token=settings.twilio_auth_token,
        )

    return FastAPIWebsocketTransport(
        websocket=websocket,
        params=FastAPIWebsocketParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            audio_out_10ms_chunks=2,
            audio_in_filter=build_audio_in_filter(settings.audio_in_filter),
            add_wav_header=False,
            serializer=serializer,
        ),
    )


def _voice_lab_stream_ids() -> tuple[str, str]:
    token = secrets.token_hex(8)
    return f"VL{token}", f"MS{token}"


def _render_voice_lab_page() -> str:
    return r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Voice Lab</title>
  <style>
    :root { font-family: Arial, sans-serif; color-scheme: light; }
    body { margin: 0; background: #f6f7f9; color: #15171a; }
    main { max-width: 980px; margin: 0 auto; padding: 24px; }
    h1 { font-size: 24px; margin: 0 0 16px; }
    .bar, .panel { background: #fff; border: 1px solid #d9dde3; border-radius: 6px; padding: 16px; }
    .bar { display: grid; grid-template-columns: 2fr 1fr 1fr 1fr auto auto; gap: 10px; align-items: end; }
    label { display: grid; gap: 5px; font-size: 12px; font-weight: 700; color: #4b5563; }
    select, input, button { min-height: 38px; border: 1px solid #c6ccd5; border-radius: 5px; padding: 0 10px; font: inherit; }
    button { background: #172554; color: #fff; border-color: #172554; cursor: pointer; }
    button:disabled { opacity: .5; cursor: default; }
    .stop { background: #8a1f1f; border-color: #8a1f1f; }
    .grid { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-top: 16px; }
    pre { white-space: pre-wrap; word-break: break-word; margin: 0; max-height: 520px; overflow: auto; font-size: 13px; line-height: 1.45; }
    .status { margin: 12px 0; color: #374151; font-size: 14px; }
    @media (max-width: 820px) { .bar, .grid { grid-template-columns: 1fr; } }
  </style>
</head>
<body>
<main>
  <h1>Voice Lab</h1>
  <section class="bar">
    <label>Agent <select id="agent"></select></label>
    <label>Language
      <select id="language">
        <option value="dynamic">dynamic</option><option value="mr-IN">Marathi</option>
        <option value="hi-IN">Hindi</option><option value="en-IN">English</option>
        <option value="gu-IN">Gujarati</option><option value="ta-IN">Tamil</option>
        <option value="te-IN">Telugu</option>
      </select>
    </label>
    <label>Name <input id="name" value="Avnish Singh" /></label>
    <label>Phone <input id="phone" value="+910000000000" /></label>
    <button id="start">Start</button>
    <button id="stop" class="stop" disabled>Stop</button>
  </section>
  <div id="status" class="status">Idle</div>
  <section class="grid">
    <div class="panel"><pre id="events"></pre></div>
    <div class="panel"><pre id="transcript"></pre></div>
  </section>
</main>
<script>
const $ = id => document.getElementById(id);
let ws, micStream, audioCtx, sourceNode, processorNode, zeroGain, callSid, streamSid;
let seq = 1, chunk = 1, nextPlayTime = 0, pending = [];

function log(line) {
  $('events').textContent += `${new Date().toLocaleTimeString()} ${line}\n`;
  $('events').scrollTop = $('events').scrollHeight;
}

function b64(bytes) {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

function unb64(text) {
  const s = atob(text || '');
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

function linearToMulaw(x) {
  let sample = Math.max(-1, Math.min(1, x)) * 32767;
  let sign = sample < 0 ? 0x80 : 0;
  if (sample < 0) sample = -sample;
  sample = Math.min(32635, sample) + 0x84;
  let exponent = 7;
  for (let mask = 0x4000; (sample & mask) === 0 && exponent > 0; mask >>= 1) exponent--;
  const mantissa = (sample >> (exponent + 3)) & 0x0f;
  return (~(sign | (exponent << 4) | mantissa)) & 0xff;
}

function mulawToLinear(u) {
  u = (~u) & 0xff;
  const sign = u & 0x80, exponent = (u >> 4) & 7, mantissa = u & 15;
  let sample = (((mantissa << 3) + 0x84) << exponent) - 0x84;
  return (sign ? -sample : sample) / 32768;
}

function resample(input, fromRate, toRate) {
  const ratio = fromRate / toRate;
  const out = new Float32Array(Math.max(1, Math.floor(input.length / ratio)));
  for (let i = 0; i < out.length; i++) out[i] = input[Math.min(input.length - 1, Math.floor(i * ratio))];
  return out;
}

function sendAudio(samples) {
  pending.push(...samples);
  while (pending.length >= 160 && ws?.readyState === WebSocket.OPEN) {
    const bytes = new Uint8Array(160);
    for (let i = 0; i < 160; i++) bytes[i] = linearToMulaw(pending.shift());
    ws.send(JSON.stringify({
      event: 'media',
      sequenceNumber: String(seq++),
      streamSid,
      media: { track: 'inbound', chunk: String(chunk++), timestamp: String(chunk * 20), payload: b64(bytes) }
    }));
  }
}

function playPayload(payload) {
  const bytes = unb64(payload);
  const samples = new Float32Array(bytes.length);
  for (let i = 0; i < bytes.length; i++) samples[i] = mulawToLinear(bytes[i]);
  const buffer = audioCtx.createBuffer(1, samples.length, 8000);
  buffer.copyToChannel(samples, 0);
  const src = audioCtx.createBufferSource();
  src.buffer = buffer;
  src.connect(audioCtx.destination);
  const startAt = Math.max(nextPlayTime, audioCtx.currentTime + 0.02);
  src.start(startAt);
  nextPlayTime = startAt + buffer.duration;
}

async function loadAgents() {
  const data = await fetch('/prd/agents').then(r => r.json());
  $('agent').innerHTML = data.agents.map(a => `<option value="${a.id}">${a.name || a.id}</option>`).join('');
  if (data.agents.some(a => a.id === 'bmc-water-supply-reminder')) $('agent').value = 'bmc-water-supply-reminder';
}

async function start() {
  $('start').disabled = true;
  $('stop').disabled = false;
  $('events').textContent = '';
  $('transcript').textContent = '';
  $('status').textContent = 'Creating local voice session...';
  seq = 1; chunk = 1; pending = []; nextPlayTime = 0;

  const session = await fetch('/prd/debug/voice-lab/session', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ agentId: $('agent').value, language: $('language').value, name: $('name').value, phone: $('phone').value })
  }).then(r => r.json());
  if (!session.success) throw new Error(session.error || 'session failed');
  callSid = session.callSid;
  streamSid = session.streamSid;
  log(`callSid=${callSid}`);

  audioCtx = new AudioContext();
  await audioCtx.resume();
  micStream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
  sourceNode = audioCtx.createMediaStreamSource(micStream);
  processorNode = audioCtx.createScriptProcessor(4096, 1, 1);
  zeroGain = audioCtx.createGain();
  zeroGain.gain.value = 0;
  sourceNode.connect(processorNode);
  processorNode.connect(zeroGain);
  zeroGain.connect(audioCtx.destination);

  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${scheme}://${location.host}/prd/ws`);
  ws.onopen = () => {
    ws.send(JSON.stringify({ event: 'connected', protocol: 'Call', version: '1.0.0' }));
    ws.send(JSON.stringify({
      event: 'start',
      sequenceNumber: String(seq++),
      streamSid,
      start: {
        streamSid,
        callSid,
        accountSid: 'voice-lab',
        tracks: ['inbound'],
        mediaFormat: { encoding: 'audio/x-mulaw', sampleRate: 8000, channels: 1 },
        customParameters: session.streamParameters
      }
    }));
    processorNode.onaudioprocess = e => sendAudio(resample(e.inputBuffer.getChannelData(0), audioCtx.sampleRate, 8000));
    $('status').textContent = 'Connected. Speak now.';
    log('websocket open');
  };
  ws.onmessage = e => {
    const msg = JSON.parse(e.data);
    if (msg.event === 'media') playPayload(msg.media?.payload || '');
    if (msg.event === 'mark') log(`mark ${msg.mark?.name || ''}`);
  };
  ws.onclose = () => { log('websocket closed'); loadTranscript(); };
  ws.onerror = () => log('websocket error');
}

async function stop() {
  if (processorNode) processorNode.onaudioprocess = null;
  if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ event: 'stop', sequenceNumber: String(seq++), streamSid, stop: { accountSid: 'voice-lab', callSid } }));
  ws?.close();
  micStream?.getTracks().forEach(t => t.stop());
  $('start').disabled = false;
  $('stop').disabled = true;
  $('status').textContent = 'Stopped. Loading transcript...';
  setTimeout(loadTranscript, 1000);
}

async function loadTranscript() {
  if (!callSid) return;
  const res = await fetch(`/prd/debug/voice-lab/calls/${callSid}`);
  if (!res.ok) return;
  const data = await res.json();
  const lines = (data.dialogue || []).map(t => `${t.speaker || '?'} [${t.language || ''}]: ${t.text || ''}`);
  $('transcript').textContent = lines.join('\n\n') || '(no transcript yet)';
  $('status').textContent = `Saved ${data.dialogue?.length || 0} turns`;
}

$('start').onclick = () => start().catch(err => { log(err.message); $('status').textContent = err.message; $('start').disabled = false; $('stop').disabled = true; });
$('stop').onclick = stop;
loadAgents().catch(err => log(err.message));
</script>
</body>
</html>"""


def build_vad_analyzer(settings: AppSettings) -> VADAnalyzer:
    global _WARM_SILERO_SESSION
    params = _build_vad_params(settings)
    if _WARM_SILERO_SESSION is not None:
        return PrewarmedSileroVADAnalyzer(
            session=_WARM_SILERO_SESSION,
            sample_rate=8000,
            params=params,
        )
    return SileroVADAnalyzer(sample_rate=8000, params=params)


def build_user_turn_strategies(settings: AppSettings) -> UserTurnStrategies:
    return UserTurnStrategies(
        start=[
            BackchannelAwareMinWordsUserTurnStartStrategy(
                min_words=max(1, settings.interruption_min_words),
                use_interim=True,
                ignore_backchannels=settings.ignore_backchannels,
            )
        ],
        stop=[
            SpeechTimeoutUserTurnStopStrategy(
                user_speech_timeout=settings.user_speech_timeout,
            )
        ],
    )


def build_user_mute_strategies(settings: AppSettings, *, bot_speaks_first: bool) -> list[Any]:
    if not settings.mute_until_first_bot_complete or not bot_speaks_first:
        return []
    return [MuteUntilFirstBotCompleteUserMuteStrategy()]


def build_summary_llm(settings: AppSettings) -> Optional[GoogleLLMService]:
    if not settings.enable_live_summarization:
        return None

    summary_model = (settings.summary_llm_model or "").strip()
    if not summary_model:
        logger.warning("PRD live summarization requested without PRD_SUMMARY_LLM_MODEL; disabling it")
        return None

    if summary_model == settings.llm_model:
        logger.warning(
            "PRD live summarization model matches the primary live model ({}); disabling it to avoid latency spikes",
            summary_model,
        )
        return None

    return SharedClientGoogleLLMService(
        api_key=settings.google_api_key,
        settings=GoogleLLMService.Settings(
            model=summary_model,
            max_tokens=settings.summary_target_context_tokens,
            temperature=0.1,
        ),
    )


def build_assistant_aggregator_params(
    settings: AppSettings,
    *,
    summary_llm: Optional[GoogleLLMService],
) -> LLMAssistantAggregatorParams:
    if not settings.enable_live_summarization:
        return LLMAssistantAggregatorParams(enable_auto_context_summarization=False)

    if not summary_llm:
        logger.warning("PRD live summarization is enabled but no dedicated summary LLM is available; disabling it")
        return LLMAssistantAggregatorParams(enable_auto_context_summarization=False)

    return LLMAssistantAggregatorParams(
        enable_auto_context_summarization=True,
        auto_context_summarization_config=LLMAutoContextSummarizationConfig(
            max_context_tokens=settings.summary_max_context_tokens,
            max_unsummarized_messages=settings.summary_max_unsummarized_messages,
            summary_config=LLMContextSummaryConfig(
                target_context_tokens=settings.summary_target_context_tokens,
                min_messages_after_summary=settings.summary_min_messages_after,
                llm=summary_llm,
                summarization_timeout=settings.summary_timeout,
            ),
        ),
    )


async def prewarm_google_client(settings: AppSettings) -> None:
    started_at = time.perf_counter()
    client = _get_or_create_shared_google_client(settings.google_api_key)
    logger.info("Google Gemini client pre-warm initialized in {:.3f}s", time.perf_counter() - started_at)

    generation_started_at = time.perf_counter()
    try:
        await client.aio.models.generate_content(
            model=settings.llm_model,
            contents="Reply with only the word READY.",
            config=GenerateContentConfig(
                temperature=0,
                max_output_tokens=8,
            ),
        )
    except Exception as exc:
        logger.exception("Google Gemini generation pre-warm failed: {}", exc)
    else:
        logger.info(
            "Google Gemini generation pre-warm completed in {:.3f}s",
            time.perf_counter() - generation_started_at,
        )


async def prewarm_sarvam_connectivity(settings: AppSettings) -> None:
    started_at = time.perf_counter()
    try:
        client = AsyncSarvamAI(api_subscription_key=settings.sarvam_api_key)
        base_url = client._client_wrapper.get_environment().production  # type: ignore[attr-defined]
        parsed = urlparse(base_url)
        hostname = parsed.hostname

        if hostname:
            dns_started_at = time.perf_counter()
            await asyncio.to_thread(socket.getaddrinfo, hostname, 443)
            logger.info(
                "Sarvam DNS pre-warm resolved host={} in {:.3f}s",
                hostname,
                time.perf_counter() - dns_started_at,
            )
        else:
            logger.warning("Sarvam pre-warm could not determine hostname from base URL {}", base_url)

        stt_started_at = time.perf_counter()
        async with client.speech_to_text_streaming.connect(
            language_code="unknown",
            model=settings.stt_model,
            mode=settings.stt_mode,
            sample_rate="8000",
            vad_signals="false" if not settings.stt_vad_signals else "true",
            high_vad_sensitivity="true" if settings.stt_high_vad_sensitivity else "false",
            flush_signal="true",
        ):
            logger.info(
                "Sarvam STT websocket pre-warm connected in {:.3f}s",
                time.perf_counter() - stt_started_at,
            )

        tts_started_at = time.perf_counter()
        async with client.text_to_speech_streaming.connect(
            model=settings.tts_model,
        ):
            logger.info(
                "Sarvam TTS websocket pre-warm connected in {:.3f}s",
                time.perf_counter() - tts_started_at,
            )
    except Exception as exc:
        logger.exception("Sarvam connectivity pre-warm failed: {}", exc)
    else:
        logger.info(
            "Sarvam connectivity pre-warm completed in {:.3f}s",
            time.perf_counter() - started_at,
        )


class InstrumentedSarvamSTTService(SarvamSTTService):
    def __init__(
        self,
        *,
        api_key: str,
        model: Optional[str] = None,
        mode: Optional[str] = None,
        sample_rate: Optional[int] = None,
        input_audio_codec: str = "wav",
        params: Optional[Any] = None,
        settings: Optional[Any] = None,
        ttfs_p99_latency: Optional[float] = SARVAM_TTFS_P99,
        keepalive_timeout: Optional[float] = None,
        keepalive_interval: float = 5.0,
        health_recorder: Optional[Any] = None,
        **kwargs,
    ):
        # Mirror SarvamSTTService initialization, but defer AsyncSarvamAI client
        # construction until we actually need to connect.
        default_settings = self.Settings(
            model="saarika:v2.5",
            language=None,
            prompt=None,
            vad_signals=None,
            high_vad_sensitivity=None,
        )

        if model is not None:
            self._warn_init_param_moved_to_settings("model", "model")
            default_settings.model = model

        if params is not None:
            self._warn_init_param_moved_to_settings("params")
            if not settings:
                default_settings.language = params.language
                default_settings.prompt = params.prompt
                if params.mode is not None:
                    mode = params.mode
                default_settings.vad_signals = params.vad_signals
                default_settings.high_vad_sensitivity = params.high_vad_sensitivity

        if settings is not None:
            default_settings.apply_update(settings)

        resolved_model = default_settings.model
        if resolved_model not in MODEL_CONFIGS:
            allowed = ", ".join(sorted(MODEL_CONFIGS.keys()))
            raise ValueError(f"Unsupported model '{resolved_model}'. Allowed values: {allowed}.")

        self._config = MODEL_CONFIGS[resolved_model]

        if default_settings.prompt is not None and not self._config.supports_prompt:
            raise ValueError(f"Model '{resolved_model}' does not support prompt parameter.")
        if mode is not None and not self._config.supports_mode:
            raise ValueError(f"Model '{resolved_model}' does not support mode parameter.")
        if default_settings.language is not None and not self._config.supports_language:
            raise ValueError(
                f"Model '{resolved_model}' does not support language parameter (auto-detects language)."
            )

        if mode is None:
            mode = self._config.default_mode

        STTService.__init__(
            self,
            sample_rate=sample_rate,
            ttfs_p99_latency=ttfs_p99_latency,
            keepalive_timeout=keepalive_timeout,
            keepalive_interval=keepalive_interval,
            settings=default_settings,
            **kwargs,
        )

        self._api_key = api_key
        self._mode = mode
        self._input_audio_codec = input_audio_codec
        self._sdk_headers = sdk_headers()
        self._sarvam_client = None
        self._sarvam_client_lock = asyncio.Lock()
        self._websocket_context = None
        self._socket_client = None
        self._receive_task = None
        self._health_recorder = health_recorder

        if default_settings.vad_signals:
            self._register_event_handler("on_speech_started")
            self._register_event_handler("on_speech_stopped")
            self._register_event_handler("on_utterance_end")

        logger.info("Sarvam STT initialized with lazy client setup and SDK headers: {}", self._sdk_headers)

    def attach_health_recorder(self, recorder: Any) -> None:
        self._health_recorder = recorder

    def _build_sarvam_client(self) -> AsyncSarvamAI:
        return AsyncSarvamAI(api_subscription_key=self._api_key, headers=self._sdk_headers)

    async def _ensure_sarvam_client_ready(self, *, offload: bool = False) -> None:
        if self._sarvam_client is not None:
            return

        async with self._sarvam_client_lock:
            if self._sarvam_client is not None:
                return

            if offload:
                self._sarvam_client = await asyncio.to_thread(self._build_sarvam_client)
            else:
                self._sarvam_client = self._build_sarvam_client()

    async def _connect(self):
        started_at = time.perf_counter()
        connect_kwargs: dict[str, Any] = {}
        endpoint_name = (
            "speech_to_text_translate_streaming" if self._config.use_translate_endpoint else "speech_to_text_streaming"
        )

        logger.info(
            "Sarvam STT connect starting: model={} mode={} sample_rate={} input_audio_codec={} endpoint={} sdk_headers={}",
            self._settings.model,
            self._mode,
            self.sample_rate,
            self._input_audio_codec,
            endpoint_name,
            self._sdk_headers,
        )

        try:
            await self._ensure_sarvam_client_ready()
            connect_kwargs = {
                "model": self._settings.model,
                "sample_rate": str(self.sample_rate),
            }

            if not self._settings.vad_signals:
                connect_kwargs["flush_signal"] = "true"

            if self._settings.vad_signals is not None:
                connect_kwargs["vad_signals"] = "true" if self._settings.vad_signals else "false"
            if self._settings.high_vad_sensitivity is not None:
                connect_kwargs["high_vad_sensitivity"] = (
                    "true" if self._settings.high_vad_sensitivity else "false"
                )

            language_string = self._get_language_string()
            if language_string is not None:
                connect_kwargs["language_code"] = language_string

            if self._config.supports_mode and self._mode is not None:
                connect_kwargs["mode"] = self._mode

            if self._settings.prompt is not None and self._config.supports_prompt:
                connect_kwargs["prompt"] = self._settings.prompt

            logger.info(
                "Sarvam STT connect kwargs resolved: endpoint={} kwargs={}",
                endpoint_name,
                connect_kwargs,
            )

            def _connect_with_sdk_headers(connect_fn, **kwargs):
                request_options = {"additional_headers": self._sdk_headers}
                attempts = [kwargs]
                if "prompt" in kwargs:
                    attempts.append({k: v for k, v in kwargs.items() if k != "prompt"})

                last_type_error = None
                for attempt_kwargs in attempts:
                    try:
                        logger.debug(
                            "Sarvam STT connect attempt via request_options: endpoint={} kwargs={} request_options={}",
                            endpoint_name,
                            attempt_kwargs,
                            request_options,
                        )
                        return connect_fn(
                            **attempt_kwargs,
                            request_options=request_options,
                        )
                    except TypeError as exc:
                        last_type_error = exc
                        logger.debug(
                            "Sarvam STT connect request_options TypeError: endpoint={} type={} repr={}",
                            endpoint_name,
                            type(exc).__name__,
                            repr(exc),
                        )
                    try:
                        logger.debug(
                            "Sarvam STT connect fallback attempt without request_options: endpoint={} kwargs={}",
                            endpoint_name,
                            attempt_kwargs,
                        )
                        return connect_fn(**attempt_kwargs)
                    except TypeError as exc:
                        last_type_error = exc
                        logger.debug(
                            "Sarvam STT connect fallback TypeError: endpoint={} type={} repr={}",
                            endpoint_name,
                            type(exc).__name__,
                            repr(exc),
                        )

                if last_type_error is not None:
                    raise last_type_error
                return connect_fn(**kwargs)

            if self._config.use_translate_endpoint:
                self._websocket_context = _connect_with_sdk_headers(
                    self._sarvam_client.speech_to_text_translate_streaming.connect,
                    **connect_kwargs,
                )
            else:
                self._websocket_context = _connect_with_sdk_headers(
                    self._sarvam_client.speech_to_text_streaming.connect,
                    **connect_kwargs,
                )

            self._socket_client = await self._websocket_context.__aenter__()

            if self._settings.prompt is not None and self._config.supports_prompt:
                prompt_setter = getattr(self._socket_client, "set_prompt", None)
                if callable(prompt_setter):
                    await prompt_setter(self._settings.prompt)

            def _message_handler(message):
                self.create_task(self._handle_message(message))

            self._socket_client.on(EventType.MESSAGE, _message_handler)
            self._receive_task = self.create_task(self._receive_task_handler())
            self._create_keepalive_task()

            elapsed = time.perf_counter() - started_at
            logger.info(
                "Sarvam STT connected successfully in {:.3f}s: endpoint={} kwargs={}",
                elapsed,
                endpoint_name,
                connect_kwargs,
            )
            if self._health_recorder:
                self._health_recorder.add_health(
                    "stt_connected",
                    elapsedMs=int(elapsed * 1000),
                    endpoint=endpoint_name,
                    model=self._settings.model,
                    mode=self._mode,
                    sampleRate=self.sample_rate,
                )
        except ApiError as exc:
            self._socket_client = None
            self._websocket_context = None
            elapsed = time.perf_counter() - started_at
            logger.error(
                "Sarvam STT API error after {:.3f}s: endpoint={} kwargs={} error_type={} error_repr={} traceback=\n{}",
                elapsed,
                endpoint_name,
                connect_kwargs,
                type(exc).__name__,
                repr(exc),
                traceback.format_exc(),
            )
            await self.push_error(error_msg=f"Sarvam API error: {exc}", exception=exc)
            if self._health_recorder:
                self._health_recorder.add_error(
                    "sarvam_stt",
                    stage="connect",
                    elapsedMs=int(elapsed * 1000),
                    errorType=type(exc).__name__,
                    error=repr(exc),
                )
        except Exception as exc:
            self._socket_client = None
            self._websocket_context = None
            elapsed = time.perf_counter() - started_at
            logger.error(
                "Sarvam STT connect failed after {:.3f}s: endpoint={} kwargs={} error_type={} error_repr={} traceback=\n{}",
                elapsed,
                endpoint_name,
                connect_kwargs,
                type(exc).__name__,
                repr(exc),
                traceback.format_exc(),
            )
            await self.push_error(error_msg=f"Failed to connect to Sarvam: {exc}", exception=exc)
            if self._health_recorder:
                self._health_recorder.add_error(
                    "sarvam_stt",
                    stage="connect",
                    elapsedMs=int(elapsed * 1000),
                    errorType=type(exc).__name__,
                    error=repr(exc),
                )


class DeferredStartSarvamSTTService(InstrumentedSarvamSTTService):
    def __init__(self, *, defer_start: bool = False, **kwargs):
        super().__init__(**kwargs)
        self._defer_start = defer_start
        self._activated = not defer_start
        self._activation_lock = asyncio.Lock()
        self._prepare_client_task = None
        if defer_start:
            self._muted = True

    async def start(self, frame):
        if not self._defer_start:
            await super().start(frame)
            return

        await STTService.start(self, frame)
        self._muted = True
        logger.info("Deferring Sarvam STT connection until after the initial opener")
        self._kickoff_prepare_client_task()

    def _kickoff_prepare_client_task(self) -> None:
        if self._prepare_client_task or self._sarvam_client is not None:
            return
        self._prepare_client_task = self.create_task(
            self._prepare_client_while_opener_runs(),
            name="deferred_sarvam_stt_prepare_client",
        )

    async def _prepare_client_while_opener_runs(self) -> None:
        started_at = time.perf_counter()
        try:
            await self._ensure_sarvam_client_ready(offload=True)
        except Exception:
            logger.exception("Deferred Sarvam STT client pre-initialization failed")
        else:
            logger.debug(
                "Deferred Sarvam STT client prepared in {:.3f}s while opener was speaking",
                time.perf_counter() - started_at,
            )

    async def _await_prepare_client_task(self) -> None:
        task = self._prepare_client_task
        if not task:
            return
        try:
            await task
        finally:
            self._prepare_client_task = None

    async def activate_after_greeting(self) -> None:
        if self._activated:
            self._muted = False
            return

        async with self._activation_lock:
            if self._activated:
                self._muted = False
                return

            await self._await_prepare_client_task()
            started_at = time.perf_counter()
            await self._connect()
            if self._socket_client:
                self._activated = True
                self._muted = False
                elapsed = time.perf_counter() - started_at
                logger.info(
                    "Deferred Sarvam STT activated in {:.3f}s after the initial opener",
                    elapsed,
                )
                if self._health_recorder:
                    self._health_recorder.add_health(
                        "stt_activated_after_greeting",
                        elapsedMs=int(elapsed * 1000),
                    )
            else:
                logger.warning("Deferred Sarvam STT activation did not establish a socket client")
                if self._health_recorder:
                    self._health_recorder.add_warning("stt_activation_failed")

    async def stop(self, frame):
        if self._prepare_client_task:
            await self.cancel_task(self._prepare_client_task)
            self._prepare_client_task = None
        await super().stop(frame)

    async def cancel(self, frame):
        if self._prepare_client_task:
            await self.cancel_task(self._prepare_client_task)
            self._prepare_client_task = None
        await super().cancel(frame)


class DeferredStartSarvamTTSService(SarvamTTSService):
    def __init__(
        self,
        *,
        connect_timeout_s: float = SARVAM_TTS_OPEN_TIMEOUT_SECONDS,
        connect_retry_count: int = SARVAM_TTS_CONNECT_RETRY_COUNT,
        connect_retry_delay_s: float = SARVAM_TTS_CONNECT_RETRY_DELAY_SECONDS,
        health_recorder: Optional[Any] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._connect_timeout_s = connect_timeout_s
        self._connect_retry_count = max(1, connect_retry_count)
        self._connect_retry_delay_s = max(0.0, connect_retry_delay_s)
        self._connect_lock = asyncio.Lock()
        self._last_connect_error: Optional[Exception] = None
        self._health_recorder = health_recorder
        self._sarvam_tts_audio_chunks = 0

    def attach_health_recorder(self, recorder: Any) -> None:
        self._health_recorder = recorder

    async def _send_text(self, text: str):
        health_recorder = getattr(self, "_health_recorder", None)
        started_at = time.perf_counter()
        try:
            await super()._send_text(text)
        except Exception as exc:
            if health_recorder:
                health_recorder.add_error(
                    "sarvam_tts",
                    stage="send_text",
                    textChars=len(str(text or "")),
                    error=repr(exc),
                )
            raise
        if health_recorder:
            health_recorder.add_health(
                "sarvam_tts_send_text",
                textChars=len(str(text or "")),
                websocketReady=self._is_websocket_ready(),
                elapsedMs=int((time.perf_counter() - started_at) * 1000),
                textPreview=str(text or "")[:160],
            )

    async def flush_audio(self, context_id: Optional[str] = None):
        health_recorder = getattr(self, "_health_recorder", None)
        started_at = time.perf_counter()
        try:
            if self._websocket:
                msg = {"type": "flush"}
                await self._websocket.send(json.dumps(msg))
        except Exception as exc:
            if health_recorder:
                health_recorder.add_error(
                    "sarvam_tts",
                    stage="flush",
                    contextId=context_id,
                    error=repr(exc),
                )
            await self.push_error(error_msg=f"Error sending flush to Sarvam: {exc}", exception=exc)
            return
        if health_recorder:
            health_recorder.add_health(
                "sarvam_tts_flush",
                contextId=context_id,
                websocketReady=self._is_websocket_ready(),
                elapsedMs=int((time.perf_counter() - started_at) * 1000),
            )

    async def start(self, frame):
        await TTSService.start(self, frame)
        # Sarvam expects the sample rate as a string, but we intentionally
        # avoid the eager websocket connect here and let run_tts connect on demand.
        self._speech_sample_rate = str(self.sample_rate)

    async def _update_settings(self, delta):
        changed = await TTSService._update_settings(self, delta)
        if changed and self._websocket:
            await self._send_config()
        return changed

    def _is_websocket_ready(self) -> bool:
        return bool(self._websocket and self._websocket.state is State.OPEN)

    async def _connect_websocket(self):
        if self._is_websocket_ready():
            return

        ws_additional_headers = {
            "api-subscription-key": self._api_key,
            **sdk_headers(),
        }
        started_at = time.perf_counter()

        try:
            self._websocket = await websocket_connect(
                self._websocket_url,
                additional_headers=ws_additional_headers,
                open_timeout=self._connect_timeout_s,
            )
            self._last_connect_error = None
            logger.debug(
                "Connected to Sarvam TTS Websocket in {:.3f}s",
                time.perf_counter() - started_at,
            )
            await self._send_config()
            await self._call_event_handler("on_connected")
        except Exception as exc:
            self._websocket = None
            self._last_connect_error = exc
            await self._call_event_handler("on_connection_error", f"{exc}")
            raise

    async def _connect(self):
        health_recorder = getattr(self, "_health_recorder", None)
        if self._is_websocket_ready():
            return

        async with self._connect_lock:
            if self._is_websocket_ready():
                return

            last_error: Optional[Exception] = None

            for attempt in range(1, self._connect_retry_count + 1):
                attempt_started_at = time.perf_counter()

                try:
                    await super()._connect()
                except Exception as exc:
                    last_error = exc

                if self._is_websocket_ready():
                    elapsed = time.perf_counter() - attempt_started_at
                    logger.info(
                        "Sarvam TTS websocket ready on attempt {}/{} in {:.3f}s",
                        attempt,
                        self._connect_retry_count,
                        elapsed,
                    )
                    if health_recorder:
                        health_recorder.add_health(
                            "tts_connected",
                            attempt=attempt,
                            elapsedMs=int(elapsed * 1000),
                        )
                    return

                last_error = last_error or self._last_connect_error or RuntimeError(
                    "websocket did not reach OPEN state"
                )
                logger.warning(
                    "Sarvam TTS connect attempt {}/{} failed after {:.3f}s: {}",
                    attempt,
                    self._connect_retry_count,
                    time.perf_counter() - attempt_started_at,
                    last_error,
                )
                await self._disconnect()
                if attempt < self._connect_retry_count:
                    await asyncio.sleep(self._connect_retry_delay_s)

            error_msg = f"Error connecting to Sarvam TTS Websocket: {last_error}"
            if health_recorder:
                health_recorder.add_error(
                    "sarvam_tts",
                    stage="connect",
                    attempts=self._connect_retry_count,
                    error=repr(last_error),
                )
            if last_error is not None:
                await self.push_error(error_msg=error_msg, exception=last_error)
                raise RuntimeError(error_msg) from last_error
            await self.push_error(error_msg=error_msg)
            raise RuntimeError(error_msg)

    async def _receive_messages(self):
        health_recorder = getattr(self, "_health_recorder", None)
        async for message in self._get_websocket():
            if not isinstance(message, str):
                continue

            msg = json.loads(message)
            msg_type = msg.get("type")
            context_id = self.get_active_audio_context_id()
            if msg_type == "audio":
                await self.stop_ttfb_metrics()
                audio = base64.b64decode(msg["data"]["audio"])
                self._sarvam_tts_audio_chunks = getattr(self, "_sarvam_tts_audio_chunks", 0) + 1
                if health_recorder:
                    health_recorder.add_health(
                        "sarvam_tts_audio_chunk",
                        chunkIndex=self._sarvam_tts_audio_chunks,
                        bytes=len(audio),
                        sampleRate=self.sample_rate,
                        contextId=context_id,
                    )
                frame = TTSAudioRawFrame(audio, self.sample_rate, 1, context_id=context_id)
                await self.append_to_audio_context(context_id, frame)
            elif msg_type == "error":
                error_msg = str(((msg.get("data") or {}).get("message")) or msg)
                if health_recorder:
                    health_recorder.add_error(
                        "sarvam_tts",
                        stage="receive_error",
                        contextId=context_id,
                        error=error_msg,
                    )
                await self.push_error(error_msg=f"TTS Error: {error_msg}")
                if "too long" in error_msg.lower() or "timeout" in error_msg.lower():
                    logger.warning("Connection timeout detected, service may need restart")
                await self.append_to_audio_context(
                    context_id, ErrorFrame(error=f"TTS Error: {error_msg}")
                )
            elif health_recorder:
                health_recorder.add_health(
                    "sarvam_tts_message",
                    messageType=msg_type,
                    contextId=context_id,
                )

    async def prepare_for_first_tts(self, *, call_sid: str) -> bool:
        started_at = time.perf_counter()
        health_recorder = getattr(self, "_health_recorder", None)
        try:
            await self._connect()
            logger.info(
                "Sarvam TTS prepared in {:.3f}s before the initial opener for call_sid={}",
                time.perf_counter() - started_at,
                call_sid,
            )
            if health_recorder:
                health_recorder.add_health(
                    "tts_prepared_for_opener",
                    elapsedMs=int((time.perf_counter() - started_at) * 1000),
                )
            return True
        except Exception as exc:
            logger.error(
                "Sarvam TTS unavailable before opener for call_sid={} after {:.3f}s: {}",
                call_sid,
                time.perf_counter() - started_at,
                exc,
            )
            if health_recorder:
                health_recorder.add_error(
                    "sarvam_tts",
                    stage="prepare_for_opener",
                    elapsedMs=int((time.perf_counter() - started_at) * 1000),
                    error=repr(exc),
                )
            return False


def build_sarvam_tts_settings(call_options: CallOptions, settings: AppSettings):
    requested_kwargs: dict[str, Any] = {
        "model": settings.tts_model,
        "voice": map_speaker_to_v4(call_options.speaker) if is_bulbul_v4(settings.tts_model) else call_options.speaker,
        "language": call_options.target_language_code,
        "enable_preprocessing": True,
        "max_chunk_length": 150,
        "min_buffer_size": 50,
        "output_audio_codec": "linear16",
        "output_audio_bitrate": "128k",
        # Keep telephony playback at neutral pace for better 8 kHz intelligibility.
        "pace": TELEPHONY_TTS_PACE,
        **({"pitch": 0.0, "loudness": 1.0} if is_bulbul_v4(settings.tts_model) else {"temperature": 0.6}),
    }
    supported_keys = set(inspect.signature(SarvamTTSService.Settings).parameters.keys())
    filtered_kwargs = {key: value for key, value in requested_kwargs.items() if key in supported_keys}
    skipped = sorted(set(requested_kwargs.keys()) - set(filtered_kwargs.keys()))
    if skipped:
        logger.debug(
            "Skipping unsupported Sarvam TTS settings for installed Pipecat build: {}",
            ", ".join(skipped),
        )
    return SarvamTTSService.Settings(**filtered_kwargs)


async def prewarm_transport_stack(settings: AppSettings) -> None:
    started_at = time.perf_counter()
    selected_filter = settings.audio_in_filter or "off"

    try:
        audio_filter = build_audio_in_filter(settings.audio_in_filter)
        if audio_filter is not None:
            start = getattr(audio_filter, "start", None)
            stop = getattr(audio_filter, "stop", None)
            if callable(start):
                await start(8000)
            if callable(stop):
                await stop()
            logger.info(
                "Transport/filter pre-warm completed for filter={} in {:.3f}s",
                selected_filter,
                time.perf_counter() - started_at,
            )
        else:
            logger.info(
                "Transport/filter pre-warm skipped for filter={} in {:.3f}s",
                selected_filter,
                time.perf_counter() - started_at,
            )
    except Exception:
        logger.exception("Failed to pre-warm transport/filter stack for filter={}", selected_filter)


def build_pipeline(
    *,
    websocket: WebSocket,
    settings: AppSettings,
    call_sid: str,
    stream_sid: str,
    call_options: CallOptions,
    recorder: CallRecorder,
    serializer: Any | None = None,
) -> tuple[PipelineTask, FastAPIWebsocketTransport, LLMContext]:
    pipeline_started_at = time.perf_counter()

    def _log_step(step_name: str, step_started_at: float) -> None:
        logger.debug(
            "PRD pipeline step {} completed in {:.3f}s",
            step_name,
            time.perf_counter() - step_started_at,
        )

    step_started_at = time.perf_counter()
    transport = build_transport(
        websocket,
        settings=settings,
        stream_sid=stream_sid,
        call_sid=call_sid,
        serializer=serializer,
    )
    _log_step("transport", step_started_at)

    step_started_at = time.perf_counter()
    system_prompt = build_agent_system_prompt(
        agent=resolve_runtime_agent(call_options.agent_id),
        customer_context=call_options.customer_context,
        language_code=call_options.target_language_code,
        fallback_system_prompt=settings.system_prompt,
    )
    _log_step("system_prompt", step_started_at)

    step_started_at = time.perf_counter()
    bot_speaks_first = not call_options.wait_for_user_first_turn
    defer_initial_stt = bool(call_options.opening_line) and bot_speaks_first
    stt = DeferredStartSarvamSTTService(
        api_key=settings.sarvam_api_key,
        mode=settings.stt_mode,
        sample_rate=8000,
        defer_start=defer_initial_stt,
        settings=SarvamSTTService.Settings(
            model=settings.stt_model,
            vad_signals=settings.stt_vad_signals,
            high_vad_sensitivity=settings.stt_high_vad_sensitivity,
        ),
    )
    _log_step("stt_service", step_started_at)

    step_started_at = time.perf_counter()
    llm = SharedClientGoogleLLMService(
        api_key=settings.google_api_key,
        settings=GoogleLLMService.Settings(
            model=settings.llm_model,
            system_instruction=system_prompt,
            max_tokens=settings.llm_max_output_tokens,
            temperature=settings.llm_temperature,
        ),
    )
    summary_llm = build_summary_llm(settings)
    _log_step("llm_services", step_started_at)

    step_started_at = time.perf_counter()
    tts = DeferredStartSarvamTTSService(
        api_key=settings.sarvam_api_key,
        text_aggregation_mode=TextAggregationMode.SENTENCE,
        sample_rate=8000,
        settings=build_sarvam_tts_settings(call_options, settings),
    )
    _log_step("tts_service", step_started_at)
    stt.attach_health_recorder(recorder)
    tts.attach_health_recorder(recorder)
    recorder.add_health(
        "pipeline_services_configured",
        transport="websocket",
        sttModel=settings.stt_model,
        ttsModel=settings.tts_model,
        llmModel=settings.llm_model,
        deferInitialStt=defer_initial_stt,
    )

    step_started_at = time.perf_counter()
    
    language_lock_state = LanguageLockState()
    
    reply_language_router = DynamicSarvamReplyLanguageProcessor(
        tts_service=tts,
        default_language_code=call_options.target_language_code,
        language_lock_state=language_lock_state,
        tts_model=settings.tts_model,
        debug_recorder=recorder,
    )
    call_end_state = PendingCallEndState()
    assistant_call_control = AssistantEndCallTagProcessor(
        state=call_end_state,
        default_transfer_number=settings.prudent_forwarding_agent_number,
    )
    initial_transcript_guard = InitialGreetingTranscriptionGuard(
        enabled=settings.mute_until_first_bot_complete and bot_speaks_first,
        on_release=stt.activate_after_greeting if defer_initial_stt else None,
    )
    caller_speech_warmup = CallerSpeechWarmupProcessor(
        enabled=call_options.wait_for_user_first_turn,
        warmup_text=call_options.caller_speech_warmup_line,
        tts_service=tts,
        call_sid=call_sid,
    )
    user_audio_tap = AudioTapProcessor(recorder=recorder, capture_input=True)
    post_stt_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_stt")
    user_transcript_tap = UserTranscriptTapProcessor(
        recorder=recorder,
        default_language=call_options.target_language_code,
    )
    reply_language_instruction = ReplyLanguageInstructionProcessor(
        language_getter=lambda: reply_language_router.current_language_code,
        language_lock_state=language_lock_state,
        debug_recorder=recorder,
    )
    pre_llm_debug = FrameDebugTraceProcessor(recorder=recorder, label="pre_llm")
    
    language_lock_detector = LanguageLockDetectorProcessor(
        language_lock_state=language_lock_state,
        dynamic_language_processor=reply_language_router,
        debug_recorder=recorder,
    )
    post_llm_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_llm")
    post_tts_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_tts", include_audio=True)
    agent_audio_tap = AudioTapProcessor(recorder=recorder, capture_output=True)
    assistant_transcript = AssistantTranscriptTapProcessor(
        recorder=recorder,
        language_getter=lambda: reply_language_router.current_language_code,
    )
    call_end_controller = None
    if settings.dialer_provider == "twilio":
        call_end_controller = CallEndAfterSpeechProcessor(
            state=call_end_state,
            call_sid=call_sid,
            twilio_account_sid=settings.twilio_account_sid,
            twilio_auth_token=settings.twilio_auth_token,
        )
    elif settings.dialer_provider == "prudent" or (serializer is not None and serializer.__class__.__name__ == "PrudentStreamingFrameSerializer"):
        call_end_controller = PrudentCallControlAfterSpeechProcessor(
            state=call_end_state,
            call_sid=call_sid,
            stream_sid=stream_sid,
            websocket=websocket,
            serializer=serializer,
            recorder=recorder,
            default_agent_number=settings.prudent_forwarding_agent_number,
        )
    _log_step("processors", step_started_at)

    step_started_at = time.perf_counter()
    context = LLMContext()
    context_pair = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=build_user_turn_strategies(settings),
            user_turn_stop_timeout=settings.user_turn_stop_timeout,
            user_mute_strategies=build_user_mute_strategies(
                settings,
                bot_speaks_first=bot_speaks_first,
            ),
            vad_analyzer=build_vad_analyzer(settings),
        ),
        assistant_params=build_assistant_aggregator_params(settings, summary_llm=summary_llm),
    )
    _log_step("context_pair", step_started_at)

    step_started_at = time.perf_counter()
    pipeline = Pipeline(
        [
            transport.input(),
            user_audio_tap,
            stt,
            post_stt_debug,
            initial_transcript_guard,
            caller_speech_warmup,
            language_lock_detector,
            reply_language_router,
            user_transcript_tap,
            reply_language_instruction,
            pre_llm_debug,
            context_pair.user(),
            llm,
            post_llm_debug,
            assistant_call_control,
            tts,
            post_tts_debug,
            agent_audio_tap,
            transport.output(),
            assistant_transcript,
            *([call_end_controller] if call_end_controller is not None else []),
            context_pair.assistant(),
        ]
    )
    _log_step("pipeline", step_started_at)

    step_started_at = time.perf_counter()
    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            allow_interruptions=True,
            audio_in_sample_rate=8000,
            audio_out_sample_rate=8000,
            enable_metrics=True,
            enable_usage_metrics=True,
        ),
    )
    _log_step("pipeline_task", step_started_at)
    caller_speech_warmup.attach_task(task)
    if call_end_controller is not None and hasattr(call_end_controller, "attach_task"):
        call_end_controller.attach_task(task)
    logger.info(
        "PRD pipeline built for call_sid={} in {:.3f}s",
        call_sid,
        time.perf_counter() - pipeline_started_at,
    )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_, __):
        logger.info(
            "{} PRD stream connected for call_sid={} agent_id={} stt_vad_signals={} stt_high_vad_sensitivity={} vad_start={} vad_stop={} interrupt_min_words={} ignore_backchannels={} user_speech_timeout={} mute_until_first_bot_complete={} audio_in_filter={} live_summarization={} summary_model={}",
            settings.dialer_provider,
            call_sid,
            call_options.agent_id or "generic",
            settings.stt_vad_signals,
            settings.stt_high_vad_sensitivity,
            settings.vad_start_secs,
            settings.vad_stop_secs,
            settings.interruption_min_words,
            settings.ignore_backchannels,
            settings.user_speech_timeout,
            settings.mute_until_first_bot_complete,
            settings.audio_in_filter or "off",
            settings.enable_live_summarization,
            settings.summary_llm_model or "off",
        )
        initial_action = resolve_initial_bot_action(call_options)
        if initial_action.mode == "wait_for_user":
            logger.info(
                "Holding initial bot turn for call_sid={} until caller speech is detected",
                call_sid,
            )
            return

        if initial_action.mode == "direct_tts":
            tts_ready = await tts.prepare_for_first_tts(call_sid=call_sid)
            if not tts_ready:
                logger.error(
                    "Closing Twilio stream for call_sid={} because Sarvam TTS was unavailable for the opener",
                    call_sid,
                )
                try:
                    await websocket.close(code=1011)
                except Exception:
                    pass
                await task.cancel()
                return
            await task.queue_frames(
                [
                    TTSSpeakFrame(
                        text=initial_action.payload or "",
                        append_to_context=True,
                    )
                ]
            )
            logger.info(
                "Queued direct TTS opener for call_sid={} without waiting on LLM: {}",
                call_sid,
                initial_action.payload or "",
            )
        else:
            context.add_message(
                {
                    "role": "user",
                    "content": initial_action.payload or build_opening_instruction(call_options),
                }
            )
            await task.queue_frames([LLMRunFrame()])

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_, __):
        logger.info("PRD stream disconnected for call_sid={}", call_sid)
        await task.cancel()

    return task, transport, context


app = FastAPI(title="Feat Systems PRD Pipecat Voice Agent")
_APP_CORS_ALLOWED_ORIGINS = _cors_allowed_origins()
app.add_middleware(
    CORSMiddleware,
    allow_origins=_APP_CORS_ALLOWED_ORIGINS,
    allow_credentials="*" not in _APP_CORS_ALLOWED_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
)

router = APIRouter(prefix="/prd", tags=["prd-voice"])
agents_router = APIRouter(prefix="/api/agents", tags=["agents"])
twilio_router = APIRouter(prefix="/api/twilio", tags=["twilio"])
a1routes_router = APIRouter(prefix="/api/a1routes", tags=["a1routes"])
prudent_router = APIRouter(prefix="/api/prudent", tags=["prudent"])
analysis_router = APIRouter(prefix="/api/analysis", tags=["analysis"])


_livekit_worker_manager = LiveKitWorkerManager(repo_dir=Path(__file__).parent)


async def warm_silero_model() -> None:
    global _WARM_SILERO_SESSION
    settings = get_settings()
    ensure_runtime_dirs()
    load_persisted_call_statuses()
    try:
        warmed_analyzer = SileroVADAnalyzer(sample_rate=8000, params=_build_vad_params(settings))
        _WARM_SILERO_SESSION = warmed_analyzer._model.session
        logger.info("Silero VAD pre-warmed for PRD voice service.")
    except Exception:
        logger.exception("Failed to pre-warm Silero VAD.")
    try:
        await prewarm_google_client(settings)
    except Exception:
        logger.exception("Failed to pre-warm Google Gemini client.")
    try:
        await prewarm_transport_stack(settings)
    except Exception:
        logger.exception("Failed to pre-warm transport/filter stack.")
    try:
        await prewarm_sarvam_connectivity(settings)
    except Exception:
        logger.exception("Failed to pre-warm Sarvam connectivity.")


@app.on_event("startup")
async def app_startup() -> None:
    await warm_silero_model()
    if active_dialer_name() == "livekit" and not _env_bool("PRD_DISABLE_EMBEDDED_LIVEKIT_WORKER", False):
        logger.info("DIALER_PROVIDER=livekit: starting embedded LiveKit agent worker")
        await _livekit_worker_manager.start()


@app.on_event("shutdown")
async def app_shutdown() -> None:
    await _livekit_worker_manager.stop()


@app.exception_handler(RequestValidationError)
async def request_validation_exception_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    errors = exc.errors()
    if any(error.get("type") == "json_invalid" for error in errors):
        return JSONResponse({"error": "Invalid JSON body"}, status_code=400)
    return JSONResponse({"error": "Invalid request body"}, status_code=400)


@app.middleware("http")
async def log_http_requests(request: Request, call_next):
    started_at = time.perf_counter()
    path = request.url.path
    method = request.method
    client_host = request.client.host if request.client else "unknown"

    if path != "/health":
        logger.info("HTTP request started method={} path={} client={}", method, path, client_host)

    try:
        response = await call_next(request)
    except Exception:
        logger.exception(
            "HTTP request failed method={} path={} client={} elapsed={:.3f}s",
            method,
            path,
            client_host,
            time.perf_counter() - started_at,
        )
        raise

    elapsed = time.perf_counter() - started_at
    if path != "/health" or response.status_code >= 500:
        logger.info(
            "HTTP request completed method={} path={} client={} status={} elapsed={:.3f}s",
            method,
            path,
            client_host,
            response.status_code,
            elapsed,
        )

    return response


@app.get("/health")
async def root_health() -> JSONResponse:
    return JSONResponse({"status": "ok", "uptime": time.monotonic() - APP_STARTED_AT})


@router.get("/health")
async def health() -> JSONResponse:
    settings = get_settings()
    return JSONResponse(
        {
            "ok": True,
            "service": "prd-pipecat",
            "public_base_url_configured": bool(settings.public_base_url),
            "agent_count": len(runtime_agents()),
            "models": {
                "stt": settings.stt_model,
                "llm": settings.llm_model,
                "tts": settings.tts_model,
            },
        }
    )


@router.get("/agents")
async def list_agents() -> JSONResponse:
    return JSONResponse({"agents": [strip_agent_for_summary(agent) for agent in runtime_agents()]})


@router.get("/agents/{agent_id}")
async def agent_detail(agent_id: str) -> JSONResponse:
    agent = resolve_runtime_agent(agent_id)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Unknown PRD agent: {agent_id}")

    return JSONResponse({"agent": strip_agent_for_detail(agent)})


@router.get("/debug/voice-lab", response_model=None)
async def voice_lab_page() -> HTMLResponse:
    return HTMLResponse(content=_render_voice_lab_page())


@router.post("/debug/voice-lab/session")
async def create_voice_lab_session(payload: VoiceLabSessionRequest) -> JSONResponse:
    settings = get_settings()
    agent = resolve_runtime_agent(payload.agentId)
    if not agent:
        return JSONResponse({"success": False, "error": f"Unknown agent: {payload.agentId}"}, status_code=404)

    try:
        call_config = build_call_config(
            settings=settings,
            agent_id=payload.agentId,
            user_id=None,
            name=payload.name,
            phone_number=payload.phone,
            company=payload.company or agent.get("companyName"),
            target_language_code=payload.language,
            opening_line=None,
        )
    except ValueError as exc:
        return JSONResponse({"success": False, "error": str(exc)}, status_code=400)

    call_config_id = register_call_config(call_config)
    call_sid, stream_sid = _voice_lab_stream_ids()
    CALL_STATUS_MAP[call_sid] = {
        "status": "queued",
        "agentId": call_config.get("agent_id"),
        "language": call_config.get("target_language_code"),
        "name": call_config.get("name"),
        "phoneNumber": call_config.get("phone_number"),
        "provider": "voice-lab",
        "startedAt": now_iso(),
        "updatedAt": now_iso(),
    }
    persist_call_statuses()
    return JSONResponse(
        {
            "success": True,
            "callSid": call_sid,
            "streamSid": stream_sid,
            "streamParameters": build_stream_parameters(
                call_config_id,
                call_config.get("agent_id"),
                language=call_config.get("target_language_code"),
            ),
        }
    )


@router.get("/debug/voice-lab/calls/{call_sid}")
async def voice_lab_call_detail(call_sid: str) -> JSONResponse:
    record = read_call_log(call_sid)
    if not record:
        return JSONResponse({"error": "Call log not ready", "callSid": call_sid}, status_code=404)
    return JSONResponse(record)


@router.api_route("/incoming-call", methods=["GET", "POST"])
async def incoming_call(
    request: Request,
    call_config_id: Optional[str] = Query(default=None, alias="callConfigId"),
    agent_id: Optional[str] = Query(default=None, alias="agentId"),
    name: Optional[str] = None,
    company: Optional[str] = None,
    target_language_code: Optional[str] = Query(default=None, alias="targetLanguageCode"),
    opening_line: Optional[str] = Query(default=None, alias="openingLine"),
) -> HTMLResponse:
    settings = get_settings()
    if not settings.public_base_url:
        raise HTTPException(status_code=500, detail="PRD_PUBLIC_BASE_URL is not configured.")

    stored_config = get_call_config(call_config_id)
    if stored_config:
        resolved_call_config_id = call_config_id
        resolved_agent_id = stored_config.get("agent_id")
    else:
        twilio_params = await _read_twilio_voice_request_params(request)
        try:
            call_config = build_inbound_call_config(
                settings=settings,
                agent_id=agent_id,
                name=name,
                company=company,
                target_language_code=target_language_code,
                opening_line=opening_line,
                twilio_params=twilio_params,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        resolved_call_config_id = register_call_config(call_config)
        resolved_agent_id = call_config.get("agent_id")

    response = VoiceResponse()
    connect = Connect()
    stream = Stream(url=build_websocket_url(settings.public_base_url, "/prd/ws"))

    for name, value in build_stream_parameters(
        resolved_call_config_id,
        resolved_agent_id,
        language=stored_config.get("target_language_code") if stored_config else target_language_code,
    ).items():
        stream.parameter(name=name, value=value)

    connect.append(stream)
    response.append(connect)

    logger.info(
        "Generated PRD TwiML for {} {} agent_id={}",
        request.method,
        request.url.path,
        resolved_agent_id or "generic",
    )
    return HTMLResponse(content=str(response), media_type="application/xml")


@router.get("/debug/disaster-dispatch", response_model=None)
async def get_disaster_dispatch_debug(
    request: Request,
    format: Optional[str] = Query(default=None),
) -> Any:
    store = _load_disaster_debug_store()
    settings = get_settings()
    wants_json = str(format or "").strip().lower() == "json" or "application/json" in str(
        request.headers.get("accept") or ""
    ).lower()
    view = _build_disaster_debug_store_view(store, settings=settings, include_recording=wants_json)
    if wants_json:
        return JSONResponse(view)
    return HTMLResponse(content=_render_disaster_debug_page())


@router.get("/debug/disaster-dispatch/data")
async def get_disaster_dispatch_debug_data(
    includeRecording: bool = Query(default=False),
    callSid: Optional[str] = Query(default=None),
) -> JSONResponse:
    store = _load_disaster_debug_store()
    settings = get_settings()
    if callSid:
        entry = _find_disaster_debug_entry(store, callSid)
        if not entry:
            raise HTTPException(status_code=404, detail=f"No disaster dispatch payload found for callSid={callSid}")
        return JSONResponse(
            _build_disaster_debug_call_view(
                entry,
                settings=settings,
                include_recording=bool(includeRecording),
            )
        )
    return JSONResponse(
        _build_disaster_debug_store_view(
            store,
            settings=settings,
            include_recording=bool(includeRecording),
        )
    )


@router.get("/debug/disaster-dispatch/schema")
async def get_disaster_dispatch_schema() -> JSONResponse:
    return JSONResponse(
        {
            "schemaVersion": DISASTER_CALLBACK_SCHEMA_VERSION,
            "finalCallbackPayload": build_disaster_terminal_callback_schema(),
            "dispatchPayload": build_disaster_dispatch_payload_schema(),
            "llmExtractionPayload": _disaster_dispatch_response_schema(),
        }
    )


@router.get("/debug/disaster-dispatch/calls/{call_sid}")
async def get_disaster_dispatch_debug_call(
    call_sid: str,
    includeRecording: bool = Query(default=False),
) -> JSONResponse:
    store = _load_disaster_debug_store()
    settings = get_settings()
    entry = _find_disaster_debug_entry(store, call_sid)
    if not entry:
        raise HTTPException(status_code=404, detail=f"No disaster dispatch payload found for callSid={call_sid}")
    return JSONResponse(
        _build_disaster_debug_call_view(
            entry,
            settings=settings,
            include_recording=bool(includeRecording),
        )
    )


@router.post("/debug/disaster-dispatch")
async def post_disaster_dispatch_debug(request: Request) -> JSONResponse:
    payload, error = await read_json_object(request)
    if error:
        return error

    store = _load_disaster_debug_store()
    history = list(store.get("history") or [])
    entry = {
        "receivedAt": now_iso(),
        "referenceId": (payload or {}).get("referenceId")
        or ((payload or {}).get("dispatchPayload") or {}).get("reference_id"),
        "callSid": (payload or {}).get("callSid"),
        "payload": payload or {},
    }
    history.insert(0, entry)
    trimmed_history = history[:20]
    updated_store = {
        "updatedAt": entry["receivedAt"],
        "totalReceived": int(store.get("totalReceived") or 0) + 1,
        "lastPayload": entry["payload"],
        "history": trimmed_history,
    }
    _write_disaster_debug_store(updated_store)
    return JSONResponse(
        {
            "success": True,
            "receivedAt": entry["receivedAt"],
            "totalReceived": updated_store["totalReceived"],
            "referenceId": entry["referenceId"],
            "callSid": entry["callSid"],
        }
    )


@router.post("/outbound-call")
async def outbound_call(payload: OutboundCallRequest) -> JSONResponse:
    settings = get_settings()

    phone_number = payload.resolved_phone_number()
    if not phone_number:
        raise HTTPException(status_code=400, detail="phone_number is required.")

    agent_reference = payload.resolved_agent_reference()
    agent = resolve_runtime_agent(agent_reference)
    if not agent:
        raise HTTPException(status_code=404, detail=f"Unknown PRD agent: {agent_reference}")

    if settings.dialer_provider == "livekit":
        from_number = payload.from_number or settings.livekit_from_number
    elif settings.dialer_provider == "prudent":
        from_number = payload.from_number or settings.prudent_cli or settings.prudent_dni
    else:
        from_number = payload.from_number or settings.twilio_from_number
    if not from_number:
        raise HTTPException(
            status_code=400,
            detail="Provide from_number in the request or set the active provider's from-number env var.",
        )

    call_config = build_call_config(
        settings=settings,
        agent_id=agent.get("id"),
        user_id=None,
        name=payload.name,
        phone_number=phone_number,
        company=payload.company,
        target_language_code=payload.language,
        opening_line=None,
    )

    if settings.dialer_provider == "livekit":
        if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
            raise HTTPException(
                status_code=500,
                detail="Set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET in .env",
            )
        if not settings.livekit_outbound_trunk_id:
            raise HTTPException(
                status_code=500,
                detail="LIVEKIT_OUTBOUND_TRUNK_ID is not configured.",
            )

        try:
            import uuid as _uuid

            call_id = str(_uuid.uuid4())
            room_name = f"outbound-{call_id[:8]}"
            participant_identity = f"caller-{call_id[:8]}"
            room_metadata = json.dumps(
                {
                    "callSid": call_id,
                    "agentId": call_config.get("agent_id"),
                    "call_direction": "outbound",
                    "participantIdentity": participant_identity,
                    "opening_line": call_config.get("opening_line") or "",
                    "customer_context": call_config.get("customer_context") or {},
                }
            )

            CALL_STATUS_MAP[call_id] = {
                "status": "dialing",
                "agentId": call_config.get("agent_id"),
                "phoneNumber": phone_number,
                "language": call_config.get("target_language_code"),
                "name": payload.name,
                "roomName": room_name,
                "participantIdentity": participant_identity,
                "startedAt": now_iso(),
                "updatedAt": now_iso(),
                "provider": "livekit",
            }
            persist_call_statuses()

            try:
                livekit_result = await place_livekit_outbound_call(
                    livekit_url=settings.livekit_url,
                    livekit_api_key=settings.livekit_api_key,
                    livekit_api_secret=settings.livekit_api_secret,
                    sip_trunk_id=settings.livekit_outbound_trunk_id,
                    sip_call_to=phone_number,
                    sip_number=from_number,
                    room_name=room_name,
                    room_metadata=room_metadata,
                    call_id=call_id,
                    participant_identity=participant_identity,
                    participant_name=payload.name or "Customer",
                    ringing_timeout_seconds=settings.livekit_ringing_timeout_seconds,
                    log_label="LiveKit outbound",
                    agent_name=settings.livekit_agent_name,
                )
            except LiveKitOutboundStepError as livekit_exc:
                error_details = livekit_sip_error_details(livekit_exc.original)
                failed_status = "failed_dispatch" if livekit_exc.phase == "dispatch" else "failed"
                CALL_STATUS_MAP[call_id].update(
                    {"status": failed_status, "failureReason": error_details, "updatedAt": now_iso()}
                )
                persist_call_statuses()
                raise HTTPException(status_code=502, detail=error_details)

            participant_identity = livekit_result.participant_identity
            CALL_STATUS_MAP[call_id].update(
                {
                    "status": "answered",
                    "participantIdentity": participant_identity,
                    "updatedAt": now_iso(),
                }
            )
            persist_call_statuses()
            logger.info(
                "Started answered LiveKit outbound call sid={} to={} agent_id={} room={} total={:.3f}s",
                call_id,
                phone_number,
                call_config.get("agent_id") or "generic",
                room_name,
                livekit_result.total_elapsed_seconds,
            )
            return JSONResponse(
                {
                    "call_sid": call_id,
                    "room_name": room_name,
                    "participant_identity": participant_identity,
                    "status": "answered",
                    "name": payload.name,
                    "phone_number": phone_number,
                    "from": from_number,
                    "company": payload.company,
                    "language": payload.language,
                    "agent": strip_agent_for_summary(agent),
                    "dialer": "livekit",
                }
            )
        except ImportError:
            raise HTTPException(status_code=500, detail="Install livekit-api and livekit-agents.")
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("LiveKit outbound call failed: {}", exc)
            raise HTTPException(status_code=500, detail=str(exc))

    if settings.dialer_provider == "prudent":
        prudent_req = PrudentInitiateRequest(
            name=payload.name,
            phone=phone_number,
            company=payload.company,
            cli=str(from_number),
            apartyno=str(from_number),
            reference_id=f"prd-outbound-{int(time.time() * 1000)}",
            agentId=agent.get("id"),
            language=payload.language,
        )
        if settings.prudent_call_mode == "obd":
            return await initiate_prudent_obd(
                payload=prudent_req,
                settings=settings,
                cli=str(from_number),
                phone=phone_number,
                resolved_agent_id=agent.get("id"),
                requested_language=payload.language or settings.target_language_code,
                call_config=call_config,
            )
        else:
            client = get_prudent_client(settings)
            result = await client.initiate_call(
                cli=str(from_number),
                apartyno=str(from_number),
                bpartyno=phone_number,
                reference_id=prudent_req.reference_id,
            )
            provider_message = result.get("message") if isinstance(result, dict) else None
            call_id = provider_message.get("callid") if isinstance(provider_message, dict) else None
            call_id_str = str(call_id or prudent_req.reference_id)
            CALL_STATUS_MAP[call_id_str] = {
                "status": "dialing",
                "phoneNumber": phone_number,
                "name": payload.name,
                "company": payload.company,
                "apartyno": str(from_number),
                "bpartyno": phone_number,
                "cli": str(from_number),
                "referenceId": prudent_req.reference_id,
                "provider": "prudent",
                "dialer": "prudent",
                "startedAt": now_iso(),
                "updatedAt": now_iso(),
                "agentId": agent.get("id"),
                "language": payload.language or settings.target_language_code,
                "customerContext": call_config.get("customer_context") or {},
                "callConfig": call_config,
            }
            persist_call_statuses()
            return JSONResponse(
                {
                    "call_sid": call_id_str,
                    "status": "dialing" if call_id else "accepted",
                    "provider": "prudent",
                    "dialer": "prudent",
                    "name": payload.name,
                    "phone_number": phone_number,
                    "from": str(from_number),
                    "company": payload.company,
                    "language": payload.language,
                    "agent": strip_agent_for_summary(agent),
                }
            )

    if not settings.public_base_url:
        raise HTTPException(status_code=500, detail="PRD_PUBLIC_BASE_URL is not configured.")

    call_config_id = register_call_config(call_config)
    query_string = urlencode({STREAM_CALL_CONFIG_PARAM: call_config_id})
    twiml_url = build_http_url(settings.public_base_url, f"/prd/incoming-call?{query_string}")

    if not settings.twilio_account_sid or not settings.twilio_auth_token:
        raise HTTPException(status_code=500, detail="Twilio environment variables are not configured.")

    client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
    call = client.calls.create(
        to=phone_number,
        from_=from_number,
        url=twiml_url,
    )

    logger.info(
        "Started PRD outbound call sid={} to={} agent_id={}",
        call.sid,
        phone_number,
        call_config.get("agent_id") or "generic",
    )
    return JSONResponse(
        {
            "call_sid": call.sid,
            "status": call.status,
            "name": payload.name,
            "phone_number": phone_number,
            "from": from_number,
            "company": payload.company,
            "language": payload.language,
            "agent": strip_agent_for_summary(agent),
            "twiml_url": twiml_url,
        }
    )


async def run_twilio_websocket_flow(websocket: WebSocket) -> None:
    settings = get_settings()
    flow_started_at = time.perf_counter()
    await websocket.accept()
    recorder: Optional[CallRecorder] = None
    call_sid: Optional[str] = None

    try:
        step_started_at = time.perf_counter()
        start_event = await wait_for_twilio_start(websocket)
        logger.info("Twilio start event received in {:.3f}s", time.perf_counter() - step_started_at)
        start_payload = start_event.get("start") or {}
        call_sid = start_payload.get("callSid")
        stream_sid = start_payload.get("streamSid") or start_event.get("streamSid")

        if not call_sid or not stream_sid:
            raise RuntimeError("Twilio start event did not include callSid/streamSid.")

        step_started_at = time.perf_counter()
        call_options = call_options_from_start_event(start_event, settings)
        logger.debug(
            "Resolved call options for call_sid={} in {:.3f}s",
            call_sid,
            time.perf_counter() - step_started_at,
        )
        custom_params = start_payload.get("customParameters") or {}
        tracked = CALL_STATUS_MAP.get(call_sid, {})
        tracked.update(
            {
                "status": "in-progress",
                "agentId": tracked.get("agentId") or call_options.agent_id,
                "userId": tracked.get("userId") or custom_params.get("userId"),
                "language": tracked.get("language") or call_options.target_language_code,
                "phoneNumber": tracked.get("phoneNumber")
                or call_options.customer_context.get("phone_number")
                or call_options.customer_context.get("phone"),
                "name": tracked.get("name") or call_options.customer_context.get("name"),
                "inboundNumber": tracked.get("inboundNumber") or call_options.customer_context.get("helpline_number"),
                "customerContext": tracked.get("customerContext") or call_options.customer_context,
                "startedAt": tracked.get("startedAt") or now_iso(),
                "updatedAt": now_iso(),
            }
        )
        if is_disaster_helpline_agent(tracked.get("agentId")) and not tracked.get("referenceId"):
            tracked["referenceId"] = build_reference_id(call_sid, started_at=tracked.get("startedAt"))
        CALL_STATUS_MAP[call_sid] = tracked
        step_started_at = time.perf_counter()
        persist_call_statuses()
        logger.debug(
            "Persisted in-progress call status for call_sid={} in {:.3f}s",
            call_sid,
            time.perf_counter() - step_started_at,
        )

        agent = resolve_runtime_agent(call_options.agent_id)
        customer_name = str(call_options.customer_context.get("name") or "Customer")
        step_started_at = time.perf_counter()
        recorder = CallRecorder(
            call_sid=call_sid,
            agent_id=call_options.agent_id,
            user_id=tracked.get("userId"),
            agent_name=str((agent or {}).get("personaName") or (agent or {}).get("name") or "Agent"),
            user_name=customer_name,
            language=call_options.target_language_code,
            customer_context=call_options.customer_context,
            reference_id=tracked.get("referenceId"),
        )
        logger.debug(
            "Initialized recorder for call_sid={} in {:.3f}s",
            call_sid,
            time.perf_counter() - step_started_at,
        )
        step_started_at = time.perf_counter()
        task, _, _ = build_pipeline(
            websocket=websocket,
            settings=settings,
            call_sid=call_sid,
            stream_sid=stream_sid,
            call_options=call_options,
            recorder=recorder,
        )
        logger.info(
            "PRD call setup completed for call_sid={} in {:.3f}s total_flow_elapsed={:.3f}s",
            call_sid,
            time.perf_counter() - step_started_at,
            time.perf_counter() - flow_started_at,
        )

        runner = PipelineRunner(handle_sigint=False, force_gc=True)
        await runner.run(task)
    except Exception as exc:
        logger.exception("PRD websocket flow failed: {}", exc)
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        if recorder and call_sid:
            tracked = CALL_STATUS_MAP.get(call_sid, {})
            current_status = str(tracked.get("status") or "").lower()
            end_reason = current_status if current_status in TERMINAL_STATUSES else "completed"
            record = recorder.finalize(end_reason=end_reason)
            load_or_generate_analysis(call_sid)
            tracked["analysisReady"] = resolve_call_log_path(call_sid).exists()
            tracked["recordingReady"] = bool(record.get("recordingReady"))
            tracked["updatedAt"] = now_iso()
            if not tracked.get("status"):
                tracked["status"] = end_reason
            CALL_STATUS_MAP[call_sid] = tracked
            persist_call_statuses()


@router.websocket("/prudent/ws")
async def prudent_websocket_handler(websocket: WebSocket) -> None:
    """VI CPaaS bidirectional streaming endpoint."""
    settings = get_settings()
    flow_started_at = time.perf_counter()
    await websocket.accept()
    logger.info("VI websocket connection accepted path={} client={}", websocket.url.path, websocket.client.host if websocket.client else "unknown")
    recorder: Optional[CallRecorder] = None
    call_sid: Optional[str] = None
    matched_tracking_key: Optional[str] = None

    try:
        start_event = await wait_for_prudent_start(websocket)
        start_payload = start_event.get("start") or {}
        call_sid = str(start_payload.get("callSid"))
        stream_sid = str(start_payload.get("streamSid"))
        vi_start = start_payload.get("vi") or {}

        logger.info(
            "VI streaming start received call_id={} room_id={} cli={} dni={} elapsed={:.3f}s",
            call_sid,
            stream_sid,
            vi_start.get("cli"),
            vi_start.get("dni"),
            time.perf_counter() - flow_started_at,
        )

        call_options = call_options_from_start_event(start_event, settings)
        tracked = CALL_STATUS_MAP.get(call_sid, {})
        
        logger.info("VI start_event raw payload: {}", start_event)
        
        ws_path = websocket.url.path.lower()
        ws_query = dict(websocket.query_params)
        custom_params = (
            start_payload.get("customParameters")
            or vi_start.get("custom_parameters")
            or vi_start.get("custom_params")
            or {}
        )
        if not isinstance(custom_params, dict):
            custom_params = {}

        # Is this explicitly flagged or routed as OBD (Outbound)?
        is_explicit_obd = (
            "obd" in ws_path
            or "outbound" in ws_path
            or ws_query.get("type", "").lower() in {"obd", "outbound"}
            or ws_query.get("mode", "").lower() in {"obd", "outbound"}
            or str(custom_params.get("type") or "").lower() in {"obd", "outbound"}
            or str(custom_params.get("mode") or "").lower() in {"obd", "outbound"}
        )

        # Is this explicitly flagged or routed as IBD (Inbound)?
        is_explicit_ibd = (
            "ibd" in ws_path
            or "inbound" in ws_path
            or ws_query.get("type", "").lower() in {"ibd", "inbound"}
            or ws_query.get("mode", "").lower() in {"ibd", "inbound"}
            or ws_query.get("service", "").lower() in {"ibd", "inbound"}
            or str(custom_params.get("type") or "").lower() in {"ibd", "inbound"}
            or str(custom_params.get("service") or "").lower() in {"ibd", "inbound"}
            or str(custom_params.get("flow_type") or "").lower() in {"ibd", "inbound"}
            or str(custom_params.get("direction") or "").lower() == "inbound"
        )

        tracked_campaign = None
        # Only attempt OBD matching if NOT explicitly IBD
        if not is_explicit_ibd and not tracked.get("agentId"):
            campaign_id = stream_sid.split("_")[-1] if stream_sid and "_" in stream_sid else ""

            # Find candidate scheduled or dialing OBD records, sorted newest first
            scheduled_obd_entries = [
                (k, v) for k, v in CALL_STATUS_MAP.items()
                if v.get("mode") == "obd" and v.get("status") in {"scheduled", "dialing"}
            ]
            scheduled_obd_entries.sort(
                key=lambda item: str(item[1].get("updatedAt") or item[1].get("startedAt") or ""),
                reverse=True,
            )

            # 1. Search for stored OBD record matching exact campaignId
            if campaign_id:
                for k, stored_record in scheduled_obd_entries:
                    if str(stored_record.get("campaignId")) == str(campaign_id):
                        tracked_campaign = stored_record
                        matched_tracking_key = k
                        break

            # 2. If campaignId matching fails, try matching by customer MSISDN
            if not tracked_campaign:
                cli_candidate = str(vi_start.get("cli") or "").strip()
                dni_candidate = str(vi_start.get("dni") or "").strip()
                candidates = [c for c in (cli_candidate, dni_candidate) if c]
                for k, stored_record in scheduled_obd_entries:
                    prov_msisdn = str(stored_record.get("providerMsisdn") or "").strip()
                    rec_phone = str(stored_record.get("phoneNumber") or "").strip()
                    for cand in candidates:
                        if cand and (
                            cand == prov_msisdn
                            or prov_msisdn.endswith(cand)
                            or cand.endswith(prov_msisdn)
                            or (rec_phone and (rec_phone.endswith(cand) or cand.endswith(rec_phone)))
                        ):
                            tracked_campaign = stored_record
                            matched_tracking_key = k
                            break
                    if tracked_campaign:
                        break

            # 3. Only if explicitly OBD path/flag and still not matched, fall back to recent scheduled OBD campaign
            if not tracked_campaign and is_explicit_obd and scheduled_obd_entries:
                matched_tracking_key, tracked_campaign = scheduled_obd_entries[0]

            logger.info(
                "Parsed campaign_id: {}, found in CALL_STATUS_MAP: {}, matched_key: {}",
                campaign_id,
                bool(tracked_campaign),
                matched_tracking_key,
            )
            if tracked_campaign:
                tracked = dict(tracked_campaign)
                if matched_tracking_key and matched_tracking_key in CALL_STATUS_MAP:
                    CALL_STATUS_MAP[matched_tracking_key]["status"] = "in-progress"
                    CALL_STATUS_MAP[matched_tracking_key]["callSid"] = call_sid
                    CALL_STATUS_MAP[matched_tracking_key]["updatedAt"] = now_iso()

        # If call is not associated with an outbound campaign, treat it as an INBOUND (IBD) call
        if not tracked_campaign and (
            is_explicit_ibd
            or not tracked.get("agentId")
            or (
                bool(vi_start.get("dni"))
                and any(
                    str(vi_start.get("dni")).strip() == allowed_dni.strip()
                    for allowed_dni in f"{settings.prudent_ibd_dni or ''},{settings.prudent_dni or ''}".split(",")
                    if allowed_dni.strip()
                )
            )
        ):
            caller_phone = str(vi_start.get("cli") or "").strip()
            helpline_number = str(
                vi_start.get("dni")
                or settings.prudent_ibd_dni
                or settings.prudent_dni
                or ""
            ).strip()

            ibd_agent_id = (
                custom_params.get("agent_id")
                or custom_params.get("agentId")
                or ws_query.get("agent_id")
                or ws_query.get("agentId")
                or settings.prudent_ibd_agent_id
                or DEFAULT_INBOUND_AGENT_ID
            )
            # Resolve language, company, and opening: keep None if not explicitly overridden
            # so build_inbound_call_config naturally respects the agent's native catalog & persona defaults
            ibd_language = (
                custom_params.get("language")
                or ws_query.get("language")
                or settings.prudent_ibd_language
                or None
            )
            ibd_company = (
                custom_params.get("company")
                or ws_query.get("company")
                or settings.prudent_ibd_company
                or None
            )
            ibd_opening_line = (
                custom_params.get("opening_line")
                or custom_params.get("openingLine")
                or ws_query.get("opening_line")
                or settings.prudent_ibd_opening_line
                or None
            )

            logger.info(
                "VI CPaaS: Handling as INBOUND (IBD) call call_id={} caller={} helpline={} agent={} language_override={}",
                call_sid,
                caller_phone,
                helpline_number,
                ibd_agent_id,
                ibd_language,
            )

            inbound_config = build_inbound_call_config(
                settings=settings,
                agent_id=ibd_agent_id,
                name=None,
                company=ibd_company,
                target_language_code=ibd_language,
                opening_line=ibd_opening_line,
                twilio_params={"From": caller_phone, "To": helpline_number, "CallSid": call_sid},
            )

            resolved_opening = inbound_config.get("opening_line")
            resolved_lang = inbound_config.get("target_language_code") or ibd_language or "hi-IN"
            resolved_comp = inbound_config.get("company") or ibd_company or "BMC"
            if not resolved_opening:
                profile = get_agent_profile(ibd_agent_id) if ibd_agent_id else None
                if profile and profile.opening_templates:
                    resolved_opening = (
                        profile.opening_templates.get(resolved_lang)
                        or profile.opening_templates.get("mr-IN")
                        or profile.opening_templates.get("hi-IN")
                        or profile.opening_templates.get("en-IN")
                    )
                if not resolved_opening:
                    if resolved_lang.startswith("mr"):
                        resolved_opening = f"नमस्कार! {resolved_comp} हेल्पलाईनमध्ये आपले स्वागत आहे. सांगा मी आपली काय मदत करू शकतो?"
                    elif resolved_lang.startswith("hi"):
                        resolved_opening = f"नमस्ते! {resolved_comp} हेल्पलाइन में आपका स्वागत है। बताइए मैं आपकी क्या सहायता कर सकता हूँ?"
                    else:
                        resolved_opening = f"Hello! Welcome to {resolved_comp} helpline. How can I help you today?"
                inbound_config["opening_line"] = resolved_opening

            logger.info(
                "VI CPaaS: Final resolved inbound config call_id={} agent={} lang={} opening={}",
                call_sid,
                ibd_agent_id,
                resolved_lang,
                resolved_opening,
            )

            tracked = {
                "callSid": call_sid,
                "agentId": inbound_config.get("agent_id") or ibd_agent_id,
                "language": resolved_lang,
                "phoneNumber": caller_phone,
                "callerNumber": caller_phone,
                "name": "Citizen",
                "mode": "ibd",
                "direction": "inbound",
                "inboundNumber": helpline_number,
                "company": resolved_comp,
                "openingLine": resolved_opening,
                "customerContext": inbound_config.get("customer_context") or {},
                "startedAt": now_iso(),
            }

        final_agent_id = tracked.get("agentId") or call_options.agent_id
        logger.info("Resolved final agentId for call_sid {}: {}", call_sid, final_agent_id)

        tracked.update({
            "status": "in-progress",
            "agentId": tracked.get("agentId") or call_options.agent_id,
            "language": tracked.get("language") or call_options.target_language_code,
            "phoneNumber": tracked.get("phoneNumber") or call_options.customer_context.get("phone_number") or call_options.customer_context.get("phone"),
            "name": tracked.get("name") or call_options.customer_context.get("name"),
            "startedAt": tracked.get("startedAt") or now_iso(),
            "updatedAt": now_iso(),
            "provider": "prudent",
            "prudentRoomId": stream_sid,
            "prudentDni": vi_start.get("dni"),
        })
        CALL_STATUS_MAP[call_sid] = tracked
        persist_call_statuses()

        tracked_call_config = tracked.get("callConfig") if isinstance(tracked.get("callConfig"), dict) else {}
        stored_opening_line = (
            tracked.get("openingLine")
            or tracked.get("opening_line")
            or tracked_call_config.get("opening_line")
            or None
        )
        if stored_opening_line and "this is Agent." in stored_opening_line:
            stored_opening_line = None

        resolved_agent_id = tracked.get("agentId") or call_options.agent_id
        resolved_language = tracked.get("language") or call_options.target_language_code
        resolved_customer_context = tracked.get("customerContext") or call_options.customer_context

        original_speaker = call_options.speaker
        call_options = resolve_call_options(
            settings=settings,
            agent_id=resolved_agent_id,
            target_language_code=resolved_language,
            opening_line=stored_opening_line,
            customer_context=resolved_customer_context,
        )
        import dataclasses
        if original_speaker and not resolved_agent_id:
            call_options = dataclasses.replace(call_options, speaker=original_speaker)

        is_obd = (tracked.get("mode") == "obd") or is_explicit_obd
        if is_obd:
            # Outbound calls must start speaking the persona opening line immediately upon connection
            call_options = dataclasses.replace(
                call_options,
                wait_for_user_first_turn=False,
            )
        elif tracked.get("mode") == "ibd":
            ibd_opener = tracked.get("openingLine") or call_options.opening_line
            call_options = dataclasses.replace(
                call_options,
                wait_for_user_first_turn=False,
                opening_line=ibd_opener,
            )

        logger.info(
            "Resolved call_options for call_sid={} mode={} agent_id={} lang={} wait_user={} opening_line={}",
            call_sid,
            tracked.get("mode"),
            resolved_agent_id,
            call_options.target_language_code,
            call_options.wait_for_user_first_turn,
            (call_options.opening_line or "")[:80],
        )

        agent = resolve_runtime_agent(call_options.agent_id)
        customer_name = str(call_options.customer_context.get("name") or "Customer")
        recorder = CallRecorder(
            call_sid=call_sid,
            agent_id=call_options.agent_id,
            user_id=tracked.get("userId"),
            agent_name=str((agent or {}).get("personaName") or (agent or {}).get("name") or "Agent"),
            user_name=customer_name,
            language=call_options.target_language_code,
            customer_context=call_options.customer_context,
            reference_id=tracked.get("referenceId"),
        )

        serializer = PrudentStreamingFrameSerializer(
            room_id=stream_sid,
            call_id=call_sid,
            params=PrudentStreamingFrameSerializer.InputParams(sample_rate=8000, num_channels=1),
        )
        task, _, _ = build_pipeline(
            websocket=websocket,
            settings=settings,
            call_sid=call_sid,
            stream_sid=stream_sid,
            call_options=call_options,
            recorder=recorder,
            serializer=serializer,
        )
        runner = PipelineRunner(handle_sigint=False, force_gc=True)
        await runner.run(task)
    except Exception as exc:
        logger.exception("Prudent websocket flow failed: {}", exc)
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        if recorder and call_sid:
            tracked = CALL_STATUS_MAP.get(call_sid, {})
            current_status = str(tracked.get("status") or "").lower()
            end_reason = current_status if current_status in TERMINAL_STATUSES else "completed"
            record = recorder.finalize(end_reason=end_reason)
            load_or_generate_analysis(call_sid)
            tracked["analysisReady"] = resolve_call_log_path(call_sid).exists()
            tracked["recordingReady"] = bool(record.get("recordingReady"))
            tracked["updatedAt"] = now_iso()
            if not tracked.get("status"):
                tracked["status"] = end_reason
            CALL_STATUS_MAP[call_sid] = tracked
            if matched_tracking_key and matched_tracking_key in CALL_STATUS_MAP:
                CALL_STATUS_MAP[matched_tracking_key]["status"] = end_reason
                CALL_STATUS_MAP[matched_tracking_key]["updatedAt"] = now_iso()
            persist_call_statuses()
        # Clean up IBD streaming tracking for this call
        if call_sid:
            _IBD_STREAMING_STARTED.discard(call_sid)


@router.websocket("/ws")
async def websocket_handler(websocket: WebSocket) -> None:
    logger.info(
        "Incoming websocket request path={} client={} provider={}",
        websocket.url.path,
        websocket.client.host if websocket.client else "unknown",
        active_dialer_name(),
    )
    if active_dialer_name() == "prudent":
        await prudent_websocket_handler(websocket)
        return
    await run_twilio_websocket_flow(websocket)


@agents_router.get("")
async def api_list_agents() -> JSONResponse:
    return JSONResponse({"agents": [strip_api_agent_summary(agent) for agent in runtime_agents()]})


@agents_router.get("/{agent_id}/users")
async def api_list_users(agent_id: str, search: Optional[str] = None) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)

    data = read_users_data(agent)
    users = data.get("users", [])
    if search:
        needle = search.lower()
        users = [
            user
            for user in users
            if any(needle in str(value).lower() for value in user.values())
        ]
    return JSONResponse({"agentId": agent["id"], "users": users, "total": len(users)})


@agents_router.get("/{agent_id}/users/{user_id}")
async def api_get_user(agent_id: str, user_id: str) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    user = get_user(agent, user_id)
    if not user:
        return JSONResponse({"error": "User not found"}, status_code=404)
    return JSONResponse({"user": user})


@agents_router.post("/{agent_id}/users")
async def api_create_user(agent_id: str, request: Request) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    payload, error_response = await read_json_object(request)
    if error_response:
        return error_response
    try:
        user = create_user_from_payload(agent, payload or {})
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"user": user}, status_code=201)


@agents_router.put("/{agent_id}/users/{user_id}")
async def api_update_user(agent_id: str, user_id: str, request: Request) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    payload, error_response = await read_json_object(request)
    if error_response:
        return error_response
    try:
        user = update_user(agent, user_id, payload or {})
    except KeyError:
        return JSONResponse({"error": "User not found"}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"user": user})


@agents_router.delete("/{agent_id}/users/{user_id}")
async def api_delete_user(agent_id: str, user_id: str) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    try:
        deleted_user = delete_user(agent, user_id)
    except KeyError:
        return JSONResponse({"error": "User not found"}, status_code=404)
    return JSONResponse({"deleted": True, "user": deleted_user})


@agents_router.get("/{agent_id}")
async def api_agent_detail(agent_id: str) -> JSONResponse:
    agent = get_api_agent(agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    return JSONResponse({"agent": strip_api_agent_detail(agent)})


@agents_router.put("/{agent_id}")
async def api_update_agent(agent_id: str, request: Request) -> JSONResponse:
    payload, error_response = await read_json_object(request)
    if error_response:
        return error_response
    try:
        agent = update_api_agent(agent_id, payload or {})
    except KeyError:
        return JSONResponse({"error": "Agent not found"}, status_code=404)
    except TypeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"agent": strip_api_agent_detail(agent)})


async def initiate_livekit_a1routes_call(payload: A1RoutesInitiateRequest) -> JSONResponse:
    if not payload.agentId or not payload.name or not payload.phone:
        return JSONResponse({"error": "agentId, name, and phone are required"}, status_code=400)

    resolved_agent_id = RUNTIME_AGENT_ALIASES.get(str(payload.agentId).strip(), str(payload.agentId).strip())
    agent = resolve_runtime_agent(resolved_agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)

    requested_language = canonicalize_language_code(
        payload.language or agent.get("language") or "dynamic",
        agent.get("language") or "dynamic",
    )
    if not is_supported_language(requested_language):
        return JSONResponse(
            {
                "error": f'Unsupported language "{requested_language}". Supported languages: {", ".join(ACCEPTED_LANGUAGE_CODES)}'
            },
            status_code=400,
        )

    settings = get_settings()
    if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
        return JSONResponse({"error": "LiveKit environment variables not configured. Check .env"}, status_code=500)
    if not settings.livekit_outbound_trunk_id or not settings.livekit_from_number:
        return JSONResponse({"error": "LIVEKIT_OUTBOUND_TRUNK_ID and LIVEKIT_FROM_NUMBER are required"}, status_code=500)

    user_payload = payload.user_payload()
    normalized_phone = str(payload.phone or "").replace(" ", "")
    existing_user = next(
        (
            user
            for user in read_users_data(agent).get("users", [])
            if str(user.get("phone") or user.get("phoneNumber") or user.get("mobile") or "").replace(" ", "")
            == normalized_phone
            and normalized_phone
        ),
        None,
    )

    try:
        if existing_user is not None:
            updated_user = update_user(agent, str(existing_user["id"]), user_payload)
            user_id = str(updated_user["id"])
        else:
            created_user = create_user_from_payload(agent, user_payload)
            user_id = str(created_user["id"])
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    try:
        import uuid as _uuid

        call_id = str(_uuid.uuid4())
        room_name = f"outbound-{call_id[:8]}"
        participant_identity = f"caller-{call_id[:8]}"

        call_config = build_call_config(
            settings=settings,
            agent_id=resolved_agent_id,
            user_id=user_id,
            name=payload.name,
            phone_number=payload.phone,
            company=(agent or {}).get("companyName"),
            target_language_code=requested_language,
            opening_line=None,
        )
        room_metadata = json.dumps(
            {
                "callSid": call_id,
                "agentId": resolved_agent_id,
                "userId": user_id,
                "call_direction": "outbound",
                "dialer": "a1routes",
                "transportProvider": "livekit",
                "participantIdentity": participant_identity,
                "opening_line": call_config.get("opening_line") or "",
                "customer_context": call_config.get("customer_context") or {},
            }
        )

        CALL_STATUS_MAP[call_id] = {
            "status": "dialing",
            "agentId": resolved_agent_id,
            "userId": user_id,
            "phoneNumber": payload.phone,
            "language": requested_language,
            "name": payload.name,
            "roomName": room_name,
            "participantIdentity": participant_identity,
            "startedAt": now_iso(),
            "updatedAt": now_iso(),
            "callbackUrl": payload.callbackUrl or None,
            "provider": "a1routes",
            "transportProvider": "livekit",
        }
        persist_call_statuses()

        try:
            livekit_result = await place_livekit_outbound_call(
                livekit_url=settings.livekit_url,
                livekit_api_key=settings.livekit_api_key,
                livekit_api_secret=settings.livekit_api_secret,
                sip_trunk_id=settings.livekit_outbound_trunk_id,
                sip_call_to=payload.phone,
                sip_number=settings.livekit_from_number,
                room_name=room_name,
                room_metadata=room_metadata,
                call_id=call_id,
                participant_identity=participant_identity,
                participant_name=payload.name or "Customer",
                ringing_timeout_seconds=settings.livekit_ringing_timeout_seconds,
                log_label="A1Routes outbound API",
                agent_name=settings.livekit_agent_name,
            )
        except LiveKitOutboundStepError as livekit_exc:
            error_details = livekit_sip_error_details(livekit_exc.original)
            failed_status = "failed_dispatch" if livekit_exc.phase == "dispatch" else "failed"
            CALL_STATUS_MAP[call_id].update(
                {"status": failed_status, "failureReason": error_details, "updatedAt": now_iso()}
            )
            persist_call_statuses()
            return JSONResponse({"error": error_details, "callSid": call_id}, status_code=502)

        participant_identity = livekit_result.participant_identity
        CALL_STATUS_MAP[call_id].update(
            {"status": "answered", "participantIdentity": participant_identity, "updatedAt": now_iso()}
        )
        persist_call_statuses()
        logger.info(
            "Started answered A1Routes outbound API call sid={} to={} agent_id={} room={} total={:.3f}s",
            call_id,
            payload.phone,
            resolved_agent_id,
            room_name,
            livekit_result.total_elapsed_seconds,
        )
        base_url = server_base_url(settings).rstrip("/") if settings.public_base_url else ""
        return JSONResponse(
            {
                "success": True,
                "callSid": call_id,
                "roomName": room_name,
                "status": "answered",
                "dialer": "a1routes",
                "transportProvider": "livekit",
                "statusUrl": f"{base_url}/api/a1routes/call-status/{call_id}" if base_url else None,
            }
        )
    except ImportError:
        return JSONResponse({"error": "Install livekit-api and livekit-agents."}, status_code=500)
    except Exception as exc:
        logger.exception("A1Routes initiate failed: {}", exc)
        return JSONResponse({"error": str(exc)}, status_code=500)


def build_a1routes_call_status_response(call_sid: str, request: Optional[Request] = None) -> JSONResponse:
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(call_sid)
    settings = get_settings()
    base_url = public_base_url_for_request(settings, request)

    if not tracked:
        if resolve_call_log_path(call_sid).exists():
            return JSONResponse(
                {
                    "callSid": call_sid,
                    "status": "completed",
                    "isTerminal": True,
                    "analysisReady": True,
                    "analysisUrl": f"{base_url}/api/analysis/calls/{call_sid}" if base_url else f"/api/analysis/calls/{call_sid}",
                    "message": "Call completed (loaded from saved log)",
                    "dialer": "a1routes",
                    "transportProvider": "livekit",
                }
            )
        return JSONResponse({"error": "Call not found or not tracked", "callSid": call_sid}, status_code=404)

    is_terminal = str(tracked.get("status") or "") in TERMINAL_STATUSES
    analysis_ready = resolve_call_log_path(call_sid).exists()
    recording_ready = resolve_recording_path(call_sid).exists()
    response: dict[str, Any] = {
        "callSid": call_sid,
        "status": tracked.get("status"),
        "isTerminal": is_terminal,
        "analysisReady": analysis_ready,
        "recordingReady": recording_ready,
        "agentId": tracked.get("agentId"),
        "userId": tracked.get("userId"),
        "referenceId": tracked.get("referenceId"),
        "startedAt": tracked.get("startedAt"),
        "updatedAt": tracked.get("updatedAt"),
        "roomName": tracked.get("roomName"),
        "dialer": "a1routes",
        "transportProvider": tracked.get("transportProvider") or "livekit",
    }
    if analysis_ready:
        response["analysisUrl"] = f"{base_url}/api/analysis/calls/{call_sid}" if base_url else f"/api/analysis/calls/{call_sid}"
    if recording_ready:
        response["recordingUrl"] = build_recording_url(base_url, call_sid, tracked=tracked)
    if tracked.get("durationSeconds") is not None:
        response["durationSeconds"] = tracked.get("durationSeconds")
    if tracked.get("terminalProcessingCompleted") is not None:
        response["terminalProcessingCompleted"] = bool(tracked.get("terminalProcessingCompleted"))
    return JSONResponse(response)


@a1routes_router.post("/initiate")
async def api_a1routes_initiate(payload: A1RoutesInitiateRequest) -> JSONResponse:
    return await initiate_livekit_a1routes_call(payload)


@a1routes_router.post("/status")
async def api_a1routes_status(request: Request) -> JSONResponse:
    payload, _ = await read_json_object(request)
    if payload is None:
        raw_body = (await request.body()).decode("utf-8", errors="ignore")
        payload = {key: values[0] if values else "" for key, values in parse_qs(raw_body, keep_blank_values=True).items()}

    call_sid = str(payload.get("callSid") or payload.get("CallSid") or "")
    call_status = str(payload.get("status") or payload.get("callStatus") or payload.get("CallStatus") or "")
    call_duration = str(payload.get("durationSeconds") or payload.get("CallDuration") or "")
    if not call_sid:
        logger.warning("Ignoring A1Routes status callback without callSid")
        return JSONResponse({}, status_code=200)

    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(call_sid, {})
    tracked.update(
        {
            "status": call_status or tracked.get("status") or "updated",
            "provider": tracked.get("provider") or "a1routes",
            "transportProvider": tracked.get("transportProvider") or "livekit",
            "updatedAt": now_iso(),
        }
    )
    if call_duration:
        try:
            tracked["durationSeconds"] = int(call_duration)
        except ValueError:
            pass
    if str(tracked.get("status") or "") in TERMINAL_STATUSES and not tracked.get("terminalProcessingQueued"):
        tracked["terminalProcessingQueued"] = True
        asyncio.create_task(process_terminal_call_artifacts(call_sid, tracked=tracked, delay_seconds=2.0))
    CALL_STATUS_MAP[call_sid] = tracked
    persist_call_statuses()
    return JSONResponse({}, status_code=200)


@a1routes_router.get("/call-status/{call_sid}")
async def api_a1routes_call_status(call_sid: str, request: Request = None) -> JSONResponse:
    return build_a1routes_call_status_response(call_sid, request=request)


@a1routes_router.post("/end")
async def api_a1routes_end(payload: EndCallRequest) -> JSONResponse:
    if not payload.callSid:
        return JSONResponse({"error": "callSid is required"}, status_code=400)

    settings = get_settings()
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(payload.callSid, {})
    room_name = str(tracked.get("roomName") or "").strip()
    if not room_name:
        return JSONResponse({"error": "LiveKit roomName not found for callSid", "callSid": payload.callSid}, status_code=404)
    if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
        return JSONResponse({"error": "LiveKit environment variables not configured. Check .env"}, status_code=500)

    try:
        from livekit import api as lk_api

        lk = lk_api.LiveKitAPI(
            url=settings.livekit_url,
            api_key=settings.livekit_api_key,
            api_secret=settings.livekit_api_secret,
        )
        try:
            await lk.room.delete_room(lk_api.DeleteRoomRequest(room=room_name))
        finally:
            await lk.aclose()
        tracked.update(
            {
                "status": "completed",
                "endReason": "user_requested_end",
                "provider": tracked.get("provider") or "a1routes",
                "transportProvider": tracked.get("transportProvider") or "livekit",
                "updatedAt": now_iso(),
                "terminalProcessingQueued": True,
            }
        )
        CALL_STATUS_MAP[payload.callSid] = tracked
        persist_call_statuses()
        asyncio.create_task(process_terminal_call_artifacts(payload.callSid, tracked=tracked, delay_seconds=0.0))
        return JSONResponse({"success": True, "callSid": payload.callSid, "status": "completed", "dialer": "a1routes"})
    except Exception as exc:
        logger.exception("Failed to end A1Routes call {}: {}", payload.callSid, exc)
        return JSONResponse({"error": str(exc)}, status_code=500)


@a1routes_router.get("/recording/{call_sid}")
async def api_a1routes_recording(call_sid: str):
    wav_path = resolve_recording_path(call_sid)
    if not wav_path.exists():
        return JSONResponse({"error": "Recording not found", "callSid": call_sid}, status_code=404)
    return FileResponse(
        path=str(wav_path),
        media_type="audio/wav",
        filename=f"{call_sid}.wav",
    )


_PRUDENT_CLIENT: Optional[PrudentCpaasClient] = None
_PRUDENT_CLIENT_KEY: Optional[tuple[str, str, str, str, str]] = None
_PRUDENT_OBD_CLIENT: Optional[PrudentObdClient] = None
_PRUDENT_OBD_CLIENT_KEY: Optional[tuple[str, str, str, str, str, str]] = None


def get_prudent_client(settings: AppSettings) -> PrudentCpaasClient:
    """Return a process-wide VI client so its 24h auth token cache survives calls."""
    global _PRUDENT_CLIENT, _PRUDENT_CLIENT_KEY
    key = (
        str(settings.prudent_base_url or ""),
        str(settings.prudent_username or ""),
        str(settings.prudent_password or ""),
        str(settings.prudent_ctc_auth_path),
        str(settings.prudent_ctc_initiate_path),
    )
    if _PRUDENT_CLIENT is None or _PRUDENT_CLIENT_KEY != key:
        _PRUDENT_CLIENT = PrudentCpaasClient(
            base_url=settings.prudent_base_url or "",
            username=settings.prudent_username or "",
            password=settings.prudent_password or "",
            auth_path=settings.prudent_ctc_auth_path,
            initiate_path=settings.prudent_ctc_initiate_path,
        )
        _PRUDENT_CLIENT_KEY = key
    return _PRUDENT_CLIENT


def get_prudent_obd_client(settings: AppSettings) -> PrudentObdClient:
    """Return a process-wide VI OBD client so its 24h token cache survives calls."""
    global _PRUDENT_OBD_CLIENT, _PRUDENT_OBD_CLIENT_KEY
    key = (
        str(settings.prudent_base_url or ""),
        str(settings.prudent_username or ""),
        str(settings.prudent_password or ""),
        str(settings.prudent_obd_auth_path),
        str(settings.prudent_obd_create_campaign_path),
        str(settings.prudent_obd_static_data_path),
    )
    if _PRUDENT_OBD_CLIENT is None or _PRUDENT_OBD_CLIENT_KEY != key:
        _PRUDENT_OBD_CLIENT = PrudentObdClient(
            base_url=settings.prudent_base_url or "",
            username=settings.prudent_username or "",
            password=settings.prudent_password or "",
            auth_path=settings.prudent_obd_auth_path,
            create_campaign_path=settings.prudent_obd_create_campaign_path,
            static_data_path=settings.prudent_obd_static_data_path,
        )
        _PRUDENT_OBD_CLIENT_KEY = key
    return _PRUDENT_OBD_CLIENT


_PRUDENT_STREAMING_CLIENT: Optional[PrudentStreamingApiClient] = None
_PRUDENT_STREAMING_CLIENT_KEY: Optional[tuple[str, str, str, str, str, str]] = None


def get_prudent_streaming_client(settings: AppSettings) -> PrudentStreamingApiClient:
    """Return a process-wide VI Streaming API client so its token cache survives calls."""
    global _PRUDENT_STREAMING_CLIENT, _PRUDENT_STREAMING_CLIENT_KEY
    key = (
        str(settings.prudent_base_url or ""),
        str(settings.prudent_username or ""),
        str(settings.prudent_password or ""),
        str(settings.prudent_streaming_token_path),
        str(settings.prudent_streaming_start_path),
        str(settings.prudent_streaming_stop_path),
    )
    if _PRUDENT_STREAMING_CLIENT is None or _PRUDENT_STREAMING_CLIENT_KEY != key:
        _PRUDENT_STREAMING_CLIENT = PrudentStreamingApiClient(
            base_url=settings.prudent_base_url or "",
            username=settings.prudent_username or "",
            password=settings.prudent_password or "",
            token_path=settings.prudent_streaming_token_path,
            start_path=settings.prudent_streaming_start_path,
            stop_path=settings.prudent_streaming_stop_path,
        )
        _PRUDENT_STREAMING_CLIENT_KEY = key
    return _PRUDENT_STREAMING_CLIENT


# Track call IDs for which we've already triggered Start_Streaming to avoid duplicates
_IBD_STREAMING_STARTED: set[str] = set()


async def _trigger_ibd_streaming(settings: AppSettings, call_id: str) -> None:
    """Start bidirectional streaming on an inbound VI call via the Streaming API.

    This is called from the IBD pingback handler. VI will then open a WebSocket
    connection to our /prd/ws endpoint, and prudent_websocket_handler will
    process the audio.
    """
    if call_id in _IBD_STREAMING_STARTED:
        logger.debug("IBD streaming already triggered for call_id={}, skipping", call_id)
        return

    if not settings.prudent_base_url or not settings.prudent_username:
        logger.error("Cannot start IBD streaming: PRUDENT_BASE_URL or PRUDENT_USERNAME not configured")
        return

    ws_url = build_websocket_url(
        server_base_url(settings),
        "/prd/ws",
    )

    _IBD_STREAMING_STARTED.add(call_id)
    try:
        client = get_prudent_streaming_client(settings)
        result = await client.start_streaming(
            call_id=call_id,
            websocket_url=ws_url,
            streaming_type="Bidirectional",
            custom_parameters={
                "type": "ibd",
                "direction": "inbound",
            },
        )
        logger.info(
            "IBD streaming started for call_id={} ws_url={} result={}",
            call_id,
            ws_url,
            result,
        )
    except PrudentStreamingApiError as exc:
        _IBD_STREAMING_STARTED.discard(call_id)
        logger.error(
            "Failed to start IBD streaming for call_id={}: {} (status={}, response={})",
            call_id,
            exc,
            exc.status_code,
            exc.response,
        )
    except Exception as exc:
        _IBD_STREAMING_STARTED.discard(call_id)
        logger.exception("Unexpected error starting IBD streaming for call_id={}: {}", call_id, exc)


def _india_campaign_window(window_minutes: int) -> tuple[str, str, str, str]:
    """Return a short OBD campaign window in VI/India local time."""
    now = datetime.now(timezone(timedelta(hours=5, minutes=30)))
    start = now
    end = start + timedelta(minutes=max(2, int(window_minutes)))
    return (
        start.strftime("%Y-%m-%d"),
        end.strftime("%Y-%m-%d"),
        start.strftime("%H:%M:%S"),
        end.strftime("%H:%M:%S"),
    )


def _prudent_obd_msisdn(phone: str) -> str:
    """Return the national MSISDN form expected by VI's Indian OBD dialer."""
    digits = re.sub(r"\D", "", str(phone or ""))
    # API callers use E.164 (+91XXXXXXXXXX), while VI OBD campaign records
    # use the 10-digit subscriber MSISDN. Keep other country formats intact.
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    return digits


async def initiate_prudent_obd(
    *,
    payload: PrudentInitiateRequest,
    settings: AppSettings,
    cli: str,
    phone: str,
    resolved_agent_id: Optional[str],
    requested_language: str,
    call_config: dict[str, Any],
) -> JSONResponse:
    """Create a one-number OBD campaign bound to the configured Flow.

    This uses VI's documented OBD Campaign API With Flow rather than the
    two-party Click-to-Call API. The Flow ID must be the encrypted value
    exported/provided by the VI CPaaS portal.
    """
    if not settings.prudent_obd_flow_id:
        return JSONResponse(
            {
                "error": "PRUDENT_OBD_FLOW_ID is required when PRUDENT_CALL_MODE=obd",
                "hint": "Set the encrypted Flow ID for AI_Voice_Agent_CTC from the VI CPaaS portal.",
            },
            status_code=500,
        )

    flow_id = str(settings.prudent_obd_flow_id).strip()
    try:
        # VI documents this as an encrypted Base64 Flow ID. Validate it before
        # submitting so a truncated value does not produce its opaque
        # "insufficient inputs" response.
        base64.b64decode(flow_id, validate=True)
    except (ValueError, binascii.Error):
        return JSONResponse(
            {
                "error": "PRUDENT_OBD_FLOW_ID is not a valid encrypted Base64 Flow ID",
                "hint": "Copy the complete ID from the Enabled Flow entry in the VI CPaaS portal, including any trailing = characters.",
            },
            status_code=400,
        )

    dni = str(settings.prudent_dni or cli or "").strip()
    if not dni:
        return JSONResponse(
            {"error": "PRUDENT_DNI or PRUDENT_CLI is required for OBD static data ingestion"},
            status_code=400,
        )

    obd_msisdn = _prudent_obd_msisdn(phone)
    if not obd_msisdn:
        return JSONResponse({"error": "phone must contain a valid MSISDN"}, status_code=400)

    from_date, to_date, from_time, to_time = _india_campaign_window(
        settings.prudent_obd_window_minutes
    )
    reference_id = f"prd-obd-{int(time.time() * 1000)}"
    # VI requires campaign names to be unique. Keep the caller reference for
    # tracking, while adding a per-attempt suffix so a retry after an ingestion
    # failure does not collide with an already-created campaign.
    campaign_name = f"AI_Voice_Agent_{reference_id}_{int(time.time() * 1000)}"[:50]

    client = get_prudent_obd_client(settings)
    campaign_payload = {
        "flowid": flow_id,
        "fromdate": from_date,
        "todate": to_date,
        "fromtime": from_time,
        "totime": to_time,
        "dialtimeout": int(settings.prudent_obd_dial_timeout),
        "name": campaign_name,
        "description": "AI voice one-number OBD UAT",
        "retryintervaltype": str(settings.prudent_obd_retry_interval_type),
        "retryintervalvalue": str(settings.prudent_obd_retry_interval_value),
        "retrycount": str(settings.prudent_obd_retry_count),
    }

    logger.info(
        "Prudent OBD createCampaign payload: {} | auth_path={} create_path={} base_url={}",
        campaign_payload,
        settings.prudent_obd_auth_path,
        settings.prudent_obd_create_campaign_path,
        settings.prudent_base_url,
    )

    try:
        campaign_result = await client.create_campaign(campaign_payload)
        campaign_id = (
            campaign_result.get("campainKey")
            or campaign_result.get("campaignKey")
            or campaign_result.get("campaign_ID")
        )
        if not campaign_id:
            return JSONResponse(
                {
                    "error": "VI created the OBD campaign but did not return campainKey/campaign_ID",
                    "provider_response": campaign_result,
                },
                status_code=502,
            )

        # The API docs call this value the encrypted campaign key.
        ingestion_result = await client.ingest_static_record(
            campaign_id=str(campaign_id),
            dni=dni,
            msisdn=obd_msisdn,
            # VI validates DNI (and the subscriber number) within every
            # Records-array item, not only in the top-level ingestion fields.
            records={
                "dni": dni,
                "msisdn": obd_msisdn,
                "name": payload.name or "Customer",
            },
        )
    except PrudentObdError as exc:
        logger.error(
            "Prudent OBD request failed: status={} response={}",
            exc.status_code,
            exc.response,
        )
        return JSONResponse(
            {
                "error": str(exc),
                "provider_status": exc.status_code,
                "provider_response": exc.response,
            },
            status_code=502,
        )
    except Exception as exc:
        logger.exception("Prudent OBD initiate request failed")
        return JSONResponse({"error": str(exc)}, status_code=502)

    campaign_ref = campaign_result.get("campaign_Ref_ID")
    tracking_id = str(campaign_ref or campaign_id)
    CALL_STATUS_MAP[tracking_id] = {
        "status": "scheduled",
        "phoneNumber": phone,
        "providerMsisdn": obd_msisdn,
        "name": payload.name,
        "company": payload.company,
        "cli": cli,
        "dni": dni,
        "provider": "prudent",
        "dialer": "prudent",
        "mode": "obd",
        "campaignId": str(campaign_id),
        "campaignRefId": str(campaign_ref) if campaign_ref is not None else None,
        "referenceId": reference_id,
        "startedAt": now_iso(),
        "updatedAt": now_iso(),
        "agentId": resolved_agent_id,
        "language": requested_language,
        "openingLine": call_config.get("opening_line"),
        "opening_line": call_config.get("opening_line"),
        "customerContext": call_config.get("customer_context") or {},
        "callConfig": call_config,
        "campaignWindow": {
            "fromDate": from_date,
            "toDate": to_date,
            "fromTime": from_time,
            "toTime": to_time,
        },
    }
    persist_call_statuses()

    logger.info(
        "Created Prudent OBD Flow campaign campaign_id={} campaign_ref={} msisdn={} flow={}",
        campaign_id,
        campaign_ref or "unknown",
        obd_msisdn,
        settings.prudent_obd_flow_id,
    )
    return JSONResponse(
        {
            "call_sid": tracking_id,
            "status": "scheduled",
            "provider": "prudent",
            "mode": "obd",
            "phone_number": phone,
            "provider_msisdn": obd_msisdn,
            "dni": dni,
            "flow_id": settings.prudent_obd_flow_id,
            "campaign_id": str(campaign_id),
            "campaign_ref_id": campaign_ref,
            "reference_id": reference_id,
            "campaign_window": {
                "from_date": from_date,
                "to_date": to_date,
                "from_time": from_time,
                "to_time": to_time,
            },
            "provider_response": {
                "campaign": campaign_result,
                "ingestion": ingestion_result,
            },
        }
    )


async def handle_prudent_pingback(request: Request, flow_hint: str = "auto") -> JSONResponse:
    """Handle VI CPaaS Pingback events for IBD, OBD, and CTC flows."""
    query_params = dict(request.query_params)
    body: dict[str, Any] = {}
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            try:
                form = await request.form()
                body = dict(form)
            except Exception:
                raw_body = await request.body()
                logger.info("VI CPaaS Pingback received raw body: {}", raw_body.decode(errors="ignore"))

    payload = {**query_params, **body}
    logger.info(
        "VI CPaaS Pingback received [{} {}] flow_hint={}: {}",
        request.method,
        request.url.path,
        flow_hint,
        payload,
    )

    call_id = str(
        payload.get("CALL_ID")
        or payload.get("call_id")
        or payload.get("callid")
        or payload.get("callId")
        or ""
    ).strip()

    dni = str(payload.get("DNI") or payload.get("dni") or "").strip()
    caller = str(
        payload.get("A_PARTY_NO")
        or payload.get("apartyno")
        or payload.get("cli")
        or payload.get("phone")
        or ""
    ).strip()

    service_type = str(payload.get("SERVICE_TYPE") or payload.get("service_type") or "").strip().upper()
    event_type = str(payload.get("EVENT_TYPE") or payload.get("event_type") or "").strip()
    dial_status = str(payload.get("A_DIAL_STATUS") or payload.get("dial_status") or "").strip()

    is_ibd = (
        flow_hint == "ibd"
        or "ibd" in request.url.path.lower()
        or service_type == "IBD"
        or "INCOMING" in service_type
    )

    if call_id:
        tracked = CALL_STATUS_MAP.get(call_id, {})
        tracked.update({
            "callSid": call_id,
            "provider": "prudent",
            "dialer": "prudent",
            "mode": "ibd" if is_ibd else tracked.get("mode", "obd"),
            "direction": "inbound" if is_ibd else tracked.get("direction", "outbound"),
            "phoneNumber": caller or tracked.get("phoneNumber"),
            "dni": dni or tracked.get("dni"),
            "pingbackEventType": event_type or tracked.get("pingbackEventType"),
            "pingbackDialStatus": dial_status or tracked.get("pingbackDialStatus"),
            "lastPingbackAt": now_iso(),
            "updatedAt": now_iso(),
        })
        if "startedAt" not in tracked:
            tracked["startedAt"] = now_iso()
        CALL_STATUS_MAP[call_id] = tracked
        persist_call_statuses()

        # For IBD calls, automatically start bidirectional streaming via VI API
        # so VI opens a WebSocket connection to our /prd/ws endpoint.
        if is_ibd and tracked.get("status") != "in-progress":
            settings = get_settings()
            logger.info(
                "IBD pingback detected for call_id={}, triggering Start_Streaming to ws={}",
                call_id,
                build_websocket_url(server_base_url(settings), "/prd/ws"),
            )
            asyncio.ensure_future(_trigger_ibd_streaming(settings, call_id))

    return JSONResponse({"status": "success", "message": "Pingback received", "call_id": call_id or None})


@prudent_router.get("/pingback")
@prudent_router.post("/pingback")
@prudent_router.get("/ibd/pingback")
@prudent_router.post("/ibd/pingback")
async def api_prudent_pingback(request: Request) -> JSONResponse:
    """Handle VI CPaaS Pingback events on prudent router."""
    return await handle_prudent_pingback(request)


@app.get("/api/ibd/pingback")
@app.post("/api/ibd/pingback")
@app.get("/api/vi/ibd/pingback")
@app.post("/api/vi/ibd/pingback")
@app.get("/api/prudent/ibd/pingback")
@app.post("/api/prudent/ibd/pingback")
@app.get("/ibd/pingback")
@app.post("/ibd/pingback")
async def api_ibd_pingback(request: Request) -> JSONResponse:
    """Dedicated IBD pingback endpoint."""
    return await handle_prudent_pingback(request, flow_hint="ibd")


@app.get("/api/vi/transfer-decision")
@app.post("/api/vi/transfer-decision")
@app.get("/api/Data/json")
@app.post("/api/Data/json")
@app.get("/api/data/json")
@app.post("/api/data/json")
@app.get("/api/prudent/transfer-decision")
@app.post("/api/prudent/transfer-decision")
@prudent_router.get("/transfer-decision")
@prudent_router.post("/transfer-decision")
async def api_vi_transfer_decision(request: Request) -> JSONResponse:
    """Option 2: VI CPaaS transfer decision API invoked when streaming session ends.

    Request Payload from VI:
    {
        "Callid": "XXXXX",
        "dni": "XXXXXX",
        "cli": "XXXXXX"
    }

    Response to VI:
    {
        "callstatus": "1",          # "1" = Transfer to agent, "0" = Disconnect
        "rm_number": "7977937805"   # 10-digit agent number (mandatory when callstatus = 1)
    }
    """
    settings = get_settings()
    target_number = settings.prudent_forwarding_agent_number or "7977937805"

    body: dict[str, Any] = {}
    content_type = request.headers.get("content-type", "")
    if request.method == "POST":
        if "application/json" in content_type:
            try:
                body = await request.json()
            except Exception:
                body = {}
        else:
            try:
                form = await request.form()
                body = dict(form)
            except Exception:
                try:
                    body = await request.json()
                except Exception:
                    body = {}
    if not body:
        body = dict(request.query_params)

    call_id = str(
        body.get("Callid")
        or body.get("callid")
        or body.get("CallId")
        or body.get("call_id")
        or body.get("callId")
        or ""
    ).strip()

    tracked = CALL_STATUS_MAP.get(call_id, {}) if call_id else {}
    if not tracked and call_id:
        try:
            load_persisted_call_statuses()
            tracked = CALL_STATUS_MAP.get(call_id, {})
        except Exception:
            pass
    status = str(tracked.get("status") or "").lower()
    end_reason = str(tracked.get("endReason") or "").lower()

    logger.info(
        "VI Option 2 transfer-decision requested call_id={} status={} endReason={} body={}",
        call_id,
        status,
        end_reason,
        body,
    )

    is_transfer = (
        status == "transferred"
        or "transfer" in end_reason
        or tracked.get("transferNumber") is not None
    )

    if is_transfer:
        assigned_no = tracked.get("transferNumber") or target_number
        clean_no = re.sub(r"\D", "", str(assigned_no))
        if len(clean_no) >= 10:
            clean_no = clean_no[-10:]
        agent_no = clean_no or target_number
        logger.info("VI Option 2: returning transfer response callstatus=1 rm_number={}", agent_no)
        return JSONResponse({"callstatus": "1", "rm_number": agent_no})

    logger.info("VI Option 2: returning disconnect response callstatus=0")
    return JSONResponse({"callstatus": "0"})


@prudent_router.post("/initiate")
async def api_prudent_initiate(payload: PrudentInitiateRequest) -> JSONResponse:
    """Initiate a VI CPaaS Click-to-Call request.

    The VI docs require cli, apartyno, bpartyno, reference_id and the three
    call flags. The API returns VI's callid when the request is accepted.
    """
    settings = get_settings()
    missing = [
        name
        for name, value in {
            "PRUDENT_BASE_URL": settings.prudent_base_url,
            "PRUDENT_USERNAME": settings.prudent_username,
            "PRUDENT_PASSWORD": settings.prudent_password,
        }.items()
        if not value
    ]
    if missing:
        return JSONResponse(
            {"error": "Prudent CPaaS configuration is incomplete", "missing": missing},
            status_code=500,
        )

    cli = str(settings.prudent_cli or "").strip()
    if not cli:
        return JSONResponse({"error": "cli is required or PRUDENT_CLI must be configured"}, status_code=400)

    phone = str(payload.phone or "").strip()
    apartyno = cli
    if not phone:
        return JSONResponse({"error": "phone is required"}, status_code=400)
    if settings.prudent_call_mode != "obd" and not apartyno:
        return JSONResponse({"error": "apartyno is required"}, status_code=400)

    reference_id = f"prd-{int(time.time() * 1000)}"

    # Build the same call context used by Twilio/A1Routes. This metadata is
    # persisted against the VI callid and is later used by /prd/ws because VI
    # Streaming Object may not echo customParameters in its start event.
    resolved_agent_id = RUNTIME_AGENT_ALIASES.get(str(payload.agentId or "").strip(), str(payload.agentId or "").strip()) or None
    agent = resolve_runtime_agent(resolved_agent_id) if resolved_agent_id else None
    if payload.agentId and not agent:
        return JSONResponse({"error": "Agent not found", "agentId": payload.agentId}, status_code=404)
    requested_language = canonicalize_language_code(
        payload.language or (agent or {}).get("language") or settings.target_language_code,
        (agent or {}).get("language") or settings.target_language_code,
    )
    if not is_supported_language(requested_language):
        return JSONResponse(
            {"error": f'Unsupported language "{requested_language}". Supported languages: {", ".join(ACCEPTED_LANGUAGE_CODES)}'},
            status_code=400,
        )

    opening_line = getattr(payload, "opening_line", None) or getattr(payload, "openingLine", None)
    call_config = build_call_config(
        settings=settings,
        agent_id=resolved_agent_id,
        user_id=None,
        name=payload.name,
        phone_number=phone,
        company=payload.company,
        target_language_code=requested_language,
        opening_line=opening_line,
    )

    if settings.prudent_call_mode == "obd":
        return await initiate_prudent_obd(
            payload=payload,
            settings=settings,
            cli=cli,
            phone=phone,
            resolved_agent_id=resolved_agent_id,
            requested_language=requested_language,
            call_config=call_config,
        )

    client = get_prudent_client(settings)

    try:
        result = await client.initiate_call(
            cli=cli,
            apartyno=apartyno,
            bpartyno=phone,
            reference_id=reference_id,
            channelflag=0,
            dtmfflag=0,
            recordingflag=0,
        )
    except PrudentCpaasError as exc:
        logger.error("Prudent CTC initiate failed: status={} response={}", exc.status_code, exc.response)
        return JSONResponse(
            {"error": str(exc), "provider_status": exc.status_code, "provider_response": exc.response},
            status_code=502,
        )
    except Exception as exc:
        logger.exception("Prudent CTC initiate request failed")
        return JSONResponse({"error": str(exc)}, status_code=502)

    provider_message = result.get("message") if isinstance(result, dict) else None
    call_id = provider_message.get("callid") if isinstance(provider_message, dict) else None
    if call_id is not None:
        call_id = str(call_id)
        CALL_STATUS_MAP[call_id] = {
            "status": "dialing",
            "phoneNumber": phone,
            "name": payload.name,
            "company": payload.company,
            "apartyno": apartyno,
            "bpartyno": phone,
            "cli": cli,
            "referenceId": reference_id,
            "provider": "prudent",
            "dialer": "prudent",
            "startedAt": now_iso(),
            "updatedAt": now_iso(),
            "agentId": resolved_agent_id,
            "language": requested_language,
            "openingLine": call_config.get("opening_line"),
            "opening_line": call_config.get("opening_line"),
            "customerContext": call_config.get("customer_context") or {},
            "callConfig": call_config,
        }
        persist_call_statuses()

    logger.info(
        "Started Prudent CTC call call_id={} to={} cli={} apartyno={}",
        call_id or "unknown", phone, cli, apartyno,
    )
    return JSONResponse(
        {
            "call_sid": call_id,
            "status": "dialing" if call_id else "accepted",
            "provider": "prudent",
            "name": payload.name,
            "phone_number": phone,
            "cli": cli,
            "apartyno": apartyno,
            "bpartyno": phone,
            "reference_id": reference_id,
            "provider_response": result,
        }
    )


@prudent_router.get("/call-status/{call_sid}")
async def api_prudent_call_status(call_sid: str) -> JSONResponse:
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(str(call_sid))
    if not tracked:
        return JSONResponse({"error": "Call not found", "callSid": str(call_sid)}, status_code=404)
    # Never expose credentials or the full provider response from this endpoint.
    safe = {key: value for key, value in tracked.items() if key not in {"callConfig"}}
    safe["callSid"] = str(call_sid)
    safe["provider"] = "prudent"
    return JSONResponse(safe)


@prudent_router.get("/config-check")
async def api_prudent_config_check() -> JSONResponse:
    settings = get_settings()
    required = {
        "PRUDENT_BASE_URL": settings.prudent_base_url,
        "PRUDENT_USERNAME": settings.prudent_username,
        "PRUDENT_PASSWORD": settings.prudent_password,
        "PRUDENT_CLI": settings.prudent_cli,
        "SERVER_URL": settings.public_base_url,
    }
    missing = [name for name, value in required.items() if not value]
    return JSONResponse({
        "provider": "prudent",
        "configured": not missing,
        "missing": missing,
        "websocketPath": "/prd/ws",
        "websocketUrl": (
            build_websocket_url(settings.public_base_url, "/prd/ws")
            if settings.public_base_url
            else None
        ),
        "streaming": {"sampleRate": 8000, "channels": 1, "encoding": "PCM16", "configuredChunkBytes": 1600},
        "ctc": {"authPath": settings.prudent_ctc_auth_path, "initiatePath": settings.prudent_ctc_initiate_path},
    })




@twilio_router.post("/initiate")
async def api_twilio_initiate(payload: TwilioInitiateRequest) -> JSONResponse:
    if not payload.agentId or not payload.name or not payload.phone:
        return JSONResponse({"error": "agentId, name, and phone are required"}, status_code=400)

    resolved_agent_id = RUNTIME_AGENT_ALIASES.get(str(payload.agentId).strip(), str(payload.agentId).strip())
    agent = resolve_runtime_agent(resolved_agent_id)
    if not agent:
        return JSONResponse({"error": "Agent not found"}, status_code=404)

    requested_language = canonicalize_language_code(
        payload.language or agent.get("language") or "dynamic",
        agent.get("language") or "dynamic",
    )
    if not is_supported_language(requested_language):
        return JSONResponse(
            {
                "error": f'Unsupported language "{requested_language}". Supported languages: {", ".join(ACCEPTED_LANGUAGE_CODES)}'
            },
            status_code=400,
        )

    settings = get_settings()
    if settings.dialer_provider == "twilio":
        if not settings.twilio_account_sid or not settings.twilio_auth_token or not settings.twilio_from_number or not settings.public_base_url:
            return JSONResponse({"error": "Twilio environment variables not configured. Check .env"}, status_code=500)
    elif settings.dialer_provider == "livekit":
        if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
            return JSONResponse({"error": "LiveKit environment variables not configured. Check .env"}, status_code=500)
        if not settings.livekit_outbound_trunk_id or not settings.livekit_from_number:
            return JSONResponse({"error": "LIVEKIT_OUTBOUND_TRUNK_ID and LIVEKIT_FROM_NUMBER are required"}, status_code=500)
    elif settings.dialer_provider == "prudent":
        missing = [
            name
            for name, value in {
                "PRUDENT_BASE_URL": settings.prudent_base_url,
                "PRUDENT_USERNAME": settings.prudent_username,
                "PRUDENT_PASSWORD": settings.prudent_password,
            }.items()
            if not value
        ]
        if missing:
            return JSONResponse(
                {"error": "Prudent CPaaS configuration is incomplete", "missing": missing},
                status_code=500,
            )
        if settings.prudent_call_mode == "obd" and not settings.prudent_obd_flow_id:
            return JSONResponse(
                {"error": "PRUDENT_OBD_FLOW_ID is required when PRUDENT_CALL_MODE=obd"},
                status_code=500,
            )

    user_payload = payload.user_payload()
    normalized_phone = str(payload.phone or "").replace(" ", "")
    existing_user = next(
        (
            user
            for user in read_users_data(agent).get("users", [])
            if str(user.get("phone") or user.get("phoneNumber") or user.get("mobile") or "").replace(" ", "")
            == normalized_phone
            and normalized_phone
        ),
        None,
    )

    try:
        if existing_user is not None:
            updated_user = update_user(agent, str(existing_user["id"]), user_payload)
            user_id = str(updated_user["id"])
        else:
            created_user = create_user_from_payload(agent, user_payload)
            user_id = str(created_user["id"])
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    if settings.dialer_provider == "livekit":
        try:
            import uuid as _uuid

            call_id = str(_uuid.uuid4())
            room_name = f"outbound-{call_id[:8]}"
            participant_identity = f"caller-{call_id[:8]}"

            call_config = build_call_config(
                settings=settings,
                agent_id=resolved_agent_id,
                user_id=user_id,
                name=payload.name,
                phone_number=payload.phone,
                company=(agent or {}).get("companyName"),
                target_language_code=requested_language,
                opening_line=None,
            )
            room_metadata = json.dumps(
                {
                    "callSid": call_id,
                    "agentId": resolved_agent_id,
                    "userId": user_id,
                    "call_direction": "outbound",
                    "participantIdentity": participant_identity,
                    "opening_line": call_config.get("opening_line") or "",
                    "customer_context": call_config.get("customer_context") or {},
                }
            )

            CALL_STATUS_MAP[call_id] = {
                "status": "dialing",
                "agentId": resolved_agent_id,
                "userId": user_id,
                "phoneNumber": payload.phone,
                "language": requested_language,
                "name": payload.name,
                "roomName": room_name,
                "participantIdentity": participant_identity,
                "startedAt": now_iso(),
                "updatedAt": now_iso(),
                "callbackUrl": payload.callbackUrl or None,
                "provider": "livekit",
            }
            persist_call_statuses()

            try:
                livekit_result = await place_livekit_outbound_call(
                    livekit_url=settings.livekit_url,
                    livekit_api_key=settings.livekit_api_key,
                    livekit_api_secret=settings.livekit_api_secret,
                    sip_trunk_id=settings.livekit_outbound_trunk_id,
                    sip_call_to=payload.phone,
                    sip_number=settings.livekit_from_number,
                    room_name=room_name,
                    room_metadata=room_metadata,
                    call_id=call_id,
                    participant_identity=participant_identity,
                    participant_name=payload.name or "Customer",
                    ringing_timeout_seconds=settings.livekit_ringing_timeout_seconds,
                    log_label="LiveKit outbound API",
                    agent_name=settings.livekit_agent_name,
                )
            except LiveKitOutboundStepError as livekit_exc:
                error_details = livekit_sip_error_details(livekit_exc.original)
                failed_status = "failed_dispatch" if livekit_exc.phase == "dispatch" else "failed"
                CALL_STATUS_MAP[call_id].update(
                    {"status": failed_status, "failureReason": error_details, "updatedAt": now_iso()}
                )
                persist_call_statuses()
                return JSONResponse({"error": error_details, "callSid": call_id}, status_code=502)

            participant_identity = livekit_result.participant_identity
            CALL_STATUS_MAP[call_id].update(
                {"status": "answered", "participantIdentity": participant_identity, "updatedAt": now_iso()}
            )
            persist_call_statuses()
            logger.info(
                "Started answered LiveKit outbound API call sid={} to={} agent_id={} room={} total={:.3f}s",
                call_id,
                payload.phone,
                resolved_agent_id,
                room_name,
                livekit_result.total_elapsed_seconds,
            )
            return JSONResponse(
                {
                    "success": True,
                    "callSid": call_id,
                    "roomName": room_name,
                    "status": "answered",
                    "dialer": "livekit",
                    "statusUrl": f"{server_base_url(settings).rstrip('/')}/api/twilio/call-status/{call_id}" if settings.public_base_url else None,
                }
            )
        except ImportError:
            return JSONResponse({"error": "Install livekit-api and livekit-agents."}, status_code=500)
        except Exception as exc:
            logger.exception("LiveKit initiate failed: {}", exc)
            return JSONResponse({"error": str(exc)}, status_code=500)

    if settings.dialer_provider == "prudent":
        call_config = build_call_config(
            settings=settings,
            agent_id=resolved_agent_id,
            user_id=user_id,
            name=payload.name,
            phone_number=payload.phone,
            company=payload.company or (agent or {}).get("companyName"),
            target_language_code=requested_language,
            opening_line=None,
        )
        cli = str(settings.prudent_cli or "").strip()
        prudent_req = PrudentInitiateRequest(
            name=payload.name,
            phone=payload.phone,
            company=payload.company or (agent or {}).get("companyName"),
            cli=cli,
            apartyno=str(settings.prudent_dni or cli),
            reference_id=f"api-{int(time.time() * 1000)}",
            agentId=resolved_agent_id,
            language=requested_language,
        )
        if settings.prudent_call_mode == "obd":
            obd_resp = await initiate_prudent_obd(
                payload=prudent_req,
                settings=settings,
                cli=cli,
                phone=payload.phone,
                resolved_agent_id=resolved_agent_id,
                requested_language=requested_language,
                call_config=call_config,
            )
            if obd_resp.status_code == 200:
                body = json.loads(obd_resp.body.decode("utf-8"))
                call_sid = body.get("call_sid") or body.get("campaign_id")
                return JSONResponse(
                    {
                        "success": True,
                        "callSid": call_sid,
                        "status": "scheduled",
                        "dialer": "prudent",
                        "provider": "prudent",
                        "statusUrl": f"{server_base_url(settings).rstrip('/')}/api/twilio/call-status/{call_sid}",
                    }
                )
            return obd_resp
        else:
            client = get_prudent_client(settings)
            apartyno = str(settings.prudent_dni or cli)
            try:
                result = await client.initiate_call(
                    cli=cli,
                    apartyno=apartyno,
                    bpartyno=payload.phone,
                    reference_id=prudent_req.reference_id,
                )
                provider_message = result.get("message") if isinstance(result, dict) else None
                call_id = provider_message.get("callid") if isinstance(provider_message, dict) else None
                call_id_str = str(call_id or prudent_req.reference_id)
                CALL_STATUS_MAP[call_id_str] = {
                    "status": "dialing",
                    "phoneNumber": payload.phone,
                    "name": payload.name,
                    "company": (agent or {}).get("companyName"),
                    "apartyno": apartyno,
                    "bpartyno": payload.phone,
                    "cli": cli,
                    "referenceId": prudent_req.reference_id,
                    "provider": "prudent",
                    "dialer": "prudent",
                    "startedAt": now_iso(),
                    "updatedAt": now_iso(),
                    "agentId": resolved_agent_id,
                    "userId": user_id,
                    "language": requested_language,
                    "customerContext": call_config.get("customer_context") or {},
                    "callConfig": call_config,
                }
                persist_call_statuses()
                return JSONResponse(
                    {
                        "success": True,
                        "callSid": call_id_str,
                        "status": "dialing",
                        "dialer": "prudent",
                        "provider": "prudent",
                        "statusUrl": f"{server_base_url(settings).rstrip('/')}/api/twilio/call-status/{call_id_str}",
                    }
                )
            except Exception as exc:
                return JSONResponse({"error": str(exc)}, status_code=502)

    try:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        twiml_url = (
            f"{server_base_url(settings).rstrip('/')}/api/twilio/twiml"
            f"?agentId={resolved_agent_id}&userId={user_id}&language={requested_language}"
        )
        status_url = f"{server_base_url(settings).rstrip('/')}/api/twilio/status"
        call = client.calls.create(
            to=payload.phone,
            from_=settings.twilio_from_number,
            url=twiml_url,
            status_callback=status_url,
            status_callback_method="POST",
            status_callback_event=["initiated", "ringing", "answered", "completed"],
        )
        CALL_STATUS_MAP[call.sid] = {
            "status": call.status,
            "agentId": resolved_agent_id,
            "userId": user_id,
            "phoneNumber": payload.phone,
            "language": requested_language,
            "startedAt": now_iso(),
            "updatedAt": now_iso(),
            "callbackUrl": payload.callbackUrl or None,
        }
        persist_call_statuses()
        return JSONResponse(
            {
                "success": True,
                "callSid": call.sid,
                "status": call.status,
                "statusUrl": f"{server_base_url(settings).rstrip('/')}/api/twilio/call-status/{call.sid}",
            }
        )
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


@twilio_router.api_route("/twiml", methods=["GET", "POST"])
async def api_twilio_twiml(
    agentId: Optional[str] = Query(default=None),
    userId: Optional[str] = Query(default=None),
    language: Optional[str] = Query(default=None),
) -> HTMLResponse:
    settings = get_settings()
    if not settings.public_base_url:
        return HTMLResponse(content="SERVER_URL is not configured.", status_code=500)

    agent = resolve_runtime_agent(agentId)
    user = get_user(agent, userId) if agent and userId else None
    resolved_language = canonicalize_language_code(language, agent.get("preferredLanguage") if agent else settings.target_language_code)
    call_config = build_call_config(
        settings=settings,
        agent_id=agentId,
        user_id=userId,
        name=(user or {}).get("name"),
        phone_number=(user or {}).get("phone") or (user or {}).get("phoneNumber"),
        company=(user or {}).get("company") or (agent or {}).get("companyName"),
        target_language_code=resolved_language,
        opening_line=None,
    )
    call_config_id = register_call_config(call_config)

    response = VoiceResponse()
    connect = Connect()
    stream = Stream(url=build_websocket_url(server_base_url(settings), "/api/twilio/stream"))
    for key, value in build_stream_parameters(
        call_config_id,
        agentId,
        user_id=userId,
        language=resolved_language,
    ).items():
        stream.parameter(name=key, value=value)
    connect.append(stream)
    response.append(connect)
    return HTMLResponse(content=str(response), media_type="application/xml")


@twilio_router.post("/status")
async def api_twilio_status(request: Request) -> JSONResponse:
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    form = {key: values[0] if values else "" for key, values in parse_qs(raw_body, keep_blank_values=True).items()}
    call_sid = str(form.get("CallSid") or "")
    call_status = str(form.get("CallStatus") or "")
    call_duration = str(form.get("CallDuration") or "")
    now = now_iso()

    if not call_sid:
        logger.warning("Ignoring Twilio status callback without CallSid")
        return JSONResponse({}, status_code=200)

    tracked = CALL_STATUS_MAP.get(call_sid)
    if tracked:
        tracked["status"] = call_status
        tracked["updatedAt"] = now
        if call_duration:
            try:
                tracked["durationSeconds"] = int(call_duration)
                record = read_call_log(call_sid)
                if record:
                    record["durationSeconds"] = int(call_duration)
                    record["endReason"] = call_status or record.get("endReason")
                    record["recordingReady"] = resolve_recording_path(call_sid).exists()
                    write_call_log(call_sid, record)
            except ValueError:
                pass
        elif call_status in TERMINAL_STATUSES:
            record = read_call_log(call_sid)
            if record:
                record["endReason"] = call_status or record.get("endReason")
                record["recordingReady"] = resolve_recording_path(call_sid).exists()
                write_call_log(call_sid, record)

        if call_status in TERMINAL_STATUSES:
            if not tracked.get("terminalProcessingQueued"):
                tracked["terminalProcessingQueued"] = True

                async def _terminal_runner() -> None:
                    await process_terminal_call_artifacts(call_sid, tracked=tracked, delay_seconds=2.0)

                asyncio.create_task(_terminal_runner())
            load_or_generate_analysis(call_sid, force_refresh=True)
        persist_call_statuses()
    else:
        CALL_STATUS_MAP[call_sid] = {"status": call_status, "updatedAt": now, "startedAt": now}
        persist_call_statuses()

    return JSONResponse({}, status_code=200)


@twilio_router.get("/call-status/{call_sid}")
async def api_twilio_call_status(call_sid: str, request: Request = None) -> JSONResponse:
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(call_sid)
    settings = get_settings()
    base_url = public_base_url_for_request(settings, request)

    if not tracked:
        if resolve_call_log_path(call_sid).exists():
            return JSONResponse(
                {
                    "callSid": call_sid,
                    "status": "completed",
                    "isTerminal": True,
                    "analysisReady": True,
                    "analysisUrl": f"{base_url}/api/analysis/calls/{call_sid}" if base_url else f"/api/analysis/calls/{call_sid}",
                    "message": "Call completed (loaded from saved log)",
                }
            )
        return JSONResponse({"error": "Call not found or not tracked", "callSid": call_sid}, status_code=404)

    is_terminal = str(tracked.get("status") or "") in TERMINAL_STATUSES
    analysis_ready = resolve_call_log_path(call_sid).exists()
    recording_ready = resolve_recording_path(call_sid).exists()
    response: dict[str, Any] = {
        "callSid": call_sid,
        "status": tracked.get("status"),
        "isTerminal": is_terminal,
        "analysisReady": analysis_ready,
        "recordingReady": recording_ready,
        "agentId": tracked.get("agentId"),
        "userId": tracked.get("userId"),
        "referenceId": tracked.get("referenceId"),
        "startedAt": tracked.get("startedAt"),
        "updatedAt": tracked.get("updatedAt"),
    }
    if analysis_ready:
        response["analysisUrl"] = f"{base_url}/api/analysis/calls/{call_sid}" if base_url else f"/api/analysis/calls/{call_sid}"
    if recording_ready:
        response["recordingUrl"] = build_recording_url(base_url, call_sid, tracked=tracked)
    if tracked.get("durationSeconds") is not None:
        response["durationSeconds"] = tracked.get("durationSeconds")
    if tracked.get("terminalProcessingCompleted") is not None:
        response["terminalProcessingCompleted"] = bool(tracked.get("terminalProcessingCompleted"))
    return JSONResponse(response)


@twilio_router.post("/end")
async def api_twilio_end(payload: EndCallRequest) -> JSONResponse:
    if not payload.callSid:
        return JSONResponse({"error": "callSid is required"}, status_code=400)

    settings = get_settings()
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(payload.callSid, {})
    if settings.dialer_provider == "livekit" or tracked.get("provider") == "livekit":
        room_name = str(tracked.get("roomName") or "").strip()
        if not room_name:
            return JSONResponse({"error": "LiveKit roomName not found for callSid", "callSid": payload.callSid}, status_code=404)
        if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
            return JSONResponse({"error": "LiveKit environment variables not configured. Check .env"}, status_code=500)
        try:
            from livekit import api as lk_api

            lk = lk_api.LiveKitAPI(
                url=settings.livekit_url,
                api_key=settings.livekit_api_key,
                api_secret=settings.livekit_api_secret,
            )
            try:
                await lk.room.delete_room(lk_api.DeleteRoomRequest(room=room_name))
            finally:
                await lk.aclose()
            tracked.update(
                {
                    "status": "completed",
                    "endReason": "user_requested_end",
                    "updatedAt": now_iso(),
                    "terminalProcessingQueued": True,
                }
            )
            CALL_STATUS_MAP[payload.callSid] = tracked
            persist_call_statuses()
            asyncio.create_task(process_terminal_call_artifacts(payload.callSid, tracked=tracked, delay_seconds=0.0))
            return JSONResponse({"success": True, "callSid": payload.callSid, "status": "completed"})
        except Exception as exc:
            logger.exception("Failed to end LiveKit call {}: {}", payload.callSid, exc)
            return JSONResponse({"error": str(exc)}, status_code=500)

    if not settings.twilio_account_sid or not settings.twilio_auth_token:
        return JSONResponse({"error": "Twilio environment variables not configured. Check .env"}, status_code=500)

    try:
        client = Client(settings.twilio_account_sid, settings.twilio_auth_token)
        call = client.calls(payload.callSid).update(status="completed")
        return JSONResponse({"success": True, "callSid": call.sid, "status": call.status})
    except Exception as exc:
        return JSONResponse({"error": str(exc)}, status_code=500)


@twilio_router.get("/recording/{call_sid}")
async def api_twilio_recording(call_sid: str):
    wav_path = resolve_recording_path(call_sid)
    if not wav_path.exists():
        return JSONResponse({"error": "Recording not found", "callSid": call_sid}, status_code=404)
    return FileResponse(
        path=str(wav_path),
        media_type="audio/wav",
        filename=f"{call_sid}.wav",
    )


@twilio_router.websocket("/stream")
async def api_twilio_stream(websocket: WebSocket) -> None:
    logger.info(
        "Incoming websocket request path={} client={}",
        websocket.url.path,
        websocket.client.host if websocket.client else "unknown",
    )
    await run_twilio_websocket_flow(websocket)


@analysis_router.get("/types")
async def api_analysis_types() -> JSONResponse:
    types = load_analysis_types()
    return JSONResponse(
        {
            "total": len(types),
            "types": [{"id": item.get("id"), "name": item.get("name"), "description": item.get("description")} for item in types],
        }
    )


@analysis_router.post("/analyze")
async def api_analysis_analyze(payload: AnalyzeCallRequest, request: Request = None) -> JSONResponse:
    if not payload.callSid:
        return JSONResponse({"error": "callSid is required"}, status_code=400)
    if payload.classificationId and not get_classification_type(payload.classificationId):
        return JSONResponse(
            {
                "error": f'Invalid classificationId: "{payload.classificationId}"',
                "availableTypes": [item.get("id") for item in load_analysis_types()],
            },
            status_code=400,
        )
    analysis = load_or_generate_analysis(payload.callSid, payload.classificationId)
    if not analysis:
        return JSONResponse({"error": "Call log not found", "callSid": payload.callSid}, status_code=404)
    settings = get_settings()
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(payload.callSid, {})
    if analysis["metadata"].get("recordingUrl"):
        analysis["metadata"]["recordingUrl"] = build_recording_url(
            public_base_url_for_request(settings, request),
            payload.callSid,
            tracked=tracked,
        )
    return JSONResponse(analysis)


@analysis_router.get("/calls")
async def api_analysis_calls(agentId: Optional[str] = None, limit: int = 50, request: Request = None) -> JSONResponse:
    settings = get_settings()
    clamped_limit = max(1, min(int(limit), 200))
    return JSONResponse(list_call_summaries(agentId, clamped_limit, public_base_url_for_request(settings, request)))


@analysis_router.get("/calls/{call_sid}")
async def api_analysis_call_detail(
    call_sid: str,
    classificationId: Optional[str] = None,
    request: Request = None,
) -> JSONResponse:
    if classificationId and not get_classification_type(classificationId):
        return JSONResponse(
            {
                "error": f'Invalid classificationId: "{classificationId}"',
                "availableTypes": [item.get("id") for item in load_analysis_types()],
            },
            status_code=400,
        )
    analysis = load_or_generate_analysis(call_sid, classificationId)
    if not analysis:
        return JSONResponse({"error": "Call log not found", "callSid": call_sid}, status_code=404)
    settings = get_settings()
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(call_sid, {})
    if analysis["metadata"].get("recordingUrl"):
        analysis["metadata"]["recordingUrl"] = build_recording_url(
            public_base_url_for_request(settings, request),
            call_sid,
            tracked=tracked,
        )
    return JSONResponse(analysis)


@analysis_router.get("/overview")
async def api_analysis_overview(agentId: Optional[str] = None, classificationId: Optional[str] = None) -> JSONResponse:
    if classificationId and not get_classification_type(classificationId):
        return JSONResponse(
            {
                "error": f'Invalid classificationId: "{classificationId}"',
                "availableTypes": [item.get("id") for item in load_analysis_types()],
            },
            status_code=400,
        )
    return JSONResponse(build_overview(agentId, classificationId))


app.include_router(router)
app.include_router(agents_router)
app.include_router(twilio_router)
app.include_router(a1routes_router)
app.include_router(prudent_router)
app.include_router(analysis_router)


@app.websocket("/")
@app.websocket("/ws")
@app.websocket("/ws/ibd")
@app.websocket("/ws/obd")
@app.websocket("/ibd")
@app.websocket("/ibd/ws")
@app.websocket("/api/ibd/ws")
@app.websocket("/api/ibd/stream")
@app.websocket("/api/vi/ibd/ws")
@app.websocket("/api/vi/ibd/stream")
@app.websocket("/prudent/ws")
@app.websocket("/prd/ws")
@app.websocket("/api/prudent/stream")
@app.websocket("/api/prudent/ws")
@app.websocket("/stream")
async def app_level_websocket_handler(websocket: WebSocket) -> None:
    await prudent_websocket_handler(websocket)


@prudent_router.websocket("/stream")
@prudent_router.websocket("/ws")
@prudent_router.websocket("/ibd")
@prudent_router.websocket("/ibd/ws")
@prudent_router.websocket("/ibd/stream")
async def prudent_router_websocket_stream(websocket: WebSocket) -> None:
    await prudent_websocket_handler(websocket)

