# Production Execution Plan

Date: March 27, 2026

This is the order of work to get the system from current UAT state to production-grade, demo-ready, multi-agent voice operations.

This plan assumes:
- REST contract stays stable
- all quality improvements are internal
- voice engine and agents are both first-class workstreams
- nothing ships without tests, logs, and rollback safety

## Phase 0: Stop The Bleeding

Goal:
- stabilize the current live engine before adding more agent behavior

Must-fix first:
1. restart and standardize runtime deployment so the running backend always matches code on disk
2. fix ASR-driven language ownership so explicit English speech actually switches the active turn language
3. remove stale greeting behavior from the live process and verify the new direct opening is what callers hear
4. fix first-turn duplication and identity restarts
5. fix numeric/entity speech ownership so numbers, amounts, dates, and IDs follow the actual turn language
6. fix first meaningful reply latency budget
7. remove stream lifecycle noise like `write after end`

Definition of done:
- no repeated intro
- no stale Hindi when user clearly asks for English
- no comfort-language opener
- first real reply feels fast enough for a human phone conversation

## Phase 1: Production Voice Core

Goal:
- make the engine reliable enough to support many agents without per-agent hacks

Build:
1. deterministic call-state machine
2. deterministic label engine
3. per-turn language ownership
4. generic speech-surface normalization
5. pronunciation / glossary layer
6. interruption and barge-in control
7. latency instrumentation for every hot-path segment

Required artifacts:
- state diagram
- language-switch decision rules
- speech-surface config
- pronunciation glossary format
- latency budget doc

Tests:
- unit tests for state transitions
- unit tests for switch logic
- unit tests for numeric/entity speech normalization
- regression tests for intro suppression

## Phase 2: Evaluation System

Goal:
- stop guessing quality from random calls

Build:
1. golden-call library by language and scenario
2. latency benchmark suite
3. multilingual switch benchmark
4. interruption benchmark
5. numeric-entity speech benchmark
6. agent scorecard with real failure penalties

Minimum benchmark set:
- Hindi first, switch to English
- English first, switch to Hindi
- mixed-language call
- number-heavy call
- hostile caller
- callback request
- identity-check path
- silence / interruption path

Release gates:
- first audio target
- first reply target
- no repeated intro
- no wrong-language numeric speech
- no false positive Grade A on obviously bad calls

## Phase 3: Agent Platform Layer

Goal:
- build one reusable agent framework instead of isolated prompts

Build:
1. agent schema for:
   - deterministic opening
   - deterministic labels
   - workflow steps
   - allowed actions
   - escalation rules
   - compliance rules
   - outcome taxonomy
2. reusable prompt builder per workflow phase
3. reusable agent memory model
4. reusable outcome logger
5. reusable callback / escalation / DNC capture

Internal data model every agent should support:
- identity state
- privacy state
- current workflow step
- known objections
- captured commitments
- callback state
- escalation state
- final disposition

## Phase 4: Build Agents In Order

Goal:
- implement researched agents one by one on the stable platform

Recommended order:
1. debt recovery
2. credit card sales
3. kisan agriculture help
4. ecommerce order support
5. logistics resolution
6. B2B SDR cold call
7. real-estate seller prospecting

For each agent, complete all parts before moving on:
1. agent config
2. deterministic labels
3. workflow steps
4. case branches
5. escalation paths
6. outcomes / dispositions
7. language style guidance
8. numeric/entity handling needs
9. unit tests
10. golden calls
11. live UAT runs

## Phase 5: Ops, Safety, And Admin

Goal:
- make the system usable by a real team, not just for engineering demos

Build:
1. environment separation:
   - local
   - UAT
   - production
2. secret handling cleanup
3. process supervision and restart strategy
4. structured logs
5. per-call timeline viewer
6. agent analytics dashboard
7. failed-call triage dashboard
8. DNC / callback / escalation audit trail
9. retention policy for recordings and logs
10. role-based access for sensitive call data

## Phase 6: Production Readiness

Goal:
- ship safely

Checklist:
1. UAT-to-prod config diff review
2. fail-safe defaults review
3. rollback plan
4. observability alerts
5. model / API quota review
6. telephony usage / fraud review
7. compliance review for banking and recovery flows
8. post-call analytics sanity review
9. load test with concurrent calls
10. dry-run launch with selected agents only

## What To Do First

This is the actual execution order right now:

1. stabilize the live voice core
2. build the evaluation system
3. formalize the reusable agent platform layer
4. implement `debt-recovery` end to end
5. implement `credit-card-sales` end to end
6. implement `kisan-agri-help` end to end
7. implement `ecommerce-order-support` end to end
8. implement `logistics-resolution` end to end
9. implement the two cold-call agents end to end
10. harden ops, security, analytics, and rollout

## Immediate Sprint

If work starts now, the next sprint should be:

1. restart and verify the actual running backend matches current code
2. fix ASR language ownership fully
3. verify direct opening in live calls
4. lock latency instrumentation and budgets
5. finalize deterministic label framework
6. implement `debt-recovery` fully on the new framework

## Definition Of Complete

We are done when:
- the engine is stable across languages
- the conversation sounds natural
- numeric speech is correct
- agents follow researched workflows
- outcomes are tracked cleanly
- UAT and production are separable
- bad calls are diagnosable
- new agents can be added without prompt chaos
