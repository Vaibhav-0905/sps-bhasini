# Engine Task Board

Date: 2026-03-27

This board turns the voice-engine roadmap into executable work.

Constraints:

- Do not break the current REST contract.
- Keep endpoint paths, methods, and response shapes stable.
- Focus on internal engine improvements only.
- Optimize for dynamic multilingual calls with sparse context:
  - `agentId`
  - `name`
  - `phone`
  - `language=dynamic`
  - optional `company`

## Execution Order

1. T0 Contract Alignment
2. T1 Dynamic-Default Runtime
3. T2 First-Turn Language Handling
4. T3 Switch Reliability
5. T4 Turn-Taking and Barge-In
6. T5 First-Audio Latency
7. T6 Naturalness Layer
8. T7 Pronunciation and Phonetics
9. T8 Observability and Traceability
10. T9 Reliability and State Durability
11. T10 Evaluation and QA

## Current Status

- T0: implemented
- T1: implemented
- T2: implemented foundation, but live switch-path failures remain
- T3: implemented foundation, but live switch-path failures remain
- S6: Phase A Gemini migration implemented; STT alignment still pending
- T8: implemented foundation
- T9: implemented foundation
- T4-T7: paused behind multilingual stability fixes
- T10: started through contract and unit coverage, but not yet a full eval system

## Immediate Stabilization Block

These items now sit ahead of T4-T7 because the latest live benchmark exposed
core runtime failures in the dynamic path.

### S1. Fix Invalid Dynamic STT Language Batches

- Why:
  Dynamic STT requests are failing with `Bad language code`, which poisons
  detection quality and adds latency.
- Files:
  - `services/languageConfig.js`
  - `services/languageDetector.js`
  - `services/sttStreaming.js`
- Risk:
  High. Bad filtering can reduce multilingual coverage if done carelessly.
- Validation:
  - no `Bad language code` errors during dynamic calls
  - dynamic detection still covers the intended supported languages

### S2. Fix Streaming STT Reconnect After Language Switch

- Why:
  The live call switched from Hindi to English, then the stream dropped and the
  engine fell back to sync STT for the rest of the call.
- Files:
  - `services/sttStreaming.js`
  - `services/twilioStream.js`
  - `services/languageDetector.js`
- Risk:
  High. This is in the hot path for every multilingual switch.
- Validation:
  - explicit switch requests keep streaming STT alive
  - post-switch turns still show `streaming-stt` in trace output

### S3. Canonicalize Language Codes End-To-End

- Why:
  Mixed forms such as `en-IN` and `en-in` can break provider config and make
  runtime state drift hard to reason about.
- Files:
  - `services/languageConfig.js`
  - `services/languageDetector.js`
  - `services/twilioStream.js`
  - `services/googleCloud.js`
- Risk:
  Medium. Poor normalization can silently misroute TTS/STT requests.
- Validation:
  - every stored and active language code stays canonical
  - no lowercase-region codes appear in traces or saved call logs

### S4. Replace Long-Call Sync Analysis Retranscription

- Why:
  Sync recognize fails on longer recordings, and the current fallback can still
  produce over-optimistic analytics from degraded call text.
- Files:
  - `routes/analysis.js`
  - `services/callLanguage.js`
- Risk:
  Medium. Analysis behavior can change across existing UAT call logs.
- Validation:
  - long calls do not hit sync-length errors
  - analysis output better matches the real call outcome

### S5. Retune Backchannel Detection

- Why:
  The latest live trace treated `Hello.` as a backchannel, which is too
  aggressive for this call style.
- Files:
  - `services/twilioStream.js`
  - `tests/unit.voice-engine.test.mjs`
- Risk:
  Medium. Overcorrection can lose useful short-acknowledgement behavior.
- Validation:
  - greetings are not classified as backchannels
  - real acknowledgements like `haan`, `hmm`, and `okay` still work

### S6. Align The Stack With Current Supported Models And SDKs

- Why:
  The code still uses deprecated or legacy pieces in core paths, especially the
  Gemini SDK/model selection and STT V1 defaults.
- Files:
  - `package.json`
  - `services/voiceAgent.js`
  - `services/googleCloud.js`
  - `services/sttStreaming.js`
  - `services/languageConfig.js`
- Risk:
  High. Provider migrations can change latency, response shape, or error modes.
- Validation:
  - Gemini no longer runs on deprecated `gemini-2.0-flash`
  - Gemini no longer uses the legacy `@google/generative-ai` SDK
  - STT configuration matches current Google Cloud model and locale guidance
  - multilingual behavior remains intact after the migration
