# Vi CPaaS Voice Agent: Complete Architecture & Call Flow Guide

> **Project:** Enterprise Multilingual Voice Agent with Vi CPaaS (Telecom), Sarvam AI (Speech), and Pipecat (Pipeline Engine)  
> **Repository:** `prd-pipecat`  
> **Key Capabilities:** Inbound (IBD), Outbound (OBD), Native Persona Prompts, Real-Time Dynamic Language Switching, and Human Agent Call Transfer with 2-way Audio.

---

## 1. High-Level System Architecture

The following diagram illustrates how all components interact across the telecom cloud, reverse proxy, application server, and speech AI services.

```mermaid
flowchart TB
    subgraph Telecom["Telecom & Public Network"]
        Caller["📱 Citizen / Caller\n(Mobile PSTN)"]
        HumanAgent["📞 Human Agent\n(Phone: 8104153643)"]
        ViCPaaS["☁️ Vi CPaaS Cloud\n• DNI: 8657997158\n• DIY Flow Builder\n• Streaming API\n• Telecom Switch / Bridge"]
    end

    subgraph Edge["Edge / Reverse Proxy"]
        Ngrok["🌐 Ngrok Tunnel\n(Public HTTPS / WSS)\nExposes Port 3002"]
    end

    subgraph Backend["Local Server (FastAPI :3002)"]
        FastAPI["⚡ FastAPI Server (main.py)\n• POST /api/ibd/pingback\n• POST /api/calls/outbound\n• WS /prd/ws"]
        Pipecat["🎙️ Pipecat Pipeline Engine\n• PrudentStreamingFrameSerializer\n• DynamicSarvamReplyLanguageProcessor\n• CallRecorder & Context Manager"]
    end

    subgraph AI["Speech AI & LLM Cloud"]
        SarvamSTT["👂 Sarvam STT\n(Saaras v2 / Multilingual ASR)"]
        LLM["🧠 Gemini / OpenAI LLM\n(Persona & Routing Prompts)"]
        SarvamTTS["🗣️ Sarvam Bulbul TTS\n(PCM16 8000Hz Audio)"]
    end

    %% Inbound / Outbound Calls
    Caller <-->|"1. Voice Call (PSTN)"| ViCPaaS
    ViCPaaS -->|"2. Pingback (HTTP POST)"| Ngrok
    Ngrok -->|"3. Webhook Delivery"| FastAPI
    FastAPI -->|"4. Start_Streaming API"| ViCPaaS
    ViCPaaS <-->|"5. Bidirectional Audio (WSS)"| Ngrok
    Ngrok <-->|"6. WebSocket Frames"| FastAPI
    FastAPI <-->|"7. PCM Audio Frames"| Pipecat

    %% AI Pipeline
    Pipecat -->|"8. Audio In"| SarvamSTT
    SarvamSTT -->|"9. Transcript & Lang"| LLM
    LLM -->|"10. Response Text"| SarvamTTS
    SarvamTTS -->|"11. Synthesized Speech"| Pipecat

    %% Call Forwarding
    ViCPaaS -.->|"12. Dial Block (Merge to caller)"| HumanAgent
    Caller <===>|"13. Two-Way Merged Audio"| HumanAgent
```

---

## 2. Inbound Call Flow (IBD - Inbound Dialing)

### How IBD Works:
1. **Citizen Calls DNI:** Citizen dials the official helpline number `8657997158`.
2. **Vi DIY Inbound Flow Triggers:** Vi CPaaS receives the call on Flow ID `/BZsglr6AF8H74unmx36aA==`.
3. **Pingback to Backend:** Vi CPaaS sends an HTTP POST event to `/api/ibd/pingback`:
   ```json
   {
     "SERVICE_TYPE": "IBD",
     "CALL_ID": "888902760",
     "DNI": "8657997158",
     "A_PARTY_NO": "9324185585",
     "EVENT_TYPE": "Call connected"
   }
   ```
