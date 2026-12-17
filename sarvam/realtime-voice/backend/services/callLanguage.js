const { DEFAULT_LANGUAGE, DYNAMIC_LANGUAGE, isSupportedLanguage } = require('./languageConfig');

function normalizeLanguageCode(language) {
  const normalized = String(language || '').trim();
  if (!normalized || normalized === DYNAMIC_LANGUAGE) return null;
  return isSupportedLanguage(normalized) ? normalized : null;
}

function countDialogueLanguages(dialogue = [], options = {}) {
  const { speaker = null } = options;
  const counts = new Map();

  for (const turn of dialogue) {
    if (!turn || typeof turn !== 'object') continue;
    if (speaker && turn.speaker !== speaker) continue;

    const language = normalizeLanguageCode(turn.language);
    if (!language) continue;

    counts.set(language, (counts.get(language) || 0) + 1);
  }

  return counts;
}

function pickDominantDialogueLanguage(dialogue = [], options = {}) {
  let bestLanguage = null;
  let bestCount = 0;

  for (const [language, count] of countDialogueLanguages(dialogue, options).entries()) {
    if (count > bestCount) {
      bestLanguage = language;
      bestCount = count;
    }
  }

  return bestLanguage;
}

function resolvePreferredTranscriptionLanguage(record, fallbackLanguage = DEFAULT_LANGUAGE) {
  return (
    pickDominantDialogueLanguage(record?.dialogue, { speaker: 'user' }) ||
    pickDominantDialogueLanguage(record?.dialogue) ||
    normalizeLanguageCode(record?.language) ||
    normalizeLanguageCode(fallbackLanguage) ||
    DEFAULT_LANGUAGE
  );
}

module.exports = {
  countDialogueLanguages,
  pickDominantDialogueLanguage,
  resolvePreferredTranscriptionLanguage,
};
