from __future__ import annotations

import unicodedata
from dataclasses import dataclass

from typing import Optional
import re

REPEATED_CHAR_RE = re.compile(r"(.)\1{2,}", re.UNICODE)

LANGUAGE_NAME_MAPPING: dict[str, str] = {
    # English names
    "english": "en-IN",
    "hindi": "hi-IN",
    "bengali": "bn-IN",
    "bangla": "bn-IN",
    "gujarati": "gu-IN",
    "kannada": "kn-IN",
    "malayalam": "ml-IN",
    "marathi": "mr-IN",
    "odia": "od-IN",
    "oriya": "od-IN",
    "punjabi": "pa-IN",
    "tamil": "ta-IN",
    "telugu": "te-IN",
    "urdu": "ur-IN",
    # Hinglish / transliterated names
    "angrezi": "en-IN",
    "angrejee": "en-IN",
    "angreji": "en-IN",
    "inglis": "en-IN",
    "inglish": "en-IN",
    # Native-script names that commonly appear in Sarvam transcripts.
    "अंग्रेजी": "en-IN",
    "इंग्लिश": "en-IN",
    "हिंदी": "hi-IN",
    "हिन्दी": "hi-IN",
    "मराठी": "mr-IN",
    # Devanagari transliterations for other Indian languages
    "गुजराती": "gu-IN",
    "बंगाली": "bn-IN",
    "बांग्ला": "bn-IN",
    "पंजाबी": "pa-IN",
    "तमिल": "ta-IN",
    "तमिळ": "ta-IN",
    "तेलुगु": "te-IN",
    "तेलुगू": "te-IN",
    "कन्नड़": "kn-IN",
    "कन्नड": "kn-IN",
    "मलयालम": "ml-IN",
    "ओडिया": "od-IN",
    "उड़िया": "od-IN",
    "उर्दू": "ur-IN",
    # Native script language names
    "ગુજરાતી": "gu-IN",
    "ગુજરાતીમાં": "gu-IN",
    "বাংলা": "bn-IN",
    "বাংলায়": "bn-IN",
    "ਪੰਜਾਬੀ": "pa-IN",
    "ਪੰਜਾਬੀਵਿੱਚ": "pa-IN",
    "தமிழ்": "ta-IN",
    "தமிழில்": "ta-IN",
    "తెలుగు": "te-IN",
    "తెలుగులో": "te-IN",
    "ಕನ್ನಡ": "kn-IN",
    "ಕನ್ನಡದಲ್ಲಿ": "kn-IN",
    "മലയാളം": "ml-IN",
    "മലയാളത്തിൽ": "ml-IN",
    "ଓଡ଼ିଆ": "od-IN",
    "اردو": "ur-IN",
}

# Tokens that signal "lock this language"
_LOCK_ACTION_TOKENS: frozenset[str] = frozenset({
    "default", "always", "only", "sirf", "kewal", "hamesha", "hamesa",
    "lock", "fix", "set", "keep", "rakh", "rakhlo", "rakho",
})

# Tokens that signal "speak / reply in"
_LOCK_VERB_TOKENS: frozenset[str] = frozenset({
    "speak", "reply", "talk", "answer", "respond", "use", "switch",
    "bol", "bolo", "boliye", "baat", "jawab", "bat",
    "बोल", "बोलो", "बोलिए", "बात", "बोला", "बोलणे",
    # Gujarati
    "બોલો", "બોલ", "વાત",
    # Punjabi
    "ਬੋਲੋ", "ਗੱਲ",
    # Bengali
    "বলুন", "বলো", "কথা",
    # Tamil
    "பேசுங்கள்", "பேசு",
    # Telugu
    "మాట్లాడండి", "చెప్పండి",
    # Kannada
    "ಮಾತನಾಡಿ", "ಹೇಳಿ",
    # Malayalam
    "സംസാരിക്കൂ", "പറയൂ",
    # Odia
    "କୁହନ୍ତୁ",
})

# Tokens that signal "unlock / go back to dynamic"
_UNLOCK_TOKENS: frozenset[str] = frozenset({
    "unlock", "dynamic", "automatic", "auto", "normal",
    "match", "follow", "detect", "apne", "meri",
})

