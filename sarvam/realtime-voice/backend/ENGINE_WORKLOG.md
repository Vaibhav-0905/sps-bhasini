# Engine Worklog

This file is the persistent engineering log for the realtime voice engine.
It exists so the team can improve latency, quality, and naturalness without
losing context between sessions.

## Non-Negotiables

- The production frontend already depends on the current REST API behavior.
- Treat the route code as the source of truth, not the README or older docs.
- Do not change endpoint paths, HTTP methods, required request fields, or
  response shapes unless the frontend contract is intentionally versioned.
- Keep environment-specific setup local to UAT. Do not commit secrets.

## Frozen External Contract

Current mounted API surface from `server.js`:

- `/api/agents`
- `/api/twilio`
- `/api/analysis`
- `/health`
- `/api-docs`
- WebSocket `/api/twilio/stream`

Current route-level contract from the live code:

- `GET /api/agents`
- `GET /api/agents/:agentId`
- `PUT /api/agents/:agentId`
- `GET /api/agents/:agentId/users`
- `GET /api/agents/:agentId/users/:userId`
- `POST /api/agents/:agentId/users`
- `PUT /api/agents/:agentId/users/:userId`
- `DELETE /api/agents/:agentId/users/:userId`
- `POST /api/twilio/initiate`
- `POST /api/twilio/twiml`
- `POST /api/twilio/status`
- `GET /api/twilio/call-status/:callSid`
- `POST /api/twilio/end`
- `GET /api/twilio/recording/:callSid`
- `GET /api/analysis/types`
- `POST /api/analysis/analyze`
- `GET /api/analysis/calls`
- `GET /api/analysis/calls/:callSid`
- `GET /api/analysis/overview`

## Important Findings

- The README and API docs drift from the running code.
- The live code uses `PUT` for agent and user updates.
- The live `POST /api/twilio/initiate` body now requires only
  `agentId`, `name`, and `phone`. `company` is optional in practice.
- The current docs still describe older request shapes in some places.

## Current UAT Baseline

Date: 2026-03-27

- Google ADC was configured locally through `gcloud`.
- Google project selected for UAT: `amazing-centaur-473205-i4`.
- A separate UAT ngrok tunnel was brought up successfully.
- End-to-end outbound call flow was validated with the `debt-collection` agent.
- The only local runtime config added was `.env`, which remains untracked.

## Internal Hot Path

The quality and latency-sensitive engine path is:

1. `POST /api/twilio/initiate`
2. Twilio hits `POST /api/twilio/twiml`
3. Twilio opens WebSocket `/api/twilio/stream`
4. `services/twilioStream.js` initializes greeting, VAD, STT, TTS, and LLM flow
5. Audio and transcript state is persisted to `data/calls` and `data/recordings`
6. `POST /api/analysis/analyze` is looped back internally after cleanup

This is the main optimization target. Most engine improvements should happen
inside `services/` and other internal logic, not in the REST contract.

## Work Log

### 2026-03-27

- Mapped the actual backend route surface from the live Express code.
- Confirmed doc drift between README/API docs and runtime implementation.
- Validated UAT end-to-end Twilio + Google Cloud + Gemini call flow.
- Added a contract test suite scaffold to lock current API behavior before
  starting deeper engine work.
- Ran `npm run test:contract` and confirmed the current route contract passes
  13/13 checks against a spawned local server.
- Added internal per-call timing capture to the saved call logs so latency work
  can be driven by measured baselines without changing the REST API.
- Captured first instrumented call baseline from
  `data/calls/CA54ca30e919607277ee4b65c628cdb75b.json`.

Baseline metrics from the first instrumented call:

- `startEventMs`: `213`
- `sttReadyMs`: `361`
- `ttsReadyMs`: `750`
- `greetingRequestedMs`: `352`
- `greetingAudioStartMs`: `1627`
- `firstUserTranscriptMs`: `9082`
- `firstReplyRequestedMs`: `9082`
- `firstReplyFirstSentenceMs`: `9968`
- `firstReplyAudioStartMs`: `10176`
- `firstReplyCompleteMs`: `10851`

Derived internal timings:

- Greeting request to first greeting audio: about `1275 ms`
- First transcript to first model sentence: about `886 ms`
- First transcript to first reply audio: about `1094 ms`
- First transcript to reply completion on the backend side: about `1769 ms`

First observed call-quality defect:

- Explicit language switch handling is broken in practice.
- The caller asked to continue in English, but the agent replied that it could
  not switch to English instead of honoring the request.
