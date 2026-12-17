from __future__ import annotations

from collections import defaultdict
from typing import Any, Optional

from loguru import logger

from agent_profiles import BULBUL_REPLY_LANGUAGE_CODES
from conversation_lexicon import (
    TranscriptionIntent,
    classify_transcription_intent,
    is_noncommittal_acknowledgement,
    normalize_text,
)

from dataclasses import dataclass

from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    Frame,
    InterimTranscriptionFrame,
    TTSStoppedFrame,
    TTSSpeakFrame,
    TTSUpdateSettingsFrame,
    TranscriptionFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.sarvam.tts import language_to_sarvam_language
from pipecat.turns.types import ProcessFrameResult
from pipecat.turns.user_start.min_words_user_turn_start_strategy import (
    MinWordsUserTurnStartStrategy,
)

_SCRIPT_LANGUAGE_HINTS: tuple[tuple[range, str], ...] = (
    (range(0x0980, 0x09FF + 1), "bn-IN"),
    (range(0x0A80, 0x0AFF + 1), "gu-IN"),
    (range(0x0A00, 0x0A7F + 1), "pa-IN"),
    (range(0x0B00, 0x0B7F + 1), "od-IN"),
    (range(0x0B80, 0x0BFF + 1), "ta-IN"),
    (range(0x0C00, 0x0C7F + 1), "te-IN"),
    (range(0x0C80, 0x0CFF + 1), "kn-IN"),
    (range(0x0D00, 0x0D7F + 1), "ml-IN"),
    (range(0x0600, 0x06FF + 1), "ur-IN"),
)

_LANGUAGE_NAMES: dict[str, str] = {
    "as-IN": "Assamese",
    "bn-IN": "Bengali",
    "en-IN": "Indian English",
    "gu-IN": "Gujarati",
    "hi-IN": "Hindi",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "mr-IN": "Marathi",
    "od-IN": "Odia",
    "pa-IN": "Punjabi",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "ur-IN": "Urdu",
}

def _normalize_language_code(language: Any) -> Optional[str]:
    if language is None:
        return None

    try:
        service_language = language_to_sarvam_language(language)
        if service_language:
            return service_language
    except Exception:
        pass

    raw = str(getattr(language, "value", language)).strip()
    if not raw:
        return None

    language_aliases = {
        "as": "as-IN",
        "bn": "bn-IN",
        "en": "en-IN",
        "gu": "gu-IN",
        "hi": "hi-IN",
        "kn": "kn-IN",
        "ml": "ml-IN",
        "mr": "mr-IN",
        "od": "od-IN",
        "or": "od-IN",
        "pa": "pa-IN",
        "ta": "ta-IN",
        "te": "te-IN",
        "ur": "ur-IN",
    }
    return language_aliases.get(raw, language_aliases.get(raw.lower(), raw))


def _infer_language_from_script(text: str) -> Optional[str]:
    for character in str(text or ""):
        codepoint = ord(character)
        for script_range, language_code in _SCRIPT_LANGUAGE_HINTS:
            if codepoint in script_range:
                return language_code
    return None


def _resolve_frame_language(frame: TranscriptionFrame, supported_languages: set[str]) -> Optional[str]:
    language_code = _normalize_language_code(frame.language)
    script_language = _infer_language_from_script(frame.text)
    if script_language in supported_languages:
        return script_language

    if language_code in supported_languages:
        return language_code

    return None


_LANGUAGE_TROUBLE_TOKENS: frozenset[str] = frozenset(
    {
        "understand",
        "samajh",
        "samaj",
        "nahi",
        "nahin",
        "nai",
        "aati",
        "ati",
        "language",
        "bhasha",
        "समझ",
        "नहीं",
        "नही",
        "नइ",
        "आती",
        "भाषा",
        "भाशा",
        "लैंग्वेज",
    }
)

_LANGUAGE_TROUBLE_PHRASES: tuple[str, ...] = (
    "dont understand",
    "don't understand",
    "not understand",
    "cannot understand",
    "cant understand",
    "can't understand",
    "samajh nahi",
    "samaj nahi",
    "nahi samajh",
    "nahin samajh",
    "nahi aati",
    "nahin aati",
    "language nahi",
    "भाषा नहीं",
    "लैंग्वेज नहीं",
    "समझ नहीं",
    "नहीं समझ",
    "नही समझ",
    "नहीं आती",
    "नही आती",
)


