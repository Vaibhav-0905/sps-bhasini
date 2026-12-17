# Voice Engine Research

Date: 2026-03-27

This document captures two things:

1. What the current backend is actually doing in the dynamic multilingual path.
2. What strong voice-agent platforms and frameworks in the market are optimizing for today.

It exists so engine work stays grounded in both code reality and external benchmarks.

## Current Product Contract

The live backend contract for starting a call is still:

- `POST /api/twilio/initiate`
- Request body fields currently handled by runtime code:
  - `agentId`
  - `name`
  - `phone`
  - `company`
  - `language`
  - `callbackUrl`

Important implication:

- The prompt can only use customer context that survives `createUserFromDetails(...)`.
- Today that path maps `name`, `phone`, and `company` into the agent user schema and defaults the rest.
- If production frontend has richer customer context, that data is not represented in this repo's current initiate contract.
- `company` is now optional in runtime validation, which matches the real frontend uncertainty more closely.

## What Reaches The Prompt Today

`buildSystemPrompt(...)` appends all persisted user fields into the prompt as `Customer Context`.

That means the prompt quality ceiling is currently limited by:

- what `POST /api/twilio/initiate` accepts
- what `createUserFromDetails(...)` keeps
- what the agent schema can represent

This is important for naturalness. Real calls sound more human when the agent knows:

- customer name
- company
- product/account type
- account stage
- prior promise-to-pay or callback context
- preferred language
- prior disposition
- geography or timezone

The current route only guarantees a shallow version of that.

## Dynamic Multilingual Pipeline: What The Code Does

Current flow in `services/twilioStream.js`:

1. Shipped agents now run internally with `language: "dynamic"` and keep their old default as `preferredLanguage`.
2. If `language === "dynamic"`, active language bootstraps from `preferredLanguage` instead of hardcoding English.
3. Streaming STT/TTS are awaited before the deterministic greeting is sent, reducing the greeting cold-start penalty.
4. A `LanguageDetectionSession` starts in "detecting" phase and traces its first-utterance detection output.
5. Explicit switch requests can now be caught directly from the transcript path before relying on LLM `[SWITCH_LANG]` output alone.
6. Saved call logs now preserve per-turn language metadata and a unified trace, and analysis resolves retranscription language from dominant dialogue language.

Previous gap that existed before this pass:

1. Dynamic mode bootstrapped to English.
2. A `LanguageDetectionSession` starts in "detecting" phase.
3. Greeting started before streaming TTS was ready.
4. Explicit switch requests relied too much on LLM-emitted `[SWITCH_LANG:xx-IN]`.

This means dynamic mode is currently:

- English-bootstrapped
- detection-corrected later
- dependent on prompt obedience for explicit switches after phase 1

That is functional, but it is not yet best-in-class.

## Current Issues In Our Code

### P0 showcase risks

1. Dynamic mode is not actually the default operating mode for any shipped agent in `data/agents.json`.
2. Dynamic mode always starts in English, which can make the very first impression feel foreign for Hindi-first or other non-English users.
3. First-utterance language detection is async and non-blocking, so the first response can be based on the wrong STT language before the switch is applied.
4. Explicit mid-call switching is brittle because after phase 1 it depends on the LLM emitting a control token instead of the speech layer understanding the switch directly.
5. The live prompt set is over-constrained in places that make speech safer but less human: clipped turns, strict repetition bans, forced question patterns, heavy post-processing.

### P1 quality and operations risks

6. Greeting startup pays a cold-start penalty because streaming TTS is kicked off in parallel but the greeting is spoken before it is ready.
7. Ongoing call state is only kept in memory, so backend restarts can break active-call polling and callbacks.
8. Failure fallback is English-only, which breaks multilingual calls exactly when the system is already degraded.
9. Post-call re-transcription uses only the final call language, which is weak for mixed-language conversations.
10. Auto-created users are duplicated on every initiate call, fragmenting call history and degrading downstream personalization.

### P2 observability gaps

11. Logs capture final call language, but not per-turn active language, switch cause, STT confidence path, or fallback path.
12. There is no unified call-id level observability across telephony, STT, LLM, TTS, and analysis timings.

## What Strong Systems In The Market Are Doing

### 1. They tune turn-taking directly, not just silence thresholds

The best stacks do not rely on a single silence timer.

They use one or more of:

- semantic end-of-turn detection
- STT-native turn signals
- backchannel-aware interruption policy
- different policies for "start speaking" vs "stop speaking"

