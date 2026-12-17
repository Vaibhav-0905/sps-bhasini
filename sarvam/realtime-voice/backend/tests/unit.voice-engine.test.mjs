import assert from 'node:assert/strict';
import EventEmitter from 'node:events';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const require = createRequire(import.meta.url);

const {
  buildLanguageInstruction,
  generateResponse,
  generateResponseStream,
  getLocalizedFallbackUtterance,
  __test__: voiceAgentTest,
} = require('../services/voiceAgent');
const {
  buildRecognitionConfig,
  getDynamicRecognitionModelCandidates,
  getRecognitionModelCandidates,
  normalizeGoogleSttLanguage,
  resetSpeechClientFactoryForTests,
  setSpeechClientFactoryForTests,
} = require('../services/googleCloud');
const { canonicalizeLanguageCode } = require('../services/languageConfig');
const { resolvePreferredTranscriptionLanguage } = require('../services/callLanguage');
const { LanguageDetectionSession } = require('../services/languageDetector');
const { buildSpeechStyleInstruction, normalizeSpeechForLocale } = require('../services/speechSurface');
const { StreamingSTT } = require('../services/sttStreaming');
const analysisRouter = require('../routes/analysis');
const twilioRouter = require('../routes/twilio');
const {
  augmentInputForBackchannel,
  augmentInputForBusinessContinuation,
  augmentInputForForcedLanguageSwitch,
  augmentInputForPersonaChallenge,
  buildAdaptiveSpeechStyleContext,
  buildRuntimeSystemPrompt,
  detectPersonaChallenge,
  detectExplicitLanguageSwitchRequest,
  getGreetingText,
  getPreferredLanguage,
  inferDominantScriptLanguage,
  isLikelyBackchannelUtterance,
  isSentenceDuplicate,
  optimizeForVoice,
  shouldForceBusinessContinuation,
  shouldHonorLlmSwitchSignal,
} = require('../services/twilioStream');

const {
  DEFAULT_GEMINI_MODEL,
  buildGeminiConfig,
  buildGeminiContents,
  buildGeminiRequest,
  pullSpeakableSegment,
  resetGenAIClientFactory,
  setGenAIClientFactory,
} = voiceAgentTest;

test('resolvePreferredTranscriptionLanguage prefers the dominant user language', () => {
  const record = {
    language: 'en-IN',
    dialogue: [
      { speaker: 'agent', text: 'Hello', language: 'en-IN' },
      { speaker: 'user', text: 'Namaste', language: 'hi-IN' },
      { speaker: 'agent', text: 'Sure', language: 'hi-IN' },
      { speaker: 'user', text: 'Hindi mein bat kariye', language: 'hi-IN' },
    ],
  };

  assert.equal(resolvePreferredTranscriptionLanguage(record, 'en-IN'), 'hi-IN');
});

test('resolvePreferredTranscriptionLanguage falls back to record language when dialogue metadata is missing', () => {
  assert.equal(
    resolvePreferredTranscriptionLanguage({ language: 'ta-IN', dialogue: [{ speaker: 'user', text: 'hello' }] }, 'en-IN'),
    'ta-IN'
  );
});

test('normalizePhone collapses formatting and optional plus prefixes to a stable key', () => {
  assert.equal(twilioRouter.__test__.normalizePhone('+91 88514-95959'), '918851495959');
  assert.equal(twilioRouter.__test__.normalizePhone('91-88514-95959'), '918851495959');
});

test('LanguageDetectionSession noteConfirmedLanguage advances dynamic calls into open mode', () => {
  const session = new LanguageDetectionSession('dynamic', 'en-IN');

  assert.equal(session.phase, 'detecting');
  assert.equal(session.noteConfirmedLanguage('hi-IN', 'unit-test'), true);
  assert.equal(session.activeLanguage, 'hi-IN');
  assert.equal(session.phase, 'open');
});