_UNLOCK_PHRASES: tuple[str, ...] = (
    "stop language lock",
    "remove language lock",
    "end language lock",
    "disable language lock",
    "follow my language",
    "match my language",
    "go back to normal",
    "go back to automatic",
    "dynamic mode",
    "auto mode",
    "meri bhasha follow karo",
    "meri language follow karo",
    "language lock hatao",
    "language lock band karo",
    "apni language me bolo",
    "apni bhasha me bolo",
    "language change karo",
)


def _extract_language_from_tokens(tokens: tuple[str, ...] | list[str]) -> Optional[str]:
    """Find the requested language name among tokens."""
    selected_code: Optional[str] = None
    for token in tokens:
        code = LANGUAGE_NAME_MAPPING.get(token)
        if code:
            selected_code = code
    return selected_code


def detect_language_lock_intent(normalized_text: str) -> "LanguageLockIntent":
    """Detect whether the user wants to lock or unlock the bot language.

    Uses a fuzzy token-presence approach rather than strict regex so that
    real STT variations like "please speak in English", "bhai Hindi me bol",
    "can you always reply in Tamil only", etc. are all caught reliably.
    """
    if not normalized_text:
        return LanguageLockIntent(action="none", target_language_code=None, confidence="low", matched_phrase=None)

    tokens = normalized_text.split()
    token_set = frozenset(tokens)

    # --- UNLOCK check (check first so "stop language lock" doesn't accidentally lock) ---
    for phrase in _UNLOCK_PHRASES:
        if phrase in normalized_text:
            return LanguageLockIntent(
                action="unlock",
                target_language_code=None,
                confidence="high",
                matched_phrase=phrase,
            )

    # Also catch "language follow karo" / "match language" style
    has_unlock_signal = bool(token_set & _UNLOCK_TOKENS)
    has_language_word = "language" in token_set or "bhasha" in token_set
    if has_unlock_signal and has_language_word and not _extract_language_from_tokens(tokens):
        return LanguageLockIntent(
            action="unlock",
            target_language_code=None,
            confidence="medium",
            matched_phrase=normalized_text,
        )

    # --- LOCK check ---
    target_code = _extract_language_from_tokens(tokens)
    if not target_code:
        # No language name found → nothing to lock
        return LanguageLockIntent(action="none", target_language_code=None, confidence="low", matched_phrase=None)

    # We found a language name. Now check for intent signals.
    has_lock_action = bool(token_set & _LOCK_ACTION_TOKENS)
    has_lock_verb = bool(token_set & _LOCK_VERB_TOKENS)

    # Strong signal: language name + action word (default/always/only/sirf/keep/lock...)
    if has_lock_action:
        return LanguageLockIntent(
            action="lock",
            target_language_code=target_code,
            confidence="high",
            matched_phrase=normalized_text,
        )

    # Strong signal: language name + verb (speak/reply/bolo/baat...) + context word (me/mein/in)
    context_tokens = {"me", "mein", "mei", "main", "in", "में", "मे", "मध्ये", "માં", "મા", "વિੱਚ", "ਵਿਚ", "இல்", "లో", "ದಲ್ಲಿ", "ൽ"}
    has_context = bool(token_set & context_tokens) or any(t.endswith(("માં", "য়", "இல்", "లో", "ದಲ್ಲಿ", "ൽ", "मध्ये")) for t in token_set)
    if has_lock_verb and has_context:
        return LanguageLockIntent(
            action="lock",
            target_language_code=target_code,
            confidence="high",
            matched_phrase=normalized_text,
        )

    # Medium signal: just verb + language name (e.g. "speak English", "reply Hindi")
    if has_lock_verb:
        return LanguageLockIntent(
            action="lock",
            target_language_code=target_code,
            confidence="medium",
            matched_phrase=normalized_text,
        )

    # No lock intent detected even though language name exists (user might be asking *about* a language)
    return LanguageLockIntent(action="none", target_language_code=None, confidence="low", matched_phrase=None)


