import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const require = createRequire(import.meta.url);

const { __test__: voiceAgentTest } = require('../services/voiceAgent');
const {
  augmentInputForBusinessContinuation,
  buildAdaptiveSpeechStyleContext,
  GLOBAL_STATE_TAGS,
  buildRuntimeSystemPrompt,
  detectPersonaChallenge,
  didUserAskForIdentity,
  hasLanguageDiscomfortSignal,
  hasStyleFeedbackSignal,
  inferDominantScriptLanguage,
  isSentenceDuplicate,
  normalizeDeterministicLabels,
  planSentenceSpeech,
  stripRedundantFirstTurnIntro,
  shouldDelayIdleReengagement,
  shouldForceBusinessContinuation,
  shouldSuppressFirstBusinessTurnSentence,
  shouldSuppressRepeatedIdentitySentence,
  shouldHonorLlmSwitchSignal,
} = require('../services/twilioStream');

const { pullSpeakableSegment } = voiceAgentTest;

test('pullSpeakableSegment can flush a long clause before final punctuation for lower latency', () => {
  const segment = pullSpeakableSegment('This is the first clause with enough words to cross the early-speak threshold, and this second clause keeps going before the sentence ends');

  assert.equal(segment.segment, 'This is the first clause with enough words to cross the early-speak threshold,');
  assert.equal(segment.remainder.trim(), 'and this second clause keeps going before the sentence ends');
});

test('Unicode-aware duplicate detection does not collapse distinct Hindi sentences', () => {
  assert.equal(
    isSentenceDuplicate(
      'क्या आप U P I, N E F T या कार्ड से भुगतान करना चाहेंगे?',
      ['क्या आप U P I या N E F T से भुगतान कर सकते हैं?']
    ),
    false
  );
});

test('inferDominantScriptLanguage detects strong non-English script changes', () => {
  assert.equal(inferDominantScriptLanguage('தமிழ் மொழி தமிழ் மொழி', 'en-IN'), 'ta-IN');
  assert.equal(inferDominantScriptLanguage('simple english words only', 'en-IN'), null);
});

test('shouldHonorLlmSwitchSignal requires explicit or script-supported evidence', () => {
  const hindiScriptEnglishRequest = '\u0908 \u0915\u0948\u0928 \u092f\u0942 \u091f\u0949\u0915 \u0907\u0928 \u0907\u0902\u0917\u094d\u0932\u093f\u0936 \u092a\u094d\u0932\u0940\u091c?';
  assert.equal(shouldHonorLlmSwitchSignal('en-IN', 'தமிழ் மொழி தமிழ் மொழி', 'ta-IN'), false);
  assert.equal(shouldHonorLlmSwitchSignal('ta-IN', 'தமிழ் மொழி தமிழ் மொழி', 'en-IN'), true);
  assert.equal(shouldHonorLlmSwitchSignal('en-IN', "I don't understand Hindi, continue in English", 'hi-IN'), true);
  assert.equal(shouldHonorLlmSwitchSignal('en-IN', 'ई कैन यू टॉक इन इंग्लिश प्लीज?', 'hi-IN'), true);
});

test('adaptive speech style context mirrors mixed-script user behaviour generically', () => {
  const hint = buildAdaptiveSpeechStyleContext([
    { role: 'user', parts: [{ text: 'suvidhajanak so much Hindi yaar' }] },
    { role: 'user', parts: [{ text: 'Kaise Karun bhugtan batao?' }] },
  ], 'hi-IN');

  assert.match(hint, /Romanized or mixed-script phrasing|mixed-language style/);
});

test('style feedback detection reacts when the caller pushes back on formal language', () => {
  assert.equal(hasStyleFeedbackSignal('itni hindi formal mat rakho yaar'), true);
  assert.equal(hasStyleFeedbackSignal('please continue with the payment details'), false);
});

test('first post-greeting turn is forced into business continuation mode', () => {
  const history = [
    { role: 'model', parts: [{ text: 'Greeting' }] },
    { role: 'user', parts: [{ text: 'Hello' }] },
  ];

  assert.equal(shouldForceBusinessContinuation(history, false), true);
  assert.match(augmentInputForBusinessContinuation('Please continue.'), /opening line is already done/i);
  assert.match(augmentInputForBusinessContinuation('Please continue.'), /Do not restart with hello, hi, namaste/i);
});

test('first business turn suppresses intro-like repetition based on the greeting that was already spoken', () => {
  const history = [
    { role: 'model', parts: [{ text: 'Hello UAT, this is Rahul calling from FinServ.' }] },
    { role: 'user', parts: [{ text: 'Haan bolo' }] },
  ];

  assert.equal(
    shouldSuppressFirstBusinessTurnSentence(
      'Hello, this is Rahul calling from FinServ Collections.',
      {
        conversationHistory: history,
        agent: { personaName: 'Rahul', companyName: 'FinServ' },
        user: { name: 'UAT Test' },
        languageMode: 'dynamic',
        activeLanguage: 'en-IN',
      }
    ),
    true
  );
});

