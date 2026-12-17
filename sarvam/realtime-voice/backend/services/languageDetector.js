/**
 * languageDetector.js - Language detection & dynamic switching engine
 *
 * Implements a two-phase detection model:
 *   Phase 1 (detecting): REST-based fingerprinting on utterances 1-2 (parallel, off-path)
 *   Phase 2 (locked / open): Explicit switch requests handled entirely by LLM [SWITCH_LANG] signals
 *
 * Design principle: Zero false positives.
 * Language changes ONLY on confirmed signal — never on noise or ambiguity.
 *
 * Explicit switch detection strategy:
 *   Gemini reads every transcript and understands intent contextually.
 *   It emits [SWITCH_LANG:xx-IN] whenever the user clearly requests a switch —
 *   covering infinite natural-language variants in any language.
 *   No hardcoded phrase list is needed or used.
 */

const { speechToTextWithMetadata, createWavBuffer } = require('./voiceAgent');
const { canonicalizeLanguageCode, DYNAMIC_LANGUAGE, isSupportedLanguage } = require('./languageConfig');

// ─── Environment Flags ───────────────────────────────────────────────────────
const DETECTION_ENABLED = String(process.env.VOICE_LANG_DETECT_ENABLED || 'true') !== 'false';
const MAX_DETECTION_UTTERANCES = Number(process.env.VOICE_LANG_DETECT_UTTERANCES || 2);
const CONFIDENCE_THRESHOLD = Number(process.env.VOICE_LANG_DETECT_CONFIDENCE || 0.75);

// Minimum PCM buffer length to attempt detection (~0.5s at 8kHz mono 16-bit = 8000 bytes)
const MIN_PCM_BYTES_FOR_DETECTION = 8000;

/**
 * detectLanguageFromPcm(pcmBuffer, preferredLanguage)
 *
 * Wraps raw 8kHz 16-bit mono PCM in a WAV header and runs Google REST dynamic
 * STT across all 11 supported languages, returning the best match.
 *
 * @returns {Promise<{language: string, confidence: number, transcript: string}>}
 *   Always resolves — never throws. Falls back to preferredLanguage on error.
 */
async function detectLanguageFromPcm(pcmBuffer, preferredLanguage) {
  if (!DETECTION_ENABLED) {
    return { language: preferredLanguage, confidence: 0, transcript: '' };
  }

  if (!pcmBuffer || pcmBuffer.length < MIN_PCM_BYTES_FOR_DETECTION) {
    console.log(
      `[LangDetect] Audio too short for detection (${pcmBuffer?.length || 0} bytes < ${MIN_PCM_BYTES_FOR_DETECTION})`
    );
    return { language: preferredLanguage, confidence: 0, transcript: '' };
  }

  try {
    const wavBuffer = createWavBuffer(pcmBuffer, 8000, 1, 16);
    const result = await speechToTextWithMetadata(wavBuffer, DYNAMIC_LANGUAGE, { preferredLanguage });
    return {
      language: canonicalizeLanguageCode(result.detectedLanguage, preferredLanguage),
      confidence: result.confidence || 0,
      transcript: result.transcript || '',
    };
  } catch (err) {
    console.error('[LangDetect] detectLanguageFromPcm error:', err.message);
    return { language: preferredLanguage, confidence: 0, transcript: '' };
  }
}

// ─── LanguageDetectionSession class ──────────────────────────────────────────

/**
 * LanguageDetectionSession
 *
 * Tracks the language detection lifecycle for a single call.
 *
 * Phases:
 *   'detecting' — utterances 1-2: async REST detection runs beside streaming STT
 *   'locked'    — fixed-language agents after utterance 2: only LLM [SWITCH_LANG] signals
 *   'open'      — dynamic agents after utterance 2: same as locked but semantically "always open"
 *
 * After Phase 1, ALL explicit switch detection is delegated to the LLM.
 * Gemini understands intent in any language and phrasing — no phrase list required.
 */
class LanguageDetectionSession {
  /**
   * @param {string} languageMode       The configured agent language (may be 'dynamic')
   * @param {string} bootstrapLanguage  The runtime language to start STT in (en-IN for dynamic)
   */
  constructor(languageMode, bootstrapLanguage) {
    this.languageMode = languageMode;
    this._activeLanguage = canonicalizeLanguageCode(bootstrapLanguage, 'en-IN');
    this._phase = 'detecting';
    this._utteranceCount = 0;
    this._pendingDetection = null; // Promise | null — prevents concurrent detections stacking
    this._lastDetectionResult = null;
  }

  /** @returns {'detecting'|'locked'|'open'} */
  get phase() {
    return this._phase;
  }

  /** @returns {string} Current confirmed runtime language */
  get activeLanguage() {
    return this._activeLanguage;
  }

  get pendingDetection() {
    return this._pendingDetection;
  }

  get lastDetectionResult() {
    return this._lastDetectionResult;
  }

  /**
   * Commit to a language and advance the phase.
   * Fixed-language agents → 'locked' (only LLM [SWITCH_LANG] signals accepted after)
   * Dynamic agents → 'open' (LLM signals accepted, always open to contextual switches)
   */
  lockLanguage(language) {
    const normalizedLanguage = canonicalizeLanguageCode(language, this._activeLanguage);
    if (normalizedLanguage && isSupportedLanguage(normalizedLanguage) && normalizedLanguage !== DYNAMIC_LANGUAGE) {
      this._activeLanguage = normalizedLanguage;
    }
    this._phase = this.languageMode === DYNAMIC_LANGUAGE ? 'open' : 'locked';
    console.log(
      `[LangDetect] Language committed: ${this._activeLanguage} | phase: ${this._phase}`
    );
  }