def normalize_token(token: str) -> str:
    normalized = unicodedata.normalize("NFKC", token).casefold().strip()
    normalized = REPEATED_CHAR_RE.sub(r"\1\1", normalized)
    return normalized


def normalize_text(text: str) -> str:
    return " ".join(normalize_tokens(text))


def _is_token_char(char: str) -> bool:
    if not char or char == "_":
        return False
    return unicodedata.category(char)[0] in {"L", "M", "N"}


def normalize_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    current: list[str] = []

    for char in text or "":
        if _is_token_char(char):
            current.append(char)
            continue
        if current:
            tokens.append(normalize_token("".join(current)))
            current.clear()

    if current:
        tokens.append(normalize_token("".join(current)))

    return [token for token in tokens if token]


def _normalize_values(values: tuple[str, ...]) -> frozenset[str]:
    return frozenset(normalize_token(value) for value in values if value and value.strip())


def _normalize_phrase_values(values: tuple[str, ...]) -> frozenset[str]:
    return frozenset(normalize_text(value) for value in values if value and value.strip())


NON_INTERRUPTIVE_TOKENS = _normalize_values(
    (
        "aacha",
        "aama",
        "acha",
        "achha",
        "accha",
        "aha",
        "ahan",
        "ama",
        "amm",
        "avuna",
        "barobar",
        "basically",
        "bolo",
        "boliye",
        "carry",
        "chalo",
        "continue",
        "fine",
        "go",
        "haan",
        "haanji",
        "haanjee",
        "haanre",
        "han",
        "ha",
        "hello",
        "hey",
        "hi",
        "hmm",
        "hm",
        "hmmm",
        "huh",
        "ji",
        "jii",
        "jio",
        "jii",
        "mm",
        "mmm",
        "ok",
        "okay",
        "okk",
        "okkay",
        "oh",
        "ohh",
        "oho",
        "ooh",
        "please",
        "right",
        "sahi",
        "sare",
        "seri",
        "shari",
        "sure",
        "theek",
        "thik",
        "thikay",
        "thike",
        "thikei",
        "uh",
        "uhh",
        "umm",
        "um",
        "vanakkam",
        "yes",
        "yup",
        "yep",
        "yo",
        "ho",
        "houdu",
        "hu",
        "athe",
        "achaaji",
        "sunoji",
        "ami",
        "amiya",
        "hoy",
        "hoi",
        "haanjii",
        "jihaan",
        "jiha",
        "achhaji",
        "acchaji",
        "okey",
        "oke",
        "okee",
        "okayy",
        "okayy",
        "righto",
        "alright",
        "haji",
        "haanji",
        "haanjee",
        "hmn",
        "uhhum",
        "huhu",
        "huhu",
        "ahaan",
        "ahaa",
        "haanha",
        "namaste",
        "namaskar",
        "pranam",
        "salaam",
        "adab",
        "\u0622\u062f\u0627\u0628",
        "\u0627\u062f\u0627\u0628",
        "\u0633\u0644\u0627\u0645",
        "\u06c1\u06cc\u0644\u0648",
        "\u06c1\u0627\u0626\u06d2",
        "\u0905\u091a\u094d\u091b\u093e",
        "\u0906\u091a\u093e",
        "\u0913\u0915\u0947",
        "\u0913\u0915\u094d\u0915\u0947",
        "\u091c\u0940",
        "\u0939\u093e",
        "\u0939\u093e\u0901",
        "\u0939\u093e\u0902",
        "\u0939\u092e\u094d\u092e",
        "\u0939\u094d\u092e\u094d\u092e",
        "\u0939\u094b",
        "\u0939\u0941\u0901",
        "\u0939\u0941\u0902",
        "\u0939\u0948",
        "\u0920\u0940\u0915",
        "\u0986\u099b\u09be",
        "\u0986\u099b\u09be\u0986",
        "\u09b9\u09be\u0981",
        "\u09b9\u09be\u0982",
        "\u09b9\u09c1\u09ae",
        "\u09b9\u09c1\u0981",
        "\u09a0\u09bf\u0995",
        "\u0a39\u0a3e\u0a02",
        "\u0a39\u0a3e\u0a01",
        "\u0a1c\u0a40",
        "\u0a20\u0a40\u0a15",
        "\u0aa0\u0ac0\u0a95",
        "\u0ab9\u0abe",
        "\u0ab9\u0abe\u0a82",
        "\u0ab9\u0acb",
        "\u0ab8\u0abe\u0ab0\u0ac1",
        "\u0b39\u0b01",
        "\u0b39\u0b3e\u0b01",
        "\u0b39\u0b3e\u0b02",
        "\u0b20\u0b3f\u0b15",
        "\u0bae\u0bcd",
        "\u0b9a\u0bb0\u0bbf",
        "\u0b86\u0bae\u0bbe",
        "\u0c39\u0c3e",
        "\u0c39\u0c3e\u0c02",
        "\u0c38\u0c30\u0c47",
        "\u0c05\u0c35\u0c41\u0c28\u0c3e",
        "\u0c95\u0cc6\u0cb3\u0cbf",
        "\u0cb9\u0ccc\u0ca6\u0cc1",
        "\u0cb8\u0cb0\u0cbf",
        "\u0cb9\u0ccd\u0c9e\u0cc2",
        "\u0cb9\u0ccd\u0cae\u0ccd",
        "\u0d05\u0d24\u0d46",
        "\u0d36\u0d30\u0d3f",
        "\u0d39\u0d3e\u0d02",
        "\u0d39\u0d42\u0d02",
        "\u0927\u0928\u094d\u092f\u0935\u093e\u0926",
        "\u0936\u0941\u0915\u094d\u0930\u093f\u092f\u093e",
    )
)

