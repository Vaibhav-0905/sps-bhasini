from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
import json

ANALYSIS_ROOT = Path(__file__).resolve().parents[1]
if str(ANALYSIS_ROOT) not in sys.path:
    sys.path.insert(0, str(ANALYSIS_ROOT))

from app.gemini import _extract_json_candidate, _normalize_gemini_report, _parse_structured_response
from app.schemas import GeminiExternalQCReport, GeminiTranscriptResponse


class GeminiResponseParsingTests(unittest.TestCase):
    def test_extract_json_candidate_strips_markdown_fence(self) -> None:
        raw = """```json
        {"primaryLanguage":"hi-IN","languagesDetected":["hi-IN"],"transcriptConfidence":0.9,"segments":[],"notes":[]}
        ```"""
        self.assertEqual(
            _extract_json_candidate(raw),
            '{"primaryLanguage":"hi-IN","languagesDetected":["hi-IN"],"transcriptConfidence":0.9,"segments":[],"notes":[]}',
        )

    def test_parse_structured_response_uses_candidate_part_text(self) -> None:
        response = SimpleNamespace(
            parsed=None,
            text="",
            candidates=[
                SimpleNamespace(
                    content=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                text='```json\n{"primaryLanguage":"hi-IN","languagesDetected":["hi-IN"],"transcriptConfidence":0.9,"segments":[],"notes":[]}\n```'
                            )
                        ]
                    )
                )
            ],
        )

        parsed = _parse_structured_response(response, GeminiTranscriptResponse)
        self.assertEqual(parsed.primary_language, "hi-IN")
        self.assertEqual(parsed.languages_detected, ["hi-IN"])

    def test_parse_structured_response_raises_runtime_error_for_invalid_json(self) -> None:
        response = SimpleNamespace(parsed=None, text='{"primaryLanguage":"hi-IN"', candidates=[])

        with self.assertRaises(RuntimeError):
            _parse_structured_response(response, GeminiTranscriptResponse)

    def test_gemini_external_qc_report_schema_avoids_additional_properties(self) -> None:
        schema_text = json.dumps(GeminiExternalQCReport.model_json_schema())
        self.assertNotIn("additionalProperties", schema_text)

    def test_normalize_gemini_report_preserves_external_contract(self) -> None:
        report = GeminiExternalQCReport.model_validate(
            {
                "sentiment": "Positive",
                "summary": "Short summary",
                "ai_feedback": {
                    "overall_feedback": "Overall",
                    "bot_feedback": "Bot",
                    "customer_experience_feedback": "Customer",
                },
                "scorecard": {
                    "missing_parameters": [
                        {"parameter": "time_to_answer", "reason": "Outbound call"},
                        {"parameter": "product_knowledge", "reason": "Not discussed"},
                    ]
                },
            }
        )

        normalized = _normalize_gemini_report(report)
        self.assertEqual(
            normalized.scorecard.missing_parameters,
            [
                {"time_to_answer": "Outbound call"},
                {"product_knowledge": "Not discussed"},
            ],
        )
        self.assertEqual(normalized.quality_assurance_recommendations.training_recommendations.training_plan_name, "Training Plan")


if __name__ == "__main__":
    unittest.main()