Examples:

- OpenAI Realtime supports `server_vad` and `semantic_vad`, with configurable eagerness and interruption behavior.
- Deepgram Flux exposes model-integrated end-of-turn detection and an eager EOT path for lower latency.
- Vapi exposes separate start/stop speaking plans, acknowledgement handling, interruption thresholds, and timeout hooks.
- LiveKit's turn detector adds conversational context on top of VAD/STT and supports a multilingual model.

### 2. They treat multilingual as an STT/TTS/runtime configuration problem, not just a prompt trick

Strong platforms make multilingual switching part of the speech layer itself.

Examples:

- Vapi recommends multilingual transcribers with automatic language detection such as Deepgram Nova/Nova 3 multi, Google multilingual, or Gladia.
- Deepgram documents `multi` STT and multilingual TTS provider selection for multilingual agents.
- ElevenLabs provides language detection as a system tool and separate language-specific voices and first messages.
- Sarvam explicitly supports `language="unknown"` / auto-detect and code-mixed Indian speech in its Indian-language stack.

### 3. They optimize for time-to-first-audio, not only final response latency

What matters in calls is when the user first hears the agent start speaking.

Common tactics:

- streaming TTS over WebSocket
- early flush / eager partial audio send
- low-latency models for first token / first byte
- co-located or region-aware infrastructure
- prewarmed voice sessions

Examples:

- Vapi exposes flush syntax for immediate audio transmission.
- ElevenLabs recommends streaming WebSocket TTS and low-latency models for realtime agents.
- Smallest AI markets sub-800ms total turn times with separate fast STT/LLM/TTS components.
- Retell documents latency targets, geographic distance effects, and premium low-variance routing.

### 4. They separate "naturalness" into multiple controllable layers

The market leaders do not treat naturalness as one prompt.

They tune:

- turn-taking
- interruption policy
- backchannels
- soft timeout/filler behavior
- pronunciation dictionaries
- language-specific voices
- pace and prosody
- emotional expressiveness

Examples:

- ElevenLabs exposes pronunciation dictionaries, expressive mode, speed control, multilingual voices, and configurable conversation flow.
- Hume emphasizes prosody, emotional expression, interruptibility, and tone-aware response timing.
- Sarvam emphasizes pace control, natural prosody, code-mixing, and Indian-language voice inventories.

### 5. They build first-class observability around the whole call

The external market keeps rediscovering the same production problem:

- telephony logs live in one place
- STT logs in another
- LLM traces elsewhere
- TTS errors elsewhere
- nobody has one reliable call timeline

This was echoed in recent Reddit / practitioner discussion as a recurring production pain point.

The better platforms differentiate with:

- one call id across the stack
- transcript timestamps
- interruption traces
- low-confidence transcript hooks
- cost and latency budgets
- easy replay and QA

## Who Looks Strong Right Now

This is not a ranking. It is a market map for our use case.

### Full-stack outbound / phone agent platforms

- Retell AI: strong phone-agent productization, multilingual support, latency tooling, custom LLM path
- Vapi: strong builder surface, turn-taking controls, hooks, multilingual orchestration, fallback plans
- ElevenLabs Agents: strongest voice customization and naturalness controls among general-purpose builders
- Sarvam Samvaad: especially relevant for Indian-language phone automation and code-mixed speech
- Hume EVI: strong benchmark for emotionally natural voice behavior and prosody

### Infra / orchestration layers

- LiveKit Agents: strong for custom production architecture, turn detection, telephony/media control
- Pipecat: strong open-source pipeline orchestration and debugging surface

### Component specialists

- Deepgram: strong on STT, turn detection, Voice Agent API, and multilingual guidance
- OpenAI Realtime: strong on speech-to-speech architecture, semantic VAD, and promptable voice behavior
- Smallest AI: very aggressive latency posture, useful benchmark even if we do not adopt it directly
- Sarvam STT/TTS: very relevant for India-first multilingual and code-mixed speech

## What This Means For Us

If the target is "most natural call ever" for multilingual banking / BPO / collections demos, then the next engine iterations should optimize in this order:

1. Dynamic mode must become the real default path, not a side mode.
2. First-turn language handling must improve so the agent sounds correct from the opening exchange.
3. Turn-taking needs to become semantic and backchannel-aware, not just silence-based.
4. First-audio latency must drop further, especially on greeting and first reply.
5. Customer context needs to be richer and reliably injected into the prompt/runtime.
6. Voice rendering needs language-specific pronunciation, pacing, and prosody controls.
7. Observability must become unified enough that every bad call can be debugged from one timeline.

