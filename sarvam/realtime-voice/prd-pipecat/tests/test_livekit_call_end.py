import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from call_capture import CallRecorder, CallerFloorState
from call_control import PendingCallEndState
from livekit_agent import (
    AssistantResponseGateProcessor,
    BotSpeechGateProcessor,
    CallerAwareSpeechTimeoutUserTurnStopStrategy,
    LiveKitCallEndAfterSpeechProcessor,
    OutputAudioDrainMarkerProcessor,
    OutputAudioDrainState,
    _enum_name,
    _participant_network_fields,
)
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    InterruptionFrame,
    LLMFullResponseEndFrame,
    LLMFullResponseStartFrame,
    LLMTextFrame,
    OutputAudioRawFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection


def _recorder() -> CallRecorder:
    recorder = CallRecorder(
        call_sid="VL-test",
        agent_id="agent",
        user_id="user",
        agent_name="Agent",
        user_name="Caller",
        language="hi-IN",
        customer_context={},
    )
    recorder._relative_ms = lambda: 0
    return recorder


class LiveKitCallEndTests(unittest.TestCase):
    def test_network_diagnostic_helpers_are_readable(self):
        participant = SimpleNamespace(identity="caller-123", name="Avnish", kind=3)

        self.assertEqual("unknown", _enum_name(None, None))
        self.assertEqual("7", _enum_name(None, 7))
        self.assertEqual(
            {
                "participantIdentity": "caller-123",
                "participantName": "Avnish",
                "participantRole": "caller",
                "participantKind": "PARTICIPANT_KIND_SIP",
            },
            _participant_network_fields(participant, caller_identity="caller-123"),
        )

    def test_end_call_waits_for_configured_audio_drain(self):
        async def _run():
            with patch.dict("os.environ", {"LIVEKIT_END_CALL_DRAIN_SECONDS": "0.25"}):
                processor = LiveKitCallEndAfterSpeechProcessor(
                    state=object(),
                    call_sid="VL123",
                    room_name="room-123",
                    caller_identity="caller-123",
                )

            calls = []

            async def _sleep(seconds):
                calls.append(("sleep", seconds))

            class _Room:
                async def remove_participant(self, request):
                    calls.append(("remove", request.room, request.identity))

            class _LiveKitAPI:
                def __init__(self, **kwargs):
                    self.room = _Room()

                async def aclose(self):
                    calls.append(("close",))

            with (
                patch("livekit_agent.asyncio.sleep", _sleep),
                patch("livekit.api.LiveKitAPI", _LiveKitAPI),
                patch("livekit_agent._require_env", return_value="x"),
                patch("livekit_agent.persist_call_statuses"),
            ):
                await processor._end_call("issue_resolved")

            return calls

        calls = asyncio.run(_run())

        self.assertEqual(("sleep", 0.25), calls[0])
        self.assertEqual(("remove", "room-123", "caller-123"), calls[1])

    def test_end_call_waits_for_tts_stop_not_bot_stop(self):
        async def _run():
            state = PendingCallEndState("issue_resolved")
            processor = LiveKitCallEndAfterSpeechProcessor(
                state=state,
                call_sid="VL123",
                room_name="room-123",
                caller_identity="caller-123",
            )
            processor._end_call = AsyncMock()
            processor.push_frame = AsyncMock()

            await processor.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await asyncio.sleep(0)
            bot_stop_calls = processor._end_call.await_count

            await processor.process_frame(TTSStoppedFrame(), FrameDirection.DOWNSTREAM)
            await asyncio.sleep(0)
            return bot_stop_calls, processor._end_call.await_count

        bot_stop_calls, final_calls = asyncio.run(_run())
        self.assertEqual(0, bot_stop_calls)
        self.assertEqual(1, final_calls)

    def test_output_audio_marker_updates_drain_state(self):
        async def _run():
            clock = {"now": 10.0}
            drain_state = OutputAudioDrainState(clock=lambda: clock["now"])
            processor = OutputAudioDrainMarkerProcessor(drain_state=drain_state)
            processor.push_frame = AsyncMock()

            await processor.process_frame(
                OutputAudioRawFrame(b"\x01\x00\x02\x00", 16000, 1),
                FrameDirection.DOWNSTREAM,
            )
            clock["now"] = 10.25
            return drain_state.seconds_since_output()

        self.assertEqual(0.25, asyncio.run(_run()))

    def test_assistant_response_gate_discards_llm_text_when_caller_owns_floor(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.note_user_started()
            recorder = _recorder()
            processor = AssistantResponseGateProcessor(floor_state=floor, recorder=recorder)
            pushed = []
            processor.push_frame = AsyncMock(side_effect=lambda frame, direction=FrameDirection.DOWNSTREAM: pushed.append(frame))

            await processor.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMTextFrame("bot should wait"), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
            return pushed, recorder

        pushed, recorder = asyncio.run(_run())

        self.assertEqual([], pushed)
        self.assertTrue(
            any(entry.get("event") == "bot_response_discarded" for entry in recorder._clean_log)
        )

    def test_assistant_response_gate_allows_after_turn_release(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.note_user_stopped()
            floor.note_transcript("hello")
            floor.mark_turn_released("complete_fast_path")
            recorder = _recorder()
            processor = AssistantResponseGateProcessor(floor_state=floor, recorder=recorder)
            pushed = []
            processor.push_frame = AsyncMock(side_effect=lambda frame, direction=FrameDirection.DOWNSTREAM: pushed.append(frame))

            await processor.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMTextFrame("bot may answer"), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
            return pushed, recorder

        pushed, recorder = asyncio.run(_run())

        self.assertIsInstance(pushed[0], LLMFullResponseStartFrame)
        self.assertIsInstance(pushed[1], LLMTextFrame)
        self.assertIsInstance(pushed[2], LLMFullResponseEndFrame)
        self.assertFalse(any(entry.get("event") == "bot_response_discarded" for entry in recorder._clean_log))

    def test_assistant_response_gate_interrupts_when_caller_barges_in_during_llm(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            recorder = _recorder()
            processor = AssistantResponseGateProcessor(floor_state=floor, recorder=recorder)
            pushed = []
            processor.push_frame = AsyncMock(side_effect=lambda frame, direction=FrameDirection.DOWNSTREAM: pushed.append(frame))

            await processor.process_frame(LLMFullResponseStartFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMTextFrame("first part"), FrameDirection.DOWNSTREAM)
            floor.note_user_started()
            await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMTextFrame("late part"), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
            return pushed, recorder

        pushed, recorder = asyncio.run(_run())

        self.assertIsInstance(pushed[0], LLMFullResponseStartFrame)
        self.assertIsInstance(pushed[1], LLMTextFrame)
        self.assertIsInstance(pushed[2], InterruptionFrame)
        self.assertIsInstance(pushed[3], UserStartedSpeakingFrame)
        self.assertIsInstance(pushed[-1], LLMFullResponseEndFrame)
        self.assertFalse(any(isinstance(frame, LLMTextFrame) and frame.text == "late part" for frame in pushed))
        self.assertTrue(any(entry.get("event") == "bot_response_discarded" for entry in recorder._clean_log))

    def test_bot_speech_gate_blocks_tts_audio_when_caller_resumes(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            recorder = _recorder()
            processor = BotSpeechGateProcessor(floor_state=floor, recorder=recorder)
            pushed = []
            processor.push_frame = AsyncMock(side_effect=lambda frame, direction=FrameDirection.DOWNSTREAM: pushed.append(frame))

            await processor.process_frame(TTSStartedFrame(), FrameDirection.DOWNSTREAM)
            floor.note_user_started()
            await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(TTSAudioRawFrame(b"\x01\x00\x02\x00", 8000, 1), FrameDirection.DOWNSTREAM)
            await processor.process_frame(TTSStoppedFrame(), FrameDirection.DOWNSTREAM)
            return pushed, recorder

        pushed, recorder = asyncio.run(_run())

        self.assertIsInstance(pushed[0], TTSStartedFrame)
        self.assertIsInstance(pushed[1], InterruptionFrame)
        self.assertIsInstance(pushed[2], UserStartedSpeakingFrame)
        self.assertIsInstance(pushed[-1], TTSStoppedFrame)
        self.assertFalse(any(isinstance(frame, TTSAudioRawFrame) for frame in pushed))
        self.assertTrue(any(entry.get("event") == "bot_audio_blocked" for entry in recorder._clean_log))

    def test_bot_speech_gate_allows_opening_while_input_locked(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.lock_opening()
            recorder = _recorder()
            processor = BotSpeechGateProcessor(floor_state=floor, recorder=recorder)
            pushed = []
            processor.push_frame = AsyncMock(side_effect=lambda frame, direction=FrameDirection.DOWNSTREAM: pushed.append(frame))

            await processor.process_frame(TTSStartedFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(TTSAudioRawFrame(b"\x01\x00\x02\x00", 8000, 1), FrameDirection.DOWNSTREAM)
            await processor.process_frame(TTSStoppedFrame(), FrameDirection.DOWNSTREAM)
            return pushed, recorder, floor

        pushed, recorder, floor = asyncio.run(_run())

        self.assertIsInstance(pushed[0], TTSStartedFrame)
        self.assertIsInstance(pushed[1], TTSAudioRawFrame)
        self.assertIsInstance(pushed[2], TTSStoppedFrame)
        self.assertFalse(floor.caller_owns_floor())
        self.assertTrue(floor.snapshot().get("inputBlocked"))
        self.assertFalse(any(entry.get("event") == "bot_audio_blocked" for entry in recorder._clean_log))

    def test_turn_stop_strategy_defers_until_caller_floor_is_clear(self):
        async def _run():
            clock = {"now": 1000}
            floor = CallerFloorState(hold_ms=500)
            floor._now_ms = lambda: clock["now"]
            floor.note_user_started()
            recorder = _recorder()
            strategy = CallerAwareSpeechTimeoutUserTurnStopStrategy(
                floor_state=floor,
                recorder=recorder,
                user_speech_timeout=0.1,
            )
            strategy._text = "caller is still talking"
            strategy._vad_user_speaking = False
            strategy.trigger_user_turn_stopped = AsyncMock()

            class _TaskManager:
                def create_task(self, coro, name):
                    coro.close()
                    return object()

            strategy._task_manager = _TaskManager()
            await strategy._maybe_trigger_user_turn_stopped()
            deferred = strategy.trigger_user_turn_stopped.await_count

            floor.note_user_stopped()
            clock["now"] += 501
            strategy._timeout_task = None
            await strategy._maybe_trigger_user_turn_stopped()
            return deferred, strategy.trigger_user_turn_stopped.await_count, recorder

        deferred, final_count, recorder = asyncio.run(_run())

        self.assertEqual(0, deferred)
        self.assertEqual(1, final_count)
        self.assertTrue(any(entry.get("event") == "turn_stop_deferred" for entry in recorder._clean_log))
        self.assertTrue(any(entry.get("event") == "turn_stop_allowed" for entry in recorder._clean_log))

    def test_turn_stop_strategy_fast_allows_complete_sarvam_transcript(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.note_user_stopped()
            recorder = _recorder()
            strategy = CallerAwareSpeechTimeoutUserTurnStopStrategy(
                floor_state=floor,
                recorder=recorder,
                user_speech_timeout=0.8,
            )
            strategy._vad_user_speaking = False
            strategy._vad_stopped_time = 1.0
            strategy.trigger_user_turn_stopped = AsyncMock()

            await strategy._handle_transcription(
                TranscriptionFrame(
                    text="यहाँ पानी की पाइप टूट गई है",
                    user_id="caller",
                    timestamp="now",
                )
            )
            return strategy.trigger_user_turn_stopped.await_count, recorder

        count, recorder = asyncio.run(_run())

        self.assertEqual(1, count)
        self.assertTrue(
            any(
                entry.get("event") == "turn_stop_allowed"
                and entry.get("reason") == "complete_fast_path"
                and entry.get("turnReleased") is True
                and entry.get("callerOwnsFloor") is False
                for entry in recorder._clean_log
            )
        )

    def test_turn_stop_strategy_judges_caller_text_not_language_instruction(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.note_user_stopped()
            recorder = _recorder()
            strategy = CallerAwareSpeechTimeoutUserTurnStopStrategy(
                floor_state=floor,
                recorder=recorder,
                user_speech_timeout=0.1,
            )
            strategy._text = (
                "You MUST reply immediately in Marathi (mr-IN) from now on. "
                "Caller content: Hello"
            )
            strategy._transcript_finalized = True
            strategy._vad_user_speaking = False
            strategy.trigger_user_turn_stopped = AsyncMock()

            class _TaskManager:
                def create_task(self, coro, name):
                    coro.close()
                    return object()

            strategy._task_manager = _TaskManager()
            await strategy._maybe_trigger_user_turn_stopped()
            return strategy.trigger_user_turn_stopped.await_count, recorder

        count, recorder = asyncio.run(_run())

        self.assertEqual(0, count)
        self.assertTrue(
            any(
                entry.get("event") == "turn_stop_deferred"
                and entry.get("reason") == "turn_ambiguous"
                and entry.get("callerTextForTurn") == "Hello"
                and entry.get("turnWordCount") == 1
                for entry in recorder._clean_log
            )
        )

    def test_turn_stop_strategy_keeps_floor_for_hanging_connector(self):
        async def _run():
            floor = CallerFloorState(hold_ms=500)
            floor.note_user_stopped()
            recorder = _recorder()
            strategy = CallerAwareSpeechTimeoutUserTurnStopStrategy(
                floor_state=floor,
                recorder=recorder,
                user_speech_timeout=0.1,
            )
            strategy._text = "यहाँ पानी भर गया और"
            strategy._transcript_finalized = True
            strategy._vad_user_speaking = False
            strategy.trigger_user_turn_stopped = AsyncMock()

            class _TaskManager:
                def create_task(self, coro, name):
                    coro.close()
                    return object()

            strategy._task_manager = _TaskManager()
            await strategy._maybe_trigger_user_turn_stopped()
            return strategy.trigger_user_turn_stopped.await_count, recorder

        count, recorder = asyncio.run(_run())

        self.assertEqual(0, count)
        self.assertTrue(
            any(
                entry.get("event") == "turn_stop_deferred"
                and entry.get("turnCompletionReason") == "trailing_connector"
                for entry in recorder._clean_log
            )
        )

    def test_turn_stop_strategy_allows_short_fragment_after_ambiguous_hold(self):
        async def _run():
            floor = CallerFloorState(hold_ms=1000)
            floor.note_user_stopped()
            recorder = _recorder()
            strategy = CallerAwareSpeechTimeoutUserTurnStopStrategy(
                floor_state=floor,
                recorder=recorder,
                user_speech_timeout=0.1,
            )
            strategy._text = "दादर स्टेशन"
            strategy._transcript_finalized = True
            strategy._vad_user_speaking = False
            strategy.trigger_user_turn_stopped = AsyncMock()

            class _TaskManager:
                def create_task(self, coro, name):
                    coro.close()
                    return object()

            strategy._task_manager = _TaskManager()
            await strategy._maybe_trigger_user_turn_stopped()
            first_count = strategy.trigger_user_turn_stopped.await_count
            strategy._timeout_task = None
            await strategy._maybe_trigger_user_turn_stopped()
            return first_count, strategy.trigger_user_turn_stopped.await_count, recorder

        first_count, final_count, recorder = asyncio.run(_run())

        self.assertEqual(0, first_count)
        self.assertEqual(1, final_count)
        self.assertTrue(
            any(
                entry.get("event") == "turn_stop_deferred"
                and entry.get("reason") == "turn_ambiguous"
                for entry in recorder._clean_log
            )
        )
        self.assertTrue(
            any(
                entry.get("event") == "turn_stop_allowed"
                and entry.get("reason") == "ambiguous_hold_elapsed"
                for entry in recorder._clean_log
            )
        )


if __name__ == "__main__":
    unittest.main()
