# Latest Stack Decision

Date: 2026-03-27

This memo locks the provider and architecture choices for the next
implementation phase.

The goal is not "newest preview everywhere".
The goal is:

- latest supported stack we can ship safely
- best achievable quality for multilingual phone calls
- no REST contract breakage for the existing frontend

## Fixed Constraints

- Keep the current REST endpoints, methods, and response shapes.
- Keep outbound Twilio calling through the current backend flow.
- All changes should stay internal unless the contract is intentionally versioned.
- Optimize for dynamic multilingual calls with sparse lead context.

## Adopt Now

### 1. Telephony Transport

Adopt:

- Twilio Programmable Voice
- Twilio Media Streams over WebSocket

Reason:

- This remains a current, supported path for custom telephony audio pipelines.
- It lets us keep the existing backend contract and current Twilio call flow.

Decision:

- keep Media Streams
- do not rewrite to a different Twilio transport in this pass

### 2. LLM Layer

Adopt:

- Google GenAI SDK: `@google/genai`
- Gemini model: `gemini-2.5-flash`

Reason:

- Google recommends migrating from the legacy `@google/generative-ai` SDK to
  the GA Google GenAI SDK.
- `gemini-2.0-flash` is deprecated.
- `gemini-2.5-flash` is the current stable low-latency text model that fits the
  existing cascaded `STT -> LLM -> TTS` design without forcing an audio-native
  rewrite.

Decision:

- migrate off `@google/generative-ai`
- migrate off `gemini-2.0-flash`
- keep the LLM layer text-first for now

### 3. STT Layer

Adopt:

- Google Cloud Speech-to-Text V2
- telephony-oriented models where the locale supports them

Reason:

- Twilio Media Streams audio is telephony audio
- current code still uses STT V1 and `latest_short`
- the latest Google guidance is centered on V2 with official locale support and
  telephony-specific models

Decision:

- move the live STT path from V1 to V2
- use `telephony_short` for active single-language turns where available
- use `telephony` when a locale or feature requires it
- use only officially supported language codes for V2

Important internal normalization decisions:

- `or-IN` instead of `od-IN` for Odia in STT paths
- `pa-Guru-IN` instead of `pa-IN` in STT paths when required by the model
- keep any frontend-facing compatibility mapping internal so the REST contract
  does not change

### 4. Dynamic Language Strategy

Adopt:

- constrained language detection
- explicit runtime switching
- canonical language-state management

Reason:

- latest Google docs do not support "detect everything" style automatic
  detection
- V2 automatic language detection is limited to up to three language codes and
  is intended for short utterances

Decision:

- stop shotgun batching many languages at once
- first-turn auto-detect should use a constrained set only
- mid-call explicit switch requests should switch STT/TTS directly
- broad multilingual support still exists, but not by asking STT to guess from
  a huge list at every turn

Operational policy for `language=dynamic`:

- bootstrap from the agent's preferred language hint
- keep English and Hindi as likely alternates by default
- allow explicit switch to any supported language we actively maintain
- store one canonical active language in runtime and trace output

### 5. TTS Layer

Adopt:

- Google Cloud Chirp 3: HD streaming TTS

Reason:

- Chirp 3: HD is current
- it supports streaming `MULAW` output for telephony
- it provides current controls for pace, pauses, and custom pronunciations

Decision:

- keep Chirp 3: HD as the main TTS engine
- keep per-language voice pinning
- start using:
  - pace control
  - pause control
  - custom pronunciations where the locale supports them

Locale caveat:

- custom pronunciations are not universally available across all our target
  locales, so pronunciation work must use a mixed strategy:
  - native custom pronunciations where supported
  - text normalization and aliasing where not supported

## Do Not Adopt In This Pass

### 1. Gemini Live Audio-To-Audio

Do not adopt now:

- `Gemini 3.1 Flash Live Preview`
- `Gemini 2.5 Flash Live Preview`

Why not now:

- these are relevant, but they imply a bigger architecture rewrite
- they are not a safe internal patch to the current cascaded pipeline
- they would change interruption, audio transport, and observability design in
  one move

Status:

- keep on the evaluation list
- do not block the next implementation pass on this

### 2. Twilio ConversationRelay Rewrite

Do not adopt now:

- Twilio `<ConversationRelay>` as the main transport

Why not now:

- it is a larger transport and orchestration change
- it is useful to evaluate later, but not necessary to fix the current engine
- we can achieve major quality gains while keeping Media Streams

Status:

- evaluate later as an alternative architecture

