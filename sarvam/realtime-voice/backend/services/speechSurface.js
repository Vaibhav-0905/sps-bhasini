const {
  DEFAULT_LANGUAGE,
  DYNAMIC_LANGUAGE,
  LANGUAGE_NAMES,
} = require('./languageConfig');

const SPEECH_LOCALE_PROFILES = Object.freeze({
  'en-IN': Object.freeze({
    currencyUnit: 'rupees',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'natural Indian English',
  }),
  'hi-IN': Object.freeze({
    currencyUnit: '\u0930\u0941\u092a\u092f\u0947',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Hindi-Hinglish',
  }),
  'bn-IN': Object.freeze({
    currencyUnit: '\u09b0\u09c1\u09aa\u09bf',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Bengali with natural code-mixing',
  }),
  'gu-IN': Object.freeze({
    currencyUnit: '\u0ab0\u0ac2\u0aaa\u0abf\u0aaf\u0abe',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Gujarati with natural code-mixing',
  }),
  'kn-IN': Object.freeze({
    currencyUnit: '\u0cb0\u0cc2\u0caa\u0abe\u0caf\u0cbf',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Kannada with natural code-mixing',
  }),
  'ml-IN': Object.freeze({
    currencyUnit: '\u0d30\u0d42\u0d2a',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Malayalam with natural code-mixing',
  }),
  'mr-IN': Object.freeze({
    currencyUnit: '\u0930\u0941\u092a\u092f\u0947',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Marathi with natural code-mixing',
  }),
  'od-IN': Object.freeze({
    currencyUnit: '\u0b1f\u0b19\u0b4d\u0b15\u0b3e',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Odia with natural code-mixing',
  }),
  'pa-IN': Object.freeze({
    currencyUnit: '\u0a30\u0a41\u0a2a\u0a0f',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Punjabi with natural code-mixing',
  }),
  'ta-IN': Object.freeze({
    currencyUnit: '\u0bb0\u0bc2\u0baa\u0bbe\u0baf\u0bcd',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Tamil with natural code-mixing',
  }),
  'te-IN': Object.freeze({
    currencyUnit: '\u0c30\u0c42\u0c2a\u0c3e\u0c2f\u0c32\u0c41',
    decimalWord: 'point',
    allowCodeMix: true,
    spokenStyle: 'colloquial Telugu with natural code-mixing',
  }),
});

const UNIVERSAL_TTS_TOKEN_REWRITES = Object.freeze([
  [/\bOTP\b/g, 'O T P'],
  [/\bEMI\b/g, 'E M I'],
  [/\bUPI\b/g, 'U P I'],
  [/\bNEFT\b/g, 'N E F T'],
  [/\bCVV\b/g, 'C V V'],
  [/\bPIN\b/g, 'P I N'],
  [/\bKYC\b/g, 'K Y C'],
  [/\bIVR\b/g, 'I V R'],
  [/\bSMS\b/g, 'S M S'],
]);

function getSpeechLocaleProfile(language) {
  return SPEECH_LOCALE_PROFILES[language] || SPEECH_LOCALE_PROFILES[DEFAULT_LANGUAGE];
}

function buildSpeechStyleInstruction(language) {
  const activeLanguage = language === DYNAMIC_LANGUAGE ? DEFAULT_LANGUAGE : language;
  const profile = getSpeechLocaleProfile(activeLanguage);
  const languageName = LANGUAGE_NAMES[activeLanguage] || 'the selected language';

  let instruction =
    'By default, use the simplest everyday spoken wording that sounds natural on a real phone call. ' +
    'Choose the plain spoken version, not the formal version. ' +
    'Avoid textbook, literary, or translated-sounding phrasing. ';

  if (language === DYNAMIC_LANGUAGE) {
    instruction +=
      'Mirror the user\'s current language and level of code-mixing naturally. ';
  } else {
    instruction += `Speak in ${profile.spokenStyle || languageName}. `;
  }

  if (profile.allowCodeMix) {
    instruction +=
      'If common English business words are what people normally say, keep them naturally instead of forcing awkward translations. ';
  }

  instruction +=
    'Say numbers, currency, percentages, dates, times, abbreviations, and IDs in a way that sounds natural aloud. ' +
    'Never read symbols or abbreviations literally. ' +
    'Prefer simple high-frequency spoken words over formal or literary synonyms by default. ' +
    'Mirror the user\'s level of code-mixing and keep the delivery easy to follow on a phone call. ' +
    'If the caller reacts to the wording as too formal or hard to follow, immediately simplify it instead of repeating the same register.';

  return instruction;
}

function rewriteCurrencyForms(text, currencyUnit) {
  let out = text;
  out = out.replace(/₹\s*([0-9][0-9,]*(?:\.\d+)?)/g, `$1 ${currencyUnit}`);
  out = out.replace(/\b(?:rs\.?|inr)\s*([0-9][0-9,]*(?:\.\d+)?)\b/gi, `$1 ${currencyUnit}`);
  out = out.replace(/\b([0-9][0-9,]*(?:\.\d+)?)\s*(?:rs\.?|inr)\b/gi, `$1 ${currencyUnit}`);
  return out;
}

function rewritePercentForms(text) {
  return text.replace(/\b([0-9][0-9,]*(?:\.\d+)?)\s*%/g, '$1 percent');
}

function rewriteGroupedNumbers(text) {
  return String(text || '').replace(/\b\d{1,3}(?:,\d{2,3})+\b/g, (match) => match.replace(/,/g, ''));
}

function rewriteDecimalForms(text, decimalWord) {
  return String(text || '').replace(/\b(\d+)\.(\d+)\b/g, (_, whole, fraction) => `${whole} ${decimalWord} ${fraction}`);
}

function spaceDigits(digits) {
  return digits.split('').join(' ');
}

function rewriteContextualDigitRuns(text) {
  let out = text;
  const contextualPatterns = [
    /\b(otp(?:\s+is)?\s*)(\d{4,})\b/gi,
    /\b(pin(?:\s+is)?\s*)(\d{4,})\b/gi,
    /\b(cvv(?:\s+is)?\s*)(\d{3,})\b/gi,
    /\b((?:phone|mobile|account|card)\s+number(?:\s+is)?\s*)(\d{4,})\b/gi,
    /\b((?:ending|ending with|last\s+digits?|last\s+\d+\s+digits?)\s*)(\d{2,})\b/gi,
  ];

  for (const pattern of contextualPatterns) {
    out = out.replace(pattern, (_, prefix, digits) => `${prefix}${spaceDigits(digits)}`);
  }

  return out;
}

function normalizeSpeechForLocale(text, language) {
  const profile = getSpeechLocaleProfile(language === DYNAMIC_LANGUAGE ? DEFAULT_LANGUAGE : language);
  let out = String(text || '');

  out = rewriteGroupedNumbers(out);
  out = rewriteCurrencyForms(out, profile.currencyUnit);
  out = rewriteDecimalForms(out, profile.decimalWord || 'point');
  out = rewritePercentForms(out);
  out = rewriteContextualDigitRuns(out);

  for (const [pattern, replacement] of UNIVERSAL_TTS_TOKEN_REWRITES) {
    out = out.replace(pattern, replacement);
  }

  return out;
}

module.exports = {
  buildSpeechStyleInstruction,
  getSpeechLocaleProfile,
  normalizeSpeechForLocale,
};