NON_INTERRUPTIVE_PHRASES = _normalize_phrase_values(
    (
        "aa haan",
        "acha ji",
        "achha ji",
        "aha okay",
        "bolo bolo",
        "go on",
        "go ahead",
        "haan bolo",
        "haan haan",
        "haan ji",
        "haan ji bolo",
        "haan boliye",
        "haan bolo ji",
        "haan theek hai",
        "hello ji",
        "hmm bolo",
        "hmm haan",
        "ji bolo",
        "ji haan",
        "just a sec",
        "okay okay",
        "ok ok",
        "thank you",
        "thanks ji",
        "theek hai",
        "thik hai",
        "theek he",
        "thik he",
        "theek ahe",
        "thik ahe",
        "thik ache",
        "theek ache",
        "thik che",
        "thik chhe",
        "sari sari",
        "seri seri",
        "haan bolo bhai",
        "boliye boliye",
        "continue please",
        "haan sun raha hoon",
        "haan sun rahi hoon",
        "namaste ji",
        "ram ram",
        "salaam alaikum",
        "assalam alaikum",
        "asalam alaikum",
        "good morning",
        "good afternoon",
        "good evening",
        "\u091c\u0940 \u092c\u094b\u0932\u093f\u090f",
        "\u091c\u0940 \u0939\u093e\u0901",
        "\u0939\u093e\u0901 \u092c\u094b\u0932\u093f\u090f",
        "\u0939\u093e\u0901 \u091c\u0940",
        "\u0939\u093e\u0902 \u092c\u094b\u0932\u093f\u090f",
        "\u0939\u093e\u0902 \u091c\u0940",
        "\u0920\u0940\u0915 \u0939\u0948",
        "\u0905\u091a\u094d\u091b\u093e \u091c\u0940",
        "\u0927\u0928\u094d\u092f\u0935\u093e\u0926 \u091c\u0940",
        "\u0936\u0941\u0915\u094d\u0930\u093f\u092f\u093e \u091c\u0940",
        "\u09b9\u09be\u0981 \u09ac\u09b2\u09c1\u09a8",
        "\u09a0\u09bf\u0995 \u0986\u099b\u09c7",
        "\u0aa0\u0ac0\u0a95 \u0a9b\u0ac7",
        "\u0ab9\u0abe\u0a82 \u0aac\u0acb\u0ab2\u0acb",
        "\u0b86\u0c35\u0c41\u0ca8\u0c3e \u0c1a\u0c46\u0c2a\u0c4d\u0c2a\u0c02\u0c21\u0c3f",
        "\u0b9a\u0bb0\u0bbf \u0b9a\u0bca\u0bb2\u0bcd\u0bb2\u0bc1\u0b99\u0bcd\u0b95",
        "\u0d36\u0d30\u0d3f \u0d2a\u0d30\u0d2f\u0d42",
        "\u0a39\u0a3e\u0a02 \u0a26\u0a38\u0a4d\u0a38\u0a4b",
    )
)

