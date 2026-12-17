/**
 * twilioStream.js - Production-grade voice agent with streaming STT/TTS
 *
 * Pipeline: Twilio audio → Streaming STT (WebSocket) → Gemini LLM (streaming)
 *         → Streaming TTS (WebSocket) → Twilio playback
 *
 * Features: barge-in, auto-reconnect, sync fallback, pipelined TTS
 */

const WebSocket = require('ws');
const twilio = require('twilio');
const path = require('path');
const fs = require('fs');
const { StreamingSTT } = require('./sttStreaming');
const { StreamingTTS } = require('./ttsStreaming');
const {
  canonicalizeLanguageCode,
  DEFAULT_LANGUAGE,
  DYNAMIC_LANGUAGE,
  LANGUAGE_NAMES,
  SUPPORTED_LANGUAGE_CODES,
  resolveVoiceProfileHint,
} = require('./languageConfig');
const { resolvePreferredTranscriptionLanguage } = require('./callLanguage');
const { LanguageDetectionSession } = require('./languageDetector');
const { normalizeSpeechForLocale } = require('./speechSurface');

// Feature flag: set ENABLE_STREAMING=false to fall back to sync STT/TTS
const ENABLE_STREAMING = String(process.env.ENABLE_STREAMING || 'true').toLowerCase() !== 'false';
console.log(`[Config] Streaming mode: ${ENABLE_STREAMING ? 'ON (Google streaming STT/TTS)' : 'OFF (sync fallback)'}`);

const CALLS_DIR = path.join(__dirname, '..', 'data', 'calls');
const RECORDINGS_DIR = path.join(__dirname, '..', 'data', 'recordings');
if (!fs.existsSync(CALLS_DIR)) fs.mkdirSync(CALLS_DIR, { recursive: true });
if (!fs.existsSync(RECORDINGS_DIR)) fs.mkdirSync(RECORDINGS_DIR, { recursive: true });

/**
 * Save the mixed (user + agent) audio as a single-channel WAV file.
 *
 * User audio is captured continuously as raw mulaw chunks (1 byte = 1 sample @ 8kHz).
 * Agent audio chunks carry a wall-clock timestamp offset (in mulaw samples from call start).
 * Both timelines share the same 8kHz clock, so we can align them precisely.
 */
function saveRecording(callSid, userChunks, agentChunks, callDurationMs) {
  if (!callSid) return null;
  try {
    const userMulaw = Buffer.concat(userChunks);
    const userPcm = mulawToPcm(userMulaw);

    // Total length = max(user stream length, latest agent chunk end), in PCM bytes (2 bytes/sample)
    let maxAgentSampleEnd = 0;
    for (const chunk of agentChunks) {
      const end = chunk.offsetSamples + chunk.payload.length; // samples
      if (end > maxAgentSampleEnd) maxAgentSampleEnd = end;
    }
    const maxAgentPcmLen = maxAgentSampleEnd * 2; // samples → PCM bytes
    const maxLen = Math.max(userPcm.length, maxAgentPcmLen);

    // Build agent PCM buffer, placing each chunk at its wall-clock-aligned byte offset
    const agentPcm = Buffer.alloc(maxLen, 0);
    for (const chunk of agentChunks) {
      const pcmSlice = mulawToPcm(chunk.payload);
      const destByteOffset = chunk.offsetSamples * 2; // sample index → PCM byte index
      if (destByteOffset + pcmSlice.length <= agentPcm.length) {
        pcmSlice.copy(agentPcm, destByteOffset);
      } else {
        // Clip to buffer boundary if agent audio slightly exceeds call duration
        const allowedLen = agentPcm.length - destByteOffset;
        if (allowedLen > 0) pcmSlice.copy(agentPcm, destByteOffset, 0, allowedLen);
      }
    }

    // Pad user PCM to match total length
    const finalUserPcm = Buffer.alloc(maxLen, 0);
    userPcm.copy(finalUserPcm, 0);

    // Additive mix, clamped to int16 range
    const mixed = Buffer.alloc(maxLen);
    for (let i = 0; i < maxLen; i += 2) {
      const uSample = finalUserPcm.readInt16LE(i);
      const aSample = agentPcm.readInt16LE(i);
      let sum = uSample + aSample;
      if (sum > 32767) sum = 32767;
      if (sum < -32768) sum = -32768;
      mixed.writeInt16LE(sum, i);
    }

    const wav = createWavBuffer(mixed, 8000, 1, 16);

    // Trim trailing silence — find last non-silent sample (threshold ~50)
    let trimEnd = mixed.length;
    const SILENCE_TRIM_THRESHOLD = 50;
    while (trimEnd > 2) {
      const sample = Math.abs(mixed.readInt16LE(trimEnd - 2));
      if (sample > SILENCE_TRIM_THRESHOLD) break;
      trimEnd -= 2;
    }
    // Keep at least 0.5s of audio even if all silent (4000 samples × 2 bytes)
    trimEnd = Math.max(trimEnd, Math.min(8000, mixed.length));
    const trimmedPcm = mixed.slice(0, trimEnd);
    const trimmedWav = createWavBuffer(trimmedPcm, 8000, 1, 16);

    const filePath = path.join(RECORDINGS_DIR, `${callSid}.wav`);
    fs.writeFileSync(filePath, trimmedWav);
    console.log(`[Stream] 🎙️ Recording saved: ${filePath} (${(trimmedWav.length / 1024).toFixed(0)} KB, trimmed from ${(wav.length / 1024).toFixed(0)} KB)`);
    return filePath;
  } catch (err) {
    console.error('[Stream] saveRecording error:', err.message);
    return null;
  }
}

function saveCallLog({ callSid, agentId, userId, agentName, userName, language, durationMs, conversationHistory, endReason, recordingPath, performance, trace }) {
  if (!callSid) return;
  try {
    const dialogue = conversationHistory
      .filter(t => t.role === 'user' || t.role === 'model')
      .map(t => ({
        speaker: t.role === 'user' ? 'user' : 'agent',
        text: t.parts?.[0]?.text || '',
        language: t.metadata?.language || null,
        source: t.metadata?.source || null,
        atMs: Number.isFinite(t.metadata?.atMs) ? t.metadata.atMs : null,
      }));
    const resolvedCallLanguage = resolvePreferredTranscriptionLanguage({ language, dialogue }, language || DEFAULT_LANGUAGE);

    const record = {
      callSid,
      agentId: agentId || null,
      userId: userId || null,
      agentName: agentName || null,
      userName: userName || null,
      language: resolvedCallLanguage,
      startedAt: new Date(Date.now() - durationMs).toISOString(),
      endedAt: new Date().toISOString(),
      durationSeconds: Math.round(durationMs / 1000),
      endReason: endReason || 'unknown',
      turnCount: dialogue.filter(d => d.speaker === 'user').length,
      recordingPath: recordingPath || null,
      recordingReady: !!recordingPath,
      performance: performance || null,
      trace: Array.isArray(trace) ? trace : [],
      dialogue,
    };

    const filePath = path.join(CALLS_DIR, `${callSid}.json`);
    fs.writeFileSync(filePath, JSON.stringify(record, null, 2));
    console.log(`[Stream] 💾 Call log saved: ${filePath}`);
  } catch (err) {
    console.error('[Stream] saveCallLog error:', err.message);
  }
}
const {
  speechToText,
  speechToTextWithMetadata,
  generateResponse,
  generateResponseStream,
  textToSpeech,
  mulawToPcm,
  pcmToMulaw,
  createWavBuffer,
  buildLanguageInstruction,
} = require('./voiceAgent');
const {
  buildAgentWorkflowPromptBlock,
  findAgentById,
} = require('./agentCatalog');

function getUsersData(agent) {
  const usersFile = path.join(__dirname, '..', 'data', 'users', agent.userDbFile);
  if (!fs.existsSync(usersFile)) return [];
  const data = JSON.parse(fs.readFileSync(usersFile, 'utf-8'));
  return data.users || [];
}

// ─── FIX: readPositiveIntEnv MUST be defined before the threshold constants ───
function readPositiveIntEnv(name, fallback) {
  const parsed = Number(process.env[name]);
  return Number.isFinite(parsed) && parsed > 0 ? Math.floor(parsed) : fallback;
}

function readPositiveNumberEnv(name, fallback) {
  const parsed = Number(process.env[name]);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback;
}

function decodeMulawByte(byte) {
  const BIAS = 0x84;
  let ulaw = ~byte & 0xff;
  const sign = ulaw & 0x80;
  const exp = (ulaw >> 4) & 0x07;
  const mantissa = ulaw & 0x0f;
  let sample = ((mantissa << 3) + BIAS) << exp;
  sample -= BIAS;
  return sign !== 0 ? -sample : sample;
}

const MULAW_PCM_LOOKUP = Int16Array.from({ length: 256 }, (_, index) => decodeMulawByte(index));

function getMulawRms(mulawBuffer) {
  if (!mulawBuffer?.length) return 0;
  let sum = 0;
  for (let i = 0; i < mulawBuffer.length; i += 1) {
    const sample = MULAW_PCM_LOOKUP[mulawBuffer[i]];
    sum += sample * sample;
  }
  return Math.sqrt(sum / mulawBuffer.length);
}

// ─── Thresholds ──────────────────────────────────────────────────────────────
const RMS_THRESHOLD = readPositiveIntEnv('VOICE_RMS_THRESHOLD', 300);
const DYNAMIC_RMS_MULTIPLIER = readPositiveNumberEnv('VOICE_DYNAMIC_RMS_MULTIPLIER', 2.2);
const DYNAMIC_RMS_MARGIN = readPositiveIntEnv('VOICE_DYNAMIC_RMS_MARGIN', 180);
const RELEASE_RMS_MULTIPLIER = readPositiveNumberEnv('VOICE_RELEASE_RMS_MULTIPLIER', 1.35);
const SILENCE_AFTER_MS = readPositiveIntEnv('VOICE_SILENCE_AFTER_MS', 350);
const MIN_SPEECH_CHUNKS = readPositiveIntEnv('VOICE_MIN_SPEECH_CHUNKS', 3);
const SPEECH_CONFIRM_CHUNKS = readPositiveIntEnv('VOICE_SPEECH_CONFIRM_CHUNKS', 4);
const SPEECH_PREROLL_CHUNKS = readPositiveIntEnv('VOICE_SPEECH_PREROLL_CHUNKS', 8);
const MAX_AGENT_SENTENCES = readPositiveIntEnv('VOICE_MAX_AGENT_SENTENCES', 4);
const MAX_AGENT_WORDS = readPositiveIntEnv('VOICE_MAX_AGENT_WORDS', 60);
const MAX_AGENT_CHARS = readPositiveIntEnv('VOICE_MAX_AGENT_CHARS', 400);
const IDLE_SILENCE_MS = readPositiveIntEnv('VOICE_IDLE_SILENCE_MS', 10000);
const MAX_IDLE_REENGAGEMENTS = readPositiveIntEnv('VOICE_MAX_IDLE_REENGAGEMENTS', 3);
const SYNC_TTS_POLL_MS = readPositiveIntEnv('VOICE_SYNC_TTS_POLL_MS', 10);
const DYNAMIC_DETECTION_WAIT_MS = readPositiveIntEnv('VOICE_DYNAMIC_DETECTION_WAIT_MS', 200);
const INTERIM_ACTIVITY_MIN_CHARS = readPositiveIntEnv('VOICE_INTERIM_ACTIVITY_MIN_CHARS', 2);
const INTERIM_FINALIZE_FALLBACK_MS = readPositiveIntEnv('VOICE_INTERIM_FINALIZE_FALLBACK_MS', 700);
const IDLE_REENGAGEMENT_GRACE_MS = readPositiveIntEnv(
  'VOICE_IDLE_REENGAGEMENT_GRACE_MS',
  Math.max(1200, Math.min(2500, Math.floor(IDLE_SILENCE_MS / 2)))
);
const STREAMING_FINAL_GRACE_MS = readPositiveIntEnv('VOICE_STREAMING_FINAL_GRACE_MS', 1200);
const MIN_INTERIM_PROMOTION_CHARS = readPositiveIntEnv('VOICE_MIN_INTERIM_PROMOTION_CHARS', 8);
const TURN_LANGUAGE_PROBE_WAIT_MS = readPositiveIntEnv('VOICE_TURN_LANGUAGE_PROBE_WAIT_MS', 450);

let twilioClient = null;
function getTwilioClient() {
  if (twilioClient) return twilioClient;
  const accountSid = process.env.TWILIO_ACCOUNT_SID;
  const authToken = process.env.TWILIO_AUTH_TOKEN;
  if (!accountSid || !authToken) return null;
  twilioClient = twilio(accountSid, authToken);
  return twilioClient;
}

async function endTwilioCall(callSid) {
  if (!callSid) return false;
  const client = getTwilioClient();
  if (!client) return false;
  try {
    await client.calls(callSid).update({ status: 'completed' });
    console.log(`[Stream] Call ${callSid} ended by backend`);
    return true;
  } catch (err) {
    console.error('[Stream] endTwilioCall error:', err.message);
    return false;
  }
}



function getTimeGreeting() {
  const hour = new Date().getHours();
  if (hour < 12) return 'Good morning';
  if (hour < 17) return 'Good afternoon';
  return 'Good evening';
}

function getUserName(user) {
  const name = String(user?.name || '').trim();
  return name || 'the account holder';
}

function getUserFirstName(user) {
  const full = getUserName(user);
  return full.split(/\s+/)[0] || 'there';
}

function normalizeText(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\s]+/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

function normalizeSwitchText(text) {
  return String(text || '')
    .toLowerCase()
    .replace(/[^\p{L}\p{M}\p{N}\s]+/gu, ' ')
    .replace(/\s+/g, ' ')
    .trim();
}

const LANGUAGE_SWITCH_ALIASES = Object.freeze({
  'en-IN': ['english', 'inglish', 'angrezi', 'अंग्रेजी', 'अंग्रेज़ी'],
  'hi-IN': ['hindi', 'हिंदी', 'हिन्दी'],
  'bn-IN': ['bengali', 'bangla', 'বাংলা'],
  'gu-IN': ['gujarati', 'ગુજરાતી'],
  'kn-IN': ['kannada', 'ಕನ್ನಡ'],
  'ml-IN': ['malayalam', 'മലയാളം'],
  'mr-IN': ['marathi', 'मराठी'],
  'od-IN': ['odia', 'oriya', 'ଓଡ଼ିଆ', 'ଓଡିଆ'],
  'pa-IN': ['punjabi', 'ਪੰਜਾਬੀ'],
  'ta-IN': ['tamil', 'தமிழ்'],
  'te-IN': ['telugu', 'తెలుగు'],
});

const LANGUAGE_SWITCH_ALIAS_FALLBACKS = Object.freeze({
  'en-IN': [
    'englis',
    'ingreji',
    'ingrezi',
    '\u0907\u0902\u0917\u094d\u0932\u093f\u0936',
    '\u0907\u0902\u0917\u0932\u093f\u0936',
    '\u0907\u0902\u0917\u094d\u0932\u0940\u0936',
  ],
});

const LANGUAGE_SWITCH_REQUEST_KEYWORDS = Object.freeze([
  'speak',
  'talk',
  'continue',
  'switch',
  'language',
  'prefer',
  'please',
  'bol',
  'baat',
  'mein',
  'में',
  'me',
  'la',
  'alli',
  'matadi',
  'pesunga',
  'cheppu',
]);

const LANGUAGE_SWITCH_NEGATIVE_PATTERNS = Object.freeze([
  /\bwhat is\b/u,
  /\bmeaning of\b/u,
  /\bdifference between\b/u,
  /\bkya hai\b/u,
]);

const LANGUAGE_SWITCH_DISCOMFORT_PATTERNS = Object.freeze([
  /\bdon t understand\b/u,
  /\bdo not understand\b/u,
  /\bdidn t understand\b/u,
  /\bdid not understand\b/u,
  /\bcan t understand\b/u,
  /\bcannot understand\b/u,
  /\bno understand\b/u,
  /\bnot understand\b/u,
  /\bhard to understand\b/u,
  /\bsamajh nahi\b/u,
  /\bsamajh nahin\b/u,
  /\bsamjh nahi\b/u,
  /\bunderstand nahi\b/u,
  /\bdidn t get you\b/u,
  /\bdid not get you\b/u,
  /\bdon t get you\b/u,
  /\bdo not get you\b/u,
  /समझ नहीं/u,
  /अंडरस्टैंड/u,
  /अंडरस्टेंड/u,
  /डोंट/u,
  /डोन्ट/u,
  /डॉनट/u,
  /डॉन्टी/u,
  /डोनटी/u,
]);

