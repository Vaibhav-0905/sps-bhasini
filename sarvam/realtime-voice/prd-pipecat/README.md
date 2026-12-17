# PRD Pipecat Voice Flow

This service now does two jobs:

- it still exposes the standalone `/prd/*` call path for direct PRD testing
- it also exposes the live `umeshmerge`-style `/api/*` contract so the frontend can talk to Python without changing its API shape

The call engine underneath is Pipecat + Sarvam STT/TTS + Gemini. Telephony is selected by `DIALER_PROVIDER`: `twilio` uses Twilio Media Streams, while `livekit` uses LiveKit SIP as the A1Routes bridge.

## Start Here

- [Architecture](docs/ARCHITECTURE.md): source map, request flows, and where to make changes.
- [Development](docs/DEVELOPMENT.md): setup, run commands, tests, and commit hygiene.
- [Operations](docs/OPERATIONS.md): environment modes, logs, deploy order, and common failures.

## Compatibility Surface

### Health

- `GET /health`
- `GET /prd/health`

### PRD Test Routes

- `GET /prd/agents`
- `GET /prd/agents/{agentId}`
- `GET|POST /prd/incoming-call`
- `POST /prd/outbound-call`
- `WS /prd/ws`

### Live `/api/*` Contract

- `GET /api/agents`
- `GET /api/agents/{agentId}`
- `PUT /api/agents/{agentId}`
- `GET /api/agents/{agentId}/users`
- `GET /api/agents/{agentId}/users/{userId}`
- `POST /api/agents/{agentId}/users`
- `PUT /api/agents/{agentId}/users/{userId}`
- `DELETE /api/agents/{agentId}/users/{userId}`
- `POST /api/twilio/initiate`
- `GET|POST /api/twilio/twiml`
- `POST /api/twilio/status`
- `GET /api/twilio/call-status/{callSid}`
- `POST /api/twilio/end`
- `GET /api/twilio/recording/{callSid}`
- `GET /api/analysis/types`
- `POST /api/analysis/analyze`
- `GET /api/analysis/calls`
- `GET /api/analysis/calls/{callSid}`
- `GET /api/analysis/overview`
- `WS /api/twilio/stream`

## Local setup

```powershell
cd C:\Users\Avnish Singh\Documents\Voice-agent\sarvam\realtime-voice\prd-pipecat
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 8000
```

## Windows UAT deploy

1. Pull the target branch on the Windows server.
2. Edit [`.env.example`](/C:/Users/Avnish%20Singh/Documents/Voice-agent/sarvam/realtime-voice/prd-pipecat/.env.example) into `.env` and fill the real values.
3. Run:

```powershell
cd C:\path\to\repo\sarvam\realtime-voice\prd-pipecat
powershell -ExecutionPolicy Bypass -File .\deploy-uat.ps1
```

Run that first deploy from an elevated PowerShell session, because the script registers a Windows startup task for auto-restart after reboot.

What the script does:

- validates the required `.env` values
- registers a Windows startup task so the service auto-restarts after server reboot
- creates `.venv` if missing
- upgrades `pip`, `setuptools`, and `wheel`
- installs `requirements.txt`
- runs a Python compile sanity check
- stops the current listener on `PORT` from `.env` or `3002`
- starts `uvicorn` in the background
- waits for `GET /health` to return `200`

Operational files created by the script:

- PID file: `run\uvicorn.pid`
- state file: `run\service-state.json`
- stdout log: `logs\uvicorn-uat.out.log`
- stderr log: `logs\uvicorn-uat.err.log`

To stop the running service:

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-uat.ps1
```

To stop it and remove the auto-restart task:

```powershell
powershell -ExecutionPolicy Bypass -File .\stop-uat.ps1 -RemoveStartupTask
```

## Twilio Test Flow

Set `DIALER_PROVIDER=twilio`.

1. Expose port `8000` with ngrok.
2. Set `SERVER_URL` in `.env` to the public ngrok URL.
3. For direct PRD testing, point Twilio at `https://your-url/prd/incoming-call`.
4. For frontend-compatible testing, use `POST /api/twilio/initiate`.
5. For raw PRD outbound testing, `POST /prd/outbound-call` with JSON:

```json
{
  "to": "+919XXXXXXXXX"
}
```

Example live-compatible initiate body:

```json
{
  "agentId": "debt-collection",
  "name": "Rahul Sharma",
  "phone": "+919XXXXXXXXX",
  "company": "FinServ Collections",
  "language": "dynamic"
}
```

## A1Routes / LiveKit Test Flow

Set `DIALER_PROVIDER=livekit` and configure:

```env
LIVEKIT_URL=wss://your-project.livekit.cloud
LIVEKIT_API_KEY=your_livekit_api_key
LIVEKIT_API_SECRET=your_livekit_api_secret
LIVEKIT_OUTBOUND_TRUNK_ID=your_livekit_outbound_trunk_id
LIVEKIT_FROM_NUMBER=911234567890
LIVEKIT_RINGING_TIMEOUT_SECONDS=45
LIVEKIT_AGENT_NAME=inbound-agent
```

In LiveKit mode, `POST /prd/outbound-call`, `POST /api/a1routes/initiate`, and `POST /api/twilio/initiate` create a LiveKit room, dial through the configured outbound SIP trunk, wait until the PSTN call is answered, then dispatch `livekit_agent.py` into that room. Twilio routes remain available when `DIALER_PROVIDER=twilio`. If multiple servers share one LiveKit project, set a unique `LIVEKIT_AGENT_NAME` on both the API and worker environment so stale workers cannot receive the call job.

## Operational Notes

- `/prd/*` is the direct Pipecat test surface.
- `/api/*` is the compatibility surface intended to replace the old Node backend from the frontend’s point of view.
- The loader accepts both PRD-specific names and your current env names. `SERVER_URL`, `TWILIO_FROM_NUMBER`, `LIVEKIT_FROM_NUMBER`, `GEMINI_API_KEY`, and the relevant `VOICE_*` values work directly.
- The install intentionally uses `pipecat-ai[google,livekit,silero,websocket]` plus `sarvamai==0.1.27`. On this Windows machine, `pipecat-ai[sarvam]==0.0.107` pulled `sarvamai==0.1.26`, which attempted a Rust-backed build and failed locally.
- `requirements.txt` also pins the known-good Pydantic versions used by the working runtime so a fresh Windows server install does not fall onto a source-build path for `pydantic-core`.
- Silero is pre-warmed on startup to reduce first-call latency.
- Call status is persisted to `data/_call_status.json`.
- Recordings are written to `data/recordings`.
- Call logs are written to `data/calls`.
- Analysis outputs are written to `data/analysis`.
- For production CORS, set `PRD_CORS_ALLOWED_ORIGINS` or `CORS_ALLOWED_ORIGINS` to a comma-separated origin list. If unset, the service falls back to wildcard origins without credentials.
