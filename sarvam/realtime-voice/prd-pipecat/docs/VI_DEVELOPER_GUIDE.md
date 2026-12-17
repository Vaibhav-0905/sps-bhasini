# VI CPaaS (Prudent) Voice Agent — Complete Developer Guide

> **Module:** `prd-pipecat` (`DIALER_PROVIDER=prudent`)  
> **Stack:** FastAPI · Pipecat · Sarvam AI (STT & TTS) · Google Gemini (LLM) · VI CPaaS (Telecom)  
> **Capabilities:** Inbound (IBD), Outbound Campaign with Flow (OBD), Click-to-Call (CTC), Real-Time Bidirectional Audio Streaming (PCM16 @ 8 kHz), Dynamic Multilingual Switching, and Human Agent Call Transfer.

---

## 1. High-Level Architecture

When `DIALER_PROVIDER=prudent` is set, the FastAPI server acts as the real-time voice bridge between **VI CPaaS** (telecom switch + DIY Flow Builder) and the **Pipecat AI pipeline** (Sarvam STT → Gemini LLM → Sarvam TTS).

```mermaid
flowchart TB
    subgraph Telecom["Telecom & Public Network"]
        Caller["Caller (PSTN / Mobile)"]
        HumanAgent["Human Agent (PSTN)"]
        ViCPaaS["VI CPaaS Cloud\n• Inbound (IBD) & Outbound (OBD) Flows\n• Streaming API (Start_Streaming / Stop_Streaming)\n• Dial / Merge Bridge"]
    end

    subgraph Edge["Edge / Reverse Proxy"]
        Tunnel["Public HTTPS / WSS Endpoint\n(SERVER_URL, e.g. Ngrok / Domain -> Port 3002)"]
    end

    subgraph Backend["FastAPI + Pipecat Server (main.py)"]
        HTTP["HTTP Webhooks & Control APIs\n• POST /api/ibd/pingback\n• POST /api/prudent/initiate\n• POST /api/vi/transfer-decision\n• GET /api/prudent/config-check"]
        WS["WebSocket Handler\n• WSS /prd/ws (and aliases)"]
        Serializer["PrudentStreamingFrameSerializer\n• Buffers TTS to 1600-byte PCM16 chunks\n• Handles media / clear / exit / stop"]
        Pipeline["Pipecat Pipeline\n• Silero VAD + Language Lock\n• CallControl (END_CALL / TRANSFER_CALL)\n• CallRecorder (data/calls, data/recordings)"]
    end

    subgraph AI["Speech & LLM Services"]
        SarvamSTT["Sarvam STT (saaras:v3, codemix)"]
        Gemini["Google Gemini LLM (gemini-2.5-flash)"]
        SarvamTTS["Sarvam TTS (bulbul:v4-flash, 8 kHz PCM16)"]
    end

    Caller <-->|"PSTN Voice"| ViCPaaS
    ViCPaaS -->|"Pingback / Transfer Decision (HTTPS)"| Tunnel
    Tunnel --> HTTP
    HTTP -->|"AuthToken / Start_Streaming / OBD APIs"| ViCPaaS
    ViCPaaS <-->|"Bidirectional Audio (WSS)"| Tunnel
    Tunnel <--> WS
    WS <--> Serializer
    Serializer <--> Pipeline
    Pipeline -->|"8 kHz PCM16"| SarvamSTT
    SarvamSTT -->|"Transcript"| Gemini
    Gemini -->|"Reply Text"| SarvamTTS
    SarvamTTS -->|"Audio Frames"| Pipeline
    ViCPaaS -.->|"Dial Block / Transfer (Merge to: caller)"| HumanAgent
    Caller <===>|"2-Way Merged Audio"| HumanAgent
```

---

## 2. Repository & File Map

All VI/Prudent integration code lives inside `sarvam/realtime-voice/prd-pipecat/`:

| File | Purpose |
| :--- | :--- |
| [`main.py`](../main.py) | FastAPI app, `prudent_router` (`/api/prudent/*`), `router` (`/prd/*`), pingback handler (`handle_prudent_pingback`), OBD initiator (`initiate_prudent_obd`), transfer decision API (`api_vi_transfer_decision`), and WebSocket handler (`prudent_websocket_handler`). |
| [`prudent_streaming.py`](../prudent_streaming.py) | `PrudentStreamingFrameSerializer` (converts between Pipecat frames and VI JSON/Base64 PCM16 messages) and `wait_for_prudent_start` (normalizes VI's `connected`/`start` WebSocket handshake). |
| [`prudent_ibd.py`](../prudent_ibd.py) | `PrudentStreamingApiClient` — calls VI's `/api/v1/streamingapi/RequestToken`, `Start_Streaming`, and `Stop_Streaming` for Inbound (IBD) calls. |
| [`prudent_obd.py`](../prudent_obd.py) | `PrudentObdClient` — calls VI's `/api/v1/obdcampaignapi/AuthToken`, `createCampaign`, and `staticCampaignDataIngestion` for Outbound (OBD) calls with Flow. |
| [`prudent_ctc.py`](../prudent_ctc.py) | `PrudentCpaasClient` — calls VI's `/api/v1/clicktocall/AuthToken` and `initiate-call` when `PRUDENT_CALL_MODE` is not `obd`. |
| [`call_control.py`](../call_control.py) | Parses `[[END_CALL:<reason>]]` and `[[TRANSFER_CALL:<number>]]` markers from LLM output, waits for TTS to finish speaking, and triggers call end or transfer. |
| [`compat_store.py`](../compat_store.py) | Manages `CALL_STATUS_MAP` in memory and persists it to `data/_call_status.json` to correlate pingbacks, OBD campaigns, WebSocket sessions, and transfer decisions. |
| [`agent_catalog.py`](../agent_catalog.py) & [`agent_profiles.py`](../agent_profiles.py) | Agent definitions, DNI-to-agent mapping, system prompts, preferred starting languages, and opening line templates. |
| [`call_capture.py`](../call_capture.py) | `CallRecorder` — saves per-call transcripts/metadata to `data/calls/<call_id>.json` and audio recordings to `data/recordings/`. |
| [`deploy-uat.ps1`](../deploy-uat.ps1), [`stop-uat.ps1`](../stop-uat.ps1), [`watchdog-uat.ps1`](../watchdog-uat.ps1) | Windows UAT deployment, service stop, and watchdog scripts. |

---

## 3. Call Flows

### 3.1 Inbound Call Flow (IBD)

For inbound calls, VI sends a **Pingback** HTTP request when a caller dials your DNI. The backend then programmatically calls VI's **Streaming API (`Start_Streaming`)**, instructing VI to open a bidirectional WebSocket to `/prd/ws`.

```mermaid
sequenceDiagram
    autonumber
    actor Caller as Caller (PSTN)
    participant VI as VI CPaaS
    participant API as FastAPI (main.py)
    participant StreamAPI as VI Streaming API
    participant Pipe as Pipecat Pipeline

    Caller->>VI: Dials helpline DNI (e.g. PRUDENT_IBD_DNI)
    VI->>API: GET/POST /api/ibd/pingback (CALL_ID, DNI, A_PARTY_NO, SERVICE_TYPE="IBD")
    API->>API: Store call in CALL_STATUS_MAP (mode="ibd")
    API-->>VI: 200 OK {"status": "success", "call_id": "..."}
    API->>StreamAPI: POST /api/v1/streamingapi/RequestToken (cached 24h)
    API->>StreamAPI: POST /api/v1/streamingapi/Start_Streaming\n(call_id, websocket_url="wss://<SERVER_URL>/prd/ws", streaming_type="Bidirectional")
    VI->>API: Opens WSS /prd/ws
    API->>API: wait_for_prudent_start() reads "connected" -> "start"
    API->>Pipe: Resolve agent by DNI / PRUDENT_IBD_AGENT_ID & start pipeline
    Pipe-->>VI: Stream opening greeting (PCM16 8 kHz)
    VI-->>Caller: Plays greeting & starts 2-way conversation
```

**Key implementation details:**
- `_IBD_STREAMING_STARTED` (in-memory set in `main.py`) prevents duplicate `Start_Streaming` calls for the same `call_id`.
- `handle_prudent_pingback()` detects IBD if `flow_hint == "ibd"`, `"ibd"` is in the URL path, `SERVICE_TYPE == "IBD"`, or `"INCOMING"` is in `SERVICE_TYPE`.
- `PrudentStreamingApiClient` caches the bearer token until 60 seconds before expiry and automatically refreshes on HTTP `401`, `403`, or `406`.

---

### 3.2 Outbound Call Flow (OBD — `PRUDENT_CALL_MODE=obd`)

When `PRUDENT_CALL_MODE=obd` (default in `.env.example`), `POST /api/prudent/initiate` creates a short-lived VI OBD campaign bound to an encrypted VI Flow ID (`PRUDENT_OBD_FLOW_ID`) and ingests the target phone number.

```mermaid
sequenceDiagram
    autonumber
    participant Client as Dashboard / API Caller
    participant API as FastAPI (main.py)
    participant OBD as VI OBD Campaign API
    actor User as Recipient (PSTN)
    participant Pipe as Pipecat Pipeline

    Client->>API: POST /api/prudent/initiate {agentId, phone, name, company, language}
    API->>API: Validate PRUDENT_OBD_FLOW_ID (valid Base64) & normalize 10-digit MSISDN
    API->>OBD: POST /api/v1/obdcampaignapi/AuthToken
    API->>OBD: POST /api/v1/obdcampaignapi/createCampaign (flowid, IST time window)
    OBD-->>API: Returns campainKey / campaign_ID
    API->>OBD: POST /api/v1/obdcampaignapi/staticCampaignDataIngestion (campaign_id, dni, msisdn)
    API->>API: Save campaign metadata in CALL_STATUS_MAP (status="dialing", mode="obd")
    OBD-->>User: VI dials recipient's phone
    User->>OBD: Picks up call
    OBD->>API: VI DIY Flow Streaming Block connects WSS /prd/ws
    API->>API: Match CALL_STATUS_MAP by campaignId (from room_id) or newest dialing OBD record
    API->>Pipe: Start pipeline (speaks opening line immediately)
    Pipe-->>User: Two-way voice conversation
```

**Key implementation details:**
- **Base64 Flow ID:** `PRUDENT_OBD_FLOW_ID` must be the exact encrypted Base64 string from the VI portal (including any trailing `=`). `initiate_prudent_obd` validates this with `base64.b64decode(..., validate=True)` before calling VI.
- **MSISDN Normalization:** `_prudent_obd_msisdn()` converts `+91XXXXXXXXXX` (12 digits starting with `91`) into the 10-digit national MSISDN expected by VI's OBD ingestion API.
- **Time Window:** `_india_campaign_window()` schedules the campaign in IST (`UTC+05:30`) for `PRUDENT_OBD_WINDOW_MINUTES` (default `10` minutes).

---

### 3.3 Click-to-Call Flow (CTC — `PRUDENT_CALL_MODE != obd`)

If `PRUDENT_CALL_MODE` is set to anything other than `obd` (e.g., `ctc`), `POST /api/prudent/initiate` uses `PrudentCpaasClient.initiate_call()` to call `/api/v1/clicktocall/initiate-call` with `cli`, `apartyno` (defaults to `PRUDENT_CLI`), `bpartyno` (target `phone`), `reference_id`, `channelflag=0`, `dtmfflag=0`, and `recordingflag=0`.

---

## 4. Human Agent Call Transfer / Forwarding

The LLM can trigger a call transfer by emitting `[[TRANSFER_CALL]]` (uses `PRUDENT_FORWARDING_AGENT_NUMBER`) or `[[TRANSFER_CALL:<phone_number>]]`.

1. **`call_control.py` (`_extract_control_markers`)** strips the marker from spoken text so TTS never reads it aloud, and queues the transfer in `PendingCallEndState`.
2. **Reassurance First:** The pipeline waits until the bot finishes speaking its reassurance sentence (`TTSStoppedFrame` / `BotStoppedSpeakingFrame`).
3. **State Update & Stream Exit:**
   - The call record in `CALL_STATUS_MAP` is updated with `status = "transferred"` and `transferNumber = <10-digit agent number>`.
   - `PrudentStreamingFrameSerializer` sends the VI `exit` event over the WebSocket:
     ```json
     {
       "event": "exit",
       "room_id": "<room_id>",
       "parameters": { ... },
       "exit": { "parameters": { ... } }
     }
     ```
4. **VI Handover (Two Supported Options):**
   - **Option 1 — DIY Flow `Dial` Block:** When the `Streaming` block exits, the VI DIY Flow transitions to a `Dial` block. Configure:
     - **Destination:** Target human agent number
     - **Merge Calls:** Checked (`✓`)
     - **Merge to:** `caller` *(critical for 2-way audio between caller and human agent)*
     - **Call Connected:** `Stop` block *(do **not** use `HangUp` here)*
     - **On Disconnect:** `HangUp` block
   - **Option 2 — Transfer Decision Webhook (`/api/vi/transfer-decision`):** VI queries the backend after streaming ends with `{"Callid": "...", "dni": "...", "cli": "..."}`.
     - If `status == "transferred"` (or `"transfer"` in `endReason` or `transferNumber` is set), backend responds:
       ```json
       { "callstatus": "1", "rm_number": "7977937805" }
       ```
     - Otherwise, backend responds:
       ```json
       { "callstatus": "0" }
       ```

---

## 5. WebSocket Streaming Protocol (`PrudentStreamingFrameSerializer`)

VI CPaaS uses **raw PCM16, 8000 Hz, Mono (1 channel)** audio encoded in Base64 inside JSON WebSocket frames.

### 5.1 Handshake (`wait_for_prudent_start`)
1. VI sends `{"event": "connected", ...}` (ignored while waiting for `start`).
2. VI sends `{"event": "start", "start": {"call_id": "...", "room_id": "...", ...}}`.
3. `wait_for_prudent_start()` normalizes `callSid`, `streamSid` (`room_id`), and `customParameters`.

### 5.2 Inbound Events (VI → Server)
| Event | Action in `PrudentStreamingFrameSerializer.deserialize` |
| :--- | :--- |
| `media` | Base64-decodes `media.payload` into `InputAudioRawFrame` (8 kHz PCM16). |
| `clear` | Emits `InterruptionFrame` to interrupt bot speech. |
| `stop` | Emits `EndFrame` to shut down the Pipecat pipeline. |
| `dtmf` | Logs `dtmf.digit` and `dtmf.duration`. |
| `mark` | Logs `mark.name` (debug). |

### 5.3 Outbound Events (Server → VI)
| Frame / Trigger | JSON Sent to VI |
| :--- | :--- |
| `AudioRawFrame` | Buffers bytes until **`1600` bytes** (~100 ms at 8 kHz PCM16, multiple of 160 bytes), then sends `{"event": "media", "sequence_number": N, "room_id": "...", "media": {"chunk": N, "timestamp": "ms", "payload": "<base64>"}}`. |
| `InterruptionFrame` | Clears `_output_buffer` and sends `{"event": "clear", "room_id": "..."}`. |
| `EndFrame` / `CancelFrame` | Sends `{"event": "exit", "room_id": "...", "parameters": ..., "exit": {"parameters": ...}}`. |

---

## 6. HTTP & WebSocket Endpoints Reference

### HTTP Endpoints (`main.py`)
| Method | Path | Aliases | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | `/prd/health` | Service health check. |
| `GET` / `POST` | `/api/ibd/pingback` | `/api/vi/ibd/pingback`, `/api/prudent/ibd/pingback`, `/ibd/pingback`, `/api/prudent/pingback`, `/api/prudent/ibd/pingback` | Receives VI Pingback events; for IBD, triggers `Start_Streaming`. |
| `POST` | `/api/prudent/initiate` | — | Initiates an OBD campaign (`PRUDENT_CALL_MODE=obd`) or Click-to-Call (`ctc`). |
| `GET` / `POST` | `/api/vi/transfer-decision` | `/api/Data/json`, `/api/data/json`, `/api/prudent/transfer-decision` | Option 2 transfer webhook returning `callstatus` (`"1"`/`"0"`) and `rm_number`. |
| `GET` | `/api/prudent/call-status/{call_sid}` | — | Returns tracked call status from `CALL_STATUS_MAP` (redacts `callConfig`). |
| `GET` | `/api/prudent/config-check` | — | Verifies required `PRUDENT_*` and `SERVER_URL` env vars are set. |

### WebSocket Endpoints (`main.py`)
Primary endpoint: **`WSS /prd/ws`** (also mounted at `/prudent/ws`, `/api/prudent/ws`, `/api/prudent/stream`, `/ws`, `/ws/ibd`, `/ws/obd`, `/ibd`, `/ibd/ws`, `/api/ibd/ws`, `/api/ibd/stream`, `/api/vi/ibd/ws`, `/api/vi/ibd/stream`, `/stream`, `/`).

---

## 7. Environment Variables (`.env`)

Copy [`.env.example`](../.env.example) to `.env` and configure:

| Variable | Example / Default | Description |
| :--- | :--- | :--- |
| `PORT` | `3002` | FastAPI listen port. |
| `DIALER_PROVIDER` | `prudent` | Selects VI CPaaS mode. |
| `SERVER_URL` | `https://your-domain-or-ngrok` | Public HTTPS base URL (used to build `wss://<host>/prd/ws`). |
| `SARVAM_API_KEY` | — | Sarvam AI API key (STT + TTS). |
| `GEMINI_API_KEY` | — | Google Gemini API key (LLM). |
| `PRUDENT_BASE_URL` | `https://cts.myvi.in:8443/Cpaas` | VI CPaaS API base URL. |
| `PRUDENT_USERNAME` / `PRUDENT_PASSWORD` | — | VI CPaaS API credentials. |
| `PRUDENT_CLI` / `PRUDENT_DNI` | — | Caller ID / Dialed Number Identifier. |
| `PRUDENT_CALL_MODE` | `obd` | `obd` for OBD Campaign with Flow; otherwise Click-to-Call. |
| `PRUDENT_OBD_FLOW_ID` | — | Encrypted Base64 Flow ID from VI portal (must include trailing `=`). |
| `PRUDENT_OBD_WINDOW_MINUTES` | `10` | Active campaign window duration in minutes (IST). |
| `PRUDENT_OBD_DIAL_TIMEOUT` | `30` | Ring timeout in seconds. |
| `PRUDENT_IBD_FLOW_ID` | — | Encrypted Flow ID for Inbound flow. |
| `PRUDENT_IBD_DNI` | — | Inbound helpline DNI. |
| `PRUDENT_IBD_AGENT_ID` | `bmc-disaster-helpline` | Default agent ID for inbound calls. |
| `PRUDENT_IBD_LANGUAGE` | *(empty)* | Optional override; leave empty to use the agent's native language. |
| `PRUDENT_IBD_OPENING_LINE` | *(empty)* | Optional override; leave empty to use the agent's template. |
| `PRUDENT_FORWARDING_AGENT_NUMBER` | `9324185585` | Default 10-digit human agent number for transfers. |
| `PRUDENT_STREAMING_SAMPLE_RATE` | `8000` | Audio sample rate (`8000` Hz). |
| `PRUDENT_STREAM_CHUNK_BYTES` | `1600` | Outbound PCM16 chunk size (`1600` bytes = 100 ms). |

---

## 8. Local Setup, Deployment & Testing

### Local Run
```powershell
cd sarvam\realtime-voice\prd-pipecat
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m uvicorn main:app --host 0.0.0.0 --port 3002
```
Expose port `3002` with ngrok/reverse proxy and set `SERVER_URL` in `.env` to the public HTTPS URL.

### Windows UAT Deployment
```powershell
cd sarvam\realtime-voice\prd-pipecat
powershell -ExecutionPolicy Bypass -File .\deploy-uat.ps1
```
- Logs: `logs\uvicorn-uat.out.log`, `logs\uvicorn-uat.err.log`
- PID / State: `run\uvicorn.pid`, `run\service-state.json`
- Stop service: `powershell -ExecutionPolicy Bypass -File .\stop-uat.ps1`

### Verification & Unit Tests
- **Config Check:** `GET http://localhost:3002/api/prudent/config-check`
- **Health Check:** `GET http://localhost:3002/health`
- **Run VI & Call-Control Tests:**
  ```powershell
  .\.venv\Scripts\python.exe -m pytest tests/test_prudent_ibd.py tests/test_call_control.py
  ```

---

## 9. Common Pitfalls & Troubleshooting

1. **OBD fails with `"PRUDENT_OBD_FLOW_ID is not a valid encrypted Base64 Flow ID"`:**  
   Make sure you copied the full Flow ID from VI CPaaS including any trailing `=` padding characters.
2. **Inbound call connects but AI audio never starts:**  
   Check `logs\uvicorn-uat.out.log` for the Pingback log and verify `Start_Streaming` succeeded. Ensure `SERVER_URL` is a public `https://` URL (so `build_websocket_url` produces `wss://.../prd/ws`).
3. **Transfer disconnects instead of bridging caller & human agent:**  
   In VI DIY Flow Builder's `Dial` block, verify **Merge Calls** is checked, **Merge to** is set to `caller`, and **Call Connected** points to a **`Stop`** block (not `HangUp`).
4. **Audio sounds choppy or delayed:**  
   VI requires chunks to be multiples of 160 bytes between 1.6 KB and 50 KB at `8000 Hz` PCM16 mono. Keep `PRUDENT_STREAM_CHUNK_BYTES=1600` and `PRUDENT_STREAMING_SAMPLE_RATE=8000`.

