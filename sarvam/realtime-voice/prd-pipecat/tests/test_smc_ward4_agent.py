import json
import unittest
from unittest.mock import AsyncMock

from pipecat.frames.frames import TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection

import main
from agent_catalog import build_agent_system_prompt, get_agent, resolve_caller_speech_warmup_line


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


class SmcWard4AgentCatalogTests(unittest.TestCase):
    def test_runtime_agents_include_ward4_helpdesk(self):
        agent_ids = {agent.get("id") for agent in main.runtime_agents()}
        self.assertIn("smc-ward4-election-helpdesk", agent_ids)

    def test_resolve_runtime_agent_keeps_real_estate_id_on_real_estate_agent(self):
        agent = main.resolve_runtime_agent("real-estate-seller-prospecting")

        self.assertIsNotNone(agent)
        self.assertEqual(agent["id"], "real-estate-seller-prospecting")

    def test_build_agent_system_prompt_uses_prompt_config(self):
        agent = get_agent("smc-ward4-election-helpdesk")

        prompt = build_agent_system_prompt(
            agent=agent,
            customer_context={"name": "Avnish", "locality": "Kapodara"},
            language_code="gu-IN",
            fallback_system_prompt="fallback prompt",
        )

        self.assertIn("Configured prompt:", prompt)
        self.assertIn("April 26, 2026", prompt)
        self.assertIn("Kapodara", prompt)
        self.assertIn("https://www.suratmunicipal.gov.in/", prompt)
        self.assertIn("Runtime-enforced safety rules", prompt)
        self.assertNotIn("fallback prompt", prompt)

    def test_resolve_call_options_waits_for_caller_for_ward4_helpdesk(self):
        call_options = main.resolve_call_options(
            settings=_build_settings(),
            agent_id="smc-ward4-election-helpdesk",
            target_language_code=None,
            opening_line="This should be ignored",
            customer_context={"name": "Avnish"},
        )

        self.assertEqual(call_options.target_language_code, "gu-IN")
        self.assertTrue(call_options.wait_for_user_first_turn)
        self.assertIsNone(call_options.opening_line)
        self.assertEqual(call_options.caller_speech_warmup_line, "Ek second.")

    def test_resolve_caller_speech_warmup_line_uses_language_map(self):
        agent = get_agent("smc-ward4-election-helpdesk")

        self.assertEqual(
            resolve_caller_speech_warmup_line(agent, language_code="hi-IN"),
            "Ek second.",
        )
        self.assertEqual(
            resolve_caller_speech_warmup_line(agent, language_code="en-IN"),
            "Just a second.",
        )

    def test_initial_bot_action_waits_for_user_for_ward4_helpdesk(self):
        call_options = main.resolve_call_options(
            settings=_build_settings(),
            agent_id="smc-ward4-election-helpdesk",
            target_language_code=None,
            opening_line=None,
            customer_context={"name": "Avnish"},
        )

        initial_action = main.resolve_initial_bot_action(call_options)

        self.assertEqual(initial_action.mode, "wait_for_user")
        self.assertIsNone(initial_action.payload)

    def test_build_user_mute_strategies_is_disabled_for_silent_first_flow(self):
        strategies = main.build_user_mute_strategies(
            _build_settings(),
            bot_speaks_first=False,
        )

        self.assertEqual(strategies, [])


class SmcWard4AgentEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_prd_agent_detail_exposes_prompt_config_and_opening_behavior(self):
        response = await main.agent_detail("smc-ward4-election-helpdesk")
        body = json.loads(response.body)
        agent = body["agent"]

        self.assertEqual(agent["id"], "smc-ward4-election-helpdesk")
        self.assertEqual(agent["runtimePromptSource"], "promptConfig")
        self.assertEqual(agent["openingBehavior"]["waitForCaller"], True)
        self.assertIn("promptConfig", agent)
        self.assertIn("systemPrompt", agent)
        self.assertIn("April 26, 2026", agent["systemPrompt"])

    async def test_api_agent_detail_exposes_rendered_system_prompt(self):
        response = await main.api_agent_detail("smc-ward4-election-helpdesk")
        body = json.loads(response.body)
        agent = body["agent"]

        self.assertEqual(agent["id"], "smc-ward4-election-helpdesk")
        self.assertIn("promptConfig", agent)
        self.assertIn("systemPrompt", agent)
        self.assertIn("Ward 4", agent["systemPrompt"])
        self.assertIn("Never tell the caller whom to vote for.", agent["systemPrompt"])


class CallerSpeechWarmupProcessorTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_transcription_queues_warmup_then_replays_user_turn(self):
        tts_service = AsyncMock()
        tts_service.prepare_for_first_tts = AsyncMock(return_value=True)
        task = AsyncMock()
        task.queue_frames = AsyncMock()

        processor = main.CallerSpeechWarmupProcessor(
            enabled=True,
            warmup_text="Ek second.",
            tts_service=tts_service,
            call_sid="CA-test",
        )
        processor.attach_task(task)
        processor.push_frame = AsyncMock()

        frame = TranscriptionFrame(text="hello", user_id="user", timestamp="now")

        await processor.process_frame(frame, FrameDirection.DOWNSTREAM)

        tts_service.prepare_for_first_tts.assert_awaited_once_with(call_sid="CA-test")
        task.queue_frames.assert_awaited_once()
        queued_frames = task.queue_frames.await_args.args[0]
        self.assertEqual(queued_frames[0].text, "Ek second.")
        self.assertFalse(queued_frames[0].append_to_context)
        self.assertIs(queued_frames[1], frame)
        processor.push_frame.assert_not_awaited()
