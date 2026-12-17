import asyncio
from dataclasses import replace
import json
import unittest
from unittest.mock import patch

import main
from agent_catalog import build_agent_system_prompt, get_agent, render_opening_line, resolve_speaker
from disaster_dispatch import build_disaster_dispatch_payload, build_disaster_sms_body
from disaster_schema import (
    DISASTER_CALLBACK_SCHEMA_VERSION,
    DisasterTerminalCallbackPayload,
)


def _build_settings() -> main.AppSettings:
    return main.AppSettings(
        sarvam_api_key="test-sarvam",
        google_api_key="test-google",
        twilio_account_sid="AC_test",
        twilio_auth_token="auth_test",
        public_base_url=None,
        twilio_from_number=None,
        disaster_dispatch_callback_url=None,
        actionabl_callback_url=None,
        actionabl_auth_id=None,
        actionabl_auth_token=None,
        system_prompt="fallback prompt",
        llm_model="gemini-test",
        llm_temperature=0.3,
        llm_max_output_tokens=256,
        stt_model="saaras:v3",
        stt_mode="codemix",
        tts_model="bulbul:v3",
        tts_speaker="priya",
        tts_pace=1.0,
        target_language_code="hi-IN",
        stt_vad_signals=False,
        stt_high_vad_sensitivity=False,
        vad_start_secs=0.35,
        vad_stop_secs=0.8,
        interruption_min_words=4,
        user_speech_timeout=0.3,
        user_turn_stop_timeout=1.5,
        ignore_backchannels=True,
        mute_until_first_bot_complete=True,
        audio_in_filter=None,
        enable_live_summarization=False,
        summary_llm_model=None,
        summary_max_context_tokens=1200,
        summary_max_unsummarized_messages=6,
        summary_target_context_tokens=260,
        summary_min_messages_after=2,
        summary_timeout=10.0,
    )


