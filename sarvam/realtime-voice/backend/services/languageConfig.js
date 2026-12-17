const DEFAULT_LANGUAGE = 'en-IN';
const DYNAMIC_LANGUAGE = 'dynamic';

const SUPPORTED_LANGUAGES = Object.freeze([
  {
    code: 'en-IN',
    label: 'English',
    greeting: (name, company, customer) => `Hi ${customer}, this is ${name} calling from ${company}. How are you doing today?`,
  },
  {
    code: 'hi-IN',
    label: 'Hindi',
    greeting: (name, company, customer) => `नमस्ते ${customer}, मैं ${name} बोल रहा हूँ ${company} से। आप कैसे हैं?`,
  },
  {
    code: 'bn-IN',
    label: 'Bengali',
    greeting: (name, company, customer) => `নমস্কার ${customer}, আমি ${name} বলছি ${company} থেকে। আপনি কেমন আছেন?`,
  },
  {
    code: 'gu-IN',
    label: 'Gujarati',
    greeting: (name, company, customer) => `નમસ્તે ${customer}, હું ${name} બોલું છું ${company} થી. તમે કેમ છો?`,
  },
  {
    code: 'kn-IN',
    label: 'Kannada',
    greeting: (name, company, customer) => `ನಮಸ್ಕಾರ ${customer}, ನಾನು ${name} ${company} ಇಂದ ಕರೆ ಮಾಡುತ್ತಿದ್ದೇನೆ. ನೀವು ಹೇಗಿದ್ದೀರಿ?`,
  },
  {
    code: 'ml-IN',
    label: 'Malayalam',
    greeting: (name, company, customer) => `നമസ്കാരം ${customer}, ഞാൻ ${name} ആണ് ${company}യിൽ നിന്ന് വിളിക്കുന്നത്. സുഖമാണോ?`,
  },
  {
    code: 'mr-IN',
    label: 'Marathi',
    greeting: (name, company, customer) => `नमस्कार ${customer}, मी ${name} बोलतोय ${company} कडून. तुम्ही कसे आहात?`,
  },
  {
    code: 'od-IN',
    label: 'Odia',
    greeting: (name, company, customer) => `ନମସ୍କାର ${customer}, ମୁଁ ${name} ${company} ରୁ କଲ୍ କରୁଛି। ଆପଣ କେମିତି ଅଛନ୍ତି?`,
  },
  {
    code: 'pa-IN',
    label: 'Punjabi',
    greeting: (name, company, customer) => `ਸਤ ਸ੍ਰੀ ਅਕਾਲ ${customer}, ਮੈਂ ${name} ਬੋਲ ਰਿਹਾ ਹਾਂ ${company} ਤੋਂ। ਤੁਸੀਂ ਕਿਵੇਂ ਹੋ?`,
  },
  {
    code: 'ta-IN',
    label: 'Tamil',
    greeting: (name, company, customer) => `வணக்கம் ${customer}, நான் ${name} ${company} இலிருந்து அழைக்கிறேன். நீங்கள் எப்படி இருக்கிறீர்கள்?`,
  },
  {
    code: 'te-IN',
    label: 'Telugu',
    greeting: (name, company, customer) => `నమస్కారం ${customer}, నేను ${name} ${company} నుండి కాల్ చేస్తున్నాను. మీరు ఎలా ఉన్నారు?`,
  },
]);

const PRIMARY_LANGUAGE_CODES = Object.freeze([
  'en-IN',
  'hi-IN',
  'bn-IN',
  'ta-IN',
  'te-IN',
]);

const SUPPORTED_LANGUAGE_CODES = Object.freeze(SUPPORTED_LANGUAGES.map(({ code }) => code));
const SUPPORTED_LANGUAGE_SET = new Set(SUPPORTED_LANGUAGE_CODES);
const ACCEPTED_LANGUAGE_CODES = Object.freeze([...SUPPORTED_LANGUAGE_CODES, DYNAMIC_LANGUAGE]);
const LANGUAGE_CODE_ALIASES = Object.freeze({
  dynamic: DYNAMIC_LANGUAGE,
  'en-in': 'en-IN',
  'hi-in': 'hi-IN',
  'bn-in': 'bn-IN',
  'gu-in': 'gu-IN',
  'kn-in': 'kn-IN',
  'ml-in': 'ml-IN',
  'mr-in': 'mr-IN',
  'od-in': 'od-IN',
  'or-in': 'od-IN',
  'pa-in': 'pa-IN',
  'pa-guru-in': 'pa-IN',
  'ta-in': 'ta-IN',
  'te-in': 'te-IN',
});

