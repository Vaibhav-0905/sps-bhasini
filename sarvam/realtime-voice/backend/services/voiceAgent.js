/**
 * voiceAgent.js - Google STT/TTS + Gemini LLM helpers
 */

const { GoogleGenAI } = require('@google/genai');
const {
  GOOGLE_TTS_SAMPLE_RATE_HZ,
  buildRecognitionConfig,
  getDynamicRecognitionModelCandidates,
  getRecognitionModelCandidates,
  getSpeechClient,
  getTextToSpeechClient,
  isModelCompatibilityError,
  normalizeGoogleSttLanguage,
  resolveVoiceSelection,
  resolveVoiceSelectionWithGenderLock,
  stripWavHeader,
} = require('./googleCloud');
const {
  canonicalizeLanguageCode,
  DEFAULT_LANGUAGE,
  DYNAMIC_LANGUAGE,
  LANGUAGE_NAMES,
  SUPPORTED_LANGUAGE_CODES,
} = require('./languageConfig');
const { buildSpeechStyleInstruction } = require('./speechSurface');

function buildLanguageInstruction(language) {
  const speechStyleInstruction = buildSpeechStyleInstruction(language);
  const styleRecoveryInstruction = 'If the user says your wording is too formal, too difficult, too translated, or hard to follow, immediately restate it in simpler everyday speech with more natural code-mixing. Do not fall back to a generic clarification unless the audio itself was unclear.';
  const personaRecoveryInstruction = 'If the user says you sound robotic or asks whether you are AI, do not argue about identity. Do not say you are a human agent or that you are not AI. Briefly acknowledge the concern and steer back to the task.';
  if (language === DYNAMIC_LANGUAGE) {
    return '\n\nCRITICAL: Respond in the same language as the user\'s latest utterance. ' +
      'If the user switches languages, switch immediately while staying professional and natural. ' +
      'If the user explicitly asks you to switch language (e.g. "speak in Hindi", "Hindi mein baat karo"), ' +
      'output [SWITCH_LANG:xx-IN] at the START of your response where xx-IN is the target language code ' +
      '(e.g. [SWITCH_LANG:hi-IN] for Hindi, [SWITCH_LANG:en-IN] for English), ' +
      `then continue your response in that language. Never say you cannot switch languages. ` +
      `Prefer the simplest everyday spoken phrasing over formal wording. ${styleRecoveryInstruction} ${personaRecoveryInstruction} ${speechStyleInstruction}`;
  }
  const langName = LANGUAGE_NAMES[language] || 'English';
  if (language === DEFAULT_LANGUAGE) {
    return `\n\nCRITICAL: Prefer the simplest everyday spoken phrasing over formal wording. ${styleRecoveryInstruction} ${personaRecoveryInstruction} ${speechStyleInstruction}`;
  }
  return `\n\nCRITICAL: You MUST respond ONLY in ${langName}. Every single word of your response must be in ${langName}. ` +
    'EXCEPTION: If the user EXPLICITLY and clearly asks you to switch to a different language, comply immediately without apology or refusal. Output ' +
    '[SWITCH_LANG:xx-IN] at the start of your response where xx-IN is the target language code ' +
    `(e.g. [SWITCH_LANG:hi-IN] for Hindi, [SWITCH_LANG:en-IN] for English), then speak in that language. ` +
    `Prefer the simplest everyday spoken phrasing over formal wording. ${styleRecoveryInstruction} ${personaRecoveryInstruction} ${speechStyleInstruction}`;
}