## Roadmap To The End Goal

This is the recommended execution order for this codebase if the end goal is:

- dynamic multilingual by default
- lowest possible latency
- most natural conversation possible
- demo-safe enough for banks, BPOs, and outbound showcase calls

### Phase 0: Freeze the contract and baseline the engine

Goal:

- protect production frontend compatibility while we change internals aggressively

Work:

- keep the contract suite passing on every iteration
- expand timing capture from high-level turn timings to:
  - STT partial latency
  - STT final latency
  - LLM first token / first sentence
  - TTS first byte
  - TTS completion
  - barge-in cut latency
  - language-switch trigger and apply time
- preserve one canonical call id across telephony, STT, LLM, TTS, and analysis

Exit criteria:

- every bad call can be replayed and diagnosed from one timeline

### Phase 1: Make dynamic multilingual the real default path

Goal:

- remove the gap between "dynamic exists in code" and "dynamic is how the product actually behaves"

Work:

- create dynamic-mode variants for showcase agents or migrate the core showcase agents to `language: "dynamic"`
- make language preference a runtime hint, not a hard lock, unless explicitly requested
- stop assuming English bootstrap is acceptable for all multilingual calls
- add first-turn language strategy:
  - caller metadata / lead locale hints when available
  - speech-layer detection from first 2-3 seconds
  - confidence threshold with no false-switch thrashing
- add code-switch handling at the transcript/runtime layer, not just full-turn language replacement

Exit criteria:

- a caller can start in Hindi, Hinglish, Tamil, or English and the system feels correct from the opening exchange

### Phase 2: Fix turn-taking and interruption behavior

Goal:

- make the agent feel attentive instead of robotic

Work:

- move beyond silence-only endpointing
- introduce semantic or conversational turn detection
- distinguish:
  - real interruption
  - backchannel ("hmm", "haan", "right", "okay")
  - hesitation / thinking pause
  - numeric or account-id pause
- support eager response preparation on medium-confidence end-of-turn, with cancel/restart if the user resumes
- measure barge-in recovery time from user speech onset to TTS stop

Exit criteria:

- the agent rarely cuts people off, and when interrupted it stops quickly without sounding broken

### Phase 3: Attack first-audio latency

Goal:

- shrink perceived dead air

Work:

- prewarm STT/TTS/voice selection before greeting playback
- eliminate sync fallback for greeting unless streaming TTS is unavailable
- start generation as early as safe:
  - incremental STT
  - eager end-of-turn
  - pipelined TTS
- optimize for time-to-first-audio, not just full response completion
- consider speculative prefix generation if the current cascade still stalls

Exit criteria:

- greeting onset and first-reply onset both feel instant enough that the caller does not wonder whether the call dropped

### Phase 4: Raise naturalness at the speech layer

Goal:

- stop sounding like cleaned-up chatbot text read aloud

Work:

- reduce over-aggressive clipping / sanitizing of model output
- introduce controlled spoken-style behaviors:
  - brief acknowledgements
  - soft confirmations
  - natural repair phrases
  - language-specific fillers only where appropriate
- separate content policy from speech style so compliance prompts do not flatten human rhythm
- test per-language pace settings instead of one global pace
- adopt language-specific voices rather than one voice identity stretched across all languages

Exit criteria:

- calls sound like a competent human operator, not a text bot with TTS

### Phase 5: Add pronunciation and phonetic controls

Goal:

- make names, companies, numbers, and Indian code-mixed terms sound correct

Work:

- add a pronunciation dictionary layer for:
  - customer names
  - bank / product / company names
  - agent names
  - payment terms
  - dates, amounts, times, and IDs
- build per-language normalization rules for:
  - numbers
  - rupee amounts
  - dates
  - mixed English/Hindi terms
- create a test set of problematic words and measure regressions

Exit criteria:

- key business terms and names are pronounced consistently and correctly across languages

### Phase 6: Enrich customer context and conversation memory

Goal:

- make the agent sound informed and situationally aware

Work:

- audit what the real frontend sends
- preserve richer lead context internally without breaking the current REST contract
- stop duplicating users on every initiate call
- maintain short-lived live call memory plus persisted lead memory for later follow-ups
- include prior call summary, prior disposition, and preferred language when available