- Progress:
  - Phase A complete:
    - `@google/genai@^1.46.0`
    - default model moved to `gemini-2.5-flash`
    - wrapper migrated to `models.generateContent` /
      `models.generateContentStream`
    - unit and contract validation clean
  - Remaining:
    - STT V2-compatible telephony alignment
    - canonical locale cleanup for STT paths

## P0 Must-Fix

### T0. Make `company` Optional In Practice

- Why:
  Real frontend may omit `company`. The backend currently hard-requires it and can reject real requests.
- Files:
  - `routes/twilio.js`
  - `tests/contract.test.mjs`
- Risk:
  Low. Main risk is accidentally changing validation behavior in a way the frontend depends on.
- Validation:
  - `POST /api/twilio/initiate` succeeds with and without `company`
  - no change to response shape
  - contract suite still passes

### T1. Make Dynamic The Real Default Showcase Path

- Why:
  Dynamic multilingual is the product promise, but current showcase agents are still pinned to fixed languages.
- Files:
  - `data/agents.json`
  - `services/twilioStream.js`
  - `services/languageConfig.js`
- Risk:
  Medium. Existing demos may sound different immediately.
- Validation:
  - showcase agents can be initiated with `language=dynamic`
  - greeting and first user reply work across Hindi and English without manual agent edits
  - no REST contract changes

### T2. Fix First-Turn Language Handling

- Why:
  Dynamic mode currently bootstraps to English. That creates a bad first impression and can poison the first reply.
- Files:
  - `services/twilioStream.js`
  - `services/languageDetector.js`
  - `services/sttStreaming.js`
- Risk:
  High. Over-aggressive first-turn switching can cause thrash or wrong-language responses.
- Validation:
  - first substantive reply matches the caller's language in live tests
  - no English-biased first-turn failure for Hindi-first calls
  - switch timing is logged

### T3. Make Mid-Call Switching Reliable

- Why:
  Current switching depends too much on the LLM emitting `[SWITCH_LANG:xx-IN]`. That already failed in live UAT.
- Files:
  - `services/languageDetector.js`
  - `services/twilioStream.js`
  - `services/voiceAgent.js`
- Risk:
  High. Bad switch logic can create flip-flopping or broken TTS/STT state.
- Validation:
  - explicit switch requests work in both directions
  - no refusal-style responses for valid switch requests
  - STT/TTS switch events stay aligned with active language

## P1 Quality

### T4. Upgrade Turn-Taking And Barge-In

- Why:
  Phone calls feel robotic when interruption handling is based mostly on silence windows and coarse RMS gating.
- Files:
  - `services/twilioStream.js`
  - `services/sttStreaming.js`
  - `services/languageDetector.js`
- Risk:
  High. Bad endpointing changes can hurt every call.
- Validation:
  - cleaner interruption handling in live calls
  - fewer false interruptions on backchannels like "haan", "hmm", "right", "okay"
  - improved barge-in timing metrics

### T5. Reduce Greeting And First-Reply Time-To-First-Audio

- Why:
  Users judge quality by when they first hear speech, not when the backend says the turn completed.
- Files:
  - `services/twilioStream.js`
  - `services/ttsStreaming.js`
  - `services/googleCloud.js`
  - `services/voiceAgent.js`
- Risk:
  Medium. Aggressive optimization can create partial or cut-off audio.
- Validation:
  - greeting audio starts measurably faster than current baseline
  - first reply audio starts faster than current baseline
  - no increase in broken or truncated playback

### T6. Improve Conversational Naturalness

- Why:
  The current system is too constrained in ways that protect compliance but flatten human rhythm.
- Files:
  - `services/twilioStream.js`
  - `services/voiceAgent.js`
  - `data/agents.json`
- Risk:
  Medium to high. Naturalness changes can drift into compliance or repetition regressions.
- Validation:
  - replies sound less scripted in listening tests
  - lower repetition rate
  - no increase in policy-breaking outputs

### T7. Add Pronunciation And Phonetic Controls

- Why:
  Naturalness collapses if names, rupee amounts, bank terms, and code-mixed words sound wrong.
- Files:
  - `services/googleCloud.js`
  - `services/twilioStream.js`
  - `services/languageConfig.js`
- Risk:
  Medium. Text normalization can damage semantics if it is too aggressive.
- Validation:
  - correct pronunciation on a golden test set
  - improved rendering of names, dates, rupee amounts, and mixed-language phrases
  - no regressions in TTS stability

