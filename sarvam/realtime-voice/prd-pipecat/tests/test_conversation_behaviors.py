import unittest
from unittest.mock import patch

from conversation_controls import (
    BackchannelAwareMinWordsUserTurnStartStrategy,
    DynamicSarvamReplyLanguageProcessor,
    LanguageLockDetectorProcessor,
    LanguageLockState,
    ReplyLanguageInstructionProcessor,
    _infer_language_from_script,
    _normalize_language_code,
    build_audio_in_filter,
)
from conversation_lexicon import classify_transcription_intent
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    TranscriptionFrame,
    TTSSpeakFrame,
    TTSStoppedFrame,
    TTSUpdateSettingsFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection
from pipecat.turns.types import ProcessFrameResult


class ConversationLexiconTests(unittest.TestCase):
    def test_language_normalization_and_script_inference(self):
        self.assertEqual("hi-IN", _normalize_language_code("hi"))
        self.assertEqual("od-IN", _normalize_language_code("or"))
        self.assertIsNone(_normalize_language_code(""))
        self.assertEqual("gu-IN", _infer_language_from_script("\u0a85\u0aae\u0a26\u0abe\u0ab5\u0abe\u0aa6"))
        self.assertEqual("pa-IN", _infer_language_from_script("\u0a38\u0a24 \u0a38\u0a4d\u0a30\u0a40"))
        self.assertEqual("ur-IN", _infer_language_from_script("\u0627\u0633\u0644\u0627\u0645"))
        self.assertIsNone(_infer_language_from_script("plain english"))

    def test_build_audio_in_filter_off_unknown_and_import_failure(self):
        self.assertIsNone(build_audio_in_filter(None))
        self.assertIsNone(build_audio_in_filter("off"))
        self.assertIsNone(build_audio_in_filter("unknown"))

        with patch.dict("sys.modules", {"pipecat.audio.filters.rnnoise_filter": None}):
            self.assertIsNone(build_audio_in_filter("rnnoise"))

    def test_indic_acknowledgements_are_single_tokens_and_ignored(self):
        cases = (
            ("\u0939\u093e\u0901", ("\u0939\u093e\u0901",)),
            (
                "\u0905\u091a\u094d\u091b\u093e \u0905\u091a\u094d\u091b\u093e",
                ("\u0905\u091a\u094d\u091b\u093e", "\u0905\u091a\u094d\u091b\u093e"),
            ),
            (
                "\u0920\u0940\u0915 \u0939\u0948\u0964 \u0920\u0940\u0915 \u0939\u0948\u0964",
                ("\u0920\u0940\u0915", "\u0939\u0948", "\u0920\u0940\u0915", "\u0939\u0948"),
            ),
            ("\u0ab9\u0abe.", ("\u0ab9\u0abe",)),
            ("\u09b9\u09c1\u09ae", ("\u09b9\u09c1\u09ae",)),
            ("\u0cb9\u0ccd\u0c9e\u0cc2", ("\u0cb9\u0ccd\u0c9e\u0cc2",)),
        )

        for text, expected_tokens in cases:
            with self.subTest(text=text):
                intent = classify_transcription_intent(text)
                self.assertEqual(intent.tokens, expected_tokens)
                self.assertEqual(intent.category, "ignore")
                self.assertEqual(intent.meaningful_word_count, 0)

    def test_wait_is_not_a_single_word_hard_stop(self):
        intent = classify_transcription_intent("how much wait time is left")

        self.assertNotEqual(intent.category, "hard_stop")
        self.assertIn("wait", intent.tokens)

    def test_wait_wait_still_counts_as_hard_stop_phrase(self):
        intent = classify_transcription_intent("wait wait")

        self.assertEqual(intent.category, "hard_stop")
        self.assertEqual(intent.hard_stop_match, "wait wait")

    def test_devanagari_language_command_is_detected(self):
        intent = classify_transcription_intent("\u0939\u093f\u0902\u0926\u0940 \u092e\u0947\u0902 \u092c\u094b\u0932\u094b")

        self.assertEqual(intent.language_lock.action, "lock")
        self.assertEqual(intent.language_lock.target_language_code, "hi-IN")

    def test_rejected_language_before_requested_language_uses_requested_language(self):
        intent = classify_transcription_intent(
            "\u092e\u0941\u091d\u0947 \u092e\u0930\u093e\u0920\u0940 \u0906\u0924\u0940 \u0928\u0939\u0940\u0902 \u0939\u0948, "
            "\u0939\u093f\u0902\u0926\u0940 \u092e\u0947\u0902 \u092c\u093e\u0924 \u0915\u0930\u094b\u0917\u0947?"
        )

        self.assertEqual(intent.language_lock.action, "lock")
        self.assertEqual(intent.language_lock.target_language_code, "hi-IN")


class BackchannelStrategyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.strategy = BackchannelAwareMinWordsUserTurnStartStrategy(
            min_words=4,
            ignore_backchannels=True,
        )
        self.triggered = False
        self.reset = False

        async def _trigger_user_turn_started():
            self.triggered = True

        async def _trigger_reset_aggregation():
            self.reset = True

        self.strategy.trigger_user_turn_started = _trigger_user_turn_started
        self.strategy.trigger_reset_aggregation = _trigger_reset_aggregation

    async def test_low_signal_acknowledgement_is_ignored_while_bot_speaking(self):
        self.strategy._bot_speaking = True
        frame = TranscriptionFrame(
            text="\u0905\u091a\u094d\u091b\u093e \u0905\u091a\u094d\u091b\u093e",
            user_id="user",
            timestamp="now",
        )

        result = await self.strategy._handle_transcription(frame)

        self.assertEqual(result, ProcessFrameResult.CONTINUE)
        self.assertFalse(self.triggered)
        self.assertTrue(self.reset)

    async def test_meaningful_single_word_reply_interrupts_while_bot_speaking(self):
        self.strategy._bot_speaking = True
        frame = TranscriptionFrame(text="cancel", user_id="user", timestamp="now")

        result = await self.strategy._handle_transcription(frame)

        self.assertEqual(result, ProcessFrameResult.STOP)
        self.assertTrue(self.triggered)
        self.assertFalse(self.reset)

    async def test_noncommittal_hmm_is_ignored_once_bot_is_silent(self):
        self.strategy._bot_speaking = False
        frame = TranscriptionFrame(text="Hmm.", user_id="user", timestamp="now")

        result = await self.strategy._handle_transcription(frame)

        self.assertEqual(result, ProcessFrameResult.CONTINUE)
        self.assertFalse(self.triggered)
        self.assertTrue(self.reset)

    async def test_greeting_still_counts_once_bot_is_silent(self):
        self.strategy._bot_speaking = False
        frame = TranscriptionFrame(text="hello", user_id="user", timestamp="now")

        result = await self.strategy._handle_transcription(frame)

        self.assertEqual(result, ProcessFrameResult.STOP)
        self.assertTrue(self.triggered)
        self.assertFalse(self.reset)