Exit criteria:

- the agent remembers enough to sound purposeful and personalized instead of generic

### Phase 7: Harden reliability and fallback behavior

Goal:

- degrade gracefully under real call conditions

Work:

- localize all fallback prompts
- add explicit low-confidence handling for STT
- add retry / rephrase behavior instead of generic apologies
- preserve call tracking across restarts
- keep callback delivery and post-call analysis resilient under longer recordings

Exit criteria:

- failure modes still sound professional and stay inside language expectations

### Phase 8: Build a serious eval and QA loop

Goal:

- stop relying on vibe checks

Work:

- define scorecards for:
  - latency
  - interruption behavior
  - language fidelity
  - code-switch handling
  - pronunciation
  - naturalness
  - compliance
  - task completion
- create synthetic and live test suites for each showcase vertical
- keep "golden calls" in every target language
- evaluate with both scripted tests and real operator listening sessions

Exit criteria:

- every release has quantitative and human-judged proof that quality improved

## Social / Community Signal

Recent practitioner chatter matched the code audit surprisingly well:

- Reddit threads repeatedly flagged latency, barge-in, and fragmented logs as the real production killers, not just model choice.
- Practitioners repeatedly complained that demos work in quiet environments but phone calls on real networks expose turn-taking failures immediately.
- Recent X discussion from LangChain summarized the same architectural split the market sees:
  - cascaded `STT -> LLM -> TTS`
  - speech-to-speech realtime
  with trade-offs in flexibility vs latency
- India-focused community discussion emphasized code-switching, weak infrastructure, and the need to mark language spans rather than pretending each turn belongs to exactly one language.

## Practical Recommendation For This Repo

The fastest path to the end goal is:

1. Keep the current cascaded architecture for now.
2. Make the cascade dramatically better before considering a full speech-to-speech rewrite.
3. Borrow market patterns that fit our current stack:
   - dynamic multilingual STT defaults
   - semantic / smarter turn detection
   - eager end-of-turn
   - pronunciation layer
   - richer observability
4. Re-evaluate speech-to-speech or hybrid speculative prefixes only after the current cascade hits a plateau.

## Latest Live Benchmark Readout

Second benchmark call:

- `CA3a01039c11bf11df62b75accb062a195`

Compared with the first benchmark call
`CA54ca30e919607277ee4b65c628cdb75b`, the engine showed one real win and
multiple hard regressions.

What improved:

- greeting audio start improved from `1627 ms` to `992 ms`

What regressed:

- first substantive reply got slower
- dynamic STT batches hit `Bad language code`
- streaming STT collapsed after the Hindi to English switch
- language codes drifted from canonical `en-IN` to `en-in`
- sync STT fallback produced visibly worse transcripts
- backchannel detection was too aggressive
- long-call analysis fell back to raw call text and still produced an overly
  positive score

Practical implication:

- the next iteration should be a stability pass, not a broader naturalness pass

## Google And Twilio Constraints Relevant To The Failures

The latest issue-specific research points to a few constraints that matter
directly for this codebase.

### 1. Google STT V1 multi-language detection is a weak fit for phone calls

Google documents V1 multi-language recognition as a feature for short command
and search style use cases, with caveats around broader transcription quality.
That does not mean it is unusable here, but it does mean we should not treat it
as the ideal primary decoder for multilingual phone audio.

### 2. All requested language codes must be valid for the model

A single bad language code in a dynamic recognition batch can poison the whole
request. That makes strict language-list filtering mandatory.

### 3. Twilio Media Streams are telephony audio

Twilio streams `audio/x-mulaw`, `8000 Hz`, mono audio. Google recommends
telephony-oriented models for this shape of input.

### 4. Sync recognize is the wrong tool for longer call recordings

Google's sync recognition path is for short audio. Longer recordings should be
handled via async or batch transcription backed by cloud storage.

### 5. Confidence-driven control flow must match model guarantees

If the model family used in the live path does not offer reliable confidence
signals, then confidence-threshold based switching logic becomes weak by design.

## Stabilization Direction From The Research

This is the current highest-confidence fix order.

1. Remove unsupported or invalid STT V1 locales from the dynamic batches,
   especially `od-IN`.
2. Canonicalize language codes everywhere to exact BCP-47 forms such as
   `en-IN`, `hi-IN`, and `ta-IN`.
