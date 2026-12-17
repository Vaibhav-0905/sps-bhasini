const speech = require('@google-cloud/speech');
const textToSpeech = require('@google-cloud/text-to-speech');
const {
  BEST_TTS_VOICE_DEFAULTS,
  canonicalizeLanguageCode,
  DEFAULT_LANGUAGE,
  DYNAMIC_LANGUAGE,
  resolveVoiceProfileHint,
} = require('./languageConfig');

const GOOGLE_TTS_LANGUAGE_MAP = {
  'od-IN': 'or-IN',
};
const GOOGLE_STT_LANGUAGE_MAP = {
  'od-IN': 'or-IN',
};
const TTS_FALLBACK_LANGUAGE = process.env.GOOGLE_TTS_FALLBACK_LANGUAGE || DEFAULT_LANGUAGE;
const GOOGLE_STT_MODELS = String(process.env.GOOGLE_STT_MODELS || 'telephony_short,telephony,latest_short,default')
  .split(',')
  .map((value) => value.trim())
  .filter(Boolean);
const GOOGLE_STT_DYNAMIC_MODELS = String(process.env.GOOGLE_STT_DYNAMIC_MODELS || 'telephony_short,telephony,default')
  .split(',')
  .map((value) => value.trim())
  .filter(Boolean);
const GOOGLE_TTS_PREFERRED_FAMILY = String(process.env.GOOGLE_TTS_PREFERRED_FAMILY || 'Chirp3-HD,Chirp-HD')
  .split(',')
  .map((value) => value.trim())
  .filter(Boolean);
const GOOGLE_TTS_DEFAULT_SPEAKER = process.env.GOOGLE_TTS_DEFAULT_SPEAKER || 'Aoede';
const GOOGLE_TTS_SAMPLE_RATE_HZ = Number(process.env.GOOGLE_TTS_SAMPLE_RATE_HZ || 8000);
const GOOGLE_TTS_STREAM_SAMPLE_RATE_HZ = Number(process.env.GOOGLE_TTS_STREAM_SAMPLE_RATE_HZ || 8000);
const GOOGLE_VOICE_NAME_PATTERN = /-(Chirp3-HD|Chirp-HD|Wavenet|Neural2|Standard)-/i;
const GOOGLE_VOICE_SPEAKER_PATTERN = /-([A-Za-z0-9]+)$/;

let speechClient = null;
let textToSpeechClient = null;
const voiceCache = new Map();
const voiceSelectionCache = new Map();
const DEFAULT_SPEECH_CLIENT_FACTORY = () => new speech.v1.SpeechClient();
const DEFAULT_TEXT_TO_SPEECH_CLIENT_FACTORY = () => new textToSpeech.v1.TextToSpeechClient();
let speechClientFactory = DEFAULT_SPEECH_CLIENT_FACTORY;
let textToSpeechClientFactory = DEFAULT_TEXT_TO_SPEECH_CLIENT_FACTORY;

function getSpeechClient() {
  if (!speechClient) {
    speechClient = speechClientFactory();
  }
  return speechClient;
}

function getTextToSpeechClient() {
  if (!textToSpeechClient) {
    textToSpeechClient = textToSpeechClientFactory();
  }
  return textToSpeechClient;
}

function setSpeechClientFactoryForTests(factory) {
  speechClient = null;
  speechClientFactory = typeof factory === 'function' ? factory : DEFAULT_SPEECH_CLIENT_FACTORY;
}

function resetSpeechClientFactoryForTests() {
  speechClient = null;
  speechClientFactory = DEFAULT_SPEECH_CLIENT_FACTORY;
}

function setTextToSpeechClientFactoryForTests(factory) {
  textToSpeechClient = null;
  textToSpeechClientFactory = typeof factory === 'function' ? factory : DEFAULT_TEXT_TO_SPEECH_CLIENT_FACTORY;
}

function resetTextToSpeechClientFactoryForTests() {
  textToSpeechClient = null;
  textToSpeechClientFactory = DEFAULT_TEXT_TO_SPEECH_CLIENT_FACTORY;
}