const LANGUAGE_NAMES = Object.freeze(
  Object.fromEntries(SUPPORTED_LANGUAGES.map(({ code, label }) => [code, label]))
);

const GREETING_TEMPLATES = Object.freeze(
  Object.fromEntries(SUPPORTED_LANGUAGES.map(({ code, greeting }) => [code, greeting]))
);

const BEST_TTS_VOICE_DEFAULTS = Object.freeze({
  'en-IN': Object.freeze({
    female: 'en-IN-Chirp3-HD-Sulafat',
    male: 'en-IN-Chirp3-HD-Schedar',
  }),
  'hi-IN': Object.freeze({
    female: 'hi-IN-Chirp3-HD-Sulafat',
    male: 'hi-IN-Chirp3-HD-Schedar',
  }),
  'bn-IN': Object.freeze({
    female: 'bn-IN-Chirp3-HD-Sulafat',
    male: 'bn-IN-Chirp3-HD-Schedar',
  }),
  'ta-IN': Object.freeze({
    female: 'ta-IN-Chirp3-HD-Sulafat',
    male: 'ta-IN-Chirp3-HD-Schedar',
  }),
  'te-IN': Object.freeze({
    female: 'te-IN-Chirp3-HD-Sulafat',
    male: 'te-IN-Chirp3-HD-Schedar',
  }),
  'kn-IN': Object.freeze({
    female: 'kn-IN-Chirp3-HD-Sulafat',
    male: 'kn-IN-Chirp3-HD-Schedar',
  }),
  'ml-IN': Object.freeze({
    female: 'ml-IN-Chirp3-HD-Sulafat',
    male: 'ml-IN-Chirp3-HD-Schedar',
  }),
  'gu-IN': Object.freeze({
    female: 'gu-IN-Chirp3-HD-Sulafat',
    male: 'gu-IN-Chirp3-HD-Schedar',
  }),
  'pa-IN': Object.freeze({
    female: 'pa-IN-Chirp3-HD-Sulafat',
    male: 'pa-IN-Chirp3-HD-Schedar',
  }),
  'mr-IN': Object.freeze({
    female: 'mr-IN-Chirp3-HD-Sulafat',
    male: 'mr-IN-Chirp3-HD-Schedar',
  }),
  // Odia: Google maps od-IN → or-IN internally, so candidateLanguage will be or-IN
  'or-IN': Object.freeze({
    female: 'or-IN-Chirp3-HD-Sulafat',
    male: 'or-IN-Chirp3-HD-Schedar',
  }),
});


const VOICE_PROFILE_ALIASES = Object.freeze({
  male: 'male',
  female: 'female',
  schedar: 'male',
  sulafat: 'female',
  kabir: 'male',
  advait: 'male',
  varun: 'male',
  tarun: 'male',
  anand: 'male',
  amit: 'male',
  dev: 'male',
  rahul: 'male',
  rohan: 'male',
  shreya: 'female',
  kavya: 'female',
  priya: 'female',
  ritu: 'female',
  neha: 'female',
  meera: 'female',
  simran: 'female',
});

function isSupportedLanguage(language) {
  const normalized = canonicalizeLanguageCode(language, DEFAULT_LANGUAGE);
  return normalized === DYNAMIC_LANGUAGE || SUPPORTED_LANGUAGE_SET.has(normalized);
}

function canonicalizeLanguageCode(language, fallback = null) {
  const raw = String(language || '').trim();
  if (!raw) return fallback;
  const mapped = LANGUAGE_CODE_ALIASES[raw.toLowerCase()];
  return mapped || raw || fallback;
}

function resolveVoiceProfileHint(voiceSeed) {
  const normalized = String(voiceSeed || '').trim().toLowerCase();
  return normalized ? VOICE_PROFILE_ALIASES[normalized] || null : null;
}

module.exports = {
  ACCEPTED_LANGUAGE_CODES,
  BEST_TTS_VOICE_DEFAULTS,
  canonicalizeLanguageCode,
  DEFAULT_LANGUAGE,
  DYNAMIC_LANGUAGE,
  GREETING_TEMPLATES,
  LANGUAGE_NAMES,
  PRIMARY_LANGUAGE_CODES,
  SUPPORTED_LANGUAGE_CODES,
  SUPPORTED_LANGUAGES,
  isSupportedLanguage,
  resolveVoiceProfileHint,
};