test('canonicalizeLanguageCode normalizes case and provider aliases to app-level language codes', () => {
  assert.equal(canonicalizeLanguageCode('en-in', 'en-IN'), 'en-IN');
  assert.equal(canonicalizeLanguageCode('or-IN', 'en-IN'), 'od-IN');
  assert.equal(canonicalizeLanguageCode('pa-guru-in', 'en-IN'), 'pa-IN');
  assert.equal(canonicalizeLanguageCode('not-a-language', 'en-IN'), 'not-a-language');
});

test('LanguageDetectionSession canonicalizes provider-style language codes', () => {
  const session = new LanguageDetectionSession('dynamic', 'en-in');
  session.noteConfirmedLanguage('or-IN', 'provider-result');

  assert.equal(session.activeLanguage, 'od-IN');
  assert.equal(session.phase, 'open');
});

test('LanguageDetectionSession accepts LLM switch signals only when the target language differs', () => {
  const session = new LanguageDetectionSession('dynamic', 'en-IN');
  session.noteConfirmedLanguage('en-IN', 'bootstrap');

  assert.equal(session.onLlmSignal('en-IN'), null);
  assert.deepEqual(session.onLlmSignal('ta-IN'), { shouldSwitch: true, language: 'ta-IN' });
});

test('dynamic language instruction explicitly allows language switching', () => {
  assert.match(buildLanguageInstruction('dynamic'), /Never say you cannot switch languages/);
});

test('language instruction pushes colloquial spoken style instead of textbook wording', () => {
  const instruction = buildLanguageInstruction('hi-IN');

  assert.match(instruction, /Avoid textbook, literary, or translated-sounding phrasing/);
  assert.match(instruction, /common English business words/);
});

test('localized fallback utterances are language-specific', () => {
  const english = getLocalizedFallbackUtterance('en-IN');
  const hindi = getLocalizedFallbackUtterance('hi-IN');

  assert.equal(typeof english, 'string');
  assert.equal(typeof hindi, 'string');
  assert.ok(english.length > 0);
  assert.ok(hindi.length > 0);
  assert.notEqual(hindi, english);
});

test('buildGeminiRequest uses the latest-safe model and low-latency config defaults', () => {
  const request = buildGeminiRequest(
    'You are helpful.',
    [{ role: 'user', parts: [{ text: 'Hello there' }] }],
    'Please continue.'
  );

  assert.equal(request.model, DEFAULT_GEMINI_MODEL);
  assert.deepEqual(request.contents, [
    { role: 'user', parts: [{ text: 'Hello there' }] },
    { role: 'user', parts: [{ text: 'Please continue.' }] },
  ]);
  assert.equal(request.config.systemInstruction, 'You are helpful.');
  assert.equal(request.config.maxOutputTokens, 350);
  assert.equal(request.config.temperature, 0.4);
  assert.deepEqual(request.config.thinkingConfig, { thinkingBudget: 0 });
});

test('Google STT config uses telephony-first defaults and provider-specific locale mapping', () => {
  const models = getRecognitionModelCandidates();
  const config = buildRecognitionConfig('od-IN', models[0]);

  assert.equal(models[0], 'telephony_short');
  assert.equal(config.languageCode, 'or-IN');
  assert.equal(config.model, 'telephony_short');
});

test('Google dynamic STT detection uses short-utterance latest models by default', () => {
  const models = getDynamicRecognitionModelCandidates();

  assert.equal(models[0], 'telephony_short');
  assert.equal(models.at(-1), 'default');
});

test('normalizeGoogleSttLanguage preserves canonical app codes while mapping provider exceptions', () => {
  assert.equal(normalizeGoogleSttLanguage('en-in'), 'en-IN');
  assert.equal(normalizeGoogleSttLanguage('od-IN'), 'or-IN');
});