- This is a priority issue because multilingual switching is a core showcase
  behavior.

Issue audit beyond prompt work:

1. Greeting startup is paying a cold-start penalty before first audio.
   The stream start path kicks off streaming STT/TTS setup without awaiting it,
   then immediately sends the greeting. On the first turn this falls back to the
   synchronous TTS path instead of the lower-latency streaming path, which lines
   up with the measured `1275 ms` gap between greeting request and greeting
   audio start.
2. Ongoing call state is not durable.
   `routes/twilio.js` stores call status and callback metadata only in
   `callStatusMap`, so a server restart drops in-flight call tracking and
   callback URLs until the call log exists on disk.
3. Multilingual failure fallback is English-only.
   If Gemini streaming or non-streaming generation throws, the hardcoded
   fallback reply is English, which will break Hindi and other language calls at
   the exact moment the system is already degraded.
4. Analysis re-transcription assumes a single final language for the whole call.
   The analysis route re-transcribes the mixed WAV using only `record.language`.
   In multilingual calls that final language may not match most of the call, so
   post-call analysis quality can degrade even when the live conversation was
   mostly correct.
5. `POST /api/twilio/initiate` always auto-creates a brand-new user record.
   Repeated calls for the same lead create duplicates and fragment history,
   which will pollute UAT/prod datasets and make personalization less reliable.
6. Callback delivery reads and base64-encodes full recordings inline.
   The terminal Twilio status handler reads the WAV synchronously and sends the
   whole recording in the callback payload, which is a scaling and latency risk
   for longer calls.
7. Observability is still too coarse for multilingual quality debugging.
   Call logs keep only the final call language and plain dialogue text. They do
   not preserve per-turn active language, switch decisions, or STT/TTS fallback
   transitions, which makes high-quality root-cause analysis slower than it
   should be.
- Added `VOICE_ENGINE_RESEARCH.md` to persist the wider dynamic multilingual
  audit and external market scan.
- Added `ENGINE_TASK_BOARD.md` to turn the roadmap into an execution sequence
  with task, why, files, risk, and validation for each work item.
- Implemented T0 contract alignment so `company` is optional without changing
  the endpoint path, method, or response shape.
- Added user reuse by normalized phone in `routes/twilio.js` so repeat calls
  stop fragmenting lead identity into duplicate user rows.
- Added persisted call-status tracking in `routes/twilio.js` so in-flight call
  state survives backend restarts better.
- Migrated shipped agents to internal dynamic-first runtime defaults by storing
  `language: "dynamic"` plus an internal `preferredLanguage` bootstrap hint.
- Hid `preferredLanguage` from `GET /api/agents` and `GET /api/agents/:agentId`
  so the external response contract remains unchanged.
- Updated `services/twilioStream.js` so dynamic calls bootstrap from
  `preferredLanguage`, wait for streaming STT/TTS readiness before greeting,
  and persist per-turn language/source/timestamp metadata plus a unified trace.
- Hardened explicit language switching with runtime detection of direct switch
  requests, forced language-switch augmentation, and traced switch events.
- Localized LLM fallback replies across supported languages in
  `services/voiceAgent.js` instead of falling back to English-only apologies.
- Added shared call-language resolution logic so saved call logs and analysis
  re-transcription prefer the dominant user language rather than the final
  active language alone.
- Filtered `_call_status.json` out of analysis call-log listing so durable
  in-flight tracking does not pollute analytics endpoints.
- Added lightweight backchannel detection so short acknowledgements like
  "haan ji", "yes", or "okay" can be handled with shorter, more natural follow-up.
- Added spoken-form rewrites for business acronyms such as `OTP`, `DOB`, `UPI`,
  `NEFT`, and `EMI` so TTS output sounds cleaner in banking and collections flows.
- Added traced `barge_in` events for future interruption-quality debugging.
- Added unit coverage for language resolution, dynamic switch handling,
  localized fallbacks, and voice helper behavior.
- Re-ran validation and confirmed:
  - `npm run test:unit` passes 15/15
  - `npm run test:contract` passes 14/14
- Ran a second live benchmark call on the updated engine:
  `CA3a01039c11bf11df62b75accb062a195`.
- Confirmed one real improvement:
  - greeting audio start improved from `1627 ms` to `992 ms`
