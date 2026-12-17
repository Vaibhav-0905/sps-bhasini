# Architecture

This service is a FastAPI voice backend for PRD agents. It supports two telephony paths:

- Twilio Media Streams, selected with `DIALER_PROVIDER=twilio`
- A1Routes through LiveKit SIP, selected with `DIALER_PROVIDER=livekit`

The AI pipeline is the same idea in both paths: telephony audio goes into Pipecat, Sarvam handles STT/TTS, Gemini handles the LLM turn, and call artifacts are written under `data/`.

## Source Map

| File | Purpose | Change here when |
| --- | --- | --- |
| `main.py` | FastAPI app, routes, Twilio websocket flow, outbound call orchestration, artifact processing | Adding or changing HTTP/API behavior |
| `livekit_agent.py` | LiveKit worker that joins SIP/WebRTC rooms and runs the Pipecat pipeline | Changing LiveKit/A1Routes call runtime behavior |
| `livekit_outbound.py` | Shared LiveKit room, agent dispatch, and SIP participant orchestration for outbound calls | Changing LiveKit outbound dialing mechanics |
| `livekit_worker_manager.py` | Starts and stops the embedded LiveKit worker process from FastAPI lifecycle hooks | Changing worker process lifecycle behavior |
| `agent_catalog.py` | Loads `data/agents_prd.json`, merges runtime profiles, builds prompts and opening lines | Changing prompt rendering or agent lookup |
| `agent_profiles.py` | Agent-specific voice, behavior, case builders, hard rules | Adding or changing agent behavior |
| `compat_store.py` | Runtime storage helpers, user data, call status, analysis paths, API compatibility helpers | Changing file-backed data shapes |
| `call_capture.py` | Audio/transcript recording processors | Changing recordings or transcript capture |
| `call_control.py` | Hidden end-call tag handling and bot-driven hangup | Changing end-call behavior |
| `conversation_controls.py` | Turn detection, language switching, input audio filter helper | Changing interruption, backchannel, or language behavior |
| `analysis_compat.py` | Call analysis compatibility API | Changing analysis responses |
| `disaster_dispatch.py` | Inbound disaster dispatch payload and SMS/callback logic | Changing real disaster dispatch behavior |
| `data/agents_prd.json` | Agent catalog shown to API/frontend | Adding/removing agent entries or schema fields |

## Runtime Data

Generated runtime files are intentionally not source:

- `data/_call_status.json`
- `data/users/`
- `data/calls/`
- `data/recordings/`
- `data/analysis/`
- `data/disaster_dispatch_debug.json`
- `logs/`
- `run/`

Do not commit these unless a specific migration or fixture requires it.

## Request Flow

Twilio inbound:

1. Twilio hits `/api/twilio/twiml` or `/prd/incoming-call`.
2. Twilio connects Media Streams to `/api/twilio/stream` or `/prd/ws`.
3. `main.py` builds call options and runs the Pipecat pipeline in-process.

Twilio outbound:

1. Frontend calls `/api/twilio/initiate`.
2. If `DIALER_PROVIDER=twilio`, Twilio places the call and connects back to the Twilio websocket flow.
3. If `DIALER_PROVIDER=livekit`, the endpoint uses LiveKit SIP instead while preserving the frontend contract.

A1Routes outbound:

1. Frontend or tests call `/api/a1routes/initiate`.
2. `main.py` creates a LiveKit room and dials through the configured outbound SIP trunk.
3. `livekit_agent.py` joins the room and runs the Pipecat pipeline.

A1Routes inbound:

1. A1Routes sends PSTN/SIP traffic to LiveKit.
2. LiveKit SIP must bridge that call into a LiveKit room.
3. `livekit_agent.py` joins the room.

Pipecat alone does not replace the SIP bridge.

## Agent Development

To add an agent:

1. Add a catalog entry in `data/agents_prd.json`.
2. Add an `AgentProfile` in `agent_profiles.py`.
3. Add a case builder if the agent needs structured scenario context.
4. Add tests for opening behavior, schema fields, and important hard rules.

Keep agent IDs stable. Do not overload one ID for different call directions unless the runtime behavior is truly identical.

## Refactor Rule

`main.py` is large and should be split gradually. Do not move several runtime paths at once. Extract one seam, add tests, run the full suite, then move to the next.
