from __future__ import annotations

import asyncio
import json
from pathlib import Path
import re
from textwrap import dedent
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel

from .config import AppSettings
from .schemas import DialogueTurnInput, ExternalQCReport, GeminiExternalQCReport, GeminiTranscriptResponse


def _extract_json_candidate(raw_text: str) -> str:
    candidate = str(raw_text or "").strip()
    if not candidate:
        return ""

    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*", "", candidate, count=1, flags=re.IGNORECASE)
        candidate = re.sub(r"\s*```$", "", candidate, count=1)

    start_positions = [index for index in (candidate.find("{"), candidate.find("[")) if index != -1]
    if not start_positions:
        return candidate

    start = min(start_positions)
    end = max(candidate.rfind("}"), candidate.rfind("]"))
    if end >= start:
        candidate = candidate[start : end + 1]
    return candidate.strip()


def _response_text_candidates(response: Any) -> list[str]:
    candidates: list[str] = []

    primary_text = getattr(response, "text", None)
    if isinstance(primary_text, str) and primary_text.strip():
        candidates.append(primary_text)

    for item in getattr(response, "candidates", []) or []:
        content = getattr(item, "content", None)
        for part in getattr(content, "parts", []) or []:
            text = getattr(part, "text", None)
            if isinstance(text, str) and text.strip():
                candidates.append(text)
    return candidates


def _parse_structured_response(response: Any, schema: type[BaseModel]) -> BaseModel:
    parsed = getattr(response, "parsed", None)
    if parsed is not None:
        return schema.model_validate(parsed)

    parse_errors: list[str] = []
    for raw_text in _response_text_candidates(response):
        candidate = _extract_json_candidate(raw_text)
        if not candidate:
            continue
        try:
            return schema.model_validate(json.loads(candidate))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            parse_errors.append(str(exc))

    detail = parse_errors[-1] if parse_errors else "empty response"
    raise RuntimeError(f"Gemini returned invalid JSON: {detail}")


def _normalize_gemini_report(report: GeminiExternalQCReport) -> ExternalQCReport:
    payload = report.model_dump(by_alias=True)
    payload["scorecard"]["missing_parameters"] = [
        {item.parameter: item.reason}
        for item in report.scorecard.missing_parameters
        if str(item.parameter or "").strip() and str(item.reason or "").strip()
    ]
    return ExternalQCReport.model_validate(payload)