const LOCALIZED_FALLBACKS = Object.freeze({
  'en-IN': 'Sorry, I missed that. Could you say that once more?',
  'hi-IN': 'माफ कीजिए, मैं वह ठीक से समझ नहीं पाया। क्या आप एक बार फिर कहेंगे?',
  'bn-IN': 'দুঃখিত, আমি সেটা ঠিক বুঝতে পারিনি। আর একবার বলবেন?',
  'gu-IN': 'માફ કરશો, હું એ સારી રીતે સમજી શક્યો નથી. કૃપા કરીને ફરી એક વાર કહેશો?',
  'kn-IN': 'ಕ್ಷಮಿಸಿ, ನಾನು ಅದನ್ನು ಸರಿಯಾಗಿ ಅರ್ಥಮಾಡಿಕೊಳ್ಳಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಇನ್ನೊಮ್ಮೆ ಹೇಳುತ್ತೀರಾ?',
  'ml-IN': 'ക്ഷമിക്കണം, അത് എനിക്ക് ശരിയായി മനസ്സിലായില്ല. ഒന്ന് കൂടി പറയാമോ?',
  'mr-IN': 'माफ करा, मला ते नीट समजले नाही. कृपया अजून एकदा सांगाल का?',
  'od-IN': 'କ୍ଷମା କରିବେ, ମୁଁ ସେଥିକୁ ଭଲଭାବେ ବୁଝିପାରିଲି ନାହିଁ। ଆଉଥରେ କହିବେ କି?',
  'pa-IN': 'ਮਾਫ ਕਰਨਾ, ਮੈਂ ਇਹ ਠੀਕ ਤਰ੍ਹਾਂ ਨਹੀਂ ਸਮਝਿਆ। ਕਿਰਪਾ ਕਰਕੇ ਇਕ ਵਾਰ ਫਿਰ ਕਹੋਗੇ?',
  'ta-IN': 'மன்னிக்கவும், அது எனக்கு சரியாக புரியவில்லை. தயவு செய்து இன்னொரு முறை சொல்ல முடியுமா?',
  'te-IN': 'క్షమించండి, అది నాకు సరిగ్గా అర్థం కాలేదు. దయచేసి ఇంకోసారి చెప్తారా?',
});

function getLocalizedFallbackUtterance(language) {
  return LOCALIZED_FALLBACKS[language] || LOCALIZED_FALLBACKS[DEFAULT_LANGUAGE];
}


const genAiClients = new Map();
const ttsCache = new Map();
const TTS_CACHE_MAX = Number(process.env.VOICE_TTS_CACHE_MAX || 200);
const LLM_MAX_OUTPUT_TOKENS = Number(process.env.VOICE_LLM_MAX_OUTPUT_TOKENS || 350);
const LLM_TEMPERATURE = Number(process.env.VOICE_LLM_TEMPERATURE || 0.4);
const LLM_THINKING_BUDGET = Number(process.env.VOICE_LLM_THINKING_BUDGET || 0);
const STREAM_MIN_SEGMENT_CHARS = Number(process.env.VOICE_STREAM_MIN_SEGMENT_CHARS || 72);
const TTS_SPEAKING_RATE = Number(process.env.VOICE_TTS_PACE || 1.0);
const DEFAULT_GEMINI_MODEL = 'gemini-2.5-flash';
const GEMINI_MODEL = process.env.GEMINI_MODEL || DEFAULT_GEMINI_MODEL;
const DEFAULT_GENAI_CLIENT_FACTORY = (apiKey) => new GoogleGenAI({ apiKey });
let genAiClientFactory = DEFAULT_GENAI_CLIENT_FACTORY;

function getGenAIClient(apiKey) {
  if (!genAiClients.has(apiKey)) {
    genAiClients.set(apiKey, genAiClientFactory(apiKey));
  }
  return genAiClients.get(apiKey);
}

function setGenAIClientFactoryForTests(factory) {
  genAiClients.clear();
  genAiClientFactory = typeof factory === 'function' ? factory : DEFAULT_GENAI_CLIENT_FACTORY;
}

function resetGenAIClientFactoryForTests() {
  genAiClients.clear();
  genAiClientFactory = DEFAULT_GENAI_CLIENT_FACTORY;
}

function normalizeGeminiTurn(turn) {
  if (!turn || (turn.role !== 'user' && turn.role !== 'model')) return null;
  const text = String(turn.parts?.[0]?.text || '').trim();
  if (!text) return null;
  return {
    role: turn.role,
    parts: [{ text }],
  };
}