## P2 Hardening

### T8. Build A Unified Call Timeline

- Why:
  We cannot make this A+ without seeing telephony, STT, LLM, TTS, switch events, and fallbacks in one trace.
- Files:
  - `services/twilioStream.js`
  - `routes/twilio.js`
  - `routes/analysis.js`
- Risk:
  Low to medium. Main risk is noisy logs instead of useful logs.
- Validation:
  - one call log contains all core timing and language-switch events
  - debugging a bad call no longer requires piecing together multiple places manually

### T9. Harden Reliability And State Durability

- Why:
  A polished demo engine still fails in production if active call state disappears, fallbacks switch to English, or callbacks stall on large recordings.
- Files:
  - `routes/twilio.js`
  - `services/twilioStream.js`
  - `services/voiceAgent.js`
  - `routes/analysis.js`
- Risk:
  Medium. State and retry changes can create subtle edge cases.
- Validation:
  - localized fallbacks stay in active language
  - active call tracking survives more failure cases
  - callback and analysis behavior remains stable after longer calls

### T10. Build An Evaluation System

- Why:
  The engine cannot be tuned by vibe alone. We need release gates.
- Files:
  - `tests/`
  - `ENGINE_WORKLOG.md`
  - `VOICE_ENGINE_RESEARCH.md`
  - new eval fixtures under `data/` or `tests/fixtures/`
- Risk:
  Low. Main risk is building a weak eval that does not reflect real call quality.
- Validation:
  - golden multilingual calls exist
  - latency budgets are tracked
  - pronunciation, switch accuracy, interruption quality, and naturalness all have repeatable checks

## Working Rules

- Every task must preserve the REST contract.
- Every task should add or improve validation.
- Every task should update persistent documentation:
  - `ENGINE_WORKLOG.md`
  - `VOICE_ENGINE_RESEARCH.md`
  - `LATEST_STACK_DECISION.md`
  - this task board when priorities or scope change

## Current Recommendation

Start with:

1. S1
2. S2
3. S3
4. S4
5. S5
6. S6

Those five restore the dynamic multilingual path. After that, T4-T7 become
meaningful again.

## Current Progress

- Completed:
  - T0 contract alignment for optional `company`
  - Gemini SDK/model migration to `@google/genai` + `gemini-2.5-flash`
  - core language-code canonicalization work
  - dynamic-first agent internal config rollout
- Completed in the latest implementation pass:
  - split dynamic first-turn detection onto a separate short-utterance STT
    model list
  - fixed the stale-close race in `StreamingSTT` that could kill streaming STT
    after a language switch
  - retuned backchannel detection so `hello` does not get collapsed into a
    brief-acknowledgement path
  - added a long-call sync retranscription guard for analysis
- Still requires live validation:
  - whether the new dynamic STT model split removes the `Bad language code`
    behavior seen on the benchmark call
  - whether the STT switch path now stays on streaming mode after an explicit
    language switch
  - whether first substantive reply latency improves after the stabilization
    work
  - whether the new shared speech-surface layer improves multilingual spoken
    naturalness without hurting latency

## Latest Progress Update

- Completed in the latest pass:
  - Unicode-safe multilingual duplicate suppression
  - per-turn dedupe gating so first-sentence audio is never muted by an old
    duplicate
  - LLM switch-signal validation using explicit-request or dominant-script
    evidence
  - adaptive live style hints for mixed-script / Romanized user speech
  - first-business-turn continuation hint to suppress re-greetings
  - telephony-first dynamic STT default model chain
  - early clause flush support in streaming Gemini assembly
  - unit-suite expansion plus package-script widening so the new tests run by
    default

- Moved forward materially:
  - S2 switch-policy hardening
  - S3 first-turn / re-greeting cleanup
  - S5 latency reduction
  - T6 naturalness via adaptive style

- Still needs live validation before marking these complete:
  - no false `language_switch_ignored` cases on legitimate user switches
  - lower first-clause latency on real calls
  - simpler Hindi/Hinglish on audio, not just in prompt intent

## Latest Live-Call Blockers

- Highest-priority blocker now:
  idle re-engagement must not fire while the caller is still speaking, while
  strong interim transcripts are arriving, or while a flush/final transcript is
  still pending. This is now the main source of repeated prompts and repeated
  introductions on live calls.