- Confirmed several serious regressions in the live multilingual path:
  - dynamic STT batch requests are failing with `Bad language code`
  - streaming STT dies immediately after the Hindi to English switch
  - language normalization drifts from `en-IN` to `en-in`
  - once STT falls back to sync mode, transcript quality degrades sharply
  - the new backchannel heuristic incorrectly classified `Hello.` as a
    backchannel
  - post-call analysis fell back to raw call-log text and still produced an
    unrealistically positive quality grade
- Compared second benchmark against first benchmark:
  - greeting improved
  - first substantive reply regressed:
    - `firstReplyFirstSentenceMs`: `9968` -> `11246`
    - `firstReplyAudioStartMs`: `10176` -> `11435`
- Audited Google and Twilio docs after the failed call and extracted the
  highest-confidence stabilization path:
  - remove unsupported STT V1 language codes from dynamic batches, especially
    `od-IN`
  - keep language codes canonical as exact BCP-47 forms such as `en-IN`
  - use telephony-oriented Google STT models for Twilio 8 kHz phone audio
  - treat long-call post-analysis transcription as an async/batch problem, not
    sync recognition
  - fix stream-switch handling so an intentional reconnect is not treated as a
    fatal STT failure
- Paused code changes after this benchmark by user request.
- Current state is discussion and stabilization planning only until the next
  implementation pass is approved.
- Re-ran current-state research against the latest official Google and Twilio
  docs to avoid optimizing around already outdated assumptions.
- Confirmed that some critical pieces of the current code are now behind the
  latest platform guidance:
  - the code still uses the legacy Gemini JavaScript SDK
    `@google/generative-ai`
  - the code still defaults to `gemini-2.0-flash`, which the current Gemini
    models page marks as deprecated
  - the code still uses Google Speech-to-Text V1 with `latest_short`, while
    current Google Cloud docs emphasize V2, telephony-oriented models, and a
    stricter language-code contract
- Confirmed that some parts of the stack are still current enough to keep:
  - Twilio Media Streams remains a valid telephony transport for custom audio
    pipelines
  - Google Chirp 3: HD streaming TTS is current and supports `MULAW` output,
    pace control, pause control, and custom pronunciations
- Confirmed important latest constraints that must shape the redesign:
  - Cloud STT V2 automatic language detection is limited to up to three
    language codes and is best for short utterances
  - broad "try many Indian languages at once" detection is not a current best
    practice path
  - Punjabi and Odia locale handling in our code does not line up cleanly with
    newer Google STT naming conventions (`pa-Guru-IN`, `or-IN`)
- Established the latest-state recommendation for this repo:
  - migrate Gemini usage to the GA Google GenAI SDK and move off deprecated
    `gemini-2.0-flash`
  - keep the cascaded telephony architecture for now
  - migrate STT strategy toward V2-compatible telephony models and constrained
    language detection
  - keep Chirp 3: HD TTS, but start using its latest pronunciation and pacing
    controls where available
- Added `LATEST_STACK_DECISION.md` to lock the latest-safe provider and
  architecture choices before the next implementation pass.
- Implemented Phase A of the latest-safe stack migration:
  - replaced legacy `@google/generative-ai` with `@google/genai`
  - upgraded the dependency to the current npm release used in this repo:
    `@google/genai@^1.46.0`
  - changed the default text model from deprecated `gemini-2.0-flash` to
    `gemini-2.5-flash`
  - moved the Gemini wrapper from legacy chat objects to
    `models.generateContent(...)` and `models.generateContentStream(...)`
  - added `VOICE_LLM_THINKING_BUDGET` with a default of `0` to keep the 2.5
    Flash path latency-oriented for voice turns
  - added unit coverage for request building and both sync/streaming Gemini
    wrapper paths using an injected fake GenAI client
- Re-ran validation after the Phase A migration and confirmed:
  - `npm run test:unit` passes 20/20
  - `npm run test:contract` passes 14/14

## Next Priority

- Stabilize the dynamic multilingual pipeline before doing more naturalness work.
- Immediate must-fix block:
  - invalid dynamic STT language batches
  - post-switch streaming STT reconnect path
  - strict language-code normalization
  - long-call analysis transcription strategy
- Then execute the provider-alignment decision in `LATEST_STACK_DECISION.md`:
  - STT V2-compatible telephony alignment
- After stability is restored:
  - T4 turn-taking and barge-in quality
  - T5 greeting and first-reply time-to-first-audio
  - T6 speech naturalness and spoken-form cleanup
  - T7 pronunciation and phonetic controls

## Latest Implementation Update

- Resumed implementation on the latest-safe stack instead of staying in
  planning mode.
