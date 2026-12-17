import unittest
import wave
from array import array
from pathlib import Path
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import compat_store
import main
from agent_catalog import render_opening_line, resolve_speaker
from call_capture import CallRecorder, CallerFloorState, FrameDebugTraceProcessor
from pipecat.frames.frames import AudioRawFrame, LLMFullResponseEndFrame
from pipecat.processors.frame_processor import FrameDirection


class AgentCatalogPresentationTests(unittest.TestCase):
    def test_resolve_speaker_accepts_curated_bulbul_v3_speakers(self):
        agent = {"voicePack": {"speaker": "Priya"}}

        self.assertEqual(resolve_speaker(agent, "simran"), "priya")

    def test_resolve_speaker_falls_back_from_legacy_voice_ids(self):
        agent = {"voicePack": {"speaker": "Tarun"}}

        self.assertEqual(resolve_speaker(agent, "simran"), "simran")

    def test_bulbul_v4_speaker_mapping_and_detection(self):
        from agent_profiles import is_bulbul_v4, map_speaker_to_v4, is_supported_telephony_speaker
        self.assertTrue(is_bulbul_v4("bulbul:v4-flash"))
        self.assertTrue(is_bulbul_v4("bulbul:v4"))
        self.assertFalse(is_bulbul_v4("bulbul:v3"))
        self.assertEqual(map_speaker_to_v4("shubh"), "shubh_hi_customer")
        self.assertEqual(map_speaker_to_v4("priya"), "priya_hi_recovery")
        self.assertEqual(map_speaker_to_v4("shubh_enhi_ads"), "shubh_enhi_ads")
        self.assertTrue(is_supported_telephony_speaker("shubh_hi_customer"))
        self.assertTrue(is_supported_telephony_speaker("simran_enhi_customer"))

    def test_build_sarvam_tts_settings_v4_mapping(self):
        from types import SimpleNamespace
        call_options = SimpleNamespace(speaker="shubh", target_language_code="hi-IN")
        settings = SimpleNamespace(tts_model="bulbul:v4-flash")
        class _Signature:
            def __init__(self):
                self.parameters = {k: None for k in ("model", "voice", "language", "enable_preprocessing", "max_chunk_length", "min_buffer_size", "output_audio_codec", "output_audio_bitrate", "pace", "pitch", "loudness")}
        class _Settings:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
        with patch("main.SarvamTTSService.Settings", _Settings), patch("main.inspect.signature", return_value=_Signature()):
            tts_settings = main.build_sarvam_tts_settings(call_options, settings)
        self.assertEqual("shubh_hi_customer", tts_settings.kwargs["voice"])
        self.assertEqual(0.0, tts_settings.kwargs["pitch"])
        self.assertEqual(1.0, tts_settings.kwargs["loudness"])
        self.assertNotIn("temperature", tts_settings.kwargs)

    def test_render_opening_line_hindi_does_not_force_ji(self):
        agent = {
            "id": "ecommerce-support",
            "personaName": "Priya",
            "companyName": "ShopEasy",
        }

        opening = render_opening_line(
            agent,
            language_code="hi-IN",
            customer_context={"name": "Avnish", "company": "ShopEasy"},
        )

        self.assertIn("Avnish", opening)
        self.assertNotIn("\u091c\u0940", opening)

    def test_render_opening_line_hospital_stays_natural(self):
        agent = {
            "id": "candor-ivf-patient-coordination",
            "personaName": "Kavya",
            "companyName": "Candor IVF Center",
        }

        opening = render_opening_line(
            agent,
            language_code="en-IN",
            customer_context={"name": "Asha", "company": "Candor IVF Center"},
        )

        lowered = opening.lower()
        self.assertNotIn("hospital inquiry", lowered)
        self.assertNotIn("hospital enquiry", lowered)
        self.assertNotIn("next step for your", lowered)

    def test_render_opening_line_interview_stays_natural(self):
        agent = {
            "id": "interview-screening",
            "personaName": "Aditi",
            "companyName": "Feat Systems",
        }

        opening = render_opening_line(
            agent,
            language_code="en-IN",
            customer_context={"name": "Riya", "company": "Feat Systems"},
        )

        lowered = opening.lower()
        self.assertNotIn("first-round interview discussion", lowered)
        self.assertNotIn("interview process", lowered)
        self.assertTrue(
            any(
                phrase in lowered
                for phrase in (
                    "screening call",
                    "role you applied for",
                    "start with your current role",
                )
            )
        )