function normalizeGoogleTtsLanguage(language) {
  const canonical = canonicalizeLanguageCode(
    language === DYNAMIC_LANGUAGE ? DEFAULT_LANGUAGE : language,
    DEFAULT_LANGUAGE
  );
  return GOOGLE_TTS_LANGUAGE_MAP[canonical] || canonical || DEFAULT_LANGUAGE;
}

function normalizeGoogleSttLanguage(language) {
  const canonical = canonicalizeLanguageCode(
    language === DYNAMIC_LANGUAGE ? DEFAULT_LANGUAGE : language,
    DEFAULT_LANGUAGE
  );
  return GOOGLE_STT_LANGUAGE_MAP[canonical] || canonical || DEFAULT_LANGUAGE;
}

function normalizeGoogleLanguage(language) {
  return normalizeGoogleTtsLanguage(language);
}

function getTtsLanguageCandidates(language) {
  const normalized = normalizeGoogleTtsLanguage(language);
  const candidates = [];
  for (const code of [normalized, TTS_FALLBACK_LANGUAGE, DEFAULT_LANGUAGE]) {
    if (code && !candidates.includes(code)) {
      candidates.push(code);
    }
  }
  return candidates;
}

function getVoiceEnvOverride(language) {
  const normalized = normalizeGoogleTtsLanguage(language);
  const scopedKey = `GOOGLE_TTS_VOICE_${normalized.toUpperCase().replace(/[^A-Z0-9]/g, '_')}`;
  return process.env[scopedKey] || process.env.GOOGLE_TTS_VOICE_NAME || null;
}

function looksLikeGoogleVoiceName(value) {
  return GOOGLE_VOICE_NAME_PATTERN.test(String(value || '').trim());
}

function extractVoiceSpeakerName(value) {
  const name = String(value || '').trim();
  if (!name) return null;
  const match = name.match(GOOGLE_VOICE_SPEAKER_PATTERN);
  return match ? match[1] : null;
}

function buildPreferredVoiceNames(language, voiceSeed) {
  const normalizedLanguage = normalizeGoogleTtsLanguage(language);
  const candidates = [];
  const exactSeed = String(voiceSeed || '').trim();
  const profileHint = resolveVoiceProfileHint(exactSeed);
  const languageDefaults = BEST_TTS_VOICE_DEFAULTS[normalizedLanguage];

  if (exactSeed && looksLikeGoogleVoiceName(exactSeed) && exactSeed.startsWith(`${normalizedLanguage}-`)) {
    candidates.push(exactSeed);
  }

  const extractedSpeaker = extractVoiceSpeakerName(exactSeed);
  if (extractedSpeaker && normalizedLanguage) {
    candidates.push(`${normalizedLanguage}-Chirp3-HD-${extractedSpeaker}`);
  }

  if (profileHint && languageDefaults?.[profileHint]) {
    candidates.push(languageDefaults[profileHint]);
  }

    // Push gendered fallbacks in hint-respecting order so male agents always get Schedar,
  // female agents always get Sulafat, even when exact name lookup fails.
  const defaultProfile = (process.env.VOICE_TTS_PROFILE || 'male').toLowerCase();
  const preferredGender = profileHint || defaultProfile;
  if (preferredGender === 'female') {
    if (languageDefaults?.female) candidates.push(languageDefaults.female);
    if (languageDefaults?.male)   candidates.push(languageDefaults.male);
  } else {
    // Default: male-first (Schedar)
    if (languageDefaults?.male)   candidates.push(languageDefaults.male);
    if (languageDefaults?.female) candidates.push(languageDefaults.female);
  }

  return [...new Set(candidates.filter(Boolean))];
}

function stableHash(input) {
  let hash = 0;
  const text = String(input || '');
  for (let i = 0; i < text.length; i += 1) {
    hash = ((hash << 5) - hash + text.charCodeAt(i)) | 0;
  }
  return Math.abs(hash);
}

async function listVoicesForLanguage(language) {
  const normalized = normalizeGoogleTtsLanguage(language);
  if (!voiceCache.has(normalized)) {
    voiceCache.set(normalized, (async () => {
      const client = getTextToSpeechClient();
      const [response] = await client.listVoices({ languageCode: normalized });
      return response.voices || [];
    })());
  }
  return voiceCache.get(normalized);
}