- Fixed a regression introduced by the language canonicalization work:
  - unknown non-empty language values now remain invalid instead of silently
    collapsing to the fallback language
  - contract validation for `POST /api/twilio/initiate` is green again
- Completed the Gemini-side provider migration:
  - `@google/genai`
  - `gemini-2.5-flash`
  - latency-oriented thinking budget defaults
- Advanced the STT foundation and dynamic-runtime stabilization work:
  - split dynamic first-utterance detection onto its own short-utterance model
    list instead of sharing the telephony-first phone-turn list
  - kept normal phone recognition telephony-first
  - added canonical app-language to provider-language mapping for STT and TTS
  - removed the stale-stream race in `StreamingSTT` by binding stream events to
    an active stream token
  - added `ready` lifecycle events so reconnects can re-arm streaming mode
  - changed close handling so intentional reconnects are no longer treated as a
    hard fallback event
  - retuned backchannel detection to stop classifying `hello` as a brief
    acknowledgement
- Hardened analysis behavior for long calls:
  - added a sync retranscription guard so recordings beyond the configured sync
    window are no longer treated as normal sync-STT work
- Added unit coverage for the new behavior:
  - canonicalization preserves invalid user input for validation
  - dynamic STT model list defaults to short-utterance latest models
  - stale close events after STT language switch are ignored
  - long-call analysis retranscription guard
  - `hello` is no longer treated as a backchannel
- Latest validation state:
  - `npm run test:unit` passes 27/27
  - `npm run test:contract` passes 14/14
- The next meaningful checkpoint is a fresh live benchmark call on this build.

## Latest Research Update

- Re-ran external research specifically on the "natural across many languages
  without exploding the codebase" problem before making more runtime changes.
- The strongest consistent pattern across official vendor docs and community
  operator reports is:
  - prompt-driven conversational style
  - deterministic speech normalization before TTS
  - pronunciation dictionaries / phoneme overrides
  - dedicated turn-taking logic
  - minimal per-language hardcoded logic
- This validates the direction for this repo:
  - do not build massive handcrafted per-language conversation rules
  - do build one shared speech-surface layer with data-driven locale profiles
  - keep the hot path to one LLM pass plus one TTS pass
- Persistent details and sources are captured in `VOICE_ENGINE_RESEARCH.md`.

## Latest Social Research Update

- Re-ran the research pass specifically on social/community channels and public
  issue trackers, not just official docs.
- The cross-source result is strong and consistent:
  - production teams struggle most with code-switching, pronunciation, and
    interruption timing
  - strong systems use prompt-driven style plus a speech-normalization layer
    plus pronunciation dictionaries
  - they do not rely on giant handcrafted per-language conversation logic
- Added the details and source links to `VOICE_ENGINE_RESEARCH.md`.

## Latest Speech-Surface Update

- Implemented the first shared speech-surface layer in
  `services/speechSurface.js`.
- Kept the design generic and data-driven instead of adding per-language
  conversation code:
  - locale profiles define spoken-style hints and currency-unit rendering
  - one shared normalizer handles:
    - `Rs` / `INR` / `₹`
    - percentages
    - OTP / EMI / UPI / CVV / PIN / KYC / IVR / SMS
    - contextual digit spacing for OTP / PIN / CVV / phone/account/card numbers
- Wired the speech-surface layer into the live voice path through
  `optimizeForVoice(...)`, with the active language passed explicitly on every
  agent TTS path.
- Tightened prompt/style guidance so the model is told to:
  - prefer everyday spoken wording over textbook phrasing
  - use natural code-mixing where appropriate
  - phrase money, abbreviations, IDs, and symbols in spoken form
- Added unit coverage for the new layer:
  - locale-friendly currency rewriting
  - contextual digit spacing
  - generic spoken-style instruction
  - rupee shorthand cleanup in `optimizeForVoice(...)`
- Latest validation state after the speech-surface changes:
  - `npm run test:unit` passes 32/32
  - `npm run test:contract` passes 14/14

## Latest Dynamic-Naturalness And Latency Pass

- Kept the implementation data-driven instead of adding new language-specific
  call logic.
- Stabilized duplicate suppression for multilingual speech:
  - switched dedupe normalization to Unicode-aware text cleanup
  - stopped letting old-turn duplicate checks mute the first spoken sentence of
    a new agent turn
