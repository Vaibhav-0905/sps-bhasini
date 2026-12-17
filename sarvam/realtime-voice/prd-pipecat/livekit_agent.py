"""
LiveKit Agent Worker - Feat Systems Voice AI
=============================================
This module runs as a standalone LiveKit agent worker process.
It connects to LiveKit Cloud and automatically joins rooms created
by inbound SIP calls (from A1Routes via LiveKit SIP trunking).

How it works
------------
1. A customer calls our DID.
2. A1Routes forwards the PSTN call to LiveKit's SIP URI via the
   configured Inbound SIP Trunk.
3. LiveKit creates a room (e.g. "call-abc123") via a Dispatch Rule.
4. LiveKit dispatches this agent worker into that room.
5. This worker creates a LiveKitTransport and wires up the full
   Pipecat AI pipeline (Sarvam STT -> Gemini LLM -> Sarvam TTS).
6. The AI agent handles the conversation until call end.

Running
-------
Start alongside the FastAPI server:

    python livekit_agent.py start

Or in development with auto-reload:

    python livekit_agent.py start --dev

Environment variables required
-------------------------------
  LIVEKIT_URL          wss://your-project.livekit.cloud
  LIVEKIT_API_KEY      <from LiveKit Cloud dashboard>
  LIVEKIT_API_SECRET   <from LiveKit Cloud dashboard>
  SARVAM_API_KEY       <Sarvam AI subscription key>
  GEMINI_API_KEY       <Google Gemini API key>
  PRD_STT_MODEL        saaras:v3   (default)
  PRD_STT_MODE         codemix     (default)
  PRD_TTS_MODEL        bulbul:v3   (default)
  PRD_LLM_MODEL        gemini-2.5-flash  (default)
  PRD_SYSTEM_PROMPT    <optional custom system prompt>
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from dotenv import load_dotenv
from loguru import logger

load_dotenv(override=False)

_LOG_DIR = Path(__file__).resolve().parent / "logs"
try:
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger.add(
        _LOG_DIR / "livekit-agent-worker.log",
        rotation="20 MB",
        retention=5,
        enqueue=True,
        backtrace=True,
        diagnose=False,
    )
except Exception as exc:
    logger.warning("Failed to attach LiveKit agent file logger: {}", exc)

# ---------------------------------------------------------------------------
# LiveKit Agents SDK
# ---------------------------------------------------------------------------
try:
    from livekit import agents, rtc
    from livekit.agents import (
        AgentSession,
        AutoSubscribe,
        JobContext,
        WorkerOptions,
        cli,
    )
    _LIVEKIT_AGENTS_AVAILABLE = True
except ImportError:
    _LIVEKIT_AGENTS_AVAILABLE = False
    logger.warning(
        "livekit-agents package not found. "
        "Install with: pip install livekit-agents"
    )

# ---------------------------------------------------------------------------
# Pipecat LiveKit transport
# ---------------------------------------------------------------------------
try:
    from pipecat.transports.livekit.transport import LiveKitTransport, LiveKitParams
    _LIVEKIT_TRANSPORT_AVAILABLE = True
except ImportError:
    try:
        from pipecat.transports.services.livekit import LiveKitTransport, LiveKitParams
        _LIVEKIT_TRANSPORT_AVAILABLE = True
    except ImportError:
        _LIVEKIT_TRANSPORT_AVAILABLE = False
        logger.warning(
            "pipecat livekit transport not found. "
            "Install with: pip install pipecat-ai[livekit]"
        )

# ---------------------------------------------------------------------------
# Pipecat core (reuse same services as main.py)
# ---------------------------------------------------------------------------
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (
    Frame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMRunFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    TTSAudioRawFrame,
    TTSSpeakFrame,
    TTSTextFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
    TranscriptionFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.processors.aggregators.llm_context import LLMContext
from pipecat.processors.aggregators.llm_response_universal import (
    LLMAssistantAggregatorParams,
    LLMContextAggregatorPair,
    LLMUserAggregatorParams,
)
from pipecat.services.google.llm import GoogleLLMService
from pipecat.services.sarvam.stt import SarvamSTTService
from pipecat.services.sarvam.tts import SarvamTTSService
from pipecat.services.tts_service import TextAggregationMode
from pipecat.turns.user_mute import MuteUntilFirstBotCompleteUserMuteStrategy
from pipecat.turns.user_stop import SpeechTimeoutUserTurnStopStrategy
from pipecat.turns.user_turn_strategies import UserTurnStrategies

# Import from main.py - reuse existing pipeline building blocks
from agent_catalog import (
    build_agent_system_prompt,
    get_agent as get_prd_agent,
    load_prd_agents,
    render_opening_line,
    resolve_preferred_language,
    resolve_speaker,
)
from agent_profiles import (
    is_bulbul_v4,
    map_speaker_to_v4,
)
from call_capture import CallRecorder
from call_capture import (
    AssistantTranscriptTapProcessor,
    AudioTapProcessor,
    CallerFloorState,
    FrameDebugTraceProcessor,
    UserTranscriptTapProcessor,
)
from call_control import AssistantEndCallTagProcessor, PendingCallEndState
from compat_store import (
    CALL_STATUS_MAP,
    build_call_customer_context,
    ensure_runtime_dirs,
    load_persisted_call_statuses,
    now_iso,
    persist_call_statuses,
    resolve_call_log_path,
    resolve_recording_path,
)
from conversation_controls import (
    BackchannelAwareMinWordsUserTurnStartStrategy,
    DynamicSarvamReplyLanguageProcessor,
    LanguageLockDetectorProcessor,
    LanguageLockState,
    ReplyLanguageInstructionProcessor,
)
from main import (
    CallerSpeechWarmupProcessor,
    DeferredStartSarvamSTTService,
    DeferredStartSarvamTTSService,
    InitialGreetingTranscriptionGuard,
    process_terminal_call_artifacts,
    resolve_call_options,
    resolve_initial_bot_action,
)


# ---------------------------------------------------------------------------
# Settings helpers (mirrors main.py approach without lru_cache lock issues)
# ---------------------------------------------------------------------------

def _require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid float env {}={!r}; using {}", name, os.getenv(name), default)
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid int env {}={!r}; using {}", name, os.getenv(name), default)
        return default


def _first_env(*names: str) -> Optional[str]:
    for name in names:
        val = os.getenv(name)
        if val:
            return val
    return None


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _preview(value: Any, *, limit: int = 500) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        text = str(value)
    return text if len(text) <= limit else text[:limit] + "...<truncated>"


def _enum_name(enum_type: Any, value: Any) -> str:
    if value is None:
        return "unknown"
    name = getattr(value, "name", None)
    if name:
        return str(name)
    try:
        if enum_type is not None and hasattr(enum_type, "Name"):
            return str(enum_type.Name(int(value)))
    except Exception:
        pass
    return str(value)


def _participant_network_fields(participant: Any, *, caller_identity: str) -> dict[str, Any]:
    rtc_module = globals().get("rtc")
    identity = str(getattr(participant, "identity", "") or "")
    name = str(getattr(participant, "name", "") or "")
    role = "caller" if identity and identity == str(caller_identity) else "participant"
    if identity.startswith("agent-"):
        role = "agent"
    return {
        "participantIdentity": identity or None,
        "participantName": name or None,
        "participantRole": role,
        "participantKind": _enum_name(getattr(rtc_module, "ParticipantKind", None), getattr(participant, "kind", None)),
    }


_TRAILING_FRAGMENT_WORDS = {
    "and",
    "or",
    "but",
    "because",
    "so",
    "then",
    "like",
    "that",
    "aur",
    "ya",
    "but",
    "lekin",
    "par",
    "ki",
    "to",
    "phir",
    "matlab",
    "और",
    "या",
    "लेकिन",
    "पर",
    "कि",
    "तो",
    "फिर",
    "मतलब",
    "कोई",
    "आणि",
    "किंवा",
    "पण",
    "की",
    "तर",
    "म्हणजे",
    "पછી",
    "પણ",
    "કે",
    "અને",
    "ஆனால்",
    "மற்றும்",
    "என்று",
}
_SHORT_COMPLETE_TURNS = {
    "yes",
    "no",
    "ok",
    "okay",
    "haan",
    "nahi",
    "नहीं",
    "नही",
    "हाँ",
    "हा",
    "जी",
    "हो",
    "नाही",
    "ठीक है",
    "ठीक",
}


def _turn_completion_decision(text: str, *, min_words: int = 5) -> tuple[bool, str, int]:
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return False, "empty", 0

    lowered = cleaned.lower()
    tokens = [
        token.strip(" \t\r\n.,!?;:।॥…\"'`()[]{}").lower()
        for token in lowered.split()
        if token.strip(" \t\r\n.,!?;:।॥…\"'`()[]{}")
    ]
    word_count = len(tokens)
    if lowered in _SHORT_COMPLETE_TURNS or (word_count == 1 and tokens[0] in _SHORT_COMPLETE_TURNS):
        return True, "short_complete", word_count
    if lowered.endswith((",", "...", "…")):
        return False, "trailing_pause_marker", word_count
    if tokens and tokens[-1] in _TRAILING_FRAGMENT_WORDS:
        return False, "trailing_connector", word_count
    if cleaned[-1] in ".!?؟।॥":
        return True, "terminal_punctuation", word_count
    if word_count >= max(1, min_words):
        return True, "enough_words", word_count
    return False, "short_fragment", word_count


def _caller_turn_text(text: str) -> str:
    cleaned = str(text or "").strip()
    for marker in ("Caller content:", "Caller said:"):
        if marker in cleaned:
            return cleaned.rsplit(marker, 1)[-1].strip()
    return cleaned


def _opening_min_audio_ms(text: str) -> int:
    explicit = _env_int("PRD_OPENING_TTS_MIN_AUDIO_MS", 0)
    if explicit > 0:
        return explicit
    return max(1200, min(5000, len(str(text or "").strip()) * 35))


class CallerFloorTrackerProcessor(FrameProcessor):
    def __init__(self, *, floor_state: CallerFloorState, recorder: CallRecorder, **kwargs):
        super().__init__(**kwargs)
        self._floor_state = floor_state
        self._recorder = recorder

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, UserStartedSpeakingFrame):
                self._floor_state.note_user_started()
                self._recorder.add_turn_event("caller_started", **self._floor_state.snapshot())
            elif isinstance(frame, UserStoppedSpeakingFrame):
                self._floor_state.note_user_stopped()
                self._recorder.add_turn_event("caller_stopped", **self._floor_state.snapshot())
            elif isinstance(frame, TranscriptionFrame):
                self._floor_state.note_transcript(str(getattr(frame, "text", "") or ""))

        await self.push_frame(frame, direction)


class CallerAwareSpeechTimeoutUserTurnStopStrategy(SpeechTimeoutUserTurnStopStrategy):
    def __init__(
        self,
        *,
        floor_state: CallerFloorState,
        recorder: CallRecorder,
        user_speech_timeout: float = 0.6,
        **kwargs,
    ):
        super().__init__(user_speech_timeout=user_speech_timeout, **kwargs)
        self._floor_state = floor_state
        self._recorder = recorder
        self._defer_count = 0
        self._complete_min_words = max(1, _env_int("PRD_TURN_COMPLETE_MIN_WORDS", 5))
        self._ambiguous_hold_ms = max(0, _env_int("PRD_TURN_AMBIGUOUS_HOLD_MS", 350))

    async def _handle_vad_user_started_speaking(self, frame):
        self._defer_count = 0
        self._floor_state.note_user_started()
        self._recorder.add_turn_event("vad_user_started", **self._floor_state.snapshot())
        await super()._handle_vad_user_started_speaking(frame)

    async def _handle_vad_user_stopped_speaking(self, frame):
        self._floor_state.note_user_stopped()
        self._recorder.add_turn_event(
            "vad_user_stopped",
            vadStopSecs=getattr(frame, "stop_secs", None),
            **self._floor_state.snapshot(),
        )
        await super()._handle_vad_user_stopped_speaking(frame)

    async def _handle_transcription(self, frame: TranscriptionFrame):
        self._floor_state.note_transcript(str(getattr(frame, "text", "") or ""))
        await super()._handle_transcription(frame)
        if str(getattr(frame, "text", "") or "").strip() and not getattr(frame, "finalized", False):
            self._transcript_finalized = True
            await self._maybe_trigger_user_turn_stopped()

    async def _maybe_trigger_user_turn_stopped(self):
        if getattr(self, "_vad_user_speaking", False) or not getattr(self, "_text", ""):
            await super()._maybe_trigger_user_turn_stopped()
            return

        text_so_far = getattr(self, "_text", "")
        caller_text = _caller_turn_text(text_so_far)
        complete, completion_reason, word_count = _turn_completion_decision(
            caller_text, min_words=self._complete_min_words
        )
        floor_snapshot = self._floor_state.snapshot()
        completion_fields = {
            "turnComplete": complete,
            "turnCompletionReason": completion_reason,
            "turnWordCount": word_count,
            "turnCompleteMinWords": self._complete_min_words,
            "turnAmbiguousHoldMs": self._ambiguous_hold_ms,
            "callerTextForTurn": caller_text,
        }
        if getattr(self, "_transcript_finalized", False) and complete and not floor_snapshot.get("userSpeaking"):
            if getattr(self, "_timeout_task", None):
                await self.task_manager.cancel_task(self._timeout_task)
                self._timeout_task = None
            self._floor_state.mark_turn_released("complete_fast_path")
            release_snapshot = self._floor_state.snapshot()
            self._recorder.add_turn_event(
                "turn_stop_allowed",
                reason="complete_fast_path",
                textSoFar=text_so_far,
                transcriptFinalized=getattr(self, "_transcript_finalized", None),
                **completion_fields,
                **release_snapshot,
            )
            self._defer_count = 0
            await self.trigger_user_turn_stopped()
            return

        ambiguous_ready = (
            completion_reason == "short_fragment"
            and self._defer_count > 0
            and not floor_snapshot.get("userSpeaking")
        )
        if floor_snapshot.get("callerOwnsFloor") and not ambiguous_ready:
            wait_ms = int(floor_snapshot.get("msUntilClear") or 0)
            if completion_reason == "short_fragment":
                wait_ms = min(wait_ms, self._ambiguous_hold_ms)
            wait_s = max(0.05, wait_ms / 1000)
            self._defer_count += 1
            self._recorder.add_turn_event(
                "turn_stop_deferred",
                reason="turn_ambiguous" if completion_reason == "short_fragment" else "caller_floor_active",
                retryInSeconds=round(wait_s, 3),
                deferCount=self._defer_count,
                textSoFar=text_so_far,
                transcriptFinalized=getattr(self, "_transcript_finalized", None),
                **completion_fields,
                **floor_snapshot,
            )
            if getattr(self, "_timeout_task", None) is None:
                self._timeout_task = self.task_manager.create_task(
                    self._timeout_handler(wait_s), f"{self}::_caller_floor_retry"
                )
            return

        release_reason = "ambiguous_hold_elapsed" if ambiguous_ready else "caller_floor_clear"
        self._floor_state.mark_turn_released(release_reason)
        self._recorder.add_turn_event(
            "turn_stop_allowed",
            reason=release_reason,
            textSoFar=text_so_far,
            transcriptFinalized=getattr(self, "_transcript_finalized", None),
            **completion_fields,
            **self._floor_state.snapshot(),
        )
        self._defer_count = 0
        await super()._maybe_trigger_user_turn_stopped()


class AssistantResponseGateProcessor(FrameProcessor):
    def __init__(self, *, floor_state: CallerFloorState, recorder: CallRecorder, **kwargs):
        super().__init__(**kwargs)
        self._floor_state = floor_state
        self._recorder = recorder
        self._response_open = False
        self._started_pushed = False
        self._dropping = False
        self._drop_logged = False

    def _drop_response(self, reason: str) -> None:
        self._dropping = True
        if not self._drop_logged:
            self._drop_logged = True
            self._recorder.add_turn_event(
                "bot_response_discarded",
                reason=reason,
                layer="llm_to_tts",
                **self._floor_state.snapshot(),
            )

    def _reset(self) -> None:
        self._response_open = False
        self._started_pushed = False
        self._dropping = False
        self._drop_logged = False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, UserStartedSpeakingFrame) and self._response_open:
            should_interrupt = not self._drop_logged
            self._drop_response("caller_started_during_llm_response")
            if should_interrupt:
                await self.push_frame(InterruptionFrame(), direction)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseStartFrame):
            self._reset()
            self._response_open = True
            if self._floor_state.caller_owns_floor():
                self._drop_response("caller_floor_active_at_llm_start")
                return
            self._started_pushed = True
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMTextFrame):
            if self._dropping or self._floor_state.caller_owns_floor():
                self._drop_response("caller_floor_active_during_llm_text")
                return
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, LLMFullResponseEndFrame):
            should_push_end = self._started_pushed
            if self._dropping:
                self._recorder.add_turn_event(
                    "bot_response_drop_completed",
                    layer="llm_to_tts",
                    pushedStart=should_push_end,
                    **self._floor_state.snapshot(),
                )
            self._reset()
            if should_push_end:
                await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)


class BotSpeechGateProcessor(FrameProcessor):
    def __init__(self, *, floor_state: CallerFloorState, recorder: CallRecorder, **kwargs):
        super().__init__(**kwargs)
        self._floor_state = floor_state
        self._recorder = recorder
        self._tts_open = False
        self._started_pushed = False
        self._dropping = False
        self._drop_logged = False

    def _drop_audio(self, reason: str) -> None:
        self._dropping = True
        if not self._drop_logged:
            self._drop_logged = True
            self._recorder.add_turn_event(
                "bot_audio_blocked",
                reason=reason,
                layer="tts_to_transport",
                **self._floor_state.snapshot(),
            )

    def _reset(self) -> None:
        self._tts_open = False
        self._started_pushed = False
        self._dropping = False
        self._drop_logged = False

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction != FrameDirection.DOWNSTREAM:
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, UserStartedSpeakingFrame) and self._tts_open:
            should_interrupt = not self._drop_logged
            self._drop_audio("caller_started_during_tts")
            if should_interrupt:
                await self.push_frame(InterruptionFrame(), direction)
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TTSStartedFrame):
            self._reset()
            self._tts_open = True
            if self._floor_state.caller_owns_floor():
                self._drop_audio("caller_floor_active_at_tts_start")
                return
            self._started_pushed = True
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, (TTSTextFrame, TTSAudioRawFrame)):
            if self._dropping or self._floor_state.caller_owns_floor():
                self._drop_audio("caller_floor_active_during_tts")
                return
            await self.push_frame(frame, direction)
            return

        if isinstance(frame, TTSStoppedFrame):
            should_push_stop = self._started_pushed
            if self._dropping:
                self._recorder.add_turn_event(
                    "bot_audio_block_completed",
                    layer="tts_to_transport",
                    pushedStart=should_push_stop,
                    **self._floor_state.snapshot(),
                )
            self._reset()
            if should_push_stop:
                await self.push_frame(frame, direction)
            return

        await self.push_frame(frame, direction)


class OutputAudioDrainState:
    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._last_output_at: Optional[float] = None

    def note_output_audio(self) -> None:
        self._last_output_at = self._clock()

    @property
    def has_output_audio(self) -> bool:
        return self._last_output_at is not None

    def seconds_since_output(self) -> Optional[float]:
        if self._last_output_at is None:
            return None
        return max(0.0, self._clock() - self._last_output_at)

    async def wait_for_quiet(self, *, quiet_seconds: float, timeout_seconds: float) -> float:
        if self._last_output_at is None or quiet_seconds <= 0 or timeout_seconds <= 0:
            return 0.0
        started = self._clock()
        while self._clock() - started < timeout_seconds:
            since = self.seconds_since_output()
            if since is not None and since >= quiet_seconds:
                return self._clock() - started
            await asyncio.sleep(min(0.05, max(0.0, quiet_seconds - float(since or 0.0))))
        return self._clock() - started


class OutputAudioDrainMarkerProcessor(FrameProcessor):
    def __init__(self, *, drain_state: OutputAudioDrainState, **kwargs):
        super().__init__(**kwargs)
        self._drain_state = drain_state

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if direction == FrameDirection.DOWNSTREAM and isinstance(frame, OutputAudioRawFrame):
            self._drain_state.note_output_audio()
        await self.push_frame(frame, direction)


class LiveKitCallEndAfterSpeechProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        state: PendingCallEndState,
        call_sid: str,
        room_name: str,
        caller_identity: str,
        output_drain_state: Optional[OutputAudioDrainState] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._state = state
        self._call_sid = call_sid
        self._room_name = room_name
        self._caller_identity = caller_identity
        self._drain_seconds = max(0.0, _env_float("LIVEKIT_END_CALL_DRAIN_SECONDS", 1.5))
        self._output_drain_state = output_drain_state
        self._output_quiet_seconds = max(0.0, _env_float("LIVEKIT_END_CALL_OUTPUT_QUIET_SECONDS", 0.8))
        self._output_wait_timeout_seconds = max(0.0, _env_float("LIVEKIT_END_CALL_OUTPUT_WAIT_TIMEOUT_SECONDS", 5.0))
        self._end_call_task: Optional[asyncio.Task] = None

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if direction == FrameDirection.DOWNSTREAM:
            if isinstance(frame, (InterruptionFrame, UserStartedSpeakingFrame)) and self._state.has_pending:
                cancelled_reason = self._state.cancel()
                logger.info(
                    "Cancelled pending LiveKit end-call action for room={} because caller interrupted reason={}",
                    self._room_name,
                    cancelled_reason,
                )
            elif isinstance(frame, TTSStoppedFrame):
                reason = self._state.take()
                if reason:
                    logger.info(
                        "Executing LiveKit bot end-call action for room={} reason={}",
                        self._room_name,
                        reason,
                    )
                    self._end_call_task = asyncio.create_task(self._end_call(reason))

        await self.push_frame(frame, direction)

    async def _end_call(self, reason: str) -> None:
        try:
            if self._output_drain_state and self._output_drain_state.has_output_audio:
                waited = await self._output_drain_state.wait_for_quiet(
                    quiet_seconds=self._output_quiet_seconds,
                    timeout_seconds=self._output_wait_timeout_seconds,
                )
                logger.info(
                    "Waited {:.3f}s for LiveKit output audio drain before end-call room={} reason={} quiet_target={:.2f}s last_output_age={}",
                    waited,
                    self._room_name,
                    reason,
                    self._output_quiet_seconds,
                    self._output_drain_state.seconds_since_output(),
                )
            if self._drain_seconds > 0:
                logger.info(
                    "Waiting {:.2f}s before LiveKit end-call action for room={} reason={}",
                    self._drain_seconds,
                    self._room_name,
                    reason,
                )
                await asyncio.sleep(self._drain_seconds)

            from livekit import api as lk_api

            lk = lk_api.LiveKitAPI(
                url=_require_env("LIVEKIT_URL"),
                api_key=_require_env("LIVEKIT_API_KEY"),
                api_secret=_require_env("LIVEKIT_API_SECRET"),
            )
            try:
                if self._caller_identity:
                    await lk.room.remove_participant(
                        lk_api.RoomParticipantIdentity(
                            room=self._room_name,
                            identity=self._caller_identity,
                        )
                    )
                else:
                    await lk.room.delete_room(lk_api.DeleteRoomRequest(room=self._room_name))
            finally:
                await lk.aclose()

            load_persisted_call_statuses()
            tracked = CALL_STATUS_MAP.get(self._call_sid, {})
            tracked.update(
                {
                    "status": "completed",
                    "endReason": reason,
                    "updatedAt": now_iso(),
                    "terminalProcessingQueued": True,
                    "provider": "livekit",
                }
            )
            CALL_STATUS_MAP[self._call_sid] = tracked
            persist_call_statuses()
            logger.info("Completed LiveKit bot-driven call end for room={} reason={}", self._room_name, reason)
        except Exception as exc:
            logger.exception(
                "Failed LiveKit bot-driven call end for room={} reason={} error={}",
                self._room_name,
                reason,
                exc,
            )


def _default_speaker() -> str:
    profile = (os.getenv("VOICE_TTS_PROFILE") or "").strip().lower()
    if profile == "male":
        return "shubh"
    return "simran"


def _livekit_agent_name() -> str:
    return (os.getenv("LIVEKIT_AGENT_NAME") or "inbound-agent").strip() or "inbound-agent"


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


# ---------------------------------------------------------------------------
# Shared Google client (mirrors main.py's _get_or_create_shared_google_client)
# ---------------------------------------------------------------------------
_SHARED_GOOGLE_CLIENT = None
_SHARED_GOOGLE_CLIENT_CREATED_AT: Optional[float] = None
_SHARED_GOOGLE_CLIENT_LOOP_ID: Optional[int] = None
_SHARED_GOOGLE_CLIENT_API_KEY: Optional[str] = None
_SHARED_GOOGLE_CLIENT_GENERATION = 0
_GEMINI_STREAM_REQUEST_SEQUENCE = 0


def _current_loop_id() -> Optional[int]:
    try:
        return id(asyncio.get_running_loop())
    except RuntimeError:
        return None


def _google_client_max_age_seconds() -> float:
    return max(0.0, _env_float("PRD_GEMINI_CLIENT_MAX_AGE_SECONDS", 1800.0))


def _google_client_expired() -> bool:
    if _SHARED_GOOGLE_CLIENT_CREATED_AT is None:
        return True
    max_age = _google_client_max_age_seconds()
    return bool(max_age and time.monotonic() - _SHARED_GOOGLE_CLIENT_CREATED_AT >= max_age)


def _close_google_client(client: Any) -> None:
    close = getattr(client, "close", None)
    if callable(close):
        try:
            close()
        except Exception as exc:
            logger.warning("Failed to close stale Gemini client: {}", exc)


def _get_google_client(
    api_key: str,
    *,
    loop_id: Optional[int] = None,
    http_options: Optional[Any] = None,
    force_refresh: bool = False,
    source: str = "runtime",
):
    global _SHARED_GOOGLE_CLIENT, _SHARED_GOOGLE_CLIENT_CREATED_AT, _SHARED_GOOGLE_CLIENT_LOOP_ID
    global _SHARED_GOOGLE_CLIENT_API_KEY, _SHARED_GOOGLE_CLIENT_GENERATION
    loop_mismatch = (
        loop_id is not None
        and _SHARED_GOOGLE_CLIENT_LOOP_ID is not None
        and _SHARED_GOOGLE_CLIENT_LOOP_ID != loop_id
    )
    should_refresh = (
        force_refresh
        or _SHARED_GOOGLE_CLIENT is None
        or _SHARED_GOOGLE_CLIENT_API_KEY != api_key
        or loop_mismatch
        or _google_client_expired()
    )
    if should_refresh:
        previous = _SHARED_GOOGLE_CLIENT
        if previous is not None:
            _close_google_client(previous)
        from google import genai
        started_at = time.perf_counter()
        _SHARED_GOOGLE_CLIENT = genai.Client(api_key=api_key, http_options=http_options)
        _SHARED_GOOGLE_CLIENT_CREATED_AT = time.monotonic()
        _SHARED_GOOGLE_CLIENT_LOOP_ID = loop_id
        _SHARED_GOOGLE_CLIENT_API_KEY = api_key
        _SHARED_GOOGLE_CLIENT_GENERATION += 1
        logger.info(
            "LiveKit Gemini client created generation={} source={} elapsed={:.3f}s loop_id={}",
            _SHARED_GOOGLE_CLIENT_GENERATION,
            source,
            time.perf_counter() - started_at,
            loop_id,
        )
    elif loop_id is not None and _SHARED_GOOGLE_CLIENT_LOOP_ID is None:
        _SHARED_GOOGLE_CLIENT_LOOP_ID = loop_id
    return _SHARED_GOOGLE_CLIENT


def _reset_google_client() -> None:
    global _SHARED_GOOGLE_CLIENT, _SHARED_GOOGLE_CLIENT_CREATED_AT, _SHARED_GOOGLE_CLIENT_LOOP_ID, _SHARED_GOOGLE_CLIENT_API_KEY
    if _SHARED_GOOGLE_CLIENT is not None:
        _close_google_client(_SHARED_GOOGLE_CLIENT)
    _SHARED_GOOGLE_CLIENT = None
    _SHARED_GOOGLE_CLIENT_CREATED_AT = None
    _SHARED_GOOGLE_CLIENT_LOOP_ID = None
    _SHARED_GOOGLE_CLIENT_API_KEY = None


def _next_gemini_stream_request_id() -> int:
    global _GEMINI_STREAM_REQUEST_SEQUENCE
    _GEMINI_STREAM_REQUEST_SEQUENCE += 1
    return _GEMINI_STREAM_REQUEST_SEQUENCE


def _safe_len(value: Any) -> Optional[int]:
    try:
        return len(value)  # type: ignore[arg-type]
    except Exception:
        return None


def _text_preview(value: Any, limit: int = 260) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _summarize_gemini_params(params: Any) -> dict[str, Any]:
    messages = params.get("messages", []) if isinstance(params, dict) else []
    system_instruction = params.get("system_instruction") if isinstance(params, dict) else None
    tools = params.get("tools") if isinstance(params, dict) else None
    last_message = messages[-1] if isinstance(messages, list) and messages else None
    return {
        "message_count": _safe_len(messages),
        "system_chars": len(str(system_instruction or "")),
        "tools_count": _safe_len(tools) or 0,
        "last_message_type": type(last_message).__name__ if last_message is not None else None,
        "last_message_preview": _text_preview(last_message),
    }


def _google_client_snapshot(client: Any) -> dict[str, Any]:
    api_client = getattr(client, "_api_client", None)
    aiohttp_session = getattr(api_client, "_aiohttp_session", None)
    httpx_client = getattr(api_client, "_async_httpx_client", None)
    use_aiohttp = None
    try:
        use_aiohttp = bool(api_client._use_aiohttp()) if api_client is not None else None
    except Exception as exc:
        use_aiohttp = f"error:{type(exc).__name__}"
    connector = getattr(aiohttp_session, "connector", None)
    return {
        "pid": os.getpid(),
        "client_generation": _SHARED_GOOGLE_CLIENT_GENERATION,
        "client_loop_id": _SHARED_GOOGLE_CLIENT_LOOP_ID,
        "current_loop_id": _current_loop_id(),
        "client_age_s": (
            round(time.monotonic() - _SHARED_GOOGLE_CLIENT_CREATED_AT, 3)
            if _SHARED_GOOGLE_CLIENT_CREATED_AT is not None
            else None
        ),
        "client_type": type(client).__name__ if client is not None else None,
        "api_client_type": type(api_client).__name__ if api_client is not None else None,
        "use_aiohttp": use_aiohttp,
        "aiohttp_session_type": type(aiohttp_session).__name__ if aiohttp_session is not None else None,
        "aiohttp_session_closed": getattr(aiohttp_session, "closed", None),
        "aiohttp_connector_closed": getattr(connector, "closed", None),
        "httpx_client_type": type(httpx_client).__name__ if httpx_client is not None else None,
        "httpx_client_closed": getattr(httpx_client, "is_closed", None),
    }


def _prewarm_google_client_for_worker() -> None:
    api_key = _first_env("GOOGLE_API_KEY", "GEMINI_API_KEY")
    if not api_key:
        return
    started_at = time.perf_counter()
    _get_google_client(api_key, loop_id=_current_loop_id(), source="worker_prewarm")
    logger.info(
        "LiveKit worker Gemini client prewarmed in {:.3f}s",
        time.perf_counter() - started_at,
    )


def _prewarm_livekit_job_process(proc: Any) -> None:
    _prewarm_google_client_for_worker()
    userdata = getattr(proc, "userdata", None)
    if isinstance(userdata, dict):
        userdata["gemini_client_generation"] = _SHARED_GOOGLE_CLIENT_GENERATION
        userdata["gemini_client_created_at"] = _SHARED_GOOGLE_CLIENT_CREATED_AT


class _SharedClientGoogleLLMService(GoogleLLMService):
    """Reuses a single genai.Client across calls (mirrors main.py)."""

    def set_diagnostic_context(self, *, call_sid: str, room_name: str) -> None:
        self._diagnostic_call_sid = call_sid
        self._diagnostic_room_name = room_name

    def create_client(self):
        self._client = _get_google_client(
            self._api_key,
            loop_id=_current_loop_id(),
            http_options=getattr(self, "_http_options", None),
            source="service_init",
        )

    async def _close_client(self):
        return None

    async def _stream_content(self, params):
        request_id = _next_gemini_stream_request_id()
        request_started = time.perf_counter()
        call_sid = getattr(self, "_diagnostic_call_sid", None)
        room_name = getattr(self, "_diagnostic_room_name", None)
        model = getattr(getattr(self, "_settings", None), "model", None)
        self._client = _get_google_client(
            self._api_key,
            loop_id=_current_loop_id(),
            http_options=getattr(self, "_http_options", None),
            source="stream_start",
        )
        logger.info(
            "LiveKit Gemini stream request: request_id={} call_sid={} room={} model={} params={} client={}",
            request_id,
            call_sid,
            room_name,
            model,
            _summarize_gemini_params(params),
            _google_client_snapshot(getattr(self, "_client", None)),
        )

        async def _diagnose_stream(response, *, attempt: int, stats: dict[str, Any]):
            stats.update(
                {
                    "chunks": 0,
                    "empty_candidate_chunks": 0,
                    "candidates": 0,
                    "parts": 0,
                    "text_parts": 0,
                    "first_chunk_ms": None,
                    "prompt_feedback": [],
                    "model_versions": [],
                    "response_ids": [],
                }
            )
            finish_reasons: list[str] = []
            safety_ratings: list[str] = []
            prompt_tokens = completion_tokens = total_tokens = None
            try:
                async for chunk in response:
                    stats["chunks"] += 1
                    if stats["first_chunk_ms"] is None:
                        stats["first_chunk_ms"] = round((time.perf_counter() - request_started) * 1000)
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage:
                        prompt_tokens = getattr(usage, "prompt_token_count", None)
                        completion_tokens = getattr(usage, "candidates_token_count", None)
                        total_tokens = getattr(usage, "total_token_count", None)
                    prompt_feedback = getattr(chunk, "prompt_feedback", None)
                    if prompt_feedback is not None:
                        stats["prompt_feedback"].append(str(prompt_feedback))
                    model_version = getattr(chunk, "model_version", None)
                    if model_version:
                        stats["model_versions"].append(str(model_version))
                    response_id = getattr(chunk, "response_id", None)
                    if response_id:
                        stats["response_ids"].append(str(response_id))
                    chunk_candidates = getattr(chunk, "candidates", None) or []
                    if not chunk_candidates:
                        stats["empty_candidate_chunks"] += 1
                    stats["candidates"] += len(chunk_candidates)
                    for candidate in chunk_candidates:
                        finish = getattr(candidate, "finish_reason", None)
                        if finish is not None:
                            finish_reasons.append(str(finish))
                        for rating in getattr(candidate, "safety_ratings", None) or []:
                            safety_ratings.append(str(rating))
                        content = getattr(candidate, "content", None)
                        candidate_parts = getattr(content, "parts", None) or []
                        stats["parts"] += len(candidate_parts)
                        for part in candidate_parts:
                            if getattr(part, "text", None):
                                stats["text_parts"] += 1
                    if stats["chunks"] <= 3:
                        logger.info(
                            "LiveKit Gemini stream chunk: request_id={} call_sid={} room={} attempt={} "
                            "chunk={} candidates={} parts={} text_parts={} finish_reasons={} prompt_feedback={} "
                            "usage=({}, {}, {})",
                            request_id,
                            call_sid,
                            room_name,
                            attempt,
                            stats["chunks"],
                            len(chunk_candidates),
                            stats["parts"],
                            stats["text_parts"],
                            finish_reasons[-3:],
                            stats["prompt_feedback"][-1:] if stats["prompt_feedback"] else [],
                            prompt_tokens,
                            completion_tokens,
                            total_tokens,
                        )
                    yield chunk
            except Exception as exc:
                logger.exception(
                    "LiveKit Gemini stream iteration failed: request_id={} call_sid={} room={} attempt={} "
                    "stats={} client={} error_type={} error={!r}",
                    request_id,
                    call_sid,
                    room_name,
                    attempt,
                    stats,
                    _google_client_snapshot(getattr(self, "_client", None)),
                    type(exc).__name__,
                    exc,
                )
                raise
            finally:
                elapsed_ms = round((time.perf_counter() - request_started) * 1000)
                logger.info(
                    "LiveKit Gemini stream finished: request_id={} call_sid={} room={} attempt={} elapsed_ms={} "
                    "stats={} finish_reasons={} safety_ratings={} tokens=({}, {}, {}) client={}",
                    request_id,
                    call_sid,
                    room_name,
                    attempt,
                    elapsed_ms,
                    stats,
                    finish_reasons,
                    safety_ratings[:5],
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    _google_client_snapshot(getattr(self, "_client", None)),
                )
                if stats["text_parts"] == 0:
                    logger.warning(
                        "LiveKit Gemini empty stream: request_id={} call_sid={} room={} attempt={} chunks={} "
                        "empty_candidate_chunks={} candidates={} parts={} prompt_feedback={} model_versions={} "
                        "response_ids={} finish_reasons={} safety_ratings={} prompt_tokens={} completion_tokens={} total_tokens={}",
                        request_id,
                        call_sid,
                        room_name,
                        attempt,
                        stats["chunks"],
                        stats["empty_candidate_chunks"],
                        stats["candidates"],
                        stats["parts"],
                        stats["prompt_feedback"],
                        stats["model_versions"],
                        stats["response_ids"],
                        finish_reasons,
                        safety_ratings[:5],
                        prompt_tokens,
                        completion_tokens,
                        total_tokens,
                    )

        async def _with_retry():
            try:
                response = await super(_SharedClientGoogleLLMService, self)._stream_content(params)
            except Exception as exc:
                logger.exception(
                    "LiveKit Gemini stream open failed: request_id={} call_sid={} room={} attempt=1 "
                    "elapsed_ms={} client={} error_type={} error={!r}",
                    request_id,
                    call_sid,
                    room_name,
                    round((time.perf_counter() - request_started) * 1000),
                    _google_client_snapshot(getattr(self, "_client", None)),
                    type(exc).__name__,
                    exc,
                )
                raise
            logger.info(
                "LiveKit Gemini stream opened: request_id={} call_sid={} room={} attempt=1 elapsed_ms={} "
                "response_type={} client={}",
                request_id,
                call_sid,
                room_name,
                round((time.perf_counter() - request_started) * 1000),
                type(response).__name__,
                _google_client_snapshot(getattr(self, "_client", None)),
            )
            stats: dict[str, Any] = {}
            try:
                async for chunk in _diagnose_stream(response, attempt=1, stats=stats):
                    yield chunk
                if stats.get("text_parts", 0) > 0:
                    return
            except Exception as exc:
                if stats.get("chunks", 0) > 0:
                    raise
                logger.warning(
                    "LiveKit Gemini stream failed before first chunk; retrying with fresh client: "
                    "request_id={} call_sid={} room={} error_type={} error={!r} client_before_reset={}",
                    request_id,
                    call_sid,
                    room_name,
                    type(exc).__name__,
                    exc,
                    _google_client_snapshot(getattr(self, "_client", None)),
                )

            logger.warning(
                "LiveKit Gemini empty-text stream; retrying with fresh client: request_id={} call_sid={} "
                "room={} chunks={} candidates={} parts={} client_before_reset={}",
                request_id,
                call_sid,
                room_name,
                stats.get("chunks", 0),
                stats.get("candidates", 0),
                stats.get("parts", 0),
                _google_client_snapshot(getattr(self, "_client", None)),
            )
            _reset_google_client()
            self._client = _get_google_client(
                self._api_key,
                loop_id=_current_loop_id(),
                http_options=getattr(self, "_http_options", None),
                force_refresh=True,
                source="stream_retry",
            )
            retry_started = time.perf_counter()
            try:
                response = await super(_SharedClientGoogleLLMService, self)._stream_content(params)
            except Exception as exc:
                logger.exception(
                    "LiveKit Gemini stream open failed: request_id={} call_sid={} room={} attempt=2 "
                    "elapsed_ms={} client={} error_type={} error={!r}",
                    request_id,
                    call_sid,
                    room_name,
                    round((time.perf_counter() - retry_started) * 1000),
                    _google_client_snapshot(getattr(self, "_client", None)),
                    type(exc).__name__,
                    exc,
                )
                raise
            logger.info(
                "LiveKit Gemini stream opened: request_id={} call_sid={} room={} attempt=2 elapsed_ms={} "
                "response_type={} client={}",
                request_id,
                call_sid,
                room_name,
                round((time.perf_counter() - retry_started) * 1000),
                type(response).__name__,
                _google_client_snapshot(getattr(self, "_client", None)),
            )
            retry_stats: dict[str, Any] = {}
            async for chunk in _diagnose_stream(response, attempt=2, stats=retry_stats):
                yield chunk
            if retry_stats.get("text_parts", 0) == 0:
                logger.error(
                    "LiveKit Gemini retry also returned empty text: request_id={} call_sid={} room={} "
                    "chunks={} candidates={} parts={} client={}",
                    request_id,
                    call_sid,
                    room_name,
                    retry_stats.get("chunks", 0),
                    retry_stats.get("candidates", 0),
                    retry_stats.get("parts", 0),
                    _google_client_snapshot(getattr(self, "_client", None)),
                )

        return _with_retry()


# ---------------------------------------------------------------------------
# Agent entrypoint - called by LiveKit for each room/call
# ---------------------------------------------------------------------------

async def entrypoint(ctx: JobContext):
    """
    Called by LiveKit when a new room is created by an inbound SIP call.
    Builds the full Pipecat pipeline and runs until the call ends.
    """
    started_at = time.perf_counter()
    logger.info("LiveKit agent entrypoint: room={}", ctx.room.name)

    # Load environment
    sarvam_api_key = _require_env("SARVAM_API_KEY")
    google_api_key = _first_env("GOOGLE_API_KEY", "GEMINI_API_KEY")
    if not google_api_key:
        raise RuntimeError("Missing GOOGLE_API_KEY or GEMINI_API_KEY")

    stt_model = os.getenv("PRD_STT_MODEL", "saaras:v3")
    stt_mode = os.getenv("PRD_STT_MODE", "codemix")
    tts_model = os.getenv("PRD_TTS_MODEL", "bulbul:v3")
    llm_model = os.getenv("PRD_LLM_MODEL", "gemini-2.5-flash")
    target_language_code = os.getenv("PRD_TARGET_LANGUAGE_CODE", "hi-IN")
    speaker = _default_speaker()
    system_prompt = os.getenv("PRD_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT)
    vad_stop_secs = float(os.getenv("PRD_VAD_STOP_SECS", "0.8"))
    interruption_min_words = int(os.getenv("PRD_INTERRUPT_MIN_WORDS", "4"))
    user_speech_timeout = float(os.getenv("PRD_USER_SPEECH_TIMEOUT", "0.8"))
    user_turn_stop_timeout = float(os.getenv("PRD_USER_TURN_STOP_TIMEOUT", "2.4"))
    ignore_backchannels = _env_bool("PRD_IGNORE_BACKCHANNELS", True)
    llm_temperature = float(
        os.getenv("PRD_LLM_TEMPERATURE", os.getenv("VOICE_LLM_TEMPERATURE", "0.3"))
    )
    llm_max_tokens = int(
        os.getenv("PRD_LLM_MAX_OUTPUT_TOKENS", os.getenv("VOICE_LLM_MAX_OUTPUT_TOKENS", "256"))
    )

    # Determine agent from LiveKit metadata or fall back to default.
    # Outbound dispatch metadata is the reliable source for agent context;
    # room metadata may be empty in worker jobs depending on LiveKit timing.
    room_metadata: dict[str, Any] = {}
    if ctx.room.metadata:
        try:
            room_metadata = json.loads(ctx.room.metadata)
        except Exception:
            pass
    job_metadata: dict[str, Any] = {}
    raw_job_metadata = getattr(getattr(ctx, "job", None), "metadata", None)
    if raw_job_metadata:
        try:
            job_metadata = json.loads(raw_job_metadata)
        except Exception:
            logger.warning(
                "Ignoring invalid LiveKit job metadata for room={}: {}",
                ctx.room.name,
                str(raw_job_metadata)[:200],
            )
    logger.info(
        "LiveKit raw metadata for room={}: room_metadata={} job_metadata={} elapsed={:.3f}s",
        ctx.room.name,
        _preview(room_metadata),
        _preview(job_metadata),
        time.perf_counter() - started_at,
    )
    room_metadata = {**room_metadata, **job_metadata}

    agent_id = (
        room_metadata.get("agentId")
        or room_metadata.get("agent_id")
        or os.getenv("LIVEKIT_DEFAULT_AGENT_ID")
        or "bmc-disaster-helpline"
    )
    agent = get_prd_agent(agent_id) if agent_id else None
    logger.info(
        "Resolved LiveKit metadata for room={}: agent_id={} agent_found={} has_opening_line={} context_keys={} elapsed={:.3f}s",
        ctx.room.name,
        agent_id or "generic",
        bool(agent),
        bool(str(room_metadata.get("opening_line") or "").strip()),
        sorted((room_metadata.get("customer_context") or {}).keys()),
        time.perf_counter() - started_at,
    )

    customer_context: dict[str, Any] = dict(room_metadata.get("customer_context") or {})
    call_direction = str(room_metadata.get("call_direction") or "").strip().lower()
    if call_direction not in {"inbound", "outbound"}:
        call_direction = "outbound" if ctx.room.name.startswith("outbound-") else "inbound"
    customer_context["call_direction"] = call_direction

    call_options = resolve_call_options(
        settings=SimpleNamespace(
            target_language_code=target_language_code,
            tts_speaker=speaker,
        ),
        agent_id=agent_id,
        target_language_code=room_metadata.get("language") or room_metadata.get("target_language_code"),
        opening_line=room_metadata.get("opening_line"),
        customer_context=customer_context,
    )
    resolved_speaker = call_options.speaker
    resolved_language = call_options.target_language_code
    bot_speaks_first = not call_options.wait_for_user_first_turn

    resolved_system_prompt = build_agent_system_prompt(
        agent=agent,
        customer_context=customer_context,
        language_code=resolved_language,
        fallback_system_prompt=system_prompt,
    )

    call_sid = str(room_metadata.get("callSid") or room_metadata.get("call_sid") or ctx.room.name)
    ensure_runtime_dirs()
    load_persisted_call_statuses()
    tracked = CALL_STATUS_MAP.get(call_sid, {})
    tracked.update(
        {
            "status": "in-progress",
            "agentId": tracked.get("agentId") or agent_id,
            "userId": tracked.get("userId") or room_metadata.get("userId") or room_metadata.get("user_id"),
            "language": tracked.get("language") or resolved_language,
            "roomName": ctx.room.name,
            "customerContext": tracked.get("customerContext") or customer_context,
            "startedAt": tracked.get("startedAt") or now_iso(),
            "updatedAt": now_iso(),
            "provider": "livekit",
        }
    )
    CALL_STATUS_MAP[call_sid] = tracked
    persist_call_statuses()

    # ------------------------------------------------------------------
    # Connect to room - wait for SIP participant (the caller)
    # ------------------------------------------------------------------
    await ctx.connect(auto_subscribe=AutoSubscribe.AUDIO_ONLY)
    logger.info(
        "LiveKit agent connected to room={} in {:.3f}s",
        ctx.room.name,
        time.perf_counter() - started_at,
    )

    # Wait for the SIP participant to join the room. Outbound calls include
    # the generated caller identity in dispatch metadata; using it avoids
    # confusing the Pipecat transport participant for the PSTN caller.
    participant_wait_started_at = time.perf_counter()
    participant_timeout = float(os.getenv("LIVEKIT_SIP_PARTICIPANT_TIMEOUT_SECONDS", "90"))
    caller_identity_hint = str(
        room_metadata.get("participantIdentity")
        or room_metadata.get("participant_identity")
        or ""
    ).strip() or None
    sip_kind = rtc.ParticipantKind.Value("PARTICIPANT_KIND_SIP")
    wait_kwargs = (
        {"identity": caller_identity_hint}
        if caller_identity_hint
        else {"kind": sip_kind}
    )
    try:
        sip_participant = await asyncio.wait_for(
            ctx.wait_for_participant(**wait_kwargs),
            timeout=participant_timeout,
        )
    except asyncio.TimeoutError as exc:
        raise RuntimeError(
            f"Timed out waiting {participant_timeout:.0f}s for SIP participant"
            f" identity={caller_identity_hint or 'any-sip'} in room={ctx.room.name}"
        ) from exc
    caller_identity = getattr(sip_participant, "identity", "unknown")
    caller_attributes = getattr(sip_participant, "attributes", None) or {}
    caller_metadata = getattr(sip_participant, "metadata", None) or ""
    logger.info(
        "SIP participant connected: identity={} expected_identity={} room={} wait={:.3f}s attributes={} metadata={}",
        caller_identity,
        caller_identity_hint or "any-sip",
        ctx.room.name,
        time.perf_counter() - participant_wait_started_at,
        _preview(caller_attributes),
        str(caller_metadata)[:500],
    )

    if call_direction == "outbound":
        logger.info(
            "Outbound SIP participant joined before answer: identity={} room={} initial_status={} attributes={}",
            caller_identity,
            ctx.room.name,
            str(caller_attributes.get("sip.callStatus") or "unknown").strip().lower(),
            _preview(caller_attributes),
        )

    # ------------------------------------------------------------------
    # Build LiveKit transport
    # ------------------------------------------------------------------
    # Generate a token for the Pipecat transport to join this room
    from livekit import api as lk_api

    livekit_url = _require_env("LIVEKIT_URL")
    livekit_api_key = _require_env("LIVEKIT_API_KEY")
    livekit_api_secret = _require_env("LIVEKIT_API_SECRET")

    agent_identity = f"agent-{ctx.room.name}"
    token = (
        lk_api.AccessToken(livekit_api_key, livekit_api_secret)
        .with_identity(agent_identity)
        .with_name("AI Agent")
        .with_grants(
            lk_api.VideoGrants(
                room_join=True,
                room=ctx.room.name,
                can_publish=True,
                can_subscribe=True,
            )
        )
        .to_jwt()
    )

    transport_started_at = time.perf_counter()
    transport = LiveKitTransport(
        url=livekit_url.replace("wss://", "https://"),
        token=token,
        room_name=ctx.room.name,
        params=LiveKitParams(
            audio_in_enabled=True,
            audio_out_enabled=True,
            vad_enabled=True,
            vad_analyzer=SileroVADAnalyzer(
                sample_rate=16000,
                params=VADParams(stop_secs=vad_stop_secs),
            ),
        ),
    )
    logger.info(
        "LiveKit transport configured: room={} elapsed={:.3f}s total_setup={:.3f}s",
        ctx.room.name,
        time.perf_counter() - transport_started_at,
        time.perf_counter() - started_at,
    )

    # ------------------------------------------------------------------
    # Build Pipecat AI pipeline
    # ------------------------------------------------------------------

    services_started_at = time.perf_counter()

    # STT
    stt_started_at = time.perf_counter()
    defer_initial_stt = bool(call_options.opening_line) and bot_speaks_first
    stt = DeferredStartSarvamSTTService(
        api_key=sarvam_api_key,
        mode=stt_mode,
        sample_rate=16000,
        defer_start=defer_initial_stt,
        settings=SarvamSTTService.Settings(
            model=stt_model,
            vad_signals=_env_bool("PRD_STT_VAD_SIGNALS", False),
            high_vad_sensitivity=_env_bool("PRD_STT_HIGH_VAD_SENSITIVITY", False),
        ),
    )
    stt_config_elapsed = time.perf_counter() - stt_started_at
    logger.info(
        "LiveKit STT service configured: room={} elapsed={:.3f}s total_setup={:.3f}s",
        ctx.room.name,
        stt_config_elapsed,
        time.perf_counter() - started_at,
    )

    # LLM
    llm_started_at = time.perf_counter()
    llm = _SharedClientGoogleLLMService(
        api_key=google_api_key,
        settings=GoogleLLMService.Settings(
            model=llm_model,
            system_instruction=resolved_system_prompt,
            max_tokens=llm_max_tokens,
            temperature=llm_temperature,
        ),
    )
    llm.set_diagnostic_context(call_sid=call_sid, room_name=ctx.room.name)
    llm_config_elapsed = time.perf_counter() - llm_started_at
    logger.info(
        "LiveKit LLM service configured: room={} model={} elapsed={:.3f}s total_setup={:.3f}s",
        ctx.room.name,
        llm_model,
        llm_config_elapsed,
        time.perf_counter() - started_at,
    )

    # TTS
    tts_started_at = time.perf_counter()
    tts_settings_kwargs: dict[str, Any] = {
        "model": tts_model,
        "voice": map_speaker_to_v4(resolved_speaker) if is_bulbul_v4(tts_model) else resolved_speaker,
        "language": resolved_language,
        "enable_preprocessing": True,
        "max_chunk_length": 150,
        "min_buffer_size": 50,
        "output_audio_codec": "linear16",
        "output_audio_bitrate": "128k",
        "pace": float(os.getenv("VOICE_TTS_PACE", "1.0")),
        **({"pitch": 0.0, "loudness": 1.0} if is_bulbul_v4(tts_model) else {"temperature": 0.6}),
    }
    import inspect as _inspect
    supported_tts_keys = set(_inspect.signature(SarvamTTSService.Settings).parameters.keys())
    tts_kwargs = {k: v for k, v in tts_settings_kwargs.items() if k in supported_tts_keys}

    tts = DeferredStartSarvamTTSService(
        api_key=sarvam_api_key,
        text_aggregation_mode=TextAggregationMode.SENTENCE,
        sample_rate=16000,
        settings=SarvamTTSService.Settings(**tts_kwargs),
    )
    tts_config_elapsed = time.perf_counter() - tts_started_at
    logger.info(
        "LiveKit TTS service configured: room={} model={} elapsed={:.3f}s total_setup={:.3f}s",
        ctx.room.name,
        tts_model,
        tts_config_elapsed,
        time.perf_counter() - started_at,
    )
    logger.info(
        "LiveKit AI services configured: room={} language={} speaker={} stt_model={} tts_model={} llm_model={} interrupt_min_words={} ignore_backchannels={} user_speech_timeout={} user_turn_stop_timeout={} elapsed={:.3f}s total_setup={:.3f}s",
        ctx.room.name,
        resolved_language,
        resolved_speaker,
        stt_model,
        tts_model,
        llm_model,
        interruption_min_words,
        ignore_backchannels,
        user_speech_timeout,
        user_turn_stop_timeout,
        time.perf_counter() - services_started_at,
        time.perf_counter() - started_at,
    )

    # Recorder (for transcripts and recording)
    agent_name = str((agent or {}).get("personaName") or (agent or {}).get("name") or "Agent")
    recorder = CallRecorder(
        call_sid=call_sid,
        agent_id=agent_id,
        user_id=tracked.get("userId"),
        agent_name=agent_name,
        user_name=str(customer_context.get("name") or tracked.get("name") or "Customer"),
        language=resolved_language,
        customer_context=customer_context,
        reference_id=tracked.get("referenceId"),
    )
    caller_floor_hold_ms = _env_int("PRD_CALLER_FLOOR_HOLD_MS", 1000)
    floor_state = CallerFloorState(hold_ms=caller_floor_hold_ms)
    initial_input_locked = _env_bool("PRD_MUTE_UNTIL_FIRST_BOT_COMPLETE", True) and bot_speaks_first
    if initial_input_locked:
        floor_state.lock_opening()
    stt.attach_health_recorder(recorder)
    tts.attach_health_recorder(recorder)
    recorder.add_health(
        "pipeline_services_configured",
        transport="livekit",
        room=ctx.room.name,
        sttModel=stt_model,
        ttsModel=tts_model,
        llmModel=llm_model,
        deferInitialStt=defer_initial_stt,
        callerFloorHoldMs=caller_floor_hold_ms,
        initialInputLocked=initial_input_locked,
    )
    recorder.add_health(
        "service_setup_latency",
        sttMs=round(stt_config_elapsed * 1000),
        llmMs=round(llm_config_elapsed * 1000),
        ttsMs=round(tts_config_elapsed * 1000),
        totalSetupMs=round((time.perf_counter() - started_at) * 1000),
        geminiClient=_google_client_snapshot(getattr(llm, "_client", None)),
    )

    # Context + aggregators
    context = LLMContext()
    context_pair = LLMContextAggregatorPair(
        context,
        user_params=LLMUserAggregatorParams(
            user_turn_strategies=UserTurnStrategies(
                start=[
                    BackchannelAwareMinWordsUserTurnStartStrategy(
                        min_words=max(1, interruption_min_words),
                        use_interim=True,
                        ignore_backchannels=ignore_backchannels,
                    )
                ],
                stop=[
                    CallerAwareSpeechTimeoutUserTurnStopStrategy(
                        floor_state=floor_state,
                        recorder=recorder,
                        user_speech_timeout=user_speech_timeout,
                    )
                ],
            ),
            user_turn_stop_timeout=user_turn_stop_timeout,
            user_mute_strategies=(
                [MuteUntilFirstBotCompleteUserMuteStrategy()]
                if _env_bool("PRD_MUTE_UNTIL_FIRST_BOT_COMPLETE", True) and bot_speaks_first
                else []
            ),
        ),
        assistant_params=LLMAssistantAggregatorParams(
            enable_auto_context_summarization=False,
        ),
    )
    call_end_state = PendingCallEndState()
    assistant_call_control = AssistantEndCallTagProcessor(state=call_end_state)
    opening_tts_retry_limit = max(0, _env_int("PRD_OPENING_TTS_RETRY_COUNT", 1))
    opening_tts_retries = 0
    opening_audio_start_ms = recorder.agent_audio_duration_ms
    opening_line_text = ""

    async def release_initial_input_after_greeting() -> Optional[bool]:
        nonlocal opening_audio_start_ms, opening_tts_retries
        attempt_audio_ms = max(0, recorder.agent_audio_duration_ms - opening_audio_start_ms)
        min_audio_ms = _opening_min_audio_ms(opening_line_text)
        if opening_line_text and attempt_audio_ms < min_audio_ms and opening_tts_retries < opening_tts_retry_limit:
            opening_tts_retries += 1
            recorder.add_warning(
                "opening_tts_short_audio",
                attempt=opening_tts_retries,
                attemptAudioMs=attempt_audio_ms,
                minAudioMs=min_audio_ms,
                agentAudioMs=recorder.agent_audio_duration_ms,
                textChars=len(opening_line_text),
            )
            retry_ready = False
            try:
                await tts._disconnect()
                retry_ready = await tts.prepare_for_first_tts(call_sid=call_sid)
            except Exception as exc:
                recorder.add_error(
                    "sarvam_tts",
                    stage="opening_retry_reconnect",
                    error=repr(exc),
                )
            if retry_ready:
                opening_audio_start_ms = recorder.agent_audio_duration_ms
                await task.queue_frames([TTSSpeakFrame(text=opening_line_text, append_to_context=False)])
                recorder.add_turn_event(
                    "initial_greeting_tts_retry_queued",
                    attempt=opening_tts_retries,
                    minAudioMs=min_audio_ms,
                    **floor_state.snapshot(),
                )
                return False
            opening_audio_start_ms = recorder.agent_audio_duration_ms
            recorder.add_error(
                "sarvam_tts",
                stage="opening_retry_prepare_failed",
                attempt=opening_tts_retries,
            )
        if opening_line_text and attempt_audio_ms < min_audio_ms:
            recorder.add_error(
                "sarvam_tts",
                stage="opening_short_audio_after_retry",
                attemptAudioMs=attempt_audio_ms,
                minAudioMs=min_audio_ms,
                retries=opening_tts_retries,
            )
        floor_state.release_opening()
        recorder.add_turn_event("initial_greeting_input_released", **floor_state.snapshot())
        if defer_initial_stt:
            await stt.activate_after_greeting()
        return True

    initial_transcript_guard = InitialGreetingTranscriptionGuard(
        enabled=initial_input_locked,
        on_release=release_initial_input_after_greeting if (initial_input_locked or defer_initial_stt) else None,
    )
    caller_speech_warmup = CallerSpeechWarmupProcessor(
        enabled=call_options.wait_for_user_first_turn,
        warmup_text=call_options.caller_speech_warmup_line,
        tts_service=tts,
        call_sid=call_sid,
    )
    language_lock_state = LanguageLockState()
    reply_language_router = DynamicSarvamReplyLanguageProcessor(
        tts_service=tts,
        default_language_code=resolved_language,
        language_lock_state=language_lock_state,
        tts_model=tts_model,
        debug_recorder=recorder,
    )
    language_lock_detector = LanguageLockDetectorProcessor(
        language_lock_state=language_lock_state,
        dynamic_language_processor=reply_language_router,
        debug_recorder=recorder,
    )
    user_audio_tap = AudioTapProcessor(recorder=recorder, capture_input=True, caller_floor_state=floor_state)
    post_stt_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_stt")
    caller_floor_tracker = CallerFloorTrackerProcessor(floor_state=floor_state, recorder=recorder)
    user_transcript_tap = UserTranscriptTapProcessor(
        recorder=recorder,
        default_language=resolved_language,
    )
    reply_language_instruction = ReplyLanguageInstructionProcessor(
        language_getter=lambda: reply_language_router.current_language_code,
        language_lock_state=language_lock_state,
        debug_recorder=recorder,
    )
    pre_llm_debug = FrameDebugTraceProcessor(recorder=recorder, label="pre_llm")
    post_llm_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_llm")
    assistant_response_gate = AssistantResponseGateProcessor(floor_state=floor_state, recorder=recorder)
    post_tts_debug = FrameDebugTraceProcessor(recorder=recorder, label="post_tts", include_audio=True)
    bot_speech_gate = BotSpeechGateProcessor(floor_state=floor_state, recorder=recorder)
    output_drain_state = OutputAudioDrainState()
    agent_audio_tap = AudioTapProcessor(recorder=recorder, capture_output=True)
    output_audio_drain_marker = OutputAudioDrainMarkerProcessor(drain_state=output_drain_state)
    assistant_transcript = AssistantTranscriptTapProcessor(
        recorder=recorder,
        language_getter=lambda: reply_language_router.current_language_code,
    )
    call_end_controller = LiveKitCallEndAfterSpeechProcessor(
        state=call_end_state,
        call_sid=call_sid,
        room_name=ctx.room.name,
        caller_identity=caller_identity,
        output_drain_state=output_drain_state,
    )

    # Pipeline
    pipeline = Pipeline(
        [
            transport.input(),
            user_audio_tap,
            stt,
            post_stt_debug,
            caller_floor_tracker,
            initial_transcript_guard,
            caller_speech_warmup,
            language_lock_detector,   # detect lock/unlock BEFORE dynamic router
            reply_language_router,
            user_transcript_tap,
            reply_language_instruction,
            pre_llm_debug,
            context_pair.user(),
            llm,
            post_llm_debug,
            assistant_response_gate,
            assistant_call_control,
            tts,
            post_tts_debug,
            bot_speech_gate,
            agent_audio_tap,
            output_audio_drain_marker,
            transport.output(),
            assistant_transcript,
            call_end_controller,
            context_pair.assistant(),
        ]
    )

    task = PipelineTask(
        pipeline,
        params=PipelineParams(
            allow_interruptions=True,
            enable_metrics=True,
        ),
    )
    caller_speech_warmup.attach_task(task)
    caller_disconnected = asyncio.Event()

    def on_room_participant_disconnected(participant: Any) -> None:
        disconnected_identity = str(getattr(participant, "identity", "") or "")
        if disconnected_identity != str(caller_identity):
            return
        logger.info(
            "LiveKit SIP caller disconnected: identity={} room={}",
            disconnected_identity,
            ctx.room.name,
        )
        try:
            load_persisted_call_statuses()
            tracked = CALL_STATUS_MAP.get(call_sid, {})
            tracked.update(
                {
                    "status": "completed",
                    "endReason": "caller_disconnected",
                    "updatedAt": now_iso(),
                    "provider": tracked.get("provider") or "livekit",
                    "transportProvider": tracked.get("transportProvider") or "livekit",
                }
            )
            CALL_STATUS_MAP[call_sid] = tracked
            persist_call_statuses()
        except Exception as exc:
            logger.warning(
                "Failed to persist LiveKit caller disconnect for room={} call_sid={}: {}",
                ctx.room.name,
                call_sid,
                exc,
            )
        caller_disconnected.set()

    def on_room_connection_quality_changed(participant: Any, quality: Any) -> None:
        rtc_module = globals().get("rtc")
        quality_name = _enum_name(getattr(rtc_module, "ConnectionQuality", None), quality)
        fields = {
            **_participant_network_fields(participant, caller_identity=caller_identity),
            "quality": quality_name,
        }
        recorder.add_health("livekit_connection_quality", **fields)
        if quality_name in {"QUALITY_POOR", "QUALITY_LOST"}:
            recorder.add_warning("livekit_connection_quality", **fields)

    def on_room_connection_state_changed(state: Any) -> None:
        rtc_module = globals().get("rtc")
        recorder.add_health(
            "livekit_connection_state",
            state=_enum_name(getattr(rtc_module, "ConnectionState", None), state),
        )

    def on_room_reconnecting() -> None:
        recorder.add_warning("livekit_reconnecting", room=ctx.room.name)

    def on_room_reconnected() -> None:
        recorder.add_health("livekit_reconnected", room=ctx.room.name)

    def on_room_disconnected(reason: Any = None) -> None:
        rtc_module = globals().get("rtc")
        recorder.add_warning(
            "livekit_room_disconnected",
            room=ctx.room.name,
            reason=_enum_name(getattr(rtc_module, "DisconnectReason", None), reason),
        )

    ctx.room.on("participant_disconnected", on_room_participant_disconnected)
    ctx.room.on("connection_quality_changed", on_room_connection_quality_changed)
    ctx.room.on("connection_state_changed", on_room_connection_state_changed)
    ctx.room.on("reconnecting", on_room_reconnecting)
    ctx.room.on("reconnected", on_room_reconnected)
    ctx.room.on("disconnected", on_room_disconnected)

    # ------------------------------------------------------------------
    # Initial bot behavior - mirrors the Twilio call pipeline.
    # ------------------------------------------------------------------
    initial_action_queued = False
    outbound_tts_prewarm_task: Optional[asyncio.Task[bool]] = None

    async def queue_initial_action(source: str) -> None:
        nonlocal initial_action_queued, opening_audio_start_ms, opening_line_text
        if initial_action_queued:
            return
        initial_action_queued = True
        initial_action = resolve_initial_bot_action(call_options)
        if initial_action.mode == "wait_for_user":
            logger.info(
                "Holding initial LiveKit bot turn for room={} until caller speech is detected source={}",
                ctx.room.name,
                source,
            )
            return

        if initial_action.mode == "direct_tts":
            tts_ready_started_at = time.perf_counter()
            if outbound_tts_prewarm_task:
                tts_ready = await outbound_tts_prewarm_task
            else:
                tts_ready = await tts.prepare_for_first_tts(call_sid=call_sid)
            logger.info(
                "LiveKit opener TTS ready check finished: room={} source={} ready={} elapsed={:.3f}s",
                ctx.room.name,
                source,
                tts_ready,
                time.perf_counter() - tts_ready_started_at,
            )
            if not tts_ready:
                logger.error(
                    "Cancelling LiveKit task for room={} because Sarvam TTS was unavailable for opener",
                    ctx.room.name,
                )
                await task.cancel()
                return
            opening_line_text = initial_action.payload or ""
            opening_audio_start_ms = recorder.agent_audio_duration_ms
            await task.queue_frames(
                [TTSSpeakFrame(text=opening_line_text, append_to_context=True)]
            )
            logger.info(
                "Queued opening line for room={} source={} elapsed={:.3f}s: {}",
                ctx.room.name,
                source,
                time.perf_counter() - started_at,
                initial_action.payload or "",
            )
        else:
            context.add_message(
                {
                    "role": "user",
                    "content": initial_action.payload or (
                        f"Start the phone call now with a short greeting in {resolved_language}. "
                        "Ask if this is a good time to talk."
                    ),
                }
            )
            await task.queue_frames([LLMRunFrame()])
            logger.info(
                "Queued fallback LLM opener for room={} source={} elapsed={:.3f}s",
                ctx.room.name,
                source,
                time.perf_counter() - started_at,
            )

    @transport.event_handler("on_client_connected")
    async def on_client_connected(_, __):
        logger.info(
            "LiveKit WebRTC connected: room={} agent_id={} language={} speaker={}",
            ctx.room.name,
            agent_id or "generic",
            resolved_language,
            resolved_speaker,
        )
        await queue_initial_action("on_client_connected")

    @transport.event_handler("on_client_disconnected")
    async def on_client_disconnected(_, __):
        logger.info("LiveKit client disconnected: room={}", ctx.room.name)
        await task.cancel()

    # ------------------------------------------------------------------
    # Run pipeline
    # ------------------------------------------------------------------
    logger.info(
        "LiveKit agent starting pipeline: room={} total_setup={:.3f}s",
        ctx.room.name,
        time.perf_counter() - started_at,
    )

    try:
        async def queue_opening_after_start() -> None:
            await asyncio.sleep(0.2)
            if call_direction == "outbound":
                return
            await queue_initial_action("startup_fallback")

        async def prewarm_tts_before_outbound_answer() -> bool:
            if call_direction != "outbound":
                return False
            initial_action = resolve_initial_bot_action(call_options)
            if initial_action.mode != "direct_tts":
                return False
            logger.info(
                "Starting outbound LiveKit TTS prewarm before answer: room={} call_sid={}",
                ctx.room.name,
                call_sid,
            )
            return await tts.prepare_for_first_tts(call_sid=call_sid)

        async def queue_opening_when_outbound_answered() -> None:
            if call_direction != "outbound":
                return
            answer_timeout = float(os.getenv("LIVEKIT_SIP_ANSWER_TIMEOUT_SECONDS", "90"))
            answer_started_at = time.perf_counter()
            last_status = str((getattr(sip_participant, "attributes", None) or {}).get("sip.callStatus") or "").strip().lower()
            while time.perf_counter() - answer_started_at < answer_timeout:
                attributes = getattr(sip_participant, "attributes", None) or {}
                last_status = str(attributes.get("sip.callStatus") or "").strip().lower()
                if last_status in {"active", "automation"}:
                    logger.info(
                        "Outbound SIP active; queueing opener: identity={} room={} status={} wait={:.3f}s attributes={}",
                        caller_identity,
                        ctx.room.name,
                        last_status,
                        time.perf_counter() - answer_started_at,
                        _preview(attributes),
                    )
                    await queue_initial_action("sip_active")
                    return
                if last_status == "hangup":
                    logger.info(
                        "Outbound SIP ended before opener: identity={} room={} wait={:.3f}s attributes={}",
                        caller_identity,
                        ctx.room.name,
                        time.perf_counter() - answer_started_at,
                        _preview(attributes),
                    )
                    load_persisted_call_statuses()
                    tracked = CALL_STATUS_MAP.get(call_sid, {})
                    tracked.update(
                        {
                            "status": "completed",
                            "endReason": "caller_disconnected",
                            "updatedAt": now_iso(),
                            "provider": tracked.get("provider") or "livekit",
                            "transportProvider": tracked.get("transportProvider") or "livekit",
                        }
                    )
                    CALL_STATUS_MAP[call_sid] = tracked
                    persist_call_statuses()
                    caller_disconnected.set()
                    await task.cancel()
                    return
                await asyncio.sleep(0.25)

            logger.warning(
                "Timed out waiting for outbound SIP answer before opener: identity={} room={} last_status={} timeout={:.1f}s",
                caller_identity,
                ctx.room.name,
                last_status or "unknown",
                answer_timeout,
            )
            await task.cancel()

        async def cancel_when_caller_disconnects() -> None:
            await caller_disconnected.wait()
            logger.info("Cancelling LiveKit pipeline after caller disconnect: room={}", ctx.room.name)
            await task.cancel()

        asyncio.create_task(queue_opening_after_start())
        if call_direction == "outbound":
            outbound_tts_prewarm_task = asyncio.create_task(prewarm_tts_before_outbound_answer())
            answer_watcher = asyncio.create_task(queue_opening_when_outbound_answered())
        disconnect_watcher = asyncio.create_task(cancel_when_caller_disconnects())
        runner = PipelineRunner(handle_sigint=False, force_gc=True)
        await runner.run(task)
    finally:
        for event_name, handler in (
            ("participant_disconnected", on_room_participant_disconnected),
            ("connection_quality_changed", on_room_connection_quality_changed),
            ("connection_state_changed", on_room_connection_state_changed),
            ("reconnecting", on_room_reconnecting),
            ("reconnected", on_room_reconnected),
            ("disconnected", on_room_disconnected),
        ):
            try:
                ctx.room.off(event_name, handler)
            except Exception:
                pass
        if "answer_watcher" in locals() and not answer_watcher.done():
            answer_watcher.cancel()
        if outbound_tts_prewarm_task and not outbound_tts_prewarm_task.done():
            outbound_tts_prewarm_task.cancel()
        if "disconnect_watcher" in locals() and not disconnect_watcher.done():
            disconnect_watcher.cancel()
        # Finalize recording
        try:
            load_persisted_call_statuses()
            tracked = CALL_STATUS_MAP.get(call_sid, {})
            end_reason = str(tracked.get("endReason") or tracked.get("status") or "completed")
            if end_reason in {"answered", "in-progress", "dialing", "ringing"}:
                end_reason = "completed"
            record = recorder.finalize(end_reason=end_reason)
            tracked.update(
                {
                    "status": "completed",
                    "endReason": end_reason,
                    "analysisReady": resolve_call_log_path(call_sid).exists(),
                    "recordingReady": bool(record.get("recordingReady")) or resolve_recording_path(call_sid).exists(),
                    "durationSeconds": record.get("durationSeconds"),
                    "updatedAt": now_iso(),
                    "provider": "livekit",
                }
            )
            if not tracked.get("terminalProcessingQueued"):
                tracked["terminalProcessingQueued"] = True
            CALL_STATUS_MAP[call_sid] = tracked
            persist_call_statuses()
            await process_terminal_call_artifacts(call_sid, tracked=tracked, delay_seconds=0.0)
        except Exception as exc:
            logger.warning("Recorder finalize failed for room={}: {}", ctx.room.name, exc)
        logger.info(
            "LiveKit agent completed: room={} total_duration={:.1f}s",
            ctx.room.name,
            time.perf_counter() - started_at,
        )


# ---------------------------------------------------------------------------
# Worker entrypoint
# ---------------------------------------------------------------------------

def main():
    if not _LIVEKIT_AGENTS_AVAILABLE:
        raise SystemExit(
            "livekit-agents package is required. "
            "Install with: pip install livekit-agents"
        )

    livekit_url = os.getenv("LIVEKIT_URL")
    livekit_api_key = os.getenv("LIVEKIT_API_KEY")
    livekit_api_secret = os.getenv("LIVEKIT_API_SECRET")
    worker_port = int(os.getenv("LIVEKIT_AGENT_HTTP_PORT", "8081"))
    agent_name = _livekit_agent_name()
    load_threshold = _env_float("LIVEKIT_WORKER_LOAD_THRESHOLD", 0.95)
    num_idle_processes = _env_int("LIVEKIT_WORKER_IDLE_PROCESSES", 0)
    if _env_bool("PRD_GEMINI_JOB_PREWARM", True):
        num_idle_processes = max(1, num_idle_processes)
    initialize_process_timeout = _env_float("LIVEKIT_WORKER_INITIALIZE_PROCESS_TIMEOUT", 45.0)

    if not all([livekit_url, livekit_api_key, livekit_api_secret]):
        raise SystemExit(
            "Missing LiveKit credentials. "
            "Set LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET in .env"
        )

    logger.info(
        "Starting LiveKit agent worker: url={} key={}... port={} agent_name={} load_threshold={} idle_processes={}",
        livekit_url,
        (livekit_api_key or "")[:8],
        worker_port,
        agent_name,
        load_threshold,
        num_idle_processes,
    )
    _prewarm_google_client_for_worker()

    cli.run_app(
        WorkerOptions(
            entrypoint_fnc=entrypoint,
            prewarm_fnc=_prewarm_livekit_job_process,
            agent_name=agent_name,
            port=worker_port,
            load_threshold=load_threshold,
            num_idle_processes=num_idle_processes,
            initialize_process_timeout=initialize_process_timeout,
            # Worker auto-reads LIVEKIT_URL, LIVEKIT_API_KEY, LIVEKIT_API_SECRET
            # from environment when these are not explicitly passed.
        )
    )


if __name__ == "__main__":
    main()