class CallRecorderTests(unittest.TestCase):
    def test_prd_runtime_recordings_are_written_inside_prd_data(self):
        recording_target = compat_store.recording_path("CA-test")
        self.assertTrue(recording_target.as_posix().endswith("/prd-pipecat/data/recordings/CA-test.wav"))

    def test_post_llm_processor_warns_on_empty_llm_response(self):
        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent-1",
            user_id="user-1",
            agent_name="Priya",
            user_name="Avnish",
            language="hi-IN",
            customer_context={},
        )
        recorder._relative_ms = lambda: 0
        processor = FrameDebugTraceProcessor(recorder=recorder, label="post_llm")
        processor.push_frame = AsyncMock()

        asyncio.run(processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM))

        self.assertTrue(
            any(entry.get("kind") == "CALL_WARN" and entry.get("type") == "empty_llm_response" for entry in recorder._clean_log)
        )

    def test_call_recorder_writes_stereo_conversation_mix(self):
        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent-1",
            user_id="user-1",
            agent_name="Priya",
            user_name="Avnish",
            language="hi-IN",
            customer_context={},
        )
        output_path = Path("tests") / "_tmp_call_recorder.wav"
        output_path.unlink(missing_ok=True)
        recorder.recording_target = output_path
        recorder._relative_ms = lambda: 0

        recorder.append_user_audio(
            AudioRawFrame(
                audio=array("h", [1000, -1000]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )
        recorder.append_agent_audio(
            AudioRawFrame(
                audio=array("h", [2000, -2000]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )

        try:
            self.assertTrue(recorder._save_recording())

            with wave.open(str(recorder.recording_target), "rb") as wav_file:
                self.assertEqual(wav_file.getnchannels(), 2)
                self.assertEqual(wav_file.getframerate(), 8000)
                samples = array("h")
                samples.frombytes(wav_file.readframes(4))

            self.assertEqual(samples.tolist(), [1000, 0, -1000, 0, 0, 2000, 0, -2000])
        finally:
            output_path.unlink(missing_ok=True)

    def test_call_recorder_keeps_bursty_agent_frames_sequential(self):
        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent-1",
            user_id="user-1",
            agent_name="Priya",
            user_name="Avnish",
            language="hi-IN",
            customer_context={},
        )
        output_path = Path("tests") / "_tmp_call_recorder_sequential.wav"
        output_path.unlink(missing_ok=True)
        recorder.recording_target = output_path
        recorder._relative_ms = lambda: 0

        recorder.append_agent_audio(
            AudioRawFrame(
                audio=array("h", [1000, -1000]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )
        recorder.append_agent_audio(
            AudioRawFrame(
                audio=array("h", [2000, -2000]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )

        try:
            self.assertTrue(recorder._save_recording())

            with wave.open(str(recorder.recording_target), "rb") as wav_file:
                self.assertEqual(wav_file.getnchannels(), 2)
                samples = array("h")
                samples.frombytes(wav_file.readframes(4))

            self.assertEqual(samples.tolist(), [0, 1000, 0, -1000, 0, 2000, 0, -2000])
        finally:
            output_path.unlink(missing_ok=True)

    def test_call_recorder_trims_leading_silence_from_saved_mix(self):
        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent-1",
            user_id="user-1",
            agent_name="Priya",
            user_name="Avnish",
            language="hi-IN",
            customer_context={},
        )
        output_path = Path("tests") / "_tmp_call_recorder_trimmed.wav"
        output_path.unlink(missing_ok=True)
        recorder.recording_target = output_path
        recorder._relative_ms = lambda: 0

        recorder.append_user_audio(
            AudioRawFrame(
                audio=array("h", [0, 0, 0, 0]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )
        recorder.append_agent_audio(
            AudioRawFrame(
                audio=array("h", [2000, -2000]).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )

        try:
            self.assertTrue(recorder._save_recording())

            with wave.open(str(recorder.recording_target), "rb") as wav_file:
                samples = array("h")
                samples.frombytes(wav_file.readframes(4))

            self.assertEqual(samples.tolist()[:4], [0, 2000, 0, -2000])
        finally:
            output_path.unlink(missing_ok=True)

    def test_call_recorder_tracks_agent_audio_duration(self):
        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent-1",
            user_id="user-1",
            agent_name="Priya",
            user_name="Avnish",
            language="hi-IN",
            customer_context={},
        )

        recorder.append_agent_audio(
            AudioRawFrame(
                audio=array("h", [100] * 8000).tobytes(),
                sample_rate=8000,
                num_channels=1,
            )
        )

        self.assertEqual(1000, recorder.agent_audio_duration_ms)

    def test_caller_floor_state_holds_floor_after_recent_speech(self):
        clock = {"now": 1000}
        floor = CallerFloorState(hold_ms=500)
        floor._now_ms = lambda: clock["now"]

        floor.note_user_started()
        self.assertTrue(floor.caller_owns_floor())

        floor.note_user_stopped()
        self.assertTrue(floor.caller_owns_floor())

        clock["now"] += 501
        self.assertFalse(floor.caller_owns_floor())


class DeferredStartSarvamTTSTests(unittest.IsolatedAsyncioTestCase):
    def _build_service(self):
        service = object.__new__(main.DeferredStartSarvamTTSService)
        service._connect_timeout_s = 0.05
        service._connect_retry_count = 2
        service._connect_retry_delay_s = 0.0
        service._connect_lock = asyncio.Lock()
        service._last_connect_error = None
        service._websocket = None
        service._health_recorder = None
        service._sarvam_tts_audio_chunks = 0
        service._disconnect = AsyncMock()
        service.push_error = AsyncMock()
        return service

    async def test_connect_retries_once_before_succeeding(self):
        service = self._build_service()
        attempts = 0

        async def fake_super_connect(self):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                self._last_connect_error = RuntimeError("timed out during opening handshake")
                self._websocket = None
                return
            self._websocket = SimpleNamespace(state=main.State.OPEN)

        with patch.object(main.SarvamTTSService, "_connect", new=fake_super_connect):
            await main.DeferredStartSarvamTTSService._connect(service)

        self.assertEqual(attempts, 2)
        self.assertEqual(service._disconnect.await_count, 1)
        service.push_error.assert_not_awaited()

    async def test_prepare_for_first_tts_returns_false_when_connect_never_succeeds(self):
        service = self._build_service()
        service._connect = AsyncMock(side_effect=RuntimeError("handshake timeout"))

        ready = await main.DeferredStartSarvamTTSService.prepare_for_first_tts(
            service,
            call_sid="CA-test",
        )

        self.assertFalse(ready)
        service._connect.assert_awaited_once()

    async def test_tts_diagnostics_log_send_flush_audio_and_errors(self):
        class _WebSocket:
            def __init__(self, messages):
                self.state = main.State.OPEN
                self.messages = messages
                self.sent = []

            async def send(self, message):
                self.sent.append(message)

            def __aiter__(self):
                self._iter = iter(self.messages)
                return self

            async def __anext__(self):
                try:
                    return next(self._iter)
                except StopIteration:
                    raise StopAsyncIteration

        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent",
            user_id="user",
            agent_name="Agent",
            user_name="User",
            language="hi-IN",
            customer_context={},
        )
        service = self._build_service()
        service._health_recorder = recorder
        service._sample_rate = 16000
        audio_payload = main.base64.b64encode(b"\x01\x00\x02\x00").decode("ascii")
        service._websocket = _WebSocket(
            [
                main.json.dumps({"type": "audio", "data": {"audio": audio_payload}}),
                main.json.dumps({"type": "error", "data": {"message": "provider down"}}),
            ]
        )
        service._get_websocket = lambda: service._websocket
        service.get_active_audio_context_id = lambda: "ctx-1"
        service.stop_ttfb_metrics = AsyncMock()
        service.append_to_audio_context = AsyncMock()

        await main.DeferredStartSarvamTTSService._send_text(service, "hello")
        await main.DeferredStartSarvamTTSService.flush_audio(service, context_id="ctx-1")
        await main.DeferredStartSarvamTTSService._receive_messages(service)

        events = [(entry.get("kind"), entry.get("stage") or entry.get("service")) for entry in recorder._clean_log]
        self.assertIn(("CALL_HEALTH", "sarvam_tts_send_text"), events)
        self.assertIn(("CALL_HEALTH", "sarvam_tts_flush"), events)
        self.assertIn(("CALL_HEALTH", "sarvam_tts_audio_chunk"), events)
        self.assertTrue(
            any(entry.get("kind") == "CALL_ERROR" and entry.get("stage") == "receive_error" for entry in recorder._clean_log)
        )

    async def test_tts_flush_error_is_logged(self):
        class _BrokenWebSocket:
            state = main.State.OPEN

            async def send(self, message):
                raise RuntimeError("flush failed")

        recorder = CallRecorder(
            call_sid="CA-test",
            agent_id="agent",
            user_id="user",
            agent_name="Agent",
            user_name="User",
            language="hi-IN",
            customer_context={},
        )
        service = self._build_service()
        service._health_recorder = recorder
        service._websocket = _BrokenWebSocket()

        await main.DeferredStartSarvamTTSService.flush_audio(service, context_id="ctx-1")

        self.assertTrue(
            any(entry.get("kind") == "CALL_ERROR" and entry.get("stage") == "flush" for entry in recorder._clean_log)
        )
        service.push_error.assert_awaited_once()
