from __future__ import annotations

import hashlib
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .schemas import (
    ConversationMetrics,
    DialogueTurnInput,
    ExternalCallQCResponse,
    ExternalQCReport,
    TranscriptSegment,
    TranscriptInputReview,
    _format_seconds_label,
)

SPEAKER_EXPORT_MAP = {
    "agent": "SPEAKER_01",
    "user": "SPEAKER_00",
    "unknown": "UNKNOWN",
}


def count_words(text: str) -> int:
    return len([chunk for chunk in str(text or "").split() if chunk])


def build_full_transcript(segments: list[TranscriptSegment], *, english: bool) -> str:
    lines: list[str] = []
    for segment in segments:
        text = segment.english_text if english else segment.text
        if not text.strip():
            continue
        lines.append(f"{segment.speaker}: {text.strip()}")
    return "\n".join(lines).strip()


def compute_conversation_metrics(segments: list[TranscriptSegment], duration_seconds: int | None) -> ConversationMetrics:
    agent_turns = [item for item in segments if item.speaker == "agent"]
    user_turns = [item for item in segments if item.speaker == "user"]

    agent_words = sum(count_words(item.text) for item in agent_turns)
    user_words = sum(count_words(item.text) for item in user_turns)
    total_words = agent_words + user_words
    max_end = max((item.end_sec for item in segments), default=0.0)
    resolved_duration = int(round(duration_seconds or max_end or 0))

    languages: list[str] = []
    for segment in segments:
        if segment.language and segment.language not in languages:
            languages.append(segment.language)

    average_turn = round((total_words / len(segments)), 1) if segments else 0.0
    talk_share_agent = round((agent_words / total_words) * 100) if total_words else 0
    talk_share_user = 100 - talk_share_agent if total_words else 0
    primary_language = languages[0] if languages else "und"

    return ConversationMetrics(
        durationSeconds=resolved_duration,
        totalTurns=len(segments),
        agentTurns=len(agent_turns),
        userTurns=len(user_turns),
        totalWords=total_words,
        agentWords=agent_words,
        userWords=user_words,
        talkShareAgentPct=talk_share_agent,
        talkShareUserPct=talk_share_user,
        averageTurnLengthWords=average_turn,
        languagesDetected=languages,
        primaryLanguage=primary_language,
    )


def _clean_entity(value: str) -> str:
    cleaned = str(value or "").strip(" .,!?:;-'\"")
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def infer_call_entities(segments: list[TranscriptSegment]) -> dict[str, Any]:
    agent_name: str | None = None
    user_name: str | None = None
    company_name: str | None = None

    generic_user_names = {"there", "sir", "madam", "ji", "friend", "team"}
    intro_patterns = [
        re.compile(
            r"\b(?:i am|i'm|this is)\s+(?P<agent>[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,2})\s+from\s+(?P<company>[A-Z][A-Za-z0-9&.' -]+?)(?:[,.!?]|$)",
            re.IGNORECASE,
        ),
        re.compile(
            r"\b(?:this side|my name is)\s+(?P<agent>[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,2})(?:\s+from\s+(?P<company>[A-Z][A-Za-z0-9&.' -]+?)(?:[,.!?]|$))?",
            re.IGNORECASE,
        ),
    ]
    greeting_pattern = re.compile(
        r"\b(?:hello|hi|good morning|good afternoon|good evening|namaste)\s+(?P<user>[A-Z][A-Za-z'.-]+(?:\s+[A-Z][A-Za-z'.-]+){0,2})",
        re.IGNORECASE,
    )

    for index, segment in enumerate([item for item in segments if item.speaker == "agent"][:4]):
        text = (segment.english_text or segment.text or "").strip()
        if not text:
            continue

        if index == 0 and not user_name:
            greeting_match = greeting_pattern.search(text)
            if greeting_match:
                candidate = _clean_entity(greeting_match.group("user"))
                if candidate and candidate.lower() not in generic_user_names:
                    user_name = candidate

        for pattern in intro_patterns:
            match = pattern.search(text)
            if not match:
                continue
            if not agent_name:
                agent_name = _clean_entity(match.group("agent"))
            company_group = match.groupdict().get("company")
            if company_group and not company_name:
                company_name = _clean_entity(company_group)
            break

    inferred: dict[str, Any] = {}
    if agent_name:
        inferred["agentName"] = agent_name
    if user_name:
        inferred["userName"] = user_name
    if company_name:
        inferred["companyName"] = company_name
    if inferred:
        inferred["source"] = "transcript_inference"
        inferred["confidence"] = "high" if agent_name and company_name else "medium"
    return inferred