4. **Start Streaming API Triggered:** Backend records the call in memory (`CALL_STATUS_MAP`) and calls Vi CPaaS Streaming API:
   - `POST https://cpaas.myvi.in/api/v1/streamingapi/Start_Streaming`
   - Headers: `AuthToken` from Vi CPaaS RequestToken API
   - Body: `{"Callid": "888902760", "Roomid": "...", "Direction": "Both", "Type": "Websocket", "URL": "wss://<ngrok>/prd/ws"}`
5. **WebSocket Opened:** Vi CPaaS establishes a bidirectional WebSocket connection to `/prd/ws`.
6. **Agent & Language Resolution:**
   - DNI resolves agent: `bmc-disaster-helpline`.
   - Agent profile specifies `preferredLanguage: "mr-IN"`.
   - Agent opening line template resolves:  
     > *"नमस्कार, मुंबई महानगरपालिका डिजास्टर हेल्पलाइन 1916 कडून बोलतोय. सांगा काय झालं आहे."*
7. **Immediate Opening Speech:** Pipecat pipeline streams the Marathi opening greeting to Vi CPaaS, which plays it to the caller.
8. **Dynamic Multilingual Dialogue:**
   - Caller speaks in Marathi, Hindi, English, or Gujarati.
   - Sarvam STT transcribes the speech.
   - `DynamicSarvamReplyLanguageProcessor` detects language switch candidates and automatically adapts the agent's reply language.

```mermaid
sequenceDiagram
    autonumber
    actor Caller as 📱 Citizen (Caller)
    participant Vi as ☁️ Vi CPaaS (DNI 8657997158)
    participant Backend as ⚡ FastAPI Backend
    participant Pipe as 🎙️ Pipecat Pipeline
    participant AI as 🧠 Sarvam AI & LLM

    Caller->>Vi: Dials 8657997158
    Vi->>Backend: POST /api/ibd/pingback (Call connected)
    Backend->>Vi: POST /api/v1/streamingapi/Start_Streaming
    Vi->>Backend: Connects WSS /prd/ws (Bidirectional Audio)
    Backend->>Pipe: Initialize Session (Agent: bmc-disaster-helpline)
    Pipe->>AI: Fetch mr-IN Marathi Persona Opening
    AI-->>Pipe: "नमस्कार, मुंबई महानगरपालिका डिजास्टर हेल्पलाइन..."
    Pipe-->>Vi: Stream PCM16 8000Hz Audio Frame
    Vi-->>Caller: Plays Marathi Greeting
    
    rect rgb(240, 248, 255)
        Note over Caller,AI: Dynamic Multilingual Conversation
        Caller->>Vi: "Mujhe pani ki problem report karni hai" (Hindi)
        Vi->>Pipe: Audio Stream
        Pipe->>AI: STT -> Language detected: hi-IN
        Note over Pipe: DynamicSarvamReplyLanguageProcessor switches to hi-IN
        AI-->>Pipe: TTS in Hindi
        Pipe-->>Vi: Audio Stream in Hindi
        Vi-->>Caller: Plays Hindi Response
    end
```

---

## 3. Outbound Call Flow (OBD - Outbound Dialing)

### How OBD Works:
1. **API Trigger:** Client or Dashboard triggers `POST /api/calls/outbound` with:
   ```json
   {
     "agentId": "bmc-disaster-helpline",
     "phone": "+919324185585",
     "name": "Citizen"
   }
   ```
2. **Vi CPaaS Authentication:** Backend calls Vi CPaaS `/api/v1/obdcampaignapi/AuthToken`.
3. **Campaign Creation:** Backend creates an outbound campaign via `/api/v1/obdcampaignapi/createCampaign` referencing Flow ID `u+DEmlyoR8nCstuQh73a6A==`.
4. **Data Ingestion:** Backend registers the phone number into the campaign via `/api/v1/obdcampaignapi/staticCampaignDataIngestion`.
5. **Vi CPaaS Dials Citizen:** Vi CPaaS dials the citizen's phone number.
6. **Citizen Answers:**
   - As soon as the citizen picks up, Vi CPaaS DIY OBD flow activates the `Streaming` block.
   - Vi CPaaS connects to `/prd/ws`.