- Immediate must-fix sequence before any more naturalness tuning:
  1. block idle re-engagement during active speech / pending STT finalization
  2. hard-block first-turn re-introduction after the deterministic greeting
  3. make caller style feedback shift the active phrasing style more
     aggressively
  4. penalize bad talk-ratio / repeated-prompt calls in analysis scoring

- Validation focus for the next live benchmark:
  - no unsolicited idle re-engagements while speech is in progress
  - no second introduction after the greeting
  - user complaint about formal speech should trigger simpler phrasing, not a
    generic clarification fallback
  - analysis should not grade an 86% agent-talk call as `A`

## Latest Stabilization Progress

- Completed in the latest pass:
  - idle re-engagement gating against:
    - active user speech
    - pending streaming-STT flush/finalization
    - very recent user speech activity
  - interim-to-transcript promotion fallback when streaming STT stalls after a
    flush
  - short-window duplicate user-transcript suppression for promoted interim vs
    late final STT output
  - first-business-turn intro suppression using overlap with the deterministic
    greeting that was already spoken
  - stronger style-recovery guidance when the user objects to formal or hard to
    follow phrasing
  - analysis-score penalties for repeated prompts and severely lopsided
    talk-ratio calls

- Added validation:
  - unit coverage for:
    - idle delay while speech / flush is active
    - intro suppression on first business turn
    - style-feedback detection
    - bad-call analysis penalties

- Current gate before the next benchmark:
  - rerun one live multilingual call and confirm the state-machine fixes show up
    in logs, not just tests

## Latest Live Validation Outcome

- Confirmed improvement:
  - idle re-engagement behavior improved materially on
    `CAb9260c71aaf1c888625119d3a0d2d09b`
  - the engine sustained multi-turn dialogue without the old unsolicited
    restart pattern
  - analysis scoring is now less misleading (`60/100`, `Grade C`)

- New highest-priority blockers after this run:
  1. S2 dynamic language-switch handling:
     - legitimate user requests to leave Hindi are still logged as
       `language_switch_ignored`
     - spoken output and `activeLanguage` metadata diverge
  2. S3 first-turn continuation:
     - the first business turn still re-introduces the agent after the
       deterministic greeting
  3. T6 conversational realism:
     - user challenge about being robotic triggers a persona-defense loop
       instead of a calm steer-back response
  4. S5 latency:
     - first substantive reply latency regressed sharply on the latest call
  5. S9 streaming reliability:
     - `write after end` still appears during STT flush/reconnect boundaries

- Immediate next execution order:
  1. fix language-switch acceptance and active-language alignment
  2. hard-stop first-turn re-intros
  3. kill persona-defense loops
  4. repair first-reply timing regression and metric inconsistency
  5. remove STT `write after end` noise

## Latest Implementation Progress

- Completed in the current pass:
  1. S2 dynamic language-switch handling:
     - user language-discomfort phrases such as "I don't understand Hindi" now
       qualify for a real language handoff instead of relying only on narrow
       request verbs
  2. S3 first-turn continuation:
     - repeated intro sentences are now stripped before TTS on the first
       business turn so the account question can survive without the extra
       introduction
  3. T6 conversational realism:
     - persona-challenge handling now explicitly steers away from `human vs AI`
       arguments
  4. S5 metrics consistency:
     - first-reply timing markers now stay monotonic
  5. S9 streaming reliability:
     - STT no longer accepts writes once a manual flush has begun

- Added validation in this pass:
  - language-discomfort switch inference
  - first-turn intro stripping
  - persona-challenge detection / guidance
  - STT flush write guard

- Current gate:
  - rerun one live benchmark and verify these fixes on audio and saved logs

## Latest Root Causes Confirmed

- First-turn greeting bug:
  - the current intro-strip logic still preserves the repeated intro when that
    intro is the whole first post-greeting model turn
  - next fix must replace or redirect that turn, not merely strip it

- Weird English numeric/entity speech:
  - `[SWITCH_LANG]` is being honored too late in the streaming path
  - the model can emit English text, but the same turn is still synthesized via
    the previous language TTS session before the switch takes effect
  - next fix must apply turn-language choice before sentence-level streaming TTS

## Current Status After State-Tag Pass

- Done:
  1. reusable global runtime state tags are now present in the stream engine
  2. runtime prompts now receive deterministic call-state tags
  3. first-business-turn retry exists so the engine does not fall back to a
     repeated intro
  4. sentence-level language planning now runs before TTS
  5. grouped numbers / decimals / ending-digits normalization is improved