3. Switch phone-audio recognition to telephony-oriented Google STT models.
4. Fix the post-switch reconnect path so a planned streaming STT restart is not
   treated as a fatal stream failure.
5. Replace long-call sync retranscription in analysis with an async or batch
   transcription path.
6. Only after stability is restored, resume the broader naturalness roadmap.

## Latest-State Alignment Check

This section answers a stricter question:

- if we want to build on the latest supported platform pieces rather than
  yesterday's defaults, what in this repo is current and what is already behind?

### What is already behind

1. The Gemini JavaScript client in this repo is legacy.

Google's current migration guide says the Google GenAI SDK is now GA across
supported platforms and strongly recommends migrating away from legacy
libraries. This repo still uses `@google/generative-ai`.

2. The default Gemini text model in this repo is outdated.

The current Gemini models page marks `Gemini 2.0 Flash` as deprecated. This
repo still defaults to `gemini-2.0-flash`.

3. The STT layer is built on older assumptions.

The repo still uses Speech-to-Text V1 and defaults to `latest_short`, while the
current Google Cloud Speech docs emphasize V2, officially maintained language
codes, telephony-oriented models, and tighter limits around automatic language
detection.

4. Our multilingual locale list is not future-safe as written.

Current Google docs use `or-IN` rather than `od-IN` and `pa-Guru-IN` for
Punjabi (Gurmukhi India) in newer STT model families. Our current code still
centers `od-IN` and `pa-IN`, which is one reason the STT path is fragile.

### What is still current enough to keep

1. Twilio Media Streams is still a valid custom telephony transport.

Twilio's current docs still support the Media Streams WebSocket flow for custom
audio pipelines. It is not obsolete.

2. Google Chirp 3: HD TTS remains a strong fit.

Current Chirp 3: HD docs support streaming `MULAW` output, pace control, pause
control, and custom pronunciations. That aligns well with our telephony stack.

3. The cascaded architecture is still defensible.

Even though speech-to-speech systems are getting stronger, the current market
still supports high-quality cascaded systems when turn-taking, STT, TTS, and
observability are implemented well.

### Important latest constraints

1. STT V2 auto language detection is not "detect everything".

Current Google docs say automatic language detection accepts up to three
language codes and is ideal for short utterances. That means our "many-language
batch race" approach is not aligned with the latest guidance.

2. Telephony models matter for Twilio audio.

Google's current supported-languages docs explicitly distinguish `telephony`
and `telephony_short` models for phone audio. Twilio Media Streams is 8 kHz
telephony audio, so using generic `latest_short` defaults is not the best-fit
path.

3. Latest Gemini audio capabilities do exist, but they imply a bigger rewrite.

The current Gemini models page exposes `Gemini 3.1 Flash Live Preview` and
`Gemini 2.5 Flash Live Preview` for low-latency audio-to-audio or native audio
reasoning. Those are relevant for a later architecture decision, but moving to
them would be more than a safe internal patch.

4. Chirp 3: HD voice controls are current, but not universal across locales.

Pace control is broadly available, but custom pronunciations and pause control
have locale-specific gaps. For example, current docs exclude custom
pronunciations for `bn-IN`, `gu-IN`, and `pa-IN`.

## Latest-State Recommendation

If the goal is "latest supported stack with the best quality we can ship safely
on this codebase", the recommendation is:

1. Move Gemini from the legacy SDK to the GA Google GenAI SDK.
2. Move off deprecated `gemini-2.0-flash`.
3. Keep the current cascaded architecture for now instead of doing a rushed
   speech-to-speech rewrite.
4. Redesign dynamic STT around current Google constraints:
   - canonical language codes only
   - telephony-oriented models
   - constrained language sets rather than broad shotgun batching
5. Keep Chirp 3: HD TTS and start exploiting its current controls for natural
   speech:
   - pace control
   - pause control
   - custom pronunciations where locale support exists
6. Revisit Gemini Live only after the stabilized cascaded path has a clean
   benchmark, because it is a bigger architecture move.

Implementation decisions based on this recommendation are now locked in:

- see `LATEST_STACK_DECISION.md`

## Useful External References

### Architecture and turn-taking

