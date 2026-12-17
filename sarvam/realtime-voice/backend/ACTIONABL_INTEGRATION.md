# Actionabl Integration — 4 Essential Endpoints

> **Base URL:** `http://localhost:3002` (replace with your ngrok / production URL)  
> **Content-Type:** `application/json` for all requests  

These are the only 4 endpoints the Actionabl team needs to integrate the voice agent into your platform.

---

## The Flow

```
1. List Agents      → pick which AI agent to use
2. Add a Contact    → register the person to be called
3. Start the Call   → trigger the outbound voice call
4. Fetch Analysis   → get results after the call ends
```

---

## 1. List Agents

Choose which AI voice agent to deploy for a given use case.

```
GET /api/agents
```

**cURL**
```bash
curl http://localhost:3002/api/agents
```

**Response `200 OK`**
```json
{
  "agents": [
    {
      "id": "sales-outbound",
      "name": "Sales Outbound Agent",
      "category": "Sales",
      "language": "en-IN",
      "description": "Calls leads, pitches product features, handles objections..."
    },
    {
      "id": "debt-collection",
      "name": "Debt Collection Agent",
      "category": "Finance",
      "language": "hi-IN",
      "description": "Compliance-constrained payment reminders..."
    }
  ]
}
```

**What to do with this:** Save the `id` of the agent you want to use. Pass it in steps 2 and 3.

---

## 2. Add a Contact (User)

Register the person you want to call. Field names must match the chosen agent's schema — check them at `GET /api/agents/{agentId}`.

```
POST /api/agents/{agentId}/users
```

**cURL Example** (for `sales-outbound`)
```bash
curl -X POST http://localhost:3002/api/agents/sales-outbound/users \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Rahul Sharma",
    "phone": "+919876543210",
    "company": "Acme Corp",
    "productInterest": "CRM Suite",
    "leadScore": 85
  }'
```

**Response `201 Created`**
```json
{
  "user": {
    "id": "usr_mls2abc_xyz12",
    "name": "Rahul Sharma",
    "phone": "+919876543210",
    "company": "Acme Corp",
    "productInterest": "CRM Suite",
    "leadScore": 85
  }
}
```

**What to do with this:** Save the returned `id` (e.g., `usr_mls2abc_xyz12`). Pass it in step 3.

> **Tip:** If the contact already exists in your system, you can skip this step and reuse their existing `userId`.

### Common Errors

| Status | Message | Fix |
|--------|---------|-----|
| `400` | `Field "foo" is not part of this agent schema` | Only include fields defined in the agent's schema |
| `400` | `Number fields must contain valid numeric values` | Pass numbers as JSON numbers, not strings |
| `404` | `Agent not found` | Check your `agentId` spelling |

---

## 3. Initiate a Call ⭐

This is the core integration point. Triggers an outbound AI voice call to the contact.

```
POST /api/twilio/initiate
```

**Request Body**

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `agentId` | string | **Yes** | Agent ID from Step 1 |
| `userId` | string | **Yes** | User ID from Step 2 |
| `phoneNumber` | string | **Yes** | Phone in E.164 format (`+91...`) |
| `language` | string | No | Language code (default: `en-IN`) |

**cURL**
```bash
curl -X POST http://localhost:3002/api/twilio/initiate \
  -H "Content-Type: application/json" \
  -d '{
    "agentId": "sales-outbound",
    "userId": "usr_mls2abc_xyz12",
    "phoneNumber": "+919876543210",
    "language": "en-IN"
  }'
```

**Response `200 OK`**
```json
{
  "success": true,
  "callSid": "CA1234567890abcdef1234567890abcdef",
  "status": "queued"
}
```

**What to do with this:** Save the `callSid`. You'll use it in step 4 to get the call analysis.

### Supported Languages

Primary voice presets:

| Code | Language |
|------|----------|
| `en-IN` | English |
| `hi-IN` | Hindi |
| `bn-IN` | Bengali |
| `ta-IN` | Tamil |
| `te-IN` | Telugu |