- Remaining live-audio checks:
  1. verify the first post-greeting turn no longer repeats the intro
  2. verify English numeric/entity speech stays English on the same switched
     turn
  3. verify tags in saved trace match the actual call flow
  4. verify no new latency regression from the single-retry first-business-turn
     path

## Current Status After ASR Turn-Language Pass

- Done:
  1. dynamic calls now start an ASR language probe on each finished speech
     segment
  2. transcript handling can now use that ASR probe to switch language before
     the reply instead of waiting on LLM repair
  3. repeated identity sentences are suppressed more broadly when the user did
     not ask for identity in that same turn
  4. forced language switches now explicitly continue the same business point
     instead of restarting the intro

- Next live-audio checks:
  1. verify English speech can pull the call out of Hindi quickly using ASR
  2. verify the first Hindi business turn no longer restarts with identity intro
  3. verify switch-turn English does not reopen with `I am Rahul...`

## Current Status After Direct-Opening Pass

- Done:
  1. the deterministic first line is now a short direct opening instead of a
     greeting-style opener
  2. the old "continue in whichever language is most comfortable" line is no
     longer part of the active opening path
  3. runtime prompts now frame the first line as an opening already completed,
     not a greeting phase to repeat
  4. optional per-agent `deterministicOpening` overrides are now supported

- Next live-audio checks:
  1. verify the first deterministic line no longer feels like a greeting
  2. verify the first model turn starts straight from business flow
  3. verify no second intro appears after the direct opening

## Current Status After Live Inspection `CA4af6fdbc73b01e470622a3079f9a6ddb`

- Confirmed blockers:
  1. ASR switch path is still not reliable in live audio
  2. latest direct-opening patch was not loaded in the running server process

- Evidence:
  1. explicit English request still ended with `language_switch_ignored`
  2. final agent English reply was still tagged as `hi-IN`
  3. runtime logs still showed the removed greeting text and old
     `Greeting (template)` logging path

- Immediate next checks after restart:
  1. verify the new direct opening is actually live
  2. re-check first turn with no greeting-style line
  3. continue ASR debugging on a process that is definitely running the latest code

## Agent Build Research Status

- New source-of-truth document:
  - `AGENT_WORKFLOW_RESEARCH.md`

- Agent set locked for the next build wave:
  1. debt recovery
  2. credit card sales
  3. kisan agriculture help
  4. ecommerce order support
  5. logistics resolution
  6. B2B SDR cold call
  7. real-estate seller prospecting cold call

- What is now defined for each:
  1. required internal slots
  2. deterministic labels
  3. full workflow
  4. case handling
  5. outcomes
  6. do-not rules

- Recommended implementation order after voice-engine stabilization:
  1. debt recovery
  2. credit card sales
  3. kisan agriculture help
  4. ecommerce order support
  5. logistics resolution
  6. B2B SDR cold call
  7. real-estate seller prospecting cold call

## Production Build Order

- New execution plan:
  - `PRODUCTION_EXECUTION_PLAN.md`

- Immediate order:
  1. stabilize the live voice core
  2. build the evaluation system
  3. formalize reusable agent framework pieces
  4. build `debt-recovery` end to end
  5. build `credit-card-sales` end to end
  6. continue through the remaining researched agents

- Immediate sprint:
  1. deploy the current code correctly
  2. fix ASR language ownership
  3. verify the direct opening in live audio
  4. lock latency budgets
  5. finish deterministic label framework
  6. implement `debt-recovery`

## Agent Platform Status

- Completed in this pass:
  1. internal/public agent split via `services/agentCatalog.js`
  2. hidden runtime metadata store in `data/agent_runtime.json`
  3. prompt-builder integration of runtime workflow blocks
  4. public catalog exposure for:
     - `kisan-agri-help`
     - `logistics-resolution`
     - `b2b-sdr-cold-call`
     - `real-estate-seller-prospecting`
  5. seeded user stores for those agents
  6. dedicated unit + contract coverage for the catalog split

- Still open before the full production goal:
  1. finish live ASR language-ownership stabilization
  2. finish greeting / first-business-turn live consistency
  3. reduce first substantive reply latency
  4. implement each agent workflow on the stabilized voice core

- Current execution order:
  1. stabilize live multilingual voice behavior
  2. lock evaluation and latency budgets
  3. complete `debt-recovery`
  4. complete `credit-card-selling`
  5. complete `kisan-agri-help`
  6. complete `ecommerce-support`
  7. complete `logistics-resolution`
  8. complete `b2b-sdr-cold-call`
  9. complete `real-estate-seller-prospecting`