const INTRO_REPETITION_PATTERNS = Object.freeze([
  /\bthis is\b/u,
  /\bi am\b/u,
  /\bi m\b/u,
  /\bcalling from\b/u,
  /\bspeaking from\b/u,
  /\bcollections? department\b/u,
  /\baccount holder\b/u,
  /बोल रहा/u,
  /बोल रही/u,
  /कॉल कर/u,
]);

const PERSONA_CHALLENGE_PATTERNS = Object.freeze([
  /\brobot\b/u,
  /\brobotic\b/u,
  /\bai\b/u,
  /\bbot\b/u,
  /\bhuman agent\b/u,
  /\bnot an ai\b/u,
  /\bnot ai\b/u,
  /\bnot human\b/u,
]);

const BACKCHANNEL_PHRASES = new Set([
  'yes',
  'yeah',
  'yup',
  'ok',
  'okay',
  'alright',
  'right',
  'sure',
  'haan',
  'han',
  'haan ji',
  'han ji',
  'ji',
  'ji boliye',
  'boliye',
  'hmm',
  'hm',
  'hmmm',
  'uh huh',
  'acha',
  'achha',
  'theek',
  'thik',
]);

const BUSINESS_SPEECH_REWRITES = Object.freeze([
  [/\bDOB\b/g, 'date of birth'],
  [/\bOTP\b/g, 'O T P'],
  [/\bUPI\b/g, 'U P I'],
  [/\bNEFT\b/g, 'N E F T'],
  [/\bEMI\b/g, 'E M I'],
  [/\bCVV\b/g, 'C V V'],
  [/\bSMS\b/g, 'S M S'],
  [/\bPIN\b/g, 'P I N'],
  [/\bKYC\b/g, 'K Y C'],
  [/\bIVR\b/g, 'I V R'],
]);

const DYNAMIC_GREETING_BY_LANGUAGE = Object.freeze({
  'en-IN': (name, company, customer) =>
    `Hello ${customer}, this is ${name} calling from ${company}. Please feel free to continue in whichever language is most comfortable for you.`,
  'hi-IN': (name, company, customer) =>
    `नमस्ते ${customer}, मैं ${name} बोल रहा हूँ ${company} से। आप जिस भाषा में सबसे सहज हों, उसी में बात कर सकते हैं।`,
});

const DIRECT_OPENING_TEMPLATES = Object.freeze({
  'en-IN': (name, company, customer) => `${customer}, this is ${name} from ${company}.`,
  'hi-IN': (name, company, customer) => `${customer}, मैं ${name} बोल रहा हूँ ${company} से।`,
  'bn-IN': (name, company, customer) => `${customer}, আমি ${name} বলছি ${company} থেকে।`,
  'gu-IN': (name, company, customer) => `${customer}, હું ${name} બોલું છું ${company} થી.`,
  'kn-IN': (name, company, customer) => `${customer}, ನಾನು ${name} ${company} ಇಂದ ಮಾತನಾಡುತ್ತಿದ್ದೇನೆ.`,
  'ml-IN': (name, company, customer) => `${customer}, ഞാൻ ${name} ആണ് ${company} യിൽ നിന്ന് വിളിക്കുന്നത്.`,
  'mr-IN': (name, company, customer) => `${customer}, मी ${name} बोलतोय ${company} कडून.`,
  'od-IN': (name, company, customer) => `${customer}, ମୁଁ ${name} ${company} ରୁ କଲ୍ କରୁଛି।`,
  'pa-IN': (name, company, customer) => `${customer}, ਮੈਂ ${name} ਬੋਲ ਰਿਹਾ ਹਾਂ ${company} ਤੋਂ।`,
  'ta-IN': (name, company, customer) => `${customer}, நான் ${name} ${company} இலிருந்து பேசுகிறேன்.`,
  'te-IN': (name, company, customer) => `${customer}, నేను ${name} ${company} నుంచి మాట్లాడుతున్నాను.`,
});

function renderDeterministicOpening(template, { name, company, customer }) {
  return String(template || '')
    .replace(/\{\{AGENT_NAME\}\}/g, name)
    .replace(/\{\{COMPANY_NAME\}\}/g, company)
    .replace(/\{\{CUSTOMER_NAME\}\}/g, customer)
    .trim();
}

function resolveAgentDeterministicOpening(agent, language) {
  const configured = agent?.deterministicOpening;
  if (!configured) return null;
  if (typeof configured === 'string') return configured;
  if (configured && typeof configured === 'object') {
    return configured[language] || configured[DEFAULT_LANGUAGE] || null;
  }
  return null;
}

function getPreferredLanguage(agent) {
  const preferredLanguage = agent?.preferredLanguage || agent?.language || DEFAULT_LANGUAGE;
  return preferredLanguage === DYNAMIC_LANGUAGE ? DEFAULT_LANGUAGE : preferredLanguage;
}

function detectExplicitLanguageSwitchRequest(text, currentLanguage) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return null;
  if (LANGUAGE_SWITCH_NEGATIVE_PATTERNS.some((pattern) => pattern.test(normalized))) return null;

  const mentionedLanguages = [];
  for (const [languageCode, aliases] of Object.entries(LANGUAGE_SWITCH_ALIASES)) {
    const candidateAliases = [...aliases, ...(LANGUAGE_SWITCH_ALIAS_FALLBACKS[languageCode] || [])];
    const matchedAlias = candidateAliases.find((alias) => normalized.includes(alias));
    if (matchedAlias) {
      mentionedLanguages.push({ language: languageCode, matchedAlias });
    }
  }

  const looksLikeRequest =
    normalized.split(/\s+/).filter(Boolean).length <= 8 ||
    LANGUAGE_SWITCH_REQUEST_KEYWORDS.some((keyword) => normalized.includes(keyword));
  const hasLanguageDiscomfort = LANGUAGE_SWITCH_DISCOMFORT_PATTERNS.some((pattern) => pattern.test(normalized));

  const explicitTarget = mentionedLanguages.find(({ language }) => language !== currentLanguage);
  if (explicitTarget && (looksLikeRequest || hasLanguageDiscomfort)) {
    return {
      language: explicitTarget.language,
      matchedAlias: explicitTarget.matchedAlias,
      inferredFromDiscomfort: hasLanguageDiscomfort && !looksLikeRequest,
    };
  }

  const currentLanguageMention = mentionedLanguages.find(({ language }) => language === currentLanguage);
  if (currentLanguageMention && hasLanguageDiscomfort && currentLanguage !== 'en-IN') {
    const dominantScriptLanguage = inferDominantScriptLanguage(text, currentLanguage);
    const inferredLanguage = dominantScriptLanguage && dominantScriptLanguage !== currentLanguage
      ? dominantScriptLanguage
      : 'en-IN';
    if (inferredLanguage !== currentLanguage) {
      return {
        language: inferredLanguage,
        matchedAlias: currentLanguageMention.matchedAlias,
        inferredFromDiscomfort: true,
      };
    }
  }

  return null;
}

function hasLanguageDiscomfortSignal(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return false;
  return LANGUAGE_SWITCH_DISCOMFORT_PATTERNS.some((pattern) => pattern.test(normalized));
}

function shouldHonorLlmSwitchSignal(signalLanguage, userText, currentLanguage) {
  if (!signalLanguage || signalLanguage === currentLanguage) return false;
  const explicitSwitch = detectExplicitLanguageSwitchRequest(userText, currentLanguage);
  if (explicitSwitch) {
    return explicitSwitch.language === signalLanguage;
  }
  const dominantScriptLanguage = inferDominantScriptLanguage(userText, currentLanguage);
  return dominantScriptLanguage === signalLanguage;
}

function augmentInputForForcedLanguageSwitch(text, targetLanguage) {
  if (!targetLanguage) return text;
  const languageName = LANGUAGE_NAMES[targetLanguage] || targetLanguage;
  return `${text}\n\nSYSTEM: The user explicitly requested to continue in ${languageName}. ` +
    `You must comply immediately in ${languageName}. Do not apologize or refuse. ` +
    'Continue the current point directly. Do not restart with your name or company unless the user asked for identity in this same turn.';
}

function isLikelyBackchannelUtterance(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return false;

  const words = normalized.split(/\s+/).filter(Boolean);
  if (words.length > 4 || normalized.length > 32) return false;

  return BACKCHANNEL_PHRASES.has(normalized);
}

function augmentInputForBackchannel(text) {
  return `${text}\n\nSYSTEM: The user gave a brief acknowledgement or confirmation. ` +
    'Reply in one short natural sentence, avoid repeating yourself, and keep the conversation moving.';
}

function detectPersonaChallenge(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return false;
  return PERSONA_CHALLENGE_PATTERNS.some((pattern) => pattern.test(normalized));
}

function augmentInputForPersonaChallenge(text) {
  return `${text}\n\nSYSTEM: The user is questioning whether you sound robotic or AI. ` +
    'Do not argue about being human. Do not say you are a human agent or that you are not AI. ' +
    'Give one calm, short response that acknowledges the concern and then steer straight back to the account conversation in simple spoken language.';
}

function didUserAskForIdentity(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return false;
  return [
    /\bwhat s your name\b/u,
    /\bwhat is your name\b/u,
    /\byour name\b/u,
    /\bwho are you\b/u,
    /\bwhich company\b/u,
    /\bwhere are you calling from\b/u,
  ].some((pattern) => pattern.test(normalized));
}

const SPOKEN_TIME_UNIT_TOKENS = new Set([
  'am',
  'pm',
  'oclock',
  'baje',
  'बजे',
  'টা',
  'টার',
  'વાગ્યે',
  'વાગે',
  'ಮಣಿಗೆ',
  'മണിക്ക്',
  'वाजता',
  'ବେଳେ',
  'ਵਜੇ',
  'மணிக்கு',
  'గంటలకు',
]);

function normalizeTokenForComparison(token) {
  return String(token || '')
    .toLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, '');
}

function simplifyWholeHourToken(token) {
  const match = String(token || '').match(/^(\d{1,2}):00([,.;!?।])?$/u);
  if (!match) return null;
  return {
    hour: String(Number(match[1])),
    punctuation: match[2] || '',
  };
}

function normalizeSpeechSurface(text) {
  const tokens = String(text || '').split(/\s+/).filter(Boolean);
  if (tokens.length === 0) return '';

  const rewritten = [];
  for (let i = 0; i < tokens.length; i += 1) {
    let token = tokens[i];
    const nextNormalized = normalizeTokenForComparison(tokens[i + 1] || '');
    const wholeHour = simplifyWholeHourToken(token);

    if (wholeHour && SPOKEN_TIME_UNIT_TOKENS.has(nextNormalized)) {
      token = `${wholeHour.hour}${wholeHour.punctuation}`;
    }

    const normalized = normalizeTokenForComparison(token);
    const previousToken = rewritten[rewritten.length - 1] || '';
    const previousNormalized = normalizeTokenForComparison(previousToken);
    if (normalized && normalized === previousNormalized && SPOKEN_TIME_UNIT_TOKENS.has(normalized)) {
      continue;
    }

    rewritten.push(token);
  }

  return rewritten.join(' ');
}

function applyBusinessSpeechRewrites(text) {
  let rewritten = String(text || '');
  for (const [pattern, replacement] of BUSINESS_SPEECH_REWRITES) {
    rewritten = rewritten.replace(pattern, replacement);
  }
  return rewritten;
}

function createSpeechState() {
  return {
    noiseFloorRms: 0,
    gateOpen: false,
    speechCandidateChunks: 0,
    prerollChunks: [],
  };
}

function resetSpeechState(state, { resetNoiseFloor = false } = {}) {
  state.gateOpen = false;
  state.speechCandidateChunks = 0;
  state.prerollChunks.length = 0;
  if (resetNoiseFloor) state.noiseFloorRms = 0;
}

function updateNoiseFloor(state, rms) {
  if (!Number.isFinite(rms) || rms <= 0) return;
  if (!state.noiseFloorRms) {
    state.noiseFloorRms = Math.round(rms);
    return;
  }
  state.noiseFloorRms = Math.round((state.noiseFloorRms * 0.92) + (rms * 0.08));
}

function getSpeechThresholds(state) {
  const adaptiveBase = Math.round((state.noiseFloorRms || 0) * DYNAMIC_RMS_MULTIPLIER) + DYNAMIC_RMS_MARGIN;
  const startThreshold = Math.max(RMS_THRESHOLD, adaptiveBase);
  const releaseAdaptiveBase = Math.round((state.noiseFloorRms || 0) * RELEASE_RMS_MULTIPLIER) + Math.round(DYNAMIC_RMS_MARGIN * 0.5);
  const releaseThreshold = Math.max(Math.round(RMS_THRESHOLD * 0.8), releaseAdaptiveBase);
  return {
    noiseFloorRms: state.noiseFloorRms || 0,
    startThreshold,
    releaseThreshold,
  };
}

function analyzeSpeechChunk(state, chunk) {
  const rms = getMulawRms(chunk);
  const thresholds = getSpeechThresholds(state);

  if (!state.gateOpen) {
    state.prerollChunks.push(chunk);
    if (state.prerollChunks.length > SPEECH_PREROLL_CHUNKS) {
      state.prerollChunks.shift();
    }
  }

  let startedSpeech = false;
  let keepAlive = false;

  if (state.gateOpen) {
    keepAlive = rms >= thresholds.releaseThreshold;
  } else if (rms >= thresholds.startThreshold) {
    state.speechCandidateChunks += 1;
    if (state.speechCandidateChunks >= SPEECH_CONFIRM_CHUNKS) {
      state.gateOpen = true;
      state.speechCandidateChunks = 0;
      startedSpeech = true;
      keepAlive = true;
    }
  } else {
    state.speechCandidateChunks = 0;
    updateNoiseFloor(state, rms);
  }

  return {
    rms,
    startedSpeech,
    keepAlive,
    ...thresholds,
  };
}

function consumePrerollChunks(state) {
  const buffered = state.prerollChunks.slice();
  state.prerollChunks.length = 0;
  return buffered;
}

function hasAny(text, words) {
  return words.some((w) => text.includes(w));
}

const LANGUAGE_SCRIPT_PATTERNS = Object.freeze({
  'en-IN': /[A-Za-z]/g,
  'hi-IN': /[\u0900-\u097F]/g,
  'mr-IN': /[\u0900-\u097F]/g,
  'bn-IN': /[\u0980-\u09FF]/g,
  'gu-IN': /[\u0A80-\u0AFF]/g,
  'kn-IN': /[\u0C80-\u0CFF]/g,
  'ml-IN': /[\u0D00-\u0D7F]/g,
  'od-IN': /[\u0B00-\u0B7F]/g,
  'pa-IN': /[\u0A00-\u0A7F]/g,
  'ta-IN': /[\u0B80-\u0BFF]/g,
  'te-IN': /[\u0C00-\u0C7F]/g,
});

const STYLE_FEEDBACK_MARKERS = Object.freeze([
  'formal',
  'too formal',
  'difficult',
  'hard',
  'simple',
  'easier',
  'easy',
  'normal',
  'plain',
  'understand',
  'samajh',
  'samjh',
  'matlab',
  'clear',
  'too much',
  'zyada',
  'zyaada',
  'itni',
  'इतनी',
  'ज़्यादा',
  'ज्यादा',
  'सरल',
  'आसान',
  'समझ',
]);

function countScriptMatches(text, pattern) {
  if (!pattern) return 0;
  const matches = String(text || '').match(pattern);
  return matches ? matches.length : 0;
}