def normalize_report(
    report: ExternalQCReport,
    *,
    segments: list[TranscriptSegment],
    total_call_duration: float | None = None,
) -> ExternalQCReport:
    normalized = report.model_copy(deep=True)
    normalized.sentiment = str(normalized.sentiment or "Neutral").strip() or "Neutral"
    normalized.summary = str(normalized.summary or "").strip()
    normalized.ai_feedback.overall_feedback = str(normalized.ai_feedback.overall_feedback or "").strip()
    normalized.ai_feedback.bot_feedback = str(normalized.ai_feedback.bot_feedback or "").strip()
    normalized.ai_feedback.customer_experience_feedback = str(normalized.ai_feedback.customer_experience_feedback or "").strip()
    recommendations = _normalize_training_recommendations_block(normalized)
    normalized.scorecard.scoring_scale = "1-5, 5 being highest"

    if not normalized.summary:
        english_transcript = _flatten_transcript(segments, english=True)
        normalized.summary = english_transcript[:500].strip()

    if not normalized.ai_feedback.overall_feedback:
        normalized.ai_feedback.overall_feedback = normalized.summary
    if not normalized.ai_feedback.bot_feedback:
        normalized.ai_feedback.bot_feedback = normalized.summary
    if not normalized.ai_feedback.customer_experience_feedback:
        normalized.ai_feedback.customer_experience_feedback = normalized.summary

    if normalized.training_recommendations:
        if not recommendations.training_plan:
            recommendations.training_plan = normalized.ai_feedback.overall_feedback or normalized.summary
    else:
        if not recommendations.training_plan:
            recommendations.training_plan = "No formal training plan is required at this time."

    resolved_total_call_duration = total_call_duration
    if resolved_total_call_duration is None:
        resolved_total_call_duration = max((segment.end_sec for segment in segments), default=0.0)
    normalized.scorecard.detailed_scores.call_management.total_call_duration = _format_seconds_label(
        round(max(0.0, float(resolved_total_call_duration)), 2)
    )

    return normalized


def _normalize_training_recommendations_block(report: ExternalQCReport):
    recommendations = report.quality_assurance_recommendations.training_recommendations
    recommendations.training_plan_name = str(recommendations.training_plan_name or "Training Plan").strip() or "Training Plan"
    recommendations.training_plan = str(recommendations.training_plan or "").strip()
    recommendations.personalize_coaching = ""
    recommendations.actionable_improvements = ""
    return recommendations


def _flatten_transcript(segments: list[TranscriptSegment], *, english: bool) -> str:
    parts: list[str] = []
    for segment in segments:
        text = (segment.english_text if english else segment.text).strip()
        if text:
            parts.append(text)
    return " ".join(parts).strip()


def _export_speaker_label(speaker: str) -> str:
    return SPEAKER_EXPORT_MAP.get(str(speaker or "").strip().lower(), "UNKNOWN")