- Hardened dynamic language switching:
  - LLM `[SWITCH_LANG]` signals are now honored only when backed by either:
    - an explicit user switch request, or
    - a strong script-level language signal from the user utterance
  - this directly targets the false positive `ta-IN -> en-IN` style flips seen
    in the live benchmark
- Improved naturalness without per-language branching:
  - added adaptive speech-style hints derived from recent user turns
  - if the caller is using mixed-script or Romanized phrasing, the runtime now
    tells the model to keep wording simpler and more code-mixed
  - added a first-business-turn runtime hint so the model stops re-greeting
    after the deterministic welcome
- Reduced hot-path latency pressure:
  - cut the dynamic detection wait budget to a short env-driven window and only
    use it when the call is still on the English default bootstrap path
  - added early clause flushing in Gemini stream assembly so long first clauses
    can start TTS before final punctuation arrives
  - introduced a smaller runtime system prompt path for live turns to reduce
    prompt bloat
- Cleaned up dynamic STT defaults:
  - moved the dynamic detection model default from `latest_short` to a
    telephony-first fallback chain:
    - `telephony_short`
    - `telephony`
    - `default`
  - this removes the unsupported-model warning path seen in the benchmark logs
- Added durable automated coverage:
  - new low-latency / naturalness unit suite:
    - `tests/unit.voice-latency-naturalness.test.mjs`
  - updated `package.json` so `npm run test:unit` and `npm run test` now run
    both unit suites
- Latest validation state after this pass:
  - `npm run test:unit` passes 39/39
  - `npm run test:contract` passes 14/14
  - `npm run test` passes 53/53
- Next checkpoint:
  - run a fresh live multilingual benchmark and verify:
    - no silent duplicate-skip turns
    - no unsupported dynamic STT model warning
    - fewer false language flips
    - lower first-audio / first-clause latency

## Latest Live Benchmark Review

- Reviewed live call `CAdf68205ada0e9ad0e347fa47ae4c7985` with no code changes in this
  step.
- What improved:
  - no post-switch collapse into sync STT
  - no unsupported dynamic STT model warning in the latest run
  - first reply latency improved versus the prior benchmark, but only modestly:
    - `firstReplyFirstSentenceMs`: `12869` -> `11423`
    - `firstReplyAudioStartMs`: `13054` -> `11612`
- What regressed or remains broken:
  - idle re-engagement fired while the caller was still actively speaking /
    while STT only had interim speech, causing an unsolicited extra intro and
    later a repeated privacy prompt
  - first-turn re-greeting is still happening after the deterministic greeting
  - Hindi phrasing remains too formal in key debt-collection turns
  - the agent failed to recover when the caller explicitly complained about the
    overly formal Hindi
  - post-call analysis still overrates obviously poor calls
- Current interpretation:
  - the latest bad call felt worse mainly because of state-machine behavior,
    not because latency alone regressed
  - the next fix order should be:
    1. idle-timer gating during interim speech / pending STT flush
    2. hard suppression of any post-greeting re-introduction on the first live
       business turn
    3. stronger style adaptation when the user pushes back on formal language
    4. stricter bad-call scoring in analysis

## Latest Stabilization Pass

- Implemented the first control-loop stabilization pass after the bad live call.
- Runtime fixes in `services/twilioStream.js`:
  - idle re-engagement now defers while any of these are true:
    - live user speech is active
    - a streaming-STT flush is still pending
    - there was very recent user speech activity
  - streaming interim text is now tracked explicitly and can be promoted into a
    transcript if Google never returns a final result after flush
  - duplicate user transcripts are ignored in a short time window so promoted
    interim text and later final text do not double-trigger
  - first business turn can now suppress intro-like repetition based on overlap
    with the deterministic greeting that was already spoken
  - stored model history now prefers the actual spoken turn text rather than the
    raw unsuppressed LLM output when sentence-level suppression happens
- Style recovery improvements:
  - strengthened runtime and model instructions so that if a caller says the
    wording is too formal / difficult / translated, the agent should simplify
    immediately instead of defaulting to a generic clarification
  - added a generic style-feedback signal detector to strengthen live style
    adaptation without adding per-language conversation branches
- Post-call analysis fixes in `routes/analysis.js`:
  - agent scoring now penalizes:
    - repeated near-duplicate prompts
    - severely lopsided talk ratio
  - this is intended to stop obviously poor calls from landing in `Grade A`
- Validation state after this pass:
  - `npm run test:unit` passes 43/43
  - `npm run test:contract` passes 14/14