- OpenAI voice agents: https://developers.openai.com/api/docs/guides/voice-agents
- OpenAI VAD: https://developers.openai.com/api/docs/guides/realtime-vad
- OpenAI realtime prompting tips PDF: https://cdn.openai.com/API/docs/realtime-prompting-guide.pdf
- Deepgram Flux voice agent guide: https://developers.deepgram.com/docs/flux/agent
- Deepgram multilingual voice agents: https://developers.deepgram.com/docs/multilingual-voice-agent
- Deepgram eager end-of-turn: https://developers.deepgram.com/docs/flux/voice-agent-eager-eot
- Deepgram multilingual code-switching: https://developers.deepgram.com/docs/multilingual-code-switching
- LiveKit turns overview: https://docs.livekit.io/agents/build/turns/
- LiveKit turn detector: https://docs.livekit.io/agents/logic-structure/turns/turn-detector/
- Pipecat GitHub: https://github.com/pipecat-ai/pipecat
- Twilio latency guide: https://www.twilio.com/en-us/blog/developers/best-practices/guide-core-latency-ai-voice-agents
- SignalWire latency / transparent barge: https://signalwire.com/blogs/industry/ai-providers-lying-about-latency

### Builder platforms and controls

- Vapi speech configuration: https://docs.vapi.ai/customization/speech-configuration
- Vapi multilingual support: https://docs.vapi.ai/customization/multilingual
- Vapi transcriber fallback: https://docs.vapi.ai/customization/transcriber-fallback-plan
- Vapi multilingual assistant example: https://docs.vapi.ai/assistants/examples/multilingual-agent
- Vapi hooks: https://docs.vapi.ai/assistants/assistant-hooks
- Vapi flush syntax: https://docs.vapi.ai/assistants/flush-syntax
- Retell latency troubleshooting: https://docs.retellai.com/reliability/troubleshoot-latency
- Retell custom LLM websocket: https://docs.retellai.com/api-references/llm-websocket
- ElevenLabs language support: https://elevenlabs.io/docs/agents-platform/customization/voice/customization/language
- ElevenLabs language detection tool: https://elevenlabs.io/docs/eleven-agents/customization/tools/system-tools/language-detection
- ElevenLabs conversation flow: https://elevenlabs.io/docs/eleven-agents/customization/conversation-flow
- ElevenLabs voice customization: https://elevenlabs.io/docs/eleven-agents/customization/voice
- ElevenLabs realtime TTS WebSocket: https://elevenlabs.io/docs/eleven-api/guides/how-to/websockets/realtime-tts

### India-first multilingual references

- Sarvam Samvaad: https://www.sarvam.ai/products/conversational-agents
- Sarvam LiveKit integration: https://docs.sarvam.ai/api-reference-docs/integration/build-voice-agent-with-live-kit
- Sarvam Bulbul: https://docs.sarvam.ai/api-reference-docs/getting-started/models/bulbul
- Sarvam Saarika: https://docs.sarvam.ai/api-reference-docs/getting-started/models/saarika
- Smallest Atoms overview: https://atoms-docs.smallest.ai/platform/introduction/quick-start
- Smallest realtime STT best practices: https://waves-docs.smallest.ai/v4.0.0/content/speech-to-text/realtime/best-practices

### Community signal

- Reddit production pain points thread: https://www.reddit.com/r/VoiceAutomationAI/comments/1rnwudp/ai_voice_agents_look_great_only_in_demos/
- Reddit "model choice is not the main problem" thread: https://www.reddit.com/r/AI_Agents/comments/1rw6o2h/the_biggest_mistake_in_voice_ai_is_treating_it/
- Reddit outbound latency / robotic voice thread: https://www.reddit.com/r/AI_Agents/comments/1r1bdzn/anyone_building_production_ai_voice_agents/
- Reddit sub-500ms latency thread: https://www.reddit.com/r/AI_Agents/comments/1r35m7x/is_sub_500ms_ai_voice_agent_possible/
- Reddit multilingual difficulty thread: https://www.reddit.com/r/WisprFlow/comments/1qj9hk1/why_supporting_100_languages_is_hard_and_why_were/
- X thread on voice-agent architecture: https://x.com/LangChain/status/1998437492358545543

## Latest Research: How Strong Teams Solve Natural Multilingual Speech

As of March 27, 2026, the consistent pattern across strong vendors and builder
platforms is:

1. They do not solve this with giant per-language business-logic trees.
2. They separate language style from speech rendering.
3. They keep the hot path to one generation pass plus one speech pass.

What they commonly do instead:

- Prompt controls decide tone, code-mix, and naturalness.
- A speech-normalization layer rewrites numbers, currency, dates, times,
  abbreviations, and punctuation into a TTS-friendly spoken surface.
