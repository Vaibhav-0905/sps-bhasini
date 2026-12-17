import unittest
import sys
import os

# Add project root to path so we can import without installing
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conversation_lexicon import (
    detect_language_lock_intent,
    LanguageLockIntent,
    normalize_text,
    classify_transcription_intent,
)
from conversation_controls import LanguageLockState


class TestLanguageLockIntent(unittest.TestCase):
    """Test the token-based language lock intent detection."""

    # ── LOCK: English patterns ──────────────────────────────────────────

    def test_lock_speak_in_english(self):
        intent = detect_language_lock_intent(normalize_text("speak in English"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_reply_in_english_only(self):
        intent = detect_language_lock_intent(normalize_text("reply in English only"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_always_reply_in_english(self):
        intent = detect_language_lock_intent(normalize_text("always reply in English"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_keep_english_as_default(self):
        intent = detect_language_lock_intent(normalize_text("keep English as default"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_please_speak_in_english(self):
        intent = detect_language_lock_intent(normalize_text("please speak in English"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_set_english_only(self):
        intent = detect_language_lock_intent(normalize_text("set English only"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_use_english_always(self):
        intent = detect_language_lock_intent(normalize_text("use English always"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    # ── LOCK: Hindi patterns ────────────────────────────────────────────

    def test_lock_hindi_mein_bolo(self):
        intent = detect_language_lock_intent(normalize_text("Hindi mein bolo"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "hi-IN")

    def test_lock_sirf_hindi(self):
        intent = detect_language_lock_intent(normalize_text("sirf Hindi mein baat karo"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "hi-IN")

    def test_lock_hindi_me_bol(self):
        intent = detect_language_lock_intent(normalize_text("Hindi me bol"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "hi-IN")

    def test_lock_english_me_jawab_do(self):
        intent = detect_language_lock_intent(normalize_text("English me jawab do"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    def test_lock_hamesha_tamil(self):
        intent = detect_language_lock_intent(normalize_text("hamesha Tamil me baat karo"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "ta-IN")

    # ── LOCK: Other languages ───────────────────────────────────────────

    def test_lock_speak_tamil(self):
        intent = detect_language_lock_intent(normalize_text("speak Tamil"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "ta-IN")

    def test_lock_reply_gujarati(self):
        intent = detect_language_lock_intent(normalize_text("reply in Gujarati only"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "gu-IN")

    def test_lock_keep_telugu_default(self):
        intent = detect_language_lock_intent(normalize_text("keep Telugu as default"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "te-IN")

    # ── LOCK: Transliterated names ──────────────────────────────────────

    def test_lock_angrezi(self):
        intent = detect_language_lock_intent(normalize_text("angrezi mein bolo"))
        self.assertEqual(intent.action, "lock")
        self.assertEqual(intent.target_language_code, "en-IN")

    # ── UNLOCK patterns ─────────────────────────────────────────────────

    def test_unlock_stop_language_lock(self):
        intent = detect_language_lock_intent(normalize_text("stop language lock"))
        self.assertEqual(intent.action, "unlock")

    def test_unlock_dynamic_mode(self):
        intent = detect_language_lock_intent(normalize_text("dynamic mode"))
        self.assertEqual(intent.action, "unlock")

    def test_unlock_follow_my_language(self):
        intent = detect_language_lock_intent(normalize_text("follow my language"))
        self.assertEqual(intent.action, "unlock")

    def test_unlock_go_back_to_normal(self):
        intent = detect_language_lock_intent(normalize_text("go back to normal"))
        self.assertEqual(intent.action, "unlock")

    def test_unlock_meri_bhasha_follow_karo(self):
        intent = detect_language_lock_intent(normalize_text("meri bhasha follow karo"))
        self.assertEqual(intent.action, "unlock")

    # ── NO match (normal conversation) ──────────────────────────────────

    def test_no_match_balance_query(self):
        intent = detect_language_lock_intent(normalize_text("what is my balance"))
        self.assertEqual(intent.action, "none")

    def test_no_match_weather_query(self):
        intent = detect_language_lock_intent(normalize_text("aaj mausam kaisa hai"))
        self.assertEqual(intent.action, "none")

    def test_no_match_empty(self):
        intent = detect_language_lock_intent("")
        self.assertEqual(intent.action, "none")


class TestClassifyTranscriptionIntentLanguageControl(unittest.TestCase):
    """Verify that classify_transcription_intent routes language commands correctly."""

    def test_category_is_language_control(self):
        intent = classify_transcription_intent("speak in English always")
        self.assertEqual(intent.category, "language_control")
        self.assertIsNotNone(intent.language_lock)
        self.assertEqual(intent.language_lock.action, "lock")

    def test_category_meaningful_for_normal_text(self):
        intent = classify_transcription_intent("tell me my account balance please")
        self.assertEqual(intent.category, "meaningful")
        self.assertIsNone(intent.language_lock)


class TestLanguageLockState(unittest.TestCase):
    """Test the LanguageLockState dataclass."""

    def test_initial_state_unlocked(self):
        state = LanguageLockState()
        self.assertFalse(state.locked)
        self.assertIsNone(state.locked_language_code)

    def test_lock_and_unlock(self):
        state = LanguageLockState()
        state.lock("hi-IN")
        self.assertTrue(state.locked)
        self.assertEqual(state.locked_language_code, "hi-IN")

        state.unlock()
        self.assertFalse(state.locked)
        self.assertIsNone(state.locked_language_code)

    def test_re_lock_to_different_language(self):
        state = LanguageLockState()
        state.lock("hi-IN")
        state.lock("en-IN")
        self.assertTrue(state.locked)
        self.assertEqual(state.locked_language_code, "en-IN")


if __name__ == "__main__":
    unittest.main()