function inferDominantScriptLanguage(text, currentLanguage = DEFAULT_LANGUAGE) {
  const sample = String(text || '').trim();
  if (!sample) return null;

  let totalMatches = 0;
  let bestLanguage = null;
  let bestScore = 0;

  for (const languageCode of SUPPORTED_LANGUAGE_CODES) {
    const score = countScriptMatches(sample, LANGUAGE_SCRIPT_PATTERNS[languageCode]);
    totalMatches += score;
    if (score > bestScore) {
      bestScore = score;
      bestLanguage = languageCode;
    }
  }

  const englishScore = countScriptMatches(sample, LANGUAGE_SCRIPT_PATTERNS['en-IN']);
  totalMatches += englishScore;
  if (englishScore > bestScore) {
    bestScore = englishScore;
    bestLanguage = 'en-IN';
  }

  if (!bestLanguage || bestLanguage === currentLanguage || bestScore < 3 || totalMatches < 4) {
    return null;
  }

  if ((bestScore / totalMatches) < 0.6) {
    return null;
  }

  return bestLanguage;
}

function tokenizeNormalizedText(text) {
  return normalizeText(text)
    .split(/\s+/)
    .filter((token) => token.length > 1);
}

function getTokenOverlapRatio(left, right) {
  const leftTokens = new Set(tokenizeNormalizedText(left));
  const rightTokens = new Set(tokenizeNormalizedText(right));
  if (!leftTokens.size || !rightTokens.size) return 0;
  let overlap = 0;
  for (const token of leftTokens) {
    if (rightTokens.has(token)) overlap += 1;
  }
  return overlap / Math.min(leftTokens.size, rightTokens.size);
}

function hasStyleFeedbackSignal(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return false;
  return STYLE_FEEDBACK_MARKERS.some((marker) => normalized.includes(marker));
}

function detectSpeechStyleFeedback(text) {
  const normalized = normalizeSwitchText(text);
  if (!normalized) return null;

  const preferPlainSpoken = hasStyleFeedbackSignal(normalized);
  const preferCodeMix =
    /\b(?:hinglish|mix|mixed|english)\b/iu.test(normalized) ||
    /(?:हिंग्लिश|मिक्स|अंग्रेजी|इंग्लिश|इतनी हिंदी|ज्यादा हिंदी)/u.test(normalized);

  if (!preferPlainSpoken && !preferCodeMix) return null;

  return {
    preferPlainSpoken,
    preferCodeMix,
  };
}

function buildAdaptiveSpeechStyleContext(conversationHistory, activeLanguage) {
  const recentUserTexts = (conversationHistory || [])
    .filter((turn) => turn?.role === 'user')
    .slice(-4)
    .map((turn) => String(turn.parts?.[0]?.text || '').trim())
    .filter(Boolean);

  if (!recentUserTexts.length) return '';

  const sample = recentUserTexts.join(' ');
  const latestUserText = recentUserTexts[recentUserTexts.length - 1] || '';
  const styleFeedback = recentUserTexts
    .map((text) => detectSpeechStyleFeedback(text))
    .filter(Boolean)
    .reduce((state, feedback) => ({
      preferPlainSpoken: state.preferPlainSpoken || feedback.preferPlainSpoken,
      preferCodeMix: state.preferCodeMix || feedback.preferCodeMix,
    }), { preferPlainSpoken: false, preferCodeMix: false });
  const hints = [];
  const wordsPerTurn = recentUserTexts
    .map((text) => text.split(/\s+/).filter(Boolean).length)
    .filter(Boolean);
  const averageWords = wordsPerTurn.length
    ? wordsPerTurn.reduce((sum, count) => sum + count, 0) / wordsPerTurn.length
    : 0;

  const latinCount = countScriptMatches(sample, LANGUAGE_SCRIPT_PATTERNS['en-IN']);
  const nativeCount = activeLanguage === 'en-IN'
    ? 0
    : countScriptMatches(sample, LANGUAGE_SCRIPT_PATTERNS[activeLanguage]);

  if (activeLanguage !== 'en-IN') {
    hints.push('Default to the plain everyday spoken register. If a formal phrase and a simple spoken phrase mean the same thing, use the simpler spoken version.');
  }

  if (activeLanguage !== 'en-IN' && latinCount >= 6 && nativeCount >= 4) {
    hints.push('Mirror the user\'s mixed-language style. Keep local-language wording simple and use familiar English business terms naturally.');
  } else if (activeLanguage !== 'en-IN' && latinCount >= 10 && nativeCount < 4) {
    hints.push('The user is using Romanized or mixed-script phrasing. Keep the wording simple and use natural code-mixing instead of formal local-language vocabulary.');
  } else if (activeLanguage !== 'en-IN' && nativeCount >= 8) {
    hints.push('Use simple everyday spoken wording in the active language. Avoid high-register or textbook vocabulary.');
  }

  if (styleFeedback.preferPlainSpoken) {
    hints.push('The user prefers simpler wording. Immediately drop formal or textbook phrasing and keep the register casual and easy to follow.');
  }

  if (styleFeedback.preferCodeMix) {
    hints.push('The user wants more natural code-mixing. Prefer familiar English business words over stiff translations when that sounds more normal.');
  }

  if (averageWords > 0 && averageWords <= 5) {
    hints.push('The user is speaking in short turns. Keep replies extra short and direct.');
  }

  if (hasStyleFeedbackSignal(latestUserText)) {
    hints.push('The user is reacting to the wording or register. Immediately switch to simpler everyday phrasing and more natural code-mixing. Do not hide behind a generic clarification response if the feedback is understandable.');
  }

  if (!hints.length) return '';

  return `\n\nLIVE STYLE ADAPTATION:\n- ${hints.join('\n- ')}`;
}

function shouldForceBusinessContinuation(conversationHistory, isGreeting = false) {
  if (isGreeting) return false;
  const modelTurns = (conversationHistory || []).filter((turn) => turn?.role === 'model').length;
  const userTurns = (conversationHistory || []).filter((turn) => turn?.role === 'user').length;
  return modelTurns === 1 && userTurns === 1;
}

const GLOBAL_STATE_TAGS = Object.freeze({
  DYNAMIC_LANGUAGE_MODE: 'dynamic_language_mode',
  GREETING_DONE: 'greeting_done',
  FIRST_BUSINESS_TURN_PENDING: 'first_business_turn_pending',
  FIRST_BUSINESS_TURN_DONE: 'first_business_turn_done',
  LANGUAGE_SWITCH_REQUESTED: 'language_switch_requested',
  LANGUAGE_SWITCH_APPLIED: 'language_switch_applied',
  STYLE_FEEDBACK_SEEN: 'style_feedback_seen',
  PERSONA_CHALLENGE_SEEN: 'persona_challenge_seen',
});

function normalizeDeterministicLabels(labels = []) {
  return [...new Set(
    (labels || [])
      .map((label) => String(label || '').trim())
      .filter(Boolean)
  )].sort();
}

function getAgentDeterministicLabels(agent) {
  return normalizeDeterministicLabels(agent?.deterministicLabels || []);
}

function augmentInputForBusinessContinuation(text) {
  return `${text}\n\nSYSTEM: The opening line is already done. Do not restart with hello, hi, namaste, or how-are-you small talk. Do not repeat your name or company. Continue directly with the next business step.`;
}

function augmentInputForStyleFeedback(text, feedback = {}) {
  const instructions = [];
  if (feedback.preferPlainSpoken) {
    instructions.push('Acknowledge briefly and continue in much simpler everyday spoken language by default.');
  }
  if (feedback.preferCodeMix) {
    instructions.push('Use natural code-mixing and familiar English business words where that sounds more normal.');
  }
  if (!instructions.length) return text;
  return `${text}\n\nSYSTEM: The user is reacting to your speaking style. ${instructions.join(' ')} Do not ask them to repeat unless the meaning itself is unclear.`;
}

function splitSpokenSentences(text) {
  return (String(text || '').match(/[^.!?\u0964]+[.!?\u0964]?/gu) || [String(text || '')])
    .map((sentence) => sentence.trim())
    .filter(Boolean);
}

function stripRedundantFirstTurnIntro(text, agent, forceBusinessContinuation = false, options = {}) {
  const { preserveOriginalOnEmpty = true } = options;
  if (!forceBusinessContinuation) return String(text || '');

  const sentences = splitSpokenSentences(text);
  const identityTokens = [
    ...tokenizeNormalizedText(agent?.personaName || ''),
    ...tokenizeNormalizedText(agent?.companyName || ''),
  ].filter((token) => token.length >= 4);

  const filtered = sentences.filter((sentence, index) => {
    if (index > 0) return true;
    const normalizedSentence = normalizeText(sentence);
    const mentionsIdentity = identityTokens.some((token) => normalizedSentence.includes(token));
    const looksLikeIntro = INTRO_REPETITION_PATTERNS.some((pattern) => pattern.test(normalizedSentence));
    return !(mentionsIdentity || looksLikeIntro);
  });

  return filtered.length ? filtered.join(' ') : (preserveOriginalOnEmpty ? String(text || '') : '');
}

function getIdleReengagementDelayMs({
  now = Date.now(),
  callClosed = false,
  isSpeaking = false,
  isResponding = false,
  isProcessing = false,
  speechGateOpen = false,
  capturingForDetection = false,
  pendingTranscriptFinalize = false,
  lastUserActivityAt = 0,
  idleCheckpointAt = 0,
  idleSilenceMs = IDLE_SILENCE_MS,
} = {}) {
  if (callClosed || isSpeaking || isResponding || isProcessing) {
    return { shouldWait: true, delayMs: idleSilenceMs };
  }

  if (speechGateOpen || capturingForDetection || pendingTranscriptFinalize) {
    return { shouldWait: true, delayMs: Math.min(500, idleSilenceMs) };
  }

  const silenceAnchorAt = Math.max(idleCheckpointAt || 0, lastUserActivityAt || 0);
  const silenceForMs = now - silenceAnchorAt;
  if (silenceForMs < idleSilenceMs) {
    return {
      shouldWait: true,
      delayMs: Math.max(300, idleSilenceMs - silenceForMs),
    };
  }

  return { shouldWait: false, delayMs: 0 };
}

function shouldSuppressFirstBusinessTurnSentence(sentence, context = {}) {
  const { conversationHistory, agent, user, languageMode = DEFAULT_LANGUAGE, activeLanguage = DEFAULT_LANGUAGE } = context;
  if (!shouldForceBusinessContinuation(conversationHistory, false)) return false;
  const normalized = normalizeText(sentence);
  if (!normalized) return false;

  const greetingText = getGreetingText(agent, user, languageMode, activeLanguage);
  const greetingOverlap = getTokenOverlapRatio(sentence, greetingText);
  if (greetingOverlap >= 0.35) return true;

  const speakingName = normalizeText(agent?.personaName || agent?.name || '');
  const companyName = normalizeText(agent?.companyName || '');
  const mentionsIdentity = (speakingName && normalized.includes(speakingName)) ||
    (companyName && normalized.includes(companyName));
  const looksLikeIntro = INTRO_REPETITION_PATTERNS.some((pattern) => pattern.test(normalized));

  if (mentionsIdentity) return true;
  return Boolean(looksLikeIntro && greetingOverlap >= 0.1);
}

function shouldSuppressRepeatedIdentitySentence(sentence, context = {}) {
  const {
    conversationHistory,
    agent,
    user,
    languageMode = DEFAULT_LANGUAGE,
    activeLanguage = DEFAULT_LANGUAGE,
    latestUserText = '',
  } = context;

  if (!sentence || didUserAskForIdentity(latestUserText)) return false;
  const modelTurns = (conversationHistory || []).filter((turn) => turn?.role === 'model');
  if (modelTurns.length === 0) return false;

  const greetingText = getGreetingText(agent, user, languageMode, activeLanguage);
  const greetingOverlap = getTokenOverlapRatio(sentence, greetingText);
  const normalizedSentence = normalizeText(sentence);
  const looksLikeIntro = INTRO_REPETITION_PATTERNS.some((pattern) => pattern.test(normalizedSentence));

  if (!looksLikeIntro && greetingOverlap < 0.08) return false;

  const priorIntroExists = modelTurns.some((turn) => {
    const turnText = turn?.parts?.[0]?.text || '';
    return Boolean(turnText) && (
      INTRO_REPETITION_PATTERNS.some((pattern) => pattern.test(normalizeText(turnText))) ||
      getTokenOverlapRatio(turnText, greetingText) >= 0.08
    );
  });

  return priorIntroExists;
}

function shouldDelayIdleReengagement({
  callClosed = false,
  isSpeaking = false,
  isResponding = false,
  isProcessing = false,
  userSpeechActive = false,
  flushPending = false,
  lastUserSpeechActivityAt = 0,
  now = Date.now(),
  graceMs = IDLE_REENGAGEMENT_GRACE_MS,
} = {}) {
  if (callClosed || isSpeaking || isResponding || isProcessing) return true;
  if (userSpeechActive || flushPending) return true;
  if (lastUserSpeechActivityAt > 0 && (now - lastUserSpeechActivityAt) < graceMs) return true;
  return false;
}

// ─── Deterministic greeting templates ──────────────────────────────────────────
// These are used instead of LLM to guarantee a consistent, professional first impression.
const GREETING_TEMPLATES = {
  'en-IN': (name, company, customer) => `Hi ${customer}, this is ${name} calling from ${company}. How are you doing today?`,
  'hi-IN': (name, company, customer) => `नमस्ते ${customer}, मैं ${name} बोल रहा हूँ ${company} से। आप कैसे हैं?`,
  'bn-IN': (name, company, customer) => `নমস্কার ${customer}, আমি ${name} বলছি ${company} থেকে। আপনি কেমন আছেন?`,
  'gu-IN': (name, company, customer) => `નમસ્તે ${customer}, હું ${name} બોલું છું ${company} થી। તમે કેમ છો?`,
  'kn-IN': (name, company, customer) => `ನಮಸ್ಕಾರ ${customer}, ನಾನು ${name} ${company} ಇಂದ ಕರೆ ಮಾಡುತ್ತಿದ್ದೇನೆ. ನೀವು ಹೇಗಿದ್ದೀರಿ?`,
  'ml-IN': (name, company, customer) => `നമസ്കാരം ${customer}, ഞാൻ ${name} ആണ് ${company} യിൽ നിന്ന് വിളിക്കുന്നത്. സുഖമാണോ?`,
  'mr-IN': (name, company, customer) => `नमस्कार ${customer}, मी ${name} बोलतोय ${company} कडून। तुम्ही कसे आहात?`,
  'od-IN': (name, company, customer) => `ନମସ୍କାର ${customer}, ମୁଁ ${name} ${company} ରୁ କଲ୍ କରୁଛି। ଆପଣ କେମିତି ଅଛନ୍ତି?`,
  'pa-IN': (name, company, customer) => `ਸਤ ਸ੍ਰੀ ਅਕਾਲ ${customer}, ਮੈਂ ${name} ਬੋਲ ਰਿਹਾ ਹਾਂ ${company} ਤੋਂ। ਤੁਸੀਂ ਕਿਵੇਂ ਹੋ?`,
  'ta-IN': (name, company, customer) => `வணக்கம் ${customer}, நான் ${name} ${company} இலிருந்து அழைக்கிறேன். நீங்கள் எப்படி இருக்கிறீர்கள்?`,
  'te-IN': (name, company, customer) => `నమస్కారం ${customer}, నేను ${name} ${company} నుండి కాల్ చేస్తున్నాను. మీరు ఎలా ఉన్నారు?`,
};

function getGreetingText(agent, user, languageMode, activeLanguage) {
  const name = agent?.personaName || agent?.name || 'Support';
  const company = agent?.companyName || 'our company';
  const customer = getUserFirstName(user);
  const requestedLanguage = languageMode === DYNAMIC_LANGUAGE
    ? (activeLanguage || getPreferredLanguage(agent))
    : activeLanguage;
  const openingLanguage = canonicalizeLanguageCode(requestedLanguage, DEFAULT_LANGUAGE);
  const configuredTemplate = resolveAgentDeterministicOpening(agent, openingLanguage);
  if (configuredTemplate) {
    return renderDeterministicOpening(configuredTemplate, { name, company, customer });
  }
  const template = DIRECT_OPENING_TEMPLATES[openingLanguage] || DIRECT_OPENING_TEMPLATES[DEFAULT_LANGUAGE];
  return template(name, company, customer);
}