GREETING_TOKENS = _normalize_values(
    (
        "adab",
        "aadaab",
        "adaab",
        "goodbye",
        "greetings",
        "hello",
        "hey",
        "hi",
        "hola",
        "johar",
        "johaar",
        "khurumjari",
        "khoromjari",
        "namaskar",
        "namaskaar",
        "namaskara",
        "namaskaram",
        "namaste",
        "namastey",
        "nomoskar",
        "pranam",
        "ram",
        "salaam",
        "salam",
        "sat",
        "sri",
        "sree",
        "vanakkam",
        "\u0622\u062f\u0627\u0628",
        "\u0627\u062f\u0627\u0628",
        "\u0633\u0644\u0627\u0645",
        "\u0905\u0938\u0932\u093e\u092e",
        "\u0905\u0938\u094d\u0938\u0932\u093e\u092e",
        "\u0916\u0941\u0930\u0941\u092e\u091c\u0930\u0940",
        "\u091c\u094b\u0939\u093e\u0930",
        "\u0928\u092e\u0938\u094d\u0915\u093e\u0930",
        "\u0928\u092e\u0938\u094d\u0924\u0947",
        "\u092a\u094d\u0930\u0923\u093e\u092e",
        "\u0930\u093e\u092e",
        "\u0938\u0932\u093e\u092e",
        "\u099c\u09cb\u09b9\u09be\u09b0",
        "\u09a8\u09ae\u09b8\u09cd\u0995\u09be\u09b0",
        "\u09a8\u09ae\u09b8\u09cd\u0995\u09be\u09f0",
        "\u09a8\u09ae\u09b8\u09cd\u09a4\u09c7",
        "\u09b9\u09be\u0987",
        "\u09b9\u09cd\u09af\u09be\u09b2\u09cb",
        "\u0a05\u0a15\u0a3e\u0a32",
        "\u0a28\u0a2e\u0a38\u0a4d\u0a24\u0a47",
        "\u0a38\u0a24",
        "\u0a38\u0a4d\u0a30\u0a40",
        "\u0a39\u0a48\u0a32\u0a4b",
        "\u0aa8\u0aae\u0ab8\u0acd\u0aa4\u0ac7",
        "\u0aa8\u0aae\u0ab8\u0acd\u0a95\u0abe\u0ab0",
        "\u0ab9\u0ac7\u0ab2\u0acb",
        "\u0b28\u0b2e\u0b38\u0b4d\u0b24\u0b47",
        "\u0b28\u0b2e\u0b38\u0b4d\u0b15\u0b3e\u0b30",
        "\u0b39\u0b47\u0b32\u0b4b",
        "\u0ba8\u0bae\u0bb8\u0bcd\u0ba4\u0bc7",
        "\u0bb5\u0ba3\u0b95\u0bcd\u0b95\u0bae\u0bcd",
        "\u0bb9\u0bb2\u0bcb",
        "\u0c28\u0c2e\u0c38\u0c4d\u0c24\u0c47",
        "\u0c28\u0c2e\u0c38\u0c4d\u0c15\u0c3e\u0c30\u0c02",
        "\u0c39\u0c32\u0c4b",
        "\u0ca8\u0cae\u0cb8\u0ccd\u0ca4\u0cc6",
        "\u0ca8\u0cae\u0cb8\u0ccd\u0c95\u0cbe\u0cb0",
        "\u0cb9\u0cb2\u0ccb",
        "\u0d28\u0d2e\u0d38\u0d4d\u0d24\u0d47",
        "\u0d28\u0d2e\u0d38\u0d4d\u0d15\u0d3e\u0d30\u0d02",
        "\u0d39\u0d32\u0d4b",
        "\u1c61\u1c5a\u1c66\u1c5f\u1c68",
        "\uabc8\uabe8\uabd4\uabe8\uabdd\uabd6\uabd4\uabe4",
    )
)