- Pronunciation dictionaries or phoneme overrides handle brand names, banking
  terms, and tricky tokens.
- Dedicated turn-taking / endpointing logic handles interruption quality instead
  of trying to solve everything inside prompting.

What that means for this repo:

- We should not write handcrafted conversational Hindi, Tamil, Bengali, and so
  on inside the engine.
- We should keep the conversational style mostly model-driven.
- We should add a small deterministic speech-surface layer that is data-driven
  by locale, not hardcoded with huge `if language === ...` branches.

Key vendor patterns:

- Retell explicitly separates the agent `language` setting from prompt control:
  language affects STT, TTS, and speech normalization, but the prompt still has
  to enforce the response style and language. Retell also exposes a dedicated
  "normalize text for speech" stage, and documents that this adds only a small
  latency cost. Source:
  https://docs.retellai.com/agent/language
- ElevenLabs pushes pronunciation dictionaries and language detection as
  first-class tools rather than expecting raw model text to always sound right.
  Sources:
  https://elevenlabs.io/docs/eleven-agents/customization/voice
  https://elevenlabs.io/docs/eleven-agents/customization/tools/system-tools/language-detection
- Google Chirp 3: HD exposes pace control, pause control, and custom
  pronunciations. That is a direct signal that the expected production pattern
  is "normalize text, then use speech controls," not "send arbitrary raw text
  and hope the voice figures it out." Source:
  https://docs.cloud.google.com/text-to-speech/docs/chirp3-hd
- Sarvam's TTS best-practice guidance for Indian languages also points in the
  same direction: keep words in their natural script where possible, preserve
  English words in English when appropriate, and use the target language setting
  to guide how numbers, abbreviations, and text are spoken. Source:
  https://docs.sarvam.ai/api-reference-docs/text-to-speech/translate-and-speak/tts-best-practices
- Deepgram, LiveKit, and OpenAI all emphasize turn-taking / endpointing as a
  dedicated subsystem. This matters because many "robotic" failures are
  actually interruption and timing failures, not just wording failures.
  Sources:
  https://developers.deepgram.com/docs/flux/agent
  https://docs.livekit.io/agents/logic-structure/turns/turn-detector/
  https://developers.openai.com/api/docs/guides/realtime-vad

Community signal stays consistent with the official docs:

- Reddit operator discussions repeatedly point to the same production pain
  points: latency, interruption handling, robotic spoken forms, and weak
  observability matter more than model choice alone.
- X remains lower-signal than docs and Reddit for this topic; it is useful for
  architecture sentiment, but not as a primary technical source.

Updated recommendation:

- Keep naturalness mostly prompt-driven.
- Add one shared speech-normalization layer for all languages.
- Make locale behavior data-driven through small profiles:
  - code-mix policy
  - number / currency style
  - acronym style
  - optional pronunciation entries
- Avoid extra network hops such as "rewrite with another LLM before TTS"
  because that directly hurts latency.

## Latest Social / Forum Signal

I re-ran research specifically against social platforms, community forums, and
public issue trackers to avoid overfitting to vendor marketing.

Consistent social/forum pattern:

1. Smooth code-switching is still hard in production.
2. People repeatedly complain about pronunciation failures when a TTS model is
   forced into a single-language mode.
3. Builders who care about latency consistently describe the same architecture:
   stream STT, stream LLM, sentence-chunk TTS, interrupt aggressively, and keep
   only the actually-played text in history.
4. Testing and evals are emerging as a real category because manual voice-agent
   iteration is too slow and too noisy.

Concrete forum / issue examples:

- Reddit `r/AI_Agents` thread on mid-call multilingual switching:
  operators call out that code-switching is the hard case, that most wrappers
  treat language as a static session variable, and that even a 1-2 second
  language-detection delay feels bad in conversation.
  Source:
  https://www.reddit.com/r/AI_Agents/comments/1rwu0vk/multilingual_ai_voice_agent_that_handles_language/
- Chatterbox GitHub issue requesting native code-switching support:
  the issue describes the exact production pain we care about: single-language
  mode forces foreign words through the wrong phonetics, and the manual
  workaround is segmenting by language and concatenating audio, which creates
  unnatural prosody and inconsistent voice characteristics.
  Source:
  https://github.com/resemble-ai/chatterbox/issues/346