- Next checkpoint:
  - one fresh live benchmark to verify:
    - no idle prompt while user speech is active or flush is pending
    - no second intro after the greeting
    - simpler recovery when the caller complains about formal language
    - lower trust in bad-call analysis scoring

## Latest Live Benchmark Review

- Reviewed live call `CAb9260c71aaf1c888625119d3a0d2d09b` with no code changes in
  this step.
- Clear improvement:
  - the previous idle re-engagement loop appears fixed
  - the call sustained real back-and-forth turns without the agent restarting
    itself while the caller was still mid-speech
  - promoted interim STT now shows up in the live transcript path and behaved
    as intended
  - post-call analysis is no longer overrating the run as `A`; this call now
    lands at `60/100`, `Grade C`
- Still broken:
  - the first post-greeting business turn still re-introduces the agent instead
    of continuing from the deterministic greeting
  - the engine repeatedly ignores legitimate user pushback against Hindi and
    keeps `activeLanguage=hi-IN` even when the caller clearly asks for English
    or says they do not understand Hindi
  - once challenged about being robotic, the agent falls into an English
    persona-defense loop (`I am a human agent, not an AI`) instead of steering
    back to the task
  - first substantive reply latency regressed sharply in this run:
    - `firstReplyFirstSentenceMs`: `11423` -> `17405`
    - `firstReplyAudioStartMs`: `11612` -> `17597`
  - the saved performance block is internally inconsistent because
    `firstReplyCompleteMs` (`11765`) is earlier than
    `firstReplyFirstSentenceMs` (`17405`)
  - STT still logs repeated `write after end` errors at flush boundaries
- Current interpretation:
  - the stabilization pass fixed the idle-loop class of bug
  - the next dominant blockers are now:
    1. language-switch acceptance / active-language alignment
    2. hard suppression of post-greeting re-intros on the first business turn
    3. persona-defense loop prevention when the user challenges the agent
    4. first-reply latency on the hot path
    5. `write after end` cleanup in streaming STT

## Latest Research Follow-up

- Reviewed the latest amount / currency issue against external docs and forum
  signals before making more changes.
- Confirmed locally that `pandrah hazar` is not hardcoded as a literal in the
  repo; the shared speech-surface layer only rewrites currency markers such as
  `Rs`, `INR`, and `₹` into locale currency units.
- External guidance from Retell, Vapi, Sarvam, and ElevenLabs still supports a
  normalization stage before TTS, but the spoken amount form must follow the
  actual turn language rather than a stale session language.
- Updated diagnosis:
  - the weird amount delivery is mostly a stale-language-state problem, not a
    need for more hardcoded amount rules

## Latest Runtime Fix Pass

- Implemented the next hot-path fix set with no REST contract changes.
- `services/twilioStream.js`:
  - broadened switch-request detection so calls like "I don't understand Hindi"
    can trigger an English handoff instead of being ignored
  - added persona-challenge detection and steering instructions so the agent
    should stop arguing `human vs AI`
  - strengthened first-business-turn intro cleanup by stripping repeated intro
    sentences before TTS while preserving the real business question
  - tightened first-reply metrics so `firstReplyFirstSentenceMs` cannot lag
    behind or contradict audio-start / completion timing
- `services/sttStreaming.js`:
  - blocked `sendAudio` writes after a manual flush has started to reduce
    `write after end` noise
- `services/voiceAgent.js`:
  - added an explicit anti-persona-defense instruction in the core language
    guidance
- Tests updated:
  - inferred English handoff from language-discomfort feedback
  - intro stripping on the first business turn
  - persona-challenge handling guidance
  - STT flush no-write guard
- Validation state after this pass:
  - `npm run test:unit` passes 47/47
  - `npm run test:contract` passes 14/14
- Pending live verification:
  - user rejection of Hindi should now move the turn into English cleanly
  - first business turn should keep the question but lose the repeated intro
  - persona challenges should no longer produce `I am a human agent`
  - first-reply metrics should remain monotonic in the saved call log

## Latest Live Call Root Cause Review

- Reviewed live call `CAc0665513cf96df2189892b711aa2d9bf` with no code changes in
  this step.
- Root cause of the repeated greeting:
  - the first post-greeting model turn was only an intro sentence with no
    surviving business content
  - our intro-stripper currently falls back to the original text when removing
    the intro would leave the turn empty, so the repeated intro still gets
    spoken
