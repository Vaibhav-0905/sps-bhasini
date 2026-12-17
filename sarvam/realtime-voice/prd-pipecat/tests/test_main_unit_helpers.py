import asyncio
import json
import numpy as np
import unittest
from contextlib import ExitStack
from unittest.mock import Mock, patch

import main
from livekit_outbound import LiveKitOutboundResult, LiveKitOutboundStepError
from pipecat.frames.frames import BotStoppedSpeakingFrame, TranscriptionFrame
from pipecat.processors.frame_processor import FrameDirection


def _settings(**overrides) -> main.AppSettings:
    values = dict(
        sarvam_api_key="sarvam",
        google_api_key="google",
        twilio_account_sid="AC_test",
        twilio_auth_token="auth",
        public_base_url="https://voice.example",
        twilio_from_number="+912212345678",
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
        tts_speaker="simran",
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
        dialer_provider="twilio",
        livekit_url=None,
        livekit_api_key=None,
        livekit_api_secret=None,
        livekit_outbound_trunk_id=None,
        livekit_from_number=None,
        livekit_ringing_timeout_seconds=45,
    )
    values.update(overrides)
    return main.AppSettings(**values)


class MainUnitHelperTests(unittest.TestCase):
    def _json(self, response):
        return json.loads(response.body.decode("utf-8"))

    def test_env_and_url_helpers(self):
        with patch.dict("os.environ", {"DIALER_PROVIDER": "a1routes-livekit"}, clear=True):
            self.assertEqual("livekit", main.active_dialer_name())
        with patch.dict("os.environ", {"DIALER_PROVIDER": "twilio"}, clear=True):
            self.assertEqual("twilio", main.active_dialer_name())
        with patch.dict("os.environ", {"DIALER_PROVIDER": "unknown"}, clear=True):
            self.assertEqual("twilio", main.active_dialer_name())

        self.assertEqual("https://voice.example/path", main.build_http_url("https://voice.example/", "/path"))
        self.assertEqual("wss://voice.example/ws", main.build_websocket_url("https://voice.example", "/ws"))
        self.assertEqual("ws://localhost/ws", main.build_websocket_url("http://localhost", "/ws"))
        with self.assertRaises(RuntimeError):
            main.server_base_url(_settings(public_base_url=None))

    def test_get_settings_reads_twilio_and_livekit_env(self):
        main.get_settings.cache_clear()
        twilio_env = {
            "DIALER_PROVIDER": "twilio",
            "SARVAM_API_KEY": "sarvam",
            "GOOGLE_API_KEY": "google",
            "TWILIO_ACCOUNT_SID": "AC_test",
            "TWILIO_AUTH_TOKEN": "auth",
            "TWILIO_FROM_NUMBER": "+912212345678",
            "SERVER_URL": "https://voice.example",
            "PRD_TTS_SPEAKER": "shubh",
            "PRD_STT_VAD_SIGNALS": "true",
            "PRD_STT_HIGH_VAD_SENSITIVITY": "1",
            "PRD_ENABLE_LIVE_SUMMARIZATION": "yes",
            "PRD_AUDIO_IN_FILTER": "",
        }
        with patch.dict("os.environ", twilio_env, clear=True):
            settings = main.get_settings()

        self.assertEqual("twilio", settings.dialer_provider)
        self.assertEqual("AC_test", settings.twilio_account_sid)
        self.assertEqual("shubh", settings.tts_speaker)
        self.assertTrue(settings.stt_vad_signals)
        self.assertTrue(settings.stt_high_vad_sensitivity)
        self.assertTrue(settings.enable_live_summarization)
        self.assertIsNone(settings.audio_in_filter)

        main.get_settings.cache_clear()
        livekit_env = {
            "DIALER_PROVIDER": "a1routes",
            "SARVAM_API_KEY": "sarvam",
            "GEMINI_API_KEY": "google",
            "LIVEKIT_URL": "wss://livekit.example",
            "LIVEKIT_API_KEY": "key",
            "LIVEKIT_API_SECRET": "secret",
            "LIVEKIT_OUTBOUND_TRUNK_ID": "trunk",
            "LIVEKIT_FROM_NUMBER": "+912212345678",
            "LIVEKIT_RINGING_TIMEOUT_SECONDS": "12",
            "LIVEKIT_AGENT_NAME": "a1routes-agent",
        }
        with patch.dict("os.environ", livekit_env, clear=True):
            settings = main.get_settings()

        self.assertEqual("livekit", settings.dialer_provider)
        self.assertEqual(12, settings.livekit_ringing_timeout_seconds)
        self.assertEqual("a1routes-agent", settings.livekit_agent_name)
        self.assertEqual(0.8, settings.user_speech_timeout)
        self.assertEqual(2.4, settings.user_turn_stop_timeout)
        self.assertIsNone(settings.twilio_account_sid)
        main.get_settings.cache_clear()

    def test_livekit_sip_error_details_handles_metadata_shapes(self):
        class _CallableMetadataError(Exception):
            def metadata(self):
                return {"sip_status": 480, "sip_status_text": "Temporarily Unavailable"}

        details = main.livekit_sip_error_details(_CallableMetadataError("failed"))
        self.assertEqual(480, details["sipStatus"])
        self.assertEqual("Temporarily Unavailable", details["sipStatusText"])

        exc = RuntimeError("failed")
        exc.metadata = "not a dict"
        self.assertEqual({}, main.livekit_sip_error_details(exc)["metadata"])

    def test_callback_delivery_and_debug_links(self):
        settings = _settings(
            actionabl_callback_url="https://actionabl.example/hook",
            actionabl_auth_id="auth-id",
            actionabl_auth_token="token",
            disaster_dispatch_callback_url=None,
        )

        delivery = main.resolve_actionabl_callback_delivery(settings)

        self.assertEqual("https://actionabl.example/hook", delivery["url"])
        self.assertEqual("Bearer token", delivery["headers"]["Authorization"])
        self.assertEqual("auth-id", delivery["headers"]["auth-id"])
        self.assertEqual(
            "https://voice.example/prd/debug/disaster-dispatch",
            main.resolve_disaster_dispatch_callback_url(settings),
        )
        self.assertEqual(
            "https://voice.example/api/twilio/recording/CA123",
            main._build_debug_links(call_sid="CA123", settings=settings)["recording"],
        )
        self.assertEqual(
            {"method": "server.createInstance", "data": {"ok": True}},
            main.build_actionabl_callback_payload({"ok": True}),
        )
        self.assertIsNone(main.resolve_actionabl_callback_delivery(_settings(actionabl_callback_url="")))

    def test_debug_sanitizer_hides_recording_but_keeps_metadata(self):
        payload = {"recording": "YWJjZA==", "nested": [{"recording": ""}]}

        hidden = main._sanitize_debug_value(payload, include_recording=False)
        shown = main._sanitize_debug_value(payload, include_recording=True)

        self.assertIsNone(hidden["recording"])
        self.assertTrue(hidden["recordingInfo"]["available"])
        self.assertEqual(4, hidden["recordingInfo"]["approxBytes"])
        self.assertEqual("YWJjZA==", shown["recording"])
        self.assertFalse(hidden["nested"][0]["recordingInfo"]["available"])

    def test_disaster_debug_store_views_and_lookup(self):
        settings = _settings()
        entry = {
            "receivedAt": "now",
            "referenceId": "REF1",
            "callSid": "CA123",
            "payload": {
                "callSid": "CA123",
                "agentId": "bmc-disaster-helpline",
                "callStatus": "completed",
                "recording": "YWJj",
                "transcriptFull": [{"speaker": "caller", "text": "help"}],
                "dispatchPayload": {
                    "reference_id": "REF1",
                    "incident_type": "flooding",
                    "severity": "routine",
                    "service_labels": ["Fire"],
                },
            },
        }
        store = {"updatedAt": "now", "totalReceived": 1, "history": [entry], "lastPayload": entry["payload"]}

        found = main._find_disaster_debug_entry(store, "ca123")
        self.assertEqual("CA123", found["callSid"])
        self.assertIsNone(main._find_disaster_debug_entry(store, ""))

        call_view = main._build_disaster_debug_call_view(entry, settings=settings)
        self.assertEqual("REF1", call_view["referenceId"])
        self.assertEqual("flooding", call_view["dispatchPayload"]["incident_type"])

        store_view = main._build_disaster_debug_store_view(store, settings=settings)
        self.assertEqual(1, store_view["totalReceived"])
        self.assertEqual("CA123", store_view["history"][0]["callSid"])
        self.assertEqual("CA123", store_view["lastPayload"]["callSid"])

    def test_call_config_registration_expires_old_entries(self):
        main.CALL_CONFIGS.clear()
        main.CALL_CONFIGS["old"] = {"_createdAt": 0}

        created_at = main.CALL_CONFIG_TTL_SECONDS + 10
        with patch("main.time.time", return_value=created_at):
            config_id = main.register_call_config({"agent_id": "agent"})

        self.assertNotIn("old", main.CALL_CONFIGS)
        with patch("main.time.time", return_value=created_at + 1):
            self.assertEqual("agent", main.get_call_config(config_id)["agent_id"])

        with patch("main.time.time", return_value=created_at + main.CALL_CONFIG_TTL_SECONDS + 1):
            self.assertIsNone(main.get_call_config(config_id))

    def test_request_models_resolve_aliases_and_user_payload(self):
        outbound = main.OutboundCallRequest(name="Avnish", to="+911234567890", agent_id="agent")
        self.assertEqual("+911234567890", outbound.resolved_phone_number())
        self.assertEqual("agent", outbound.resolved_agent_reference())

        initiate = main.TwilioInitiateRequest(
            agentId="agent",
            name="Avnish",
            phone="+911234567890",
            language="hi-IN",
            callbackUrl="https://callback",
            extraField="kept",
        )
        payload = initiate.user_payload()
        self.assertEqual("Avnish", payload["name"])
        self.assertEqual("kept", payload["extraField"])
        self.assertNotIn("agentId", payload)
        self.assertNotIn("language", payload)
        self.assertNotIn("callbackUrl", payload)

    def test_inbound_call_config_normalizes_caller_metadata(self):
        settings = _settings()

        with patch("main.resolve_runtime_agent", return_value={"id": "agent"}):
            config = main.build_inbound_call_config(
                settings=settings,
                agent_id="agent",
                name=None,
                company="Feat",
                target_language_code="mr-IN",
                opening_line=None,
                twilio_params={
                    "From": "+911234567890",
                    "To": "+912212345678",
                    "CallSid": "CA123",
                    "CallerName": "unknown",
                },
            )

        context = config["customer_context"]
        self.assertEqual("inbound", context["call_direction"])
        self.assertEqual("+911234567890", context["phone"])
        self.assertEqual("+912212345678", context["helpline_number"])
        self.assertEqual("CA123", context["call_sid_hint"])
        self.assertNotEqual("unknown", context.get("name"))

        with patch("main.resolve_runtime_agent", return_value=None):
            with self.assertRaises(ValueError):
                main.build_inbound_call_config(
                    settings=settings,
                    agent_id="missing",
                    name=None,
                    company=None,
                    target_language_code=None,
                    opening_line=None,
                )

    def test_initial_bot_action_modes(self):
        wait_options = main.CallOptions(
            agent_id="agent",
            speaker="simran",
            target_language_code="hi-IN",
            opening_line=None,
            customer_context={},
            wait_for_user_first_turn=True,
            caller_speech_warmup_line="hello",
        )
        direct_options = main.CallOptions(
            agent_id="agent",
            speaker="simran",
            target_language_code="hi-IN",
            opening_line="Namaste",
            customer_context={},
            wait_for_user_first_turn=False,
            caller_speech_warmup_line=None,
        )
        llm_options = main.CallOptions(
            agent_id=None,
            speaker="simran",
            target_language_code="hi-IN",
            opening_line=None,
            customer_context={},
            wait_for_user_first_turn=False,
            caller_speech_warmup_line=None,
        )

        self.assertEqual("wait_for_user", main.resolve_initial_bot_action(wait_options).mode)
        self.assertEqual("direct_tts", main.resolve_initial_bot_action(direct_options).mode)
        self.assertEqual("Namaste", main.resolve_initial_bot_action(direct_options).payload)
        self.assertEqual("llm_instruction", main.resolve_initial_bot_action(llm_options).mode)

    def test_pipeline_strategy_builders_and_summary_options(self):
        settings = _settings(interruption_min_words=0, mute_until_first_bot_complete=True)

        vad_params = main._build_vad_params(settings)
        self.assertEqual(settings.vad_start_secs, vad_params.start_secs)
        self.assertEqual(settings.vad_stop_secs, vad_params.stop_secs)

        strategies = main.build_user_turn_strategies(settings)
        self.assertEqual(1, len(strategies.start))
        self.assertEqual(1, len(strategies.stop))
        self.assertEqual([], main.build_user_mute_strategies(settings, bot_speaks_first=False))
        self.assertEqual(1, len(main.build_user_mute_strategies(settings, bot_speaks_first=True)))

        self.assertIsNone(main.build_summary_llm(_settings(enable_live_summarization=False)))
        self.assertIsNone(main.build_summary_llm(_settings(enable_live_summarization=True, summary_llm_model="")))
        self.assertIsNone(
            main.build_summary_llm(
                _settings(enable_live_summarization=True, summary_llm_model="gemini-test", llm_model="gemini-test")
            )
        )

        disabled = main.build_assistant_aggregator_params(_settings(enable_live_summarization=False), summary_llm=None)
        self.assertFalse(disabled.enable_auto_context_summarization)
        missing = main.build_assistant_aggregator_params(_settings(enable_live_summarization=True), summary_llm=None)
        self.assertFalse(missing.enable_auto_context_summarization)

        with patch("main.SharedClientGoogleLLMService", return_value="summary-llm") as llm_cls:
            summary_llm = main.build_summary_llm(_settings(enable_live_summarization=True, summary_llm_model="summary-model"))
        self.assertEqual("summary-llm", summary_llm)
        llm_cls.assert_called_once()

    def test_transport_vad_tts_and_prewarm_transport_helpers(self):
        settings = _settings(audio_in_filter="custom")
        websocket = Mock()
        with (
            patch("main.TwilioFrameSerializer", return_value="serializer") as serializer_cls,
            patch("main.FastAPIWebsocketParams", side_effect=lambda **kwargs: kwargs) as params_cls,
            patch("main.FastAPIWebsocketTransport", return_value="transport") as transport_cls,
            patch("main.build_audio_in_filter", return_value="filter"),
        ):
            transport = main.build_transport(websocket, settings=settings, stream_sid="MS123", call_sid="CA123")

        self.assertEqual("transport", transport)
        serializer_cls.assert_called_once()
        params_cls.assert_called_once()
        transport_cls.assert_called_once()
        self.assertEqual("filter", params_cls.call_args.kwargs["audio_in_filter"])

        main._WARM_SILERO_SESSION = object()
        with patch("main.PrewarmedSileroVADAnalyzer", return_value="prewarmed") as prewarmed:
            self.assertEqual("prewarmed", main.build_vad_analyzer(settings))
        prewarmed.assert_called_once()
        main._WARM_SILERO_SESSION = None
        with patch("main.SileroVADAnalyzer", return_value="silero") as silero:
            self.assertEqual("silero", main.build_vad_analyzer(settings))
        silero.assert_called_once()

        call_options = main.CallOptions(
            agent_id="agent",
            speaker="shubh",
            target_language_code="mr-IN",
            opening_line="hi",
            customer_context={},
            wait_for_user_first_turn=False,
            caller_speech_warmup_line=None,
        )
        class _Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

        class _Signature:
            parameters = {
                key: object()
                for key in (
                    "model",
                    "voice",
                    "language",
                    "enable_preprocessing",
                    "max_chunk_length",
                    "min_buffer_size",
                    "output_audio_codec",
                    "output_audio_bitrate",
                    "pace",
                    "temperature",
                )
            }

        with patch("main.SarvamTTSService.Settings", _Settings), patch("main.inspect.signature", return_value=_Signature()):
            tts_settings = main.build_sarvam_tts_settings(call_options, settings)
        self.assertEqual("shubh", tts_settings.kwargs["voice"])
        self.assertEqual("mr-IN", tts_settings.kwargs["language"])

        class _Filter:
            def __init__(self):
                self.started = False
                self.stopped = False

            async def start(self, sample_rate):
                self.started = sample_rate

            async def stop(self):
                self.stopped = True

        audio_filter = _Filter()
        with patch("main.build_audio_in_filter", return_value=audio_filter):
            asyncio.run(main.prewarm_transport_stack(settings))
        self.assertEqual(8000, audio_filter.started)
        self.assertTrue(audio_filter.stopped)

        with patch("main.build_audio_in_filter", return_value=None):
            asyncio.run(main.prewarm_transport_stack(_settings(audio_in_filter=None)))

        with patch("main.build_audio_in_filter", side_effect=RuntimeError("filter down")):
            asyncio.run(main.prewarm_transport_stack(settings))

    def test_build_pipeline_assembles_components_and_direct_tts_connect_handler(self):
        class _Transport:
            def __init__(self):
                self.handlers = {}

            def input(self):
                return "transport-in"

            def output(self):
                return "transport-out"

            def event_handler(self, name):
                def _decorator(func):
                    self.handlers[name] = func
                    return func

                return _decorator

        class _Context:
            def __init__(self):
                self.messages = []

            def add_message(self, message):
                self.messages.append(message)

        class _Pair:
            def __init__(self, context, **kwargs):
                self.context = context
                self.kwargs = kwargs

            def user(self):
                return "context-user"

            def assistant(self):
                return "context-assistant"

        class _Task:
            def __init__(self, pipeline, params):
                self.pipeline = pipeline
                self.params = params
                self.queued = []
                self.cancelled = False

            async def queue_frames(self, frames):
                self.queued.extend(frames)

            async def cancel(self):
                self.cancelled = True

        class _TTS:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            async def prepare_for_first_tts(self, *, call_sid):
                return True

            def attach_health_recorder(self, recorder):
                self.recorder = recorder

        transport = _Transport()
        context = _Context()
        pipeline_holder = {}

        def _pipeline(steps):
            pipeline_holder["steps"] = steps
            return {"steps": steps}

        call_options = main.CallOptions(
            agent_id="agent",
            speaker="shubh",
            target_language_code="hi-IN",
            opening_line="Namaste",
            customer_context={"name": "Avnish"},
            wait_for_user_first_turn=False,
            caller_speech_warmup_line=None,
        )

        with ExitStack() as stack:
            stack.enter_context(patch("main.build_transport", return_value=transport))
            stack.enter_context(patch("main.build_agent_system_prompt", return_value="system"))
            stack.enter_context(patch("main.DeferredStartSarvamSTTService", return_value=Mock(activate_after_greeting=Mock())))
            stack.enter_context(patch("main.SharedClientGoogleLLMService", return_value="llm"))
            stack.enter_context(patch("main.build_summary_llm", return_value=None))
            stack.enter_context(patch("main.DeferredStartSarvamTTSService", return_value=_TTS()))
            stack.enter_context(patch("main.DynamicSarvamReplyLanguageProcessor", return_value=Mock(current_language_code="hi-IN")))
            stack.enter_context(patch("main.PendingCallEndState", return_value="state"))
            stack.enter_context(patch("main.AssistantEndCallTagProcessor", return_value="assistant-call-control"))
            stack.enter_context(patch("main.InitialGreetingTranscriptionGuard", return_value="guard"))
            warmup_cls = stack.enter_context(patch("main.CallerSpeechWarmupProcessor"))
            stack.enter_context(patch("main.AudioTapProcessor", side_effect=["user-audio", "agent-audio"]))
            stack.enter_context(patch("main.UserTranscriptTapProcessor", return_value="user-transcript"))
            stack.enter_context(patch("main.ReplyLanguageInstructionProcessor", return_value="language-instruction"))
            stack.enter_context(patch("main.AssistantTranscriptTapProcessor", return_value="assistant-transcript"))
            stack.enter_context(patch("main.CallEndAfterSpeechProcessor", return_value="call-end"))
            stack.enter_context(patch("main.LLMContext", return_value=context))
            stack.enter_context(patch("main.LLMContextAggregatorPair", side_effect=lambda ctx, **kwargs: _Pair(ctx, **kwargs)))
            stack.enter_context(patch("main.LLMUserAggregatorParams", side_effect=lambda **kwargs: kwargs))
            stack.enter_context(patch("main.build_user_turn_strategies", return_value="turn-strategies"))
            stack.enter_context(patch("main.build_user_mute_strategies", return_value=[]))
            stack.enter_context(patch("main.build_vad_analyzer", return_value="vad"))
            stack.enter_context(patch("main.build_assistant_aggregator_params", return_value="assistant-params"))
            stack.enter_context(patch("main.Pipeline", side_effect=_pipeline))
            stack.enter_context(patch("main.PipelineParams", side_effect=lambda **kwargs: kwargs))
            stack.enter_context(patch("main.PipelineTask", side_effect=lambda pipeline, params: _Task(pipeline, params)))
            task, returned_transport, returned_context = main.build_pipeline(
                websocket=Mock(),
                settings=_settings(),
                call_sid="CA123",
                stream_sid="MS123",
                call_options=call_options,
                recorder=Mock(),
            )

        self.assertIs(returned_transport, transport)
        self.assertIs(returned_context, context)
        self.assertIn("on_client_connected", transport.handlers)
        self.assertIn("on_client_disconnected", transport.handlers)
        warmup_cls.return_value.attach_task.assert_called_once_with(task)
        self.assertEqual("transport-in", pipeline_holder["steps"][0])
        self.assertEqual("context-assistant", pipeline_holder["steps"][-1])

        asyncio.run(transport.handlers["on_client_connected"](None, None))
        self.assertEqual("Namaste", task.queued[0].text)
        asyncio.run(transport.handlers["on_client_disconnected"](None, None))
        self.assertTrue(task.cancelled)

    def test_build_pipeline_llm_instruction_and_wait_modes(self):
        class _Transport:
            def __init__(self):
                self.handlers = {}

            def input(self):
                return "in"

            def output(self):
                return "out"

            def event_handler(self, name):
                def _decorator(func):
                    self.handlers[name] = func
                    return func

                return _decorator

        class _Context:
            def __init__(self):
                self.messages = []

            def add_message(self, message):
                self.messages.append(message)

        class _Pair:
            def __init__(self, context, **kwargs):
                self.context = context

            def user(self):
                return "user"

            def assistant(self):
                return "assistant"

        class _Task:
            def __init__(self, pipeline, params):
                self.queued = []

            async def queue_frames(self, frames):
                self.queued.extend(frames)

            async def cancel(self):
                pass

        def _run_for(call_options):
            transport = _Transport()
            context = _Context()
            with ExitStack() as stack:
                stack.enter_context(patch("main.build_transport", return_value=transport))
                stack.enter_context(patch("main.build_agent_system_prompt", return_value="system"))
                stack.enter_context(patch("main.DeferredStartSarvamSTTService", return_value=Mock(activate_after_greeting=Mock())))
                stack.enter_context(patch("main.SharedClientGoogleLLMService", return_value="llm"))
                stack.enter_context(patch("main.build_summary_llm", return_value=None))
                stack.enter_context(patch("main.DeferredStartSarvamTTSService", return_value=Mock()))
                stack.enter_context(patch("main.DynamicSarvamReplyLanguageProcessor", return_value=Mock(current_language_code="hi-IN")))
                stack.enter_context(patch("main.PendingCallEndState", return_value="state"))
                stack.enter_context(patch("main.AssistantEndCallTagProcessor", return_value="assistant-call-control"))
                stack.enter_context(patch("main.InitialGreetingTranscriptionGuard", return_value="guard"))
                stack.enter_context(patch("main.CallerSpeechWarmupProcessor"))
                stack.enter_context(patch("main.AudioTapProcessor", side_effect=["user-audio", "agent-audio"]))
                stack.enter_context(patch("main.UserTranscriptTapProcessor", return_value="user-transcript"))
                stack.enter_context(patch("main.ReplyLanguageInstructionProcessor", return_value="language-instruction"))
                stack.enter_context(patch("main.AssistantTranscriptTapProcessor", return_value="assistant-transcript"))
                stack.enter_context(patch("main.CallEndAfterSpeechProcessor", return_value="call-end"))
                stack.enter_context(patch("main.LLMContext", return_value=context))
                stack.enter_context(patch("main.LLMContextAggregatorPair", side_effect=lambda ctx, **kwargs: _Pair(ctx, **kwargs)))
                stack.enter_context(patch("main.LLMUserAggregatorParams", side_effect=lambda **kwargs: kwargs))
                stack.enter_context(patch("main.build_user_turn_strategies", return_value="turn-strategies"))
                stack.enter_context(patch("main.build_user_mute_strategies", return_value=[]))
                stack.enter_context(patch("main.build_vad_analyzer", return_value="vad"))
                stack.enter_context(patch("main.build_assistant_aggregator_params", return_value="assistant-params"))
                stack.enter_context(patch("main.Pipeline", return_value="pipeline"))
                stack.enter_context(patch("main.PipelineParams", side_effect=lambda **kwargs: kwargs))
                stack.enter_context(patch("main.PipelineTask", side_effect=lambda pipeline, params: _Task(pipeline, params)))
                task, _, _ = main.build_pipeline(
                    websocket=Mock(),
                    settings=_settings(),
                    call_sid="CA123",
                    stream_sid="MS123",
                    call_options=call_options,
                    recorder=Mock(),
                )
            return transport, context, task

        llm_options = main.CallOptions(
            agent_id=None,
            speaker="simran",
            target_language_code="hi-IN",
            opening_line=None,
            customer_context={},
            wait_for_user_first_turn=False,
            caller_speech_warmup_line=None,
        )
        transport, context, task = _run_for(llm_options)
        asyncio.run(transport.handlers["on_client_connected"](None, None))
        self.assertTrue(context.messages)
        self.assertIsInstance(task.queued[0], main.LLMRunFrame)

        wait_options = main.CallOptions(
            agent_id="agent",
            speaker="simran",
            target_language_code="hi-IN",
            opening_line=None,
            customer_context={},
            wait_for_user_first_turn=True,
            caller_speech_warmup_line="hello",
        )
        transport, context, task = _run_for(wait_options)
        asyncio.run(transport.handlers["on_client_connected"](None, None))
        self.assertFalse(context.messages)
        self.assertFalse(task.queued)

    def test_shared_google_client_is_cached_and_prewarm_swallows_errors(self):
        main._SHARED_GOOGLE_CLIENT = None
        client = Mock()
        with (
            patch("main.update_google_client_http_options", return_value={"api_version": "v1"}),
            patch("main.genai.Client", return_value=client) as client_cls,
        ):
            self.assertIs(client, main._get_or_create_shared_google_client("key"))
            self.assertIs(client, main._get_or_create_shared_google_client("key"))

        client_cls.assert_called_once()

        client.aio.models.generate_content.side_effect = RuntimeError("down")
        with patch("main._get_or_create_shared_google_client", return_value=client):
            asyncio.run(main.prewarm_google_client(_settings()))
        main._SHARED_GOOGLE_CLIENT = None

    def test_prewarm_sarvam_connectivity_swallows_errors(self):
        with patch("main.AsyncSarvamAI", side_effect=RuntimeError("sarvam down")):
            asyncio.run(main.prewarm_sarvam_connectivity(_settings()))

    def test_wait_for_twilio_start_accepts_connected_then_start_and_rejects_stop(self):
        class _Websocket:
            def __init__(self, messages):
                self.messages = list(messages)

            async def receive_text(self):
                return self.messages.pop(0)

        start = asyncio.run(
            main.wait_for_twilio_start(
                _Websocket(
                    [
                        '{"event":"connected"}',
                        '{"event":"ignored"}',
                        '{"event":"start","start":{"callSid":"CA123"}}',
                    ]
                )
            )
        )
        self.assertEqual("start", start["event"])

        with self.assertRaises(RuntimeError):
            asyncio.run(main.wait_for_twilio_start(_Websocket(['{"event":"stop"}'])))

    def test_initial_greeting_guard_suppresses_until_release(self):
        async def _run():
            released = False

            async def _release():
                nonlocal released
                released = True

            guard = main.InitialGreetingTranscriptionGuard(enabled=True, on_release=_release)
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append(frame)

            guard.push_frame = _capture
            await guard.process_frame(
                TranscriptionFrame(text="early", user_id="u", timestamp="t"),
                FrameDirection.DOWNSTREAM,
            )
            await guard.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await guard.process_frame(
                TranscriptionFrame(text="late", user_id="u", timestamp="t"),
                FrameDirection.DOWNSTREAM,
            )
            return released, pushed

        released, pushed = asyncio.run(_run())

        self.assertTrue(released)
        self.assertEqual(2, len(pushed))
        self.assertIsInstance(pushed[0], BotStoppedSpeakingFrame)
        self.assertEqual("late", pushed[1].text)

    def test_initial_greeting_guard_can_defer_release_once(self):
        async def _run():
            calls = 0

            async def _release():
                nonlocal calls
                calls += 1
                return calls > 1

            guard = main.InitialGreetingTranscriptionGuard(enabled=True, on_release=_release)
            pushed = []
            guard.push_frame = lambda frame, direction=FrameDirection.DOWNSTREAM: _append_async(pushed, frame)

            await guard.process_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
            await guard.process_frame(
                TranscriptionFrame(text="still blocked", user_id="u", timestamp="t"),
                FrameDirection.DOWNSTREAM,
            )
            await guard.process_frame(BotStoppedSpeakingFrame(), FrameDirection.UPSTREAM)
            await guard.process_frame(
                TranscriptionFrame(text="released", user_id="u", timestamp="t"),
                FrameDirection.DOWNSTREAM,
            )
            return calls, pushed

        async def _append_async(items, frame):
            items.append(frame)

        calls, pushed = asyncio.run(_run())

        self.assertEqual(2, calls)
        self.assertEqual(["BotStoppedSpeakingFrame", "BotStoppedSpeakingFrame", "TranscriptionFrame"], [type(frame).__name__ for frame in pushed])
        self.assertEqual("released", pushed[-1].text)

    def test_send_sms_via_twilio_missing_inputs_and_success(self):
        settings = _settings(twilio_from_number="+912212345678")

        self.assertEqual(
            {"attempted": False, "sent": False, "reason": "missing_to_number"},
            asyncio.run(main.send_sms_via_twilio(settings=settings, to_number=None, body="body")),
        )
        self.assertEqual(
            {"attempted": False, "sent": False, "reason": "missing_from_number"},
            asyncio.run(main.send_sms_via_twilio(settings=_settings(twilio_from_number=None), to_number="+91", body="body")),
        )

        client = Mock()
        client.messages.create.return_value.sid = "SM123"
        with patch("main.Client", return_value=client):
            result = asyncio.run(main.send_sms_via_twilio(settings=settings, to_number="+91", body="body"))

        self.assertTrue(result["sent"])
        self.assertEqual("SM123", result["messageSid"])
        client.messages.create.assert_called_once_with(to="+91", from_="+912212345678", body="body")

    def test_read_json_object_accepts_object_and_rejects_bad_payloads(self):
        class _Request:
            def __init__(self, value=None, error=None):
                self.value = value
                self.error = error

            async def json(self):
                if self.error:
                    raise self.error
                return self.value

        payload, error = asyncio.run(main.read_json_object(_Request({"a": 1})))
        self.assertEqual({"a": 1}, payload)
        self.assertIsNone(error)

        payload, error = asyncio.run(main.read_json_object(_Request(None)))
        self.assertEqual({}, payload)
        self.assertIsNone(error)

        payload, error = asyncio.run(main.read_json_object(_Request(["bad"])))
        self.assertIsNone(payload)
        self.assertEqual(400, error.status_code)

        payload, error = asyncio.run(main.read_json_object(_Request(error=ValueError("bad"))))
        self.assertIsNone(payload)
        self.assertEqual(400, error.status_code)

    def test_agent_crud_endpoint_functions(self):
        agent = {"id": "agent", "userSchema": {"fields": [{"key": "name", "type": "string"}]}}

        class _Request:
            async def json(self):
                return {"name": "Avnish"}

        with patch("main.get_api_agent", return_value=None):
            self.assertEqual(404, asyncio.run(main.api_list_users("missing")).status_code)
            self.assertEqual(404, asyncio.run(main.api_get_user("missing", "u1")).status_code)
            self.assertEqual(404, asyncio.run(main.api_create_user("missing", _Request())).status_code)
            self.assertEqual(404, asyncio.run(main.api_update_user("missing", "u1", _Request())).status_code)
            self.assertEqual(404, asyncio.run(main.api_delete_user("missing", "u1")).status_code)
            self.assertEqual(404, asyncio.run(main.api_agent_detail("missing")).status_code)

        with (
            patch("main.get_api_agent", return_value=agent),
            patch("main.read_users_data", return_value={"users": [{"id": "u1", "name": "Avnish"}]}),
            patch("main.get_user", return_value={"id": "u1", "name": "Avnish"}),
            patch("main.create_user_from_payload", return_value={"id": "u2", "name": "Avnish"}),
            patch("main.update_user", return_value={"id": "u1", "name": "Updated"}),
            patch("main.delete_user", return_value={"id": "u1"}),
            patch("main.strip_api_agent_detail", return_value={"id": "agent"}),
        ):
            self.assertEqual(1, self._json(asyncio.run(main.api_list_users("agent", search="avn")))["total"])
            self.assertEqual("u1", self._json(asyncio.run(main.api_get_user("agent", "u1")))["user"]["id"])
            self.assertEqual(201, asyncio.run(main.api_create_user("agent", _Request())).status_code)
            self.assertEqual("Updated", self._json(asyncio.run(main.api_update_user("agent", "u1", _Request())))["user"]["name"])
            self.assertTrue(self._json(asyncio.run(main.api_delete_user("agent", "u1")))["deleted"])
            self.assertEqual("agent", self._json(asyncio.run(main.api_agent_detail("agent")))["agent"]["id"])

    def test_api_update_agent_errors_and_success(self):
        class _Request:
            async def json(self):
                return {"name": "Updated"}

        cases = [
            (KeyError("missing"), 404),
            (TypeError("bad type"), 400),
            (RuntimeError("bad language"), 400),
            (ValueError("bad value"), 400),
        ]
        for exc, status in cases:
            with self.subTest(exc=type(exc).__name__):
                with patch("main.update_api_agent", side_effect=exc):
                    self.assertEqual(status, asyncio.run(main.api_update_agent("agent", _Request())).status_code)

        with (
            patch("main.update_api_agent", return_value={"id": "agent"}),
            patch("main.strip_api_agent_detail", return_value={"id": "agent"}),
        ):
            self.assertEqual("agent", self._json(asyncio.run(main.api_update_agent("agent", _Request())))["agent"]["id"])

    def test_twilio_initiate_success_and_validation_paths(self):
        payload = main.TwilioInitiateRequest(agentId="agent", name="Avnish", phone="+911234567890", language="hi-IN")
        settings = _settings()
        agent = {
            "id": "agent",
            "language": "dynamic",
            "preferredLanguage": "hi-IN",
            "companyName": "Feat",
            "userSchema": {"fields": [{"key": "name", "type": "string"}, {"key": "phone", "type": "string"}]},
        }

        self.assertEqual(400, asyncio.run(main.api_twilio_initiate(main.TwilioInitiateRequest())).status_code)
        with patch("main.resolve_runtime_agent", return_value=None):
            self.assertEqual(404, asyncio.run(main.api_twilio_initiate(payload)).status_code)
        with patch("main.resolve_runtime_agent", return_value=agent):
            bad_lang = main.TwilioInitiateRequest(agentId="agent", name="Avnish", phone="+91", language="xx-IN")
            self.assertEqual(400, asyncio.run(main.api_twilio_initiate(bad_lang)).status_code)

        call = Mock(sid="CA123", status="queued")
        client = Mock()
        client.calls.create.return_value = call
        main.CALL_STATUS_MAP.clear()
        with (
            patch("main.resolve_runtime_agent", return_value=agent),
            patch("main.get_settings", return_value=settings),
            patch("main.read_users_data", return_value={"users": []}),
            patch("main.create_user_from_payload", return_value={"id": "u1"}),
            patch("main.Client", return_value=client),
            patch("main.persist_call_statuses"),
        ):
            response = asyncio.run(main.api_twilio_initiate(payload))

        body = self._json(response)
        self.assertTrue(body["success"])
        self.assertEqual("CA123", body["callSid"])
        self.assertEqual("queued", main.CALL_STATUS_MAP["CA123"]["status"])

    def test_twilio_initiate_livekit_success_and_sip_failure(self):
        payload = main.TwilioInitiateRequest(agentId="agent", name="Avnish", phone="+911234567890", language="hi-IN")
        settings = _settings(
            dialer_provider="livekit",
            livekit_url="wss://livekit.example",
            livekit_api_key="key",
            livekit_api_secret="secret",
            livekit_outbound_trunk_id="trunk",
            livekit_from_number="+912212345678",
        )
        agent = {
            "id": "agent",
            "language": "dynamic",
            "preferredLanguage": "hi-IN",
            "companyName": "Feat",
            "userSchema": {"fields": [{"key": "name", "type": "string"}, {"key": "phone", "type": "string"}]},
        }
        main.CALL_STATUS_MAP.clear()

        with (
            patch("main.resolve_runtime_agent", return_value=agent),
            patch("main.get_settings", return_value=settings),
            patch("main.read_users_data", return_value={"users": [{"id": "u1", "phone": "+911234567890"}]}),
            patch("main.update_user", return_value={"id": "u1"}),
            patch("main.persist_call_statuses"),
            patch("main.place_livekit_outbound_call", return_value=LiveKitOutboundResult("sip-id", 0.1)),
        ):
            response = asyncio.run(main.api_twilio_initiate(payload))

        self.assertEqual("answered", self._json(response)["status"])

        original = RuntimeError("sip failed")
        with (
            patch("main.resolve_runtime_agent", return_value=agent),
            patch("main.get_settings", return_value=settings),
            patch("main.read_users_data", return_value={"users": []}),
            patch("main.create_user_from_payload", return_value={"id": "u2"}),
            patch("main.persist_call_statuses"),
            patch("main.place_livekit_outbound_call", side_effect=LiveKitOutboundStepError("sip", original)),
        ):
            failed = asyncio.run(main.api_twilio_initiate(payload))

        self.assertEqual(502, failed.status_code)

    def test_call_status_and_recording_endpoints(self):
        settings = _settings()
        main.CALL_STATUS_MAP.clear()

        with (
            patch("main.load_persisted_call_statuses"),
            patch("main.get_settings", return_value=settings),
            patch("main.resolve_call_log_path") as log_path,
            patch("main.resolve_recording_path") as recording_path,
        ):
            log_path.return_value.exists.return_value = False
            recording_path.return_value.exists.return_value = False
            self.assertEqual(404, asyncio.run(main.api_twilio_call_status("missing")).status_code)

            main.CALL_STATUS_MAP["CA123"] = {"status": "completed", "agentId": "agent", "durationSeconds": 12}
            log_path.return_value.exists.return_value = True
            recording_path.return_value.exists.return_value = True
            body = self._json(asyncio.run(main.api_twilio_call_status("CA123")))
            self.assertTrue(body["isTerminal"])
            self.assertTrue(body["analysisReady"])
            self.assertTrue(body["recordingReady"])

        with patch("main.resolve_recording_path") as recording_path:
            recording_path.return_value.exists.return_value = False
            self.assertEqual(404, asyncio.run(main.api_twilio_recording("CA404")).status_code)

    def test_a1routes_status_call_status_recording_and_end(self):
        settings = _settings(
            livekit_url="wss://livekit.example",
            livekit_api_key="key",
            livekit_api_secret="secret",
        )

        class _Request:
            async def json(self):
                return {"callSid": "CA123", "status": "completed", "durationSeconds": "9"}

            async def body(self):
                return b""

        main.CALL_STATUS_MAP.clear()
        with (
            patch("main.load_persisted_call_statuses"),
            patch("main.persist_call_statuses"),
            patch("main.process_terminal_call_artifacts"),
            patch("main.asyncio.create_task") as create_task,
        ):
            response = asyncio.run(main.api_a1routes_status(_Request()))

        self.assertEqual(200, response.status_code)
        self.assertEqual("completed", main.CALL_STATUS_MAP["CA123"]["status"])
        self.assertEqual(9, main.CALL_STATUS_MAP["CA123"]["durationSeconds"])
        create_task.assert_called_once()

        with (
            patch("main.load_persisted_call_statuses"),
            patch("main.get_settings", return_value=settings),
            patch("main.resolve_call_log_path") as log_path,
            patch("main.resolve_recording_path") as recording_path,
        ):
            main.CALL_STATUS_MAP["CA123"] = {"status": "completed", "roomName": "room"}
            log_path.return_value.exists.return_value = True
            recording_path.return_value.exists.return_value = True
            body = self._json(main.build_a1routes_call_status_response("CA123"))

        self.assertEqual("a1routes", body["dialer"])
        self.assertTrue(body["recordingReady"])

        with patch("main.resolve_recording_path") as recording_path:
            recording_path.return_value.exists.return_value = False
            self.assertEqual(404, asyncio.run(main.api_a1routes_recording("CA404")).status_code)

        self.assertEqual(400, asyncio.run(main.api_a1routes_end(main.EndCallRequest())).status_code)
        with (
            patch("main.get_settings", return_value=settings),
            patch("main.load_persisted_call_statuses"),
        ):
            main.CALL_STATUS_MAP.clear()
            self.assertEqual(404, asyncio.run(main.api_a1routes_end(main.EndCallRequest(callSid="CA404"))).status_code)

    def test_twilio_status_and_end_paths(self):
        class _Request:
            async def body(self):
                return b"CallSid=CA123&CallStatus=completed&CallDuration=7"

        main.CALL_STATUS_MAP.clear()
        main.CALL_STATUS_MAP["CA123"] = {"status": "in-progress"}
        created_tasks = []

        def _capture_task(coro):
            created_tasks.append(coro)
            coro.close()
            return Mock()

        with (
            patch("main.persist_call_statuses"),
            patch("main.read_call_log", return_value={"callSid": "CA123"}),
            patch("main.write_call_log") as write_log,
            patch("main.resolve_recording_path") as recording_path,
            patch("main.load_or_generate_analysis"),
            patch("main.process_terminal_call_artifacts"),
            patch("main.asyncio.create_task", side_effect=_capture_task),
        ):
            recording_path.return_value.exists.return_value = True
            response = asyncio.run(main.api_twilio_status(_Request()))

        self.assertEqual(200, response.status_code)
        self.assertEqual(7, main.CALL_STATUS_MAP["CA123"]["durationSeconds"])
        write_log.assert_called()

        self.assertEqual(400, asyncio.run(main.api_twilio_end(main.EndCallRequest())).status_code)

        call = Mock(sid="CA123", status="completed")
        client = Mock()
        client.calls.return_value.update.return_value = call
        with (
            patch("main.get_settings", return_value=_settings()),
            patch("main.load_persisted_call_statuses"),
            patch("main.Client", return_value=client),
        ):
            body = self._json(asyncio.run(main.api_twilio_end(main.EndCallRequest(callSid="CA123"))))

        self.assertTrue(body["success"])
        client.calls.assert_called_once_with("CA123")

    def test_analysis_endpoints(self):
        settings = _settings()
        analysis = {"metadata": {"recordingUrl": "/recording"}, "summary": {"ok": True}}

        self.assertEqual(400, asyncio.run(main.api_analysis_analyze(main.AnalyzeCallRequest())).status_code)
        with patch("main.get_classification_type", return_value=None), patch("main.load_analysis_types", return_value=[{"id": "general"}]):
            self.assertEqual(
                400,
                asyncio.run(main.api_analysis_analyze(main.AnalyzeCallRequest(callSid="CA123", classificationId="bad"))).status_code,
            )
            self.assertEqual(400, asyncio.run(main.api_analysis_call_detail("CA123", classificationId="bad")).status_code)
            self.assertEqual(400, asyncio.run(main.api_analysis_overview(classificationId="bad")).status_code)

        with (
            patch("main.load_or_generate_analysis", return_value=None),
        ):
            self.assertEqual(404, asyncio.run(main.api_analysis_analyze(main.AnalyzeCallRequest(callSid="CA123"))).status_code)
            self.assertEqual(404, asyncio.run(main.api_analysis_call_detail("CA123")).status_code)

        with (
            patch("main.load_or_generate_analysis", return_value=analysis.copy()),
            patch("main.get_settings", return_value=settings),
        ):
            body = self._json(asyncio.run(main.api_analysis_analyze(main.AnalyzeCallRequest(callSid="CA123"))))
            self.assertEqual("https://voice.example/api/twilio/recording/CA123", body["metadata"]["recordingUrl"])

        with (
            patch("main.load_analysis_types", return_value=[{"id": "general", "name": "General", "description": "Desc"}]),
            patch("main.list_call_summaries", return_value={"calls": []}),
            patch("main.build_overview", return_value={"total": 0}),
            patch("main.get_settings", return_value=settings),
        ):
            self.assertEqual(1, self._json(asyncio.run(main.api_analysis_types()))["total"])
            self.assertEqual({"calls": []}, self._json(asyncio.run(main.api_analysis_calls(limit=999))))
            self.assertEqual({"total": 0}, self._json(asyncio.run(main.api_analysis_overview())))

    def test_outbound_call_twilio_and_livekit_paths(self):
        payload = main.OutboundCallRequest(name="Avnish", phone_number="+911234567890", agent_name="agent")
        agent = {"id": "agent", "name": "Agent", "personaName": "Mira", "companyName": "Feat"}

        call = Mock(sid="CA123", status="queued")
        client = Mock()
        client.calls.create.return_value = call
        with (
            patch("main.get_settings", return_value=_settings()),
            patch("main.resolve_runtime_agent", return_value=agent),
            patch("main.Client", return_value=client),
        ):
            response = asyncio.run(main.outbound_call(payload))

        self.assertEqual("CA123", self._json(response)["call_sid"])

        livekit_settings = _settings(
            dialer_provider="livekit",
            livekit_url="wss://livekit.example",
            livekit_api_key="key",
            livekit_api_secret="secret",
            livekit_outbound_trunk_id="trunk",
            livekit_from_number="+912212345678",
        )
        with (
            patch("main.get_settings", return_value=livekit_settings),
            patch("main.resolve_runtime_agent", return_value=agent),
            patch("main.persist_call_statuses"),
            patch("main.place_livekit_outbound_call", return_value=LiveKitOutboundResult("sip-id", 0.1)),
        ):
            response = asyncio.run(main.outbound_call(payload))

        self.assertEqual("livekit", self._json(response)["dialer"])

    def test_disaster_json_parsing_and_merge_helpers(self):
        fenced = """```json
        {incident_type: "flooding", severity: "high", caller_name: "Avnish", caller_phone: "+911234567890",
        injuries_reported: true, trapped_people_reported: false, people_at_risk_count: 2,
        location: {full_address: "Dadar", landmark: "station", locality: "Dadar", ward: "G North", ward_confidence: "high", pincode: "400028",},
        services_alerted: ["fire_101", "bad_service"], summary_short: "water logging", dispatcher_notes: ["send team", ""],}
        ```"""

        parsed, mode, repaired = main._parse_disaster_dispatch_llm_json(fenced)
        self.assertIn(mode, {"json_repair", "python_literal_repair"})
        self.assertTrue(repaired)
        self.assertEqual("flooding", parsed["incident_type"])

        base = {
            "incident_type": "other",
            "severity": "low",
            "location": {"ward_confidence": "low"},
            "services_alerted": [],
        }
        merged = main._merge_disaster_dispatch_llm_result(base, parsed)

        self.assertEqual("flooding", merged["incident_type"])
        self.assertIn(merged["severity"], {"high", "routine"})
        self.assertEqual("+911234567890", merged["caller_phone"])
        self.assertEqual("+911234567890", merged["sms_target"])
        self.assertEqual(["fire_101"], merged["services_alerted"])
        self.assertIn("dispatch_extraction", main._attach_disaster_dispatch_extraction(merged, method="test", llm_attempted=False, llm_succeeded=False))
        self.assertIn("CALLER", main._render_disaster_dispatch_transcript([{"speaker": "caller", "language": "hi-IN", "text": "help"}]))
        self.assertIsNotNone(main._llm_json_preview(fenced, limit=20))

    def test_refine_disaster_dispatch_payload_no_transcript_uses_fallback(self):
        result = asyncio.run(
            main.refine_disaster_dispatch_payload_with_llm(
                settings=_settings(),
                dispatch_payload={"incident_type": "other", "severity": "low", "location": {}},
                record={"dialogue": []},
            )
        )

        self.assertEqual("fallback", result["dispatch_extraction"]["method"])
        self.assertFalse(result["dispatch_extraction"]["llm_attempted"])

    def test_shared_session_silero_model_validation_and_state_resets(self):
        class _Session:
            def run(self, _unused, inputs):
                batch = inputs["input"].shape[0]
                return np.ones((batch, 1), dtype="float32"), inputs["state"]

        model = main.SharedSessionSileroOnnxModel(_Session())

        out = model(np.zeros(256, dtype="float32"), 8000)
        self.assertEqual((1, 1), out.shape)

        out = model(np.zeros((2, 256), dtype="float32"), 8000)
        self.assertEqual((2, 1), out.shape)

        with self.assertRaises(ValueError):
            model(np.zeros((1, 1, 256), dtype="float32"), 8000)
        with self.assertRaises(ValueError):
            model(np.zeros(256, dtype="float32"), 12345)
        with self.assertRaises(ValueError):
            model(np.zeros(10, dtype="float32"), 8000)
        with self.assertRaises(ValueError):
            model(np.zeros(128, dtype="float32"), 8000)

    def test_prewarmed_vad_analyzer_paths(self):
        class _Session:
            def run(self, _unused, inputs):
                return np.array([[0.75]], dtype="float32"), inputs["state"]

        analyzer = main.PrewarmedSileroVADAnalyzer(session=_Session(), sample_rate=8000)
        analyzer.set_sample_rate(8000)
        self.assertEqual(256, analyzer.num_frames_required())
        self.assertGreater(analyzer.voice_confidence(np.zeros(256, dtype=np.int16).tobytes()), 0)

        with self.assertRaises(ValueError):
            analyzer.set_sample_rate(44100)

        class _BadSession:
            def run(self, _unused, inputs):
                raise RuntimeError("bad")

        bad = main.PrewarmedSileroVADAnalyzer(session=_BadSession(), sample_rate=8000)
        bad.set_sample_rate(8000)
        self.assertEqual(0, bad.voice_confidence(np.zeros(256, dtype=np.int16).tobytes()))
