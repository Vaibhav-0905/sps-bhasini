import unittest

from agent_catalog import build_customer_context, build_agent_system_prompt, get_agent, render_opening_line
from agent_profiles import get_agent_profile, normalize_speaker_name, is_supported_telephony_speaker


class AgentProfileBuilderTests(unittest.TestCase):
    def test_profile_case_builders_generate_non_empty_contexts(self):
        agent_ids = [
            "debt-collection",
            "credit-card-selling",
            "ecommerce-support",
            "kisan-agri-help",
            "logistics-resolution",
            "candor-ivf-patient-coordination",
            "b2b-sdr-cold-call",
            "bmc-property-tax-reminder",
            "bmc-water-supply-reminder",
            "bmc-disaster-helpline",
            "bmc-disaster-outbound-followup",
            "interview-screening",
            "smc-ward4-election-helpdesk",
        ]

        base = {
            "name": "Avnish Singh",
            "phone_number": "+911234567890",
            "company": "Feat Systems",
            "resume": "Python developer with five years of FastAPI, Twilio, and cloud deployment experience.",
            "propertyAddress": "Dadar West",
            "ward": "G North",
            "consumerNumber": "123456",
            "complaintType": "low pressure",
            "incidentType": "flooding",
            "location": "Dadar",
        }

        for agent_id in agent_ids:
            with self.subTest(agent_id=agent_id):
                profile = get_agent_profile(agent_id)
                self.assertIsNotNone(profile)
                agent = get_agent(agent_id) or {
                    "id": agent_id,
                    "name": profile.description,
                    "personaName": profile.full_persona_name,
                    "companyName": "Feat Systems",
                    "category": profile.category,
                    "preferredLanguage": "hi-IN",
                    "voiceId": "shubh",
                    "systemPrompt": "",
                }
                context = build_customer_context(
                    agent=agent,
                    name=base["name"],
                    phone_number=base["phone_number"],
                    company=base["company"],
                    extra_context=base,
                )
                self.assertEqual("Avnish Singh", context["name"])
                self.assertGreater(len(context), 3)
                self.assertTrue(any(key not in {"name", "phone_number", "company"} for key in context))

                prompt = build_agent_system_prompt(
                    agent=agent,
                    customer_context=context,
                    language_code=agent.get("preferredLanguage") or "hi-IN",
                    fallback_system_prompt="fallback",
                )
                self.assertIn(profile.full_persona_name, prompt)
                self.assertNotIn("fallback", prompt)

    def test_opening_line_fallbacks_for_unknown_agent_shapes(self):
        self.assertEqual(
            "Hello there, this is Agent.",
            render_opening_line(None, language_code="en-IN", customer_context={}),
        )
        self.assertEqual(
            "Hello Avnish, this is Mira from Feat.",
            render_opening_line(
                {"id": "unknown", "personaName": "Mira", "companyName": "Feat"},
                language_code="en-IN",
                customer_context={"name": "Avnish"},
            ),
        )

    def test_speaker_normalization_and_support(self):
        self.assertEqual("shubh", normalize_speaker_name(" Shubh "))
        self.assertEqual("meera", normalize_speaker_name("meera"))
        self.assertTrue(is_supported_telephony_speaker("shubh"))
        self.assertFalse(is_supported_telephony_speaker("not-a-speaker"))
