# 🎙️ SPS Bhasini — AI-Powered Realtime Voice Agent

> **Production-grade, multilingual outbound voice agent** built on Twilio, Google Cloud AI, and Gemini LLM.  
> Supports **11 Indian languages**, streaming speech recognition and synthesis, barge-in, call recording, and full REST API.

---

## ✨ Features

| Capability | Details |
|---|---|
| 🌐 **11 Indian Languages** | English, Hindi, Bengali, Gujarati, Kannada, Malayalam, Marathi, Odia, Punjabi, Tamil, Telugu |
| 🔄 **Dynamic Language Switching** | Auto-detects caller language mid-conversation and switches voice + model seamlessly |
| ⚡ **Streaming STT + TTS** | Google Cloud streaming Speech-to-Text and Text-to-Speech — sub-second turn latency |
| 🧠 **Gemini LLM** | `gemini-2.0-flash` for ultra-fast, instruction-following response generation |
| 🛑 **Barge-in Detection** | Adaptive RMS-based VAD allows callers to interrupt agent mid-sentence |
| 🎚️ **Gender-locked Voice** | Voice gender is locked at call start and consistent across all language transitions |
| 📞 **Outbound Calls via Twilio** | Automated outbound calling with TwiML media streams |
| 🎙️ **Call Recording** | Mixed user + agent audio saved as WAV with precise timeline alignment |
| 📒 **Call Logging** | Full dialogue transcript, duration, turn count, end reason — stored as JSON |
| 📊 **Call Analysis** | Gemini-powered post-call analysis (sentiment, intent, outcome, performance) |
| 🔌 **REST API + Swagger UI** | Full OpenAPI 3.0 spec, auto-generated interactive docs |

---

## 🏗️ Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                  Outbound Call Flow                          │
│                                                             │
│  POST /api/twilio/initiate                                  │
│        │                                                    │
│        ▼                                                    │
│   Twilio (PSTN) ◄──────────────────────────────────────┐   │
│        │  μ-law audio @ 8kHz                            │   │
│        ▼                                                │   │
│   WebSocket /api/twilio/stream                          │   │
│        │                                                │   │
│   ┌────▼────┐   PCM    ┌──────────────┐                │   │
│   │  VAD /  │─────────►│ Google Cloud │                │   │
│   │  Barge- │ Speech   │    STT       │ Transcript      │   │
│   │  in     │ chunks   │ (streaming)  │──────────────┐  │   │
│   └─────────┘          └──────────────┘              │  │   │
│                                                      ▼  │   │
│                                             ┌──────────┐│   │
│                                             │  Gemini  ││   │
│                                             │ 2.0 Flash│◄┘  │
│                                             │ (stream) │    │
│                                             └────┬─────┘    │
│                                                  │Sentence  │
│                                                  ▼          │
│                                        ┌──────────────┐     │
│                                        │ Google Cloud │     │
│                                        │    TTS       │     │
│                                        │ (streaming)  │     │
│                                        └──────┬───────┘     │
│                                               │μ-law audio  │
│                                               └─────────────┘│
└──────────────────────────────────────────────────────────────┘
```

### Service Map

| Layer | Service | Technology |
|---|---|---|
| **Telephony** | Twilio | TwiML, Media Streams (WebSocket, μ-law @ 8kHz) |
| **STT** | Google Cloud Speech-to-Text | Streaming gRPC, `latest_short` model, multi-language |
| **LLM** | Google Gemini 2.0 Flash | Sentence-streaming, system prompt injection |
| **TTS** | Google Cloud Text-to-Speech | Chirp3-HD voices, streaming, gender-locked |
| **Language Detection** | Custom + Google STT | Confidence-scored, utterance-level switching |
| **Backend** | Node.js + Express | HTTP REST + WebSocket server |

---

## 📁 Project Structure

```
sps-bhasini/
└── sarvam/
    └── realtime-voice/
        └── backend/
            ├── server.js                  # Main entry — Express + WebSocket server
            ├── .env                       # Your environment variables (git-ignored)
            ├── .env.example               # Template with all supported variables
            ├── package.json
            │
            ├── routes/
            │   ├── agents.js              # GET/PATCH /api/agents
            │   ├── users.js               # GET/POST/PATCH /api/agents/:id/users
            │   ├── twilio.js              # POST /api/twilio/initiate, /end, /twiml
            │   └── analysis.js            # GET /api/analysis/calls
            │
            ├── services/
            │   ├── twilioStream.js        # 🔑 Core WebSocket handler — full call lifecycle
            │   ├── voiceAgent.js          # STT, TTS, LLM helper functions
            │   ├── googleCloud.js         # Google STT/TTS client wrappers + voice resolver
            │   ├── sttStreaming.js        # StreamingSTT class (Google Cloud bidirectional stream)
            │   ├── ttsStreaming.js        # StreamingTTS class (Google Cloud streaming synth)
            │   ├── languageConfig.js      # Language codes, labels, greeting templates, voice defaults
            │   └── languageDetector.js    # LanguageDetectionSession — utterance-level lang switching
            │
            └── data/
                ├── agents.json            # Agent personas, prompts, language config
                ├── analysis_types.json    # Domain-specific analysis schema (banking, insurance…)
                ├── calls/                 # Per-call JSON logs (callSid.json)
                ├── recordings/            # Per-call WAV recordings (callSid.wav)
                └── users/                 # Per-agent user/contact databases