### 3. Broad Many-Language Auto-Detect On Every Turn

Do not adopt now:

- repeated many-language STT racing across the whole supported set

Why not now:

- it does not align with current Google guidance
- it is already causing failures in the live path
- it increases latency and ambiguity

Status:

- replace with constrained detect plus explicit switching

## Exact Implementation Order

This is the execution order that preserves the REST contract and moves the
engine to the chosen latest-safe stack.

### Phase A. Provider Alignment

1. Migrate Gemini SDK and model selection
2. Add tests around generation wrappers before changing behavior

Files:

- `package.json`
- `services/voiceAgent.js`
- `tests/unit.voice-engine.test.mjs`

Exit:

- no legacy Gemini SDK
- no deprecated Gemini model default

### Phase B. STT Foundation

1. Introduce canonical internal language-code mapping
2. Move STT config and helpers toward V2-compatible semantics
3. Replace `latest_short` defaults with telephony-oriented model selection

Files:

- `services/googleCloud.js`
- `services/sttStreaming.js`
- `services/languageConfig.js`
- `services/languageDetector.js`

Exit:

- no invalid STT locale codes
- no lowercase-region language drift
- no `latest_short` default in the phone path

### Phase C. Dynamic Runtime Stabilization

1. Replace many-language batch racing with constrained first-turn detection
2. Fix post-switch streaming reconnect
3. Keep explicit switch handling as a first-class runtime action

Files:

- `services/twilioStream.js`
- `services/sttStreaming.js`
- `services/languageDetector.js`

Exit:

- dynamic calls stay on streaming STT after switching
- first-turn detection is stable and fast

### Phase D. Analysis And Reliability

1. Replace long-call sync retranscription
2. align analysis language resolution with canonical runtime language state
3. keep durable call-state tracking aligned with the new canonical codes

Files:

- `routes/analysis.js`
- `services/callLanguage.js`
- `routes/twilio.js`

Exit:

- long calls do not fail analysis due to sync STT limits
- analytics are less detached from real call quality

### Phase E. Naturalness On The Current Stack

1. Retune backchannel detection
2. add pause and pacing control
3. add pronunciation controls by locale support
4. improve turn-taking and interruption behavior

Files:

- `services/twilioStream.js`
- `services/ttsStreaming.js`
- `services/googleCloud.js`
- `tests/unit.voice-engine.test.mjs`

Exit:

- lower dead air
- fewer robotic interruptions
- cleaner pronunciation in core banking phrases

## Current Execution State

- Phase A is implemented and validated:
  - `@google/genai`
  - `gemini-2.5-flash`
  - green unit + contract tests
- Phase B is materially underway:
  - canonical language-code handling is live in the code
  - phone-turn STT defaults are telephony-first
  - dynamic first-turn detection now uses a separate short-utterance model list
- Phase C has started with the highest-risk bug first:
  - the stale-close race in `StreamingSTT` was fixed so old stream shutdown
    events cannot null out the new stream after a language switch
  - reconnect readiness is now surfaced back to the runtime
- Phase D is partially addressed:
  - long-call analysis now has a guard against treating overlong recordings as
    normal sync-STT work
- The next gate is live validation, not another architecture decision:
  - one dynamic Hindi-first call
  - one explicit switch-to-English call
  - one interruption/barge-in call

## Success Criteria

We stay on this stack choice until the cascaded engine reaches a clean,
repeatable benchmark on:

- greeting latency
- first reply latency
- switch reliability
- multilingual correctness
- interruption quality
- pronunciation quality

Only after that do we revisit larger moves like Gemini Live or a transport
rewrite.

## Sources

- Gemini models:
  https://ai.google.dev/gemini-api/docs/models
- Gemini SDK migration:
  https://ai.google.dev/gemini-api/docs/migrate
- Gemini Live capabilities:
  https://ai.google.dev/gemini-api/docs/live-api/capabilities
- STT V2 supported languages:
  https://docs.cloud.google.com/speech-to-text/docs/speech-to-text-supported-languages
- STT V2 automatic language detection:
  https://docs.cloud.google.com/speech-to-text/docs/multiple-languages
- Chirp 3: HD voices:
  https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd
- Twilio Media Streams:
  https://www.twilio.com/docs/voice/media-streams/websocket-messages
- Twilio core latency guide:
  https://www.twilio.com/en-us/blog/developers/best-practices/guide-core-latency-ai-voice-agents
- Twilio ConversationRelay best practices:
  https://www.twilio.com/docs/voice/conversationrelay/best-practices
