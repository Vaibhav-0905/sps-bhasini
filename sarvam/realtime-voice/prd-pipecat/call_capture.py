from __future__ import annotations

from array import array
import json
import math
import os
import time
import wave
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from compat_store import recording_path, write_call_log
from loguru import logger

from pipecat.frames.frames import (
    AudioRawFrame,
    BotStoppedSpeakingFrame,
    CancelFrame,
    EndFrame,
    Frame,
    InputAudioRawFrame,
    InterruptionFrame,
    OutputAudioRawFrame,
    TTSTextFrame,
    TranscriptionFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor


class CallerFloorState:
    def __init__(self, *, hold_ms: int = 1600):
        self._hold_ms = max(0, int(hold_ms))
        self._user_speaking = False
        self._opening_locked = False
        self._turn_released = False
        self._turn_released_ms: Optional[int] = None
        self._turn_release_reason: Optional[str] = None
        self._last_user_started_ms: Optional[int] = None
        self._last_user_stopped_ms: Optional[int] = None
        self._last_active_audio_ms: Optional[int] = None
        self._last_transcript_ms: Optional[int] = None

    @staticmethod
    def _now_ms() -> int:
        return int(time.monotonic() * 1000)

    def lock_opening(self) -> None:
        self._opening_locked = True
        self._turn_released = False
        self._turn_released_ms = None
        self._turn_release_reason = None

    def release_opening(self) -> None:
        self._opening_locked = False
        self._user_speaking = False
        self._turn_released = False
        self._turn_released_ms = None
        self._turn_release_reason = None
        self._last_user_started_ms = None
        self._last_user_stopped_ms = None
        self._last_active_audio_ms = None
        self._last_transcript_ms = None

    def input_blocked(self) -> bool:
        return self._opening_locked

    def mark_turn_released(self, reason: str) -> None:
        self._turn_released = True
        self._turn_released_ms = self._now_ms()
        self._turn_release_reason = reason

    def note_user_started(self) -> None:
        if self._opening_locked:
            return
        self._turn_released = False
        self._turn_released_ms = None
        self._turn_release_reason = None
        self._user_speaking = True
        self._last_user_started_ms = self._now_ms()

    def note_user_stopped(self) -> None:
        if self._opening_locked:
            return
        self._user_speaking = False
        self._last_user_stopped_ms = self._now_ms()

    def note_transcript(self, text: str) -> None:
        if self._opening_locked:
            return
        if str(text or "").strip():
            self._turn_released = False
            self._turn_released_ms = None
            self._turn_release_reason = None
            self._last_transcript_ms = self._now_ms()

    def note_user_audio(self, frame: AudioRawFrame) -> dict[str, Any]:
        stats = CallRecorder.audio_quality(
            bytes(getattr(frame, "audio", b"") or b""),
            num_channels=int(getattr(frame, "num_channels", 1) or 1),
        )
        if not self._opening_locked and str(stats.get("level")) in {"normal", "high", "clipping"}:
            self._last_active_audio_ms = self._now_ms()
        return stats

    def caller_owns_floor(self) -> bool:
        if self._opening_locked:
            return False
        if self._user_speaking:
            return True
        if self._turn_released:
            return False
        return self.ms_until_clear() > 0

    def ms_until_clear(self) -> int:
        if self._opening_locked or self._turn_released:
            return 0
        if self._user_speaking:
            return self._hold_ms
        latest = max(
            (
                value
                for value in (
                    self._last_user_stopped_ms,
                    self._last_active_audio_ms,
                    self._last_transcript_ms,
                )
                if value is not None
            ),
            default=None,
        )
        if latest is None:
            return 0
        return max(0, self._hold_ms - (self._now_ms() - latest))

    def snapshot(self) -> dict[str, Any]:
        now = self._now_ms()
        return {
            "userSpeaking": self._user_speaking,
            "inputBlocked": self._opening_locked,
            "turnReleased": self._turn_released,
            "turnReleaseReason": self._turn_release_reason,
            "callerOwnsFloor": self.caller_owns_floor(),
            "msUntilClear": self.ms_until_clear(),
            "turnReleasedMsAgo": None if self._turn_released_ms is None else now - self._turn_released_ms,
            "lastUserStartedMsAgo": None if self._last_user_started_ms is None else now - self._last_user_started_ms,
            "lastUserStoppedMsAgo": None if self._last_user_stopped_ms is None else now - self._last_user_stopped_ms,
            "lastActiveAudioMsAgo": None if self._last_active_audio_ms is None else now - self._last_active_audio_ms,
            "lastTranscriptMsAgo": None if self._last_transcript_ms is None else now - self._last_transcript_ms,
        }


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    value = os.getenv(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError:
        return default


def _debug_text_limit() -> int:
    return max(256, _env_int("PRD_CALL_DEBUG_TEXT_LIMIT", 4000))


def _safe_debug_value(value: Any, *, text_limit: Optional[int] = None) -> Any:
    limit = text_limit or _debug_text_limit()
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, bytes):
        return {"bytes": len(value)}
    if isinstance(value, str):
        if len(value) <= limit:
            return value
        return {
            "text": value[:limit],
            "truncated": True,
            "originalLength": len(value),
        }
    if isinstance(value, dict):
        return {str(key): _safe_debug_value(item, text_limit=limit) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_debug_value(item, text_limit=limit) for item in value]
    return str(value)


def _direction_name(direction: FrameDirection) -> str:
    return str(getattr(direction, "name", direction))


class AudioTapProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        recorder: "CallRecorder",
        capture_input: bool = False,
        capture_output: bool = False,
        caller_floor_state: Optional[CallerFloorState] = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._recorder = recorder
        self._capture_input = capture_input
        self._capture_output = capture_output
        self._caller_floor_state = caller_floor_state
        self._input_frame_count = 0
        self._output_frame_count = 0
        self._audio_trace_every = max(1, _env_int("PRD_CALL_DEBUG_AUDIO_FRAME_EVERY", 1))
        self._quality_every_s = max(1.0, _env_float("PRD_CALL_HEALTH_AUDIO_EVERY_SECONDS", 3.0))
        self._last_input_quality_at = 0.0
        self._last_output_quality_at = 0.0

    def _trace_audio_frame(self, *, event: str, frame: AudioRawFrame, index: int, cumulative_bytes: int) -> None:
        audio = bytes(getattr(frame, "audio", b"") or b"")
        num_channels = getattr(frame, "num_channels", 1) or 1
        sample_rate = getattr(frame, "sample_rate", None)
        sample_count = CallRecorder._frame_sample_count(audio, num_channels)
        if index <= 3 or index % self._audio_trace_every == 0:
            self._recorder.add_trace(
                event,
                frameIndex=index,
                bytes=len(audio),
                sampleCount=sample_count,
                sampleRate=sample_rate,
                numChannels=num_channels,
                cumulativeBytes=cumulative_bytes,
            )

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if self._capture_input and isinstance(frame, InputAudioRawFrame):
            self._recorder.append_user_audio(frame)
            stats = self._caller_floor_state.note_user_audio(frame) if self._caller_floor_state else None
            self._input_frame_count += 1
            self._trace_audio_frame(
                event="audio.input_frame",
                frame=frame,
                index=self._input_frame_count,
                cumulative_bytes=self._recorder.user_audio_bytes,
            )
            now = time.monotonic()
            if now - self._last_input_quality_at >= self._quality_every_s:
                self._last_input_quality_at = now
                self._recorder.add_audio_quality("caller", frame, stats=stats)
        elif self._capture_output and isinstance(frame, OutputAudioRawFrame):
            self._recorder.append_agent_audio(frame)
            self._output_frame_count += 1
            self._trace_audio_frame(
                event="audio.output_frame",
                frame=frame,
                index=self._output_frame_count,
                cumulative_bytes=self._recorder.agent_audio_bytes,
            )
            now = time.monotonic()
            if now - self._last_output_quality_at >= self._quality_every_s:
                self._last_output_quality_at = now
                self._recorder.add_audio_quality("agent", frame)

        await self.push_frame(frame, direction)


class UserTranscriptTapProcessor(FrameProcessor):
    def __init__(self, *, recorder: "CallRecorder", default_language: str, **kwargs):
        super().__init__(**kwargs)
        self._recorder = recorder
        self._default_language = default_language

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TranscriptionFrame):
            language = str(getattr(frame, "language", None) or self._default_language)
            text = str(getattr(frame, "text", "") or "")
            self._recorder.add_text_event(
                speaker="user",
                source="sarvam_stt",
                text=text,
                language=language,
                finalized=getattr(frame, "finalized", None),
                latency_ms=_extract_stt_latency_ms(getattr(frame, "result", None)),
            )
            self._recorder.add_transcript(
                speaker="user",
                text=text,
                language=language,
                source="realtime_stt",
            )
            self._recorder.add_trace(
                "stt.transcription",
                text=text,
                frameLanguage=getattr(frame, "language", None),
                transcriptLanguage=language,
                userId=getattr(frame, "user_id", None),
                timestamp=getattr(frame, "timestamp", None),
                finalized=getattr(frame, "finalized", None),
                appendToContext=getattr(frame, "append_to_context", None),
                skipTts=getattr(frame, "skip_tts", None),
                result=getattr(frame, "result", None),
            )
        await self.push_frame(frame, direction)