function rankVoiceNames(voices) {
  return [...voices].sort((left, right) => {
    const leftName = left.name || '';
    const rightName = right.name || '';
    for (const family of GOOGLE_TTS_PREFERRED_FAMILY) {
      const leftMatch = leftName.includes(family) ? 1 : 0;
      const rightMatch = rightName.includes(family) ? 1 : 0;
      if (leftMatch !== rightMatch) return rightMatch - leftMatch;
    }
    return leftName.localeCompare(rightName);
  });
}

async function resolveVoiceSelection(language, voiceSeed = '') {
  const cacheKey = `${normalizeGoogleTtsLanguage(language)}|${voiceSeed || ''}`;
  if (voiceSelectionCache.has(cacheKey)) {
    return voiceSelectionCache.get(cacheKey);
  }

  const selectionPromise = (async () => {
    const overrideName = getVoiceEnvOverride(language);

    for (const candidateLanguage of getTtsLanguageCandidates(language)) {
      const voices = await listVoicesForLanguage(candidateLanguage);
      if (!voices.length) continue;

      const ranked = rankVoiceNames(voices);
      if (overrideName) {
        const exact = ranked.find((voice) => voice.name === overrideName);
        if (exact) {
          return { languageCode: candidateLanguage, name: exact.name };
        }
      }

      const preferredNames = buildPreferredVoiceNames(candidateLanguage, voiceSeed);
      for (const preferredName of preferredNames) {
        const exact = ranked.find((voice) => voice.name === preferredName);
        if (exact) {
          return { languageCode: candidateLanguage, name: exact.name };
        }
      }

      if (voiceSeed && looksLikeGoogleVoiceName(voiceSeed)) {
        const exactSeed = ranked.find((voice) => voice.name === voiceSeed);
        if (exactSeed) {
          return { languageCode: candidateLanguage, name: exactSeed.name };
        }
      }

      const preferredSpeaker = ranked.find((voice) => voice.name.endsWith(`-${GOOGLE_TTS_DEFAULT_SPEAKER}`));
      if (!voiceSeed && preferredSpeaker) {
        return { languageCode: candidateLanguage, name: preferredSpeaker.name };
      }

      const pool = ranked.filter((voice) => {
        const name = voice.name || '';
        return GOOGLE_TTS_PREFERRED_FAMILY.some((family) => name.includes(family));
      });
      const candidates = pool.length ? pool : ranked;
      const index = stableHash(`${voiceSeed || candidateLanguage}:${candidateLanguage}`) % candidates.length;
      return { languageCode: candidateLanguage, name: candidates[index].name };
    }

    return {
      languageCode: DEFAULT_LANGUAGE,
      name: getVoiceEnvOverride(DEFAULT_LANGUAGE) || null,
    };
  })();

  voiceSelectionCache.set(cacheKey, selectionPromise);
  return selectionPromise;
}

