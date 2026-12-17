from __future__ import annotations

import json
import logging
import subprocess
import wave
from datetime import datetime, timezone
from pathlib import Path

from .catalog import resolve_classification
from .config import AppSettings
from .gemini import GeminiAnalysisClient
from .rules import build_external_response, build_full_transcript, compute_conversation_metrics, infer_call_entities, normalize_report
from .schemas import AnalysisRequest, DialogueTurnInput, ExternalCallQCResponse
from .storage import AnalysisStore

logger = logging.getLogger(__name__)


def _guess_duration_seconds(audio_path: Path | None) -> int | None:
    """Extract the real duration of an audio file in seconds.

    Tries (in order):
      1. mutagen — supports WAV, M4A/AAC, MP3, OGG, FLAC, WMA, etc.
      2. wave module — reliable for PCM WAV files only.
      3. ffprobe — subprocess fallback if ffmpeg is installed.

    Returns None only when every method fails.
    """
    if not audio_path or not audio_path.exists():
        return None

    # 1. Try mutagen (handles virtually every audio container format).
    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(str(audio_path))
        if audio is not None and audio.info is not None:
            length = getattr(audio.info, "length", None)
            if length is not None and float(length) > 0:
                logger.debug("mutagen detected duration %.2fs for %s", length, audio_path.name)
                return int(round(float(length)))
    except Exception as exc:
        logger.debug("mutagen failed for %s: %s", audio_path.name, exc)

    # 2. Fallback: wave module (WAV only).
    if audio_path.suffix.lower() == ".wav":
        try:
            with wave.open(str(audio_path), "rb") as wav_file:
                frames = wav_file.getnframes()
                rate = wav_file.getframerate() or 1
            duration = int(round(frames / rate))
            if duration > 0:
                logger.debug("wave module detected duration %ds for %s", duration, audio_path.name)
                return duration
        except Exception as exc:
            logger.debug("wave module failed for %s: %s", audio_path.name, exc)

    # 3. Fallback: ffprobe (requires ffmpeg installed on the system).
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                str(audio_path),
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if result.returncode == 0:
            probe = json.loads(result.stdout)
            duration_str = probe.get("format", {}).get("duration")
            if duration_str:
                duration = int(round(float(duration_str)))
                if duration > 0:
                    logger.debug("ffprobe detected duration %ds for %s", duration, audio_path.name)
                    return duration
    except Exception as exc:
        logger.debug("ffprobe failed for %s: %s", audio_path.name, exc)

    return None


def _parse_datetime(value: str | None) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = f"{text[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _resolve_duration_seconds(request: AnalysisRequest, audio_path: Path | None) -> int | None:
    started_at = _parse_datetime(request.started_at)
    ended_at = _parse_datetime(request.ended_at)
    if started_at and ended_at:
        timestamp_duration = (ended_at - started_at).total_seconds()
        if timestamp_duration > 0:
            return int(round(timestamp_duration))

    audio_duration = _guess_duration_seconds(audio_path)
    if audio_duration and audio_duration > 0:
        return audio_duration

    if request.duration_seconds and request.duration_seconds > 0:
        return int(request.duration_seconds)

    return None


def _clamp_segment_timestamps(
    segments: list,
    real_duration_seconds: int,
) -> None:
    """Rescale Gemini's segment timestamps to fit within the known real duration.

    Gemini tends to hallucinate increasingly inflated timestamps for longer
    audio files. When we have a ground-truth duration from the audio file
    metadata, we detect the drift and proportionally compress all timestamps
    so they fit within the actual recording length.

    Modifies segments in-place.
    """
    if not segments or real_duration_seconds <= 0:
        return

    max_end = max((seg.end_sec for seg in segments), default=0.0)
    if max_end <= 0:
        return

    # Allow a small tolerance (5% or 3 seconds, whichever is larger) before
    # concluding that Gemini's timestamps have drifted.
    tolerance = max(3.0, real_duration_seconds * 0.05)
    if max_end <= real_duration_seconds + tolerance:
        return

    scale = float(real_duration_seconds) / max_end
    logger.info(
        "Gemini timestamps drifted: max_end=%.1fs vs real_duration=%ds (scale=%.3f). "
        "Rescaling all segment timestamps.",
        max_end,
        real_duration_seconds,
        scale,
    )
    for seg in segments:
        seg.start_sec = round(seg.start_sec * scale, 2)
        seg.end_sec = round(seg.end_sec * scale, 2)


def _normalize_call_id(request: AnalysisRequest) -> str:
    if request.call_id:
        return request.call_id
    return f"call_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"