GREETING_PHRASES = _normalize_phrase_values(
    (
        "assalam alaikum",
        "asalam alaikum",
        "good afternoon",
        "good evening",
        "good morning",
        "ram ram",
        "salaam alaikum",
        "sat sree akaal",
        "sat sri akaal",
        "\u0930\u093e\u092e \u0930\u093e\u092e",
        "\u0a38\u0a24 \u0a38\u0a4d\u0a30\u0a40 \u0a05\u0a15\u0a3e\u0a32",
    )
)

HARD_STOP_TOKENS = _normalize_values(
    (
        "arre",
        "bas",
        "enough",
        "hold",
        "listen",
        "nillu",
        "pause",
        "rehne",
        "ruk",
        "ruko",
        "rukiye",
        "suno",
        "stop",
        "thambo",
        "tham",
        "thambu",
        "wrong",
        "yaavudu",
        "\u0628\u0633",
        "\u0631\u06a9\u0648",
        "\u0633\u0646\u0648",
        "\u0917\u0932\u0924",
        "\u0930\u0941\u0915",
        "\u0930\u0941\u0915\u094b",
        "\u0930\u0941\u0915\u093f\u090f",
        "\u0938\u0941\u0928\u094b",
        "\u09a0\u09be\u09ae\u09c1\u09a8",
        "\u09a6\u09be\u0981\u09a1\u09bc\u09be\u09a8",
        "\u09b6\u09c1\u09a8\u09c1\u09a8",
        "\u0aa5\u0acb\u0aad\u0acb",
        "\u0ab0\u0acb\u0a95\u0acb",
        "\u0ab8\u0abe\u0a82\u0aad\u0ab3\u0acb",
        "\u0a30\u0a41\u0a15\u0acb",
        "\u0a38\u0a41\u0a23\u0acb",
        "\u0b30\u0b41\u0b39",
        "\u0b36\u0b41\u0b23",
        "\u0ba8\u0bbf\u0bb1\u0bc1\u0ba4\u0bcd\u0ba4\u0bc1",
        "\u0b95\u0bc7\u0bb3\u0bc1",
        "\u0c06\u0c2a\u0c41",
        "\u0c35\u0c3f\u0c28\u0c41",
        "\u0ca8\u0cbf\u0cb2\u0ccd\u0cb2\u0cbf",
        "\u0c95\u0cc7\u0cb3\u0cbf",
        "\u0d28\u0d3f\u0d7c\u0d24\u0d4d\u0d24\u0d42",
        "\u0d15\u0d47\u0d7e\u0d15\u0d4d\u0d15\u0d42",
    )
)