  noteConfirmedLanguage(languageCode, reason = 'runtime-confirmed') {
    const normalizedLanguage = canonicalizeLanguageCode(languageCode, null);
    if (!normalizedLanguage || !isSupportedLanguage(normalizedLanguage) || normalizedLanguage === DYNAMIC_LANGUAGE) {
      return null;
    }
    const previousLanguage = this._activeLanguage;
    this._activeLanguage = normalizedLanguage;
    if (this._phase === 'detecting') {
      this._phase = this.languageMode === DYNAMIC_LANGUAGE ? 'open' : 'locked';
    }
    console.log(
      `[LangDetect] Confirmed language: ${previousLanguage} → ${this._activeLanguage}` +
      (reason ? ` | ${reason}` : '')
    );
    return previousLanguage !== normalizedLanguage;
  }

  /**
   * Called for each utterance's accumulated PCM during the detecting phase.
   * Runs an async REST detection in parallel with the primary streaming STT.
   *
   * Only active during Phase 1 (utterances 1–MAX_DETECTION_UTTERANCES).
   * After that, the LLM handles all language switching via [SWITCH_LANG] signals.
   *
   * @param {Buffer} pcmBuffer  Raw 8kHz 16-bit mono PCM for the utterance
   * @returns {Promise<{shouldSwitch: boolean, language: string} | null>}
   *   null → no action (pending, already locked, or detection disabled)
   */
  async onUtteranceAudio(pcmBuffer) {
    if (!DETECTION_ENABLED) return null;
    if (this._phase !== 'detecting') return null;
    if (this._pendingDetection) {
      console.log('[LangDetect] Skipping — detection already in progress');
      return null;
    }

    this._utteranceCount++;
    const utteranceNumber = this._utteranceCount;
    console.log(
      `[LangDetect] Running detection on utterance #${utteranceNumber} | ` +
      `preferred: ${this._activeLanguage} | pcm: ${pcmBuffer?.length || 0} bytes`
    );

    this._pendingDetection = detectLanguageFromPcm(pcmBuffer, this._activeLanguage);
    let result;
    try {
      result = await this._pendingDetection;
    } finally {
      this._pendingDetection = null;
    }

    this._lastDetectionResult = {
      utteranceNumber,
      language: result.language,
      confidence: result.confidence,
      transcript: result.transcript,
    };

    console.log(
      `[LangDetect] Result #${utteranceNumber}: lang=${result.language} | ` +
      `confidence=${result.confidence.toFixed(2)} | text="${result.transcript.slice(0, 60)}"`
    );

    // If we've consumed all detection utterances, commit regardless of outcome
    if (this._utteranceCount >= MAX_DETECTION_UTTERANCES) {
      const committedLang =
        result.confidence >= CONFIDENCE_THRESHOLD ? result.language : this._activeLanguage;
      this.lockLanguage(committedLang);
    }

    // Return switch recommendation if confidence is high enough and language differs
    if (result.confidence >= CONFIDENCE_THRESHOLD && result.language !== this._activeLanguage) {
      return {
        shouldSwitch: true,
        language: result.language,
        confidence: result.confidence,
        transcript: result.transcript,
        utteranceNumber,
      };
    }

    return {
      shouldSwitch: false,
      language: this._activeLanguage,
      confidence: result.confidence,
      transcript: result.transcript,
      utteranceNumber,
    };
  }

  /**
   * Called when the LLM emits a [SWITCH_LANG:xx-IN] signal token.
   * This is the SOLE mechanism for explicit mid-call language switching after Phase 1.
   *
   * Gemini understands the user's intent contextually across all languages and phrasings,
   * making hardcoded phrase lists unnecessary and inferior.
   *
   * @param {string} languageCode  BCP-47 code extracted from [SWITCH_LANG:xx-IN]
   * @returns {{shouldSwitch: boolean, language: string} | null}
   */
  onLlmSignal(languageCode) {
    const normalizedLanguage = canonicalizeLanguageCode(languageCode, null);
    if (!normalizedLanguage || !isSupportedLanguage(normalizedLanguage) || normalizedLanguage === DYNAMIC_LANGUAGE) {
      console.warn(`[LangDetect] LLM signal ignored — unsupported/invalid code: ${languageCode}`);
      return null;
    }
    if (normalizedLanguage === this._activeLanguage) return null;

    console.log(`[LangDetect] LLM switch signal accepted: ${this._activeLanguage} → ${languageCode}`);
    return { shouldSwitch: true, language: normalizedLanguage };
  }

  /**
   * Reset detection state (e.g. for a new call segment — not currently used).
   */
  reset() {
    this._phase = 'detecting';
    this._utteranceCount = 0;
    this._pendingDetection = null;
  }
}

// ─── Exports ─────────────────────────────────────────────────────────────────
module.exports = {
  LanguageDetectionSession,
  detectLanguageFromPcm,
  DETECTION_ENABLED,
  CONFIDENCE_THRESHOLD,
  MAX_DETECTION_UTTERANCES,
};
