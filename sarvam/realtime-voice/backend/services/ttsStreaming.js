/**
 * ttsStreaming.js - Google Cloud bidirectional streaming TTS
 *
 * Each synthesize call opens a short-lived streamingSynthesize session so we can
 * start relaying 8 kHz mu-law audio to Twilio before the sentence is fully done.
 */

const EventEmitter = require('events');
const {
  GOOGLE_TTS_STREAM_SAMPLE_RATE_HZ,
  getTextToSpeechClient,
  resolveVoiceSelection,
  resolveVoiceSelectionWithGenderLock,
} = require('./googleCloud');

const TTS_PACE = Number(process.env.VOICE_TTS_PACE || 1.0);

class StreamingTTS extends EventEmitter {
  constructor(language = 'en-IN', voiceId = 'default', lockedGender = null) {
    super();
    this.language = language;
    this.voiceId = voiceId;
    this.lockedGender = lockedGender;
    this.voiceSelection = null;
    this.isConnected = false;
    this.destroyed = false;
    this._synthQueue = [];
    this._isSynthesizing = false;
    this._activeStream = null;
    this._currentResolve = null;
    this._firstByteTime = null;
    this._idleResolvers = [];
  }

  async connect() {
    if (this.destroyed) return;
    if (this.lockedGender) {
      this.voiceSelection = await resolveVoiceSelectionWithGenderLock(this.language, this.voiceId, this.lockedGender);
    } else {
      this.voiceSelection = await resolveVoiceSelection(this.language, this.voiceId);
    }
    this.isConnected = true;
    console.log(`[TTS-Stream] Ready | voice=${this.voiceSelection.name || 'auto'} | lang=${this.voiceSelection.languageCode}`);
  }

  synthesize(text) {
    return new Promise((resolve) => {
      if (!text || !text.trim()) {
        resolve();
        return;
      }
      this._synthQueue.push({ text: text.trim(), resolve });
      if (!this._isSynthesizing) {
        this._processQueue();
      }
    });
  }

  _finalizeCurrent() {
    this._isSynthesizing = false;
    this._firstByteTime = null;
    this._activeStream = null;
    if (this._currentResolve) {
      this._currentResolve();
      this._currentResolve = null;
    }
    if (this._synthQueue.length === 0) {
      this._resolveIdleWaiters();
    }
    this._processQueue();
  }

  _resolveIdleWaiters() {
    if (this._isSynthesizing || this._synthQueue.length > 0) return;
    while (this._idleResolvers.length > 0) {
      this._idleResolvers.shift()();
    }
    this.emit('idle');
  }

  waitForIdle() {
    if (!this._isSynthesizing && this._synthQueue.length === 0) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      this._idleResolvers.push(resolve);
    });
  }

  _processQueue() {
    if (this.destroyed || this._isSynthesizing || this._synthQueue.length === 0) return;
    if (!this.isConnected || !this.voiceSelection) {
      while (this._synthQueue.length > 0) {
        this._synthQueue.shift().resolve();
      }
      this._resolveIdleWaiters();
      return;
    }

    const { text, resolve } = this._synthQueue.shift();
    const client = getTextToSpeechClient();
    const stream = client.streamingSynthesize();
    this._isSynthesizing = true;
    this._currentResolve = resolve;
    this._activeStream = stream;
    this._synthStart = Date.now();
    this._firstByteTime = null;

    stream.on('data', (response) => {
      const audioChunk = Buffer.from(response.audioContent || '');
      if (!audioChunk.length) return;
      if (!this._firstByteTime) {
        this._firstByteTime = Date.now();
        console.log(`[TTS-Stream] First audio byte in ${this._firstByteTime - this._synthStart}ms`);
      }
      this.emit('audio', audioChunk);
    });

    stream.on('error', (err) => {
      if (this.destroyed) return;
      console.error('[TTS-Stream] Error:', err.message);
      this.emit('error', err);
      this._finalizeCurrent();
    });

    stream.on('end', () => {
      if (this.destroyed) return;
      console.log(`[TTS-Stream] Done | total=${Date.now() - this._synthStart}ms`);
      this.emit('done');
      this._finalizeCurrent();
    });

    try {
      stream.write({
        streamingConfig: {
          voice: {
            languageCode: this.voiceSelection.languageCode,
            ...(this.voiceSelection.name ? { name: this.voiceSelection.name } : {}),
          },
          streamingAudioConfig: {
            audioEncoding: 'MULAW',
            sampleRateHertz: GOOGLE_TTS_STREAM_SAMPLE_RATE_HZ,
            speakingRate: TTS_PACE,
          },
        },
      });
      stream.write({ input: { text } });
      stream.end();
      console.log(`[TTS-Stream] Synthesizing: "${text.slice(0, 60)}"`);
    } catch (err) {
      console.error('[TTS-Stream] synthesize send error:', err.message);
      this.emit('error', err);
      this._finalizeCurrent();
    }
  }

  cancel() {
    if (this._activeStream) {
      try {
        if (typeof this._activeStream.cancel === 'function') this._activeStream.cancel();
        else this._activeStream.destroy();
      } catch (err) {
        console.error('[TTS-Stream] cancel error:', err.message);
      }
    }

    this._activeStream = null;
    this._isSynthesizing = false;
    this._firstByteTime = null;
    if (this._currentResolve) {
      this._currentResolve();
      this._currentResolve = null;
    }
    while (this._synthQueue.length > 0) {
      this._synthQueue.shift().resolve();
    }
    this._resolveIdleWaiters();
    console.log('[TTS-Stream] Cancelled');
  }

  /**
   * Switch TTS to a new language mid-call.
   * Drains any pending synthesis, then re-resolves the voice for the new language.
   *
   * @param {string} newLanguage   BCP-47 language code (e.g. 'hi-IN')
   * @param {string} [newVoiceId]  Optional voice hint (alias like 'manan' or gender)
   */
  async switchLanguage(newLanguage, newVoiceId) {
    if (this.destroyed) return;
    if (newLanguage === this.language && (!newVoiceId || newVoiceId === this.voiceId)) return;
    const previousLanguage = this.language;

    // Drain any pending synthesis before switching — never cut off mid-word
    await this.waitForIdle();

    this.language = newLanguage;
    if (newVoiceId) this.voiceId = newVoiceId;
    this.voiceSelection = null;

    // Re-resolve voice selection for the new language
    if (this.lockedGender) {
      this.voiceSelection = await resolveVoiceSelectionWithGenderLock(this.language, this.voiceId, this.lockedGender);
    } else {
      this.voiceSelection = await resolveVoiceSelection(this.language, this.voiceId);
    }
    console.log(
      `[TTS-Stream] Language switch: ${previousLanguage} → ${newLanguage} | ` +
      `voice=${this.voiceSelection.name || 'auto'}`
    );
  }

  destroy() {
    this.destroyed = true;
    this.isConnected = false;
    this.cancel();
    this.removeAllListeners();
    console.log('[TTS-Stream] Destroyed');
  }
}

module.exports = { StreamingTTS };