async function resolveVoiceSelectionWithGenderLock(language, voiceSeed = '', lockedGender = null) {
  if (!lockedGender) {
    return resolveVoiceSelection(language, voiceSeed);
  }

  const normalizedLanguage = normalizeGoogleTtsLanguage(language);
  const cacheKey = `${normalizedLanguage}|${voiceSeed || ''}|gender:${lockedGender}`;
  
  if (voiceSelectionCache.has(cacheKey)) {
    return voiceSelectionCache.get(cacheKey);
  }

  const selectionPromise = (async () => {
    const overrideName = getVoiceEnvOverride(language);

    for (const candidateLanguage of getTtsLanguageCandidates(language)) {
      const voices = await listVoicesForLanguage(candidateLanguage);
      if (!voices.length) continue;

      const ranked = rankVoiceNames(voices);

      // a. Exact voice name from env override if it matches gender
      if (overrideName) {
        const exact = ranked.find((voice) => voice.name === overrideName);
        if (exact) {
          const lowerName = exact.name.toLowerCase();
          const isFemale = lowerName.includes('sulafat');
          const isMale = lowerName.includes('schedar');
          const isValidGender = (lockedGender === 'male' && !isFemale) || (lockedGender === 'female' && !isMale);
          if (isValidGender) {
            return { languageCode: candidateLanguage, name: exact.name };
          }
        }
      }

      // b. BEST_TTS_VOICE_DEFAULTS lookup
      const languageDefaults = BEST_TTS_VOICE_DEFAULTS[candidateLanguage];
      if (languageDefaults && languageDefaults[lockedGender]) {
        const exact = ranked.find((voice) => voice.name === languageDefaults[lockedGender]);
        if (exact) {
          return { languageCode: candidateLanguage, name: exact.name };
        }
      }

      // c. Fallback to any Chirp3-HD or Chirp-HD matching the gender suffix
      const suffix = lockedGender === 'male' ? '-Schedar' : '-Sulafat';
      const exactGenderMatch = ranked.find((voice) => {
        const name = voice.name || '';
        return (name.includes('Chirp3-HD') || name.includes('Chirp-HD')) && name.endsWith(suffix);
      });
      if (exactGenderMatch) {
        return { languageCode: candidateLanguage, name: exactGenderMatch.name };
      }

      // d. Fallback to any Chirp3-HD or Chirp-HD, deterministic alphabetical sort
      const alphaRanked = [...ranked].sort((a, b) => a.name.localeCompare(b.name));
      const fallbackChirp = alphaRanked.find((voice) => {
        const name = voice.name || '';
        return name.includes('Chirp3-HD') || name.includes('Chirp-HD');
      });
      if (fallbackChirp) {
        return { languageCode: candidateLanguage, name: fallbackChirp.name };
      }

      // e. Last resort: any voice for that language, first alphabetically
      if (alphaRanked.length > 0) {
        return { languageCode: candidateLanguage, name: alphaRanked[0].name };
      }
    }

    return {
      languageCode: DEFAULT_LANGUAGE,
      name: getVoiceEnvOverride(DEFAULT_LANGUAGE) || null,
    };
  })();

  voiceSelectionCache.set(cacheKey, selectionPromise);
  return selectionPromise;
}

function getRecognitionModelCandidates() {
  return uniqueModelCandidates([...GOOGLE_STT_MODELS, 'default']);
}

function getDynamicRecognitionModelCandidates() {
  return uniqueModelCandidates([...GOOGLE_STT_DYNAMIC_MODELS, 'default']);
}

function uniqueModelCandidates(models) {
  const seen = new Set();
  const candidates = [];
  for (const model of models) {
    const value = String(model || '').trim();
    if (!value || seen.has(value)) continue;
    seen.add(value);
    candidates.push(value);
  }
  return candidates;
}

function buildRecognitionConfig(language, model) {
  const config = {
    encoding: 'LINEAR16',
    sampleRateHertz: 8000,
    languageCode: normalizeGoogleSttLanguage(language),
    enableAutomaticPunctuation: true,
    maxAlternatives: 1,
  };
  if (model && model !== 'default') {
    config.model = model;
  }
  return config;
}

function isModelCompatibilityError(err) {
  const message = String(err?.details || err?.message || '').toLowerCase();
  return err?.code === 3 && message.includes('model');
}

function stripWavHeader(audioBuffer) {
  if (!Buffer.isBuffer(audioBuffer)) {
    return Buffer.alloc(0);
  }
  if (audioBuffer.length > 44 && audioBuffer.slice(0, 4).toString('ascii') === 'RIFF') {
    return audioBuffer.slice(44);
  }
  return audioBuffer;
}

module.exports = {
  GOOGLE_TTS_SAMPLE_RATE_HZ,
  GOOGLE_TTS_STREAM_SAMPLE_RATE_HZ,
  buildRecognitionConfig,
  getDynamicRecognitionModelCandidates,
  getRecognitionModelCandidates,
  getSpeechClient,
  getTextToSpeechClient,
  isModelCompatibilityError,
  normalizeGoogleLanguage,
  normalizeGoogleSttLanguage,
  normalizeGoogleTtsLanguage,
  resetSpeechClientFactoryForTests,
  resetTextToSpeechClientFactoryForTests,
  resolveVoiceSelection,
  resolveVoiceSelectionWithGenderLock,
  setSpeechClientFactoryForTests,
  setTextToSpeechClientFactoryForTests,
  stripWavHeader,
};