class AnalysisEngine:
    def __init__(self, settings: AppSettings, store: AnalysisStore):
        self.settings = settings
        self.store = store
        self.gemini = GeminiAnalysisClient(settings)

    async def analyze_request(
        self,
        request: AnalysisRequest,
        *,
        audio_bytes: bytes | None = None,
        audio_filename: str | None = None,
    ) -> ExternalCallQCResponse:
        call_id = _normalize_call_id(request)
        audio_path: Path | None = None
        if audio_bytes:
            audio_path = self.store.save_audio_bytes(call_id, audio_filename or f"{call_id}.audio", audio_bytes)

        metadata_context = {
            "callId": call_id,
            "agentId": request.agent_id,
            "agentName": request.agent_name,
            "userId": request.user_id,
            "userName": request.user_name,
            "languageHint": request.language_hint,
            "startedAt": request.started_at,
            "endedAt": request.ended_at,
            "durationSeconds": request.duration_seconds,
            "source": request.source or ("uploaded_audio" if audio_path else "dialogue_only"),
        }

        # Resolve the real audio duration early so we can:
        # 1. Include it in metadata sent to Gemini (helps produce better timestamps).
        # 2. Use it after transcription to clamp any hallucinated timestamps.
        duration_seconds = _resolve_duration_seconds(request, audio_path)
        if duration_seconds and duration_seconds > 0:
            metadata_context["durationSeconds"] = duration_seconds

        if audio_path is not None:
            try:
                transcript_result = await self.gemini.transcribe_audio(
                    audio_path,
                    metadata=metadata_context,
                    dialogue_hint=request.dialogue,
                )
            except Exception:
                if not request.dialogue:
                    raise
                transcript_result = await self.gemini.enrich_dialogue(request.dialogue, metadata=metadata_context)
        else:
            if not request.dialogue:
                raise ValueError("Either audio or dialogue must be provided for analysis.")
            transcript_result = await self.gemini.enrich_dialogue(request.dialogue, metadata=metadata_context)

        original_transcript = build_full_transcript(transcript_result.segments, english=False)
        english_transcript = build_full_transcript(transcript_result.segments, english=True)

        # Clamp Gemini's hallucinated timestamps to the real audio duration.
        if duration_seconds and duration_seconds > 0:
            _clamp_segment_timestamps(transcript_result.segments, duration_seconds)

        conversation = compute_conversation_metrics(transcript_result.segments, duration_seconds)
        inferred_entities = infer_call_entities(transcript_result.segments)
        effective_agent_name = request.agent_name or inferred_entities.get("agentName")
        effective_user_name = request.user_name or inferred_entities.get("userName")

        report_metadata_context = {
            **metadata_context,
            "agentName": effective_agent_name,
            "userName": effective_user_name,
        }
        if inferred_entities.get("companyName"):
            report_metadata_context["companyName"] = inferred_entities["companyName"]

        analysis_types = self.store.load_analysis_types()
        available_ids = {str(item.get("id")) for item in analysis_types}
        if request.classification_id and request.classification_id not in available_ids:
            raise ValueError(f"Unknown classificationId: {request.classification_id}")
        _, classification_profile = resolve_classification(
            request.classification_id,
            english_transcript or original_transcript,
            analysis_types,
            agent_id=request.agent_id,
            agent_name=effective_agent_name,
        )

        effective_context = dict(request.context or {})
        if inferred_entities:
            effective_context.setdefault("systemInferredContext", inferred_entities)

        report = await self.gemini.generate_report(
            metadata=report_metadata_context,
            classification=classification_profile,
            transcript_payload={
                "primaryLanguage": transcript_result.primary_language,
                "languagesDetected": transcript_result.languages_detected,
                "segments": [item.model_dump(by_alias=True) for item in transcript_result.segments],
                "originalTranscript": original_transcript,
                "englishTranscript": english_transcript,
            },
            conversation_metrics=conversation.model_dump(by_alias=True),
            context=effective_context,
        )
        report = normalize_report(
            report,
            segments=transcript_result.segments,
            total_call_duration=conversation.duration_seconds,
        )

        analysis = build_external_response(
            call_id=call_id,
            audio_file_name=audio_path.name if audio_path else audio_filename,
            recording_path=str(audio_path) if audio_path else request.recording_path,
            language_hint=request.language_hint,
            transcript_result_primary_language=transcript_result.primary_language,
            segments=transcript_result.segments,
            report=report,
            provided_dialogue=request.dialogue,
            audio_used=audio_path is not None,
        )

        if request.persist:
            self.store.save_analysis(call_id, analysis)
        return analysis

    async def import_existing_call(self, call_id: str) -> ExternalCallQCResponse:
        record = self.store.load_source_call(call_id)
        if not record:
            raise FileNotFoundError(f"Source call log not found for {call_id}")

        recording_path = record.get("recordingPath")
        source_audio_path = Path(recording_path) if recording_path else (self.settings.source_recordings_dir / f"{call_id}.wav")
        audio_bytes = source_audio_path.read_bytes() if source_audio_path.exists() else None

        dialogue = [
            DialogueTurnInput(
                speaker=str(item.get("speaker") or "unknown"),
                text=str(item.get("text") or ""),
                language=item.get("language"),
                atMs=item.get("atMs"),
            )
            for item in (record.get("dialogue") or [])
            if str(item.get("text") or "").strip()
        ]

        request = AnalysisRequest(
            callId=call_id,
            languageHint=record.get("language"),
            agentId=record.get("agentId"),
            agentName=record.get("agentName"),
            userId=record.get("userId"),
            userName=record.get("userName"),
            startedAt=record.get("startedAt"),
            endedAt=record.get("endedAt"),
            durationSeconds=record.get("durationSeconds"),
            recordingPath=str(source_audio_path) if source_audio_path.exists() else record.get("recordingPath"),
            source="backend_import",
            context={"trace": record.get("trace") or [], "performance": record.get("performance") or {}},
            dialogue=dialogue,
        )
        return await self.analyze_request(
            request,
            audio_bytes=audio_bytes,
            audio_filename=source_audio_path.name if source_audio_path.exists() else f"{call_id}.wav",
        )