class DynamicReplyLanguageTests(unittest.IsolatedAsyncioTestCase):
    async def test_single_meaningful_detected_language_does_not_switch_tts(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(
            TranscriptionFrame(
                text="\u0914\u0930 Amit \u092c\u094b\u0932\u094b \u0915\u094d\u092f\u093e \u0939\u0941\u0906",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(processor.current_language_code, "mr-IN")
        update_frames = [frame for frame, _ in pushed if isinstance(frame, TTSUpdateSettingsFrame)]
        self.assertFalse(update_frames)

    async def test_noncommittal_acknowledgement_does_not_switch_language(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(
            TranscriptionFrame(
                text="\u0939\u093e\u0901 \u0939\u093e\u0901",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(processor.current_language_code, "mr-IN")
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))

    async def test_language_trouble_switches_to_detected_language_immediately(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(
            TranscriptionFrame(
                text="\u0928\u0939\u0940\u0902 \u0906\u0924\u0940",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual(processor.current_language_code, "hi-IN")
        update_frames = [frame for frame, _ in pushed if isinstance(frame, TTSUpdateSettingsFrame)]
        self.assertEqual(update_frames[-1].settings["language"], "hi-IN")

    async def test_three_consecutive_turns_switch_to_dominant_language_and_reset_tracking(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="en-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        for _ in range(3):
            await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(
                TranscriptionFrame(
                    text="\u0aae\u0aa8\u0ac7 \u0aaa\u0abe\u0aa3\u0ac0\u0aa8\u0ac0 \u0ab8\u0aae\u0ab8\u0acd\u0aaf\u0abe \u0a9b\u0ac7",
                    user_id="caller",
                    timestamp="now",
                    language=None,
                ),
                FrameDirection.DOWNSTREAM,
            )
            await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual("gu-IN", processor.current_language_code)
        self.assertFalse(processor._turn_language_scores)

    async def test_multiple_transcription_chunks_in_one_turn_count_once(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        for index in range(3):
            await processor.process_frame(
                TranscriptionFrame(
                    text="\u0939\u093e\u0901 \u092e\u0941\u091d\u0947 \u092e\u0926\u0926 \u091a\u093e\u0939\u093f\u090f",
                    user_id="caller",
                    timestamp=f"now-{index}",
                    language="hi-IN",
                ),
                FrameDirection.DOWNSTREAM,
            )
        await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual("mr-IN", processor.current_language_code)
        self.assertEqual(processor._candidate_language_code, "hi-IN")
        self.assertEqual(processor._candidate_language_turns, 1)
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))

    async def test_no_signal_turn_breaks_language_candidate_streak(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        for _ in range(2):
            await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
            await processor.process_frame(
                TranscriptionFrame(
                    text="\u0aae\u0aa8\u0ac7 \u0aaa\u0abe\u0aa3\u0ac0\u0aa8\u0ac0 \u0ab8\u0aae\u0ab8\u0acd\u0aaf\u0abe \u0a9b\u0ac7",
                    user_id="caller",
                    timestamp="now",
                    language=None,
                ),
                FrameDirection.DOWNSTREAM,
            )
            await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(
            TranscriptionFrame(text="hi", user_id="caller", timestamp="now", language="gu-IN"),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(
            TranscriptionFrame(
                text="\u0aae\u0aa8\u0ac7 \u0aaa\u0abe\u0aa3\u0ac0\u0aa8\u0ac0 \u0ab8\u0aae\u0ab8\u0acd\u0aaf\u0abe \u0a9b\u0ac7",
                user_id="caller",
                timestamp="now",
                language=None,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual("mr-IN", processor.current_language_code)
        self.assertEqual("gu-IN", processor._candidate_language_code)
        self.assertEqual(1, processor._candidate_language_turns)
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))

    async def test_mixed_language_turn_breaks_language_candidate_streak(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(
            TranscriptionFrame(
                text="\u0939\u093e\u0901 \u092e\u0941\u091d\u0947 \u092e\u0926\u0926 \u091a\u093e\u0939\u093f\u090f",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        await processor.process_frame(UserStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(
            TranscriptionFrame(
                text="\u0939\u093e\u0901 \u092e\u0941\u091d\u0947 \u092e\u0926\u0926 \u091a\u093e\u0939\u093f\u090f",
                user_id="caller",
                timestamp="now-1",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(
            TranscriptionFrame(
                text="\u0aae\u0aa8\u0ac7 \u0aaa\u0abe\u0aa3\u0ac0\u0aa8\u0ac0 \u0ab8\u0aae\u0ab8\u0acd\u0aaf\u0abe \u0a9b\u0ac7",
                user_id="caller",
                timestamp="now-2",
                language=None,
            ),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(UserStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual("mr-IN", processor.current_language_code)
        self.assertIsNone(processor._candidate_language_code)
        self.assertEqual(0, processor._candidate_language_turns)
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))

    async def test_short_text_unsupported_language_and_same_language_do_not_switch(self):
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="hi-IN",
            language_lock_state=LanguageLockState(),
            min_chars=5,
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(
            TranscriptionFrame(text="hi", user_id="caller", timestamp="now", language="en-IN"),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(
            TranscriptionFrame(text="meaningful words here", user_id="caller", timestamp="now", language="xx-IN"),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(
            TranscriptionFrame(
                text="\u092e\u0941\u091d\u0947 \u092e\u0926\u0926 \u091a\u093e\u0939\u093f\u090f",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )
        await processor.process_frame(BotStartedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(BotStoppedSpeakingFrame(), FrameDirection.DOWNSTREAM)
        await processor.process_frame(TTSStoppedFrame(), FrameDirection.DOWNSTREAM)

        self.assertEqual("hi-IN", processor.current_language_code)
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))

    async def test_explicit_supported_language_request_switches_default_immediately(self):
        state = LanguageLockState()
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=state,
        )
        detector = LanguageLockDetectorProcessor(
            language_lock_state=state,
            dynamic_language_processor=processor,
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame
        detector.push_frame = _push_frame

        await detector.process_frame(
            TranscriptionFrame(
                text="Gujarati mein bolo",
                user_id="caller",
                timestamp="now",
                language="en-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual("gu-IN", processor.current_language_code)
        update_frames = [frame for frame, _ in pushed if isinstance(frame, TTSUpdateSettingsFrame)]
        self.assertEqual("gu-IN", update_frames[-1].settings["language"])
        self.assertFalse(any(isinstance(frame, TTSSpeakFrame) for frame, _ in pushed))
        forwarded_frames = [frame for frame, _ in pushed if isinstance(frame, TranscriptionFrame)]
        self.assertIn("explicitly asked to switch to Gujarati", forwarded_frames[-1].text)
        self.assertIn("Do not stop after only acknowledging", forwarded_frames[-1].text)

    async def test_explicit_unsupported_language_request_keeps_current_default(self):
        state = LanguageLockState()
        processor = DynamicSarvamReplyLanguageProcessor(
            tts_service=object(),
            default_language_code="mr-IN",
            language_lock_state=state,
        )
        detector = LanguageLockDetectorProcessor(
            language_lock_state=state,
            dynamic_language_processor=processor,
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame
        detector.push_frame = _push_frame

        await detector.process_frame(
            TranscriptionFrame(
                text="Urdu mein bolo",
                user_id="caller",
                timestamp="now",
                language="en-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        self.assertEqual("mr-IN", processor.current_language_code)
        self.assertFalse(any(isinstance(frame, TTSUpdateSettingsFrame) for frame, _ in pushed))
        self.assertTrue(any(isinstance(frame, TTSSpeakFrame) for frame, _ in pushed))


class ReplyLanguageInstructionProcessorTests(unittest.IsolatedAsyncioTestCase):
    async def test_transcription_sent_to_llm_gets_current_reply_language_instruction(self):
        processor = ReplyLanguageInstructionProcessor(
            language_getter=lambda: "hi-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(
            TranscriptionFrame(
                text="\u0914\u0930 Amit \u092c\u094b\u0932\u094b \u0915\u094d\u092f\u093e \u0939\u0941\u0906",
                user_id="caller",
                timestamp="now",
                language="hi-IN",
            ),
            FrameDirection.DOWNSTREAM,
        )

        frame, direction = pushed[-1]
        self.assertEqual(direction, FrameDirection.DOWNSTREAM)
        self.assertIsInstance(frame, TranscriptionFrame)
        self.assertIn("You MUST reply immediately in Hindi (hi-IN)", frame.text)
        self.assertIn("do not copy the caller's detected language or script", frame.text)
        self.assertIn("ignore ASR language flips", frame.text)
        self.assertNotIn("unless the caller switches again", frame.text)
        self.assertIn("Caller content:", frame.text)
        self.assertIn("\u0914\u0930 Amit \u092c\u094b\u0932\u094b", frame.text)

    async def test_unsupported_language_passes_original_transcription(self):
        original = TranscriptionFrame(text="hello", user_id="caller", timestamp="now", language="en-IN")
        processor = ReplyLanguageInstructionProcessor(
            language_getter=lambda: "xx-IN",
            language_lock_state=LanguageLockState(),
        )
        pushed = []

        async def _push_frame(frame, direction=FrameDirection.DOWNSTREAM):
            pushed.append((frame, direction))

        processor.push_frame = _push_frame

        await processor.process_frame(original, FrameDirection.DOWNSTREAM)

        self.assertIs(pushed[-1][0], original)
