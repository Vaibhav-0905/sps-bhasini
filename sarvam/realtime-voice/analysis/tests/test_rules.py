from __future__ import annotations

import sys
import unittest
from pathlib import Path

ANALYSIS_ROOT = Path(__file__).resolve().parents[1]
if str(ANALYSIS_ROOT) not in sys.path:
    sys.path.insert(0, str(ANALYSIS_ROOT))

from app.catalog import load_analysis_profiles, resolve_classification
from app.rules import build_external_response, compute_conversation_metrics, infer_call_entities, normalize_report
from app.schemas import (
    CallManagementScores,
    CommunicationSkillsDetails,
    ComplianceSecurityScores,
    DialogueTurnInput,
    ExternalQCReport,
    ProblemResolutionScores,
    ProcessAdherenceScores,
    QADetailedScores,
    QAScorecard,
    TranscriptSegment,
)


def make_report() -> ExternalQCReport:
    return ExternalQCReport(
        sentiment="Neutral",
        summary="Exact external summary",
        ai_feedback={
            "overall_feedback": "The call was handled professionally and resulted in a clear follow-up despite the customer's time constraints.",
            "bot_feedback": "The agent maintained a professional tone, respected the customer's availability, and secured a specific next step.",
            "customer_experience_feedback": "The customer experience remained respectful and low-pressure, though the customer showed limited availability and engagement.",
        },
        qualityAssuranceRecommendations={
            "training_recommendations": {
                "training_plan_name": "Training Plan",
                "personalize_coaching": "Continue acknowledging the customer's availability early and keep the transition to the next step concise.",
                "training_plan": "Practice objection-handling drills that confirm the next step quickly without extending the call.",
                "actionable_improvements": "Confirm the callback time once, close promptly, and avoid reopening discovery after the customer has asked to end the call.",
            }
        },
        scorecard=QAScorecard(
            detailed_scores=QADetailedScores(
                call_management=CallManagementScores(
                    call_opening_and_greeting=1,
                    call_closing_and_wrap_up=4,
                    call_handling_time=3,
                    time_to_answer=5,
                    total_call_duration="2m 18s",
                ),
                communication_skills=CommunicationSkillsDetails(
                    tone_professionalism=4,
                    active_listening_and_empathy=2,
                    communication_skills=3,
                ),
                compliance_security=ComplianceSecurityScores(
                    customer_identification_and_verification=-1,
                    adherence_to_compliance_and_security=4,
                    data_privacy_and_confidentiality=2,
                ),
                problem_resolution=ProblemResolutionScores(
                    first_call_resolution=2,
                    information_accuracy=-1,
                    product_knowledge=-1,
                    escalation_handling=-1,
                ),
                process_adherence=ProcessAdherenceScores(
                    call_script_adherence=-1,
                ),
            ),
            missing_parameters=[
                {"customer_identification_and_verification": "Insufficient data to evaluate the parameter."},
                {"information_accuracy": "Missing Standard Operating Procedure (SOP) file."},
            ],
            total_qa_score=1.55,
            scoring_scale="1-5, 5 being highest",
        ),
        qcHitlCheckQcReview=True,
        trainingRecommendations=1,
    )