7. **Session Correlation:** Backend matches the incoming WebSocket connection to the outbound campaign record in `CALL_STATUS_MAP` using phone number / MSISDN.
8. **Instant Bot Greeting:** In OBD mode, `wait_for_user_first_turn` is set to `False` so the AI agent speaks its opening line immediately upon pickup without awkward dead air.

```mermaid
sequenceDiagram
    autonumber
    participant Client as 🖥️ Web UI / External API
    participant Backend as ⚡ FastAPI Backend
    participant Vi as ☁️ Vi CPaaS Campaign Engine
    actor Caller as 📱 Citizen (Recipient)
    participant Pipe as 🎙️ Pipecat Pipeline
    participant AI as 🧠 Sarvam AI & LLM

    Client->>Backend: POST /api/calls/outbound
    Backend->>Vi: 1. AuthToken -> 2. createCampaign -> 3. staticCampaignDataIngestion
    Vi-->>Caller: Dials Mobile Number (+919324185585)
    Caller->>Vi: Citizen Answers Call
    Vi->>Backend: Connects WSS /prd/ws (via DIY Flow Streaming Block)
    Backend->>Backend: Match campaign record in CALL_STATUS_MAP
    Backend->>Pipe: Start Pipeline (wait_for_user_first_turn = False)
    Pipe->>AI: Synthesize Opening Line
    AI-->>Pipe: TTS Audio Frames
    Pipe-->>Vi: Stream Audio Frame
    Vi-->>Caller: Citizen hears AI agent speak immediately
```

---

## 4. Call Forwarding & Human Agent Transfer

### The Problem Solved:
Previously, when the AI agent triggered a call transfer, either the call disconnected instantly or the caller's audio was not forwarded to the human agent.

### The Solution:
Vi CPaaS DIY Flow Builder provides a `Dial` block. The critical configuration for complete two-way audio is:
- **`Merge Calls (if any)`:** Checked `[✓]`
- **`Merge to`:** `caller`

```mermaid
flowchart TD
    subgraph DIY_Flow["Vi CPaaS DIY Flow Builder Setup"]
        Start["Start Block"] --> Streaming["Streaming Block\n(WebSocket to Backend)"]
        Streaming -->|"On Disconnect / End Stream"| Dial["Dial Block\n• Destination: 8104153643\n• Merge Calls: Checked [✓]\n• Merge to: caller"]
        Dial -->|"Call Connected"| Stop["Stop Block\n(Do NOT use HangUp here)"]
        Dial -->|"On Disconnect"| HangUp["HangUp Block"]
    end
```

### Detailed Sequence of Events:
1. **Handoff Trigger:**
   - Citizen reports an active emergency (e.g. building collapse, wall collapse, gas leak, fire) or asks to speak with a human agent.
   - Disaster Protocol triggers Step 4:
     > *"Okay, [Name], I understand your situation. Please wait a moment while I transfer your call to my co-worker in the Disaster Department. They will assist you further with your emergency. Please stay on the line."*
2. **Bot Finishes Speech & Closes Streaming:**
   - Pipecat ensures the full reassurance sentence is completely spoken and heard by the caller.
   - Backend ends the streaming session (`Stop_Streaming` or marks status as `transferred`).
3. **DIY Flow Transitions to Dial Block:**
   - Vi CPaaS flow moves from `Streaming` block to `Dial` block.
   - Vi CPaaS dials the human agent's phone (`8104153643`).
   - The caller hears ringing on the line.