// ─── Sentence dedup: prevent repeating similar sentences ────────────────────── 
function isSentenceDuplicate(newText, recentSentences) {
  const normalized = normalizeText(newText);
  if (normalized.length < 5) return false; // skip very short
  for (const prev of recentSentences) {
    const prevNorm = normalizeText(prev);
    // Exact or near-exact match (one contains the other with >80% overlap)
    if (normalized === prevNorm) return true;
    if (normalized.includes(prevNorm) || prevNorm.includes(normalized)) {
      const overlap = Math.min(normalized.length, prevNorm.length) / Math.max(normalized.length, prevNorm.length);
      if (overlap > 0.7) return true;
    }
  }
  return false;
}

// LLM-driven call ending: the LLM MUST end every response with [CONTINUE] or [END_CALL].
// No hardcoded farewell keywords — the LLM understands intent from context.
function shouldAutoHangup(agentText) {
  const raw = String(agentText || '');
  const hasEnd = raw.includes('[END_CALL]');
  console.log(`[Hangup] shouldAutoHangup check | hasEndToken: ${hasEnd} | text: "${raw.slice(-80)}"`);
  return hasEnd;
}

function stripSignalTokens(text) {
  return String(text || '')
    .replace(/\[END_CALL\]/gi, '')
    .replace(/\[CONTINUE\]/gi, '')
    .replace(/\[SWITCH_LANG:[^\]]*\]/gi, '')  // strip language switch signals
    .trim();
}

/**
 * Extract a [SWITCH_LANG:xx-IN] token from LLM output.
 * Returns the language code if valid and supported, else null.
 */
function extractSwitchLangSignal(text) {
  const match = String(text || '').match(/\[SWITCH_LANG:([a-z]{2}-[A-Z]{2})\]/);
  if (!match) return null;
  const { isSupportedLanguage } = require('./languageConfig');
  const lang = match[1];
  return isSupportedLanguage(lang) ? lang : null;
}

function planSentenceSpeech(sentence, { currentLanguage = DEFAULT_LANGUAGE, lastUserText = '' } = {}) {
  const requestedLanguage = extractSwitchLangSignal(sentence);
  const normalizedRequestedLanguage = requestedLanguage
    ? canonicalizeLanguageCode(requestedLanguage, currentLanguage)
    : null;
  const shouldSwitch = Boolean(
    normalizedRequestedLanguage &&
    shouldHonorLlmSwitchSignal(normalizedRequestedLanguage, lastUserText, currentLanguage)
  );

  return {
    cleanedText: stripSignalTokens(sentence),
    requestedLanguage: normalizedRequestedLanguage,
    shouldSwitch,
    spokenLanguage: shouldSwitch ? normalizedRequestedLanguage : currentLanguage,
  };
}

function optimizeForVoice(text, { isGreeting = false, language: activeLanguage = DEFAULT_LANGUAGE } = {}) {
  let out = String(text || '')
    .replace(/\s+/g, ' ')
    .replace(/\[[^\]]*\]/g, '')  // strip signal tokens like [CONTINUE]
    .replace(/\*+/g, '')         // strip markdown bold
    .replace(/#{1,6}\s*/g, '')   // strip markdown headers
    .replace(/\(.*?\)/g, '')     // strip parenthetical asides
    .trim();

  if (!out) return '';
  out = applyBusinessSpeechRewrites(out);
  out = normalizeSpeechForLocale(out, activeLanguage);
  out = normalizeSpeechSurface(out);

  // Split into sentences and limit
  const sentenceMatches = out.match(/[^.!?।]+[.!?।]?/g) || [out];
  out = sentenceMatches
    .map((s) => s.trim())
    .filter(Boolean)
    .slice(0, MAX_AGENT_SENTENCES)
    .join(' ');

  // Word limit
  const words = out.split(/\s+/).filter(Boolean);
  if (words.length > MAX_AGENT_WORDS) {
    out = words.slice(0, MAX_AGENT_WORDS).join(' ');
  }

  // Character limit
  if (out.length > MAX_AGENT_CHARS) {
    out = out.slice(0, MAX_AGENT_CHARS).trim().replace(/[,\s]+$/, '');
  }

  out = normalizeSpeechSurface(out);
  out = normalizeSpeechForLocale(out, activeLanguage);

  // Ensure ends with punctuation
  if (out && !/[.!?।]$/.test(out)) out += '.';
  return out;
}

function normalizeGeminiHistory(history) {
  const cleaned = [];
  for (const turn of history || []) {
    if (!turn || (turn.role !== 'user' && turn.role !== 'model')) continue;
    const text = turn.parts?.[0]?.text?.trim();
    if (!text) continue;

    if (cleaned.length === 0 && turn.role !== 'user') continue;

    const prev = cleaned[cleaned.length - 1];
    if (prev && prev.role === turn.role) {
      prev.parts[0].text += `\n${text}`;
      continue;
    }

    cleaned.push({ role: turn.role, parts: [{ text }] });
  }
  return cleaned;
}