class RulesTests(unittest.TestCase):
    def test_compute_conversation_metrics(self) -> None:
        metrics = compute_conversation_metrics(
            [
                TranscriptSegment(startSec=0, endSec=4, speaker="agent", language="en-IN", text="Hello there", englishText="Hello there", confidence=0.9),
                TranscriptSegment(startSec=5, endSec=8, speaker="user", language="hi-IN", text="namaste mujhe details chahiye", englishText="hello I need details", confidence=0.9),
            ],
            duration_seconds=12,
        )
        self.assertEqual(metrics.total_turns, 2)
        self.assertEqual(metrics.duration_seconds, 12)
        self.assertEqual(metrics.languages_detected, ["en-IN", "hi-IN"])

    def test_resolve_classification_prefers_prd_agent_profiles(self) -> None:
        analysis_root = Path(__file__).resolve().parents[1]
        repo_root = analysis_root.parent
        profiles = load_analysis_profiles(
            str(repo_root / "backend" / "data" / "analysis_types.json"),
            str(repo_root / "prd-pipecat" / "data" / "agents_prd.json"),
        )
        transcript = (
            "agent: Hello Umesh, I am Rahul from Salesforce. "
            "I wanted to tell you about our enterprise CRM for your company. "
            "user: I do not have time right now, call me tomorrow at 4:00 PM."
        )
        classification, profile = resolve_classification(None, transcript, profiles)
        self.assertEqual(classification.id, "b2b-sdr-cold-call")
        self.assertEqual(classification.source, "prd_agent")
        self.assertEqual(profile["id"], "b2b-sdr-cold-call")

    def test_resolve_classification_detects_candor_ivf_agent(self) -> None:
        analysis_root = Path(__file__).resolve().parents[1]
        repo_root = analysis_root.parent
        profiles = load_analysis_profiles(
            str(repo_root / "backend" / "data" / "analysis_types.json"),
            str(repo_root / "prd-pipecat" / "data" / "agents_prd.json"),
        )
        transcript = (
            "agent: Hello, this is Kavya from Candor IVF Center. "
            "I am calling regarding your IVF consultation query. "
            "We can connect you to Dr. Jaydev Dhameliya at our Kapodra branch, "
            "and EMI options are available if treatment cost is a concern. "
            "user: Please share the Vesu branch details and call me tomorrow."
        )
        classification, profile = resolve_classification(None, transcript, profiles)
        self.assertEqual(classification.id, "candor-ivf-patient-coordination")
        self.assertEqual(classification.source, "prd_agent")
        self.assertEqual(profile["id"], "candor-ivf-patient-coordination")

    def test_infer_call_entities_from_audio_only_transcript(self) -> None:
        segments = [
            TranscriptSegment(
                startSec=0,
                endSec=4,
                speaker="agent",
                language="hi-IN",
                text="namaste umesh",
                englishText="Hello Umesh, I am Rahul from Salesforce. How are you?",
                confidence=0.9,
            ),
            TranscriptSegment(
                startSec=5,
                endSec=7,
                speaker="user",
                language="hi-IN",
                text="mai theek hu",
                englishText="I am fine.",
                confidence=0.9,
            ),
        ]
        inferred = infer_call_entities(segments)
        self.assertEqual(inferred["agentName"], "Rahul")
        self.assertEqual(inferred["userName"], "Umesh")
        self.assertEqual(inferred["companyName"], "Salesforce")

    def test_normalize_report_keeps_current_contract(self) -> None:
        segments = [
            TranscriptSegment(startSec=0, endSec=2, speaker="agent", language="hi-IN", text="namaste", englishText="Hello", confidence=0.9),
        ]
        report = ExternalQCReport(sentiment="", summary="", scorecard={"total_qa_score": 2.5})
        normalized = normalize_report(report, segments=segments, total_call_duration=65)
        self.assertEqual(normalized.sentiment, "Neutral")
        self.assertEqual(normalized.summary, "Hello")
        self.assertEqual(normalized.ai_feedback.overall_feedback, "Hello")
        self.assertEqual(normalized.ai_feedback.bot_feedback, "Hello")
        self.assertEqual(normalized.ai_feedback.customer_experience_feedback, "Hello")
        self.assertEqual(normalized.quality_assurance_recommendations.training_recommendations.training_plan_name, "Training Plan")
        self.assertEqual(
            normalized.quality_assurance_recommendations.training_recommendations.personalize_coaching,
            "",
        )
        self.assertEqual(
            normalized.quality_assurance_recommendations.training_recommendations.training_plan,
            "No formal training plan is required at this time.",
        )
        self.assertEqual(
            normalized.quality_assurance_recommendations.training_recommendations.actionable_improvements,
            "",
        )
        self.assertEqual(normalized.scorecard.scoring_scale, "1-5, 5 being highest")
        self.assertEqual(normalized.scorecard.detailed_scores.call_management.total_call_duration, "1m 05s")

    def test_build_external_response_matches_sample_shape(self) -> None:
        segments = [
            TranscriptSegment(
                startSec=0.4,
                endSec=2.4,
                speaker="agent",
                language="hi-IN",
                text="namaste",
                englishText="Hello, I am calling from support.",
                confidence=0.9,
            ),
            TranscriptSegment(
                startSec=9.0,
                endSec=11.0,
                speaker="user",
                language="hi-IN",
                text="haan bataye",
                englishText="Yes, please go ahead.",
                confidence=0.9,
            ),
        ]
        payload = build_external_response(
            call_id="call_shape",
            audio_file_name="call_shape.wav",
            recording_path=None,
            language_hint="hi-IN",
            transcript_result_primary_language="hi-IN",
            segments=segments,
            report=make_report(),
        )
        payload_dict = payload.model_dump()

        self.assertEqual(payload.audio_file[0].name, "call_shape.wav")
        self.assertEqual(payload.detectedlanguage, "hi")
        self.assertEqual(payload.audio_sentiment, "Neutral")
        self.assertEqual(payload.summary, "Exact external summary")
        self.assertEqual(payload.ai_feedback.overall_feedback, make_report().ai_feedback.overall_feedback)
        self.assertEqual(payload.ai_feedback.bot_feedback, make_report().ai_feedback.bot_feedback)
        self.assertEqual(payload.ai_feedback.customer_experience_feedback, make_report().ai_feedback.customer_experience_feedback)
        self.assertEqual(payload.quality_assurance_recommendations.training_recommendations.training_plan_name, "Training Plan")
        self.assertEqual(payload.quality_assurance_recommendations.training_recommendations.personalize_coaching, "")
        self.assertIn("Practice objection-handling drills", payload.quality_assurance_recommendations.training_recommendations.training_plan)
        self.assertEqual(payload.quality_assurance_recommendations.training_recommendations.actionable_improvements, "")
        self.assertEqual(payload.transciptions, payload.api_response.transcription)
        self.assertEqual(payload.transcript, "namaste haan bataye")
        self.assertEqual(payload.translation, "Hello, I am calling from support. Yes, please go ahead.")
        self.assertEqual(payload.api_response.transcription[0].transcription, "namaste")
        self.assertEqual(payload.api_response.transcription[1].transcription, "haan bataye")
        self.assertEqual(payload.call_management, payload.api_response.scorecard.detailed_scores.call_management)
        self.assertEqual(payload.communication_skills_details, payload.api_response.scorecard.detailed_scores.communication_skills)
        self.assertEqual(payload.compliance_security, payload.api_response.scorecard.detailed_scores.compliance_security)
        self.assertEqual(payload.problem_resolution, payload.api_response.scorecard.detailed_scores.problem_resolution)
        self.assertEqual(payload.process_adherence, payload.api_response.scorecard.detailed_scores.process_adherence)
        self.assertEqual(payload.api_response.pauses.segments[0].duration, 6.6)
        self.assertTrue(payload.qc_hitl_check_qc_review)
        self.assertEqual(payload.training_recommendations, 1)
        self.assertEqual(payload.scoring_scale, "1-5, 5 being highest")
        self.assertEqual(payload.total_qa_score, 1.55)
        self.assertFalse(payload.transcript_input_review.provided)
        self.assertEqual(payload.transcript_input_review.accuracy, "not_provided")
        self.assertEqual(payload_dict["api_response"]["scorecard"]["detailed_scores"]["call_management"]["call_opening_and_greeting"], 1)
        self.assertEqual(payload_dict["api_response"]["scorecard"]["detailed_scores"]["call_management"]["total_call_duration"], "2m 18s")

    def test_build_external_response_includes_transcript_accuracy_review(self) -> None:
        segments = [
            TranscriptSegment(
                startSec=0.0,
                endSec=2.0,
                speaker="agent",
                language="en-IN",
                text="hello there",
                englishText="hello there",
                confidence=0.9,
            ),
            TranscriptSegment(
                startSec=2.5,
                endSec=4.0,
                speaker="user",
                language="en-IN",
                text="yes please continue",
                englishText="yes please continue",
                confidence=0.9,
            ),
        ]
        payload = build_external_response(
            call_id="call_shape",
            audio_file_name="call_shape.wav",
            recording_path=None,
            language_hint="en-IN",
            transcript_result_primary_language="en-IN",
            segments=segments,
            report=make_report(),
            provided_dialogue=[
                DialogueTurnInput(speaker="agent", text="hello there", language="en-IN", source="realtime_stt", atMs=0),
                DialogueTurnInput(speaker="user", text="yes please continue", language="en-IN", source="realtime_stt", atMs=2500),
            ],
            audio_used=True,
        )

        self.assertTrue(payload.transcript_input_review.provided)
        self.assertTrue(payload.transcript_input_review.used_as_hint)
        self.assertEqual(payload.transcript_input_review.source_of_truth, "audio")
        self.assertEqual(payload.transcript_input_review.accuracy, "accurate")
        self.assertEqual(payload.transcript_input_review.accepted_turns, 2)
        self.assertEqual(payload.transcript_input_review.modified_turns, 0)


if __name__ == "__main__":
    unittest.main()
