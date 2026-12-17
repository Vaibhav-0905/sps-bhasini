/**
 * sttStreaming.js - Google Cloud streaming STT
 *
 * Keeps a long-lived streamingRecognize session open for each call and emits
 * final transcripts as Google marks them final.
 */

const EventEmitter = require('events');
const {
  buildRecognitionConfig,
  getRecognitionModelCandidates,
  getSpeechClient,
  isModelCompatibilityError,
} = require('./googleCloud');
const { canonicalizeLanguageCode } = require('./languageConfig');

// Reconnect config
const RECONNECT_BASE_MS = 500;
const RECONNECT_MAX_MS = 8000;
const MAX_RECONNECT_ATTEMPTS = 5;

class StreamingSTT extends EventEmitter {
  constructor(language = 'en-IN') {
    super();
    this.language = canonicalizeLanguageCode(language, 'en-IN');
    this.stream = null;
    this.isConnected = false;
    this.destroyed = false;
    this.reconnectAttempts = 0;
    this._connectPromise = null;
    this._lastFinalTranscript = '';
    this._modelCandidates = getRecognitionModelCandidates();
    this._modelIndex = 0;
    this._manualRestart = false;
    this._activeStreamToken = 0;
  }

  async connect() {
    if (this.destroyed) return;
    if (this._connectPromise) return this._connectPromise;

    this._connectPromise = (async () => {
      const client = getSpeechClient();
      const model = this._modelCandidates[this._modelIndex];
      console.log(`[STT-Stream] Connecting to Google STT | lang=${this.language} | model=${model}`);

      const stream = client.streamingRecognize({
        config: buildRecognitionConfig(this.language, model),
        interimResults: true,
      });
      const streamToken = ++this._activeStreamToken;
      this.stream = stream;

      stream.on('data', (response) => this._handleData(streamToken, response));
      stream.on('error', async (err) => {
        if (!this._isActiveStream(streamToken)) return;
        if (this.destroyed) return;
        console.error('[STT-Stream] Error:', err.message);
        this.isConnected = false;
        this._connectPromise = null;
        const canFallbackModel = isModelCompatibilityError(err) && this._modelIndex < this._modelCandidates.length - 1;
        if (canFallbackModel && !this.destroyed) {
          this._modelIndex += 1;
          console.warn(`[STT-Stream] Switching to fallback model: ${this._modelCandidates[this._modelIndex]}`);
          this._safeDestroyStream(streamToken);
          await this.connect().catch((connectErr) => this.emit('error', connectErr));
          return;
        }
        this.emit('error', err);
      });
      stream.on('close', () => this._handleClose(streamToken, 'close'));
      stream.on('end', () => this._handleClose(streamToken, 'end'));

      this.isConnected = true;
      this.reconnectAttempts = 0;
      this.emit('ready', { language: this.language, model });
    })();

    return this._connectPromise;
  }

  _isActiveStream(streamToken) {
    return streamToken === this._activeStreamToken;
  }

  _handleData(streamToken, response) {
    if (!this._isActiveStream(streamToken)) return;
    const result = response?.results?.[0];
    const transcript = result?.alternatives?.[0]?.transcript?.trim();
    if (!transcript) return;

    if (result.isFinal) {
      if (transcript !== this._lastFinalTranscript) {
        this._lastFinalTranscript = transcript;
        console.log(`[STT-Stream] Final: "${transcript}"`);
        this.emit('transcript', transcript);
      }
      return;
    }

    console.log(`[STT-Stream] Interim: "${transcript}"`);
    this.emit('interim', transcript);
  }

  _safeDestroyStream(streamToken = this._activeStreamToken) {
    if (!this.stream || !this._isActiveStream(streamToken)) return;
    const activeStream = this.stream;
    this.stream = null;
    this._connectPromise = null;
    this.isConnected = false;
    try {
      if (typeof activeStream.cancel === 'function') activeStream.cancel();
      else activeStream.destroy();
    } catch (err) {
      console.error('[STT-Stream] stream destroy error:', err.message);
    }
  }

  _handleClose(streamToken, source) {
    if (!this._isActiveStream(streamToken)) return;
    if (this.destroyed) return;
    const wasConnected = this.isConnected || this._manualRestart;
    const manualRestart = this._manualRestart;
    this._manualRestart = false;
    this.isConnected = false;
    this._connectPromise = null;
    this.stream = null;
    if (wasConnected) {
      console.log(`[STT-Stream] Stream ${source}d${manualRestart ? ' (flush)' : ''}`);
      if (manualRestart) {
        this.connect().catch((err) => this.emit('error', err));
        return;
      }
      this.emit('close', {
        recoverable: true,
        source,
        reconnectAttempt: this.reconnectAttempts + 1,
        maxReconnectAttempts: MAX_RECONNECT_ATTEMPTS,
      });
      this._reconnect();
    }
  }

  sendAudio(pcmChunk) {
    if (!this.isConnected || !this.stream || !pcmChunk?.length || this._manualRestart) return false;
    if (this.stream.destroyed || this.stream.writableEnded || this.stream.writableFinished) return false;
    try {
      this.stream.write(pcmChunk);
      return true;
    } catch (err) {
      console.error('[STT-Stream] sendAudio error:', err.message);
      return false;
    }
  }

  flush() {
    if (!this.isConnected || !this.stream || this._manualRestart) return;
    this._manualRestart = true;
    try {
      this.stream.end();
      console.log('[STT-Stream] Flush requested');
    } catch (err) {
      this._manualRestart = false;
      console.error('[STT-Stream] flush error:', err.message);
    }
  }

  /**
   * Switch STT to a new language mid-call.
   * Gracefully destroys the current stream and reconnects with the new language.
   *
   * @param {string} newLanguage  BCP-47 language code (e.g. 'hi-IN')
   */
  async switchLanguage(newLanguage) {
    if (this.destroyed) return;
    const normalizedLanguage = canonicalizeLanguageCode(newLanguage, this.language);
    if (normalizedLanguage === this.language) return;
    const previousLanguage = this.language;
    this.language = normalizedLanguage;
    console.log(`[STT-Stream] Language switch: ${previousLanguage} → ${newLanguage}`);

    // Reset model selection for new language
    this._modelIndex = 0;
    this._lastFinalTranscript = '';

    // Destroy current stream gracefully (without triggering auto-reconnect)
    this._manualRestart = false;
    this._safeDestroyStream();

    // Reconnect with new language
    await this.connect().catch((err) => this.emit('error', err));
  }

  async _reconnect() {
    if (this.destroyed) return;
    if (this.reconnectAttempts >= MAX_RECONNECT_ATTEMPTS) {
      this.emit('error', new Error('STT streaming reconnect failed'));
      return;
    }

    this.reconnectAttempts += 1;
    const delay = Math.min(RECONNECT_BASE_MS * Math.pow(2, this.reconnectAttempts - 1), RECONNECT_MAX_MS);
    console.log(`[STT-Stream] Reconnecting in ${delay}ms (attempt ${this.reconnectAttempts}/${MAX_RECONNECT_ATTEMPTS})`);
    await new Promise((resolve) => setTimeout(resolve, delay));
    if (this.destroyed) return;

    try {
      await this.connect();
    } catch (err) {
      console.error('[STT-Stream] Reconnect failed:', err.message);
    }
  }

  destroy() {
    this.destroyed = true;
    this.isConnected = false;
    this._connectPromise = null;
    this._safeDestroyStream();
    this.removeAllListeners();
    console.log('[STT-Stream] Destroyed');
  }
}

module.exports = { StreamingSTT };