function handleTwilioMediaStream(ws) {
  console.log('[Twilio Stream] New connection');

  let streamSid = null;
  let callSid = null;
  let agent = null;
  let user = null;
  let languageMode = DEFAULT_LANGUAGE;
  let language = DEFAULT_LANGUAGE;

  // ── Language detection session ──
  let langDetector = null;           // LanguageDetectionSession instance
  let pcmBufferForDetection = [];    // accumulates PCM during current utterance for detection
  let capturingForDetection = false; // true while collecting PCM for this utterance

  let isSpeaking = false;
  let isResponding = false;
  let isProcessing = false;
  let pendingMark = null;
  let endCallAfterMark = false;
  let callClosed = false;
  let markCounter = 0;
  let callEndReason = 'unknown';

  // Legacy REST-mode buffers (kept for fallback)
  const speechChunks = [];
  let speechDetected = false;
  const speechState = createSpeechState();
  let silenceTimer = null;
  let idleTimer = null;
  let idleReengageCount = 0;
  let mediaCount = 0;
  const callStartTime = Date.now();
  const callMetrics = {
    startEventMs: null,
    sttReadyMs: null,
    ttsReadyMs: null,
    greetingRequestedMs: null,
    greetingAudioStartMs: null,
    greetingCompleteMs: null,
    firstUserTranscriptMs: null,
    firstReplyRequestedMs: null,
    firstReplyFirstSentenceMs: null,
    firstReplyAudioStartMs: null,
    firstReplyCompleteMs: null,
    cleanupMs: null,
  };
  const callTrace = [];
  let pendingDetectionPromise = null;
  let pendingTurnLanguageProbe = null;
  let currentUtterancePcmChunks = [];
  let userSpeechActive = false;
  let flushPending = false;
  let flushFallbackTimer = null;
  let lastUserSpeechActivityAt = 0;
  let lastInterimTranscript = '';
  let lastInterimTranscriptAt = 0;
  let lastHandledUserTranscriptKey = null;
  let lastHandledUserTranscriptAt = 0;

  // ── Audio capture buffers for recording ──
  const userAudioChunks = [];
  const agentAudioChunks = [];   // { offsetSamples, payload }
  let userAudioLength = 0;       // total user mulaw bytes received (= samples at 8kHz)
  let agentPlayheadSamples = 0;  // cumulative agent audio position

  // ── Sentence dedup tracking ──
  const recentAgentSentences = []; // last N sentences spoken, for dedup
  const MAX_RECENT_SENTENCES = 8;

  // ── Streaming STT/TTS instances (created on call start) ──
  let streamingSTT = null;
  let streamingTTS = null;
  let sttReady = false;
  let ttsReady = false;
  let lockedGender = null;
  const stateTags = new Set();
  let configuredAgentLabels = [];

  const conversationHistory = [];
  const geminiKey = process.env.GEMINI_API_KEY;

  function elapsedMs() {
    return Date.now() - callStartTime;
  }

  function markMetric(name, value = elapsedMs()) {
    if (callMetrics[name] === null) {
      callMetrics[name] = value;
    }
  }

  function listStateTags() {
    return normalizeDeterministicLabels([...stateTags]);
  }

  function addStateTag(tag) {
    if (!tag || stateTags.has(tag)) return false;
    stateTags.add(tag);
    return true;
  }

  function removeStateTag(tag) {
    if (!tag) return false;
    return stateTags.delete(tag);
  }

  function hasStateTag(tag) {
    return Boolean(tag && stateTags.has(tag));
  }

  function completeFirstBusinessTurn(reason = 'spoken') {
    const removed = removeStateTag(GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_PENDING);
    if (removed || !hasStateTag(GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_DONE)) {
      addStateTag(GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_DONE);
      traceEvent('first_business_turn_completed', { reason });
    }
  }

  function traceEvent(type, details = {}) {
    callTrace.push({
      atMs: elapsedMs(),
      type,
      activeLanguage: language,
      languageMode,
      stateTags: listStateTags(),
      agentLabels: configuredAgentLabels,
      ...details,
    });
  }

  function createTurnMetadata(source, turnLanguage = language, extras = {}) {
    return {
      atMs: elapsedMs(),
      source,
      language: turnLanguage || language,
      stateTags: listStateTags(),
      agentLabels: configuredAgentLabels,
      ...extras,
    };
  }

  function startUtterancePcmCapture(prerollChunks = []) {
    currentUtterancePcmChunks = [];
    for (const prerollChunk of prerollChunks) {
      currentUtterancePcmChunks.push(mulawToPcm(prerollChunk));
    }
  }

  function appendUtterancePcmChunk(chunk) {
    if (!chunk?.length) return;
    currentUtterancePcmChunks.push(mulawToPcm(chunk));
  }

  function finalizeUtterancePcmCapture() {
    if (!currentUtterancePcmChunks.length) return Buffer.alloc(0);
    const combined = Buffer.concat(currentUtterancePcmChunks);
    currentUtterancePcmChunks = [];
    return combined;
  }

  function startTurnLanguageProbe(pcmBuffer) {
    if (!isDynamicLanguageMode() || callClosed || !pcmBuffer?.length) {
      pendingTurnLanguageProbe = null;
      return;
    }

    const probeStartedAt = elapsedMs();
    const probePromise = (async () => {
      try {
        const wavBuffer = createWavBuffer(pcmBuffer, 8000, 1, 16);
        const result = await speechToTextWithMetadata(wavBuffer, DYNAMIC_LANGUAGE, { preferredLanguage: language });
        return {
          transcript: String(result?.transcript || '').trim(),
          detectedLanguage: canonicalizeLanguageCode(result?.detectedLanguage, language),
          atMs: probeStartedAt,
        };
      } catch (err) {
        console.error('[Lang] Turn language probe error:', err.message);
        return null;
      }
    })();

    pendingTurnLanguageProbe = { startedAt: probeStartedAt, promise: probePromise };
  }

  async function awaitTurnLanguageProbe(rawTranscript) {
    if (!pendingTurnLanguageProbe) return null;
    const shouldWait =
      language !== DEFAULT_LANGUAGE ||
      hasLanguageDiscomfortSignal(rawTranscript) ||
      detectExplicitLanguageSwitchRequest(rawTranscript, language);
    if (!shouldWait) return null;

    const probe = pendingTurnLanguageProbe;
    pendingTurnLanguageProbe = null;

    try {
      return await Promise.race([
        probe.promise,
        new Promise((resolve) => setTimeout(() => resolve(null), TURN_LANGUAGE_PROBE_WAIT_MS)),
      ]);
    } catch (err) {
      console.error('[Lang] Turn language probe wait error:', err.message);
      return null;
    }
  }

  async function resolveTranscriptThroughAsrProbe(rawTranscript, source = 'streaming-stt') {
    const text = String(rawTranscript || '').trim();
    if (!text || !isDynamicLanguageMode()) {
      return { transcript: text, switchLanguage: null, source, fromProbe: false };
    }

    const probeResult = await awaitTurnLanguageProbe(text);
    if (!probeResult?.transcript) {
      return { transcript: text, switchLanguage: null, source, fromProbe: false };
    }

    const probeTranscript = probeResult.transcript;
    const probeSwitch = detectExplicitLanguageSwitchRequest(probeTranscript, language);
    const probeLanguage = canonicalizeLanguageCode(probeResult.detectedLanguage, language);

    if (probeSwitch && probeSwitch.language !== language) {
      traceEvent('turn_language_probe_switch', {
        source,
        currentLanguage: language,
        detectedLanguage: probeLanguage,
        probeTranscript,
      });
      return {
        transcript: probeTranscript,
        switchLanguage: probeSwitch.language,
        source: `${source}-asr-probe`,
        fromProbe: true,
      };
    }

    if (probeLanguage && probeLanguage !== language && probeTranscript.length >= 6) {
      traceEvent('turn_language_probe_switch', {
        source,
        currentLanguage: language,
        detectedLanguage: probeLanguage,
        probeTranscript,
      });
      return {
        transcript: probeTranscript,
        switchLanguage: probeLanguage,
        source: `${source}-asr-probe`,
        fromProbe: true,
      };
    }

    return { transcript: text, switchLanguage: null, source, fromProbe: false };
  }

  function markAudioStart(isGreeting) {
    if (isGreeting) {
      markMetric('greetingAudioStartMs');
      return;
    }
    markMetric('firstReplyFirstSentenceMs');
    markMetric('firstReplyAudioStartMs');
  }

  function markTurnComplete(isGreeting) {
    if (isGreeting) {
      markMetric('greetingCompleteMs');
      return;
    }
    const completedAt = elapsedMs();
    if (callMetrics.firstReplyFirstSentenceMs === null) {
      markMetric('firstReplyFirstSentenceMs', completedAt);
    }
    markMetric('firstReplyCompleteMs', Math.max(completedAt, callMetrics.firstReplyFirstSentenceMs || completedAt));
  }

  function clearFlushFallbackTimer() {
    if (!flushFallbackTimer) return;
    clearTimeout(flushFallbackTimer);
    flushFallbackTimer = null;
  }

  function noteUserSpeechActivity(text = '') {
    lastUserSpeechActivityAt = Date.now();
    if (text) {
      lastInterimTranscript = String(text || '').trim();
      lastInterimTranscriptAt = lastUserSpeechActivityAt;
    }
    if (idleTimer) {
      clearTimeout(idleTimer);
      idleTimer = null;
    }
  }

  function clearPendingUserSpeechState() {
    userSpeechActive = false;
    flushPending = false;
    clearFlushFallbackTimer();
  }

  function shouldIgnoreDuplicateUserTranscript(transcript) {
    const key = normalizeText(transcript);
    if (!key) return true;
    const now = Date.now();
    if (lastHandledUserTranscriptKey === key && (now - lastHandledUserTranscriptAt) < 2000) {
      return true;
    }
    lastHandledUserTranscriptKey = key;
    lastHandledUserTranscriptAt = now;
    return false;
  }

  function isDynamicLanguageMode() {
    return languageMode === DYNAMIC_LANGUAGE;
  }

  async function setActiveLanguage(nextLanguage, reason = '') {
    const normalizedLanguage = canonicalizeLanguageCode(nextLanguage, language);
    if (!normalizedLanguage || normalizedLanguage === DYNAMIC_LANGUAGE || normalizedLanguage === language) return;
    const previousLanguage = language;
    language = normalizedLanguage;
    if (langDetector) {
      langDetector.noteConfirmedLanguage(normalizedLanguage, reason || 'set-active-language');
    }
    console.log(
      `[Stream] Active language switched ${previousLanguage} -> ${language}` +
      (reason ? ` | ${reason}` : '')
    );
    traceEvent('language_switched', { from: previousLanguage, to: language, reason: reason || 'set-active-language' });
    if (ENABLE_STREAMING) {
      await initStreamingTTS(language, { force: true });
    }
  }

  function clearSpeechTracking(options = {}) {
    speechDetected = false;
    speechChunks.length = 0;
    resetSpeechState(speechState, options);
    if (silenceTimer) clearTimeout(silenceTimer);
    silenceTimer = null;
  }

  function armSpeechSilenceTimer(onSilence, { clearBufferedSpeech = true } = {}) {
    if (silenceTimer) clearTimeout(silenceTimer);
    silenceTimer = setTimeout(() => {
      if (callClosed || !speechState.gateOpen) return;
      speechDetected = false;
      resetSpeechState(speechState);
      silenceTimer = null;
      if (clearBufferedSpeech) speechChunks.length = 0;
      onSilence();
    }, SILENCE_AFTER_MS);
  }

  function sendChunksToStreamingStt(chunks) {
    if (!streamingSTT) return;
    for (const bufferedChunk of chunks) {
      const pcm = mulawToPcm(bufferedChunk);
      streamingSTT.sendAudio(pcm);
    }
  }

  ws.on('message', async (data) => {
    let msg;
    try { msg = JSON.parse(data); } catch { return; }

    switch (msg.event) {

      case 'connected':
        console.log('[Stream] Connected | protocol:', msg.protocol);
        break;

      case 'start': {
        markMetric('startEventMs');
        streamSid = msg.start.streamSid;
        callSid = msg.start.callSid;
        const p = msg.start.customParameters || {};
        agent = findAgentById(p.agentId);
        if (agent) {
          const users = getUsersData(agent);
          user = users.find((u) => u.id === p.userId) || null;
          configuredAgentLabels = getAgentDeterministicLabels(agent);
        }

        languageMode = canonicalizeLanguageCode(p.language || agent?.language || DEFAULT_LANGUAGE, DEFAULT_LANGUAGE);
        language = languageMode === DYNAMIC_LANGUAGE
          ? canonicalizeLanguageCode(getPreferredLanguage(agent), DEFAULT_LANGUAGE)
          : canonicalizeLanguageCode(languageMode, DEFAULT_LANGUAGE);
        if (languageMode === DYNAMIC_LANGUAGE) {
          addStateTag(GLOBAL_STATE_TAGS.DYNAMIC_LANGUAGE_MODE);
        }
        console.log(
          `[Stream] Started | Agent: ${p.agentId} | User: ${p.userId} | ` +
          `LangMode: ${languageMode} | ActiveLang: ${language}`
        );

        console.log(`[Stream] Call phase: connecting | callSid: ${callSid}`);
        traceEvent('call_started', { agentId: p.agentId, userId: p.userId });

        // ── Initialize language detection session ──
        langDetector = new LanguageDetectionSession(languageMode, language);

        // ── Initialize streaming STT/TTS in parallel with the opening line ──
        // NOTE: STT now always starts even in DYNAMIC mode.
        // Detection is handled by LanguageDetectionSession (REST parallel path),
        // NOT by disabling streaming STT.
        if (ENABLE_STREAMING) {
          await Promise.allSettled([
            initStreamingSTT(language),
            initStreamingTTS(language),
          ]);
        }

        // ── Deterministic opening: use template, skip LLM entirely ──
        const greetingText = getGreetingText(agent, user, languageMode, language);
        console.log(`[Stream] Opening (template): "${greetingText}"`);
        traceEvent('greeting_prepared', { greetingLanguage: language });
        markMetric('greetingRequestedMs');
        await agentSpeak(greetingText, { isGreeting: true, skipLlm: true });
        break;
      }

      case 'media': {
        mediaCount++;

        const chunk = Buffer.from(msg.media.payload, 'base64');
        // Capture ALL user audio for recording
        // CRITICAL: Must do this BEFORE returning so the time axis is never corrupted!
        userAudioChunks.push(chunk);
        userAudioLength += chunk.length;
        const speechSample = analyzeSpeechChunk(speechState, chunk);

        // ── BARGE-IN: detect user speech during agent playback ──
        if (isSpeaking && ENABLE_STREAMING && sttReady) {
          if (!speechSample.startedSpeech) return;

          userSpeechActive = true;
          flushPending = false;
          noteUserSpeechActivity();
          console.log(
            `[Stream] User barge-in confirmed | RMS:${speechSample.rms.toFixed(0)} | ` +
            `noise:${speechSample.noiseFloorRms} | threshold:${speechSample.startThreshold}`
          );
          traceEvent('barge_in', {
            rms: Math.round(speechSample.rms),
            noiseFloorRms: speechSample.noiseFloorRms,
            threshold: speechSample.startThreshold,
          });
          if (ws.readyState === WebSocket.OPEN) {
            ws.send(JSON.stringify({ event: 'clear', streamSid }));
            console.log('[Stream] Twilio audio queue cleared');
          }
          if (streamingTTS) streamingTTS.cancel();
          isSpeaking = false;
          isResponding = false;
          pendingMark = null;
          endCallAfterMark = false;
          const bargeInPreroll = consumePrerollChunks(speechState);
          sendChunksToStreamingStt(bargeInPreroll);
          startUtterancePcmCapture(bargeInPreroll);
          speechDetected = true;
          armSpeechSilenceTimer(() => {
            if (!callClosed && streamingSTT) {
              userSpeechActive = false;
              flushPending = true;
              scheduleFlushFallback();
              console.log('[STT-Stream] Speech segment ended after barge-in - flushing stream');
              streamingSTT.flush();
            }
            startTurnLanguageProbe(finalizeUtterancePcmCapture());
          });
          return;

          const rms = getMulawRms(chunk);
          if (rms > RMS_THRESHOLD) {
            console.log(`[Stream] 🔊 BARGE-IN detected | RMS:${rms.toFixed(0)} — interrupting agent`);
            // Clear Twilio audio queue
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(JSON.stringify({ event: 'clear', streamSid }));
              console.log('[Stream] Twilio audio queue cleared');
            }
            // Cancel streaming TTS
            if (streamingTTS) streamingTTS.cancel();
            // Reset agent state
            isSpeaking = false;
            isResponding = false;
            pendingMark = null;
            endCallAfterMark = false;
            // Feed this chunk to streaming STT
            const pcm = mulawToPcm(chunk);
            if (streamingSTT) streamingSTT.sendAudio(pcm);
            speechDetected = true;
            if (silenceTimer) clearTimeout(silenceTimer);
            silenceTimer = setTimeout(() => {
              if (!callClosed && streamingSTT && speechDetected) {
                speechDetected = false;
                streamingSTT.flush();
              }
            }, SILENCE_AFTER_MS);
          }
          return;
        }

        if (isResponding || isProcessing) return;

        // ── STREAMING MODE: pipe audio directly to streaming STT ──
        if (ENABLE_STREAMING && sttReady && streamingSTT) {
          if (speechSample.startedSpeech) {
            userSpeechActive = true;
            flushPending = false;
            noteUserSpeechActivity();
            console.log(
              `[Stream] Speech confirmed | RMS:${speechSample.rms.toFixed(0)} | ` +
              `noise:${speechSample.noiseFloorRms} | threshold:${speechSample.startThreshold}`
            );
            const consumedPreroll = consumePrerollChunks(speechState);
            sendChunksToStreamingStt(consumedPreroll);
            speechDetected = true;
            startUtterancePcmCapture(consumedPreroll);

            // ── PCM capture for language detection (Phase 1 only) ──
            if (langDetector && langDetector.phase === 'detecting') {
              capturingForDetection = true;
              pcmBufferForDetection = [];
              // Include preroll converted to PCM
              for (const prerollChunk of consumedPreroll) {
                pcmBufferForDetection.push(mulawToPcm(prerollChunk));
              }
            }
          } else if (speechState.gateOpen) {
            noteUserSpeechActivity();
            sendChunksToStreamingStt([chunk]);
            appendUtterancePcmChunk(chunk);
            // Accumulate live speech PCM for detection
            if (langDetector && langDetector.phase === 'detecting' && capturingForDetection) {
              pcmBufferForDetection.push(mulawToPcm(chunk));
            }
          }

          if (speechState.gateOpen && speechSample.keepAlive) {
            armSpeechSilenceTimer(() => {
              if (!callClosed && streamingSTT) {
                userSpeechActive = false;
                flushPending = true;
                scheduleFlushFallback();
                console.log('[STT-Stream] Speech segment ended - flushing stream');
                streamingSTT.flush();
              }
              startTurnLanguageProbe(finalizeUtterancePcmCapture());

              // ── Trigger language detection on this utterance's accumulated PCM ──
              if (
                langDetector &&
                langDetector.phase === 'detecting' &&
                capturingForDetection &&
                pcmBufferForDetection.length > 0
              ) {
                capturingForDetection = false;
                const combinedPcm = Buffer.concat(pcmBufferForDetection);
                pcmBufferForDetection = [];

                // Non-blocking: detection runs async, switch applies before next agent turn
                pendingDetectionPromise = langDetector.onUtteranceAudio(combinedPcm);
                pendingDetectionPromise.then(async (result) => {
                  if (!result || callClosed) return;
                  traceEvent('language_detection_result', {
                    detectedLanguage: result.language,
                    confidence: result.confidence,
                    utteranceNumber: result.utteranceNumber,
                  });
                  if (!result.shouldSwitch) return;
                  console.log(`[Lang] First-utterance detection → switch to ${result.language}`);
                  await performLanguageSwitch(result.language, 'first-utterance-detection');
                }).catch((err) => {
                  console.error('[Lang] Detection error:', err.message);
                }).finally(() => {
                  pendingDetectionPromise = null;
                });
              }
            });
          }

          if (mediaCount % 100 === 0) {
            console.log(
              `[Stream] #${mediaCount} | speechGate:${speechState.gateOpen} | ` +
              `noise:${speechSample.noiseFloorRms} | threshold:${speechSample.startThreshold}`
            );
          }
          break;

          // Convert mulaw → PCM and send to streaming STT
          const pcm = mulawToPcm(chunk);
          streamingSTT.sendAudio(pcm);

          const rms = getMulawRms(chunk);
          if (rms > RMS_THRESHOLD) {
            if (!speechDetected) {
              console.log(`[Stream] ðŸŽ¤ Speech detected | RMS:${rms.toFixed(0)}`);
            }
            speechDetected = true;
            if (silenceTimer) clearTimeout(silenceTimer);
            silenceTimer = setTimeout(() => {
              if (!callClosed && streamingSTT && speechDetected) {
                console.log('[STT-Stream] Silence detected â€” flushing stream');
                speechDetected = false;
                streamingSTT.flush();
              }
            }, SILENCE_AFTER_MS);
          }

          if (mediaCount % 100 === 0) {
            console.log(`[Stream] #${mediaCount} | streaming audio to STT`);
          }
          break;
        }

        // ── FALLBACK: legacy RMS-based silence detection ──
        if (mediaCount % 50 === 0) {
          console.log(
            `[Stream] #${mediaCount} | RMS:${speechSample.rms.toFixed(0)} | speech:${speechDetected} | ` +
            `noise:${speechSample.noiseFloorRms} | threshold:${speechSample.startThreshold} | chunks:${speechChunks.length}`
          );
        }

        if (speechSample.startedSpeech) {
          userSpeechActive = true;
          noteUserSpeechActivity();
          console.log(
            `[Stream] Speech confirmed (fallback) | RMS:${speechSample.rms.toFixed(0)} | ` +
            `noise:${speechSample.noiseFloorRms} | threshold:${speechSample.startThreshold}`
          );
          speechDetected = true;
          speechChunks.push(...consumePrerollChunks(speechState));
        } else if (speechState.gateOpen) {
          noteUserSpeechActivity();
          speechChunks.push(chunk);
        }

        if (speechState.gateOpen && speechSample.keepAlive) {
          armSpeechSilenceTimer(processUserAudio, { clearBufferedSpeech: false });
        }
        break;

        const rms = getMulawRms(chunk);

        if (mediaCount % 50 === 0) {
          console.log(`[Stream] #${mediaCount} | RMS:${rms.toFixed(0)} | speech:${speechDetected} | chunks:${speechChunks.length}`);
        }

        if (rms > RMS_THRESHOLD) {
          if (!speechDetected) {
            console.log(`[Stream] 🎤 Speech detected | RMS:${rms.toFixed(0)}`);
            speechDetected = true;
          }
          speechChunks.push(chunk);
          if (silenceTimer) clearTimeout(silenceTimer);
          silenceTimer = setTimeout(processUserAudio, SILENCE_AFTER_MS);
        } else if (speechDetected) {
          speechChunks.push(chunk);
        }
        break;
      }

      case 'mark': {
        const markName = msg.mark?.name;
        if (markName === pendingMark) {
          console.log(`[Stream] ✅ Mark received: ${markName} — now listening`);
          pendingMark = null;
          isSpeaking = false;
          isResponding = false;
          mediaCount = 0;
          clearSpeechTracking();
          startIdleTimer();
          console.log(`[Stream] Call phase: listening | callSid: ${callSid}`);
          console.log('[Stream] ✅ Listening for user...');
          if (endCallAfterMark && !callClosed) {
            endCallAfterMark = false;
            // Wait 2s so goodbye audio fully reaches the user's phone before hanging up
            console.log(`[Stream] ⏳ Waiting 2s for goodbye audio to reach user...`);
            await new Promise(r => setTimeout(r, 2000));
            if (callClosed) break; // user may have hung up during wait
            // If user started speaking during the wait, cancel the hangup and keep listening
            if (speechDetected || speechChunks.length > 0) {
              console.log(`[Stream] 🔄 User started speaking during goodbye wait — cancelling hangup, continuing call`);
              break;
            }
            const duration = ((Date.now() - callStartTime) / 1000).toFixed(1);
            console.log(`[Stream] 📞 Call complete | Duration: ${duration}s`);
            callEndReason = 'agent_goodbye';
            await endTwilioCall(callSid);
            cleanup();
          }
        }
        break;
      }

      case 'stop': {
        const duration = ((Date.now() - callStartTime) / 1000).toFixed(1);
        console.log(`[Stream] Stopped | total media: ${mediaCount} | duration: ${duration}s`);
        callEndReason = 'call_ended';
        cleanup();
        break;
      }
    }
  });

  ws.on('close', () => {
    console.log('[Stream] WebSocket closed');
    cleanup();
  });
  ws.on('error', (err) => console.error('[Stream] Error:', err.message));

  /**
   * performLanguageSwitch — switches streaming STT + TTS to a new language mid-call.
   * Safe to call multiple times; no-ops if language unchanged or call is closed.
   *
   * @param {string} newLanguage  BCP-47 language code
   * @param {string} [reason]     Log annotation
   */
  async function performLanguageSwitch(newLanguage, reason = '') {
    const normalizedLanguage = canonicalizeLanguageCode(newLanguage, language);
    if (!normalizedLanguage || normalizedLanguage === language || callClosed) return;
    console.log(`[Lang] Switching language: ${language} → ${newLanguage} | reason: ${reason}`);

    const previousLanguage = language;
    language = normalizedLanguage;
    if (langDetector) {
      langDetector.noteConfirmedLanguage(normalizedLanguage, reason || 'perform-language-switch');
    }
    removeStateTag(GLOBAL_STATE_TAGS.LANGUAGE_SWITCH_REQUESTED);
    traceEvent('language_switch_started', { from: previousLanguage, to: normalizedLanguage, reason: reason || 'perform-language-switch' });

    // Switch streaming STT
    if (streamingSTT && sttReady) {
      await streamingSTT.switchLanguage(normalizedLanguage).catch((err) => {
        console.error('[Lang] STT switch error:', err.message);
      });
    } else if (streamingSTT) {
      // STT not yet ready — update language so it connects with the correct language
      streamingSTT.language = normalizedLanguage;
    }

    // Switch streaming TTS
    if (streamingTTS && ttsReady) {
      await streamingTTS.switchLanguage(normalizedLanguage, agent?.voiceId || '').catch((err) => {
        console.error('[Lang] TTS switch error:', err.message);
      });
    }

    console.log(`[Lang] Switch complete: ${previousLanguage} → ${language} | reason: ${reason}`);
    addStateTag(GLOBAL_STATE_TAGS.LANGUAGE_SWITCH_APPLIED);
    traceEvent('language_switched', { from: previousLanguage, to: language, reason: reason || 'perform-language-switch' });
  }

  function cleanup() {
    if (callClosed) return; // avoid double-save
    callClosed = true;
    markMetric('cleanupMs');
    traceEvent('call_cleanup', { endReason: callEndReason });
    endCallAfterMark = false;
    if (silenceTimer) clearTimeout(silenceTimer);
    if (idleTimer) clearTimeout(idleTimer);
    clearFlushFallbackTimer();

    // Destroy streaming connections
    if (streamingSTT) { streamingSTT.destroy(); streamingSTT = null; sttReady = false; }
    if (streamingTTS) { streamingTTS.destroy(); streamingTTS = null; ttsReady = false; }

    console.log(`[Stream] Call phase: ended | callSid: ${callSid}`);

    // Save audio recording first — pass call duration so saveRecording can size the buffer
    const recordingPath = saveRecording(callSid, userAudioChunks, agentAudioChunks, Date.now() - callStartTime);

    saveCallLog({
      callSid,
      agentId: agent?.id,
      userId: user?.id,
      agentName: agent?.name,
      userName: user?.name,
      language,
      durationMs: Date.now() - callStartTime,
      conversationHistory,
      endReason: callEndReason,
      recordingPath,
      performance: callMetrics,
      trace: callTrace,
    });

    // Auto-trigger classified analysis computation
    const port = process.env.PORT || 3002;
    fetch(`http://127.0.0.1:${port}/api/analysis/analyze`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ callSid })
    })
      .then(async (res) => {
        if (!res.ok) console.error(`[Stream] Auto-analysis error: ${res.statusText}`);
        else console.log(`[Stream] 🎯 Auto-analysis completed successfully for ${callSid}`);
      })
      .catch((err) => console.error(`[Stream] Auto-analysis loopback failed: ${err.message}`));
  }

  function startIdleTimer() {
    if (idleTimer) clearTimeout(idleTimer);
    if (callClosed) return;
    idleTimer = setTimeout(async () => {
      if (shouldDelayIdleReengagement({
        callClosed,
        isSpeaking,
        isResponding,
        isProcessing,
        userSpeechActive,
        flushPending,
        lastUserSpeechActivityAt,
      })) {
        startIdleTimer();
        return;
      }
      idleReengageCount++;
      console.log(`[Stream] 🔄 Idle re-engagement #${idleReengageCount} / ${MAX_IDLE_REENGAGEMENTS}`);
      const langName = LANGUAGE_NAMES[language] || 'English';
      const langHint = language !== DEFAULT_LANGUAGE ? ` Respond in ${langName}.` : '';

      let prompt;
      if (idleReengageCount < MAX_IDLE_REENGAGEMENTS) {
        // Not yet at the limit — ask the LLM to re-engage naturally
        prompt = `The user has been silent for a while (silence #${idleReengageCount}). ` +
          `Gently check if they are still there. Ask a brief, natural follow-up question ` +
          `related to the conversation so far. Do not greet again. Do not re-introduce yourself. One short sentence only. ` +
          `End your response with [CONTINUE].${langHint}`;
      } else {
        // Final attempt — tell the LLM the user hasn't responded multiple times
        // and let it decide to say goodbye naturally
        prompt = `The user has not responded after ${idleReengageCount} attempts to re-engage them. ` +
          `They appear to have left or are unable to continue. ` +
          `Say a brief, warm, professional goodbye and end the conversation. ` +
          `One sentence only. End your response with [END_CALL].${langHint}`;
      }
      await agentSpeak(prompt);
    }, IDLE_SILENCE_MS);
  }

  function resetIdleTimer() {
    idleReengageCount = 0;
    startIdleTimer();
  }

  async function handleUserTranscript(transcript, source = 'streaming-stt') {
    const rawText = String(transcript || '').trim();
    if (callClosed || rawText.length < 2) return;
    if (shouldIgnoreDuplicateUserTranscript(rawText)) {
      console.log(`[STT-Stream] Ignoring duplicate user transcript (${source})`);
      return;
    }

    clearPendingUserSpeechState();
    let text = rawText;

    const sttTime = Date.now();
    console.log(`[STT-Stream] ✅ User said: "${text}"`);
    console.log(`[Stream] User transcript: "${text}" | callSid: ${callSid}`);
    markMetric('firstUserTranscriptMs', sttTime - callStartTime);

    if (isResponding || isProcessing) {
      console.log('[STT-Stream] Ignoring transcript — already responding');
      return;
    }

    const shouldWaitForDetection =
      isDynamicLanguageMode() &&
      langDetector?.phase === 'detecting' &&
      pendingDetectionPromise &&
      language === DEFAULT_LANGUAGE;

    if (shouldWaitForDetection) {
      try {
        await Promise.race([
          pendingDetectionPromise,
          new Promise((resolve) => setTimeout(resolve, DYNAMIC_DETECTION_WAIT_MS)),
        ]);
      } catch (err) {
        console.error('[Lang] Pending detection wait error:', err.message);
      }
    }

    const alignedTranscript = await resolveTranscriptThroughAsrProbe(rawText, source);
    text = alignedTranscript.transcript || rawText;
    const explicitSwitch = alignedTranscript.switchLanguage
      ? {
          language: alignedTranscript.switchLanguage,
          matchedAlias: alignedTranscript.fromProbe ? 'asr-turn-probe' : 'direct-transcript',
        }
      : detectExplicitLanguageSwitchRequest(text, language);
    let modelInput = text;
    if (explicitSwitch) {
      traceEvent('explicit_language_switch_request', {
        requestedLanguage: explicitSwitch.language,
        matchedAlias: explicitSwitch.matchedAlias,
      });
      addStateTag(GLOBAL_STATE_TAGS.LANGUAGE_SWITCH_REQUESTED);
      await performLanguageSwitch(
        explicitSwitch.language,
        alignedTranscript.fromProbe ? 'asr-turn-language-probe' : 'explicit-user-request-streaming'
      );
      modelInput = augmentInputForForcedLanguageSwitch(text, explicitSwitch.language);
      source = alignedTranscript.source || source;
    }

    const styleFeedback = detectSpeechStyleFeedback(text);
    if (styleFeedback) {
      traceEvent('style_feedback_detected', {
        source,
        preferPlainSpoken: styleFeedback.preferPlainSpoken,
        preferCodeMix: styleFeedback.preferCodeMix,
      });
      addStateTag(GLOBAL_STATE_TAGS.STYLE_FEEDBACK_SEEN);
      modelInput = augmentInputForStyleFeedback(modelInput, styleFeedback);
    }

    if (detectPersonaChallenge(text)) {
      addStateTag(GLOBAL_STATE_TAGS.PERSONA_CHALLENGE_SEEN);
      traceEvent('persona_challenge_detected', { source, text });
      modelInput = augmentInputForPersonaChallenge(modelInput);
    }

    if (isLikelyBackchannelUtterance(text)) {
      traceEvent('backchannel_detected', { source, text });
      modelInput = augmentInputForBackchannel(modelInput);
    }

    isProcessing = true;
    markMetric('firstReplyRequestedMs');
    if (idleTimer) clearTimeout(idleTimer);
    console.log(`[Stream] Call phase: thinking | callSid: ${callSid}`);

    traceEvent('user_transcript', { source, text });
    conversationHistory.push({
      role: 'user',
      parts: [{ text }],
      metadata: createTurnMetadata(source),
    });
    resetIdleTimer();

    try {
      await agentSpeak(modelInput);
    } catch (err) {
      console.error('[STT-Stream] agentSpeak error:', err.message);
    } finally {
      isProcessing = false;
    }
  }

  function scheduleFlushFallback() {
    clearFlushFallbackTimer();
    flushFallbackTimer = setTimeout(() => {
      flushFallbackTimer = null;
      if (callClosed || isSpeaking || isResponding || isProcessing) return;

      const hasRecentInterim = lastInterimTranscriptAt > 0 &&
        (Date.now() - lastInterimTranscriptAt) <= (STREAMING_FINAL_GRACE_MS + 1000);
      const promotedTranscript = hasRecentInterim ? lastInterimTranscript.trim() : '';

      if (promotedTranscript.length >= MIN_INTERIM_PROMOTION_CHARS) {
        console.log(`[STT-Stream] Promoting stable interim transcript after flush timeout: "${promotedTranscript}"`);
        void handleUserTranscript(promotedTranscript, 'streaming-stt-interim-promoted');
        return;
      }

      flushPending = false;
      if (!userSpeechActive) {
        startIdleTimer();
      }
    }, STREAMING_FINAL_GRACE_MS);
  }

  // ── Streaming STT initialization ──────────────────────────────────────────
  async function initStreamingSTT(lang) {
    try {
      if (streamingSTT) {
        streamingSTT.destroy();
        streamingSTT = null;
        sttReady = false;
      }
      streamingSTT = new StreamingSTT(lang);

      // Wire up transcript events
      streamingSTT.on('transcript', async (transcript) => {
        await handleUserTranscript(transcript, 'streaming-stt');
        return;
        if (callClosed || !transcript || transcript.trim().length < 2) return;
        const sttTime = Date.now();
        console.log(`[STT-Stream] \u2705 User said: "${transcript}"`);
        console.log(`[Stream] User transcript: "${transcript}" | callSid: ${callSid}`);
        markMetric('firstUserTranscriptMs', sttTime - callStartTime);

        // Don't process if already responding
        if (isResponding || isProcessing) {
          console.log('[STT-Stream] Ignoring transcript — already responding');
          return;
        }



        const shouldWaitForDetection =
          isDynamicLanguageMode() &&
          langDetector?.phase === 'detecting' &&
          pendingDetectionPromise &&
          language === DEFAULT_LANGUAGE;

        if (shouldWaitForDetection) {
          try {
            await Promise.race([
              pendingDetectionPromise,
              new Promise((resolve) => setTimeout(resolve, DYNAMIC_DETECTION_WAIT_MS)),
            ]);
          } catch (err) {
            console.error('[Lang] Pending detection wait error:', err.message);
          }
        }

        const explicitSwitch = detectExplicitLanguageSwitchRequest(transcript, language);
        let modelInput = transcript;
        if (explicitSwitch) {
          traceEvent('explicit_language_switch_request', {
            requestedLanguage: explicitSwitch.language,
            matchedAlias: explicitSwitch.matchedAlias,
          });
          await performLanguageSwitch(explicitSwitch.language, 'explicit-user-request-streaming');
          modelInput = augmentInputForForcedLanguageSwitch(transcript, explicitSwitch.language);
        }
        if (isLikelyBackchannelUtterance(transcript)) {
          traceEvent('backchannel_detected', { source: 'streaming-stt', text: transcript });
          modelInput = augmentInputForBackchannel(modelInput);
        }

        isProcessing = true;
        markMetric('firstReplyRequestedMs');
        if (idleTimer) clearTimeout(idleTimer);
        console.log(`[Stream] Call phase: thinking | callSid: ${callSid}`);

        traceEvent('user_transcript', { source: 'streaming-stt', text: transcript });
        conversationHistory.push({
          role: 'user',
          parts: [{ text: transcript }],
          metadata: createTurnMetadata('streaming-stt'),
        });
        resetIdleTimer();

        try {
          await agentSpeak(modelInput);
        } catch (err) {
          console.error('[STT-Stream] agentSpeak error:', err.message);
        } finally {
          isProcessing = false;
        }
      });

      streamingSTT.on('interim', (text) => {
        noteUserSpeechActivity(text);
        // Log interim transcripts for debugging
        if (mediaCount % 20 === 0) {
          console.log(`[STT-Stream] Interim: "${text}"`);
        }
      });

      streamingSTT.on('error', (err) => {
        console.error('[STT-Stream] Error:', err.message);
        sttReady = false;
      });

      streamingSTT.on('ready', ({ language: readyLanguage, model } = {}) => {
        sttReady = true;
        if (readyLanguage || model) {
          console.log(`[STT-Stream] Ready | lang=${readyLanguage || language} | model=${model || 'unknown'}`);
        }
      });

      streamingSTT.on('close', ({ recoverable, reconnectAttempt, maxReconnectAttempts } = {}) => {
        sttReady = false;
        if (recoverable) {
          console.log(
            `[STT-Stream] Connection interrupted — attempting reconnect ` +
            `(${reconnectAttempt || 1}/${maxReconnectAttempts || 1})`
          );
          return;
        }
        console.log('[STT-Stream] Connection lost — falling back to sync STT');
      });

      await streamingSTT.connect();
      sttReady = true;
      markMetric('sttReadyMs');
      traceEvent('stt_ready', { sttLanguage: lang });
      console.log('[STT-Stream] \u2705 Ready — streaming audio to Google STT');
    } catch (err) {
      console.error('[STT-Stream] Init failed, using sync fallback:', err.message);
      sttReady = false;
    }
  }

  // ── Streaming TTS initialization ──────────────────────────────────────────
  async function initStreamingTTS(lang, options = {}) {
    try {
      const { force = false } = options;
      if (streamingTTS && ttsReady && !force && streamingTTS.language === lang) {
        return;
      }
      if (streamingTTS) {
        streamingTTS.destroy();
        streamingTTS = null;
        ttsReady = false;
      }
      const voiceId = agent?.voiceId || 'manan';
      if (!lockedGender) {
        lockedGender = resolveVoiceProfileHint(voiceId) || (process.env.VOICE_TTS_PROFILE || 'male').toLowerCase();
        console.log(`[TTS] Gender locked: ${lockedGender} for entire call`);
      }
      streamingTTS = new StreamingTTS(lang, voiceId, lockedGender);

      streamingTTS.on('error', (err) => {
        console.error('[TTS-Stream] Error:', err.message);
        ttsReady = false;
      });

      streamingTTS.on('close', () => {
        ttsReady = false;
        console.log('[TTS-Stream] Connection lost — falling back to sync TTS');
      });

      await streamingTTS.connect();
      ttsReady = true;
      markMetric('ttsReadyMs');
      traceEvent('tts_ready', { ttsLanguage: lang });
      console.log('[TTS-Stream] \u2705 Ready — streaming TTS via Google Cloud');
    } catch (err) {
      console.error('[TTS-Stream] Init failed, using sync fallback:', err.message);
      ttsReady = false;
    }
  }

  async function processUserAudio() {
    if (callClosed || isSpeaking || isProcessing) return;

    if (speechChunks.length < MIN_SPEECH_CHUNKS) {
      console.log(`[Stream] Ignored: too few chunks (${speechChunks.length} < ${MIN_SPEECH_CHUNKS})`);
      clearSpeechTracking();
      return;
    }

    const combined = Buffer.concat(speechChunks);
    speechChunks.length = 0;
    speechDetected = false;
    clearPendingUserSpeechState();

    console.log(`[Stream] Processing ${combined.length} bytes of speech`);
    isProcessing = true;
    if (idleTimer) clearTimeout(idleTimer);
    console.log(`[Stream] Call phase: thinking | callSid: ${callSid}`);

    try {
      const sttStart = Date.now();
      const pcm = mulawToPcm(combined);
      const wav = createWavBuffer(pcm, 8000, 1, 16);

      console.log(`[Stream] STT → Google (${wav.length} bytes)`);
      const sttResult = isDynamicLanguageMode()
        ? await speechToTextWithMetadata(wav, DYNAMIC_LANGUAGE, { preferredLanguage: language })
        : {
            transcript: await speechToText(wav, language),
            detectedLanguage: language,
          };
      const transcript = sttResult.transcript;
      console.log(`[Perf] STT latency: ${Date.now() - sttStart} ms`);
      console.log(`[Stream] User said: "${transcript}"`);

      if (!transcript || transcript.trim().length < 2) {
        console.log('[Stream] Empty transcript, listening again...');
        console.log(`[Stream] Call phase: listening | callSid: ${callSid}`);
        return;
      }

      console.log(`[Stream] User transcript: "${transcript}" | callSid: ${callSid}`);
      if (isDynamicLanguageMode()) {
        await setActiveLanguage(sttResult.detectedLanguage, 'sync STT detection');
      }
      const explicitSwitch = detectExplicitLanguageSwitchRequest(transcript, language);
      let modelInput = transcript;
      if (explicitSwitch) {
        traceEvent('explicit_language_switch_request', {
          requestedLanguage: explicitSwitch.language,
          matchedAlias: explicitSwitch.matchedAlias,
        });
        addStateTag(GLOBAL_STATE_TAGS.LANGUAGE_SWITCH_REQUESTED);
        await performLanguageSwitch(explicitSwitch.language, 'explicit-user-request-sync');
        modelInput = augmentInputForForcedLanguageSwitch(transcript, explicitSwitch.language);
      }
      const styleFeedback = detectSpeechStyleFeedback(transcript);
      if (styleFeedback) {
        addStateTag(GLOBAL_STATE_TAGS.STYLE_FEEDBACK_SEEN);
        traceEvent('style_feedback_detected', {
          source: 'sync-stt',
          preferPlainSpoken: styleFeedback.preferPlainSpoken,
          preferCodeMix: styleFeedback.preferCodeMix,
        });
        modelInput = augmentInputForStyleFeedback(modelInput, styleFeedback);
      }
      if (detectPersonaChallenge(transcript)) {
        addStateTag(GLOBAL_STATE_TAGS.PERSONA_CHALLENGE_SEEN);
        traceEvent('persona_challenge_detected', { source: 'sync-stt', text: transcript });
        modelInput = augmentInputForPersonaChallenge(modelInput);
      }
      if (isLikelyBackchannelUtterance(transcript)) {
        traceEvent('backchannel_detected', { source: 'sync-stt', text: transcript });
        modelInput = augmentInputForBackchannel(modelInput);
      }
      markMetric('firstUserTranscriptMs');
      markMetric('firstReplyRequestedMs');
      traceEvent('user_transcript', { source: 'sync-stt', text: transcript });
      conversationHistory.push({
        role: 'user',
        parts: [{ text: transcript }],
        metadata: createTurnMetadata('sync-stt'),
      });

      resetIdleTimer();



      await agentSpeak(modelInput);

    } catch (err) {
      console.error('[Stream] processUserAudio error:', err.message);
      console.log(`[Stream] Call phase: listening (error recovery) | callSid: ${callSid}`);
    } finally {
      isProcessing = false;
    }
  }

  // ─── agentSpeak ─────────────────────────────────────────────────────────────
  async function agentSpeak(input, options = {}) {
    const { isGreeting = false, skipLlm = false } = options;
    if (!agent || (!skipLlm && !geminiKey)) {
      console.error('[Stream] Missing agent/keys');
      return;
    }

    try {
      isResponding = true;
      const overallStart = Date.now();

      if (skipLlm) {
        // ── Direct TTS (no LLM) ──
        const rawText = String(input || '');
        endCallAfterMark = shouldAutoHangup(rawText);
        const agentText = optimizeForVoice(stripSignalTokens(rawText), { isGreeting, language });
        if (!agentText) { isResponding = false; return; }

        console.log(`[Stream] Agent: "${agentText}"`);
        conversationHistory.push({
          role: 'model',
          parts: [{ text: agentText }],
          metadata: createTurnMetadata(isGreeting ? 'template-greeting' : 'direct-tts'),
        });
        recentAgentSentences.push(agentText);
        if (recentAgentSentences.length > MAX_RECENT_SENTENCES) recentAgentSentences.shift();
        if (endCallAfterMark && idleTimer) { clearTimeout(idleTimer); idleTimer = null; }
        console.log(`[Stream] Agent transcript: "${agentText}" | callSid: ${callSid}`);
        console.log(`[Stream] Call phase: speaking | callSid: ${callSid}`);

        if (ENABLE_STREAMING && ttsReady && streamingTTS) {
          await doStreamingTtsAndSend(agentText, { isGreeting });
        } else {
          await doTtsAndSend(agentText, { isGreeting });
        }
        if (isGreeting) {
          addStateTag(GLOBAL_STATE_TAGS.GREETING_DONE);
          addStateTag(GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_PENDING);
        }
        markTurnComplete(isGreeting);
        console.log(`[Perf] Total agent turn: ${Date.now() - overallStart} ms (direct)`);

      } else {
        // ── LLM reply: stream LLM with pipelined TTS ──
        const llmStart = Date.now();
        const systemPrompt = buildRuntimeSystemPrompt(agent, user, language, conversationHistory, {
          stateTags: listStateTags(),
          agentLabels: configuredAgentLabels,
        });
        const history = isGreeting ? [] : normalizeGeminiHistory(conversationHistory.slice(0, -1));
        const isFirstBusinessTurnPending = !isGreeting && hasStateTag(GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_PENDING);
        const shouldForceContinuation = isFirstBusinessTurnPending || shouldForceBusinessContinuation(conversationHistory, isGreeting);
        const modelInput = shouldForceContinuation
          ? augmentInputForBusinessContinuation(input)
          : input;
        const lastUserText = [...conversationHistory]
          .reverse()
          .find((turn) => turn?.role === 'user')
          ?.parts?.[0]?.text || '';

        // If any [SWITCH_LANG] token was present in a prior LLM response,
        // it will have already triggered performLanguageSwitch before TTS.
        // fullAgentText is checked after assembly below.

        let fullAgentText = '';
        let firstSentenceSpoken = false;
        const spokenSentencesThisTurn = [];
        const spokenTurnLanguages = new Set();
        let turnLanguage = language;
        let earlyAppliedSwitchLang = null;

        // ── Use streaming TTS if available, otherwise sync TTS pipeline ──
        const useStreamingTTS = ENABLE_STREAMING && ttsReady && streamingTTS;
        let ttsQueue = null;

        async function resolveSentenceForSpeech(sentence) {
          const plan = planSentenceSpeech(sentence, {
            currentLanguage: turnLanguage,
            lastUserText,
          });

          if (plan.shouldSwitch && plan.requestedLanguage && plan.requestedLanguage !== language) {
            addStateTag(GLOBAL_STATE_TAGS.LANGUAGE_SWITCH_REQUESTED);
            await performLanguageSwitch(plan.requestedLanguage, 'llm-signal-early');
            earlyAppliedSwitchLang = plan.requestedLanguage;
            turnLanguage = language;
          } else if (plan.shouldSwitch && plan.requestedLanguage) {
            earlyAppliedSwitchLang = plan.requestedLanguage;
            turnLanguage = plan.requestedLanguage;
          } else if (plan.requestedLanguage) {
            traceEvent('language_switch_ignored', {
              requestedLanguage: plan.requestedLanguage,
              currentLanguage: language,
              userText: lastUserText,
            });
          }

          const sentenceLanguage = plan.shouldSwitch ? turnLanguage : plan.spokenLanguage;
          let optimized = optimizeForVoice(plan.cleanedText, { isGreeting, language: sentenceLanguage });
          optimized = stripRedundantFirstTurnIntro(optimized, agent, shouldForceContinuation, {
            preserveOriginalOnEmpty: !isFirstBusinessTurnPending,
          }).trim();

          return {
            optimized,
            sentenceLanguage,
          };
        }

        async function enqueueAgentSentence(text, sentenceLanguage) {
          const optimized = String(text || '').trim();
          if (!optimized) return false;

          if (shouldSuppressFirstBusinessTurnSentence(optimized, {
            conversationHistory,
            agent,
            user,
            languageMode,
            activeLanguage: sentenceLanguage,
          })) {
            console.log(`[Stream] Skipping repeated intro sentence: "${optimized.slice(0, 60)}"`);
            return false;
          }

          if (shouldSuppressRepeatedIdentitySentence(optimized, {
            conversationHistory,
            agent,
            user,
            languageMode,
            activeLanguage: sentenceLanguage,
            latestUserText: lastUserText,
          })) {
            console.log(`[Stream] Skipping repeated identity sentence: "${optimized.slice(0, 60)}"`);
            return false;
          }

          const duplicateThisTurn = isSentenceDuplicate(optimized, spokenSentencesThisTurn);
          const duplicateAcrossTurns = firstSentenceSpoken && isSentenceDuplicate(optimized, recentAgentSentences);
          if (duplicateThisTurn || duplicateAcrossTurns) {
            console.log(`[Stream] \u26A0\uFE0F Skipping duplicate: "${optimized.slice(0, 60)}"`);
            return false;
          }

          spokenSentencesThisTurn.push(optimized);
          spokenTurnLanguages.add(sentenceLanguage);
          recentAgentSentences.push(optimized);
          if (recentAgentSentences.length > MAX_RECENT_SENTENCES) recentAgentSentences.shift();

          if (!firstSentenceSpoken) {
            firstSentenceSpoken = true;
            markMetric('firstReplyFirstSentenceMs');
            console.log(`[Perf] LLM time-to-first-sentence: ${Date.now() - llmStart} ms`);
            console.log(`[Stream] Call phase: speaking | callSid: ${callSid}`);
          }

          console.log(`[Stream] Agent (${useStreamingTTS ? 'streaming TTS' : 'queued'}): "${optimized}"`);

          if (useStreamingTTS) {
            void streamingTTS.synthesize(optimized);
          } else if (ttsQueue) {
            ttsQueue.push({
              text: optimized,
              audioPromise: textToSpeech(optimized, sentenceLanguage, agent.voiceId || 'manan', lockedGender),
            });
          }

          if (isFirstBusinessTurnPending) {
            completeFirstBusinessTurn('spoken');
          }

          return true;
        }

        async function recoverFirstBusinessTurn() {
          if (!isFirstBusinessTurnPending || spokenSentencesThisTurn.length > 0) return false;

          traceEvent('first_business_turn_retry', { currentLanguage: turnLanguage });
          const retryInput = `${augmentInputForBusinessContinuation(input)}\n\nSYSTEM: Your previous draft restarted the opening. Output only the next business step in one short natural sentence.`;
          const regenerated = await generateResponse(systemPrompt, history, retryInput, geminiKey, turnLanguage);
          const { optimized, sentenceLanguage } = await resolveSentenceForSpeech(regenerated);
          if (!optimized) return false;
          return enqueueAgentSentence(optimized, sentenceLanguage);
        }

        if (useStreamingTTS) {
          // ── STREAMING TTS PATH: send audio to Twilio chunk-by-chunk ──
          // Listen for streaming TTS audio chunks and send to Twilio immediately
          const audioHandler = (audioChunk) => {
            if (callClosed) return;
            markAudioStart(isGreeting);
            // Google streaming TTS already emits 8kHz mu-law audio.
            sendMulawToTwilio(ws, streamSid, audioChunk, agentAudioChunks, userAudioLength, agentPlayheadSamples, (newPlayhead) => { agentPlayheadSamples = newPlayhead; });
          };
          streamingTTS.on('audio', audioHandler);

          try {
            fullAgentText = await generateResponseStream(systemPrompt, history, modelInput, geminiKey, async (sentence) => {
              const sentencePlan = await resolveSentenceForSpeech(sentence);
              await enqueueAgentSentence(sentencePlan.optimized, sentencePlan.sentenceLanguage);
              return;
              const cleaned = stripSignalTokens(sentence);
              let optimized = optimizeForVoice(cleaned, { isGreeting, language });
              optimized = stripRedundantFirstTurnIntro(optimized, agent, shouldForceContinuation).trim();
              if (!optimized) return;

              if (shouldSuppressFirstBusinessTurnSentence(optimized, {
                conversationHistory,
                agent,
                user,
                languageMode,
                activeLanguage: language,
              })) {
                console.log(`[Stream] Skipping repeated intro sentence: "${optimized.slice(0, 60)}"`);
                return;
              }

              const duplicateThisTurn = isSentenceDuplicate(optimized, spokenSentencesThisTurn);
              const duplicateAcrossTurns = firstSentenceSpoken && isSentenceDuplicate(optimized, recentAgentSentences);
              if (duplicateThisTurn || duplicateAcrossTurns) {
                console.log(`[Stream] \u26A0\uFE0F Skipping duplicate: "${optimized.slice(0, 60)}"`);
                return;
              }
              spokenSentencesThisTurn.push(optimized);
              recentAgentSentences.push(optimized);
              if (recentAgentSentences.length > MAX_RECENT_SENTENCES) recentAgentSentences.shift();

              if (!firstSentenceSpoken) {
                firstSentenceSpoken = true;
                markMetric('firstReplyFirstSentenceMs');
                console.log(`[Perf] LLM time-to-first-sentence: ${Date.now() - llmStart} ms`);
                console.log(`[Stream] Call phase: speaking | callSid: ${callSid}`);
              }

              console.log(`[Stream] Agent (streaming TTS): "${optimized}"`);

              // Synthesize via streaming TTS — audio chunks emit in real-time to Twilio
              void streamingTTS.synthesize(optimized);
            }, language);
            await recoverFirstBusinessTurn();
            await streamingTTS.waitForIdle();
          } catch (streamErr) {
            console.warn('[Stream] LLM stream failed, using fallback:', streamErr.message);
            fullAgentText = await generateResponse(systemPrompt, history, modelInput, geminiKey, language);
            console.log(`[Perf] LLM latency (fallback): ${Date.now() - llmStart} ms`);

            const { optimized, sentenceLanguage } = await resolveSentenceForSpeech(fullAgentText);
            if (optimized) {
              console.log(`[Stream] Call phase: speaking (fallback) | callSid: ${callSid}`);
              await enqueueAgentSentence(optimized, sentenceLanguage);
              await recoverFirstBusinessTurn();
              await streamingTTS.waitForIdle();
              fullAgentText = optimized;
            }
          }

          // Remove the audio handler
          streamingTTS.removeListener('audio', audioHandler);

        } else {
          // ── SYNC TTS PATH (fallback): existing polling-based pipeline ──
          ttsQueue = []; // Array of { text, audioPromise }
          let sendCursor = 0;
          let allSentencesQueued = false;

          // Concurrent sender: processes TTS results in order as they complete
          const senderLoop = (async () => {
            while (true) {
              if (sendCursor >= ttsQueue.length) {
                if (allSentencesQueued) break;
                await new Promise(r => setTimeout(r, SYNC_TTS_POLL_MS));
                continue;
              }
              const task = ttsQueue[sendCursor];
              const ttsStart = Date.now();
              const audio = await task.audioPromise;
              const ttsMs = Date.now() - ttsStart;

              if (audio) {
                markAudioStart(isGreeting);
                console.log(`[Perf] TTS latency: ${ttsMs} ms | "${task.text.slice(0, 50)}"`);
                const pcmData = audio.slice(44); // strip WAV header
                const mulaw = pcmToMulaw(pcmData);
                console.log(`[Stream] Sending audio ${mulaw.length} bytes \u2192 Twilio`);
                sendMulawToTwilio(ws, streamSid, mulaw, agentAudioChunks, userAudioLength, agentPlayheadSamples, (newPlayhead) => { agentPlayheadSamples = newPlayhead; });
              } else {
                console.error(`[Stream] TTS returned null for: "${task.text.slice(0, 50)}"`);
              }
              sendCursor++;
            }
          })();

          try {
            fullAgentText = await generateResponseStream(systemPrompt, history, modelInput, geminiKey, async (sentence) => {
              const sentencePlan = await resolveSentenceForSpeech(sentence);
              await enqueueAgentSentence(sentencePlan.optimized, sentencePlan.sentenceLanguage);
              return;
              const cleaned = stripSignalTokens(sentence);
            }, language);
          } catch (streamErr) {
            console.warn('[Stream] LLM stream failed, using fallback:', streamErr.message);
            fullAgentText = await generateResponse(systemPrompt, history, modelInput, geminiKey, language);
            console.log(`[Perf] LLM latency (fallback): ${Date.now() - llmStart} ms`);

            const { optimized, sentenceLanguage } = await resolveSentenceForSpeech(fullAgentText);
            if (optimized) {
              console.log(`[Stream] Call phase: speaking (fallback) | callSid: ${callSid}`);
              await enqueueAgentSentence(optimized, sentenceLanguage);
              fullAgentText = optimized;
            }
          }

          await recoverFirstBusinessTurn();
          allSentencesQueued = true;
          await senderLoop;
        }

        // ── Check for [SWITCH_LANG] signal in completed LLM output ──
        const switchLang = extractSwitchLangSignal(fullAgentText);
        if (switchLang && switchLang !== earlyAppliedSwitchLang && langDetector && shouldHonorLlmSwitchSignal(switchLang, lastUserText, language)) {
          langDetector.onLlmSignal(switchLang);
          // Non-blocking — switch takes effect before the next user turn
          performLanguageSwitch(switchLang, 'llm-signal').catch((err) => {
            console.error('[Lang] LLM-signal switch error:', err.message);
          });
        } else if (switchLang && switchLang !== earlyAppliedSwitchLang) {
          traceEvent('language_switch_ignored', {
            requestedLanguage: switchLang,
            currentLanguage: language,
            userText: lastUserText,
          });
        }

        // Send a single mark at the end of all audio
        isSpeaking = true;
        markCounter++;
        const mark = `done-${Date.now()}-${markCounter}`;
        pendingMark = mark;
        sendMarkToTwilio(ws, streamSid, mark);

        endCallAfterMark = shouldAutoHangup(fullAgentText);
        const spokenAgentText = spokenSentencesThisTurn.join(' ').trim();
        const metadataLanguage = spokenTurnLanguages.size === 1
          ? [...spokenTurnLanguages][0]
          : (turnLanguage || language);
        fullAgentText = spokenAgentText || optimizeForVoice(stripSignalTokens(fullAgentText), { isGreeting, language: metadataLanguage });
        fullAgentText = stripRedundantFirstTurnIntro(fullAgentText, agent, shouldForceContinuation, {
          preserveOriginalOnEmpty: !isFirstBusinessTurnPending,
        }).trim();
        if (fullAgentText) {
          conversationHistory.push({
            role: 'model',
            parts: [{ text: fullAgentText }],
            metadata: createTurnMetadata(
              useStreamingTTS ? 'llm-streaming-tts' : 'llm-sync-tts',
              metadataLanguage,
              { languages: normalizeDeterministicLabels([...spokenTurnLanguages]) }
            ),
          });
          if (endCallAfterMark && idleTimer) { clearTimeout(idleTimer); idleTimer = null; }
        }
        markTurnComplete(isGreeting);

        console.log(`[Perf] Total agent turn: ${Date.now() - overallStart} ms (${useStreamingTTS ? 'streaming TTS' : 'sync TTS'})`);
      }

    } catch (err) {
      console.error('[Stream] agentSpeak error:', err.message);
      isSpeaking = false;
      isResponding = false;
      endCallAfterMark = false;
      pendingMark = null;
      console.log(`[Stream] Call phase: listening (error) | callSid: ${callSid}`);
    }
  }

  // ─── TTS and send to Twilio ─────────────────────────────────────────────────
  async function doTtsAndSend(text, options = {}) {
    const { isGreeting = false } = options;
    isSpeaking = true;
    markCounter++;
    const mark = `done-${Date.now()}-${markCounter}`;
    pendingMark = mark;

    const ttsStart = Date.now();
    console.log('[Stream] Calling TTS...');
    const ttsAudio = await textToSpeech(text, language, agent.voiceId || 'manan', lockedGender);
    console.log(`[Perf] TTS latency: ${Date.now() - ttsStart} ms`);

    if (!ttsAudio) {
      console.error('[Stream] TTS returned null');
      isSpeaking = false;
      isResponding = false;
      pendingMark = null;
      console.log(`[Stream] Call phase: listening (TTS null) | callSid: ${callSid}`);
      return;
    }

    // TTS returns WAV — strip 44-byte header, convert PCM→mulaw
    const pcm = ttsAudio.slice(44);
    const mulaw = pcmToMulaw(pcm);
    markAudioStart(isGreeting);

    console.log(`[Stream] Sending audio ${mulaw.length} bytes → Twilio`);
    sendMulawToTwilio(ws, streamSid, mulaw, agentAudioChunks, userAudioLength, agentPlayheadSamples, (newPlayhead) => { agentPlayheadSamples = newPlayhead; });
    sendMarkToTwilio(ws, streamSid, mark);
  }

  async function doStreamingTtsAndSend(text, options = {}) {
    const { isGreeting = false } = options;
    isSpeaking = true;
    markCounter++;
    const mark = `done-${Date.now()}-${markCounter}`;
    pendingMark = mark;

    const audioHandler = (audioChunk) => {
      if (callClosed) return;
      markAudioStart(isGreeting);
      sendMulawToTwilio(ws, streamSid, audioChunk, agentAudioChunks, userAudioLength, agentPlayheadSamples, (newPlayhead) => { agentPlayheadSamples = newPlayhead; });
    };

    streamingTTS.on('audio', audioHandler);
    try {
      await streamingTTS.synthesize(text);
      await streamingTTS.waitForIdle();
      sendMarkToTwilio(ws, streamSid, mark);
    } finally {
      streamingTTS.removeListener('audio', audioHandler);
    }
  }
}