HARD_STOP_PHRASES = _normalize_phrase_values(
    (
        "bas karo",
        "dont talk",
        "ek minute",
        "hold on",
        "hold up",
        "listen to me",
        "meri baat sun",
        "meri baat suno",
        "meri to sun",
        "nahi nahi",
        "no no",
        "one minute",
        "ruk ja",
        "ruk jao",
        "ruk zara",
        "rukiye zara",
        "stop stop",
        "sun meri baat",
        "sun na re",
        "suno to",
        "wait wait",
        "wrong number",
        "zara ruk",
        "zara ruko",
        "zara suniye",
        "thamba zara",
        "ek minit",
        "arey ruk",
        "arre ruk",
        "arre suno",
        "hold please",
        "excuse me listen",
        "just listen",
        "\u091c\u0930\u093e \u0930\u0941\u0915\u094b",
        "\u091c\u0930\u093e \u0938\u0941\u0928\u093f\u090f",
        "\u092e\u0947\u0930\u0940 \u092c\u093e\u0924 \u0938\u0941\u0928\u094b",
        "\u0928\u0939\u0940\u0902 \u0928\u0939\u0940\u0902",
        "\u0930\u0941\u0915 \u091c\u093e",
        "\u0930\u0941\u0915 \u091c\u093e\u0913",
        "\u0938\u0941\u0928\u094b \u0924\u094b",
        "\u0938\u0941\u0928 \u092e\u0947\u0930\u0940 \u092c\u093e\u0924",
        "\u0995\u09a5\u09be \u09b6\u09c1\u09a8\u09c1\u09a8",
        "\u09a5\u09be\u09ae\u09c1\u09a8 \u098f\u0995\u099f\u09c1",
        "\u09b6\u09c1\u09a8\u09c1\u09a8 \u0986\u09ae\u09be\u09b0 \u0995\u09a5\u09be",
        "\u0ab0\u0acb\u0a95\u0acb \u0a9c\u0ab0\u0abe",
        "\u0ab8\u0abe\u0a82\u0aad\u0ab3\u0acb \u0aae\u0abe\u0ab0\u0ac0 \u0ab5\u0abe\u0aa4",
        "\u0a38\u0a41\u0a23\u0acb \u0a2e\u0a47\u0a30\u0ac0 \u0a17\u0a71\u0ab2",
        "\u0b0f\u0b15 \u0b2e\u0b3f\u0b28\u0b3f\u0b1f",
        "\u0b2e\u0b4b \u0b15\u0b25\u0b3e \u0b36\u0b41\u0b23",
        "\u0ba8\u0bbf\u0bb1\u0bc1\u0ba4\u0bcd\u0ba4\u0bc1 \u0b95\u0bca\u0b9e\u0bcd\u0b9a\u0bae\u0bcd",
        "\u0ba8\u0bbf\u0bb1\u0bc1\u0ba4\u0bcd\u0ba4\u0bc1 \u0b92\u0bb0\u0bc1 \u0ba8\u0bbf\u0bae\u0bbf\u0b9f\u0bae\u0bcd",
        "\u0b8e\u0ba9\u0bcd \u0baa\u0bc7\u0b9a\u0bcd\u0b9a\u0bc8 \u0b95\u0bc7\u0bb3\u0bc1\u0b99\u0bcd\u0b95\u0bb3\u0bcd",
        "\u0c12\u0c15 \u0c28\u0c3f\u0c2e\u0c3f\u0c37\u0c02",
        "\u0c28\u0c3e \u0c2e\u0c3e\u0c1f \u0c35\u0c3f\u0c28\u0c41",
        "\u0c06\u0c2a\u0c41 \u0c06\u0c2a\u0c41",
        "\u0ca8\u0ca8\u0ccd\u0ca8 \u0cae\u0cbe\u0ca4\u0cc1 \u0c95\u0cc7\u0cb3\u0cbf",
        "\u0ca8\u0cbf\u0cb2\u0ccd\u0cb2\u0cbf \u0c92\u0c82\u0ca6\u0cc1 \u0ca8\u0cbf\u0cae\u0cbf\u0cb7",
        "\u0d0e\u0d28\u0d4d\u0d31\u0d46 \u0d15\u0d3e\u0d30\u0d4d\u0d2f\u0d02 \u0d15\u0d47\u0d7e\u0d15\u0d4d\u0d15\u0d42",
        "\u0d12\u0d30\u0d41 \u0d2e\u0d3f\u0d28\u0d3f\u0d1f\u0d4d",
        "\u0645\u06cc\u0631\u06cc \u0628\u0627\u062a \u0633\u0646\u0648",
        "\u063a\u0644\u0637 \u0646\u0645\u0628\u0631",
    )
)

NON_MEANINGFUL_TOKENS = frozenset((*NON_INTERRUPTIVE_TOKENS, *GREETING_TOKENS))
NON_MEANINGFUL_PHRASES = frozenset((*NON_INTERRUPTIVE_PHRASES, *GREETING_PHRASES))


@dataclass(frozen=True)
class LanguageLockIntent:
    action: str  # "lock", "unlock", or "none"
    target_language_code: Optional[str]
    confidence: str
    matched_phrase: Optional[str]

@dataclass(frozen=True)
class TranscriptionIntent:
    category: str
    normalized_text: str
    tokens: tuple[str, ...]
    meaningful_tokens: tuple[str, ...]
    hard_stop_match: str | None = None
    language_lock: LanguageLockIntent | None = None

    @property
    def meaningful_word_count(self) -> int:
        return len(self.meaningful_tokens)