def _is_language_trouble_signal(text: str) -> bool:
    normalized = normalize_text(text)
    if not normalized:
        return False
    if any(phrase in normalized for phrase in _LANGUAGE_TROUBLE_PHRASES):
        return True
    tokens = set(normalized.split())
    return bool(tokens & {"understand", "samajh", "samaj", "समझ"}) and bool(
        tokens & {"nahi", "nahin", "nai", "not", "cannot", "cant", "नहीं", "नही", "नइ"}
    )


@dataclass
class LanguageLockState:
    locked: bool = False
    locked_language_code: Optional[str] = None
    locked_at_turn: int = 0
    
    def lock(self, language_code: str, turn: int = 0):
        self.locked = True
        self.locked_language_code = language_code
        self.locked_at_turn = turn
    
    def unlock(self):
        self.locked = False
        self.locked_language_code = None


class BackchannelAwareMinWordsUserTurnStartStrategy(MinWordsUserTurnStartStrategy):
    def __init__(
        self,
        *,
        min_words: int,
        use_interim: bool = True,
        ignore_backchannels: bool = True,
        max_bot_speaking_min_words: int = 1,
        **kwargs,
    ):
        super().__init__(min_words=min_words, use_interim=use_interim, **kwargs)
        self._ignore_backchannels = ignore_backchannels
        self._max_bot_speaking_min_words = max(1, max_bot_speaking_min_words)

    async def _handle_transcription(
        self, frame: TranscriptionFrame | InterimTranscriptionFrame
    ) -> ProcessFrameResult:
        min_words = self._min_words if self._bot_speaking else 1
        if self._bot_speaking and self._ignore_backchannels:
            # Once low-signal acknowledgements are filtered out, waiting for 4+
            # words on PSTN audio makes barge-in feel late and abrupt.
            min_words = min(min_words, self._max_bot_speaking_min_words)
        is_interim = isinstance(frame, InterimTranscriptionFrame)
        intent = classify_transcription_intent(frame.text)
        meaningful_word_count = intent.meaningful_word_count
        trigger_word_count = meaningful_word_count if self._bot_speaking else max(
            len(intent.tokens), meaningful_word_count
        )

        if self._bot_speaking and self._ignore_backchannels and intent.category == "ignore":
            logger.debug(
                f"{self} ignoring low-signal acknowledgement while bot is speaking "
                f"text={frame.text!r} interim_transcription={is_interim}"
            )
            await self.trigger_reset_aggregation()
            return ProcessFrameResult.CONTINUE

        if not self._bot_speaking and is_noncommittal_acknowledgement(intent):
            logger.debug(
                f"{self} ignoring noncommittal acknowledgement after bot turn "
                f"text={frame.text!r} interim_transcription={is_interim}"
            )
            await self.trigger_reset_aggregation()
            return ProcessFrameResult.CONTINUE

        if self._bot_speaking and intent.category == "hard_stop":
            logger.info(
                "{} interrupting immediately on hard-stop phrase match={} text={!r}",
                self,
                intent.hard_stop_match,
                frame.text,
            )
            await self.trigger_user_turn_started()
            return ProcessFrameResult.STOP

        should_trigger = trigger_word_count >= min_words
        logger.debug(
            "{} should_trigger={} meaningful_words={} trigger_words={} min_words={} bot_speaking={} interim_transcription={} intent={}",
            self,
            should_trigger,
            meaningful_word_count,
            trigger_word_count,
            min_words,
            self._bot_speaking,
            is_interim,
            intent.category,
        )

        if should_trigger:
            await self.trigger_user_turn_started()
            return ProcessFrameResult.STOP

        await self.trigger_reset_aggregation()
        return ProcessFrameResult.CONTINUE


class DynamicSarvamReplyLanguageProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        tts_service: Any,
        default_language_code: str,
        language_lock_state: LanguageLockState,
        min_chars: int = 4,
        supported_languages: tuple[str, ...] = BULBUL_REPLY_LANGUAGE_CODES,
        debug_recorder: Any = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._tts_service = tts_service
        self._current_language_code = default_language_code
        self._language_lock_state = language_lock_state
        self._min_chars = max(1, min_chars)
        self._supported_languages = set(supported_languages)
        self._turn_language_scores: dict[str, float] = defaultdict(float)
        self._turn_language_examples: dict[str, str] = {}
        self._turn_language_signal_counts: dict[str, int] = defaultdict(int)
        self._turn_language_bot_speaking_counts: dict[str, int] = defaultdict(int)
        self._bot_speaking = False
        self._cross_language_switch_min_score = 5.0
        self._candidate_language_code: Optional[str] = None
        self._candidate_language_turns = 0
        self._switch_after_consecutive_turns = 3
        self._debug_recorder = debug_recorder

    def _trace(self, event: str, **fields: Any) -> None:
        if not self._debug_recorder:
            return
        try:
            self._debug_recorder.add_trace(event, **fields)
        except Exception as exc:
            logger.debug("Failed to write language debug trace event={}: {}", event, exc)

    @property
    def current_language_code(self) -> str:
        if self._language_lock_state.locked and self._language_lock_state.locked_language_code:
            return self._language_lock_state.locked_language_code
        return self._current_language_code

    def is_supported_language(self, language_code: str) -> bool:
        return language_code in self._supported_languages

    async def force_language(self, language_code: str) -> bool:
        if language_code not in self._supported_languages:
            return False
        
        self._current_language_code = language_code
        self._reset_language_switch_candidate()
        self._reset_turn_language_tracking()
        self._trace(
            "language.force_default",
            toLanguage=language_code,
            supported=True,
        )
        logger.info("Forcing PRD reply language default to {}", language_code)
        await self.push_frame(
            TTSUpdateSettingsFrame(
                settings={"language": language_code},
                service=self._tts_service,
            )
        )
        return True

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, BotStartedSpeakingFrame):
            self._bot_speaking = True
        elif isinstance(frame, (BotStoppedSpeakingFrame, TTSStoppedFrame)):
            self._bot_speaking = False

        try:
            if isinstance(frame, UserStartedSpeakingFrame):
                self._reset_turn_language_tracking()
                self._trace(
                    "language.user_turn_started",
                    currentLanguage=self._current_language_code,
                    candidateLanguage=self._candidate_language_code,
                    candidateTurns=self._candidate_language_turns,
                )
            elif isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
                await self._record_language_signal(frame)
            elif isinstance(frame, UserStoppedSpeakingFrame):
                await self._maybe_switch_reply_language()
        except Exception as exc:
            logger.warning(
                "Failed to update PRD reply language while processing {}: {}",
                frame.__class__.__name__,
                exc,
            )

        await self.push_frame(frame, direction)

    async def _record_language_signal(self, frame: TranscriptionFrame) -> None:
        if self._language_lock_state.locked:
            logger.info(
                "LANGUAGE_FLOW ignore_signal reason=explicit_lock current={} text={!r}",
                self.current_language_code,
                str(frame.text or "").strip(),
            )
            self._trace(
                "language.signal_ignored",
                reason="explicit_lock",
                currentLanguage=self.current_language_code,
                text=str(frame.text or "").strip(),
            )
            return
            
        text = str(frame.text or "").strip()
        frame_language = _normalize_language_code(frame.language)
        script_language = _infer_language_from_script(text)
        if len("".join(text.split())) < self._min_chars:
            logger.info(
                "LANGUAGE_FLOW ignore_signal reason=short_text current={} frame_language={} text={!r}",
                self._current_language_code,
                frame_language,
                text,
            )
            self._trace(
                "language.signal_ignored",
                reason="short_text",
                currentLanguage=self._current_language_code,
                frameLanguage=frame_language,
                scriptLanguage=script_language,
                text=text,
            )
            return

        intent = classify_transcription_intent(text)
        if intent.category != "meaningful":
            logger.info(
                "LANGUAGE_FLOW ignore_signal reason={} current={} frame_language={} text={!r}",
                intent.category,
                self._current_language_code,
                frame_language,
                text,
            )
            self._trace(
                "language.signal_ignored",
                reason=intent.category,
                currentLanguage=self._current_language_code,
                frameLanguage=frame_language,
                scriptLanguage=script_language,
                meaningfulWordCount=intent.meaningful_word_count,
                text=text,
            )
            return

        language_code = _resolve_frame_language(frame, self._supported_languages)
        if not language_code:
            logger.info(
                "LANGUAGE_FLOW ignore_signal reason=unsupported_or_unknown current={} frame_language={} text={!r}",
                self._current_language_code,
                frame_language,
                text,
            )
            self._trace(
                "language.signal_ignored",
                reason="unsupported_or_unknown",
                currentLanguage=self._current_language_code,
                frameLanguage=frame_language,
                scriptLanguage=script_language,
                text=text,
            )
            return

        if language_code != self._current_language_code and _is_language_trouble_signal(text):
            await self._switch_reply_language(
                language_code,
                score=99.0,
                example_text=text,
                reason="caller_language_trouble",
            )
            self._reset_turn_language_tracking()
            return

        weight = float(max(1, intent.meaningful_word_count)) + min(2.0, len(text) / 48.0)
        self._turn_language_scores[language_code] += weight
        self._turn_language_examples[language_code] = text
        self._turn_language_signal_counts[language_code] += 1
        if self._bot_speaking:
            self._turn_language_bot_speaking_counts[language_code] += 1
        logger.info(
            "LANGUAGE_FLOW signal current={} candidate={} frame_language={} weight={:.2f} score={:.2f} bot_speaking={} text={!r}",
            self._current_language_code,
            language_code,
            frame_language,
            weight,
            self._turn_language_scores[language_code],
            self._bot_speaking,
            text,
        )
        self._trace(
            "language.signal",
            currentLanguage=self._current_language_code,
            resolvedLanguage=language_code,
            frameLanguage=frame_language,
            scriptLanguage=script_language,
            weight=round(weight, 2),
            turnScore=round(self._turn_language_scores[language_code], 2),
            meaningfulWordCount=intent.meaningful_word_count,
            botSpeaking=self._bot_speaking,
            text=text,
        )

    async def _maybe_switch_reply_language(self) -> None:
        if self._language_lock_state.locked:
            self._reset_turn_language_tracking()
            return
            
        if not self._turn_language_scores:
            logger.info(
                "LANGUAGE_FLOW turn_stop no_signal current={} candidate={} count={} reset_candidate=true",
                self._current_language_code,
                self._candidate_language_code,
                self._candidate_language_turns,
            )
            self._trace(
                "language.turn_stop",
                decision="no_signal_reset_candidate",
                currentLanguage=self._current_language_code,
                candidateLanguage=self._candidate_language_code,
                candidateTurns=self._candidate_language_turns,
            )
            self._reset_language_switch_candidate()
            self._reset_turn_language_tracking()
            return

        if len(self._turn_language_scores) > 1:
            observed = {
                language: round(score, 2)
                for language, score in sorted(self._turn_language_scores.items())
            }
            logger.info(
                "LANGUAGE_FLOW turn_stop mixed_signal current={} observed={} candidate={} count={} reset_candidate=true",
                self._current_language_code,
                observed,
                self._candidate_language_code,
                self._candidate_language_turns,
            )
            self._trace(
                "language.turn_stop",
                decision="mixed_signal_reset_candidate",
                currentLanguage=self._current_language_code,
                observedScores=observed,
                candidateLanguage=self._candidate_language_code,
                candidateTurns=self._candidate_language_turns,
            )
            self._reset_language_switch_candidate()
            self._reset_turn_language_tracking()
            return

        dominant_language, dominant_score = max(
            self._turn_language_scores.items(),
            key=lambda item: item[1],
        )
        example_text = self._turn_language_examples.get(dominant_language, "")
        logger.info(
            "LANGUAGE_FLOW turn_stop observed current={} dominant={} score={:.2f} candidate={} count={} text={!r}",
            self._current_language_code,
            dominant_language,
            dominant_score,
            self._candidate_language_code,
            self._candidate_language_turns,
            example_text,
        )
        self._trace(
            "language.turn_stop",
            decision="observed_dominant_language",
            currentLanguage=self._current_language_code,
            dominantLanguage=dominant_language,
            dominantScore=round(dominant_score, 2),
            candidateLanguage=self._candidate_language_code,
            candidateTurns=self._candidate_language_turns,
            text=example_text,
        )
        await self._record_language_candidate(
            dominant_language,
            score=dominant_score,
            example_text=example_text,
        )
        self._reset_turn_language_tracking()

    async def _record_language_candidate(self, language_code: str, *, score: float, example_text: str) -> None:
        if language_code == self._current_language_code:
            logger.info(
                "LANGUAGE_FLOW same_language current={} candidate={} reset_candidate=true text={!r}",
                self._current_language_code,
                language_code,
                example_text,
            )
            self._trace(
                "language.candidate",
                decision="same_language_reset",
                currentLanguage=self._current_language_code,
                candidateLanguage=language_code,
                text=example_text,
            )
            self._reset_language_switch_candidate()
            return

        if self._bot_speaking and score < self._cross_language_switch_min_score:
            logger.info(
                "LANGUAGE_FLOW ignore_candidate reason=bot_speaking current={} candidate={} min_score={:.2f} score={:.2f} text={!r}",
                self._current_language_code,
                language_code,
                self._cross_language_switch_min_score,
                score,
                example_text,
            )
            self._trace(
                "language.candidate",
                decision="bot_speaking_low_score_reset",
                currentLanguage=self._current_language_code,
                candidateLanguage=language_code,
                minScore=self._cross_language_switch_min_score,
                score=round(score, 2),
                text=example_text,
            )
            self._reset_language_switch_candidate()
            return

        if language_code == self._candidate_language_code:
            self._candidate_language_turns += 1
        else:
            self._candidate_language_code = language_code
            self._candidate_language_turns = 1
            self._trace(
                "language.candidate",
                decision="candidate_started",
                currentLanguage=self._current_language_code,
                candidateLanguage=language_code,
                candidateTurns=self._candidate_language_turns,
                score=round(score, 2),
                text=example_text,
            )

        if self._candidate_language_turns < self._switch_after_consecutive_turns:
            logger.info(
                "LANGUAGE_FLOW hold current={} candidate={} required={} count={} score={:.2f} text={!r}",
                self._current_language_code,
                language_code,
                self._switch_after_consecutive_turns,
                self._candidate_language_turns,
                score,
                example_text,
            )
            self._trace(
                "language.candidate",
                decision="hold_until_consecutive_threshold",
                currentLanguage=self._current_language_code,
                candidateLanguage=language_code,
                requiredTurns=self._switch_after_consecutive_turns,
                candidateTurns=self._candidate_language_turns,
                score=round(score, 2),
                text=example_text,
            )
            return

        await self._switch_reply_language(
            language_code,
            score=score,
            example_text=example_text,
            reason=f"{self._candidate_language_turns}_consecutive_turns",
        )
        self._reset_language_switch_candidate()

    async def _switch_reply_language(
        self,
        language_code: str,
        *,
        score: float,
        example_text: str,
        reason: str,
    ) -> None:
        if language_code == self._current_language_code:
            return

        logger.info(
            "LANGUAGE_FLOW switch from={} to={} reason={} score={:.2f} text={!r}",
            self._current_language_code,
            language_code,
            reason,
            score,
            example_text,
        )
        self._trace(
            "language.switch",
            fromLanguage=self._current_language_code,
            toLanguage=language_code,
            reason=reason,
            score=round(score, 2),
            text=example_text,
        )
        self._current_language_code = language_code
        await self.push_frame(
            TTSUpdateSettingsFrame(
                settings={"language": language_code},
                service=self._tts_service,
            )
        )

    def _reset_turn_language_tracking(self) -> None:
        self._turn_language_scores.clear()
        self._turn_language_examples.clear()
        self._turn_language_signal_counts.clear()
        self._turn_language_bot_speaking_counts.clear()

    def _reset_language_switch_candidate(self) -> None:
        self._candidate_language_code = None
        self._candidate_language_turns = 0