/**
 * Send mulaw audio to Twilio and record agent audio with sequential playhead offsets.
 *
 * Twilio plays media events in FIFO order, so we track a sequential playhead.
 * When agent starts a new utterance, we snap the playhead to max(current playhead, userAudioLength)
 * so the agent audio doesn't overlap with user speech in the recording.
 * Within a single TTS utterance, chunks are placed back-to-back.
 */
function sendMulawToTwilio(ws, streamSid, mulawBuffer, agentAudioChunks, userAudioLen, currentPlayhead, setPlayhead) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  const CHUNK = 320;
  // Snap playhead: if user audio has advanced past the current playhead, jump forward
  let playhead = Math.max(currentPlayhead, userAudioLen);
  for (let i = 0; i < mulawBuffer.length; i += CHUNK) {
    const slice = mulawBuffer.slice(i, i + CHUNK);
    if (agentAudioChunks) {
      agentAudioChunks.push({ offsetSamples: playhead, payload: slice });
      playhead += slice.length;
    }
    ws.send(JSON.stringify({
      event: 'media',
      streamSid,
      media: { payload: slice.toString('base64') },
    }));
  }
  // Update the caller's playhead
  if (setPlayhead) setPlayhead(playhead);
}

function sendMarkToTwilio(ws, streamSid, name) {
  if (!ws || ws.readyState !== WebSocket.OPEN) return;
  ws.send(JSON.stringify({ event: 'mark', streamSid, mark: { name } }));
  console.log(`[Stream] Mark sent: ${name}`);
}