function buildGeminiContents(conversationHistory = [], userMessage = '') {
  const contents = [];

  for (const turn of conversationHistory) {
    const normalized = normalizeGeminiTurn(turn);
    if (normalized) contents.push(normalized);
  }

  const input = String(userMessage || '').trim();
  if (input) {
    contents.push({
      role: 'user',
      parts: [{ text: input }],
    });
  }

  return contents;
}

function buildGeminiConfig(systemPrompt) {
  const config = {
    maxOutputTokens: LLM_MAX_OUTPUT_TOKENS,
    temperature: Number.isFinite(LLM_TEMPERATURE) ? LLM_TEMPERATURE : 0.4,
  };

  if (systemPrompt) {
    config.systemInstruction = systemPrompt;
  }

  if (Number.isFinite(LLM_THINKING_BUDGET)) {
    config.thinkingConfig = { thinkingBudget: LLM_THINKING_BUDGET };
  }

  return config;
}

function buildGeminiRequest(systemPrompt, conversationHistory, userMessage) {
  return {
    model: GEMINI_MODEL,
    contents: buildGeminiContents(conversationHistory, userMessage),
    config: buildGeminiConfig(systemPrompt),
  };
}

function readGeminiText(response) {
  if (!response) return '';
  if (typeof response.text === 'function') {
    return String(response.text() || '');
  }
  if (typeof response.text === 'string') {
    return response.text;
  }
  return '';
}

async function* iterateGeminiChunks(streamResponse) {
  if (streamResponse?.stream && typeof streamResponse.stream[Symbol.asyncIterator] === 'function') {
    yield* streamResponse.stream;
    return;
  }

  if (streamResponse && typeof streamResponse[Symbol.asyncIterator] === 'function') {
    yield* streamResponse;
  }
}

function pullSpeakableSegment(buffer) {
  const text = String(buffer || '');
  if (!text.trim()) return null;

  const sentenceMatch = text.match(/[.!?।]\s*/u);
  if (sentenceMatch) {
    const boundary = sentenceMatch.index + sentenceMatch[0].length;
    return {
      segment: text.slice(0, boundary).trim(),
      remainder: text.slice(boundary),
    };
  }

  if (text.length < STREAM_MIN_SEGMENT_CHARS) {
    return null;
  }

  const softBreakPattern = /[,;:]\s+/gu;
  let match;
  let boundary = -1;
  while ((match = softBreakPattern.exec(text)) !== null) {
    const candidate = match.index + match[0].length;
    if (candidate >= STREAM_MIN_SEGMENT_CHARS) {
      boundary = candidate;
    }
  }

  if (boundary <= 0) {
    return null;
  }

  return {
    segment: text.slice(0, boundary).trim(),
    remainder: text.slice(boundary),
  };
}

function makeTtsCacheKey(text, language, voiceName) {
  const normalized = String(text || '').trim().replace(/\s+/g, ' ').toLowerCase();
  return `${language || DEFAULT_LANGUAGE}|${voiceName || 'default'}|${normalized}`;
}

function extractTranscript(results = []) {
  return results
    .map((result) => result.alternatives?.[0]?.transcript || '')
    .join(' ')
    .trim();
}