test('StreamingSTT ignores stale close events after a language switch reconnect', async () => {
  class FakeStream extends EventEmitter {
    constructor(name) {
      super();
      this.name = name;
      this.cancelled = false;
      this.writableEnded = false;
    }

    write() {
      return true;
    }

    end() {
      this.writableEnded = true;
    }

    cancel() {
      this.cancelled = true;
    }

    destroy() {
      this.cancelled = true;
    }
  }

  const createdStreams = [];
  setSpeechClientFactoryForTests(() => ({
    streamingRecognize() {
      const stream = new FakeStream(`stream-${createdStreams.length + 1}`);
      createdStreams.push(stream);
      return stream;
    },
  }));

  const stt = new StreamingSTT('en-IN');
  const readyEvents = [];
  const closeEvents = [];
  stt.on('ready', (event) => readyEvents.push(event));
  stt.on('close', (event) => closeEvents.push(event));

  try {
    await stt.connect();
    const oldStream = createdStreams[0];

    await stt.switchLanguage('hi-IN');
    const newStream = createdStreams[1];

    oldStream.emit('close');

    assert.equal(stt.stream, newStream);
    assert.equal(closeEvents.length, 0);
    assert.deepEqual(
      readyEvents.map((event) => event.language),
      ['en-IN', 'hi-IN']
    );
  } finally {
    stt.destroy();
    resetSpeechClientFactoryForTests();
  }
});

test('StreamingSTT stops accepting audio once a manual flush has started', async () => {
  class FakeStream extends EventEmitter {
    constructor() {
      super();
      this.writableEnded = false;
    }

    write() {
      return true;
    }

    end() {
      this.writableEnded = true;
    }

    cancel() {}
    destroy() {}
  }

  setSpeechClientFactoryForTests(() => ({
    streamingRecognize() {
      return new FakeStream();
    },
  }));

  const stt = new StreamingSTT('en-IN');
  try {
    await stt.connect();
    stt.flush();
    assert.equal(stt.sendAudio(Buffer.from([1, 2, 3, 4])), false);
  } finally {
    stt.destroy();
    resetSpeechClientFactoryForTests();
  }
});

test('analysis skips sync re-transcription for calls longer than the configured sync window', () => {
  assert.equal(
    analysisRouter.__test__.shouldAttemptRecordingRetranscription({ durationSeconds: 30 }),
    true
  );
  assert.equal(
    analysisRouter.__test__.shouldAttemptRecordingRetranscription({ durationSeconds: 61 }),
    false
  );
});

test('analysis penalizes repeated prompts and lopsided talk ratio', () => {
  const perf = analysisRouter.__test__.evaluateAgentPerformance([
    { speaker: 'agent', text: 'Namaste, main Rahul bol raha hoon collections se.' },
    { speaker: 'user', text: 'Haan bolo.' },
    { speaker: 'agent', text: 'Kya aap private jagah par hain jahan hum account ke baare mein baat kar sakein?' },
    { speaker: 'agent', text: 'Kya aap private jagah par hain jahan hum account ke baare mein baat kar sakein?' },
    { speaker: 'agent', text: 'Aapke account mein ek bakaya rashi hai jo due date par clear nahi hui thi.' },
    { speaker: 'agent', text: 'Aapke account mein ek bakaya rashi hai jo due date par clear nahi hui thi.' },
  ]);

  assert.equal(perf.metrics.repeated_agent_turns >= 2, true);
  assert.equal(perf.metrics.talk_ratio_agent > perf.metrics.talk_ratio_user, true);
  assert.equal(perf.overallScore < 80, true);
});

test('speech surface rewrites currency markers into locale-friendly spoken text', () => {
  assert.equal(
    normalizeSpeechForLocale('Please pay 5000 rs today.', 'en-IN'),
    'Please pay 5000 rupees today.'
  );
  assert.equal(
    normalizeSpeechForLocale('The outstanding amount is 2,500 rs.', 'en-IN'),
    'The outstanding amount is 2500 rupees.'
  );
  assert.equal(
    normalizeSpeechForLocale('कृपया 5000 rs आज जमा करें।', 'hi-IN'),
    'कृपया 5000 रुपये आज जमा करें।'
  );
});

test('speech surface rewrites symbols and long digit runs before TTS', () => {
  const normalized = normalizeSpeechForLocale('Your OTP is 1234567 and discount is 5%.', 'en-IN');

  assert.match(normalized, /O T P/);
  assert.match(normalized, /1 2 3 4 5 6 7/);
  assert.match(normalized, /5 percent/);
});