Additional supported languages:

| Code | Language | Code | Language |
|------|----------|------|----------|
| `gu-IN` | Gujarati | `kn-IN` | Kannada |
| `mr-IN` | Marathi | `ml-IN` | Malayalam |
| `od-IN` | Odia | `pa-IN` | Punjabi |

The backend now validates the language code and applies tuned premium defaults for the five primary languages above.

### Common Errors

| Status | Message | Fix |
|--------|---------|-----|
| `400` | `agentId, userId, and phoneNumber are required` | Ensure all 3 fields are present |
| `404` | `User not found` | The `userId` doesn't belong to this `agentId` |
| `500` | `Twilio environment variables not configured` | Server `.env` is missing Twilio keys |

---

## 4. Fetch Call Analysis

After the call ends, retrieve a full breakdown — sentiment, outcome, intent, and agent performance.

```
GET /api/analysis/calls/{callSid}
```

**cURL**
```bash
curl http://localhost:3002/api/analysis/calls/CA1234567890abcdef1234567890abcdef
```

**Response `200 OK`**
```json
{
  "metadata": {
    "callSid": "CA1234567890abcdef",
    "agentName": "Sales Outbound Agent",
    "userName": "Rahul Sharma",
    "language": "en-IN",
    "startedAt": "2026-02-27T09:00:00.000Z",
    "durationSeconds": 142
  },
  "summary": "A 2m 22s call with Rahul Sharma. Covered Fees & Payments, Enrollment. User showed enrollment interest with positive sentiment. Outcome: Converted / Agreed. Agent score: 85/100 (Grade A).",
  "outcome": {
    "result": "converted",
    "label": "Converted / Agreed"
  },
  "sentiment": {
    "overall": { "label": "Positive", "score": 0.67 },
    "user": { "label": "Positive", "score": 0.75 },
    "agent": { "label": "Positive", "score": 0.60 }
  },
  "userIntents": ["enrollment_interest", "payment_inquiry"],
  "topicsDiscussed": ["Education & Courses", "Fees & Payments"],
  "agentPerformance": {
    "overallScore": 85,
    "grade": "A"
  },
  "transcript": [
    { "speaker": "agent", "text": "Good morning! I'm calling from..." },
    { "speaker": "user", "text": "Yes, I was expecting your call." }
  ]
}
```

### Key Fields to Display in Your UI

| Field | What it tells you |
|-------|------------------|
| `outcome.label` | How the call ended (Converted, Not Interested, Callback Requested, etc.) |
| `sentiment.overall.label` | Customer sentiment: Positive / Mixed / Negative |
| `agentPerformance.overallScore` | AI agent quality score out of 100 |
| `agentPerformance.grade` | Letter grade: A / B / C / D |
| `userIntents` | What the customer was interested in |
| `summary` | One-paragraph call summary — ready to display as-is |
| `transcript` | Full conversation — useful for logs/CRM |

### Outcome Values

| `result` | `label` | Meaning |
|----------|---------|---------|
| `converted` | Converted / Agreed | ✅ Customer agreed |
| `callback_requested` | Callback Requested | 📅 Asked to call back |
| `not_interested` | Not Interested | ❌ Customer declined |
| `info_provided` | Information Provided | ℹ️ Informational only |
| `voicemail` | Voicemail / No Response | 📵 No answer |

---

## Quick Reference

| # | Method | Endpoint | Purpose |
|---|--------|----------|---------|
| 1 | `GET` | `/api/agents` | List agents |
| 2 | `POST` | `/api/agents/{agentId}/users` | Add a contact |
| 3 | `POST` | `/api/twilio/initiate` | **Start the call** ⭐ |
| 4 | `GET` | `/api/analysis/calls/{callSid}` | Get call results |

> **Swagger UI** (interactive testing): `http://localhost:3002/api-docs`