class AssistantTranscriptTapProcessor(FrameProcessor):
    def __init__(self, *, recorder: "CallRecorder", language_getter, **kwargs):
        super().__init__(**kwargs)
        self._recorder = recorder
        self._language_getter = language_getter
        self._text_parts: list[str] = []

    def _flush(self) -> None:
        text = " ".join(part.strip() for part in self._text_parts if part and part.strip()).strip()
        if text:
            language = self._language_getter()
            self._recorder.add_text_event(
                speaker="agent",
                source="tts_final",
                text=text,
                language=language,
            )
            self._recorder.add_transcript(
                speaker="agent",
                text=text,
                language=language,
                source="tts",
            )
            self._recorder.add_trace(
                "assistant.transcript_flush",
                text=text,
                replyLanguage=language,
            )
        self._text_parts = []

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if isinstance(frame, TTSTextFrame):
            text = str(getattr(frame, "text", "") or "")
            self._text_parts.append(text)
            self._recorder.add_text_event(
                speaker="agent",
                source="tts_text",
                text=text,
                language=self._language_getter(),
            )
            self._recorder.add_trace(
                "tts.text_frame",
                text=text,
                replyLanguage=self._language_getter(),
            )
        elif isinstance(frame, (BotStoppedSpeakingFrame, InterruptionFrame, EndFrame, CancelFrame)):
            self._flush()
        await self.push_frame(frame, direction)


class FrameDebugTraceProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        recorder: "CallRecorder",
        label: str,
        include_audio: bool = False,
        trace_all: bool = False,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._recorder = recorder
        self._label = label
        self._include_audio = include_audio
        self._trace_all = trace_all
        self._llm_text_parts: list[str] = []

    def _should_trace(self, frame: Frame) -> bool:
        if self._trace_all:
            return True
        name = frame.__class__.__name__
        if isinstance(frame, AudioRawFrame):
            return self._include_audio
        if name.startswith("LLM"):
            return True
        return name in {
            "BotStartedSpeakingFrame",
            "BotStoppedSpeakingFrame",
            "InterimTranscriptionFrame",
            "InterruptionFrame",
            "StartFrame",
            "StopFrame",
            "TTSSpeakFrame",
            "TTSStartedFrame",
            "TTSStoppedFrame",
            "TTSTextFrame",
            "TTSUpdateSettingsFrame",
            "TranscriptionFrame",
            "UserStartedSpeakingFrame",
            "UserStoppedSpeakingFrame",
        }

    def _frame_payload(self, frame: Frame, direction: FrameDirection) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "stage": self._label,
            "frame": frame.__class__.__name__,
            "direction": _direction_name(direction),
        }
        for attr, key in (
            ("text", "text"),
            ("language", "language"),
            ("user_id", "userId"),
            ("timestamp", "timestamp"),
            ("finalized", "finalized"),
            ("append_to_context", "appendToContext"),
            ("skip_tts", "skipTts"),
            ("settings", "settings"),
            ("result", "result"),
        ):
            if hasattr(frame, attr):
                payload[key] = getattr(frame, attr)

        if isinstance(frame, AudioRawFrame):
            audio = bytes(getattr(frame, "audio", b"") or b"")
            num_channels = getattr(frame, "num_channels", 1) or 1
            payload.update(
                {
                    "bytes": len(audio),
                    "sampleRate": getattr(frame, "sample_rate", None),
                    "numChannels": num_channels,
                    "sampleCount": CallRecorder._frame_sample_count(audio, num_channels),
                }
            )
        return payload

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)
        if self._should_trace(frame):
            self._recorder.add_trace("pipeline.frame", **self._frame_payload(frame, direction))
        self._recorder.add_frame_health(
            stage=self._label,
            frame=frame,
            direction=_direction_name(direction),
        )
        if self._label == "post_llm":
            frame_name = frame.__class__.__name__
            if frame_name == "LLMTextFrame":
                text = str(getattr(frame, "text", "") or "")
                if text:
                    self._llm_text_parts.append(text)
                    self._recorder.add_text_event(
                        speaker="llm",
                        source="gemini_chunk",
                        text=text,
                    )
            elif frame_name == "LLMFullResponseEndFrame":
                text = "".join(self._llm_text_parts).strip()
                if text:
                    self._recorder.add_text_event(
                        speaker="llm",
                        source="gemini_final",
                        text=text,
                    )
                else:
                    self._recorder.add_warning("empty_llm_response", stageLabel=self._label)
                self._llm_text_parts = []
        await self.push_frame(frame, direction)


