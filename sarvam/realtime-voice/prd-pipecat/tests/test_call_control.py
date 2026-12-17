import unittest
from unittest.mock import Mock, patch

from agent_catalog import CALL_END_GUIDANCE, build_agent_system_prompt, load_prd_agents
from call_control import (
    AssistantEndCallTagProcessor,
    CallEndAfterSpeechProcessor,
    PendingCallEndState,
    _extract_end_call_markers,
    _split_safe_text,
)
from compat_store import CALL_STATUS_MAP
from loguru import logger
from pipecat.frames.frames import (
    BotStoppedSpeakingFrame,
    LLMFullResponseEndFrame,
    LLMTextFrame,
    UserStartedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection


logger.disable("call_control")


def _stream_visible_text(chunks: list[str]) -> tuple[str, str | None]:
    state = PendingCallEndState()
    pending_fragment = ""
    visible_parts: list[str] = []

    for chunk in chunks:
        combined = _extract_end_call_markers(f"{pending_fragment}{chunk}", state)
        safe_text, pending_fragment = _split_safe_text(combined)
        if safe_text:
            visible_parts.append(safe_text)

    remaining = _extract_end_call_markers(pending_fragment, state).strip()
    if remaining:
        visible_parts.append(remaining)

    return "".join(visible_parts), state.reason


class CallControlTests(unittest.TestCase):
    def test_pending_call_end_state_cancel_and_take_clear_reason(self):
        state = PendingCallEndState()

        state.request("issue_resolved")

        self.assertTrue(state.has_pending)
        self.assertEqual("issue_resolved", state.cancel())
        self.assertFalse(state.has_pending)
        self.assertIsNone(state.take())

    def test_split_safe_text_holds_partial_marker_fragment(self):
        safe_text, pending_fragment = _split_safe_text("Done. [[END")

        self.assertEqual("Done. ", safe_text)
        self.assertEqual("[[END", pending_fragment)

    def test_end_call_guidance_is_appended_for_every_runtime_agent(self):
        agents = load_prd_agents()

        self.assertGreater(len(agents), 0)
        for agent in agents:
            with self.subTest(agent_id=agent.get("id")):
                prompt = build_agent_system_prompt(
                    agent=agent,
                    customer_context={},
                    language_code=agent.get("preferredLanguage") or "hi-IN",
                    fallback_system_prompt="fallback prompt",
                )

                self.assertIn(CALL_END_GUIDANCE, prompt)

    def test_streamed_end_call_marker_never_leaks_to_visible_text(self):
        response = "Thank you, I have noted it. [[END_CALL:callback_scheduled]]"
        expected_visible_text = "Thank you, I have noted it. "

        for split_at in range(1, len(response)):
            with self.subTest(split_at=split_at):
                visible_text, reason = _stream_visible_text(
                    [response[:split_at], response[split_at:]]
                )

                self.assertEqual(expected_visible_text, visible_text)
                self.assertEqual("callback_scheduled", reason)

    def test_lowercase_streamed_end_call_marker_is_supported(self):
        visible_text, reason = _stream_visible_text(
            ["Done. [[end", "_call:issue", "_resolved]]"]
        )

        self.assertEqual("Done. ", visible_text)
        self.assertEqual("issue_resolved", reason)

    def test_malformed_end_call_marker_is_stripped_but_not_executed(self):
        visible_text, reason = _stream_visible_text(
            ["Bye. [[END", "_CALL:not-a-valid-reason]]"]
        )

        self.assertEqual("Bye. ", visible_text)
        self.assertIsNone(reason)

    def test_assistant_tag_processor_passes_upstream_frames_through(self):
        async def _run():
            state = PendingCallEndState()
            processor = AssistantEndCallTagProcessor(state=state)
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append((frame, direction))

            processor.push_frame = _capture
            frame = LLMTextFrame("hello")

            await processor.process_frame(frame, FrameDirection.UPSTREAM)

            return pushed

        pushed = __import__("asyncio").run(_run())

        self.assertEqual(1, len(pushed))
        self.assertIsInstance(pushed[0][0], LLMTextFrame)
        self.assertEqual(FrameDirection.UPSTREAM, pushed[0][1])

    def test_assistant_tag_processor_passes_non_text_downstream_frames_through(self):
        async def _run():
            state = PendingCallEndState()
            processor = AssistantEndCallTagProcessor(state=state)
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append((frame, direction))

            processor.push_frame = _capture
            frame = BotStoppedSpeakingFrame()

            await processor.process_frame(frame, FrameDirection.DOWNSTREAM)

            return pushed

        pushed = __import__("asyncio").run(_run())

        self.assertEqual(1, len(pushed))
        self.assertIsInstance(pushed[0][0], BotStoppedSpeakingFrame)
        self.assertEqual(FrameDirection.DOWNSTREAM, pushed[0][1])

    def test_assistant_tag_processor_flushes_safe_pending_text_on_response_end(self):
        async def _run():
            state = PendingCallEndState()
            processor = AssistantEndCallTagProcessor(state=state)
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append(frame)

            processor.push_frame = _capture
            await processor.process_frame(LLMTextFrame("Okay [[EN"), FrameDirection.DOWNSTREAM)
            await processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
            return pushed, state

        pushed, state = __import__("asyncio").run(_run())

        self.assertEqual("Okay ", pushed[0].text)
        self.assertIsInstance(pushed[-1], LLMFullResponseEndFrame)
        self.assertFalse(state.has_pending)

    def test_assistant_tag_processor_flushes_non_marker_pending_text(self):
        async def _run():
            state = PendingCallEndState()
            processor = AssistantEndCallTagProcessor(state=state)
            processor._pending_fragment = "tail"
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append(frame)

            processor.push_frame = _capture
            await processor.process_frame(LLMFullResponseEndFrame(), FrameDirection.DOWNSTREAM)
            return pushed

        pushed = __import__("asyncio").run(_run())

        self.assertEqual("tail", pushed[0].text)
        self.assertIsInstance(pushed[-1], LLMFullResponseEndFrame)

    def test_call_end_processor_cancels_pending_end_when_user_interrupts(self):
        async def _run():
            state = PendingCallEndState("issue_resolved")
            processor = CallEndAfterSpeechProcessor(
                state=state,
                call_sid="CA123",
                twilio_account_sid="AC123",
                twilio_auth_token="auth",
            )
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append(frame)

            processor.push_frame = _capture
            await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            return pushed, state

        pushed, state = __import__("asyncio").run(_run())

        self.assertEqual(1, len(pushed))
        self.assertFalse(state.has_pending)

    def test_call_end_processor_completes_after_bot_speech(self):
        async def _run():
            state = PendingCallEndState("issue_resolved")
            processor = CallEndAfterSpeechProcessor(
                state=state,
                call_sid="CA123",
                twilio_account_sid="AC123",
                twilio_auth_token="auth",
            )
            pushed = []

            async def _capture(frame, direction=FrameDirection.DOWNSTREAM):
                pushed.append(frame)

            processor.push_frame = _capture

            async def _end_call(reason):
                state.request(f"ended:{reason}")

            processor._end_call = _end_call
            await processor.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await processor._end_call_task
            return pushed, state

        pushed, state = __import__("asyncio").run(_run())

        self.assertEqual(1, len(pushed))
        self.assertEqual("ended:issue_resolved", state.reason)

    def test_end_call_updates_call_status_map(self):
        async def _run():
            state = PendingCallEndState()
            processor = CallEndAfterSpeechProcessor(
                state=state,
                call_sid="CA123",
                twilio_account_sid="AC123",
                twilio_auth_token="auth",
            )
            call = Mock(status="completed")
            processor._complete_call = Mock(return_value=call)
            CALL_STATUS_MAP.clear()

            with patch("call_control.persist_call_statuses") as persist:
                await processor._end_call("issue_resolved")

            return persist

        persist = __import__("asyncio").run(_run())

        self.assertEqual("completed", CALL_STATUS_MAP["CA123"]["status"])
        self.assertEqual("issue_resolved", CALL_STATUS_MAP["CA123"]["endReason"])
        persist.assert_called_once_with()

    def test_end_call_logs_and_swallows_completion_errors(self):
        async def _run():
            processor = CallEndAfterSpeechProcessor(
                state=PendingCallEndState(),
                call_sid="CA123",
                twilio_account_sid="AC123",
                twilio_auth_token="auth",
            )
            processor._complete_call = Mock(side_effect=RuntimeError("twilio down"))

            await processor._end_call("issue_resolved")

        __import__("asyncio").run(_run())

    def test_complete_call_uses_twilio_client(self):
        processor = CallEndAfterSpeechProcessor(
            state=PendingCallEndState(),
            call_sid="CA123",
            twilio_account_sid="AC123",
            twilio_auth_token="auth",
        )
        client = Mock()
        call_resource = Mock()
        client.calls.return_value = call_resource

        with patch("call_control.Client", return_value=client) as client_cls:
            result = processor._complete_call()

        client_cls.assert_called_once_with("AC123", "auth")
        client.calls.assert_called_once_with("CA123")
        call_resource.update.assert_called_once_with(status="completed")
        self.assertIs(result, call_resource.update.return_value)

    def test_streamed_transfer_marker_never_leaks_to_visible_text(self):
        state = PendingCallEndState()
        response = "Connecting you to our agent now. [[TRANSFER_CALL:7977937805]]"
        combined = _extract_end_call_markers(response, state)
        safe_text, pending = _split_safe_text(combined)
        self.assertEqual("Connecting you to our agent now. ", safe_text)
        self.assertEqual("7977937805", state.transfer_number)
        self.assertTrue(state.has_pending_transfer)

    def test_prudent_call_control_processor_sends_exit_with_agent_no(self):
        import json
        from call_control import PrudentCallControlAfterSpeechProcessor
        from prudent_streaming import PrudentStreamingFrameSerializer

        state = PendingCallEndState()
        state.request_transfer("7977937805")

        sent_messages = []
        class _MockWs:
            async def send_text(self, text):
                sent_messages.append(json.loads(text))
            async def close(self, code=1000):
                pass

        mock_ws = _MockWs()
        serializer = PrudentStreamingFrameSerializer(room_id="ROOM_123", call_id="CALL_456")
        processor = PrudentCallControlAfterSpeechProcessor(
            state=state,
            call_sid="CALL_456",
            stream_sid="ROOM_123",
            websocket=mock_ws,
            serializer=serializer,
            default_agent_number="7977937805",
        )

        async def _run():
            await processor.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            if processor._action_task:
                await processor._action_task

        __import__("asyncio").run(_run())

        self.assertEqual(len(sent_messages), 1)
        self.assertEqual(sent_messages[0]["event"], "exit")
        self.assertEqual(sent_messages[0]["room_id"], "ROOM_123")
        self.assertEqual(sent_messages[0]["exit"]["parameters"]["agent_no"], "7977937805")
        self.assertEqual(CALL_STATUS_MAP["CALL_456"]["status"], "transferred")
        self.assertEqual(CALL_STATUS_MAP["CALL_456"]["transferNumber"], "7977937805")


if __name__ == "__main__":
    unittest.main()