- Coqui TTS GitHub issue on mixed Chinese/English input:
  English words inside another-language sentence were ignored, which is a useful
  public reminder that "multilingual" does not automatically mean "natural
  mixed-language synthesis."
  Source:
  https://github.com/coqui-ai/TTS/issues/3825
- Hacker News discussion on asterisk-based voice agents:
  the highest-signal implementation advice in the thread is to stream the LLM,
  chunk at commas / periods, queue sentence-sized TTS, and immediately clear
  queued text/audio on interruption.
  Source:
  https://news.ycombinator.com/item?id=46380399
- Hacker News discussion around Hamming voice-agent testing:
  reinforces that teams are spending too much time repeatedly calling their own
  agents and need scenario-based automated testing for interruptions, silence,
  and end-to-end call quality.
  Source:
  https://news.ycombinator.com/item?id=41257369
- Public OpenAI realtime-console issues:
  still show active demand around silence/turn-taking detection and interruption
  behavior, which is another sign that turn-taking remains a real engineering
  problem rather than a solved checkbox.
  Source:
  https://github.com/openai/openai-realtime-console/issues

Corroborating product/platform docs:

- Retell explicitly exposes "normalize text for speech" and notes it can add
  about 100ms. This is important because it confirms that a speech-surface
  normalization layer is a standard production pattern, not a hack. It also
  shows the latency cost should be small if kept local/simple.
  Source:
  https://docs.retellai.com/build/normalize-text
- Retell also documents that agent language affects STT, TTS, and speech
  normalization, while prompt still controls actual response language/style.
  Source:
  https://docs.retellai.com/agent/language
- Vapi documents a built-in voice formatting stage that expands numbers,
  currency, abbreviations, and phone numbers before TTS.
  Source:
  https://docs.vapi.ai/assistants/voice-formatting-plan
- ElevenLabs documents pronunciation dictionaries and specifically notes that
  non-English support relies more on alias/substitution approaches than phoneme
  tags.
  Source:
  https://elevenlabs.io/docs/agents-platform/customization/voice/pronunciation-dictionary
- Vapi changelog explicitly calls out text normalization and language boost for
  more natural multilingual synthesis.
  Source:
  https://docs.vapi.ai/changelog/2025/9/11

Net conclusion from social + docs:

- The market is converging on a shared pattern:
  prompt style + speech normalization + pronunciation dictionaries + strong
  interruption handling.
- Nobody credible seems to be solving this with giant handcrafted
  per-language conversation code.

Implementation response in this repo:

- Added a shared speech-surface layer instead of language-specific conversation
  code.
- Kept it deterministic and local so it does not add a new network hop on the
  hot path.
- Used locale profiles for spoken-surface policy rather than large conditional
  logic blocks.

Latest focused conclusion on currency / amount speech:

- The weird amount rendering problem is not best solved by hardcoding one
  amount style per language.
- Current platform guidance keeps pointing to the same pattern:
  - normalize currency / numbers before TTS
  - but bind the spoken form to the actual turn language, not a stale session
    language
  - do not force translation of entities when the caller is really operating in
    another language or light code-mix
- This maps directly to our latest live failure:
  - the engine kept `activeLanguage=hi-IN` even after the caller rejected Hindi
  - because of that, amounts and surrounding entity phrasing stayed under a
    Hindi policy even when the business turn was effectively in English
- Short version:
  - local deterministic normalization is still the right approach
  - stale language state is the bigger bug than amount formatting itself

Latest focused conclusion on repeated greetings:

- Current production platforms separate the opening message from the ongoing
  model turns instead of trusting prompt instructions alone to prevent
  re-introductions.
- Twilio ConversationRelay exposes a dedicated `welcomeGreeting` and a
  `welcomeGreetingInterruptible` control, which is a strong signal that the
  greeting is treated as a separate call phase rather than just another model
  utterance.
- Vapi and Retell both expose explicit conversation-initiation controls:
  fixed first message / welcome message versus model-generated opening.
- Twilio’s interruption-handling guidance also recommends tracking conversation
  state locally after interruptions instead of assuming the model knows what
  the caller actually heard.
- Applied to our engine:
  - prompt-only `do not greet again` is not enough
  - we need an explicit `greeting_done` / `first_business_turn_pending` state
    that can reject or rewrite any intro-shaped first model turn
  - if the first post-greeting turn contains only a repeated intro, the runtime
    should regenerate or replace it rather than falling back to the same intro
