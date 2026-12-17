import unittest

import main
from agent_catalog import build_agent_system_prompt, build_customer_context, get_agent, render_opening_line
from disaster_dispatch import is_disaster_helpline_agent


class BmcOutboundAgentTests(unittest.TestCase):
    def test_runtime_agents_include_water_and_disaster_outbound_intake(self):
        agent_ids = {agent.get("id") for agent in main.runtime_agents()}

        self.assertIn("bmc-water-supply-reminder", agent_ids)
        self.assertIn("bmc-disaster-outbound-followup", agent_ids)

    def test_water_supply_agent_schema_and_prompt_guardrails(self):
        agent = get_agent("bmc-water-supply-reminder")

        self.assertIsNotNone(agent)
        field_keys = {
            field.get("key")
            for field in ((agent or {}).get("userSchema") or {}).get("fields") or []
        }

        for expected in (
            "phone",
            "consumerNumber",
            "waterConnectionNumber",
            "meterNumber",
            "propertyAddress",
            "supplyIssue",
            "officialPaymentLink",
        ):
            self.assertIn(expected, field_keys)

        prompt = build_agent_system_prompt(
            agent=agent,
            customer_context={
                "name": "Avnish Singh",
                "consumerNumber": "CCN-AVNISH-0001",
                "waterConnectionNumber": "WCN-AVNISH-0001",
            },
            language_code="mr-IN",
            fallback_system_prompt="fallback prompt",
        )

        self.assertIn("water supply", prompt.lower())
        self.assertIn("Do not read a full alphanumeric Consumer Number", prompt)
        self.assertIn("possible water connection or meter disconnection", prompt)
        self.assertIn("Do not treat vague acknowledgements", prompt)
        self.assertIn("Let the caller finish their full thought", prompt)
        self.assertIn("supply complaint", prompt.lower())
        self.assertNotIn("fallback prompt", prompt)

    def test_disaster_outbound_is_first_contact_intake_not_followup(self):
        agent = get_agent("bmc-disaster-outbound-followup")

        self.assertIsNotNone(agent)
        self.assertFalse(is_disaster_helpline_agent("bmc-disaster-outbound-followup"))

        opening = render_opening_line(
            agent,
            language_code="mr-IN",
            customer_context={},
        )

        self.assertIn("डिजास्टर हेल्पलाइन", opening)
        self.assertIn("सांगा काय झालं", opening)
        self.assertNotIn("फॉलो", opening)
        self.assertNotIn("कॉलसाठी", opening)

        customer_context = build_customer_context(
            agent=agent,
            name=None,
            phone_number=None,
            company=None,
            extra_context={},
        )

        prompt = build_agent_system_prompt(
            agent=agent,
            customer_context=customer_context,
            language_code="mr-IN",
            fallback_system_prompt="fallback prompt",
        )

        self.assertIn("first-contact disaster and urgent hazard intake", prompt)
        self.assertIn("classify the caller's intent by meaning, not by trigger words", prompt)
        self.assertIn("Classify the caller's issue into exactly one top-level path", prompt)
        self.assertIn("active emergency or life risk, unclear, or civic query", prompt)
        self.assertIn("INTENT CLASSIFICATION CONTRACT", prompt)
        self.assertIn("Allowed top-level labels are active_emergency, civic_query, and unclear", prompt)
        self.assertIn("Choose active_emergency only when the caller explicitly reports current life risk", prompt)
        self.assertIn("Choose civic_query for routine municipal complaints even when urgent", prompt)
        self.assertIn("choose complaint_tracking", prompt)
        self.assertIn("choose complaint_registration", prompt)
        self.assertIn("Never ask a checklist", prompt)
        self.assertIn("For unclear cases, ask only what problem the caller wants help with", prompt)
        self.assertIn("If the caller describes a civic issue without explicit active life danger", prompt)
        self.assertIn("Do not ask the emergency triage question when the caller's meaning is already clear", prompt)
        self.assertIn("do not ask an emergency danger checklist for clear civic complaints", prompt)
        self.assertIn("ask one short clarification about what problem the caller wants help with", prompt)
        self.assertIn("Do not ask a safety or danger checklist in this POC flow", prompt)
        self.assertIn("water spread outside a society or on a road due to ongoing work", prompt)
        self.assertIn("severe flooding, water entering homes/buildings, stranded/trapped people", prompt)
        self.assertIn("waste-water chamber leakage, bad smell, stagnant dirty water", prompt)
        self.assertIn("Mahanagar Gas work damaging a waste-water chamber is not a gas-leak emergency by itself", prompt)
        self.assertIn("my co-worker in the Disaster Department", prompt)
        self.assertIn("[[END_CALL:issue_resolved]]", prompt)
        self.assertIn("Do NOT ask for caller name, location, ward, injury details", prompt)
        self.assertIn("Be crisp by default everywhere", prompt)
        self.assertIn("ask whether to register the complaint on this same mobile number", prompt)
        self.assertIn("issue summary, location or landmark, and ward only if useful", prompt)
        self.assertIn("the complaint is being registered or noted for registration on this number", prompt)
        self.assertIn("Always explain the MyBMC Marg follow-up before asking about SMS status", prompt)
        self.assertIn("Then ask once: Have you received the SMS now?", prompt)
        self.assertIn("If the caller says yes, give only the next immediate step if needed", prompt)
        self.assertIn("enable GPS or location", prompt)
        self.assertIn("upload the photo if asked", prompt)
        self.assertIn("If the caller says no, do not wait on the call", prompt)
        self.assertIn("If it still does not arrive, please contact us again", prompt)
        self.assertIn("Use the full conversation context when closing", prompt)
        self.assertIn("semantically shows the caller is satisfied, done, or declining further help", prompt)
        self.assertIn("do not recap previous details or reopen the same help-offer loop", prompt)
        self.assertIn("Repeat earlier details only when the caller clearly asks for repetition", prompt)
        self.assertIn("Use conversation context for closure", prompt)
        self.assertIn("do not repeat names, phone numbers, links, or previous guidance", prompt)
        self.assertIn("marg.mcgm.gov.in and enter the last 6 digits of your grievance ID", prompt)
        self.assertIn("When the intent classification is active_emergency", prompt)
        self.assertNotIn("Andheri West", prompt)
        self.assertNotIn("K West ward", prompt)
        self.assertNotIn("Hindmata", prompt)
        self.assertNotIn("When a caller reports ANY of these 15 situations", prompt)
        self.assertIn("Do not start by verifying the named citizen", prompt)
        self.assertIn("When the caller asks for Hindi", prompt)
        self.assertIn("answer only in natural Hindi", prompt)
        self.assertIn("Never say this is a test call", prompt)
        self.assertNotIn("Always wait for the caller to confirm before moving to the next step", prompt)
        self.assertNotIn("Ask: Have you enabled your location?", prompt)
        self.assertNotIn("Is anyone in immediate danger, trapped, injured", prompt)
        self.assertNotIn("ask only one short triage question about immediate danger", prompt)
        self.assertNotIn("identify immediate danger", prompt)
        self.assertNotIn("whether anyone is in danger", prompt)
        self.assertNotIn("focuses on what happened, location, danger", prompt)
        self.assertNotIn("give the MyBMCMarg path", prompt)
        self.assertNotIn("Never say you personally registered the complaint", prompt)
        self.assertNotIn("Can you tell me the location or the nearest landmark where this is happening?", prompt)
        self.assertNotIn("fallback prompt", prompt)


if __name__ == "__main__":
    unittest.main()