def looks_like_laughter(token: str) -> bool:
    if not token:
        return False

    squashed = REPEATED_CHAR_RE.sub(r"\1", token)
    if squashed in {"ha", "he", "hi", "ho", "hu"}:
        return True
    if squashed in {"\u0939\u093e", "\u0ab9\u0abe"}:
        return True

    return token in {
        "haha",
        "hahaha",
        "hehe",
        "hehehe",
        "lol",
        "lmao",
        "\u0939\u093e\u0939\u093e",
        "\u0ab9\u0abe\u0ab9\u0abe",
    }


def _contains_phrase(text: str, phrases: frozenset[str]) -> str | None:
    if not text:
        return None

    haystack = f" {text} "
    for phrase in phrases:
        if phrase and f" {phrase} " in haystack:
            return phrase
    return None


def is_low_signal_greeting(text: str, *, max_words: int = 3) -> bool:
    intent = classify_transcription_intent(text)
    if intent.category != "ignore":
        return False
    if not intent.tokens or len(intent.tokens) > max_words:
        return False
    normalized_text = intent.normalized_text
    if normalized_text in GREETING_PHRASES:
        return True
    return all(token in GREETING_TOKENS for token in intent.tokens)


def classify_transcription_intent(text: str, *, ignore_max_words: int = 6) -> TranscriptionIntent:
    tokens = tuple(normalize_tokens(text))
    normalized_text = " ".join(tokens)

    if not tokens:
        return TranscriptionIntent(
            category="ignore",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=(),
        )

    # ── Language lock / unlock must be checked FIRST ──
    # Unlock phrases like "stop language lock" contain the hard-stop token
    # "stop", so they would be mis-classified if hard_stop ran first.
    lock_intent = detect_language_lock_intent(normalized_text)
    if lock_intent.action != "none":
        return TranscriptionIntent(
            category="language_control",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=tokens,
            language_lock=lock_intent,
        )

    hard_stop_phrase = _contains_phrase(normalized_text, HARD_STOP_PHRASES)
    if hard_stop_phrase:
        return TranscriptionIntent(
            category="hard_stop",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=tokens,
            hard_stop_match=hard_stop_phrase,
        )

    if any(token in HARD_STOP_TOKENS for token in tokens):
        matched = next(token for token in tokens if token in HARD_STOP_TOKENS)
        return TranscriptionIntent(
            category="hard_stop",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=tokens,
            hard_stop_match=matched,
        )

    if normalized_text in NON_MEANINGFUL_PHRASES:
        return TranscriptionIntent(
            category="ignore",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=(),
        )

    if len(tokens) <= ignore_max_words and all(
        token in NON_MEANINGFUL_TOKENS or looks_like_laughter(token) for token in tokens
    ):
        return TranscriptionIntent(
            category="ignore",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=(),
        )

    meaningful_tokens = tuple(
        token
        for token in tokens
        if token not in NON_MEANINGFUL_TOKENS and not looks_like_laughter(token)
    )

    if not meaningful_tokens:
        return TranscriptionIntent(
            category="ignore",
            normalized_text=normalized_text,
            tokens=tokens,
            meaningful_tokens=(),
        )

    return TranscriptionIntent(
        category="meaningful",
        normalized_text=normalized_text,
        tokens=tokens,
        meaningful_tokens=meaningful_tokens,
    )


def is_noncommittal_acknowledgement(
    text_or_intent: str | TranscriptionIntent,
    *,
    max_words: int = 4,
) -> bool:
    intent = (
        text_or_intent
        if isinstance(text_or_intent, TranscriptionIntent)
        else classify_transcription_intent(text_or_intent)
    )
    if intent.category != "ignore":
        return False
    if not intent.tokens or len(intent.tokens) > max_words:
        return False
    if intent.normalized_text in GREETING_PHRASES:
        return False
    if all(token in GREETING_TOKENS for token in intent.tokens):
        return False
    return all(token in NON_INTERRUPTIVE_TOKENS or looks_like_laughter(token) for token in intent.tokens)
