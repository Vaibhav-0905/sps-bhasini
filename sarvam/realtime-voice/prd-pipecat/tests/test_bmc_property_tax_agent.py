import re
import unittest

import main
from agent_catalog import build_agent_system_prompt, build_customer_context, get_agent, render_opening_line, resolve_speaker
from compat_store import build_call_customer_context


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


class BmcPropertyTaxAgentTests(unittest.TestCase):
    def test_runtime_agents_include_bmc_property_tax_reminder(self):
        agent_ids = {agent.get("id") for agent in main.runtime_agents()}

        self.assertIn("bmc-property-tax-reminder", agent_ids)

    def test_agent_resolves_by_exact_id_only(self):
        agent = main.resolve_runtime_agent("bmc-property-tax-reminder")

        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "bmc-property-tax-reminder")
        self.assertIsNone(main.resolve_runtime_agent("bmc_property_tax_reminder"))

    def test_agent_uses_shubh_voice_pack(self):
        agent = get_agent("bmc-property-tax-reminder")

        self.assertIsNotNone(agent)
        self.assertEqual(agent["voiceId"], "shubh")
        self.assertEqual(resolve_speaker(agent, "simran"), "shubh")

    def test_new_public_call_agents_use_phone_schema_key(self):
        for agent_id in (
            "bmc-property-tax-reminder",
            "bmc-disaster-helpline",
            "smc-ward4-election-helpdesk",
        ):
            with self.subTest(agent_id=agent_id):
                agent = get_agent(agent_id)
                field_keys = {
                    field.get("key")
                    for field in ((agent or {}).get("userSchema") or {}).get("fields") or []
                }

                self.assertIn("phone", field_keys)
                self.assertNotIn("phone_number", field_keys)
                self.assertNotIn("phoneNumber", field_keys)

    def test_opening_is_hindi_first_and_speech_safe(self):
        agent = get_agent("bmc-property-tax-reminder")

        opening = render_opening_line(
            agent,
            language_code="hi-IN",
            customer_context={"name": "Avnish"},
        )

        self.assertIn("\u0928\u092e\u0938\u094d\u0924\u0947", opening)
        self.assertIn("\u092e\u0941\u0902\u092c\u0908 \u092e\u0939\u093e\u0928\u0917\u0930\u092a\u093e\u0932\u093f\u0915\u093e", opening)
        self.assertNotIn("\u092a\u094d\u0930\u0949\u092a\u0930\u094d\u091f\u0940 \u091f\u0948\u0915\u094d\u0938", opening)
        self.assertNotIn("\u0930\u093f\u092e\u093e\u0907\u0902\u0921\u0930", opening)
        self.assertNotRegex(opening, r"[A-Za-z]")
        self.assertNotIn("Brihanmumbai Municipal Corporation", opening)
        self.assertNotIn("Municipal Corporation of Greater Mumbai", opening)
        for unsafe_token in ("BMC", "MCGM", "OTP", "UPI", "CVV", "SAC", "/", "[", "]"):
            self.assertNotIn(unsafe_token, opening)

    def test_gujarati_and_marathi_openings_are_speech_safe(self):
        agent = get_agent("bmc-property-tax-reminder")

        for language_code in ("gu-IN", "mr-IN"):
            with self.subTest(language_code=language_code):
                opening = render_opening_line(
                    agent,
                    language_code=language_code,
                    customer_context={"name": "Avnish"},
                )

                self.assertNotRegex(opening, r"[A-Za-z]")
                self.assertNotIn("Brihanmumbai Municipal Corporation", opening)
                self.assertNotIn("Municipal Corporation of Greater Mumbai", opening)
                for unsafe_token in ("BMC", "MCGM", "OTP", "UPI", "CVV", "SAC", "/", "[", "]"):
                    self.assertNotIn(unsafe_token, opening)

        gujarati_opening = render_opening_line(
            agent,
            language_code="gu-IN",
            customer_context={"name": "Avnish"},
        )
        marathi_opening = render_opening_line(
            agent,
            language_code="mr-IN",
            customer_context={"name": "Avnish"},
        )

        self.assertIn("\u0aae\u0ac1\u0a82\u0aac\u0a88 \u0aae\u0ab9\u0abe\u0aa8\u0a97\u0ab0\u0aaa\u0abe\u0ab2\u0abf\u0a95\u0abe", gujarati_opening)
        self.assertNotIn("\u0aaa\u0acd\u0ab0\u0acb\u0aaa\u0ab0\u0acd\u0a9f\u0ac0 \u0a9f\u0ac7\u0a95\u0acd\u0ab8", gujarati_opening)
        self.assertNotIn("\u0ab0\u0abf\u0aae\u0abe\u0a87\u0aa8\u0acd\u0aa1\u0ab0", gujarati_opening)
        self.assertIn("\u092e\u0941\u0902\u092c\u0908 \u092e\u0939\u093e\u0928\u0917\u0930\u092a\u093e\u0932\u093f\u0915\u0947\u0915\u0921\u0942\u0928", marathi_opening)
        self.assertNotIn("\u092a\u094d\u0930\u0949\u092a\u0930\u094d\u091f\u0940 \u091f\u0945\u0915\u094d\u0938", marathi_opening)
        self.assertNotIn("\u0930\u093f\u092e\u093e\u0907\u0902\u0921\u0930", marathi_opening)

    def test_tts_language_matches_requested_local_language(self):
        settings = _build_settings()

        for language_code in ("hi-IN", "gu-IN", "mr-IN"):
            with self.subTest(language_code=language_code):
                call_options = main.resolve_call_options(
                    settings=settings,
                    agent_id="bmc-property-tax-reminder",
                    target_language_code=language_code,
                    opening_line=None,
                    customer_context={"name": "Avnish"},
                )
                tts_settings = main.build_sarvam_tts_settings(call_options, settings)

                self.assertEqual(call_options.target_language_code, language_code)
                self.assertEqual(tts_settings.language, language_code)
                if language_code != "en-IN":
                    self.assertIsNone(re.search(r"[A-Za-z]", call_options.opening_line or ""))

    def test_default_context_generates_demo_property_tax_case(self):
        agent = get_agent("bmc-property-tax-reminder")

        context = build_customer_context(
            agent=agent,
            name="Demo Owner",
            phone_number="+919999999999",
            company=None,
        )
        joined_values = " ".join(str(value) for value in context.values())

        self.assertIn("Mumbai", context["property_address"])
        self.assertIn("ward", context["ward"].lower())
        self.assertIn("property account ending with", context["property_account_number"])
        self.assertIn("Rs", context["due_amount"])
        self.assertIn("official payment link can be sent by message", context["payment_link"])
        self.assertNotIn("available in the case record", joined_values)

    def test_call_context_keeps_demo_case_when_stored_fields_are_blank(self):
        agent = get_agent("bmc-property-tax-reminder")

        context = build_call_customer_context(
            agent=agent,
            user={
                "id": "user-1",
                "name": "Demo Owner",
                "phone": "+919999999999",
                "propertyAddress": "",
                "ward": "",
                "propertyAccountNumber": "",
                "dueAmount": "",
                "paymentLink": "",
            },
            name=None,
            phone_number=None,
            company=None,
        )

        self.assertIn("Mumbai", context["property_address"])
        self.assertIn("ward", context["ward"].lower())
        self.assertIn("property account ending with", context["property_account_number"])
        self.assertIn("Rs", context["due_amount"])

    def test_prompt_contains_property_tax_payment_rules(self):
        agent = get_agent("bmc-property-tax-reminder")

        prompt = build_agent_system_prompt(
            agent=agent,
            customer_context={
                "name": "Avnish",
                "propertyAddress": "Dadar West",
                "ward": "G North",
                "propertyAccountNumber": "1234567890",
                "dueAmount": "Rs 12,500",
                "dueDate": "30 April 2026",
                "paymentLink": "https://example.com/pay",
            },
            language_code="hi-IN",
            fallback_system_prompt="fallback prompt",
        )

        self.assertIn("property tax", prompt)
        self.assertIn("official payment link", prompt)
        self.assertIn("commitment date", prompt)
        self.assertIn("attachment notice", prompt)
        self.assertIn("After the caller acknowledges the opening", prompt)
        self.assertIn("Only after they confirm", prompt)
        self.assertIn("Do not mention property tax, due amount, arrears, penalty, or attachment notice in the first spoken line", prompt)
        self.assertIn("If the caller refuses to pay", prompt)
        self.assertIn("further municipal recovery process", prompt)
        self.assertIn("oh tee pee", prompt)
        self.assertIn("you pee eye", prompt)
        self.assertIn("Do not read long payment links aloud", prompt)
        self.assertIn("Speech safety is language-wide", prompt)
        self.assertIn("For Hindi, write all caller-facing text in Devanagari", prompt)
        self.assertIn("For Gujarati, write all caller-facing text in Gujarati script", prompt)
        self.assertIn("Gujarati", prompt)
        self.assertIn("Marathi", prompt)
        self.assertIn("\u0aac\u0ac0 \u0a8f\u0aae \u0ab8\u0ac0", prompt)
        self.assertIn("\u092c\u0940 \u090f\u092e \u0938\u0940", prompt)
        self.assertNotIn("fallback prompt", prompt)