function buildSystemPrompt(agent, user, language) {
  if (!agent) return 'You are a helpful voice assistant. Always respond naturally and conversationally.' + buildLanguageInstruction(language || DEFAULT_LANGUAGE);
  const speakingName = agent.personaName || agent.name;
  const companyName = agent.companyName || '';
  const workflowPromptBlock = buildAgentWorkflowPromptBlock(agent);

  // ── CONTEXT BLOCK: Prepended BEFORE the agent's own prompt to override any opening instructions ──
  let prompt = `CONTEXT: You are ${speakingName}${companyName ? ` from ${companyName}` : ''}. You are on a LIVE PHONE CALL.
IMPORTANT: Your short opening line already happened in the first message in the conversation history. DO NOT start again with hello, hi, namaste, or how-are-you small talk. DO NOT introduce yourself again. DO NOT say your name or company name again. Jump straight into the conversation.\n\n`;

  // ── Agent's original persona/scenario prompt (with {{AGENT_NAME}} replaced) ──
  prompt += agent.systemPrompt.replace(/\{\{AGENT_NAME\}\}/g, speakingName);
  if (workflowPromptBlock) prompt += workflowPromptBlock;

  // ── Strict rules (appended after, but the CONTEXT block above takes priority) ──
  prompt += `\n\n--- STRICT RULES (never violate) ---
1. OPENING ALREADY DONE: You already used your opening line in your first message. NEVER say your name or "${companyName}" again. NEVER repeat hello, hi, namaste, how are you, or any other greeting-style opener. Jump to substance immediately.
2. PHONE CALL: Usually 1-3 short spoken sentences per turn. No lists, no markdown, no IDs, no brackets.
3. NO REPETITION: Each response must be NEW content. Never restate anything you already said.
4. PROFESSIONAL: Get to the point. After the opening line, immediately move to the purpose of the call. Don't waste the customer's time with small talk unless they initiate it.
5. NATURAL: Match the user's energy. Use brief spoken acknowledgements when helpful. Use occasional fillers ("so", "actually"). Vary phrasing.
6. ONE QUESTION: Ask at most ONE question per turn.
7. SIGNAL TOKEN: EVERY response MUST end with [CONTINUE] or [END_CALL]. Invisible to user. Never skip.
8. ENDING RULES (CRITICAL — READ CAREFULLY):
   - Use [END_CALL] ONLY when the USER EXPLICITLY says they want to end the call (e.g. "bye", "goodbye", "I have to go", "talk later", "that's all", "no thanks, bye", "I'm done").
   - You must NEVER end the call on your own. NEVER. Even if you think the conversation is complete, the purpose is fulfilled, or there is nothing more to discuss — always use [CONTINUE] and wait for the user.
   - After making your point or finishing a topic, ask a follow-up question and use [CONTINUE]. Let the USER decide when the call is over.
   - The ONLY exception is if a system message explicitly tells you the user has been unresponsive multiple times — then you may say goodbye with [END_CALL].
   - When the user does say goodbye: give ONE brief warm farewell + [END_CALL]. No follow-up questions after goodbye.
9. LANGUAGE SWITCH: If the user explicitly and clearly asks you to switch to a different language (e.g. "speak in Hindi", "Tamil la pesunga", "Kannada alli matadi"):
   - Output [SWITCH_LANG:xx-IN] at the VERY START of your response (e.g. [SWITCH_LANG:hi-IN])
   - Then immediately speak your full response in that language.
   - Never say you cannot switch languages.
   - DO NOT output [SWITCH_LANG] if the user is merely mentioning a language (e.g. "what is Hindi?").
   - Only trigger on clear, direct requests to change the conversation language.
   - Valid codes: en-IN, hi-IN, ta-IN, te-IN, kn-IN, ml-IN, bn-IN, mr-IN, gu-IN, pa-IN, od-IN`;

  // ── Customer context ──
  prompt += `\n\n--- BACKEND ENFORCED VOICE GUARDRAILS ---
1. These backend guardrails override any weaker agent-specific instruction.
2. Speak in natural spoken form for the selected language so TTS sounds clean and professional.
3. Never use awkward mixed time formats like "4:00 बजे"; use natural spoken time such as "4 बजे" or the equivalent in the selected language.
4. Never repeat time words or units such as "बजे बजे", "PM PM", or any equivalent in another language.
5. If the user gives a callback time, confirm it once briefly and stop. Do not ask extra calendar or scheduling questions unless the user requested them.
6. If the user says they are busy, asks to speak later, or asks to end the call, give one brief confirmation and close with [END_CALL]. Do not continue the topic.
7. Ask at most one question in a turn, and ask zero questions when the user is ending the call.
8. Keep every reply crisp, professional, and non-repetitive.
9. Default to the plainest natural spoken version of the sentence, not the formal or literary one.
10. Prefer everyday spoken wording over textbook or overly formal wording in every language.
11. Use natural code-mixing when that is how real speakers would talk. Do not force awkward literal translations of common business words.
12. Never leave raw shorthand like "Rs", "%", "EMI", "OTP", dates, or long digit strings in a form that would sound odd if spoken aloud.`;
  prompt += `\n13. If the user says your wording is too formal, too difficult, or hard to follow, restate it immediately in simpler everyday speech with more natural code-mixing. Do not hide behind a generic clarification if the feedback is understandable.`;
  prompt += `\n14. If the user says they do not understand the current language, switch immediately to a language they can follow. Do not keep using the rejected language.`;
  prompt += `\n15. If the user says you sound robotic or asks whether you are AI, do not debate identity. Do not say you are a human agent or that you are not AI. Briefly acknowledge and steer back to the account topic.`;

  if (user) {
    const ctx = Object.entries(user)
      .filter(([k]) => k !== 'id')
      .map(([k, v]) => `${k}: ${v}`)
      .join('\n');
    prompt += `\n\n--- Customer Context (use naturally, don't dump) ---\n${ctx}`;
  }

  // ── Language instruction ──
  prompt += buildLanguageInstruction(language || DEFAULT_LANGUAGE);
  return prompt;
}

