# Operations

## Environment Modes

`DIALER_PROVIDER=twilio`

- Uses Twilio for outbound.
- Twilio Media Streams connect to the websocket routes.
- LiveKit credentials are not required for normal Twilio mode.

`DIALER_PROVIDER=livekit`

- Uses LiveKit SIP for outbound calls.
- Required for A1Routes outbound testing.
- Requires `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`, `LIVEKIT_OUTBOUND_TRUNK_ID`, and `LIVEKIT_FROM_NUMBER`.
- Uses `LIVEKIT_AGENT_NAME` to match outbound dispatches to the worker. Default is `inbound-agent`.

## Health Checks

```powershell
Invoke-RestMethod http://127.0.0.1:8080/health
```

Useful routes:

- `GET /health`
- `GET /api/agents`
- `GET /api/a1routes/call-status/{callSid}`
- `GET /api/twilio/call-status/{callSid}`

## Logs And Runtime Files

Generated files:

- `logs/`
- `run/`
- `data/_call_status.json`
- `data/users/`
- `data/calls/`
- `data/recordings/`
- `data/analysis/`

These are ignored by git. They are useful for debugging but should not be pushed.

## Safe Deploy Order

1. Pull the branch.
2. Confirm `.env` values for the target provider.
3. Run compile and tests if this is a full development machine.
4. Restart the service.
5. Check `/health`.
6. Run one smoke call for the active provider.

## Common Failure Modes

LiveKit worker not joining:

- Check `LIVEKIT_URL`, `LIVEKIT_API_KEY`, and `LIVEKIT_API_SECRET`.
- Confirm the worker registered in LiveKit logs.
- Confirm there is only one intended worker process.

A1Routes call connects but no agent audio:

- Check that LiveKit SIP has created a room.
- Check that `livekit_agent.py` received the job.
- If the worker startup log shows one worker ID but dispatch verification shows a different `worker_id`, a stale worker received the job. Stop old worker processes or use a unique `LIVEKIT_AGENT_NAME`.
- Check Sarvam TTS and Gemini logs.

Twilio status works but recording/analysis is missing:

- Check `data/calls/`, `data/recordings/`, and `data/analysis/`.
- Check terminal status processing logs.

Inbound A1Routes fails before agent:

- Treat it as SIP/LiveKit bridge debugging first.
- Do not assume Pipecat can receive PSTN directly without LiveKit SIP.