class BmcDisasterHelplineTests(unittest.TestCase):
    def test_runtime_agents_include_bmc_disaster_helpline(self):
        agent_ids = {agent.get("id") for agent in main.runtime_agents()}
        self.assertIn("bmc-disaster-helpline", agent_ids)

    def test_agent_resolves_by_exact_id_only(self):
        agent = main.resolve_runtime_agent("bmc-disaster-helpline")

        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "bmc-disaster-helpline")
        self.assertIsNone(main.resolve_runtime_agent("bmc_disaster_helpline"))

    def test_agent_uses_shubh_and_speaks_first(self):
        settings = _build_settings()
        agent = get_agent("bmc-disaster-helpline")

        self.assertIsNotNone(agent)
        self.assertEqual(resolve_speaker(agent, "simran"), "shubh")

        call_options = main.resolve_call_options(
            settings=settings,
            agent_id="bmc-disaster-helpline",
            target_language_code="hi-IN",
            opening_line=None,
            customer_context={},
        )

        self.assertFalse(call_options.wait_for_user_first_turn)
        self.assertEqual(call_options.target_language_code, "hi-IN")
        self.assertIsNotNone(call_options.opening_line)

    def test_opening_is_hindi_first_and_speech_safe(self):
        agent = get_agent("bmc-disaster-helpline")

        opening = render_opening_line(
            agent,
            language_code="hi-IN",
            customer_context={},
        )

        self.assertIn("\u092e\u0941\u0902\u092c\u0908 \u092e\u0939\u093e\u0928\u0917\u0930\u092a\u093e\u0932\u093f\u0915\u093e", opening)
        self.assertIn("\u0921\u093f\u091c\u093e\u0938\u094d\u091f\u0930 \u0939\u0947\u0932\u094d\u092a\u0932\u093e\u0907\u0928", opening)
        self.assertNotRegex(opening, r"[A-Za-z]")
        for unsafe_token in ("BMC", "MCGM", "OTP", "UPI", "CVV", "/", "[", "]"):
            self.assertNotIn(unsafe_token, opening)

    def test_prompt_contains_emergency_dispatch_rules(self):
        agent = get_agent("bmc-disaster-helpline")

        prompt = build_agent_system_prompt(
            agent=agent,
            customer_context={},
            language_code="hi-IN",
            fallback_system_prompt="fallback prompt",
        )

        self.assertIn("what happened", prompt)
        self.assertIn("For disasters, you MUST NOT explain which service is alerted", prompt)
        self.assertIn("Disaster Handoff Protocol", prompt)
        self.assertIn("Civic Complaint Registration Guidance", prompt)
        self.assertIn("portal.mcgm.gov.in", prompt)
        self.assertIn("do not delay urgent routing", prompt.lower())
        self.assertIn("stay anonymous", prompt)
        self.assertIn("[[END_CALL:issue_resolved]]", prompt)
        self.assertNotIn("fallback prompt", prompt)

    def test_default_inbound_call_config_routes_to_disaster_agent(self):
        settings = _build_settings()

        call_config = main.build_inbound_call_config(
            settings=settings,
            agent_id=None,
            name=None,
            company=None,
            target_language_code=None,
            opening_line=None,
            twilio_params={
                "From": "+919999999999",
                "CallerName": "Unknown",
                "To": "+17178959611",
                "CallSid": "CA1234567890",
            },
        )

        self.assertEqual(call_config["agent_id"], "bmc-disaster-helpline")
        self.assertEqual(call_config["phone_number"], "+919999999999")
        self.assertEqual(call_config["inbound_number"], "+17178959611")
        self.assertEqual(call_config["customer_context"]["call_direction"], "inbound")
        self.assertEqual(call_config["customer_context"]["helpline_number"], "+17178959611")

    def test_disaster_callback_url_defaults_to_local_debug_endpoint(self):
        settings = main.AppSettings(
            sarvam_api_key="test-sarvam",
            google_api_key="test-google",
            twilio_account_sid="AC_test",
            twilio_auth_token="auth_test",
            public_base_url="https://demo.example.com",
            twilio_from_number="+17178959611",
            disaster_dispatch_callback_url=None,
            actionabl_callback_url=None,
            actionabl_auth_id=None,
            actionabl_auth_token=None,
            system_prompt="fallback prompt",
            llm_model="gemini-test",
            llm_temperature=0.3,
            llm_max_output_tokens=256,
            stt_model="saaras:v3",
            stt_mode="codemix",
            tts_model="bulbul:v3",
            tts_speaker="priya",
            tts_pace=1.0,
            target_language_code="hi-IN",
            stt_vad_signals=False,
            stt_high_vad_sensitivity=False,
            vad_start_secs=0.35,
            vad_stop_secs=0.8,
            interruption_min_words=4,
            user_speech_timeout=0.3,
            user_turn_stop_timeout=1.5,
            ignore_backchannels=True,
            mute_until_first_bot_complete=True,
            audio_in_filter=None,
            enable_live_summarization=False,
            summary_llm_model=None,
            summary_max_context_tokens=1200,
            summary_max_unsummarized_messages=6,
            summary_target_context_tokens=260,
            summary_min_messages_after=2,
            summary_timeout=10.0,
        )

        self.assertEqual(
            main.resolve_disaster_dispatch_callback_url(settings),
            "https://demo.example.com/prd/debug/disaster-dispatch",
        )

    def test_debug_store_view_hides_recording_blob_by_default(self):
        settings = replace(_build_settings(), public_base_url="https://demo.example.com")
        store = {
            "updatedAt": "2026-04-23T05:13:28.615727+00:00",
            "totalReceived": 1,
            "lastPayload": {
                "callSid": "CA1234567890",
                "recording": "QUJDRA==",
                "dispatchPayload": {
                    "reference_id": "BMC-DM-20260423-567890",
                    "incident_type": "fire",
                    "severity": "critical",
                    "service_labels": ["Fire Brigade"],
                },
                "transcriptFull": [{"speaker": "user", "text": "fire"}],
            },
            "history": [
                {
                    "receivedAt": "2026-04-23T05:13:28.615727+00:00",
                    "referenceId": "BMC-DM-20260423-567890",
                    "callSid": "CA1234567890",
                    "payload": {
                        "callSid": "CA1234567890",
                        "callStatus": "completed",
                        "recording": "QUJDRA==",
                        "dispatchPayload": {
                            "reference_id": "BMC-DM-20260423-567890",
                            "incident_type": "fire",
                            "severity": "critical",
                            "service_labels": ["Fire Brigade"],
                        },
                        "transcriptFull": [{"speaker": "user", "text": "fire"}],
                    },
                }
            ],
        }

        view = main._build_disaster_debug_store_view(store, settings=settings)

        self.assertEqual(view["totalReceived"], 1)
        self.assertEqual(view["history"][0]["payload"]["recording"], None)
        self.assertTrue(view["history"][0]["payload"]["recordingInfo"]["available"])
        self.assertEqual(view["history"][0]["summary"]["incidentType"], "fire")
        self.assertEqual(
            view["history"][0]["links"]["analysis"],
            "https://demo.example.com/api/analysis/calls/CA1234567890",
        )
        self.assertEqual(
            view["history"][0]["links"]["debugCall"],
            "https://demo.example.com/prd/debug/disaster-dispatch/calls/CA1234567890",
        )

        entry = main._find_disaster_debug_entry(store, "CA1234567890")
        call_view = main._build_disaster_debug_call_view(entry, settings=settings)

        self.assertEqual(call_view["callSid"], "CA1234567890")
        self.assertEqual(call_view["dispatchPayload"]["incident_type"], "fire")
        self.assertEqual(call_view["transcriptFull"][0]["text"], "fire")
        self.assertIsNone(call_view["rawPayload"]["recording"])

    def test_debug_page_contains_tabbed_sections(self):
        page = main._render_disaster_debug_page()

        self.assertIn("Disaster Debug", page)
        self.assertIn("Overview", page)
        self.assertIn("Dispatch", page)
        self.assertIn("Transcript", page)
        self.assertIn("Raw JSON", page)
        self.assertIn("./disaster-dispatch/data", page)
        self.assertIn("This Call JSON", page)

    def test_disaster_dispatch_payload_handles_partial_emergency_details(self):
        record = {
            "callSid": "CA1234567890",
            "agentId": "bmc-disaster-helpline",
            "userName": "Customer",
            "language": "hi-IN",
            "startedAt": "2026-04-22T10:15:00+00:00",
            "endReason": "completed",
            "referenceId": "BMC-DM-20260422-567890",
            "customerContext": {
                "phone_number": "+919999999999",
                "locality": "Kurla East",
                "landmark": "Hanuman Mandir",
                "ward": "L ward",
                "helpline_number": "+17178959611",
            },
            "dialogue": [
                {
                    "speaker": "agent",
                    "text": "\u0928\u092e\u0938\u094d\u0924\u0947, \u092e\u0941\u0902\u092c\u0908 \u092e\u0939\u093e\u0928\u0917\u0930\u092a\u093e\u0932\u093f\u0915\u093e \u0921\u093f\u091c\u093e\u0938\u094d\u091f\u0930 \u0939\u0947\u0932\u094d\u092a\u0932\u093e\u0907\u0928 \u0938\u0947 \u092c\u094b\u0932 \u0930\u0939\u093e \u0939\u0942\u0901\u0964 \u092c\u0924\u093e\u0907\u090f \u0915\u094d\u092f\u093e \u0939\u0941\u0906 \u0939\u0948\u0964",
                },
                {
                    "speaker": "user",
                    "text": "\u0915\u0941\u0930\u094d\u0932\u093e \u0908\u0938\u094d\u091f \u092e\u0947\u0902 \u0939\u0928\u0941\u092e\u093e\u0928 \u092e\u0902\u0926\u093f\u0930 \u0915\u0947 \u092a\u093e\u0938 \u092c\u093f\u0932\u094d\u0921\u093f\u0902\u0917 \u0915\u093e \u0939\u093f\u0938\u094d\u0938\u093e \u0917\u093f\u0930 \u0917\u092f\u093e \u0939\u0948\u0964",
                },
                {
                    "speaker": "user",
                    "text": "\u0926\u094b \u0932\u094b\u0917 \u0905\u0902\u0926\u0930 \u092b\u0902\u0938\u0947 \u0939\u0948\u0902 \u0914\u0930 \u090f\u0915 \u0906\u0926\u092e\u0940 \u0918\u093e\u092f\u0932 \u0939\u0948\u0964",
                },
            ],
        }
        tracked = {
            "agentId": "bmc-disaster-helpline",
            "status": "completed",
            "phoneNumber": "+919999999999",
            "language": "hi-IN",
            "referenceId": "BMC-DM-20260422-567890",
        }

        payload = build_disaster_dispatch_payload(
            record,
            tracked=tracked,
            analysis={"summary": "Possible collapse call"},
            classification_id="general",
            call_status="completed",
        )

        self.assertEqual(payload["reference_id"], "BMC-DM-20260422-567890")
        self.assertEqual(payload["incident_type"], "building_collapse")
        self.assertEqual(payload["severity"], "critical")
        self.assertTrue(payload["injuries_reported"])
        self.assertTrue(payload["trapped_people_reported"])
        self.assertIn("fire_101", payload["services_alerted"])
        self.assertIn("ambulance_108", payload["services_alerted"])
        self.assertIn("ward_control_room", payload["services_alerted"])
        self.assertEqual(payload["caller_phone"], "+919999999999")
        self.assertEqual(len(payload["transcript_full"]), 3)
        self.assertFalse(payload["call_incomplete"])
        self.assertFalse(payload["callback_recommended"])
        self.assertIsNone(payload["callback_reason"])
        self.assertEqual(payload["callback_target"], "+919999999999")

        sms_body = build_disaster_sms_body(payload)
        self.assertIn("Reference ID: BMC-DM-20260422-567890", sms_body)
        self.assertIn("Fire Brigade", sms_body)
        self.assertIn("Ambulance", sms_body)

    def test_disaster_dispatch_payload_marks_incomplete_calls_for_callback(self):
        record = {
            "callSid": "CA9999999999",
            "agentId": "bmc-disaster-helpline",
            "language": "hi-IN",
            "startedAt": "2026-04-22T10:15:00+00:00",
            "endReason": "failed",
            "customerContext": {
                "phone_number": "+919888888888",
                "landmark": "Andheri Station",
            },
            "dialogue": [
                {
                    "speaker": "agent",
                    "text": "\u0928\u092e\u0938\u094d\u0924\u0947, \u092e\u0941\u0902\u092c\u0908 \u092e\u0939\u093e\u0928\u0917\u0930\u092a\u093e\u0932\u093f\u0915\u093e \u0921\u093f\u091c\u093e\u0938\u094d\u091f\u0930 \u0939\u0947\u0932\u094d\u092a\u0932\u093e\u0907\u0928 \u0938\u0947 \u092c\u094b\u0932 \u0930\u0939\u093e \u0939\u0942\u0901\u0964",
                },
                {
                    "speaker": "user",
                    "text": "\u0905\u0902\u0927\u0947\u0930\u0940 \u0938\u094d\u091f\u0947\u0936\u0928 \u0915\u0947 \u092a\u093e\u0938 \u0906\u0917 \u0932\u0917\u0940 \u0939\u0948\u0964",
                },
            ],
        }
        tracked = {
            "agentId": "bmc-disaster-helpline",
            "status": "failed",
            "phoneNumber": "+919888888888",
        }

        payload = build_disaster_dispatch_payload(
            record,
            tracked=tracked,
            analysis={"summary": "Caller disconnected during fire report"},
            classification_id="general",
            call_status="failed",
        )

        self.assertTrue(payload["call_incomplete"])
        self.assertTrue(payload["callback_recommended"])
        self.assertEqual(payload["callback_reason"], "call_not_completed_cleanly")
        self.assertEqual(payload["callback_priority"], "high")
        self.assertEqual(payload["callback_target"], "+919888888888")
        self.assertTrue(payload["callback_trigger"]["recommended"])
        self.assertEqual(payload["callback_trigger"]["target_phone"], "+919888888888")
        self.assertEqual(payload["callback_trigger"]["reason"], "call_not_completed_cleanly")

    def test_terminal_callback_payload_includes_dispatch_payload_for_disaster_agent(self):
        record = {
            "callSid": "CA1234567890",
            "agentId": "bmc-disaster-helpline",
            "language": "hi-IN",
            "startedAt": "2026-04-22T10:15:00+00:00",
            "endReason": "completed",
            "referenceId": "BMC-DM-20260422-567890",
            "customerContext": {"phone_number": "+919999999999"},
            "dialogue": [
                {"speaker": "user", "text": "आग लगी है और धुआं आ रहा है।"},
            ],
        }
        tracked = {
            "agentId": "bmc-disaster-helpline",
            "status": "completed",
            "phoneNumber": "+919999999999",
            "referenceId": "BMC-DM-20260422-567890",
        }

        payload = main.build_terminal_callback_payload(
            call_sid="CA1234567890",
            tracked=tracked,
            record=record,
            analysis={"summary": "Possible fire emergency"},
            recording_base64=None,
        )

        self.assertEqual(payload["referenceId"], "BMC-DM-20260422-567890")
        self.assertEqual(payload["dispatchPayload"]["incident_type"], "fire")
        self.assertEqual(payload["transcriptFull"][0]["speaker"], "user")
        self.assertIn("fire_101", payload["dispatchPayload"]["services_alerted"])

    def test_terminal_callback_payload_matches_disaster_schema_contract(self):
        record = {
            "callSid": "CA1234567890",
            "agentId": "bmc-disaster-helpline",
            "language": "hi-IN",
            "startedAt": "2026-04-22T10:15:00+00:00",
            "endReason": "completed",
            "referenceId": "BMC-DM-20260422-567890",
            "customerContext": {"phone_number": "+919999999999"},
            "dialogue": [
                {
                    "speaker": "user",
                    "text": "आग लगी है और धुआं आ रहा है।",
                    "language": "hi-IN",
                    "source": "realtime_stt",
                    "atMs": 3200,
                },
            ],
        }
        tracked = {
            "agentId": "bmc-disaster-helpline",
            "status": "completed",
            "phoneNumber": "+919999999999",
            "referenceId": "BMC-DM-20260422-567890",
            "recordingReady": True,
        }

        payload = main.build_terminal_callback_payload(
            call_sid="CA1234567890",
            tracked=tracked,
            record=record,
            analysis={"summary": "Possible fire emergency"},
            recording_base64="QUJDRA==",
        )
        payload["dispatchPayload"] = main._attach_disaster_dispatch_extraction(
            payload["dispatchPayload"],
            method="fallback",
            llm_attempted=False,
            llm_succeeded=False,
            model="gemini-test",
            reason="schema_validation_test",
        )
        payload["sms"] = {
            "attempted": True,
            "sent": True,
            "messageSid": "SM1234567890",
            "to": "+919999999999",
            "from": "+17178959611",
        }

        validated = DisasterTerminalCallbackPayload.model_validate(payload)

        self.assertEqual(validated.referenceId, "BMC-DM-20260422-567890")
        self.assertEqual(validated.dispatchPayload.incident_type, "fire")
        self.assertEqual(validated.dispatchPayload.dispatch_extraction.method, "fallback")
        self.assertEqual(validated.sms.messageSid, "SM1234567890")

    def test_disaster_dispatch_schema_endpoint_returns_final_contract(self):
        response = asyncio.run(main.get_disaster_dispatch_schema())
        body = json.loads(response.body)

        self.assertEqual(body["schemaVersion"], DISASTER_CALLBACK_SCHEMA_VERSION)
        self.assertIn("referenceId", body["finalCallbackPayload"]["required"])
        self.assertIn("dispatchPayload", body["finalCallbackPayload"]["required"])
        self.assertEqual(
            body["dispatchPayload"]["properties"]["incident_type"]["enum"],
            list(main.ALLOWED_DISASTER_INCIDENT_TYPES),
        )
        self.assertEqual(
            body["dispatchPayload"]["properties"]["services_alerted"]["items"]["enum"],
            sorted(main.SERVICE_LABELS.keys()),
        )
        self.assertEqual(
            body["llmExtractionPayload"]["properties"]["services_alerted"]["items"]["enum"],
            sorted(main.SERVICE_LABELS.keys()),
        )

    def test_llm_refinement_can_promote_drain_fall_to_critical_rescue(self):
        base_payload = {
            "reference_id": "BMC-DM-20260423-055011",
            "agent_id": "bmc-disaster-helpline",
            "call_sid": "CA605df9707f77ef6cbec8df50f3055011",
            "call_status": "completed",
            "classification_id": "general",
            "language": "hi-IN",
            "caller_name": None,
            "caller_phone": None,
            "anonymous_allowed": True,
            "incident_type": "general_civic_help",
            "severity": "routine",
            "life_threatening": False,
            "injuries_reported": False,
            "trapped_people_reported": False,
            "people_at_risk_count": None,
            "location": {
                "full_address": "ye metro station ke paas hai",
                "landmark": None,
                "locality": "Anand Nagar",
                "ward": None,
                "ward_confidence": "low",
                "pincode": None,
            },
            "summary_short": "General civic help reported.",
            "services_alerted": ["bmc_1916_control_room", "ward_control_room"],
            "service_labels": ["BMC Control Room", "Ward Control Room"],
            "dispatcher_notes": [],
            "sms_required": False,
            "sms_target": None,
            "call_incomplete": False,
            "callback_recommended": False,
            "callback_reason": None,
            "callback_priority": "normal",
            "callback_target": None,
            "callback_trigger": {
                "recommended": False,
                "reason": None,
                "priority": "normal",
                "target_phone": None,
                "target_available": False,
            },
            "follow_up_required": False,
            "transcript_full": [
                {"speaker": "user", "text": "यह खुला नाला था और एक बंदा उसके अंदर गिर गया।"},
                {"speaker": "user", "text": "अभी भी नाले में है और निकल नहीं पा रहा है।"},
            ],
            "transcript_structured": {},
        }
        llm_result = {
            "incident_type": "stranded_persons",
            "severity": "critical",
            "caller_name": "Avneet Singh",
            "caller_phone": "8851495959",
            "injuries_reported": False,
            "trapped_people_reported": True,
            "people_at_risk_count": 1,
            "location": {
                "full_address": "Anand Nagar, near metro station, Dahisar",
                "landmark": "metro station",
                "locality": "Anand Nagar",
                "ward": None,
                "ward_confidence": "low",
                "pincode": None,
            },
            "services_alerted": [
                "bmc_1916_control_room",
                "ward_control_room",
                "fire_101",
                "ambulance_108",
            ],
            "summary_short": "One person fell into an open drain near Anand Nagar metro station and is still trapped inside.",
            "dispatcher_notes": ["Immediate rescue response needed."],
        }

        merged = main._merge_disaster_dispatch_llm_result(base_payload, llm_result)

        self.assertEqual(merged["incident_type"], "stranded_persons")
        self.assertEqual(merged["severity"], "critical")
        self.assertTrue(merged["life_threatening"])
        self.assertTrue(merged["trapped_people_reported"])
        self.assertEqual(merged["people_at_risk_count"], 1)
        self.assertEqual(merged["caller_name"], "Avneet Singh")
        self.assertEqual(merged["caller_phone"], "+918851495959")
        self.assertEqual(merged["sms_target"], "+918851495959")
        self.assertIn("fire_101", merged["services_alerted"])
        self.assertIn("ambulance_108", merged["services_alerted"])
        self.assertEqual(merged["callback_priority"], "high")
        self.assertTrue(merged["follow_up_required"])

    def test_disaster_dispatch_json_parser_accepts_fenced_response(self):
        raw_response = '```json\n{"incident_type":"stranded_persons","severity":"critical"}\n```'

        parsed_text = main._extract_json_object_text(raw_response)

        self.assertEqual(
            parsed_text,
            '{"incident_type":"stranded_persons","severity":"critical"}',
        )

    def test_disaster_dispatch_json_parser_repairs_bare_keys_and_trailing_commas(self):
        raw_response = """```json
{
  incident_type: "stranded_persons",
  severity: "critical",
  caller_name: "Avneet Singh",
  caller_phone: null,
  injuries_reported: false,
  trapped_people_reported: true,
  people_at_risk_count: 1,
  location: {
    full_address: "Anand Nagar, near metro station, Dahisar",
    landmark: "metro station",
    locality: "Anand Nagar",
    ward: null,
    ward_confidence: "low",
    pincode: null,
  },
  services_alerted: ["bmc_1916_control_room", "fire_101",],
  summary_short: "One person fell into an open drain and is still trapped.",
  dispatcher_notes: ["Immediate rescue response needed.",],
}
```"""

        parsed, parse_mode, repair_applied = main._parse_disaster_dispatch_llm_json(raw_response)

        self.assertEqual(parsed["incident_type"], "stranded_persons")
        self.assertEqual(parsed["severity"], "critical")
        self.assertEqual(parsed["caller_name"], "Avneet Singh")
        self.assertEqual(parsed["location"]["landmark"], "metro station")
        self.assertEqual(parsed["services_alerted"], ["bmc_1916_control_room", "fire_101"])
        self.assertEqual(parse_mode, "json_repair")
        self.assertTrue(repair_applied)

    def test_actionabl_callback_delivery_uses_bearer_auth_headers(self):
        settings = replace(
            _build_settings(),
            actionabl_callback_url="http://localhost:3001/actionabl/api",
            actionabl_auth_id="467f27418f89884142001adf4548e1d4",
            actionabl_auth_token="eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test",
        )

        delivery = main.resolve_actionabl_callback_delivery(settings)

        self.assertIsNotNone(delivery)
        self.assertEqual(delivery["url"], "http://localhost:3001/actionabl/api")
        self.assertEqual(
            delivery["headers"]["Authorization"],
            "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.test",
        )
        self.assertEqual(delivery["headers"]["auth-id"], "467f27418f89884142001adf4548e1d4")

    def test_actionabl_callback_payload_wraps_terminal_payload_for_server_create_instance(self):
        terminal_payload = {
            "callSid": "CA1234567890",
            "agentId": "bmc-disaster-helpline",
            "callStatus": "completed",
            "dispatchPayload": {
                "reference_id": "BMC-DM-20260422-567890",
                "incident_type": "building_collapse",
            },
        }

        payload = main.build_actionabl_callback_payload(terminal_payload)

        self.assertEqual(payload["method"], "server.createInstance")
        self.assertEqual(payload["data"], terminal_payload)

    def test_fire_callback_accepts_additional_auth_headers(self):
        captured: dict[str, Any] = {}

        class _DummyResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

        def _fake_urlopen(request, timeout=0):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            captured["headers"] = {key.lower(): value for key, value in request.header_items()}
            captured["body"] = request.data.decode("utf-8")
            return _DummyResponse()

        with patch("compat_store.urllib.request.urlopen", side_effect=_fake_urlopen):
            asyncio.run(
                main.fire_callback(
                    "http://localhost:3001/actionabl/api",
                    {
                        "method": "server.createInstance",
                        "data": {"callSid": "CA1234567890"},
                    },
                    headers={
                        "Authorization": "Bearer test-token",
                        "auth-id": "test-auth-id",
                    },
                )
            )

        self.assertEqual(captured["url"], "http://localhost:3001/actionabl/api")
        self.assertEqual(captured["timeout"], 15)
        self.assertEqual(captured["headers"]["authorization"], "Bearer test-token")
        self.assertEqual(captured["headers"]["auth-id"], "test-auth-id")
        self.assertEqual(captured["headers"]["content-type"], "application/json")
        self.assertEqual(
            captured["body"],
            '{"method": "server.createInstance", "data": {"callSid": "CA1234567890"}}',
        )


if __name__ == "__main__":
    unittest.main()
