from __future__ import annotations

import re
from typing import Any

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator, model_validator


def _normalize_speaker(value: str) -> str:
    normalized = re.sub(r"[\s\-]+", "_", (value or "").strip().lower())
    if normalized in {"customer", "caller", "client"}:
        return "user"
    if normalized in {"assistant", "bot", "model"}:
        return "agent"
    if re.fullmatch(r"speaker_0*0", normalized):
        return "user"
    if re.fullmatch(r"speaker_0*1", normalized):
        return "agent"
    if normalized in {"agent", "user", "unknown"}:
        return normalized
    return "unknown"


def _clamp_float(value: Any, minimum: float, maximum: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _clamp_int(value: Any, minimum: int, maximum: int, default: int) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def _clamp_qa_score(value: Any) -> int:
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return -1
    if number == -1:
        return -1
    return max(1, min(5, number))


def _format_seconds_label(value: Any) -> str:
    raw = str(value or "").strip().lower()
    minute_second_match = re.fullmatch(
        r"(?P<minutes>\d+)\s*m(?:in(?:ute)?s?)?\s*(?P<seconds>\d+)\s*s(?:ec(?:ond)?s?)?",
        raw,
    )
    if minute_second_match:
        total_seconds = (int(minute_second_match.group("minutes")) * 60) + int(
            minute_second_match.group("seconds")
        )
    else:
        for suffix in ("seconds", "second", "secs", "sec", "s"):
            if raw.endswith(suffix):
                raw = raw[: -len(suffix)].strip()
                break
        total_seconds = int(round(_clamp_float(raw or value, 0.0, float("inf"), 0.0)))

    minutes, seconds = divmod(max(0, total_seconds), 60)
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds} s"