- Root cause of the weird English amount delivery:
  - the model did emit English after the user rejected Hindi
  - but the streaming pipeline only applies `[SWITCH_LANG:en-IN]` after the
    full streamed response is assembled
  - that means the English sentence is still synthesized through the old
    Hindi-language TTS path on that same turn
  - so entity speech such as `2,500 rupees` can still sound Hindi-shaped even
    though the text is English
- Supporting symptom:
  - the call log still records top-level `language: hi-IN` and repeated
    `language_switch_ignored` traces, which shows the turn-language state is
    still lagging behind the spoken content

## Latest External Research Follow-up

- Reviewed current platform docs for the repeated-greeting problem before
  making another patch.
- Strong external pattern:
  - opening greeting is handled as a separate conversation phase
  - interruptions and first-turn continuation are state-managed locally
  - prompt-only `do not greet again` guidance is not treated as sufficient
- Updated conclusion:
  - our current intro-stripper fallback is too weak because it still allows a
    pure re-introduction turn to survive
  - the next fix should be explicit phase/state enforcement, not another prompt
    tweak

## Latest State-Tag And Spoken-Entity Pass

- Implemented a reusable deterministic state-tag layer in the live stream
  runtime instead of adding more ad-hoc booleans.
- Current global runtime tags now include:
  - `dynamic_language_mode`
  - `greeting_done`
  - `first_business_turn_pending`
  - `first_business_turn_done`
  - `language_switch_requested`
  - `language_switch_applied`
  - `style_feedback_seen`
  - `persona_challenge_seen`
- The runtime now:
  - records state tags into trace events and turn metadata
  - feeds deterministic tags into the runtime prompt as authoritative state
  - supports agent-level deterministic labels through `agent.deterministicLabels`
    without changing the public API
- Greeting / first-business-turn fix in this pass:
  - greeting completion now sets `greeting_done` and
    `first_business_turn_pending`
  - the first business turn no longer falls back to a repeated intro when the
    stripped result is empty
  - if the first business turn collapses to nothing, the backend does a single
    constrained retry for the next business step instead of speaking the intro
    again
- Turn-language ownership fix in this pass:
  - sentence-level speech planning now resolves `[SWITCH_LANG]` before TTS
  - that means the same turn can now be synthesized with the correct language
    instead of waiting until the full response finishes
  - model-turn metadata now stores the language actually spoken for that turn,
    plus a `languages` list when a turn spans more than one spoken language
- Spoken-entity normalization fix in this pass:
  - grouped numbers such as `2,500` are normalized before TTS
  - decimals such as `12.5` are normalized into a spoken form
  - contextual numeric patterns such as `card ending 9034` are normalized
    generically without adding language-specific conversation logic
- Validation after this pass:
  - `npm run test:unit` -> `52/52`
  - `npm run test:contract` -> `14/14`

## Latest ASR Turn-Language Pass

- Reviewed live call `CA2da69a4c0ce614549a5e9727b4000df8`.
- Confirmed two remaining runtime failures:
  - first business turn still repeated the identity intro in Hindi
  - when the caller spoke English while the active stream stayed on Hindi, the
    streaming transcript came back as Hindi-script approximations of English,
    so the runtime did not switch early enough
- Implemented a transcript-stage ASR language probe off the just-finished
  utterance audio:
  - dynamic calls now capture each speech segment's PCM locally
  - when a speech segment ends, the backend starts a parallel dynamic STT probe
    on that utterance
  - before responding, the backend can use that ASR probe to:
    - replace a poor active-language transcript with a cleaner transcript
    - switch the active language before the next reply
  - this keeps the switch decision tied to ASR evidence instead of waiting on
    the LLM to fix a stale stream language
- Tightened repeated identity suppression:
  - the engine now suppresses identity-style restarts more broadly when the
    caller did not ask for identity in that same turn
  - forced language-switch instructions now explicitly say to continue the same
    business point instead of restarting with name/company
- Added tests for:
  - discomfort phrasing detection
  - repeated identity suppression
- Validation after this pass:
  - `npm run test:unit` -> `54/54`
  - `npm run test:contract` -> `14/14`

## Latest Direct-Opening Pass

- User feedback was correct: the engine still had a dedicated greeting-style
  opening, and dynamic mode still carried the old
  "continue in whichever language is most comfortable" sentence.
- Changed the deterministic first line to a short direct opening instead of a
  greeting:
  - no hello / namaste / how-are-you style opener in the default first line
  - no comfort-language sentence in the default first line
  - runtime now supports optional per-agent `deterministicOpening` overrides
    without changing the REST contract