4. **Human Agent Answers & Audio Merging:**
   - When the human agent answers, Vi CPaaS bridges the calls.
   - Because `Merge to: caller` is configured, the telecom switch connects the citizen's microphone and speaker directly to the human agent's microphone and speaker.
   - Full two-way crystal-clear audio is established.
5. **Call Conclusion:**
   - When the human agent or caller hangs up, the flow routes to `HangUp` and releases both legs.

```mermaid
sequenceDiagram
    autonumber
    actor Caller as 📱 Citizen (Caller)
    participant Vi as ☁️ Vi CPaaS DIY Flow
    participant Pipe as 🎙️ AI Voice Agent
    actor Agent as 📞 Human Agent (8104153643)

    Caller->>Pipe: "Mujhe human agent se baat karni hai"
    Pipe->>Caller: "Kripya line par bane rahein, main aapki call transfer kar raha hoon..."
    Note over Pipe: Speaks reassurance sentence completely
    Pipe->>Vi: End Streaming (Status = transferred)
    Note over Vi: Flow exits Streaming block -> Enters Dial block
    Vi->>Agent: Dials 8104153643
    Note over Caller: Caller hears ringing tone
    Agent->>Vi: Human Agent answers call
    Note over Vi: Merge Calls [✓] & Merge to: caller
    Vi->>Vi: Bridges Caller & Agent Audio Channels
    Caller<====>Agent: 🗣️ Full Two-Way Conversation Between Citizen & Human Agent
    Caller->>Vi: Call Hangup
    Vi->>Vi: Routes to HangUp block -> Call completed
```

---

## 5. Vi CPaaS DIY Flow Builder Settings Reference

| Parameter | Recommended Setting | Rationale |
|---|---|---|
| **Streaming Block URL** | `wss://<ngrok>/prd/ws` | Points to FastAPI WebSocket handler |
| **Streaming Codec / Format** | `PCM16` @ `8000Hz` Mono | Standard telephony sample rate supported by Sarvam AI & Vi CPaaS |
| **Dial Block: Destination** | Dynamic or Fixed (`8104153643`) | Forwards to designated emergency response team |
| **Dial Block: Merge Calls** | `Checked [✓]` | Required to bridge the active caller leg to the dialed agent |
| **Dial Block: Merge to** | `caller` | **CRITICAL:** Ensures two-way audio between caller & human agent |
| **Dial Block: Call Connected**| `Stop` Block | Keeps the call alive during the human conversation |
| **Dial Block: On Disconnect** | `HangUp` Block | Cleanly terminates telecom channels when either party ends call |

---

## 6. Configuration Settings in `.env`

```env
# Vi CPaaS Outbound (OBD)
PRUDENT_CALL_MODE=obd
PRUDENT_OBD_FLOW_ID=u+DEmlyoR8nCstuQh73a6A==
PRUDENT_OBD_AUTH_PATH=/api/v1/obdcampaignapi/AuthToken
PRUDENT_OBD_CREATE_CAMPAIGN_PATH=/api/v1/obdcampaignapi/createCampaign
PRUDENT_OBD_STATIC_DATA_PATH=/api/v1/obdcampaignapi/staticCampaignDataIngestion

# Vi CPaaS Inbound (IBD)
PRUDENT_IBD_FLOW_ID=/BZsglr6AF8H74unmx36aA==
PRUDENT_IBD_DNI=8657997158
PRUDENT_IBD_AGENT_ID=bmc-disaster-helpline
PRUDENT_IBD_LANGUAGE=
PRUDENT_IBD_COMPANY=
PRUDENT_IBD_OPENING_LINE=

# Vi CPaaS Call Forwarding Agent
PRUDENT_FORWARDING_AGENT_NUMBER=8104153643
```

> **Note on Language:** Leaving `PRUDENT_IBD_LANGUAGE` and `PRUDENT_IBD_OPENING_LINE` empty allows the agent to automatically utilize its native configured starting language (`mr-IN` Marathi for BMC Disaster Helpline) and original opening templates without hardcoded overrides.