function extractTranscriptCandidate(results = [], fallbackLanguage = DEFAULT_LANGUAGE) {
  let detectedLanguage = canonicalizeLanguageCode(fallbackLanguage, DEFAULT_LANGUAGE);
  let confidenceTotal = 0;
  let confidenceCount = 0;

  const transcript = results
    .map((result) => {
      if (result?.languageCode) detectedLanguage = result.languageCode;
      const alternative = result?.alternatives?.[0];
      if (Number.isFinite(alternative?.confidence)) {
        confidenceTotal += alternative.confidence;
        confidenceCount += 1;
      }
      return alternative?.transcript || '';
    })
    .join(' ')
    .trim();

  return {
    transcript,
    detectedLanguage: canonicalizeLanguageCode(detectedLanguage, detectedLanguage),
    confidence: confidenceCount > 0 ? confidenceTotal / confidenceCount : 0,
  };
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

function countScriptMatches(text, regex) {
  if (!regex) return 0;
  const matches = String(text || '').match(regex);
  return matches ? matches.length : 0;
}

function scoreTranscriptCandidate(candidate, preferredLanguage) {
  const transcript = String(candidate?.transcript || '').trim();
  if (!transcript) return Number.NEGATIVE_INFINITY;

  const wordCount = transcript.split(/\s+/).filter(Boolean).length;
  let score = transcript.length + (wordCount * 12);

  if (Number.isFinite(candidate?.confidence) && candidate.confidence > 0) {
    score += candidate.confidence * 1000;
  }

  score += countScriptMatches(transcript, LANGUAGE_SCRIPT_PATTERNS[candidate.detectedLanguage]) * 8;

  if (preferredLanguage && candidate.detectedLanguage === preferredLanguage) {
    score += 35;
  }

  return score;
}

function chunkLanguages(languages, size) {
  const chunks = [];
  for (let index = 0; index < languages.length; index += size) {
    chunks.push(languages.slice(index, index + size));
  }
  return chunks;
}

function buildDynamicLanguageBatches(preferredLanguage) {
  const ordered = [];
  for (const code of [canonicalizeLanguageCode(preferredLanguage, DEFAULT_LANGUAGE), DEFAULT_LANGUAGE, ...SUPPORTED_LANGUAGE_CODES]) {
    if (code && SUPPORTED_LANGUAGE_CODES.includes(code) && !ordered.includes(code)) {
      ordered.push(code);
    }
  }

  return chunkLanguages(ordered, 4).map((group) => ({
    languageCode: group[0] || DEFAULT_LANGUAGE,
    alternativeLanguageCodes: group.slice(1),
  }));
}

async function speechToTextWithMetadata(audioBuffer, language, options = {}) {
  const client = getSpeechClient();
  const pcm = stripWavHeader(audioBuffer);
  const preferredLanguage = SUPPORTED_LANGUAGE_CODES.includes(options.preferredLanguage)
    ? options.preferredLanguage
    : DEFAULT_LANGUAGE;

  if (!pcm.length) {
    return { transcript: '', detectedLanguage: preferredLanguage };
  }

  let lastError = null;

  if (language === DYNAMIC_LANGUAGE) {
    for (const model of getDynamicRecognitionModelCandidates()) {
      let bestCandidate = null;
      let shouldTryNextModel = false;

      for (const batch of buildDynamicLanguageBatches(preferredLanguage)) {
        try {
          const config = buildRecognitionConfig(batch.languageCode, model);
          if (batch.alternativeLanguageCodes.length > 0) {
            config.alternativeLanguageCodes = batch.alternativeLanguageCodes.map((code) => normalizeGoogleSttLanguage(code));
          }

          console.log(
            `[STT] Google dynamic recognize | primary: ${batch.languageCode} | alternatives: ` +
            `${batch.alternativeLanguageCodes.join(', ') || 'none'} | model: ${model}`
          );

          const [response] = await client.recognize({
            config,
            audio: { content: pcm.toString('base64') },
          });

          const candidate = extractTranscriptCandidate(response.results, batch.languageCode);
          const score = scoreTranscriptCandidate(candidate, preferredLanguage);
          if (candidate.transcript && (!bestCandidate || score > bestCandidate.score)) {
            bestCandidate = { ...candidate, score };
          }
        } catch (err) {
          lastError = err;
          if (isModelCompatibilityError(err)) {
            console.warn(`[STT] Dynamic model ${model} unsupported, trying fallback model`);
            shouldTryNextModel = true;
            break;
          }
          console.warn(`[STT] Dynamic batch failed for ${batch.languageCode}: ${err.message}`);
        }
      }

      if (bestCandidate?.transcript) {
        console.log(
          `[STT] Dynamic success (${model}) | lang: ${bestCandidate.detectedLanguage} | ` +
          `text: ${bestCandidate.transcript}`
        );
        return {
          transcript: bestCandidate.transcript,
          detectedLanguage: bestCandidate.detectedLanguage || preferredLanguage,
        };
      }

      if (shouldTryNextModel) {
        continue;
      }
    }

    if (lastError) {
      console.error('[STT] Dynamic detection failed:', lastError.message);
    }
    return { transcript: '', detectedLanguage: preferredLanguage };
  }

  for (const model of getRecognitionModelCandidates()) {
    try {
      console.log(`[STT] Google recognize | lang: ${language} | model: ${model}`);
      const [response] = await client.recognize({
        config: buildRecognitionConfig(language, model),
        audio: { content: pcm.toString('base64') },
      });

      const candidate = extractTranscriptCandidate(response.results, language || DEFAULT_LANGUAGE);
      if (candidate.transcript) {
        console.log(`[STT] Success (${model}): ${candidate.transcript}`);
      }
      return candidate;
    } catch (err) {
      lastError = err;
      if (isModelCompatibilityError(err)) {
        console.warn(`[STT] Model ${model} unsupported for ${language}, trying fallback`);
        continue;
      }
      console.error('[STT] Exception:', err.message);
      return { transcript: '', detectedLanguage: language || DEFAULT_LANGUAGE };
    }
  }

  if (lastError) {
    console.error('[STT] Failed after model fallbacks:', lastError.message);
  }
  return { transcript: '', detectedLanguage: language || DEFAULT_LANGUAGE };
}

// Google Cloud STT
async function speechToText(audioBuffer, language, options = {}) {
  const result = await speechToTextWithMetadata(audioBuffer, language, options);
  return result.transcript;
}

// Gemini LLM (non-streaming fallback)
async function generateResponse(systemPrompt, conversationHistory, userMessage, apiKey, language = DEFAULT_LANGUAGE) {
  try {
    console.log('[LLM] Calling Gemini...');
    const genAI = getGenAIClient(apiKey);
    const result = await genAI.models.generateContent(
      buildGeminiRequest(systemPrompt, conversationHistory, userMessage)
    );
    const text = readGeminiText(result);
    console.log('[LLM] Response:', text.trim());
    return text;
  } catch (err) {
    console.error('[LLM] Exception:', err.message);
    return getLocalizedFallbackUtterance(language);
  }
}

// Gemini LLM streaming
async function generateResponseStream(systemPrompt, conversationHistory, userMessage, apiKey, onSentence, language = DEFAULT_LANGUAGE) {
  try {
    console.log('[LLM-Stream] Calling Gemini (streaming)...');
    const genAI = getGenAIClient(apiKey);
    const result = await genAI.models.generateContentStream(
      buildGeminiRequest(systemPrompt, conversationHistory, userMessage)
    );
    let fullText = '';
    let buffer = '';

    for await (const chunk of iterateGeminiChunks(result)) {
      const text = readGeminiText(chunk);
      if (!text) continue;
      fullText += text;
      buffer += text;

      while (true) {
        const segment = pullSpeakableSegment(buffer);
        if (!segment) break;
        buffer = segment.remainder;
        if (segment.segment) {
          console.log(`[LLM-Stream] Sentence: "${segment.segment}"`);
          if (onSentence) await onSentence(segment.segment);
        }
      }
    }

    if (buffer.trim()) {
      console.log(`[LLM-Stream] Remainder: "${buffer.trim()}"`);
      if (onSentence) await onSentence(buffer.trim());
    }

    console.log(`[LLM-Stream] Done: "${fullText.trim()}"`);
    return fullText.trim();
  } catch (err) {
    console.error('[LLM-Stream] Exception:', err.message);
    const fallback = getLocalizedFallbackUtterance(language);
    if (onSentence) await onSentence(fallback);
    return fallback;
  }
}

// Google Cloud TTS (sync fallback)
async function textToSpeech(text, language, voiceId, lockedGender = null) {
  try {
    const voice = lockedGender
      ? await resolveVoiceSelectionWithGenderLock(language, voiceId, lockedGender)
      : await resolveVoiceSelection(language, voiceId);
    const cacheKey = makeTtsCacheKey(text, voice.languageCode, voice.name || (lockedGender || 'default'));
    const cached = ttsCache.get(cacheKey);
    if (cached) {
      console.log('[TTS] cache hit');
      return Buffer.from(cached);
    }

    console.log(`[TTS] Google synth | voice: "${voice.name || 'auto'}" | lang: ${voice.languageCode}`);
    const client = getTextToSpeechClient();
    const [response] = await client.synthesizeSpeech({
      input: { text },
      voice: {
        languageCode: voice.languageCode,
        ...(voice.name ? { name: voice.name } : {}),
      },
      audioConfig: {
        audioEncoding: 'LINEAR16',
        sampleRateHertz: GOOGLE_TTS_SAMPLE_RATE_HZ,
        speakingRate: TTS_SPEAKING_RATE,
      },
    });

    const audio = Buffer.from(response.audioContent || '', 'binary');
    if (!audio.length) return null;

    if (ttsCache.size >= TTS_CACHE_MAX) {
      const firstKey = ttsCache.keys().next().value;
      if (firstKey) ttsCache.delete(firstKey);
    }
    ttsCache.set(cacheKey, audio);
    return Buffer.from(audio);
  } catch (err) {
    console.error('[TTS] Exception:', err.message);
    return null;
  }
}

// mulaw helpers
function pcmToMulaw(pcmBuffer) {
  const BIAS = 0x84;
  const CLIP = 32635;
  const output = Buffer.alloc(pcmBuffer.length / 2);
  for (let i = 0; i < output.length; i++) {
    let sample = pcmBuffer.readInt16LE(i * 2);
    let sign = (sample >> 8) & 0x80;
    if (sign !== 0) sample = -sample;
    if (sample > CLIP) sample = CLIP;
    sample += BIAS;
    let exp = 7;
    for (let expMask = 0x4000; (sample & expMask) === 0 && exp > 0; exp--, expMask >>= 1) { }
    const mantissa = (sample >> (exp + 3)) & 0x0f;
    output[i] = ~(sign | (exp << 4) | mantissa) & 0xff;
  }
  return output;
}

function mulawToPcm(mulawBuffer) {
  const BIAS = 0x84;
  const output = Buffer.alloc(mulawBuffer.length * 2);
  for (let i = 0; i < mulawBuffer.length; i++) {
    let ulaw = ~mulawBuffer[i] & 0xff;
    const sign = ulaw & 0x80;
    const exp = (ulaw >> 4) & 0x07;
    const mantissa = ulaw & 0x0f;
    let sample = ((mantissa << 3) + BIAS) << exp;
    sample -= BIAS;
    if (sign !== 0) sample = -sample;
    output.writeInt16LE(sample, i * 2);
  }
  return output;
}

function createWavBuffer(pcmBuffer, sampleRate = 8000, channels = 1, bitsPerSample = 16) {
  const header = Buffer.alloc(44);
  const dataSize = pcmBuffer.length;
  header.write('RIFF', 0);
  header.writeUInt32LE(36 + dataSize, 4);
  header.write('WAVE', 8);
  header.write('fmt ', 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(channels, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(sampleRate * channels * bitsPerSample / 8, 28);
  header.writeUInt16LE(channels * bitsPerSample / 8, 32);
  header.writeUInt16LE(bitsPerSample, 34);
  header.write('data', 36);
  header.writeUInt32LE(dataSize, 40);
  return Buffer.concat([header, pcmBuffer]);
}

module.exports = {
  speechToText,
  speechToTextWithMetadata,
  generateResponse,
  generateResponseStream,
  getLocalizedFallbackUtterance,
  textToSpeech,
  pcmToMulaw,
  mulawToPcm,
  createWavBuffer,
  buildLanguageInstruction,
  LANGUAGE_NAMES,
  __test__: {
    DEFAULT_GEMINI_MODEL,
    buildGeminiConfig,
    buildGeminiContents,
    buildGeminiRequest,
    pullSpeakableSegment,
    readGeminiText,
    resetGenAIClientFactory: resetGenAIClientFactoryForTests,
    setGenAIClientFactory: setGenAIClientFactoryForTests,
  },
};