class DialogueTurnInput(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    speaker: str = Field(validation_alias=AliasChoices("speaker", "Speaker", "Speker"))
    text: str = Field(validation_alias=AliasChoices("text", "Text"))
    language: str | None = Field(default=None, validation_alias=AliasChoices("language", "Language"))
    source: str | None = Field(default=None, validation_alias=AliasChoices("source", "Source"))
    at_ms: int | None = Field(default=None, alias="atMs", validation_alias=AliasChoices("atMs", "at_ms", "AtMs"))
    voice_start_time: float | None = Field(
        default=None,
        alias="voiceStartTime",
        validation_alias=AliasChoices("voiceStartTime", "voice_start_time"),
    )
    voice_end_time: float | None = Field(
        default=None,
        alias="voiceEndTime",
        validation_alias=AliasChoices("voiceEndTime", "voice_end_time"),
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_actionabl_fields(cls, value: Any) -> Any:
        if not isinstance(value, dict):
            return value

        normalized = dict(value)
        if normalized.get("atMs") in (None, "") and normalized.get("at_ms") in (None, ""):
            start_time = normalized.get("voice_start_time", normalized.get("voiceStartTime"))
            try:
                if start_time not in (None, ""):
                    normalized["atMs"] = int(round(float(start_time) * 1000))
            except (TypeError, ValueError):
                pass
        return normalized

    @field_validator("speaker")
    @classmethod
    def validate_speaker(cls, value: str) -> str:
        return _normalize_speaker(value)


class AnalysisRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    call_id: str | None = Field(default=None, alias="callId")
    language_hint: str | None = Field(default=None, alias="languageHint")
    classification_id: str | None = Field(default=None, alias="classificationId")
    agent_id: str | None = Field(default=None, alias="agentId")
    agent_name: str | None = Field(default=None, alias="agentName")
    user_id: str | None = Field(default=None, alias="userId")
    user_name: str | None = Field(default=None, alias="userName")
    started_at: str | None = Field(default=None, alias="startedAt")
    ended_at: str | None = Field(default=None, alias="endedAt")
    duration_seconds: int | None = Field(default=None, alias="durationSeconds")
    recording_path: str | None = Field(default=None, alias="recordingPath")
    source: str | None = None
    persist: bool = True
    context: dict[str, Any] = Field(default_factory=dict)
    dialogue: list[DialogueTurnInput] = Field(default_factory=list)


class TranscriptSegment(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    start_sec: float = Field(default=0.0, alias="startSec")
    end_sec: float = Field(default=0.0, alias="endSec")
    speaker: str = "unknown"
    language: str = "und"
    text: str = ""
    english_text: str = Field(default="", alias="englishText")
    confidence: float = 0.0

    @field_validator("speaker")
    @classmethod
    def validate_speaker(cls, value: str) -> str:
        return _normalize_speaker(value)


class GeminiTranscriptResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    primary_language: str = Field(default="und", alias="primaryLanguage")
    languages_detected: list[str] = Field(default_factory=list, alias="languagesDetected")
    transcript_confidence: float = Field(default=0.0, alias="transcriptConfidence")
    segments: list[TranscriptSegment] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


class QAAudioFile(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    name: str
    ext: str
    id: str
    typ: int = 4


class QATranscriptionSegment(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    speaker: str
    start_time: float
    end_time: float
    transcription: str


class QAPauseSegment(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    start: float
    end: float
    duration: float


class QAPauseSummary(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    segments: list[QAPauseSegment] = Field(default_factory=list)
    total_duration: float = 0.0


class CallManagementScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    call_opening_and_greeting: int = -1
    call_closing_and_wrap_up: int = -1
    call_handling_time: int = -1
    time_to_answer: int = -1
    total_call_duration: str = "0 s"

    @field_validator(
        "call_opening_and_greeting",
        "call_closing_and_wrap_up",
        "call_handling_time",
        "time_to_answer",
        mode="before",
    )
    @classmethod
    def clamp_fields(cls, value: Any) -> int:
        return _clamp_qa_score(value)

    @field_validator("total_call_duration", mode="before")
    @classmethod
    def clamp_total_call_duration(cls, value: Any) -> str:
        return _format_seconds_label(value)


class CommunicationSkillsDetails(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    tone_professionalism: int = -1
    active_listening_and_empathy: int = -1
    communication_skills: int = -1

    @field_validator("*", mode="before")
    @classmethod
    def clamp_fields(cls, value: Any) -> int:
        return _clamp_qa_score(value)


class ComplianceSecurityScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    customer_identification_and_verification: int = -1
    adherence_to_compliance_and_security: int = -1
    data_privacy_and_confidentiality: int = -1

    @field_validator("*", mode="before")
    @classmethod
    def clamp_fields(cls, value: Any) -> int:
        return _clamp_qa_score(value)


class ProblemResolutionScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    first_call_resolution: int = -1
    information_accuracy: int = -1
    product_knowledge: int = -1
    escalation_handling: int = -1

    @field_validator("*", mode="before")
    @classmethod
    def clamp_fields(cls, value: Any) -> int:
        return _clamp_qa_score(value)


class ProcessAdherenceScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    call_script_adherence: int = -1

    @field_validator("call_script_adherence", mode="before")
    @classmethod
    def clamp_fields(cls, value: Any) -> int:
        return _clamp_qa_score(value)


class QADetailedScores(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    call_management: CallManagementScores = Field(default_factory=CallManagementScores)
    communication_skills: CommunicationSkillsDetails = Field(default_factory=CommunicationSkillsDetails)
    compliance_security: ComplianceSecurityScores = Field(default_factory=ComplianceSecurityScores)
    problem_resolution: ProblemResolutionScores = Field(default_factory=ProblemResolutionScores)
    process_adherence: ProcessAdherenceScores = Field(default_factory=ProcessAdherenceScores)


class QAScorecard(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    detailed_scores: QADetailedScores = Field(default_factory=QADetailedScores)
    missing_parameters: list[dict[str, str]] = Field(default_factory=list)
    total_qa_score: float = 0.0
    scoring_scale: str = "1-5, 5 being highest"

    @field_validator("total_qa_score", mode="before")
    @classmethod
    def clamp_total_score(cls, value: Any) -> float:
        return _clamp_float(value, 0.0, 5.0, 0.0)


class GeminiMissingParameter(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    parameter: str = ""
    reason: str = ""


class GeminiQAScorecard(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    detailed_scores: QADetailedScores = Field(default_factory=QADetailedScores)
    missing_parameters: list[GeminiMissingParameter] = Field(default_factory=list)
    total_qa_score: float = 0.0
    scoring_scale: str = "1-5, 5 being highest"

    @field_validator("total_qa_score", mode="before")
    @classmethod
    def clamp_total_score(cls, value: Any) -> float:
        return _clamp_float(value, 0.0, 5.0, 0.0)


class AIFeedback(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    overall_feedback: str = ""
    bot_feedback: str = ""
    customer_experience_feedback: str = ""


class TrainingRecommendationsBlock(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    training_plan_name: str = "Training Plan"
    personalize_coaching: str = ""
    training_plan: str = ""
    actionable_improvements: str = ""


class QualityAssuranceRecommendations(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    training_recommendations: TrainingRecommendationsBlock = Field(default_factory=TrainingRecommendationsBlock)


class ExternalQCReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    sentiment: str = "Neutral"
    summary: str = ""
    ai_feedback: AIFeedback = Field(default_factory=AIFeedback)
    quality_assurance_recommendations: QualityAssuranceRecommendations = Field(
        default_factory=QualityAssuranceRecommendations,
        alias="qualityAssuranceRecommendations",
    )
    scorecard: QAScorecard = Field(default_factory=QAScorecard)
    qc_hitl_check_qc_review: bool = Field(default=False, alias="qcHitlCheckQcReview")
    training_recommendations: int = Field(default=0, alias="trainingRecommendations")

    @field_validator("training_recommendations", mode="before")
    @classmethod
    def clamp_training_recommendations(cls, value: Any) -> int:
        return _clamp_int(value, 0, 1, 0)


class GeminiExternalQCReport(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    sentiment: str = "Neutral"
    summary: str = ""
    ai_feedback: AIFeedback = Field(default_factory=AIFeedback)
    quality_assurance_recommendations: QualityAssuranceRecommendations = Field(
        default_factory=QualityAssuranceRecommendations,
        alias="qualityAssuranceRecommendations",
    )
    scorecard: GeminiQAScorecard = Field(default_factory=GeminiQAScorecard)
    qc_hitl_check_qc_review: bool = Field(default=False, alias="qcHitlCheckQcReview")
    training_recommendations: int = Field(default=0, alias="trainingRecommendations")

    @field_validator("training_recommendations", mode="before")
    @classmethod
    def clamp_training_recommendations(cls, value: Any) -> int:
        return _clamp_int(value, 0, 1, 0)


class ExternalQCAPIResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    transcription: list[QATranscriptionSegment] = Field(default_factory=list)
    pauses: QAPauseSummary = Field(default_factory=QAPauseSummary)
    sentiment: str = "Neutral"
    summary: str = ""
    scorecard: QAScorecard = Field(default_factory=QAScorecard)


class TranscriptInputReview(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    provided: bool = False
    used_as_hint: bool = False
    source_of_truth: str = "audio"
    accuracy: str = "not_provided"
    match_score: float = 0.0
    input_turns: int = 0
    final_turns: int = 0
    accepted_turns: int = 0
    modified_turns: int = 0
    added_turns: int = 0
    removed_turns: int = 0
    summary: str = ""

    @field_validator("match_score", mode="before")
    @classmethod
    def clamp_match_score(cls, value: Any) -> float:
        return _clamp_float(value, 0.0, 1.0, 0.0)


class ExternalCallQCResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    audio_file: list[QAAudioFile] = Field(default_factory=list)
    detectedlanguage: str = "und"
    transcript: str = ""
    translation: str = ""
    api_response: ExternalQCAPIResponse = Field(default_factory=ExternalQCAPIResponse)
    audio_sentiment: str = "Neutral"
    transciptions: list[QATranscriptionSegment] = Field(default_factory=list)
    call_management: CallManagementScores = Field(default_factory=CallManagementScores)
    summary: str = ""
    communication_skills_details: CommunicationSkillsDetails = Field(default_factory=CommunicationSkillsDetails)
    compliance_security: ComplianceSecurityScores = Field(default_factory=ComplianceSecurityScores)
    problem_resolution: ProblemResolutionScores = Field(default_factory=ProblemResolutionScores)
    process_adherence: ProcessAdherenceScores = Field(default_factory=ProcessAdherenceScores)
    scoring_scale: str = "1-5, 5 being highest"
    total_qa_score: float = 0.0
    qc_hitl_check_qc_review: bool = False
    training_recommendations: int = 0
    ai_feedback: AIFeedback = Field(default_factory=AIFeedback)
    quality_assurance_recommendations: QualityAssuranceRecommendations = Field(default_factory=QualityAssuranceRecommendations)
    transcript_input_review: TranscriptInputReview = Field(default_factory=TranscriptInputReview)

    @field_validator("total_qa_score", mode="before")
    @classmethod
    def clamp_total_score(cls, value: Any) -> float:
        return _clamp_float(value, 0.0, 5.0, 0.0)

    @field_validator("training_recommendations", mode="before")
    @classmethod
    def clamp_training_recommendations(cls, value: Any) -> int:
        return _clamp_int(value, 0, 1, 0)


class ClassificationInfo(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str
    name: str
    description: str
    auto_detected: bool = Field(default=True, alias="autoDetected")
    detection_score: float = Field(default=0.0, alias="detectionScore")
    source: str = ""
    category: str = ""
    matched_agent_id: str | None = Field(default=None, alias="matchedAgentId")
    matched_agent_name: str | None = Field(default=None, alias="matchedAgentName")

    @field_validator("detection_score", mode="before")
    @classmethod
    def clamp_detection_score(cls, value: Any) -> float:
        return _clamp_float(value, 0.0, 100.0, 0.0)


class ConversationMetrics(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    duration_seconds: int = Field(alias="durationSeconds")
    total_turns: int = Field(alias="totalTurns")
    agent_turns: int = Field(alias="agentTurns")
    user_turns: int = Field(alias="userTurns")
    total_words: int = Field(alias="totalWords")
    agent_words: int = Field(alias="agentWords")
    user_words: int = Field(alias="userWords")
    talk_share_agent_pct: int = Field(alias="talkShareAgentPct")
    talk_share_user_pct: int = Field(alias="talkShareUserPct")
    average_turn_length_words: float = Field(alias="averageTurnLengthWords")
    languages_detected: list[str] = Field(default_factory=list, alias="languagesDetected")
    primary_language: str = Field(alias="primaryLanguage")


class SourceCallSummary(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    call_id: str = Field(alias="callId")
    agent_id: str | None = Field(default=None, alias="agentId")
    agent_name: str | None = Field(default=None, alias="agentName")
    user_id: str | None = Field(default=None, alias="userId")
    user_name: str | None = Field(default=None, alias="userName")
    language: str | None = None
    started_at: str | None = Field(default=None, alias="startedAt")
    duration_seconds: int | None = Field(default=None, alias="durationSeconds")
    recording_ready: bool = Field(default=False, alias="recordingReady")
