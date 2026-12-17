# Development

## Setup

```powershell
cd C:\Users\Avnish Singh\Documents\Voice-agent\sarvam\realtime-voice\prd-pipecat
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Fill `.env` with real keys locally only. Never commit `.env`.

## Run

Twilio mode:

```powershell
$env:DIALER_PROVIDER="twilio"
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8080
```

LiveKit/A1Routes mode:

```powershell
$env:DIALER_PROVIDER="livekit"
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8080
```

When `DIALER_PROVIDER=livekit`, the app starts `livekit_agent.py` as an embedded worker on startup.

## Verify

```powershell
.\.venv\Scripts\python.exe -m py_compile .\main.py .\livekit_agent.py .\agent_catalog.py .\agent_profiles.py .\call_control.py .\compat_store.py
.\.venv\Scripts\python.exe -m pytest -q
```

## Before Commit

Use targeted adds:

```powershell
git add main.py livekit_agent.py agent_profiles.py data/agents_prd.json tests docs .gitignore README.md
```

Avoid `git add .` because local runtime files live under `data/`, `logs/`, and `run/`.

## Where To Add Things

- New HTTP endpoint: `main.py`, then add tests.
- New frontend-visible agent: `data/agents_prd.json` plus `agent_profiles.py`.
- New agent prompt rule: `agent_profiles.py`.
- New opening line behavior: `agent_catalog.py` or the agent profile, depending on whether it is global or agent-specific.
- New LiveKit room/SIP behavior: `livekit_agent.py`.
- New Twilio stream behavior: `main.py`.
- New call artifact format: `compat_store.py` and `call_capture.py`.

## Current Guardrails

- Twilio must keep working with `DIALER_PROVIDER=twilio`.
- A1Routes outbound uses LiveKit SIP and must not bypass the SIP bridge.
- Existing inbound disaster agent ID is `bmc-disaster-helpline`.
- Outbound disaster intake uses its own ID and must not trigger inbound dispatch-only coupling unless explicitly designed.