```

---

## 🚀 Getting Started

### Prerequisites

- **Node.js** ≥ 18
- **Twilio account** with a phone number and Elastic SIP/PSTN access
- **Google Cloud project** with the following APIs enabled:
  - Cloud Speech-to-Text API
  - Cloud Text-to-Speech API
- **Google Gemini API key** ([Get one here](https://aistudio.google.com/app/apikey))
- A **publicly reachable URL** (ngrok, Cloudflare Tunnel, or a VPS) so Twilio can reach your WebSocket endpoint

### 1. Clone & Install

```bash
cd sarvam/realtime-voice/backend
npm install
```

### 2. Configure Environment

```bash
cp .env.example .env
```

Edit `.env` and fill in all required values (see [Environment Variables](#-environment-variables) below).

### 3. Run the Server

```bash
# Development
npm run dev

# Production
npm start
```

Server starts on `http://0.0.0.0:3002` (or the port set in `.env`).

```
🚀 Realtime Voice Agent API running on http://localhost:3002
🌐 Also accessible on your local network at http://<your-ip-address>:3002
📄 Swagger UI:        http://localhost:3002/api-docs
📋 OpenAPI JSON:      http://localhost:3002/api-docs.json
📊 Call Analysis:     http://localhost:3002/api/analysis/calls
🔌 Twilio WS Stream:  ws://localhost:3002/api/twilio/stream
```

### 4. Expose to the Internet (for local dev)