class ReplyLanguageInstructionProcessor(FrameProcessor):
    def __init__(
        self,
        *,
        language_getter: Any,
        language_lock_state: LanguageLockState,
        supported_languages: tuple[str, ...] = BULBUL_REPLY_LANGUAGE_CODES,
        debug_recorder: Any = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._language_getter = language_getter
        self._language_lock_state = language_lock_state
        self._supported_languages = set(supported_languages)
        self._debug_recorder = debug_recorder

    def _trace(self, event: str, **fields: Any) -> None:
        if not self._debug_recorder:
            return
        try:
            self._debug_recorder.add_trace(event, **fields)
        except Exception as exc:
            logger.debug("Failed to write instruction debug trace event={}: {}", event, exc)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
            language_code = _normalize_language_code(self._language_getter())
            if language_code in self._supported_languages:
                logger.info(
                    "LANGUAGE_FLOW llm_instruction reply_language={} frame_language={} lock={} text={!r}",
                    language_code,
                    _normalize_language_code(frame.language),
                    self._language_lock_state.locked,
                    str(frame.text or "").strip(),
                )
                original_text = str(frame.text or "").strip()
                frame = self._build_instruction_frame(frame, language_code)
                self._trace(
                    "llm.language_instruction",
                    replyLanguage=language_code,
                    frameLanguage=_normalize_language_code(frame.language),
                    locked=self._language_lock_state.locked,
                    originalText=original_text,
                    instructedText=str(frame.text or ""),
                )

        await self.push_frame(frame, direction)

    def _build_instruction_frame(self, frame: TranscriptionFrame, language_code: str) -> TranscriptionFrame:
        language_name = _LANGUAGE_NAMES.get(language_code, language_code)
        original_text = str(frame.text or "").strip()
        
        if self._language_lock_state.locked:
            instructed = (
                f"You MUST reply immediately in {language_name} ({language_code}) from now on. "
                f"Do NOT switch to any other language regardless of what language the caller speaks in. "
                f"Caller said: {original_text}"
            )
        else:
            instructed = (
                f"You MUST reply immediately in {language_name} ({language_code}) from now on. "
                f"Treat this as the sticky default reply language. "
                f"Your spoken reply text must be only in {language_name}; do not copy the caller's detected language or script. "
                f"Use the caller's words only for meaning, translate internally if needed, and keep replying in {language_name}. "
                f"Only change language when a later system instruction names a new reply language; ignore ASR language flips. "
                f"Caller content: {original_text}"
            )
        updated = TranscriptionFrame(
            text=instructed,
            user_id=frame.user_id,
            timestamp=frame.timestamp,
            language=frame.language,
            result=frame.result,
            finalized=frame.finalized,
        )
        updated.includes_inter_frame_spaces = frame.includes_inter_frame_spaces
        updated.append_to_context = frame.append_to_context
        updated.skip_tts = frame.skip_tts
        return updated


class LanguageLockDetectorProcessor(FrameProcessor):
    """Intercepts transcriptions to detect explicit language commands.

    When a language command is detected (e.g. "speak in English"):
    - Clears any old lock state
    - Forces the DynamicSarvamReplyLanguageProcessor default to the target language
    - Pushes a TTSSpeakFrame acknowledgement to the user
    - Swallows the transcription so the LLM doesn't try to answer a meta-command

    When a dynamic-mode command is detected:
    - Clears the LanguageLockState
    - Pushes a TTSSpeakFrame acknowledgement
    - Swallows the transcription
    """

    def __init__(
        self,
        *,
        language_lock_state: LanguageLockState,
        dynamic_language_processor: DynamicSarvamReplyLanguageProcessor,
        debug_recorder: Any = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self._language_lock_state = language_lock_state
        self._dynamic_language_processor = dynamic_language_processor
        self._debug_recorder = debug_recorder

    def _trace(self, event: str, **fields: Any) -> None:
        if not self._debug_recorder:
            return
        try:
            self._debug_recorder.add_trace(event, **fields)
        except Exception as exc:
            logger.debug("Failed to write language command debug trace event={}: {}", event, exc)

    async def process_frame(self, frame: Frame, direction: FrameDirection):
        await super().process_frame(frame, direction)

        if isinstance(frame, TranscriptionFrame) and direction == FrameDirection.DOWNSTREAM:
            text = str(frame.text or "").strip()
            if text:
                intent = classify_transcription_intent(text)
                if intent.language_lock and intent.language_lock.action != "none":
                    lock_intent = intent.language_lock

                    if lock_intent.action == "lock" and lock_intent.target_language_code:
                        target_code = lock_intent.target_language_code
                        target_name = _LANGUAGE_NAMES.get(target_code, target_code)

                        logger.info(
                            "Language default requested -> {} ({}) | confidence={} user_text={!r}",
                            target_name,
                            target_code,
                            lock_intent.confidence,
                            text,
                        )
                        self._trace(
                            "language.command",
                            action="set_default",
                            requestedLanguage=target_code,
                            requestedLanguageName=target_name,
                            confidence=lock_intent.confidence,
                            matchedPhrase=lock_intent.matched_phrase,
                            text=text,
                        )
                        self._language_lock_state.unlock()
                        switched = await self._dynamic_language_processor.force_language(target_code)
                        if not switched:
                            current_code = self._dynamic_language_processor.current_language_code
                            current_name = _LANGUAGE_NAMES.get(current_code, current_code)
                            logger.info(
                                "Language default request ignored; unsupported target={} current={} user_text={!r}",
                                target_code,
                                current_code,
                                text,
                            )
                            self._trace(
                                "language.command_result",
                                action="set_default",
                                result="unsupported",
                                requestedLanguage=target_code,
                                currentLanguage=current_code,
                                text=text,
                            )
                            await self.push_frame(
                                TTSSpeakFrame(
                                    text=(
                                        f"Sorry, I cannot switch to {target_name} right now. "
                                        f"I will continue in {current_name}."
                                    )
                                )
                            )
                            return

                        self._trace(
                            "language.command_result",
                            action="set_default",
                            result="switched",
                            requestedLanguage=target_code,
                            currentLanguage=self._dynamic_language_processor.current_language_code,
                            text=text,
                        )
                        await self.push_frame(
                            TranscriptionFrame(
                                text=(
                                    f"The caller explicitly asked to switch to {target_name} ({target_code}). "
                                    f"Acknowledge briefly and immediately continue the current intake question or flow in {target_name}. "
                                    f"Do not stop after only acknowledging. Caller said: {text}"
                                ),
                                user_id=frame.user_id,
                                timestamp=frame.timestamp,
                                language=frame.language,
                                result=frame.result,
                                finalized=frame.finalized,
                            ),
                            direction,
                        )
                        return

                    elif lock_intent.action == "unlock":
                        logger.info(
                            "Language dynamic mode requested | confidence={} user_text={!r}",
                            lock_intent.confidence,
                            text,
                        )
                        self._language_lock_state.unlock()
                        self._trace(
                            "language.command_result",
                            action="dynamic_mode",
                            result="sticky_auto_switching",
                            currentLanguage=self._dynamic_language_processor.current_language_code,
                            confidence=lock_intent.confidence,
                            matchedPhrase=lock_intent.matched_phrase,
                            text=text,
                        )

                        await self.push_frame(
                            TTSSpeakFrame(
                                text=(
                                    "Okay, I will keep the current language and only switch after "
                                    "a stable language pattern."
                                )
                            )
                        )
                        return  # swallow transcription

        await self.push_frame(frame, direction)


def build_audio_in_filter(filter_name: Optional[str]):
    selected = (filter_name or "").strip().lower()
    if not selected or selected in {"off", "none", "disabled"}:
        return None

    try:
        if selected == "rnnoise":
            from pipecat.audio.filters.rnnoise_filter import RNNoiseFilter

            return RNNoiseFilter()

        if selected == "noisereduce":
            from pipecat.audio.filters.noisereduce_filter import NoisereduceFilter

            return NoisereduceFilter()

        if selected in {"krisp", "krisp_viva", "krisp-viva"}:
            from pipecat.audio.filters.krisp_viva_filter import KrispVivaFilter

            return KrispVivaFilter()

        logger.warning("Unknown PRD audio input filter '{}'; disabling input filtering", filter_name)
        return None
    except Exception as exc:
        logger.warning(
            "Failed to initialize PRD audio input filter '{}' - continuing without it: {}",
            filter_name,
            exc,
        )
        return None