function buildRuntimeSystemPrompt(agent, user, language, conversationHistory = [], runtimeContext = {}) {
  if (!agent) {
    return 'You are a helpful voice assistant. Always respond naturally and conversationally.' +
      buildLanguageInstruction(language || DEFAULT_LANGUAGE);
  }

  const speakingName = agent.personaName || agent.name;
  const companyName = agent.companyName || '';
  const workflowPromptBlock = buildAgentWorkflowPromptBlock(agent);
  const adaptiveStyleContext = buildAdaptiveSpeechStyleContext(conversationHistory, language || DEFAULT_LANGUAGE);
  const stateTags = normalizeDeterministicLabels(runtimeContext?.stateTags || []);
  const agentLabels = normalizeDeterministicLabels(runtimeContext?.agentLabels || getAgentDeterministicLabels(agent));

  let prompt = `CALL CONTEXT: You are ${speakingName}${companyName ? ` from ${companyName}` : ''} on a live phone call.
The short opening line already happened in the first assistant turn. Do not restart with hello, hi, namaste, or how-are-you small talk. Do not repeat your name or company unless the user directly asks.

AGENT ROLE:
${agent.systemPrompt.replace(/\{\{AGENT_NAME\}\}/g, speakingName)}
${workflowPromptBlock}

CALL RULES:
- Sound like a real phone caller, not a script or written document.
- Use 1-2 short spoken sentences per turn, with at most one question.
- Go straight to the next business step after the opening line.
- Do not repeat earlier lines unless the user asks for clarification.
- Default to the plainest natural spoken version of each line, not the formal or literary one.
- Match the user's energy, wording simplicity, and code-mixing naturally.
- If the user reacts to your wording as too formal, too difficult, or too translated, immediately restate it in simpler everyday speech with more natural code-mixing instead of giving a generic clarification.
- End every reply with [CONTINUE] or [END_CALL].
- Use [END_CALL] only when the user explicitly ends the call, asks to talk later, or a system message says the user stayed unresponsive multiple times.
- If the user clearly asks to switch language, start with [SWITCH_LANG:xx-IN] and then continue fully in that language.
- If the user says they do not understand the current language, switch immediately to the language they can follow. Do not keep using the rejected language.
- When you switch languages, continue the same business point. Do not restart by introducing yourself again unless the user directly asked for your identity in that same turn.
- If the user says you sound robotic or asks whether you are AI, do not argue about identity and do not say you are a human agent. Briefly acknowledge and steer back to the account discussion.
- Never leave shorthand like Rs, %, OTP, EMI, dates, times, or long digit strings in a form that would sound odd aloud.
- If the user gives a callback time, confirm it briefly once and stop there.${adaptiveStyleContext}`;

  if (stateTags.length) {
    prompt += `\n\nDETERMINISTIC CALL STATE TAGS (authoritative runtime state):\n- ${stateTags.join('\n- ')}\nTreat completed state tags as facts. Do not repeat actions that are already complete.`;
  }

  if (agentLabels.length) {
    prompt += `\n\nAGENT FLOW LABELS:\n- ${agentLabels.join('\n- ')}\nUse them as business-flow anchors, but do not read the labels aloud.`;
  }

  if (user) {
    const ctx = Object.entries(user)
      .filter(([key]) => key !== 'id')
      .map(([key, value]) => `${key}: ${value}`)
      .join('\n');
    prompt += `\n\nCUSTOMER CONTEXT (use naturally, never dump verbatim):\n${ctx}`;
  }

  prompt += buildLanguageInstruction(language || DEFAULT_LANGUAGE);
  return prompt;
}

module.exports = {
  augmentInputForBackchannel,
  augmentInputForBusinessContinuation,
  handleTwilioMediaStream,
  augmentInputForForcedLanguageSwitch,
  augmentInputForPersonaChallenge,
  buildAdaptiveSpeechStyleContext,
  GLOBAL_STATE_TAGS,
  buildRuntimeSystemPrompt,
  buildSystemPrompt,
  detectPersonaChallenge,
  detectExplicitLanguageSwitchRequest,
  didUserAskForIdentity,
  getAgentDeterministicLabels,
  getGreetingText,
  getPreferredLanguage,
  hasLanguageDiscomfortSignal,
  hasStyleFeedbackSignal,
  inferDominantScriptLanguage,
  isLikelyBackchannelUtterance,
  isSentenceDuplicate,
  normalizeDeterministicLabels,
  optimizeForVoice,
  planSentenceSpeech,
  shouldDelayIdleReengagement,
  shouldForceBusinessContinuation,
  shouldSuppressFirstBusinessTurnSentence,
  shouldSuppressRepeatedIdentitySentence,
  shouldHonorLlmSwitchSignal,
  stripRedundantFirstTurnIntro,
};
