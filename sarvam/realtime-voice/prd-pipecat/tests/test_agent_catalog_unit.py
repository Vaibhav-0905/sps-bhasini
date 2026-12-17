import json
import tempfile
import unittest
from pathlib import Path

import agent_catalog
from agent_profiles import AgentProfile, VoicePack


class AgentCatalogUnitTests(unittest.TestCase):
    def test_low_level_formatting_and_json_helpers(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "missing.json"
            self.assertEqual({"fallback": True}, agent_catalog._read_json_file(path, {"fallback": True}))
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual([], agent_catalog._read_json_file(path, []))
            path.write_text(json.dumps({"ok": True}), encoding="utf-8")
            self.assertEqual({"ok": True}, agent_catalog._read_json_file(path, {}))

        self.assertEqual({}, agent_catalog._compact_dict(None))
        self.assertEqual({"a": "x", "c": 0}, agent_catalog._compact_dict({"a": "x", "b": "", "c": 0, "d": None}))
        self.assertEqual("a, 2", agent_catalog._format_prompt_value(["a", None, 2]))
        self.assertEqual("Hello, world.", agent_catalog._clean_spoken_text(" Hello ,   world . "))
        self.assertEqual("en-IN", agent_catalog._default_direct_language("xx-IN"))
        self.assertEqual("Customer Name", agent_catalog._friendly_prompt_label("customerName"))
        self.assertEqual("Value", agent_catalog._friendly_prompt_label(""))

    def test_prompt_config_helpers_render_nested_sections(self):
        lines = []
        agent_catalog._append_prompt_config_lines(
            lines,
            label="Root",
            value={"nestedKey": ["one", {"two": "three"}], "plain": "value"},
        )

        rendered = "\n".join(lines)
        self.assertIn("Root:", rendered)
        self.assertIn("Nested Key:", rendered)
        self.assertIn("- one", rendered)
        self.assertIn("- Two: three", rendered)

        agent = {
            "runtimePromptSource": "prompt_config",
            "promptConfig": {"openingTemplates": {"hi-IN": "Namaste"}, "identity": {"companyName": "Feat"}},
            "openingBehavior": {
                "speakOnConnect": False,
                "callerSpeechWarmupLines": {"en-IN": "Hello", "hi-IN": "Namaste"},
            },
        }
        self.assertTrue(agent_catalog.uses_prompt_config_runtime(agent))
        self.assertEqual({"hi-IN": "Namaste"}, agent_catalog._get_configured_opening_templates(agent))
        self.assertTrue(agent_catalog.agent_waits_for_caller(agent))
        self.assertEqual("Namaste", agent_catalog.resolve_caller_speech_warmup_line(agent, language_code="hi-IN"))
        self.assertEqual("Hello", agent_catalog.resolve_caller_speech_warmup_line(agent, language_code="xx-IN"))
        self.assertEqual({}, agent_catalog.get_agent_prompt_config({"runtimePromptSource": "legacy", "promptConfig": {"x": 1}}))
        self.assertFalse(agent_catalog.agent_waits_for_caller({"openingBehavior": "bad"}))
        self.assertIsNone(agent_catalog.resolve_caller_speech_warmup_line({"openingBehavior": "bad"}, language_code="hi-IN"))

    def test_merge_profile_and_summary_detail_helpers(self):
        profile = AgentProfile(
            id="unit-agent",
            category="Testing",
            role_title="Coordinator",
            full_persona_name="Mira Test",
            experience_years=3,
            description="desc",
            persona_summary="summary",
            job_background="background",
            work_psychology="psychology",
            call_goal="goal",
            opening_followup="followup",
            stage_flow=("step one",),
            edge_cases=("edge",),
            hard_rules=("rule",),
            voice_pack=VoicePack(speaker="shubh", description="voice"),
            opening_templates={"en-IN": "Hello {customer_name}"},
            case_labels=(("case_id", "Case id"),),
            case_builder=lambda base: {**base, "case_id": "CASE1"},
        )

        merged = agent_catalog._merge_agent_profile({"id": "unit-agent", "name": "Unit"}, profile)

        self.assertEqual("Testing", merged["category"])
        self.assertEqual("shubh", merged["voicePack"]["speaker"])
        self.assertEqual(["step one"], merged["stageFlow"])
        self.assertEqual({"id": "x", "name": "Raw"}, agent_catalog._merge_agent_profile({"id": "x", "name": "Raw"}, None))

        summary = agent_catalog.strip_agent_for_summary(merged)
        detail = agent_catalog.strip_agent_for_detail(merged)
        self.assertEqual("unit-agent", summary["id"])
        self.assertEqual("goal", detail["callGoal"])

    def test_render_opening_and_prompt_fallback_paths(self):
        self.assertIn(
            "Hello there",
            agent_catalog.render_opening_line({"id": "unknown", "name": "Agent"}, language_code="en-IN"),
        )
        prompt = agent_catalog.build_agent_system_prompt(
            agent=None,
            customer_context={},
            language_code="en-IN",
            fallback_system_prompt="fallback prompt",
        )
        self.assertIn("fallback prompt", prompt)
        self.assertIn(agent_catalog.CALL_END_GUIDANCE, prompt)
        self.assertEqual("", agent_catalog.build_agent_prompt_preview(None))

        prompt_agent = {
            "id": "prompt-agent",
            "name": "Prompt Agent",
            "runtimePromptSource": "prompt_config",
            "companyName": "Feat",
            "personaName": "Mira",
            "promptConfig": {
                "identity": {"companyName": "Feat", "fullPersonaName": "Mira Rao"},
                "workflow": ["ask one question", {"nested": "value"}],
            },
        }
        prompt = agent_catalog.build_agent_system_prompt(
            agent=prompt_agent,
            customer_context={"name": "Avnish", "phone_number": "+91"},
            language_code="hi-IN",
            fallback_system_prompt="fallback",
        )
        self.assertIn("Mira Rao", prompt)
        self.assertIn("Configured prompt", prompt)
        self.assertIn("ask one question", prompt)

    def test_agent_lookup_language_and_speaker_resolution(self):
        self.assertIsNone(agent_catalog.get_agent(None))
        self.assertIsNotNone(agent_catalog.get_agent("bmc-property-tax-reminder"))
        self.assertEqual("requested", agent_catalog.resolve_preferred_language({}, "requested", "fallback"))
        self.assertEqual("preferred", agent_catalog.resolve_preferred_language({"preferredLanguage": "preferred"}, "dynamic", "fallback"))
        self.assertEqual("fallback", agent_catalog.resolve_preferred_language({}, "dynamic", "fallback"))
        self.assertEqual("shubh", agent_catalog.resolve_speaker({"voicePack": {"speaker": "shubh"}}, "simran"))
        self.assertEqual("simran", agent_catalog.resolve_speaker({"voicePack": {"speaker": "unknown"}}, "simran"))
        self.assertTrue(agent_catalog.has_real_debt_context({"due_date": "2026-06-01"}))
        self.assertFalse(agent_catalog.has_real_debt_context({"due_date": ""}))

    def test_runtime_rules_for_smc_agent_only(self):
        self.assertEqual((), agent_catalog._get_runtime_enforced_rules({"id": "other"}))
        rules = agent_catalog._get_runtime_enforced_rules({"id": "smc-ward4-election-helpdesk"})
        self.assertTrue(any("Gujarati" in rule for rule in rules))