def _segment_exports(segments: list[TranscriptSegment]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for segment in segments:
        # Export per-turn transcript text in the speaker's original language/script.
        text = (segment.text or segment.english_text or "").strip()
        if not text:
            continue
        payload.append(
            {
                "speaker": _export_speaker_label(segment.speaker),
                "start_time": round(float(segment.start_sec), 3),
                "end_time": round(float(segment.end_sec), 3),
                "transcription": text,
            }
        )
    return payload


def _pause_summary(segments: list[TranscriptSegment], minimum_gap_seconds: float = 5.0) -> dict[str, Any]:
    ordered = sorted(segments, key=lambda item: (item.start_sec, item.end_sec))
    pauses: list[dict[str, Any]] = []
    for previous, current in zip(ordered, ordered[1:]):
        gap = float(current.start_sec) - float(previous.end_sec)
        if gap <= minimum_gap_seconds:
            continue
        pauses.append(
            {
                "start": round(float(previous.end_sec), 3),
                "end": round(float(current.start_sec), 3),
                "duration": round(gap, 3),
            }
        )
    return {
        "segments": pauses,
        "total_duration": round(sum(item["duration"] for item in pauses), 2),
    }


def _audio_file_id(recording_path: str | None, fallback_id: str) -> str:
    if recording_path:
        path = Path(recording_path)
        if path.exists():
            try:
                return hashlib.sha1(path.read_bytes()).hexdigest()
            except OSError:
                pass
    return fallback_id


def _base_language(language: str | None) -> str:
    value = str(language or "").strip()
    if not value:
        return "und"
    return value.split("-", 1)[0].lower()


def _normalize_compare_text(text: str) -> str:
    normalized = re.sub(r"[^\w\s]+", " ", str(text or "").strip().lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", normalized).strip()


def _compact_turns(items: list[DialogueTurnInput] | list[TranscriptSegment]) -> list[dict[str, str]]:
    turns: list[dict[str, str]] = []
    for item in items:
        speaker = str(getattr(item, "speaker", "unknown") or "unknown").strip().lower() or "unknown"
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            continue
        if turns and turns[-1]["speaker"] == speaker:
            turns[-1]["text"] = f"{turns[-1]['text']} {text}".strip()
            continue
        turns.append({"speaker": speaker, "text": text})
    return turns


def build_transcript_input_review(
    *,
    provided_dialogue: list[DialogueTurnInput] | None,
    segments: list[TranscriptSegment],
    audio_used: bool,
) -> TranscriptInputReview:
    if not provided_dialogue:
        summary = (
            "No transcript was provided. The analysis was generated from the audio recording."
            if audio_used
            else "No separate transcript review was performed because the analysis was generated from the supplied dialogue only."
        )
        return TranscriptInputReview(
            provided=False,
            used_as_hint=False,
            source_of_truth="audio" if audio_used else "provided_transcript",
            accuracy="not_provided",
            summary=summary,
        )

    if not audio_used:
        return TranscriptInputReview(
            provided=True,
            used_as_hint=False,
            source_of_truth="provided_transcript",
            accuracy="not_checked",
            input_turns=len(_compact_turns(provided_dialogue)),
            final_turns=len(_compact_turns(segments)),
            summary="The analysis was generated from the supplied transcript because no audio recording was available for comparison.",
        )

    provided_turns = _compact_turns(provided_dialogue)
    final_turns = _compact_turns(segments)
    provided_keys = [f"{turn['speaker']}:{_normalize_compare_text(turn['text'])}" for turn in provided_turns]
    final_keys = [f"{turn['speaker']}:{_normalize_compare_text(turn['text'])}" for turn in final_turns]

    matcher = SequenceMatcher(a=provided_keys, b=final_keys, autojunk=False)
    accepted_turns = 0
    modified_turns = 0
    added_turns = 0
    removed_turns = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        provided_count = i2 - i1
        final_count = j2 - j1
        if tag == "equal":
            accepted_turns += provided_count
        elif tag == "replace":
            modified_turns += min(provided_count, final_count)
            if final_count > provided_count:
                added_turns += final_count - provided_count
            elif provided_count > final_count:
                removed_turns += provided_count - final_count
        elif tag == "insert":
            added_turns += final_count
        elif tag == "delete":
            removed_turns += provided_count

    provided_text = " ".join(_normalize_compare_text(turn["text"]) for turn in provided_turns)
    final_text = " ".join(_normalize_compare_text(turn["text"]) for turn in final_turns)
    match_score = round(SequenceMatcher(a=provided_text, b=final_text, autojunk=False).ratio(), 3)

    if match_score >= 0.92 and modified_turns == 0 and added_turns == 0 and removed_turns == 0:
        accuracy = "accurate"
        summary = (
            "The provided transcript closely matched the recording and was accepted without material changes. "
            "The final analysis still treated the audio as the source of truth."
        )
    elif match_score >= 0.7:
        accuracy = "partially_accurate"
        summary = (
            "The provided transcript was useful as a supporting hint, but the final transcript was corrected against the audio. "
            f"{accepted_turns} turn(s) matched, {modified_turns} were adjusted, {added_turns} were added from audio, "
            f"and {removed_turns} supplied turn(s) were not retained."
        )
    else:
        accuracy = "not_accurate"
        summary = (
            "The provided transcript did not sufficiently match the recording. "
            "The final analysis relied primarily on the audio and includes substantial corrections relative to the supplied transcript."
        )

    return TranscriptInputReview(
        provided=True,
        used_as_hint=True,
        source_of_truth="audio",
        accuracy=accuracy,
        match_score=match_score,
        input_turns=len(provided_turns),
        final_turns=len(final_turns),
        accepted_turns=accepted_turns,
        modified_turns=modified_turns,
        added_turns=added_turns,
        removed_turns=removed_turns,
        summary=summary,
    )


def build_external_response(
    *,
    call_id: str,
    audio_file_name: str | None,
    recording_path: str | None,
    language_hint: str | None,
    transcript_result_primary_language: str,
    segments: list[TranscriptSegment],
    report: ExternalQCReport,
    provided_dialogue: list[DialogueTurnInput] | None = None,
    audio_used: bool = True,
) -> ExternalCallQCResponse:
    report = report.model_copy(deep=True)
    _normalize_training_recommendations_block(report)
    original_transcript = _flatten_transcript(segments, english=False)
    translated_transcript = _flatten_transcript(segments, english=True) or original_transcript
    exported_segments = _segment_exports(segments)
    pause_summary = _pause_summary(segments)
    transcript_input_review = build_transcript_input_review(
        provided_dialogue=provided_dialogue,
        segments=segments,
        audio_used=audio_used,
    )
    audio_name = audio_file_name or (Path(recording_path).name if recording_path else f"{call_id}.wav")
    audio_ext = Path(audio_name).suffix.lstrip(".").lower() or "wav"
    detailed_scores = report.scorecard.detailed_scores

    return ExternalCallQCResponse.model_validate(
        {
            "audio_file": [
                {
                    "name": audio_name,
                    "ext": audio_ext,
                    "id": _audio_file_id(recording_path, call_id),
                    "typ": 4,
                }
            ],
            "detectedlanguage": _base_language(transcript_result_primary_language or language_hint),
            "transcript": original_transcript,
            "translation": translated_transcript,
            "api_response": {
                "transcription": exported_segments,
                "pauses": pause_summary,
                "sentiment": report.sentiment,
                "summary": report.summary,
                "scorecard": report.scorecard.model_dump(),
            },
            "audio_sentiment": report.sentiment,
            "transciptions": exported_segments,
            "call_management": detailed_scores.call_management.model_dump(),
            "summary": report.summary,
            "communication_skills_details": detailed_scores.communication_skills.model_dump(),
            "compliance_security": detailed_scores.compliance_security.model_dump(),
            "problem_resolution": detailed_scores.problem_resolution.model_dump(),
            "process_adherence": detailed_scores.process_adherence.model_dump(),
            "scoring_scale": report.scorecard.scoring_scale,
            "total_qa_score": report.scorecard.total_qa_score,
            "qc_hitl_check_qc_review": report.qc_hitl_check_qc_review,
            "training_recommendations": report.training_recommendations,
            "ai_feedback": report.ai_feedback,
            "quality_assurance_recommendations": report.quality_assurance_recommendations,
            "transcript_input_review": transcript_input_review.model_dump(),
        }
    )