- Tightened runtime instructions so the model treats the first line as an
  opening already completed:
  - "opening line already happened" replaces "greeting already happened"
  - first live model turn is explicitly told not to restart with hello, hi,
    namaste, or small talk
- Updated unit coverage for the new opener behavior.
- Validation after this pass:
  - `npm run test:unit` -> `54/54`
  - `npm run test:contract` -> `14/14`

## Latest Live Inspection: ASR Still Pinned, New Opening Not Deployed

- Reviewed live call `CA4af6fdbc73b01e470622a3079f9a6ddb`.
- Two separate findings:
  1. ASR-driven switching is still not fixed in the live path.
  2. The latest direct-opening patch was not active in the running backend for
     this call.
- What the call showed:
  - saved call log still has top-level `language: hi-IN`
  - user English request was transcribed as Hindi-script approximations:
    `ई कैन यू टॉक इन इंग्लिश प्लीज?`
  - runtime logged `language_switch_ignored` instead of actually switching the
    active call language
  - final English agent reply was still stored as `language: hi-IN`
- Why the opening patch clearly was not deployed for this call:
  - live server log still prints `Greeting (template)` instead of the new
    `Opening (template)` log message
  - live server log still speaks the removed sentence about continuing in
    whatever language is comfortable
- Net:
  - latest code on disk is ahead of the process that handled this call
  - before any new behavioral judgment on the opening path, the backend must be
    restarted on the patched code
  - independent of that, ASR switching still needs a real fix because the live
    path stayed pinned to Hindi

## Agent Workflow Research Pass

- Added a new persistent build spec at `AGENT_WORKFLOW_RESEARCH.md`.
- This pass covers seven agents end to end:
  - debt recovery
  - credit card sales
  - kisan agriculture help
  - ecommerce order support
  - logistics resolution
  - B2B SDR cold call
  - real-estate seller prospecting cold call
- Each agent now has:
  - objective
  - required internal data
  - deterministic labels
  - end-to-end workflow
  - case map
  - outcomes
  - hard do-not rules
- The two extra cold-call agents were added intentionally as distinct outbound
  archetypes, not cosmetic variants:
  - one B2B meeting-setting workflow
  - one consumer real-estate prospecting workflow
- This document should be the source of truth before prompt tuning or agent
  implementation changes are made.

## Production Execution Plan Pass

- Added `PRODUCTION_EXECUTION_PLAN.md` as the top-level build order for taking
  the repo from current UAT state to production-grade multi-agent deployment.
- The plan is split into:
  - stabilization
  - voice-core hardening
  - evaluation
  - agent platform
  - agent implementation order
  - ops / security / rollout
- Immediate priority remains:
  1. stabilize the live engine
  2. build the eval system
  3. implement `debt-recovery` end to end on the stabilized platform

## Agent Catalog Integration Pass

- Added a runtime/public split for agents:
  - public catalog remains in `data/agents.json`
  - internal runtime metadata now lives in `data/agent_runtime.json`
  - merge logic lives in `services/agentCatalog.js`
- Routes now read merged runtime agents internally while still hiding runtime-only
  metadata from the public REST contract.
- `buildSystemPrompt(...)` and `buildRuntimeSystemPrompt(...)` now inject the
  internal workflow block from the runtime catalog, so researched workflow
  steps, branches, outcomes, escalation rules, and guardrails actually reach
  the model.
- Added the researched public agents end to end:
  1. `kisan-agri-help`
  2. `logistics-resolution`
  3. `b2b-sdr-cold-call`
  4. `real-estate-seller-prospecting`
- Added seeded user stores for those new agents in `data/users/`.
- Added backend-local `.gitignore` so `.env` and temporary server logs do not
  pollute the branch.

## Verification Status

- Added dedicated agent-catalog unit coverage in:
  - `tests/unit.agent-catalog.test.mjs`
- Expanded contract coverage so `/api/agents` confirms the new researched
  agents are present while runtime-only fields stay hidden.
- Current test status:
  - `npm run test:unit` -> pass
  - `npm run test:contract` -> pass
  - `npm run test` -> pass

## Current Branch State

- The branch is now pushable from a code/test perspective.
- Live call validation is intentionally paused because the user asked not to
  place more calls until the remaining engine work is complete.
- Remaining major work is still voice-engine stabilization:
  1. ASR-driven language ownership in live calls
  2. greeting / first-business-turn consistency in live audio
  3. latency reduction on first substantive reply
  4. production-grade agent-by-agent rollout on the stabilized engine