test('speech surface normalizes decimals and ending digits generically for speech output', () => {
  const normalized = normalizeSpeechForLocale('Your card ending 9034 has 12.5% charges.', 'en-IN');

  assert.match(normalized, /9 0 3 4/);
  assert.match(normalized, /12 point 5 percent/);
});

test('speech style instruction stays generic and data-driven across locales', () => {
  assert.match(buildSpeechStyleInstruction('ta-IN'), /everyday spoken wording/);
  assert.match(buildSpeechStyleInstruction('ta-IN'), /natural code-mixing/);
  assert.match(buildSpeechStyleInstruction('ta-IN'), /simple high-frequency spoken words/);
});

test('buildGeminiConfig omits empty system instructions and keeps thinking budget configured', () => {
  const config = buildGeminiConfig('');

  assert.equal(Object.hasOwn(config, 'systemInstruction'), false);
  assert.deepEqual(config.thinkingConfig, { thinkingBudget: 0 });
});

test('buildGeminiContents filters invalid turns and appends the current user message', () => {
  const contents = buildGeminiContents([
    { role: 'system', parts: [{ text: 'ignore me' }] },
    { role: 'user', parts: [{ text: '  first  ' }] },
    { role: 'model', parts: [{ text: '' }] },
    { role: 'model', parts: [{ text: 'reply' }] },
  ], ' next step ');

  assert.deepEqual(contents, [
    { role: 'user', parts: [{ text: 'first' }] },
    { role: 'model', parts: [{ text: 'reply' }] },
    { role: 'user', parts: [{ text: 'next step' }] },
  ]);
});

test('generateResponse uses the Google GenAI models API with the rebuilt request payload', async () => {
  const calls = [];
  setGenAIClientFactory((apiKey) => ({
    models: {
      async generateContent(request) {
        calls.push({ apiKey, request });
        return { text: 'Model reply.' };
      },
    },
  }));

  try {
    const reply = await generateResponse(
      'Stay concise.',
      [{ role: 'user', parts: [{ text: 'Hi' }] }],
      'Tell me more',
      'test-key',
      'en-IN'
    );

    assert.equal(reply, 'Model reply.');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].apiKey, 'test-key');
    assert.equal(calls[0].request.model, DEFAULT_GEMINI_MODEL);
    assert.deepEqual(calls[0].request.contents, [
      { role: 'user', parts: [{ text: 'Hi' }] },
      { role: 'user', parts: [{ text: 'Tell me more' }] },
    ]);
    assert.equal(calls[0].request.config.systemInstruction, 'Stay concise.');
  } finally {
    resetGenAIClientFactory();
  }
});

test('generateResponseStream consumes GenAI streaming chunks sentence by sentence', async () => {
  const seenSentences = [];
  const calls = [];
  setGenAIClientFactory((apiKey) => ({
    models: {
      async generateContentStream(request) {
        calls.push({ apiKey, request });
        return {
          async *[Symbol.asyncIterator]() {
            yield { text: 'Hello there. ' };
            yield { text: 'How can I help' };
            yield { text: ' you today?' };
          },
        };
      },
    },
  }));

  try {
    const fullText = await generateResponseStream(
      'Be natural.',
      [],
      'Start',
      'stream-key',
      async (sentence) => {
        seenSentences.push(sentence);
      },
      'en-IN'
    );

    assert.equal(fullText, 'Hello there. How can I help you today?');
    assert.deepEqual(seenSentences, ['Hello there.', 'How can I help you today?']);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].apiKey, 'stream-key');
    assert.equal(calls[0].request.model, DEFAULT_GEMINI_MODEL);
  } finally {
    resetGenAIClientFactory();
  }
});