If running locally, use [ngrok](https://ngrok.com/) or similar:

```bash
ngrok http 3002
```

Set `SERVER_URL` in your `.env` to the HTTPS URL ngrok gives you (e.g. `https://abc123.ngrok.io`).

---

## ⚙️ Environment Variables

All variables are defined in `.env.example`. Key groups:

### Core

| Variable | Description | Example |
|---|---|---|
| `PORT` | Server port | `3002` |
| `SERVER_URL` | Your public HTTPS URL (for TwiML webhooks) | `https://your-domain.com` |

### Twilio

| Variable | Description |
|---|---|
| `TWILIO_ACCOUNT_SID` | Twilio Account SID (`ACxxxxxxx`) |
| `TWILIO_AUTH_TOKEN` | Twilio Auth Token |
| `TWILIO_FROM_NUMBER` | Your Twilio phone number (E.164 format) |

### Google Cloud

| Variable | Description |
|---|---|
| `GOOGLE_APPLICATION_CREDENTIALS` | Path to your service account JSON key file |
| `GOOGLE_STT_MODELS` | Comma-separated model candidates (e.g. `latest_short,default`) |
| `GOOGLE_TTS_VOICE_NAME` | Global voice override (optional) |
| `GOOGLE_TTS_VOICE_<LANG>` | Per-language voice override, e.g. `GOOGLE_TTS_VOICE_HI_IN` |

### Gemini

| Variable | Description |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio API key |
| `GEMINI_MODEL` | Model name (default: `gemini-2.0-flash`) |

### Voice & Streaming

| Variable | Default | Description |
|---|---|---|
| `ENABLE_STREAMING` | `true` | Enable/disable streaming STT+TTS pipeline |
| `VOICE_TTS_PROFILE` | `male` | Default TTS gender (`male` or `female`) |
| `VOICE_TTS_PACE` | `1.0` | TTS speaking rate (0.25–4.0) |
| `VOICE_LLM_TEMPERATURE` | `0.4` | Gemini temperature |
| `VOICE_LLM_MAX_OUTPUT_TOKENS` | `350` | Max LLM tokens per turn |

### Turn Detection / VAD Tuning

| Variable | Default | Description |
|---|---|---|
| `VOICE_RMS_THRESHOLD` | `300` | Minimum RMS to consider as speech |
| `VOICE_SILENCE_AFTER_MS` | `350` | Silence duration before end-of-turn (ms) |
| `VOICE_MIN_SPEECH_CHUNKS` | `3` | Minimum chunks before speech is accepted |
| `VOICE_SPEECH_CONFIRM_CHUNKS` | `4` | Chunks needed to confirm speech start |
| `VOICE_IDLE_SILENCE_MS` | `10000` | Idle timeout before re-engagement prompt |
| `VOICE_MAX_AGENT_SENTENCES` | `4` | Max sentences per agent turn |
| `VOICE_MAX_AGENT_WORDS` | `60` | Max words per agent turn |

### Language Detection

| Variable | Default | Description |
|---|---|---|
| `VOICE_LANG_DETECT_ENABLED` | `true` | Enable auto language detection |
| `VOICE_LANG_DETECT_UTTERANCES` | `2` | Utterances to run detection on |
| `VOICE_LANG_DETECT_CONFIDENCE` | `0.75` | Min confidence score to accept a language switch |

---

## 🌍 Supported Languages

| Code | Language | Script |
|---|---|---|
| `en-IN` | English (India) | Latin |
| `hi-IN` | Hindi | Devanagari |
| `bn-IN` | Bengali | Bengali |
| `gu-IN` | Gujarati | Gujarati |
| `kn-IN` | Kannada | Kannada |
| `ml-IN` | Malayalam | Malayalam |
| `mr-IN` | Marathi | Devanagari |
| `od-IN` | Odia | Odia |
| `pa-IN` | Punjabi | Gurmukhi |
| `ta-IN` | Tamil | Tamil |
| `te-IN` | Telugu | Telugu |
| `dynamic` | Auto-detect caller language | — |

> **Dynamic mode**: The agent detects the caller's language from the first 1–2 utterances and automatically switches voice, STT model, and Gemini prompt language.

---

## 📡 API Reference

Interactive documentation is available at **`/api-docs`** (Swagger UI).

### Agents

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/agents` | List all agents |
| `GET` | `/api/agents/:id` | Get agent by ID |
| `PATCH` | `/api/agents/:id` | Update agent config |

### Users

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/agents/:id/users` | List users for an agent |
| `GET` | `/api/agents/:id/users/:uid` | Get a specific user |
| `POST` | `/api/agents/:id/users` | Create a new user |
| `PATCH` | `/api/agents/:id/users/:uid` | Update a user |

### Twilio Calls

| Method | Endpoint | Description |
|---|---|---|
| `POST` | `/api/twilio/initiate` | Initiate an outbound call |
| `POST` | `/api/twilio/end` | End an active call |
| `GET` | `/api/twilio/recordings/:callSid` | Download call recording (WAV) |

#### Initiate Call — Request Body

```json
{
  "agentId": "agent_001",
  "userId": "user_123",
  "toNumber": "+919876543210",
  "companyName": "Acme Bank",       // optional override
  "personaName": "Priya",           // optional override
  "language": "hi-IN"               // optional override
}
```

### Call Analysis

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/api/analysis/calls` | List all analysed calls |
| `GET` | `/api/analysis/calls/:callSid` | Get analysis for a specific call |
| `POST` | `/api/analysis/calls/:callSid/run` | Trigger analysis on a completed call |

### Webhooks (Twilio-internal)

| Endpoint | Description |
|---|---|
| `POST /api/twilio/twiml` | TwiML webhook — returns `<Stream>` instruction |
| `WS /api/twilio/stream` | WebSocket — receives/sends Twilio media stream |

---

## 🤖 Agent Configuration (`data/agents.json`)

Each agent is a JSON object:

```json
{
  "id": "agent_001",
  "name": "Priya Sharma",
  "personaName": "Priya",
  "companyName": "Acme Bank",
  "bankName": "Acme Bank",
  "language": "dynamic",
  "systemPrompt": "You are Priya, a friendly banking assistant...",
  "userDbFile": "agent_001_users.json",
  "voiceId": "female"
}
```

**Key fields:**

| Field | Description |
|---|---|
| `id` | Unique agent identifier |
| `personaName` | Name the agent speaks as |
| `companyName` | Company referenced in the greeting |
| `language` | Language code or `"dynamic"` for auto-detect |
| `systemPrompt` | Full Gemini system instruction |
| `userDbFile` | Relative path under `data/users/` |
| `voiceId` | Voice persona hint (`male`, `female`, or named alias like `kabir`) |

---

## 🔧 Core Services

### `twilioStream.js` — Call Lifecycle Controller
The heart of the agent. Manages the WebSocket connection from Twilio and orchestrates:
- **Speech detection** via adaptive RMS-based VAD
- **Barge-in handling** — interrupts agent audio when caller speaks
- **Streaming pipeline** — STT → Gemini (sentence streaming) → TTS → Twilio playback
- **Language detection** sessions using `LanguageDetectionSession`
- **Call recording** — mixed PCM WAV with precise timeline alignment
- **Idle re-engagement** — prompts caller after configurable silence

### `voiceAgent.js` — AI Helpers
- `speechToText()` — Google Cloud STT with model fallback chain
- `generateResponseStream()` — Gemini streaming, sentence-by-sentence callback
- `textToSpeech()` — Google Cloud TTS with LRU cache (up to 200 entries)
- Audio utilities: `pcmToMulaw()`, `mulawToPcm()`, `createWavBuffer()`

### `googleCloud.js` — Cloud Client Wrappers
- Singleton STT/TTS client management
- Voice selection with gender-lock across language switches
- `resolveVoiceSelectionWithGenderLock()` — ensures consistent voice gender

### `languageDetector.js` — Dynamic Language Session
- Runs parallel REST STT on first N utterances
- Scores candidates by script density, confidence, word count
- Emits a language switch event when confidence threshold is met

---

## 🎛️ Voice Customization

### Gender Lock
Set `VOICE_TTS_PROFILE=male` or `VOICE_TTS_PROFILE=female` to maintain consistent gender across all language transitions.

### Per-language Voice Override
```env
GOOGLE_TTS_VOICE_EN_IN=en-IN-Chirp3-HD-Schedar
GOOGLE_TTS_VOICE_HI_IN=hi-IN-Chirp3-HD-Sulafat
```

### Named Voice Aliases
Use `voiceId` in your agent config with a named persona:

| Alias | Gender |
|---|---|
| `kabir`, `advait`, `rahul`, `rohan` | Male |
| `shreya`, `kavya`, `priya`, `meera` | Female |

---

## 📊 Call Analysis

Post-call analysis is powered by Gemini and classified using domain-specific schemas defined in `data/analysis_types.json`. Supported domains include:

- **Banking** — loan queries, account issues, EMI, KYC
- **Insurance** — policy renewals, claims, premium queries
- **Sales** — lead qualification, objection handling, conversion intent

Analysis output includes: sentiment, intent, outcome, agent performance score, and key moments from the transcript.

---

## 🩺 Health Check

```
GET /health
→ { "status": "ok", "uptime": 3600.12 }
```

---

## 🛡️ Security Considerations

- **Never commit `.env`** — it is listed in `.gitignore`
- Twilio webhook endpoints (`/twiml`, `/stream`) should be validated using [Twilio request signatures](https://www.twilio.com/docs/usage/webhooks/webhooks-security) in production
- Restrict CORS in production by replacing `app.use(cors())` with an allowlist

---

## 📦 Dependencies

| Package | Purpose |
|---|---|
| `express` | HTTP server + REST API |
| `ws` | WebSocket server (Twilio media stream) |
| `twilio` | Twilio REST SDK (initiate/end calls) |
| `@google-cloud/speech` | Google STT (streaming + REST) |
| `@google-cloud/text-to-speech` | Google TTS (streaming + REST) |
| `@google/generative-ai` | Gemini LLM SDK |
| `swagger-jsdoc` + `swagger-ui-express` | Auto-generated OpenAPI docs |
| `dotenv` | Environment variable loading |
| `cors` | Cross-origin request handling |
| `form-data` | Multipart form support |

---

## 📄 License

Private — All rights reserved. © FeatSystems.