def _extract_stt_latency_ms(result: Any) -> Optional[int]:
    if not isinstance(result, dict):
        return None
    metrics = result.get("metrics")
    if not isinstance(metrics, dict):
        data = result.get("data")
        if isinstance(data, dict):
            metrics = data.get("metrics")
    if not isinstance(metrics, dict):
        return None
    latency = metrics.get("processing_latency")
    if latency is None:
        return None
    try:
        return int(float(latency) * 1000)
    except (TypeError, ValueError):
        return None


@dataclass
class CallRecorder:
    call_sid: str
    agent_id: Optional[str]
    user_id: Optional[str]
    agent_name: str
    user_name: str
    language: str
    customer_context: dict[str, Any]
    reference_id: Optional[str] = None
    recording_target: Path = field(init=False)
    started_at: str = field(init=False)
    _start_monotonic: float = field(init=False)
    _sample_rate: int = field(default=8000)
    _source_num_channels: int = field(default=1)
    _user_audio_segments: list[tuple[int, int, bytes]] = field(default_factory=list)
    _agent_audio_segments: list[tuple[int, int, bytes]] = field(default_factory=list)
    _dialogue: list[dict[str, Any]] = field(default_factory=list)
    _user_audio_bytes: int = field(default=0)
    _agent_audio_bytes: int = field(default=0)
    _agent_audio_samples: int = field(default=0)
    _user_next_sample: int = field(default=0)
    _agent_next_sample: int = field(default=0)
    _trace: list[dict[str, Any]] = field(default_factory=list)
    _clean_log: list[dict[str, Any]] = field(default_factory=list)
    _trace_sequence: int = field(default=0)
    _clean_sequence: int = field(default=0)
    _last_stt_ms: Optional[int] = field(default=None)
    _last_stt_no_output_warn_ms: int = field(default=0)
    _bot_speaking: bool = field(default=False)

    def __post_init__(self) -> None:
        self.started_at = datetime.now(timezone.utc).isoformat()
        self._start_monotonic = time.monotonic()
        self.recording_target = recording_path(self.call_sid)

    def _relative_ms(self) -> int:
        return int((time.monotonic() - self._start_monotonic) * 1000)

    @property
    def user_audio_bytes(self) -> int:
        return self._user_audio_bytes

    @property
    def agent_audio_bytes(self) -> int:
        return self._agent_audio_bytes

    @property
    def agent_audio_duration_ms(self) -> int:
        sample_rate = max(1, int(self._sample_rate or 8000))
        return int((self._agent_audio_samples / sample_rate) * 1000)

    def add_trace(self, event: str, **fields: Any) -> None:
        if not _env_bool("PRD_CALL_DEBUG_TRACE", True):
            return
        self._trace_sequence += 1
        entry = {
            "seq": self._trace_sequence,
            "atMs": self._relative_ms(),
            "event": event,
        }
        entry.update({key: _safe_debug_value(value) for key, value in fields.items()})
        self._trace.append(entry)

        log_entry = {"callSid": self.call_sid, **entry}
        try:
            rendered = json.dumps(log_entry, ensure_ascii=False, default=str)
        except Exception:
            rendered = str(log_entry)
        logger.info("CALL_DEBUG {}", rendered)

    def _add_clean_log(self, kind: str, **fields: Any) -> None:
        if not _env_bool("PRD_CALL_HEALTH_LOG", True):
            return
        self._clean_sequence += 1
        entry = {
            "seq": self._clean_sequence,
            "atMs": self._relative_ms(),
            "kind": kind,
        }
        entry.update({key: _safe_debug_value(value, text_limit=1200) for key, value in fields.items()})
        self._clean_log.append(entry)
        log_entry = {"callSid": self.call_sid, **entry}
        try:
            rendered = json.dumps(log_entry, ensure_ascii=False, default=str)
        except Exception:
            rendered = str(log_entry)
        logger.info("{} {}", kind, rendered)

    def add_health(self, stage: str, **fields: Any) -> None:
        self._add_clean_log("CALL_HEALTH", stage=stage, **fields)

    def add_warning(self, warning_type: str, **fields: Any) -> None:
        self._add_clean_log("CALL_WARN", type=warning_type, **fields)

    def add_error(self, service: str, **fields: Any) -> None:
        self._add_clean_log("CALL_ERROR", service=service, **fields)

    def add_turn_event(self, event: str, **fields: Any) -> None:
        self._add_clean_log("CALL_TURN", event=event, **fields)

    def add_text_event(
        self,
        *,
        speaker: str,
        source: str,
        text: str,
        language: Optional[str] = None,
        **fields: Any,
    ) -> None:
        cleaned = str(text or "").strip()
        if not cleaned:
            return
        self._add_clean_log(
            "CALL_TEXT",
            speaker=speaker,
            source=source,
            language=language,
            text=cleaned,
            **fields,
        )
        if speaker == "user" and source == "sarvam_stt":
            self._last_stt_ms = self._relative_ms()

    def add_frame_health(self, *, stage: str, frame: Frame, direction: str) -> None:
        frame_name = frame.__class__.__name__
        if frame_name == "BotStartedSpeakingFrame" and stage == "post_tts":
            self._bot_speaking = True
            self.add_health("bot_started_speaking", stageLabel=stage, direction=direction)
        elif frame_name in {"BotStoppedSpeakingFrame", "TTSStoppedFrame"} and stage == "post_tts":
            self._bot_speaking = False
            self.add_health("bot_stopped_speaking", stageLabel=stage, frame=frame_name, direction=direction)
        elif frame_name == "UserStartedSpeakingFrame" and stage == "post_stt":
            self.add_health(
                "user_started_speaking",
                stageLabel=stage,
                direction=direction,
                botSpeaking=self._bot_speaking,
            )
            if self._bot_speaking:
                self.add_warning(
                    "possible_talkover",
                    reason="caller_started_while_bot_speaking",
                    stageLabel=stage,
                )
        elif frame_name == "UserStoppedSpeakingFrame" and stage == "post_stt":
            self.add_health("user_stopped_speaking", stageLabel=stage, direction=direction)
        elif frame_name == "InterruptionFrame" and stage in {"post_stt", "post_tts"}:
            if self._bot_speaking:
                self.add_warning(
                    "possible_talkover",
                    reason="interruption_while_bot_speaking",
                    stageLabel=stage,
                    direction=direction,
                )
            else:
                self.add_health(
                    "interruption_frame",
                    stageLabel=stage,
                    direction=direction,
                    botSpeaking=False,
                )
        elif frame_name == "LLMFullResponseStartFrame" and stage == "post_llm":
            self.add_health("llm_response_started", stageLabel=stage)
        elif frame_name == "LLMFullResponseEndFrame" and stage == "post_llm":
            self.add_health("llm_response_finished", stageLabel=stage)
        elif frame_name == "TTSStartedFrame" and stage == "post_tts":
            self.add_health("tts_started", stageLabel=stage)
        elif frame_name == "TTSStoppedFrame" and stage == "post_tts":
            self.add_health("tts_stopped", stageLabel=stage)

    def add_audio_quality(self, speaker: str, frame: AudioRawFrame, *, stats: Optional[dict[str, Any]] = None) -> None:
        audio = bytes(getattr(frame, "audio", b"") or b"")
        num_channels = int(getattr(frame, "num_channels", 1) or 1)
        sample_rate = int(getattr(frame, "sample_rate", self._sample_rate) or self._sample_rate)
        stats = stats or self.audio_quality(audio, num_channels=num_channels)
        self.add_health(
            "audio_quality",
            speaker=speaker,
            sampleRate=sample_rate,
            numChannels=num_channels,
            **stats,
        )
        if sample_rate != 16000 or num_channels != 1:
            self.add_warning(
                "audio_format",
                speaker=speaker,
                sampleRate=sample_rate,
                numChannels=num_channels,
            )
        if speaker == "caller":
            self._maybe_warn_stt_no_output(stats)

    def _maybe_warn_stt_no_output(self, stats: dict[str, Any]) -> None:
        at_ms = self._relative_ms()
        last_stt_ms = self._last_stt_ms
        no_stt_for_ms = at_ms if last_stt_ms is None else at_ms - last_stt_ms
        if no_stt_for_ms < max(1000, _env_int("PRD_CALL_HEALTH_STT_NO_OUTPUT_MS", 4000)):
            return
        if at_ms - self._last_stt_no_output_warn_ms < 4000:
            return
        if str(stats.get("level")) in {"silence", "very_low"}:
            return
        self._last_stt_no_output_warn_ms = at_ms
        self.add_warning(
            "stt_no_output",
            audioMsSinceTranscript=no_stt_for_ms,
            level=stats.get("level"),
            rmsDbfs=stats.get("rmsDbfs"),
            silenceRatio=stats.get("silenceRatio"),
            clippingPercent=stats.get("clippingPercent"),
        )

    @staticmethod
    def _frame_sample_count(audio: bytes, num_channels: int) -> int:
        width_bytes = 2
        safe_channels = max(1, int(num_channels or 1))
        return len(audio) // width_bytes // safe_channels

    @staticmethod
    def audio_quality(audio: bytes, *, num_channels: int = 1) -> dict[str, Any]:
        if not audio:
            return {
                "level": "silence",
                "rmsDbfs": None,
                "peakDbfs": None,
                "clippingPercent": 0.0,
                "silenceRatio": 1.0,
                "sampleCount": 0,
            }
        samples = CallRecorder._decode_mono_samples(audio, max(1, int(num_channels or 1)))
        if not samples:
            return {
                "level": "silence",
                "rmsDbfs": None,
                "peakDbfs": None,
                "clippingPercent": 0.0,
                "silenceRatio": 1.0,
                "sampleCount": 0,
            }
        count = len(samples)
        sum_squares = sum(int(sample) * int(sample) for sample in samples)
        rms = math.sqrt(sum_squares / count)
        peak = max(abs(int(sample)) for sample in samples)
        clipping = sum(1 for sample in samples if abs(int(sample)) >= 32000)
        silence = sum(1 for sample in samples if abs(int(sample)) <= 200)
        rms_dbfs = None if rms <= 0 else round(20 * math.log10(rms / 32768), 1)
        peak_dbfs = None if peak <= 0 else round(20 * math.log10(peak / 32768), 1)
        clipping_percent = round((clipping / count) * 100, 3)
        silence_ratio = round(silence / count, 3)
        if rms_dbfs is None or rms_dbfs < -55:
            level = "silence"
        elif rms_dbfs < -42:
            level = "very_low"
        elif clipping_percent >= 1.0 or (peak_dbfs is not None and peak_dbfs > -1):
            level = "clipping"
        elif rms_dbfs > -12:
            level = "high"
        else:
            level = "normal"
        return {
            "level": level,
            "rmsDbfs": rms_dbfs,
            "peakDbfs": peak_dbfs,
            "clippingPercent": clipping_percent,
            "silenceRatio": silence_ratio,
            "sampleCount": count,
        }

    def append_user_audio(self, frame: AudioRawFrame) -> None:
        self._sample_rate = getattr(frame, "sample_rate", self._sample_rate) or self._sample_rate
        num_channels = getattr(frame, "num_channels", self._source_num_channels) or self._source_num_channels
        self._source_num_channels = num_channels
        audio = bytes(getattr(frame, "audio", b"") or b"")
        if not audio:
            return
        start_sample = self._user_next_sample
        self._user_audio_segments.append((start_sample, num_channels, audio))
        self._user_next_sample = start_sample + self._frame_sample_count(audio, num_channels)
        self._user_audio_bytes += len(audio)

    def append_agent_audio(self, frame: AudioRawFrame) -> None:
        self._sample_rate = getattr(frame, "sample_rate", self._sample_rate) or self._sample_rate
        num_channels = getattr(frame, "num_channels", self._source_num_channels) or self._source_num_channels
        self._source_num_channels = num_channels
        audio = bytes(getattr(frame, "audio", b"") or b"")
        if not audio:
            return
        start_sample = max(self._agent_next_sample, self._user_next_sample)
        self._agent_audio_segments.append((start_sample, num_channels, audio))
        sample_count = self._frame_sample_count(audio, num_channels)
        self._agent_next_sample = start_sample + sample_count
        self._agent_audio_samples += sample_count
        self._agent_audio_bytes += len(audio)

    def add_transcript(self, *, speaker: str, text: str, language: Optional[str] = None, source: str = "realtime") -> None:
        cleaned = str(text or "").strip()
        if not cleaned:
            return
        self._dialogue.append(
            {
                "speaker": speaker,
                "text": cleaned,
                "language": language or self.language,
                "source": source,
                "atMs": self._relative_ms(),
            }
        )
        self._add_clean_log(
            "CALL_PORTAL",
            saved=True,
            speaker=speaker,
            source=source,
            language=language or self.language,
            dialogueCount=len(self._dialogue),
            text=cleaned,
        )

    @staticmethod
    def _decode_mono_samples(audio: bytes, num_channels: int) -> array:
        samples = array("h")
        samples.frombytes(audio)
        if num_channels <= 1:
            return samples

        mono = array("h")
        frame_count = len(samples) // num_channels
        for frame_index in range(frame_count):
            base_index = frame_index * num_channels
            total = 0
            for channel_index in range(num_channels):
                total += samples[base_index + channel_index]
            mono.append(int(total / num_channels))
        return mono

    @staticmethod
    def _mix_channel(decoded_segments: list[tuple[int, array]], total_samples: int) -> array:
        mixed = array("i", [0]) * total_samples
        for start_sample, samples in decoded_segments:
            for index, sample in enumerate(samples):
                mixed[start_sample + index] += int(sample)

        pcm_samples = array("h", [0]) * total_samples
        for index, value in enumerate(mixed):
            if value > 32767:
                value = 32767
            elif value < -32768:
                value = -32768
            pcm_samples[index] = int(value)
        return pcm_samples

    @staticmethod
    def _trim_stereo_silence(left: array, right: array, *, threshold: int = 50, keep_min_samples: int = 4000) -> tuple[array, array]:
        total = max(len(left), len(right))
        if total <= 0:
            return left, right

        def _sample(channel: array, index: int) -> int:
            return int(channel[index]) if index < len(channel) else 0

        start = 0
        end = total
        while start < end and max(abs(_sample(left, start)), abs(_sample(right, start))) <= threshold:
            start += 1
        while end > start and max(abs(_sample(left, end - 1)), abs(_sample(right, end - 1))) <= threshold:
            end -= 1

        if start >= end:
            end = min(total, keep_min_samples)
            start = 0
        elif end - start < keep_min_samples:
            end = min(total, start + keep_min_samples)

        padded_left = array("h", [0]) * (end - start)
        padded_right = array("h", [0]) * (end - start)
        for offset, index in enumerate(range(start, end)):
            padded_left[offset] = _sample(left, index)
            padded_right[offset] = _sample(right, index)
        return padded_left, padded_right

    @staticmethod
    def _interleave_stereo(left: array, right: array) -> array:
        total = max(len(left), len(right))
        interleaved = array("h", [0]) * (total * 2)
        for index in range(total):
            interleaved[index * 2] = int(left[index]) if index < len(left) else 0
            interleaved[index * 2 + 1] = int(right[index]) if index < len(right) else 0
        return interleaved

    def _save_recording(self) -> bool:
        if not self._user_audio_segments and not self._agent_audio_segments:
            return False

        self.recording_target.parent.mkdir(parents=True, exist_ok=True)
        total_samples = 0
        decoded_user_segments: list[tuple[int, array]] = []
        decoded_agent_segments: list[tuple[int, array]] = []
        for segments, decoded_segments in (
            (self._user_audio_segments, decoded_user_segments),
            (self._agent_audio_segments, decoded_agent_segments),
        ):
            for start_sample, num_channels, audio in segments:
                samples = self._decode_mono_samples(audio, num_channels)
                decoded_segments.append((start_sample, samples))
                total_samples = max(total_samples, start_sample + len(samples))

        if total_samples <= 0:
            return False

        user_pcm, agent_pcm = self._trim_stereo_silence(
            self._mix_channel(decoded_user_segments, total_samples),
            self._mix_channel(decoded_agent_segments, total_samples),
        )
        if not user_pcm and not agent_pcm:
            return False
        stereo_pcm = self._interleave_stereo(user_pcm, agent_pcm)

        with wave.open(str(self.recording_target), "wb") as wav_file:
            wav_file.setnchannels(2)
            wav_file.setsampwidth(2)
            wav_file.setframerate(self._sample_rate or 8000)
            wav_file.writeframes(stereo_pcm.tobytes())
        return True

    def finalize(self, *, end_reason: str = "completed") -> dict[str, Any]:
        recording_ready = self._save_recording()
        ended_at = datetime.now(timezone.utc).isoformat()
        duration_seconds = max(0, round((datetime.fromisoformat(ended_at) - datetime.fromisoformat(self.started_at)).total_seconds()))

        try:
            bot_chars = sum(len(str(turn.get("text", ""))) for turn in self._dialogue if turn.get("speaker") == "agent")
            user_chars = sum(len(str(turn.get("text", ""))) for turn in self._dialogue if turn.get("speaker") == "user")
            
            tts_cost = (bot_chars / 10000.0) * 30.0
            stt_cost = (duration_seconds / 3600.0) * 30.0
            
            num_turns = max(1, len(self._dialogue) // 2)
            approx_output_tokens = bot_chars / 4.0
            approx_input_tokens = (400 * num_turns) + ((user_chars + bot_chars) / 4.0) * (num_turns / 2.0)
            
            llm_input_cost_usd = (approx_input_tokens / 1000000.0) * 0.30
            llm_output_cost_usd = (approx_output_tokens / 1000000.0) * 2.50
            llm_cost_inr = (llm_input_cost_usd + llm_output_cost_usd) * 83.0
            
            a1_cost_usd = (duration_seconds / 60.0) * 0.01
            a1_cost_inr = a1_cost_usd * 83.0
            
            total_inr = tts_cost + stt_cost + llm_cost_inr + a1_cost_inr
            
            logger.info(
                "\n" + "="*50 + "\n" +
                "CALL COST SUMMARY (Estimates in INR)\n" +
                "-"*50 + "\n" +
                f"  Duration: {duration_seconds}s | Bot Chars: {bot_chars} | Turns: {num_turns}\n" +
                f"  [1] STT Cost (30 INR/hr):         {stt_cost:.2f} INR\n" +
                f"  [2] TTS Cost (30 INR/10k chars):  {tts_cost:.2f} INR\n" +
                f"  [3] LLM Cost (Gemini Flash):      {llm_cost_inr:.2f} INR  (In: ~{int(approx_input_tokens)} tkns, Out: ~{int(approx_output_tokens)} tkns)\n" +
                f"  [4] A1 Routes (est. $0.01/m):     {a1_cost_inr:.2f} INR\n" +
                "-"*50 + "\n" +
                f"  TOTAL ESTIMATED COST:             {total_inr:.2f} INR\n" +
                "="*50
            )
        except Exception as e:
            logger.warning("Failed to calculate call cost summary: {}", e)

        self._add_clean_log(
            "CALL_END",
            reason=end_reason,
            durationSeconds=duration_seconds,
            recordingReady=recording_ready,
            dialogueCount=len(self._dialogue),
            userAudioBytes=self._user_audio_bytes,
            agentAudioBytes=self._agent_audio_bytes,
            agentAudioMs=self.agent_audio_duration_ms,
        )

        record = {
            "callSid": self.call_sid,
            "agentId": self.agent_id,
            "userId": self.user_id,
            "referenceId": self.reference_id,
            "agentName": self.agent_name,
            "userName": self.user_name,
            "language": self.language,
            "customerContext": self.customer_context,
            "startedAt": self.started_at,
            "endedAt": ended_at,
            "durationSeconds": duration_seconds,
            "endReason": end_reason,
            "turnCount": len(self._dialogue),
            "recordingPath": str(self.recording_target) if recording_ready else None,
            "recordingReady": recording_ready,
            "performance": {
                "userAudioBytes": self._user_audio_bytes,
                "agentAudioBytes": self._agent_audio_bytes,
            },
            "trace": list(self._trace),
            "cleanLog": list(self._clean_log),
            "dialogue": self._dialogue,
        }
        write_call_log(self.call_sid, record)
        return record
