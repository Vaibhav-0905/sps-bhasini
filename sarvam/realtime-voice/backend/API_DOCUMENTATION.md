# Realtime Voice Agent — API Documentation

> **Version:** 1.0.0  
> **Base URL:** `http://localhost:3002` (local) · Use your ngrok / production URL when deployed  
> **Swagger UI:** `{BASE_URL}/api-docs`  
> **OpenAPI JSON:** `{BASE_URL}/api-docs.json`  
> **Last Updated:** 2 March 2026

---

## Table of Contents

1. [Overview](#1-overview)
2. [Architecture](#2-architecture)
3. [Getting Started](#3-getting-started)
4. [Authentication & Environment](#4-authentication--environment)
5. [API Reference](#5-api-reference)
   - 5.1 [Health Check](#51-health-check)
   - 5.2 [Agents](#52-agents)
   - 5.3 [Users (Contacts)](#53-users-contacts)
   - 5.4 [Twilio Calls](#54-twilio-calls)
   - 5.5 [Twilio Webhooks (Internal)](#55-twilio-webhooks-internal)
   - 5.6 [Call Analysis](#56-call-analysis)
6. [WebSocket — Twilio Media Stream](#6-websocket--twilio-media-stream)
7. [Data Models](#7-data-models)
8. [Error Handling](#8-error-handling)
9. [Supported Languages](#9-supported-languages)
10. [Available Voice Agents](#10-available-voice-agents)
11. [Integration Guide for Actionabl](#11-integration-guide-for-actionabl)

---

## 1. Overview

The **Realtime Voice Agent API** powers AI-driven outbound voice calls. It combines:

| Component          | Technology                         |
|--------------------|------------------------------------|
| **STT**            | Google Cloud Speech-to-Text        |
| **LLM**            | Google Gemini 2.0 Flash (streaming)|
| **TTS**            | Google Cloud Text-to-Speech        |
| **Telephony**      | Twilio Programmable Voice          |
| **Server**         | Node.js + Express                  |
| **Realtime Audio** | WebSocket (Twilio Media Streams)   |

### Key Capabilities

- Manage **voice agents** with customizable personas and system prompts
- Maintain **user/contact databases** per agent with schema-driven fields
- **Initiate outbound calls** via Twilio to any phone number
- **Real-time voice conversation** — STT → LLM → TTS pipeline over WebSocket
- **Post-call analysis** — sentiment, intent detection, outcome classification, agent performance scoring
- Multi-language support with 5 primary voice presets: English, Hindi, Bengali, Tamil, and Telugu

---

## 2. Architecture

### Integration Flow

```
╔══════════════════════════════════════════════════════════════════╗
║  Step 1 — Initiate Call                                          ║
╠══════════════════════════════════════════════════════════════════╣
║                                                                  ║
║  Actionabl ──POST /api/twilio/initiate──► Server ──► Twilio     ║
║    { agentId, userId, phoneNumber,           │                   ║
║      language, callbackUrl }       WebSocket audio stream        ║
║                                    (real-time STT → LLM → TTS)  ║
║                                              │                   ║
║                                         Call ends                ║
║                                              │                   ║
╠══════════════════════════════════════════════════════════════════╣
║  Step 2 — Server auto-processes (no action needed by Actionabl)  ║
╠══════════════════════════════════════════════════════════════════╣
║                                              │                   ║
║                               ┌──────────────┼──────────────┐    ║
║                               │  Auto-saves:                │    ║
║                               │  • WAV recording             │    ║
║                               │  • Call log (JSON transcript)│    ║
║                               │  Auto-runs:                  │    ║
║                               │  • Domain-specific analysis  │    ║
║                               └──────────────┼──────────────┘    ║
║                                              │                   ║
╠══════════════════════════════════════════════════════════════════╣
║  Step 3 — Callback fires to Actionabl                            ║
╠══════════════════════════════════════════════════════════════════╣
║                                              │                   ║
║  Actionabl ◄── POST to callbackUrl ──────────┘                   ║
║    {                                                             ║
║      callSid,                                                    ║
║      recording (base64 WAV),                                     ║
║      classificationId                                            ║
║    }                                                             ║
║                                                                  ║
╠══════════════════════════════════════════════════════════════════╣
║  Step 4 — Fetch analysis (optional, on-demand)                   ║
╠══════════════════════════════════════════════════════════════════╣
║                                                                  ║
║  Actionabl ── GET /api/analysis/calls/{callSid} ──► Server      ║
║                                              │                   ║
║  Actionabl ◄── Full analysis JSON ───────────┘                   ║
║    (sentiment, outcome, score, transcript)                       ║
║                                                                  ║
╚══════════════════════════════════════════════════════════════════╝
```

> **Note:** The callback delivers the WAV recording as a base64 string directly in the JSON payload, so Actionabl receives `callSid`, the audio file, and `classificationId` in a single POST — no additional download step required. Analysis is computed automatically by the server; Actionabl can fetch it any time via `GET /api/analysis/calls/{callSid}`.

---

## 3. Getting Started

### Prerequisites

- **Node.js** ≥ 18
- **Twilio Account** with a phone number
- **Google Cloud** Speech + Text-to-Speech enabled with Application Default Credentials
- **Google Gemini** API key
- **ngrok** (or similar tunnel) for exposing localhost to Twilio

### Installation

```bash
cd sarvam/realtime-voice/backend
npm install
```

### Configuration

Create a `.env` file in the backend directory:

```env
PORT=3002
SERVER_URL=https://your-ngrok-url.ngrok-free.app

# Twilio
TWILIO_ACCOUNT_SID=ACxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_AUTH_TOKEN=xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
TWILIO_FROM_NUMBER=+1xxxxxxxxxx

# AI Services
GOOGLE_APPLICATION_CREDENTIALS=C:\path\to\service-account.json
GEMINI_API_KEY=your-gemini-api-key
```

> **Important:** `SERVER_URL` must be a publicly accessible URL (e.g., via ngrok). Twilio needs to reach your server for webhooks and WebSocket streams.

### Running the Server

```bash
npm start
# or
node server.js
```

You will see:

```
🚀 Realtime Voice Agent API running on http://localhost:3002
📄 Swagger UI:        http://localhost:3002/api-docs
📋 OpenAPI JSON:      http://localhost:3002/api-docs.json
📊 Call Analysis:     http://localhost:3002/api/analysis/calls
🔌 Twilio WS Stream:  ws://localhost:3002/api/twilio/stream
```

---

## 4. Authentication & Environment

This API currently has **no authentication layer** — it is designed for internal / VPN-protected use. All service credentials are managed via environment variables on the server side.

| Variable                     | Required | Description                                    |
|------------------------------|----------|------------------------------------------------|
| `PORT`                       | No       | Server port (default: `3002`)                  |
| `SERVER_URL`                 | **Yes**  | Public URL (ngrok) for Twilio webhooks         |
| `TWILIO_ACCOUNT_SID`         | **Yes**  | Twilio Account SID                             |
| `TWILIO_AUTH_TOKEN`          | **Yes**  | Twilio Auth Token                              |
| `TWILIO_FROM_NUMBER`         | **Yes**  | Twilio phone number (E.164)                    |
| `GOOGLE_APPLICATION_CREDENTIALS` | **Yes** | Path to your Google Cloud service-account JSON |
| `GEMINI_API_KEY`             | **Yes**  | Google Gemini API key (LLM)                    |
| `GOOGLE_STT_MODELS`          | No       | Comma-separated STT fallbacks (default: `latest_short,default`) |
| `GOOGLE_TTS_VOICE_NAME`      | No       | Override Google TTS voice name for all languages |
| `GOOGLE_TTS_VOICE_<LANG>`    | No       | Per-language TTS voice override, e.g. `GOOGLE_TTS_VOICE_EN_IN` |
| `VOICE_TTS_PACE`             | No       | TTS speech pace (default: `1.0`)               |
| `VOICE_LLM_MAX_OUTPUT_TOKENS`| No       | Max LLM output tokens (default: `200`)         |
| `VOICE_LLM_TEMPERATURE`      | No       | LLM temperature (default: `0.7`)               |
| `VOICE_RMS_THRESHOLD`        | No       | Audio RMS threshold for speech detection (`300`)|
| `VOICE_SILENCE_AFTER_MS`     | No       | Silence duration to trigger processing (`500`) |
| `VOICE_IDLE_SILENCE_MS`      | No       | Idle timeout before re-engagement (`6000`)     |

---

## 5. API Reference

### Content Type

All REST endpoints accept and return `application/json` unless otherwise noted.

---

### 5.1 Health Check

#### `GET /health`

Returns server status and uptime.

**Response `200 OK`**

```json
{
  "status": "ok",
  "uptime": 1234.567
}
```

---

### 5.2 Agents

Agents represent AI voice personas. Each agent has a system prompt, language, voice, and an associated user database schema.

---

#### `GET /api/agents`

**List all agents**

Returns a summary of all available voice agents. Heavy fields (`systemPrompt`, `userSchema`, `voiceId`, `userDbFile`) are excluded for brevity.

**Response `200 OK`**

```json
{
  "agents": [
    {
      "id": "sales-outbound",
      "name": "Sales Outbound Agent",
      "description": "Calls leads, pitches product features, handles objections...",
      "personaSummary": "Confident, persuasive, and knowledgeable...",
      "category": "Sales",
      "language": "en-IN",
      "icon": "PhoneOutgoing",
      "accentColor": "#3B82F6"
    }
  ]
}
```

| Field            | Type   | Description                              |
|------------------|--------|------------------------------------------|
| `id`             | string | Unique agent identifier                  |
| `name`           | string | Display name                             |
| `description`    | string | What this agent does                     |
| `personaSummary` | string | Agent's conversational personality       |
| `category`       | string | Business category (Sales, Finance, etc.) |
| `language`       | string | Default language code (e.g., `en-IN`)    |
| `icon`           | string | Lucide icon name for UI                  |
| `accentColor`    | string | Hex color for UI theming                 |

---

#### `GET /api/agents/{agentId}`

**Get agent details**

Returns full details of a specific agent, including `systemPrompt`, `userSchema`, and `voiceId`. The internal `userDbFile` field is excluded.

**Path Parameters**

| Parameter | Type   | Required | Description   |
|-----------|--------|----------|---------------|
| `agentId` | string | Yes      | The agent ID  |

**Response `200 OK`**

```json
{
  "agent": {
    "id": "sales-outbound",
    "name": "Sales Outbound Agent",
    "description": "Calls leads, pitches product features...",
    "personaSummary": "Confident, persuasive...",
    "category": "Sales",
    "language": "en-IN",
    "voiceId": "varun",
    "icon": "PhoneOutgoing",
    "accentColor": "#3B82F6",
    "systemPrompt": "You are {{AGENT_NAME}}, a sales representative...",
    "userSchema": {
      "fields": [
        { "key": "name", "label": "Lead Name", "type": "string" },
        { "key": "phone", "label": "Phone", "type": "string" },
        { "key": "company", "label": "Company", "type": "string" },
        { "key": "productInterest", "label": "Product Interest", "type": "string" },
        { "key": "leadScore", "label": "Lead Score", "type": "number" }
      ]
    }
  }
}
```

**Response `404 Not Found`**

```json
{ "error": "Agent not found" }
```

---

#### `PUT /api/agents/{agentId}`

**Update an agent**

Update editable fields of an agent configuration. Only the following fields can be modified:

| Editable Field   | Type   | Description                    |
|------------------|--------|--------------------------------|
| `name`           | string | Agent display name             |
| `description`    | string | Agent description              |
| `personaSummary` | string | Persona description            |
| `category`       | string | Business category              |
| `language`       | string | Default language code          |
| `voiceId`        | string | TTS voice speaker ID           |
| `systemPrompt`   | string | AI system instructions         |
| `accentColor`    | string | UI accent color (hex)          |

> **Forbidden fields** (`id`, `userDbFile`, `userSchema`) cannot be modified and will return a `400` error.

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |

**Request Body**

```json
{
  "name": "Updated Sales Agent",
  "language": "hi-IN",
  "voiceId": "ritu"
}
```

**Response `200 OK`**

```json
{
  "agent": {
    "id": "sales-outbound",
    "name": "Updated Sales Agent",
    "language": "hi-IN",
    "voiceId": "ritu"
  }
}
```

**Error Responses**

| Status | Body                                              | Condition                              |
|--------|---------------------------------------------------|----------------------------------------|
| `400`  | `{ "error": "Field \"id\" cannot be modified" }`  | Attempted to modify a forbidden field  |
| `400`  | `{ "error": "Field \"foo\" is not editable" }`    | Unknown field in payload               |
| `400`  | `{ "error": "No fields provided for update" }`    | Empty request body                     |
| `400`  | `{ "error": "Field \"name\" must be a string" }`  | Non-string value provided              |
| `404`  | `{ "error": "Agent not found" }`                  | Invalid agentId                        |

---

### 5.3 Users (Contacts)

Users are contacts/customers associated with a specific agent. Each agent has its own user schema — the fields differ per agent (e.g., Sales agents have `company` and `leadScore`, Healthcare agents have `doctor` and `appointmentDate`).

> **Base Path:** `/api/agents/{agentId}/users`

---

#### `GET /api/agents/{agentId}/users`

**List users for an agent**

Returns all users (contacts) associated with the given agent.

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |

**Query Parameters**

| Parameter | Type   | Required | Description                                |
|-----------|--------|----------|--------------------------------------------|
| `search`  | string | No       | Case-insensitive search across all fields  |

**Response `200 OK`**

```json
{
  "agentId": "sales-outbound",
  "users": [
    {
      "id": "usr_so_001",
      "name": "Vishal Saxena",
      "phone": "+91-98765-43210",
      "company": "Feat Systems",
      "productInterest": "Enterprise CRM",
      "leadScore": 85
    },
    {
      "id": "usr_so_002",
      "name": "Priya Nair",
      "phone": "+91-87654-32109",
      "company": "GreenLeaf Organics",
      "productInterest": "Inventory Management",
      "leadScore": 62
    }
  ],
  "total": 2
}
```

**Response `404 Not Found`**

```json
{ "error": "Agent not found" }
```

---

#### `GET /api/agents/{agentId}/users/{userId}`

**Get a specific user**

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |
| `userId`  | string | Yes      | The user ID  |

**Response `200 OK`**

```json
{
  "user": {
    "id": "usr_so_001",
    "name": "Vishal Saxena",
    "phone": "+91-98765-43210",
    "company": "Feat Systems",
    "productInterest": "Enterprise CRM",
    "leadScore": 85
  }
}
```

**Error Responses**

| Status | Body                           | Condition               |
|--------|--------------------------------|-------------------------|
| `404`  | `{ "error": "Agent not found" }` | Invalid agentId       |
| `404`  | `{ "error": "User not found" }`  | Invalid userId        |

---

#### `POST /api/agents/{agentId}/users`

**Create a new user**

Creates a new user/contact for the given agent. Field names must match the agent's `userSchema`. Any schema field not provided in the request body will be initialized with a default value (`""` for strings, `0` for numbers).

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |

**Request Body**

The body fields depend on the agent's schema. For `sales-outbound`:

```json
{
  "name": "Rahul Sharma",
  "phone": "+91-99887-76655",
  "company": "TechCore Solutions",
  "productInterest": "AI Analytics",
  "leadScore": 78
}
```

**Response `201 Created`**

```json
{
  "user": {
    "id": "usr_mls2abc_xyz12",
    "name": "Rahul Sharma",
    "phone": "+91-99887-76655",
    "company": "TechCore Solutions",
    "productInterest": "AI Analytics",
    "leadScore": 78
  }
}
```

> The `id` field is auto-generated by the server in the format `usr_{timestamp}_{random}`.

**Error Responses**

| Status | Body                                                         | Condition                        |
|--------|--------------------------------------------------------------|----------------------------------|
| `400`  | `{ "error": "Field \"id\" cannot be modified" }`             | Tried to set `id` manually      |
| `400`  | `{ "error": "Field \"foo\" is not part of this agent schema" }` | Unknown field for this agent  |
| `400`  | `{ "error": "Number fields must contain valid numeric values" }` | Invalid number value          |
| `404`  | `{ "error": "Agent not found" }`                             | Invalid agentId                  |

---

#### `PUT /api/agents/{agentId}/users/{userId}`

**Update a user**

Partially updates an existing user. Only fields present in the request body are modified. Fields must match the agent's `userSchema`.

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |
| `userId`  | string | Yes      | The user ID  |

**Request Body**

```json
{
  "leadScore": 95,
  "productInterest": "Enterprise CRM + AI Module"
}
```

**Response `200 OK`**

```json
{
  "user": {
    "id": "usr_so_001",
    "name": "Vishal Saxena",
    "phone": "+91-98765-43210",
    "company": "Feat Systems",
    "productInterest": "Enterprise CRM + AI Module",
    "leadScore": 95
  }
}
```

**Error Responses**

| Status | Body                                                         | Condition                       |
|--------|--------------------------------------------------------------|---------------------------------|
| `400`  | `{ "error": "Field \"id\" cannot be modified" }`             | Tried to modify `id`            |
| `400`  | `{ "error": "Field \"foo\" is not part of this agent schema" }` | Unknown field                |
| `400`  | `{ "error": "No fields provided for update" }`              | Empty body                      |
| `404`  | `{ "error": "Agent not found" }`                             | Invalid agentId                 |
| `404`  | `{ "error": "User not found" }`                              | Invalid userId                  |

---

#### `DELETE /api/agents/{agentId}/users/{userId}`

**Delete a user**

Permanently removes a user from the agent's contact list.

**Path Parameters**

| Parameter | Type   | Required | Description  |
|-----------|--------|----------|--------------|
| `agentId` | string | Yes      | The agent ID |
| `userId`  | string | Yes      | The user ID  |

**Response `200 OK`**

```json
{
  "deleted": true,
  "user": {
    "id": "usr_so_001",
    "name": "Vishal Saxena",
    "phone": "+91-98765-43210",
    "company": "Feat Systems",
    "productInterest": "Enterprise CRM",
    "leadScore": 85
  }
}
```

**Error Responses**

| Status | Body                              | Condition       |
|--------|-----------------------------------|-----------------|
| `404`  | `{ "error": "Agent not found" }`  | Invalid agentId |
| `404`  | `{ "error": "User not found" }`   | Invalid userId  |

---

### 5.4 Twilio Calls

These are the endpoints you call directly from Actionabl to initiate, track, and end voice calls.

---

#### `POST /api/twilio/initiate`

**Initiate a voice call** ⭐ *Primary Integration Endpoint*

This is the main endpoint for Actionabl. It triggers an outbound Twilio call to the specified phone number using the given agent persona and user context.

**How it works:**
1. Validates the `agentId`, `userId`, and `phoneNumber`
2. Creates a Twilio outbound call
3. Twilio hits the `/api/twilio/twiml` webhook → starts a WebSocket media stream
4. The AI agent conducts the conversation in real-time
5. Call log is saved automatically when the call ends
6. If `callbackUrl` was provided, a POST notification is sent when the call completes

**Tracking call completion:**

> ⚡ **Push (recommended):** Pass an optional `callbackUrl` — the backend will POST `{ callSid, recording (base64 WAV), classificationId }` to it when the call ends.
>
> 🔄 **Poll (fallback):** Use the returned `callSid` to poll `GET /api/twilio/call-status/{callSid}` until `status` is `completed`.

**Request Body**

```json
{
  "agentId": "sales-outbound",
  "userId": "usr_so_001",
  "phoneNumber": "+919876543210",
  "language": "en-IN",
  "callbackUrl": "https://actionabl.example.com/api/webhook/call-complete"
}
```

| Field         | Type   | Required | Description                                    |
|---------------|--------|----------|------------------------------------------------|
| `agentId`     | string | **Yes**  | ID of the voice agent to use                   |
| `userId`      | string | **Yes**  | ID of the user/contact to call                 |
| `phoneNumber` | string | **Yes**  | Phone number in E.164 format                   |
| `language`    | string | No       | Language code (default: `en-IN`). See §9.      |
| `callbackUrl` | string | No       | URL to receive a POST notification when call ends. See [Callback Payload](#callback-payload) below. |

**Response `200 OK`**

```json
{
  "success": true,
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "status": "queued",
  "statusUrl": "https://your-server/api/twilio/call-status/CA1234567890abcdef1234567890abcdef"
}
```

| Field       | Type    | Description                                        |
|-------------|---------|----------------------------------------------------|
| `success`   | boolean | Whether the call was initiated                     |
| `callSid`   | string  | Twilio Call SID — use this to track or end the call |
| `status`    | string  | Initial call status (typically `queued`)            |
| `statusUrl` | string  | URL to poll for real-time call status updates       |

**Error Responses**

| Status | Body                                                           | Condition                              |
|--------|----------------------------------------------------------------|----------------------------------------|
| `400`  | `{ "error": "agentId, userId, and phoneNumber are required" }` | Missing required fields                |
| `404`  | `{ "error": "Agent not found" }`                               | Invalid agentId                        |
| `404`  | `{ "error": "User not found" }`                                | Invalid userId for this agent          |
| `500`  | `{ "error": "Twilio environment variables not configured..." }`| Missing Twilio env vars on server      |
| `500`  | `{ "error": "<twilio error message>" }`                        | Twilio API error (invalid number, etc.)|

**cURL Example**

```bash
curl -X POST http://localhost:3002/api/twilio/initiate \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "sales-outbound",
    "userId": "usr_so_001",
    "phoneNumber": "+919876543210",
    "language": "en-IN",
    "callbackUrl": "https://actionabl.example.com/api/webhook/call-complete"
  }'
```

##### Callback Payload

When the call reaches a terminal state (`completed`, `failed`, `canceled`, `busy`, `no-answer`), the backend will POST this JSON to the provided `callbackUrl`:

```json
{
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "recording": "<base64-encoded WAV audio file>",
  "classificationId": "sales"
}
```

| Field              | Type   | Description                                                                                              |
|--------------------|--------|----------------------------------------------------------------------------------------------------------|
| `callSid`          | string | Twilio Call SID — unique identifier for this call                                                        |
| `recording`        | string | Base64-encoded WAV audio file (8kHz, mono, 16-bit PCM). Decode to get the raw audio. `null` if recording is unavailable. |
| `classificationId` | string | Auto-detected analysis type based on the agent's category (e.g., `sales`, `banking`, `healthcare`, `debt_collection`, `ecommerce`, `education`, `real_estate`, `general`) |

> **Note:** The `recording` field contains the complete WAV file as a base64 string. To get the audio file, base64-decode the string. A 5-minute call produces approximately 4.8 MB WAV → 6.4 MB base64.

---

#### `GET /api/twilio/call-status/{callSid}` 🆕

**Get call status (for polling)**

Returns the current status of a call. Use this to poll whether a call has ended. After initiating a call, poll this endpoint every 5–10 seconds until `isTerminal` is `true`.

Once `analysisReady` is `true`, you can fetch the full analysis from `GET /api/analysis/calls/{callSid}`.

**Path Parameters**

| Parameter | Type   | Required | Description                                      |
|-----------|--------|----------|--------------------------------------------------|
| `callSid` | string | Yes      | The Twilio Call SID (returned from `/initiate`)  |

**Response `200 OK`** (call in progress)

```json
{
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "status": "in-progress",
  "isTerminal": false,
  "analysisReady": false,
  "agentId": "sales-outbound",
  "userId": "usr_so_001",
  "startedAt": "2026-03-02T04:30:00.000Z",
  "updatedAt": "2026-03-02T04:30:15.000Z"
}
```

**Response `200 OK`** (call completed)

```json
{
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "status": "completed",
  "isTerminal": true,
  "analysisReady": true,
  "analysisUrl": "https://your-server/api/analysis/calls/CA1234567890abcdef1234567890abcdef",
  "agentId": "sales-outbound",
  "userId": "usr_so_001",
  "startedAt": "2026-03-02T04:30:00.000Z",
  "updatedAt": "2026-03-02T04:32:22.000Z",
  "durationSeconds": 142
}
```

| Field           | Type    | Description                                                              |
|-----------------|---------|--------------------------------------------------------------------------|
| `callSid`       | string  | Twilio Call SID                                                          |
| `status`        | string  | Current status: `queued`, `ringing`, `in-progress`, `completed`, `failed`, `canceled`, `busy`, `no-answer` |
| `isTerminal`    | boolean | `true` if the call has ended                                             |
| `analysisReady` | boolean | `true` if the call log has been saved and analysis is available           |
| `analysisUrl`   | string  | URL to fetch full call analysis (only present when `analysisReady` is `true`) |
| `agentId`       | string  | Agent ID                                                                 |
| `userId`        | string  | User/contact ID                                                          |
| `startedAt`     | string  | ISO 8601 timestamp when call was initiated                               |
| `updatedAt`     | string  | ISO 8601 timestamp of last status update                                 |
| `durationSeconds` | integer | Call duration (present after call completes)                            |

**Terminal Statuses:**

| Status       | Meaning                                |
|--------------|----------------------------------------|
| `completed`  | Call finished normally                 |
| `failed`     | Call could not connect                 |
| `canceled`   | Call was canceled before connecting    |
| `busy`       | Called number was busy                 |
| `no-answer`  | Called number did not answer           |

**Response `404 Not Found`**

```json
{
  "error": "Call not found or not tracked",
  "callSid": "CAinvalid"
}
```

**cURL Example (polling)**

```bash
# Poll every 5 seconds until isTerminal is true
curl http://localhost:3002/api/twilio/call-status/CA1234567890abcdef1234567890abcdef
```

---

#### `POST /api/twilio/end`

**End an active call**

Terminates a currently active Twilio call by its Call SID.

**Request Body**

```json
{
  "callSid": "CA1234567890abcdef1234567890abcdef"
}
```

| Field     | Type   | Required | Description                |
|-----------|--------|----------|----------------------------|
| `callSid` | string | **Yes**  | The Twilio Call SID to end |

**Response `200 OK`**

```json
{
  "success": true,
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "status": "completed"
}
```

**Error Responses**

| Status | Body                                                           | Condition                       |
|--------|----------------------------------------------------------------|---------------------------------|
| `400`  | `{ "error": "callSid is required" }`                           | Missing callSid                 |
| `500`  | `{ "error": "Twilio environment variables not configured..." }`| Missing Twilio env vars         |
| `500`  | `{ "error": "<twilio error message>" }`                        | Twilio API error                |

**cURL Example**

```bash
curl -X POST http://localhost:3002/api/twilio/end \
  -H "Content-Type: application/json" \
  -d '{ "callSid": "CA1234567890abcdef1234567890abcdef" }'
```

---

### 5.5 Twilio Webhooks (Internal)

> ⚠️ **These endpoints are called by Twilio automatically. Do NOT invoke them from Actionabl.**

---

#### `POST /api/twilio/twiml`

**TwiML webhook**

Called by Twilio when the outbound call connects. Returns TwiML XML that instructs Twilio to open a bidirectional media stream (WebSocket) to the server.

**Query Parameters** (set by the initiate endpoint)

| Parameter  | Type   | Description            |
|------------|--------|------------------------|
| `agentId`  | string | Agent ID               |
| `userId`   | string | User ID                |
| `language` | string | Language code           |

**Response `200 OK`** (`text/xml`)

```xml
<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="wss://your-server/api/twilio/stream">
      <Parameter name="agentId" value="sales-outbound" />
      <Parameter name="userId" value="usr_so_001" />
      <Parameter name="language" value="en-IN" />
    </Stream>
  </Connect>
</Response>
```

---

#### `POST /api/twilio/status`

**Call status webhook**

Receives call status updates from Twilio (`ringing`, `in-progress`, `completed`, `failed`, etc.). Updates the in-memory call status tracker. If a `callbackUrl` was provided during call initiation, a POST notification is fired when the call reaches a terminal state.

**Request Body** (`application/x-www-form-urlencoded`)

| Field          | Type   | Description                     |
|----------------|--------|---------------------------------|
| `CallSid`      | string | Twilio Call SID                 |
| `CallStatus`   | string | Current call status             |
| `CallDuration` | string | Call duration in seconds (on completion) |

**Response:** `200 OK` (empty)

---

### 5.6 Call Analysis

Post-call analytics endpoints. Call logs are saved automatically whenever a call ends. Analysis includes sentiment detection, intent classification, outcome determination, key moments, topic extraction, and agent performance scoring.

---

#### `GET /api/analysis/calls`

**List all recorded calls**

Returns a summary list of all call logs, ordered by most recent first.

**Query Parameters**

| Parameter | Type    | Required | Description                     |
|-----------|---------|----------|---------------------------------|
| `agentId` | string  | No       | Filter by agent ID              |
| `limit`   | integer | No       | Max results (default: `50`)     |

**Response `200 OK`**

```json
{
  "total": 3,
  "calls": [
    {
      "callSid": "CA1234567890abcdef",
      "agentId": "sales-outbound",
      "agentName": "Sales Outbound Agent",
      "userId": "usr_so_001",
      "userName": "Vishal Saxena",
      "language": "en-IN",
      "startedAt": "2026-02-27T04:30:00.000Z",
      "durationSeconds": 142,
      "turnCount": 8,
      "endReason": "agent_goodbye"
    }
  ]
}
```

| Field             | Type    | Description                                          |
|-------------------|---------|------------------------------------------------------|
| `callSid`         | string  | Twilio Call SID (unique identifier)                  |
| `agentId`         | string  | Agent that handled the call                          |
| `agentName`       | string  | Agent display name                                   |
| `userId`          | string  | User/contact that was called                         |
| `userName`        | string  | User display name                                    |
| `language`        | string  | Language used in the call                            |
| `startedAt`       | string  | ISO 8601 timestamp                                   |
| `durationSeconds` | integer | Call duration in seconds                             |
| `turnCount`       | integer | Number of user speaking turns                        |
| `endReason`       | string  | How the call ended (`agent_goodbye`, `call_ended`)   |

---

#### `GET /api/analysis/calls/{callSid}`

**Full analysis of a specific call**

Returns a detailed end-to-end analysis of a single call.

**Path Parameters**

| Parameter | Type   | Required | Description      |
|-----------|--------|----------|------------------|
| `callSid` | string | Yes      | The Call SID     |

**Response `200 OK`**

```json
{
  "metadata": {
    "callSid": "CA1234567890abcdef",
    "agentId": "sales-outbound",
    "userId": "usr_so_001",
    "agentName": "Sales Outbound Agent",
    "userName": "Vishal Saxena",
    "language": "en-IN",
    "startedAt": "2026-02-27T04:30:00.000Z",
    "endedAt": "2026-02-27T04:32:22.000Z",
    "durationSeconds": 142,
    "endReason": "agent_goodbye"
  },
  "summary": "A 2m 22s call with Vishal Saxena handled by Sales Outbound Agent (en-IN). The conversation covered Education & Courses, Fees & Payments. User showed enrollment interest and information request intent with a positive overall sentiment. Outcome: Converted / Agreed. Agent performance score: 85/100 (Grade A).",
  "outcome": {
    "result": "converted",
    "label": "Converted / Agreed"
  },
  "sentiment": {
    "overall": { "label": "Positive", "score": 0.67 },
    "user": { "label": "Positive", "score": 0.75 },
    "agent": { "label": "Positive", "score": 0.60 }
  },
  "conversation": {
    "totalTurns": 16,
    "userTurns": 8,
    "agentTurns": 8,
    "totalWords": 450,
    "userWordCount": 120,
    "agentWordCount": 330,
    "talkRatio": {
      "user": "27%",
      "agent": "73%"
    }
  },
  "userIntents": [
    "enrollment_interest",
    "information_request",
    "payment_inquiry"
  ],
  "topicsDiscussed": [
    "Education & Courses",
    "Fees & Payments",
    "Enrollment & Registration"
  ],
  "keyMoments": [
    {
      "turn": 1,
      "type": "Opening Greeting",
      "speaker": "agent",
      "excerpt": "Good morning! This is Sales Outbound Agent..."
    },
    {
      "turn": 5,
      "type": "User Question",
      "speaker": "user",
      "excerpt": "What is the pricing for the enterprise plan?"
    },
    {
      "turn": 12,
      "type": "User Agreement",
      "speaker": "user",
      "excerpt": "Yes, that sounds great. I would like to proceed."
    }
  ],
  "agentPerformance": {
    "overallScore": 85,
    "grade": "A",
    "metrics": {
      "greeted_properly": true,
      "avg_agent_words_per_turn": 41,
      "avg_user_words_per_turn": 15,
      "user_engagement_ratio": 1.0,
      "conciseness": "On point",
      "total_agent_turns": 8,
      "total_user_turns": 8
    }
  },
  "transcript": [
    { "speaker": "agent", "text": "Good morning! This is Sales Outbound Agent..." },
    { "speaker": "user", "text": "Hello, yes?" },
    { "speaker": "agent", "text": "I'm calling about your interest in our CRM solution..." }
  ]
}
```

**Analysis Fields Explained**

| Section             | Description                                                                         |
|---------------------|-------------------------------------------------------------------------------------|
| `metadata`          | Call identifiers, timing, and duration                                              |
| `summary`           | Auto-generated natural language summary of the call                                 |
| `outcome`           | Call result classification (see Outcome Types below)                                |
| `sentiment`         | Sentiment per speaker + overall. Score range: `-1.0` to `1.0`                       |
| `conversation`      | Turn counts, word counts, and talk ratio                                            |
| `userIntents`       | Detected user intents (see Intent Types below)                                      |
| `topicsDiscussed`   | Conversation topics (see Topic Categories below)                                    |
| `keyMoments`        | Notable moments: agreements, objections, questions, greetings, closings (max 10)    |
| `agentPerformance`  | Performance score (0–100), letter grade (A–D), and detailed metrics                 |
| `transcript`        | Full conversation transcript                                                        |

**Outcome Types**

| Value                | Label                    | Description                          |
|----------------------|--------------------------|--------------------------------------|
| `converted`          | Converted / Agreed       | User agreed to the proposed action   |
| `callback_requested` | Callback Requested       | User asked to be called back later   |
| `not_interested`     | Not Interested           | User declined                        |
| `info_provided`      | Information Provided     | Informational call, no commitment    |
| `voicemail`          | Voicemail / No Response  | No user dialogue recorded            |
| `unknown`            | Undetermined             | Could not classify                   |

**Intent Types**

| Intent                    | Trigger Keywords (examples)                                    |
|---------------------------|----------------------------------------------------------------|
| `enrollment_interest`     | enroll, register, admission, apply, join, sign up              |
| `payment_inquiry`         | pay, fee, price, cost, installment, EMI                        |
| `information_request`     | information, details, tell me, explain, what is                |
| `objection`               | busy, not interested, later, call back, no time                |
| `appointment_scheduling`  | schedule, appointment, meeting, available                      |
| `complaint`               | complaint, problem, issue, wrong, not working                  |
| `confirmation`            | confirm, sure, yes, done, agreed                               |
| `disconnection_request`   | hang up, end call, bye, stop calling                           |

**Topic Categories**

| Topic                         | Keywords                                          |
|-------------------------------|---------------------------------------------------|
| Education & Courses           | course, program, curriculum, class, training      |
| Fees & Payments               | fee, pay, payment, cost, price, installment       |
| Enrollment & Registration     | enroll, register, admission, apply, join          |
| Schedule & Timing             | schedule, time, date, batch, timing, start        |
| Location & Mode               | online, offline, location, center, campus         |
| Eligibility & Requirements    | eligible, qualification, requirement, criteria    |
| Support & Assistance          | help, support, assist, doubt, query               |

**Agent Performance Grading**

| Grade | Score Range | Description |
|-------|-------------|-------------|
| A     | 80–100      | Excellent   |
| B     | 65–79       | Good        |
| C     | 50–64       | Average     |
| D     | 0–49        | Needs work  |

**Response `404 Not Found`**

```json
{
  "error": "Call log not found",
  "callSid": "CAinvalid"
}
```

---

#### `POST /api/analysis/analyze` ⭐ *Classified Analysis Endpoint*

**Run classified analysis on a call recording**

This is the **classified analysis endpoint** for Actionabl. It takes the `callSid` of a completed call, finds the stored WAV recording on the server, **re-transcribes** it via Google STT for higher accuracy, and runs domain-specific analysis. This runs automatically after every call, but can also be called on-demand to re-analyze with a different classification.

**How it works internally:**
1. Receives `callSid` + optional `classificationId`
2. Finds the stored WAV recording at `data/recordings/{callSid}.wav`
3. Sends the full WAV to Google STT → gets high-quality transcript
4. Runs domain-specific analysis (uses classification-specific keywords, intents, outcomes)
5. Returns full analysis JSON

> ⚡ **Note:** This analysis runs **automatically** after every call. Actionabl receives the recording directly in the callback. Use this endpoint only to **re-analyze** a call with a different `classificationId`.

**Request Body**

```json
{
  "callSid": "CA1234567890abcdef",
  "classificationId": "sales"
}
```

| Field              | Type   | Required | Description                                                     |
|--------------------|--------|----------|-----------------------------------------------------------------|
| `callSid`          | string | **Yes**  | The CallSid of the completed call (received in callback or initiate response) |
| `classificationId` | string | No       | Domain type for analysis. If omitted, auto-detected from agent category. See `GET /api/analysis/types` for available options. |

**Response `200 OK`**

Returns the same analysis structure as `GET /api/analysis/calls/{callSid}` (see above), plus:

| Extra Field                          | Type   | Description                                              |
|--------------------------------------|--------|----------------------------------------------------------|
| `metadata.transcriptionSource`       | string | `"recording_retranscribed"` or `"call_log"` (fallback)    |
| `metadata.recordingUrl`              | string | URL to the WAV recording for playback                    |
| `sentiment.reTranscribed`            | object | Sentiment from re-transcribed text (if available)        |
| `userIntents[].source`               | string | `"retranscription"` if detected from re-transcribed text |
| `topicsDiscussed[].source`           | string | `"retranscription"` if detected from re-transcribed text |

**Error Responses**

| Status | Body                                                          | Condition                          |
|--------|---------------------------------------------------------------|------------------------------------|
| `400`  | `{ "error": "callSid is required" }`                          | Missing callSid                    |
| `400`  | `{ "error": "Invalid classificationId: ..." }`                | Unknown classification type        |
| `404`  | `{ "error": "Call log not found" }`                           | No call log exists for this callSid|

**cURL Example**

```bash
curl -X POST http://localhost:3002/api/analysis/analyze \
  -H "Content-Type: application/json" \
  -d '{ "callSid": "CA1234567890abcdef", "classificationId": "sales" }'
```

---

#### `GET /api/analysis/overview`

**Aggregate overview across all calls**

Returns aggregate statistics across all recorded calls.

**Query Parameters**

| Parameter | Type   | Required | Description         |
|-----------|--------|----------|---------------------|
| `agentId` | string | No       | Filter by agent ID  |

**Response `200 OK`**

```json
{
  "totalCalls": 25,
  "avgDurationSeconds": 98,
  "avgDurationFormatted": "1m 38s",
  "conversionRate": "32%",
  "outcomeDistribution": [
    { "label": "Information Provided", "count": 10, "pct": "40%" },
    { "label": "Converted / Agreed", "count": 8, "pct": "32%" },
    { "label": "Callback Requested", "count": 4, "pct": "16%" },
    { "label": "Not Interested", "count": 3, "pct": "12%" }
  ],
  "sentimentDistribution": [
    { "label": "Positive", "count": 12, "pct": "48%" },
    { "label": "Mixed", "count": 8, "pct": "32%" },
    { "label": "Neutral", "count": 5, "pct": "20%" }
  ],
  "agentPerformance": {
    "averageScore": 72,
    "averageGrade": "B",
    "gradeDistribution": { "A": 8, "B": 10, "C": 5, "D": 2 }
  },
  "topIntents": [
    { "intent": "information request", "count": 18 },
    { "intent": "enrollment interest", "count": 12 },
    { "intent": "payment inquiry", "count": 8 }
  ],
  "topTopics": [
    { "topic": "Education & Courses", "count": 15 },
    { "topic": "Fees & Payments", "count": 12 },
    { "topic": "Support & Assistance", "count": 7 }
  ]
}
```

**Response when no calls exist:**

```json
{
  "totalCalls": 0,
  "message": "No call data available yet."
}
```

---

## 6. WebSocket — Twilio Media Stream

**Endpoint:** `ws://{SERVER_URL}/api/twilio/stream`

> ⚠️ **This is used internally by Twilio.** You do not connect to this directly. Twilio opens this WebSocket automatically when a call connects via the TwiML response.

### Stream Lifecycle

1. **`connected`** — WebSocket connected, protocol negotiated
2. **`start`** — Stream begins; custom parameters (`agentId`, `userId`, `language`) received
3. **`media`** — Continuous audio frames (µ-law 8kHz) from the phone call
4. **`mark`** — Mark event indicating TTS audio has finished playing
5. **`stop`** — Stream ended (call completed or dropped)

### Real-time Pipeline

```
Phone Audio → µ-law → PCM → WAV → Sarvam STT → Transcript
    → Gemini LLM (streaming) → Response sentences
        → Sarvam TTS (pipelined) → µ-law → Twilio → Phone Speaker
```

### Voice Activity Detection

| Parameter               | Default | Description                                    |
|-------------------------|---------|------------------------------------------------|
| `VOICE_RMS_THRESHOLD`   | 300     | RMS level to consider as speech                |
| `VOICE_SILENCE_AFTER_MS`| 500     | Silence duration to trigger STT processing     |
| `VOICE_MIN_SPEECH_CHUNKS`| 5      | Minimum audio chunks before processing         |
| `VOICE_IDLE_SILENCE_MS` | 6000    | Idle timeout before agent re-engages           |
| `VOICE_MAX_IDLE_REENGAGEMENTS` | 3 | Max re-engagement attempts before LLM says goodbye |

### Auto Hang-up

The agent ends the call only when the LLM includes the `[END_CALL]` token in its response. This happens when:
- The **user** explicitly says goodbye (e.g., "bye", "I have to go", "that's all")
- The user has been **unresponsive** after multiple idle re-engagement attempts (the LLM decides to say goodbye naturally)

The agent will **never** end the call on its own initiative — it always uses `[CONTINUE]` and waits for the user.

### Call Logging

Every call is automatically saved to `data/calls/{callSid}.json` with full dialogue, timing, and metadata. These logs drive the Analysis API.

---

## 7. Data Models

### Agent Object

```json
{
  "id": "sales-outbound",
  "name": "Sales Outbound Agent",
  "description": "Calls leads, pitches product features...",
  "personaSummary": "Confident, persuasive...",
  "category": "Sales",
  "language": "en-IN",
  "voiceId": "varun",
  "icon": "PhoneOutgoing",
  "accentColor": "#3B82F6",
  "systemPrompt": "You are {{AGENT_NAME}}...",
  "userDbFile": "sales-outbound.json",
  "userSchema": {
    "fields": [
      { "key": "name", "label": "Lead Name", "type": "string" },
      { "key": "leadScore", "label": "Lead Score", "type": "number" }
    ]
  }
}
```

> `userDbFile` and `userSchema` are internal — `userDbFile` is never exposed via the API. `userSchema` is available in the GET agent detail endpoint.

### User Object

User fields are **dynamic** — they depend on the agent's `userSchema`. Every user always has an auto-generated `id` field.

### Call Log Object

```json
{
  "callSid": "CA...",
  "agentId": "sales-outbound",
  "userId": "usr_so_001",
  "agentName": "Sales Outbound Agent",
  "userName": "Vishal Saxena",
  "language": "en-IN",
  "startedAt": "2026-02-27T04:30:00.000Z",
  "endedAt": "2026-02-27T04:32:22.000Z",
  "durationSeconds": 142,
  "endReason": "agent_goodbye",
  "turnCount": 8,
  "dialogue": [
    { "speaker": "agent", "text": "Good morning..." },
    { "speaker": "user", "text": "Hello?" }
  ]
}
```

---

## 8. Error Handling

All errors return JSON in the following format:

```json
{
  "error": "Human-readable error message"
}
```

### HTTP Status Codes

| Status | Meaning           | When                                              |
|--------|-------------------|----------------------------------------------------|
| `200`  | OK                | Successful request                                 |
| `201`  | Created           | Resource created (POST /users)                     |
| `400`  | Bad Request       | Missing/invalid fields, schema violations          |
| `404`  | Not Found         | Agent, user, or call log not found                 |
| `500`  | Server Error      | Twilio config errors, internal exceptions          |

### Global Error Handler

Uncaught exceptions return:

```json
{
  "error": "Internal server error"
}
```

---

## 9. Supported Languages

The backend validates these supported languages for STT, TTS, and conversation. The primary premium voice defaults are configured for English, Hindi, Bengali, Tamil, and Telugu.

| Code    | Language   |
|---------|------------|
| `en-IN` | English    |
| `hi-IN` | Hindi      |
| `bn-IN` | Bengali    |
| `gu-IN` | Gujarati   |
| `kn-IN` | Kannada    |
| `ml-IN` | Malayalam  |
| `mr-IN` | Marathi    |
| `od-IN` | Odia       |
| `pa-IN` | Punjabi    |
| `ta-IN` | Tamil      |
| `te-IN` | Telugu     |

Recommended primary languages with tuned premium defaults:

| Code    | Default Premium Voice |
|---------|-----------------------|
| `en-IN` | `en-IN-Chirp3-HD-Sulafat` / `en-IN-Chirp3-HD-Schedar` |
| `hi-IN` | `hi-IN-Chirp3-HD-Sulafat` / `hi-IN-Chirp3-HD-Schedar` |
| `bn-IN` | `bn-IN-Chirp3-HD-Sulafat` / `bn-IN-Chirp3-HD-Schedar` |
| `ta-IN` | `ta-IN-Chirp3-HD-Sulafat` / `ta-IN-Chirp3-HD-Schedar` |
| `te-IN` | `te-IN-Chirp3-HD-Sulafat` / `te-IN-Chirp3-HD-Schedar` |

Pass the language code in the `language` field when initiating a call. The LLM is instructed to respond exclusively in the selected language, and the TTS layer now prefers the tuned premium voices above when available.

---

## 10. Available Voice Agents

| Agent ID                  | Name                           | Category     | Default Language |
|---------------------------|--------------------------------|--------------|------------------|
| `sales-outbound`          | Sales Outbound Agent           | Sales        | `en-IN`          |
| `debt-collection`         | Debt Collection Agent          | Finance      | `hi-IN`          |
| `ecommerce-support`       | E-commerce Support Agent       | Retail       | `en-IN`          |
| `it-helpdesk`             | IT Helpdesk Agent              | IT           | `en-IN`          |
| `healthcare-appointment`  | Healthcare Appointment Agent   | Healthcare   | `en-IN`          |
| `real-estate`             | Real Estate Agent              | Real Estate  | `en-IN`          |
| `insurance-claims`        | Insurance Claims Agent         | Insurance    | `en-IN`          |
| `restaurant-reservation`  | Restaurant Reservation Agent   | Hospitality  | `en-IN`          |
| `education-enrollment`    | Education Enrollment Agent     | Education    | `en-IN`          |
| `banking-support`         | Banking Support Agent          | Banking      | `en-IN`          |

### Agent-Specific User Schemas

Each agent has a different user schema. Here are the fields for each:

<details>
<summary><strong>sales-outbound</strong> — Lead Name, Phone, Company, Product Interest, Lead Score</summary>

| Key               | Label            | Type   |
|-------------------|------------------|--------|
| `name`            | Lead Name        | string |
| `phone`           | Phone            | string |
| `company`         | Company          | string |
| `productInterest` | Product Interest | string |
| `leadScore`       | Lead Score       | number |
</details>

<details>
<summary><strong>debt-collection</strong> — Borrower Name, Phone, Loan ID, Amount Due, Due Date, Payment Status</summary>

| Key              | Label             | Type   |
|------------------|-------------------|--------|
| `name`           | Borrower Name     | string |
| `phone`          | Phone             | string |
| `loanId`         | Loan ID           | string |
| `amountDue`      | Amount Due (₹)    | number |
| `dueDate`        | Due Date          | string |
| `paymentStatus`  | Payment Status    | string |
</details>

<details>
<summary><strong>ecommerce-support</strong> — Customer Name, Phone, Order ID, Product, Order Status, Delivery Date</summary>

| Key            | Label          | Type   |
|----------------|----------------|--------|
| `name`         | Customer Name  | string |
| `phone`        | Phone          | string |
| `orderId`      | Order ID       | string |
| `product`      | Product        | string |
| `orderStatus`  | Order Status   | string |
| `deliveryDate` | Delivery Date  | string |
</details>

<details>
<summary><strong>it-helpdesk</strong> — Employee Name, Phone, Employee ID, Department, Issue Type, Priority</summary>

| Key          | Label         | Type   |
|--------------|---------------|--------|
| `name`       | Employee Name | string |
| `phone`      | Phone         | string |
| `employeeId` | Employee ID   | string |
| `department` | Department    | string |
| `issueType`  | Issue Type    | string |
| `priority`   | Priority      | string |
</details>

<details>
<summary><strong>healthcare-appointment</strong> — Patient Name, Phone, Patient ID, Doctor, Appointment Date, Department</summary>

| Key               | Label             | Type   |
|-------------------|--------------------|--------|
| `name`            | Patient Name       | string |
| `phone`           | Phone              | string |
| `patientId`       | Patient ID         | string |
| `doctor`          | Doctor             | string |
| `appointmentDate` | Appointment Date   | string |
| `department`      | Department         | string |
</details>

<details>
<summary><strong>real-estate</strong> — Prospect Name, Phone, Property Interest, Budget Range, Preferred Location, Visit Date</summary>

| Key                 | Label              | Type   |
|---------------------|--------------------|--------|
| `name`              | Prospect Name      | string |
| `phone`             | Phone              | string |
| `propertyInterest`  | Property Interest  | string |
| `budgetRange`       | Budget Range       | string |
| `preferredLocation` | Preferred Location | string |
| `visitDate`         | Visit Date         | string |
</details>

<details>
<summary><strong>insurance-claims</strong> — Policyholder Name, Phone, Policy ID, Claim Type, Claim Amount, Status</summary>

| Key           | Label              | Type   |
|---------------|--------------------|--------|
| `name`        | Policyholder Name  | string |
| `phone`       | Phone              | string |
| `policyId`    | Policy ID          | string |
| `claimType`   | Claim Type         | string |
| `claimAmount` | Claim Amount (₹)   | number |
| `status`      | Status             | string |
</details>

<details>
<summary><strong>restaurant-reservation</strong> — Guest Name, Phone, Party Size, Date, Time, Special Requests</summary>

| Key               | Label            | Type   |
|-------------------|------------------|--------|
| `name`            | Guest Name       | string |
| `phone`           | Phone            | string |
| `partySize`       | Party Size       | number |
| `date`            | Date             | string |
| `time`            | Time             | string |
| `specialRequests` | Special Requests | string |
</details>

<details>
<summary><strong>education-enrollment</strong> — Student Name, Phone, Course Interest, Enrollment Status, Fee Paid, Batch</summary>

| Key                | Label             | Type   |
|--------------------|--------------------|--------|
| `name`             | Student Name       | string |
| `phone`            | Phone              | string |
| `courseInterest`   | Course Interest    | string |
| `enrollmentStatus` | Enrollment Status  | string |
| `feePaid`          | Fee Paid (₹)       | number |
| `batch`            | Batch              | string |
</details>

<details>
<summary><strong>banking-support</strong> — Customer Name, Phone, Account ID, Account Type, Last Transaction, Balance</summary>

| Key               | Label             | Type   |
|-------------------|--------------------|--------|
| `name`            | Customer Name      | string |
| `phone`           | Phone              | string |
| `accountId`       | Account ID         | string |
| `accountType`     | Account Type       | string |
| `lastTransaction` | Last Transaction   | string |
| `balance`         | Balance (₹)        | number |
</details>

---

## 11. Integration Guide for Actionabl

### Typical Workflow

```
1. GET  /api/agents                          → Pick an agent
2. GET  /api/agents/{agentId}                → Review agent details & schema
3. POST /api/agents/{agentId}/users          → Create a contact
4. POST /api/twilio/initiate                 → Start the call (with callbackUrl)
   └── Save the returned `callSid`
5. Wait for callback (recommended) or poll:
   ├── Callback: receives { callSid, recording, classificationId }
   └── Poll: GET /api/twilio/call-status/{callSid} until isTerminal=true
6. POST /api/twilio/end                      → (Optional) End the call early
7. GET  /api/analysis/calls/{callSid}        → Get full call analysis (auto-computed)
8. GET  /api/analysis/overview?agentId=X     → Dashboard-level metrics
```

### Detecting When a Call Ends 🆕

After initiating a call, Actionabl needs to know when the call finishes before proceeding to analysis. There are two approaches:

#### Option A: Polling (simplest)

```bash
# 1. Initiate the call
curl -X POST http://localhost:3002/api/twilio/initiate \
  -H "Content-Type: application/json" \
  -d '{ "agentId": "sales-outbound", "userId": "usr_so_001", "phoneNumber": "+919876543210" }'
# Response: { "callSid": "CA...", "statusUrl": "https://..." }

# 2. Poll every 5-10 seconds
curl http://localhost:3002/api/twilio/call-status/CA...
# While active:  { "status": "in-progress", "isTerminal": false, "analysisReady": false }
# When done:     { "status": "completed",   "isTerminal": true,  "analysisReady": true, "analysisUrl": "..." }

# 3. Fetch analysis
curl http://localhost:3002/api/analysis/calls/CA...
```

#### Option B: Callback (recommended for BPMN processes)

```bash
# 1. Initiate with a callbackUrl
curl -X POST http://localhost:3002/api/twilio/initiate \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "sales-outbound",
    "userId": "usr_so_001",
    "phoneNumber": "+919876543210",
    "callbackUrl": "https://actionabl.example.com/api/webhook/call-complete"
  }'

# 2. Backend automatically POSTs to your callbackUrl when call ends:
# {
#   "callSid": "CA...",
#   "recording": "<base64-encoded WAV audio file>",
#   "classificationId": "sales"
# }

# 3. Actionabl receives the callback with the audio file → can fetch analysis if needed
```

### Quick Start — Making Your First Call

**Step 1: List available agents**

```bash
curl http://localhost:3002/api/agents
```

**Step 2: Get agent details (check the user schema)**

```bash
curl http://localhost:3002/api/agents/sales-outbound
```

**Step 3: Create a contact**

```bash
curl -X POST http://localhost:3002/api/agents/sales-outbound/users \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Test User",
    "phone": "+919876543210",
    "company": "Actionabl",
    "productInterest": "Voice AI",
    "leadScore": 90
  }'
```

Save the returned `id` (e.g., `usr_mls2abc_xyz12`).

**Step 4: Initiate the call**

```bash
curl -X POST http://localhost:3002/api/twilio/initiate \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "sales-outbound",
    "userId": "usr_mls2abc_xyz12",
    "phoneNumber": "+919876543210",
    "language": "en-IN",
    "callbackUrl": "https://your-actionabl-instance.com/webhook/call-done"
  }'
```

Save the returned `callSid`.

**Step 5: Wait for call to end**

```bash
# Option A: Poll
curl http://localhost:3002/api/twilio/call-status/{callSid}
# Wait until "isTerminal": true and "analysisReady": true

# Option B: Your callbackUrl receives a POST automatically
```

**Step 6: Retrieve analysis**

```bash
curl http://localhost:3002/api/analysis/calls/{callSid}
```

### Important Notes

1. **ngrok is required** — Twilio needs to reach your server for webhooks. Set `SERVER_URL` in `.env` to your ngrok URL.
2. **Phone numbers must be in E.164 format** — e.g., `+919876543210` (country code + number, no spaces/dashes).
3. **User schema is agent-specific** — always check the agent's `userSchema` before creating users.
4. **Call analysis is available immediately** after the call ends — the server saves logs automatically.
5. **Language override** — you can pass any supported language code in the `initiate` call to override the agent's default language.
6. **Call status tracking is in-memory** — if the server restarts mid-call, active call statuses are lost. However, completed call logs are persisted to disk and the `/call-status` endpoint will still find them.
7. **callbackUrl must be publicly reachable** — the backend POSTs to it from the server, so it must be accessible (not `localhost` on a different machine).

---

## API Endpoint Summary

| Method   | Endpoint                                    | Tag              | Description                       |
|----------|---------------------------------------------|------------------|-----------------------------------|
| `GET`    | `/health`                                   | Health           | Server health check               |
| `GET`    | `/api/agents`                               | Agents           | List all agents                   |
| `GET`    | `/api/agents/{agentId}`                     | Agents           | Get agent details                 |
| `PUT`    | `/api/agents/{agentId}`                     | Agents           | Update an agent                   |
| `GET`    | `/api/agents/{agentId}/users`               | Users            | List users for agent              |
| `GET`    | `/api/agents/{agentId}/users/{userId}`      | Users            | Get specific user                 |
| `POST`   | `/api/agents/{agentId}/users`               | Users            | Create a user                     |
| `PUT`    | `/api/agents/{agentId}/users/{userId}`      | Users            | Update a user                     |
| `DELETE` | `/api/agents/{agentId}/users/{userId}`      | Users            | Delete a user                     |
| `POST`   | `/api/twilio/initiate`                      | Twilio Calls     | Initiate a call ⭐                 |
| `GET`    | `/api/twilio/call-status/{callSid}`         | Twilio Calls     | Poll call status                  |
| `POST`   | `/api/twilio/end`                           | Twilio Calls     | End an active call                |
| `GET`    | `/api/twilio/recording/{callSid}`           | Twilio Calls     | Download call recording (WAV)     |
| `POST`   | `/api/twilio/twiml`                         | Twilio Webhooks  | TwiML webhook (internal)          |
| `POST`   | `/api/twilio/status`                        | Twilio Webhooks  | Status webhook (internal)         |
| `GET`    | `/api/analysis/calls`                       | Call Analysis    | List all call logs                |
| `GET`    | `/api/analysis/calls/{callSid}`             | Call Analysis    | Full call analysis                |
| `POST`   | `/api/analysis/analyze`                     | Call Analysis    | Re-run classified analysis        |
| `GET`    | `/api/analysis/types`                       | Call Analysis    | List classification types         |
| `GET`    | `/api/analysis/overview`                    | Call Analysis    | Aggregate analytics               |
| `WS`     | `ws://{SERVER_URL}/api/twilio/stream`       | WebSocket        | Twilio media stream (internal)    |

---

> **Document prepared for the Actionabl integration team.**  
> For interactive API exploration, visit the [Swagger UI]({BASE_URL}/api-docs).