test('stripRedundantFirstTurnIntro keeps the business question while removing the repeated intro', () => {
  const stripped = stripRedundantFirstTurnIntro(
    'Hello, this is Rahul calling from FinServ Collections. Am I speaking with the account holder?',
    { personaName: 'Rahul', companyName: 'FinServ' },
    true
  );

  assert.equal(stripped.includes('Rahul calling from FinServ'), false);
  assert.match(stripped, /account holder/i);
});

test('stripRedundantFirstTurnIntro can return empty output instead of falling back to a repeated intro', () => {
  const stripped = stripRedundantFirstTurnIntro(
    'Hello, this is Rahul calling from FinServ Collections.',
    { personaName: 'Rahul', companyName: 'FinServ' },
    true,
    { preserveOriginalOnEmpty: false }
  );

  assert.equal(stripped, '');
});

test('idle re-engagement is delayed while speech or flush-finalization is still active', () => {
  const now = 10_000;
  assert.equal(
    shouldDelayIdleReengagement({
      userSpeechActive: true,
      now,
      lastUserSpeechActivityAt: now - 100,
    }),
    true
  );
  assert.equal(
    shouldDelayIdleReengagement({
      flushPending: true,
      now,
      lastUserSpeechActivityAt: now - 400,
    }),
    true
  );
  assert.equal(
    shouldDelayIdleReengagement({
      now,
      lastUserSpeechActivityAt: now - 5_000,
      graceMs: 1_000,
    }),
    false
  );
});

test('buildRuntimeSystemPrompt includes adaptive style guidance without changing the public contract', () => {
  const prompt = buildRuntimeSystemPrompt(
    { personaName: 'Rahul', name: 'Debt Agent', companyName: 'FinServ', systemPrompt: 'Help the user.' },
    { name: 'UAT Test' },
    'hi-IN',
    [
      { role: 'user', parts: [{ text: 'Kaise Karun bhugtan batao?' }] },
      { role: 'user', parts: [{ text: 'suvidhajanak so much Hindi yaar' }] },
    ]
  );

  assert.match(prompt, /LIVE STYLE ADAPTATION/);
  assert.match(prompt, /opening line already happened/i);
  assert.match(prompt, /too formal, too difficult, or too translated/);
  assert.match(prompt, /do not argue about identity/i);
});

test('buildRuntimeSystemPrompt includes deterministic runtime tags and agent labels when present', () => {
  const prompt = buildRuntimeSystemPrompt(
    {
      personaName: 'Rahul',
      name: 'Debt Agent',
      companyName: 'FinServ',
      systemPrompt: 'Help the user.',
      deterministicLabels: ['payment_amount_disclosed'],
    },
    { name: 'UAT Test' },
    'en-IN',
    [],
    {
      stateTags: [GLOBAL_STATE_TAGS.GREETING_DONE, GLOBAL_STATE_TAGS.FIRST_BUSINESS_TURN_PENDING],
      agentLabels: ['payment_amount_disclosed'],
    }
  );

  assert.match(prompt, /DETERMINISTIC CALL STATE TAGS/);
  assert.match(prompt, /greeting_done/);
  assert.match(prompt, /AGENT FLOW LABELS/);
  assert.match(prompt, /payment_amount_disclosed/);
});

test('persona challenge detection stays narrow enough for live call steering', () => {
  assert.equal(detectPersonaChallenge('you are sounding robotic bro'), true);
  assert.equal(detectPersonaChallenge('how much is the outstanding amount'), false);
});

test('planSentenceSpeech upgrades the spoken language for explicit switch tokens before TTS', () => {
  const plan = planSentenceSpeech('[SWITCH_LANG:en-IN] The outstanding amount is 2500 rupees.', {
    currentLanguage: 'hi-IN',
    lastUserText: "I don't understand Hindi. Speak in English.",
  });

  assert.equal(plan.shouldSwitch, true);
  assert.equal(plan.spokenLanguage, 'en-IN');
  assert.equal(plan.cleanedText.includes('[SWITCH_LANG'), false);
});

test('normalizeDeterministicLabels de-duplicates and sorts reusable runtime tags', () => {
  assert.deepEqual(
    normalizeDeterministicLabels(['greeting_done', 'first_business_turn_pending', 'greeting_done']),
    ['first_business_turn_pending', 'greeting_done']
  );
});

test('language discomfort detection catches plain switch-friction phrasing', () => {
  assert.equal(hasLanguageDiscomfortSignal("I didn't get you"), true);
  assert.equal(hasLanguageDiscomfortSignal('please continue with the balance details'), false);
});

test('repeated identity sentence is suppressed unless the user asked for identity', () => {
  const history = [
    { role: 'model', parts: [{ text: 'Hello UAT, this is Rahul calling from FinServ Collections.' }] },
    { role: 'user', parts: [{ text: 'okay continue' }] },
    { role: 'model', parts: [{ text: 'Your loan account has an outstanding balance.' }] },
  ];

  assert.equal(
    shouldSuppressRepeatedIdentitySentence('I am Rahul from the Collections Department.', {
      conversationHistory: history,
      agent: { personaName: 'Rahul', companyName: 'FinServ' },
      user: { name: 'UAT Test' },
      languageMode: 'dynamic',
      activeLanguage: 'en-IN',
      latestUserText: "I don't understand Hindi",
    }),
    true
  );

  assert.equal(didUserAskForIdentity("what's your name again"), true);
});