class GeminiAnalysisClient:
    def __init__(self, settings: AppSettings):
        self.settings = settings
        self._client = genai.Client(api_key=settings.gemini_api_key) if settings.gemini_api_key else None

    def _require_client(self) -> genai.Client:
        if self._client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured for the analysis service.")
        return self._client

    async def _wait_for_file(self, file_name: str) -> None:
        client = self._require_client()
        deadline = asyncio.get_running_loop().time() + self.settings.upload_poll_timeout_seconds
        while True:
            current = await asyncio.to_thread(client.files.get, name=file_name)
            state = getattr(current, "state", None)
            if state == types.FileState.ACTIVE:
                return
            if state == types.FileState.FAILED:
                detail = getattr(current, "error", None) or "Gemini file processing failed."
                raise RuntimeError(str(detail))
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError(f"Timed out waiting for Gemini to process uploaded audio: {file_name}")
            await asyncio.sleep(self.settings.upload_poll_interval_seconds)

    async def _generate_structured_content(
        self,
        *,
        model: str,
        contents: Any,
        schema: type[BaseModel],
        temperature: float,
        max_output_tokens: int,
        attempts: int = 2,
    ) -> BaseModel:
        client = self._require_client()
        last_error: RuntimeError | None = None
        for _ in range(max(1, attempts)):
            response = await client.aio.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                    response_mime_type="application/json",
                    response_schema=schema,
                ),
            )
            try:
                return _parse_structured_response(response, schema)
            except RuntimeError as exc:
                last_error = exc
                continue

        raise last_error or RuntimeError("Gemini returned an invalid structured response.")

    async def transcribe_audio(
        self,
        audio_path: Path,
        *,
        metadata: dict[str, Any],
        dialogue_hint: list[DialogueTurnInput] | None = None,
    ) -> GeminiTranscriptResponse:
        client = self._require_client()
        uploaded = await asyncio.to_thread(client.files.upload, file=str(audio_path))
        try:
            if getattr(uploaded, "name", None):
                await self._wait_for_file(uploaded.name)

            dialogue_hint_json = json.dumps([turn.model_dump(by_alias=True) for turn in (dialogue_hint or [])], ensure_ascii=False)
            metadata_json = json.dumps(metadata, ensure_ascii=False)
            prompt = dedent(
                f"""
                Analyze this phone-call recording and return a strict JSON transcript.

                Metadata:
                {metadata_json}

                Optional existing dialogue hint. Use it only as a weak hint if audio is unclear. Prefer the recording over the hint:
                {dialogue_hint_json}

                Requirements:
                - Split the transcript into chronological segments.
                - Use only these speaker labels: "agent", "user", "unknown".
                - Preserve the original language/script exactly in `text`.
                - Fill `englishText` with a fluent English translation for every segment.
                - Use BCP-47 style language codes when possible, such as en-IN, hi-IN, mr-IN, ta-IN, te-IN, bn-IN, gu-IN, pa-IN.
                - If the segment is code-mixed, keep the original code-mixed text and choose the dominant language code.
                - Add approximate timestamps in seconds.
                - If something is inaudible, use "[inaudible]" rather than inventing words.
                - Keep confidence between 0 and 1.
                - If `durationSeconds` is provided in the metadata, the total recording length is that many seconds. Ensure all segment timestamps (startSec, endSec) stay within [0, durationSeconds]. Do not generate timestamps beyond the recording's actual length.
                - Return JSON only. Do not add markdown, prose, or code fences.
                - Keep the JSON compact and schema-valid.
                - Merge adjacent utterances from the same speaker when they are separated by only a short pause.
                - Keep the total segment count as low as possible while preserving the conversation flow, and stay under 120 segments unless absolutely necessary.
                - Escape quotes correctly and do not include raw line breaks inside string values.
                """
            ).strip()

            return await self._generate_structured_content(
                model=self.settings.gemini_transcription_model,
                contents=[uploaded, prompt],
                schema=GeminiTranscriptResponse,
                temperature=self.settings.transcription_temperature,
                max_output_tokens=self.settings.transcription_max_output_tokens,
            )
        finally:
            if self.settings.cleanup_uploaded_files and getattr(uploaded, "name", None):
                try:
                    await asyncio.to_thread(client.files.delete, name=uploaded.name)
                except Exception:
                    pass

    async def enrich_dialogue(self, dialogue: list[DialogueTurnInput], *, metadata: dict[str, Any]) -> GeminiTranscriptResponse:
        client = self._require_client()
        prompt = dedent(
            f"""
            Convert the supplied dialogue into a structured multilingual transcript JSON.

            Metadata:
            {json.dumps(metadata, ensure_ascii=False)}

            Dialogue:
            {json.dumps([turn.model_dump(by_alias=True) for turn in dialogue], ensure_ascii=False)}

            Requirements:
            - Keep the original text in `text`.
            - Add a fluent English translation in `englishText` for every segment.
            - Infer a language code per segment.
            - Preserve the supplied speaker labels, normalizing them to agent/user/unknown.
            - If timing is unavailable, create monotonically increasing approximate timestamps.
            - Return JSON only. Do not add markdown, prose, or code fences.
            - Keep the JSON compact and schema-valid.
            - Merge adjacent utterances from the same speaker when they form one natural turn.
            - Keep the total segment count as low as possible while preserving the conversation flow, and stay under 120 segments unless absolutely necessary.
            """
        ).strip()

        return await self._generate_structured_content(
            model=self.settings.gemini_transcription_model,
            contents=prompt,
            schema=GeminiTranscriptResponse,
            temperature=self.settings.transcription_temperature,
            max_output_tokens=self.settings.transcription_max_output_tokens,
        )

    async def generate_report(
        self,
        *,
        metadata: dict[str, Any],
        classification: dict[str, Any],
        transcript_payload: dict[str, Any],
        conversation_metrics: dict[str, Any],
        context: dict[str, Any],
    ) -> ExternalQCReport:
        client = self._require_client()
        prompt = dedent(
            f"""
            You are a senior call-center QA analyst preparing a strict JSON QA report.

            Metadata:
            {json.dumps(metadata, ensure_ascii=False)}

            Classification profile:
            {json.dumps(classification, ensure_ascii=False)}

            Conversation metrics:
            {json.dumps(conversation_metrics, ensure_ascii=False)}

            Additional context:
            {json.dumps(context, ensure_ascii=False)}

            Transcript payload:
            {json.dumps(transcript_payload, ensure_ascii=False)}

            Instructions:
            - Write every field in English, even if the call happened in another language.
            - Return only JSON matching the schema.
            - Base every score and statement only on the supplied transcript and context.
            - Keep `summary` concise and evidence-based.
            - Return `ai_feedback` as an object with exactly these fields: `overall_feedback`, `bot_feedback`, `customer_experience_feedback`.
            - Return `qualityAssuranceRecommendations.training_recommendations` as an object with exactly these fields: `training_plan_name`, `personalize_coaching`, `training_plan`, `actionable_improvements`.
            - Set `qualityAssuranceRecommendations.training_recommendations.training_plan_name` exactly to `Training Plan`.
            - Write `ai_feedback.overall_feedback` as a concise, professional overall assessment of the call in 2 to 4 sentences.
            - Write `ai_feedback.bot_feedback` as professional feedback focused on the bot or agent performance, including strengths, risks, and next-step coaching when relevant.
            - Write `ai_feedback.customer_experience_feedback` as professional feedback focused on the customer's experience, engagement, friction, and overall interaction quality.
            - Write `qualityAssuranceRecommendations.training_recommendations.training_plan` as a practical short training plan.
            - Set `qualityAssuranceRecommendations.training_recommendations.personalize_coaching` exactly to an empty string.
            - Set `qualityAssuranceRecommendations.training_recommendations.actionable_improvements` exactly to an empty string.
            - Set `sentiment` to one of: Positive, Neutral, Negative, Mixed.
            - In `scorecard.detailed_scores`, return these exact groups and fields:
              - `call_management`: `call_opening_and_greeting`, `call_closing_and_wrap_up`, `call_handling_time`, `time_to_answer`, `total_call_duration`
              - `communication_skills`: `tone_professionalism`, `active_listening_and_empathy`, `communication_skills`
              - `compliance_security`: `customer_identification_and_verification`, `adherence_to_compliance_and_security`, `data_privacy_and_confidentiality`
              - `problem_resolution`: `first_call_resolution`, `information_accuracy`, `product_knowledge`, `escalation_handling`
              - `process_adherence`: `call_script_adherence`
            - Set `scorecard.detailed_scores.call_management.total_call_duration` as a short duration string like `45 s`, `1m 05s`, or `2m 18s`.
            - Use integers from 1 to 5 for scored fields, and use -1 only when the transcript truly lacks the evidence needed to score.
            - In `scorecard.missing_parameters`, return an array of objects with exactly these fields: `parameter`, `reason`.
            - Use the field name in `parameter` and a short explanation in `reason`.
            - Set `scorecard.total_qa_score` on a 0 to 5 scale.
            - Set `scorecard.scoring_scale` exactly to `1-5, 5 being highest`.
            - Set `qcHitlCheckQcReview` to true when missing evidence, ambiguity, or quality risk warrants manual review.
            - Set `trainingRecommendations` to 1 when coaching is recommended, otherwise 0.
            - Always populate `qualityAssuranceRecommendations.training_recommendations`, even when `trainingRecommendations` is 0.
            """
        ).strip()

        report = await self._generate_structured_content(
            model=self.settings.gemini_report_model,
            contents=prompt,
            schema=GeminiExternalQCReport,
            temperature=self.settings.report_temperature,
            max_output_tokens=self.settings.report_max_output_tokens,
        )
        return _normalize_gemini_report(report)