test('detectExplicitLanguageSwitchRequest catches direct requests and ignores generic mentions', () => {
  const hindiScriptEnglishRequest = '\u0908 \u0915\u0948\u0928 \u092f\u0942 \u091f\u0949\u0915 \u0907\u0928 \u0907\u0902\u0917\u094d\u0932\u093f\u0936 \u092a\u094d\u0932\u0940\u091c?';
  const direct = detectExplicitLanguageSwitchRequest('please speak in Hindi from now on', 'en-IN');
  const mentionOnly = detectExplicitLanguageSwitchRequest('what is Hindi meaning in English', 'en-IN');
  const discomfortSwitch = detectExplicitLanguageSwitchRequest("I don't understand Hindi, continue in English", 'hi-IN');
  const inferredEnglish = detectExplicitLanguageSwitchRequest("I don't understand Hindi at all", 'hi-IN');
  const transliteratedEnglish = detectExplicitLanguageSwitchRequest(hindiScriptEnglishRequest, 'hi-IN');

  assert.equal(direct?.language, 'hi-IN');
  assert.equal(mentionOnly, null);
  assert.equal(discomfortSwitch?.language, 'en-IN');
  assert.equal(inferredEnglish?.language, 'en-IN');
  assert.equal(transliteratedEnglish?.language, 'en-IN');
});

test('augmentInputForForcedLanguageSwitch injects a hard language-switch instruction', () => {
  const augmented = augmentInputForForcedLanguageSwitch('Please continue.', 'hi-IN');

  assert.match(augmented, /The user explicitly requested to continue in Hindi/);
  assert.match(augmented, /Do not apologize or refuse/);
});

test('isLikelyBackchannelUtterance catches short acknowledgements', () => {
  assert.equal(isLikelyBackchannelUtterance('haan ji'), true);
  assert.equal(isLikelyBackchannelUtterance('hello'), false);
  assert.equal(isLikelyBackchannelUtterance('please explain the loan options to me'), false);
});

test('augmentInputForBackchannel keeps the reply brief and conversational', () => {
  const augmented = augmentInputForBackchannel('haan ji');

  assert.match(augmented, /brief acknowledgement or confirmation/);
  assert.match(augmented, /one short natural sentence/);
});

test('persona challenge guidance steers the model away from human-vs-AI arguments', () => {
  assert.equal(detectPersonaChallenge('You sound robotic, are you AI?'), true);
  assert.equal(detectPersonaChallenge('Please explain the overdue amount again.'), false);

  const augmented = augmentInputForPersonaChallenge('you sound like a robot');
  assert.match(augmented, /Do not argue about being human/);
  assert.match(augmented, /steer straight back to the account conversation/);
});

test('getPreferredLanguage uses preferredLanguage when the configured agent is dynamic', () => {
  assert.equal(getPreferredLanguage({ language: 'dynamic', preferredLanguage: 'hi-IN' }), 'hi-IN');
  assert.equal(getPreferredLanguage({ language: 'dynamic' }), 'en-IN');
});

test('getGreetingText returns a direct opening without the old comfort-language line', () => {
  const greeting = getGreetingText(
    { personaName: 'Rahul', companyName: 'FinServ', preferredLanguage: 'en-IN' },
    { name: 'Avnish Singh' },
    'dynamic',
    'en-IN'
  );

  assert.equal(/whichever language is most comfortable/i.test(greeting), false);
  assert.equal(/^hello\b/i.test(greeting), false);
  assert.match(greeting, /Avnish/i);
  assert.match(greeting, /Rahul/i);
});

test('optimizeForVoice strips backend control tokens from spoken text', () => {
  const cleaned = optimizeForVoice('Sure, I can help with that. [CONTINUE]');

  assert.equal(cleaned.includes('[CONTINUE]'), false);
  assert.match(cleaned, /Sure, I can help with that\./);
});

test('optimizeForVoice rewrites business acronyms into cleaner spoken forms', () => {
  const cleaned = optimizeForVoice('Please share the OTP and verify your DOB.');

  assert.match(cleaned, /O T P/);
  assert.match(cleaned, /date of birth/);
});

test('optimizeForVoice rewrites raw rupee shorthand before speech output', () => {
  const cleaned = optimizeForVoice('Please clear 5000 rs today', { language: 'hi-IN' });

  assert.equal(cleaned.includes('rs'), false);
  assert.match(cleaned, /5000 रुपये/);
});
