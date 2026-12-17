const express = require('express');
const twilio = require('twilio');
const path = require('path');
const fs = require('fs');
const {
  ACCEPTED_LANGUAGE_CODES,
  DEFAULT_LANGUAGE,
  isSupportedLanguage,
} = require('../services/languageConfig');
const { findAgentById } = require('../services/agentCatalog');

const router = express.Router();

const CALLS_DIR = path.join(__dirname, '..', 'data', 'calls');
const RECORDINGS_DIR = path.join(__dirname, '..', 'data', 'recordings');
const USERS_DIR = path.join(__dirname, '..', 'data', 'users');
const CALL_STATUS_FILE = path.join(CALLS_DIR, '_call_status.json');

if (!fs.existsSync(CALLS_DIR)) fs.mkdirSync(CALLS_DIR, { recursive: true });
if (!fs.existsSync(RECORDINGS_DIR)) fs.mkdirSync(RECORDINGS_DIR, { recursive: true });
if (!fs.existsSync(USERS_DIR)) fs.mkdirSync(USERS_DIR, { recursive: true });

// ─── In-memory call status tracking ──────────────────────────────────────────
// Maps callSid → { status, agentId, userId, phoneNumber, language, startedAt, updatedAt, callbackUrl }
const callStatusMap = new Map();

// Terminal Twilio statuses that mean the call is done
const TERMINAL_STATUSES = new Set(['completed', 'failed', 'canceled', 'busy', 'no-answer']);

// Agent category → classification type mapping (mirrors analysis.js)
const CATEGORY_TO_TYPE = {
  'sales': 'sales',
  'finance': 'debt_collection',
  'retail': 'ecommerce',
  'it': 'general',
  'healthcare': 'healthcare',
  'real estate': 'real_estate',
  'insurance': 'insurance',
  'hospitality': 'general',
  'education': 'education',
  'banking': 'banking',
};

function getClassificationId(agentCategory) {
  if (!agentCategory) return 'general';
  return CATEGORY_TO_TYPE[agentCategory.toLowerCase()] || 'general';
}

function normalizePhone(value) {
  return String(value || '').replace(/\D/g, '');
}

function loadTrackedCalls() {
  if (!fs.existsSync(CALL_STATUS_FILE)) return;
  try {
    const raw = JSON.parse(fs.readFileSync(CALL_STATUS_FILE, 'utf-8'));
    for (const [callSid, tracked] of Object.entries(raw || {})) {
      if (callSid && tracked && typeof tracked === 'object') {
        callStatusMap.set(callSid, tracked);
      }
    }
  } catch (err) {
    console.error('[Twilio] Failed to load persisted call status:', err.message);
  }
}

function persistTrackedCalls() {
  try {
    fs.writeFileSync(CALL_STATUS_FILE, JSON.stringify(Object.fromEntries(callStatusMap), null, 2));
  } catch (err) {
    console.error('[Twilio] Failed to persist call status:', err.message);
  }
}

loadTrackedCalls();

function getUsersData(agent) {
  const usersFile = path.join(__dirname, '..', 'data', 'users', agent.userDbFile);
  if (!fs.existsSync(usersFile)) return [];
  const data = JSON.parse(fs.readFileSync(usersFile, 'utf-8'));
  return data.users || [];
}

/**
 * name, phone, company se ek user object create karke agent ke userDb mein save karta hai.
 * company optional hai; missing hone par empty value/default use hota hai.
 * Returns the generated userId.
 */
function createUserFromDetails(agent, name, phone, company) {
  const usersFile = path.join(USERS_DIR, agent.userDbFile);

  let data = { users: [] };
  if (fs.existsSync(usersFile)) {
    try { data = JSON.parse(fs.readFileSync(usersFile, 'utf-8')); } catch (e) {}
  }
  if (!Array.isArray(data.users)) data.users = [];

  // Build user object from agent schema — map known fields, default the rest
  const schemaFields = agent.userSchema?.fields || [];
  const normalizedPhone = normalizePhone(phone);

  const NAME_KEYS   = new Set(['name','customerName','borrowerName','patientName','guestName','studentName','employeeName','prospectName','policyholderName']);
  const PHONE_KEYS  = new Set(['phone','phoneNumber','mobile']);
  const COMPANY_KEYS= new Set(['company','companyName','organization']);

  const existingUser = data.users.find((candidate) => {
    for (const field of schemaFields) {
      if (!PHONE_KEYS.has(field.key)) continue;
      if (normalizePhone(candidate?.[field.key]) === normalizedPhone && normalizedPhone) {
        return true;
      }
    }
    return false;
  });

  if (existingUser) {
    for (const field of schemaFields) {
      const key = field.key;
      if (NAME_KEYS.has(key) && name && !existingUser[key]) existingUser[key] = name;
      else if (PHONE_KEYS.has(key) && phone && !existingUser[key]) existingUser[key] = phone;
      else if (COMPANY_KEYS.has(key) && company && !existingUser[key]) existingUser[key] = company;
    }
    fs.writeFileSync(usersFile, JSON.stringify(data, null, 2));
    console.log(`[Twilio] Reusing existing user: id="${existingUser.id}" for agent="${agent.id}"`);
    return existingUser.id;
  }

  const userId = `usr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;
  const userObj = { id: userId };

  for (const field of schemaFields) {
    const key = field.key;
    if (NAME_KEYS.has(key))    userObj[key] = name    || '';
    else if (PHONE_KEYS.has(key))   userObj[key] = phone   || '';
    else if (COMPANY_KEYS.has(key)) userObj[key] = company || '';
    else userObj[key] = field.type === 'number' ? 0 : '';
  }

  data.users.push(userObj);
  fs.writeFileSync(usersFile, JSON.stringify(data, null, 2));
  console.log(`[Twilio] User auto-created: id="${userId}" for agent="${agent.id}"`);
  return userId;
}

/**
 * Fire a callback POST to the provided URL when a call reaches a terminal state.
 */
async function fireCallback(callbackUrl, payload) {
  try {
    const res = await fetch(callbackUrl, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    console.log(`[Callback] POST ${callbackUrl} → ${res.status}`);
  } catch (err) {
    console.error(`[Callback] Failed to POST ${callbackUrl}:`, err.message);
  }
}

/**
 * @openapi
 * /api/twilio/initiate:
 *   post:
 *     summary: Initiate a voice call
 *     description: |
 *       Triggers a Twilio outbound call to the specified phone number using the given agent and user context.
 *       This is the primary endpoint for Actionabl integration.
 *
 *       **Tracking call completion:**
 *       - **Push (recommended):** Pass an optional `callbackUrl` — the backend will POST `{ callSid, recording (base64 WAV), classificationId }` to it when the call ends.
 *       - **Poll (fallback):** Use the returned `callSid` to poll `GET /api/twilio/call-status/{callSid}` until `status` is `completed`.
 *     tags:
 *       - Twilio Calls
 *     requestBody:
 *       required: true
 *       content:
 *         application/json:
 *           schema:
 *             type: object
 *             required:
 *               - agentId
 *               - name
 *               - phone
 *             properties:
 *               agentId:
 *                 type: string
 *                 description: The ID of the voice agent to use
 *                 example: "sales-outbound"
 *               name:
 *                 type: string
 *                 description: Full name of the person being called
 *                 example: "Rahul Sharma"
 *               phone:
 *                 type: string
 *                 description: Mobile number to call (E.164 format)
 *                 example: "+919876543210"
 *               company:
 *                 type: string
 *                 description: Company name of the person being called (optional)
 *                 example: "Acme Corp"
 *               language:
 *                 type: string
 *                 description: Language code for the call (defaults to en-IN)
 *                 example: "hi-IN"
 *                 default: "en-IN"
 *               callbackUrl:
 *                 type: string
 *                 description: Optional URL to receive a POST notification when the call ends
 *                 example: "https://actionabl.example.com/api/webhook/call-complete"
 *     responses:
 *       200:
 *         description: Call initiated successfully
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 success:
 *                   type: boolean
 *                 callSid:
 *                   type: string
 *                 status:
 *                   type: string
 *                 statusUrl:
 *                   type: string
 *                   description: URL to poll for call status updates
 *       400:
 *         description: Missing required fields
 *       404:
 *         description: Agent not found
 *       500:
 *         description: Twilio config error or call failed
 */
router.post('/initiate', async (req, res) => {
  const { agentId, name, phone, company, language, callbackUrl } = req.body;

  // ── Validation ─────────────────────────────────────────────────────────────
  if (!agentId || !name || !phone) {
    return res.status(400).json({ error: 'agentId, name, and phone are required' });
  }

  const agent = findAgentById(agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const requestedLanguage = language || agent.language || DEFAULT_LANGUAGE;

  if (!isSupportedLanguage(requestedLanguage)) {
    return res.status(400).json({
      error: `Unsupported language "${requestedLanguage}". Supported languages: ${ACCEPTED_LANGUAGE_CODES.join(', ')}`,
    });
  }

  const accountSid = process.env.TWILIO_ACCOUNT_SID;
  const authToken  = process.env.TWILIO_AUTH_TOKEN;
  const fromNumber = process.env.TWILIO_FROM_NUMBER;
  const serverUrl  = process.env.SERVER_URL;

  if (!accountSid || !authToken || !fromNumber || !serverUrl) {
    return res.status(500).json({ error: 'Twilio environment variables not configured. Check .env' });
  }

  // ── Auto-create user from name/phone/company ───────────────────────────────
  const userId = createUserFromDetails(agent, name, phone, company);

  try {
    const client = twilio(accountSid, authToken);

    const call = await client.calls.create({
      to: phone,
      from: fromNumber,
      url: `${serverUrl}/api/twilio/twiml?agentId=${agentId}&userId=${userId}&language=${requestedLanguage}`,
      statusCallback: `${serverUrl}/api/twilio/status`,
      statusCallbackMethod: 'POST',
      statusCallbackEvent: ['initiated', 'ringing', 'answered', 'completed'],
    });

    // Track call status in memory
    callStatusMap.set(call.sid, {
      status: call.status,
      agentId,
      userId,
      phoneNumber: phone,
      language: requestedLanguage,
      company: company || null,
      startedAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(),
      callbackUrl: callbackUrl || null,
    });
    persistTrackedCalls();

    console.log(`[Twilio] Call initiated: ${call.sid} to ${phone}` + (callbackUrl ? ` (callback: ${callbackUrl})` : ''));

    res.json({
      success: true,
      callSid: call.sid,
      status: call.status,
      statusUrl: `${serverUrl}/api/twilio/call-status/${call.sid}`,
    });
  } catch (err) {
    console.error('[Twilio] Call initiation error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

/**
 * @openapi
 * /api/twilio/twiml:
 *   post:
 *     summary: TwiML webhook (internal - called by Twilio)
 *     description: Returns TwiML XML that tells Twilio to start a media stream. This is called by Twilio when the call connects — do NOT call this directly.
 *     tags:
 *       - Twilio Webhooks
 *     parameters:
 *       - in: query
 *         name: agentId
 *         schema:
 *           type: string
 *       - in: query
 *         name: userId
 *         schema:
 *           type: string
 *       - in: query
 *         name: language
 *         schema:
 *           type: string
 *     responses:
 *       200:
 *         description: TwiML XML response
 *         content:
 *           text/xml:
 *             schema:
 *               type: string
 */
router.post('/twiml', (req, res) => {
  const { agentId, userId, language } = req.query;
  const serverUrl = process.env.SERVER_URL;

  const wsUrl = serverUrl.replace('https://', 'wss://').replace('http://', 'ws://');

  const twiml = `<?xml version="1.0" encoding="UTF-8"?>
<Response>
  <Connect>
    <Stream url="${wsUrl}/api/twilio/stream">
      <Parameter name="agentId" value="${agentId}" />
      <Parameter name="userId" value="${userId}" />
      <Parameter name="language" value="${language}" />
    </Stream>
  </Connect>
</Response>`;

  res.type('text/xml').send(twiml);
});

/**
 * @openapi
 * /api/twilio/status:
 *   post:
 *     summary: Call status webhook (internal - called by Twilio)
 *     description: |
 *       Receives call status updates from Twilio (ringing, in-progress, completed, etc.).
 *       Updates the in-memory call status tracker. If a callbackUrl was provided during initiation,
 *       a POST notification is fired when the call reaches a terminal state (completed, failed, etc.).
 *       Do NOT call this directly.
 *     tags:
 *       - Twilio Webhooks
 *     requestBody:
 *       content:
 *         application/x-www-form-urlencoded:
 *           schema:
 *             type: object
 *             properties:
 *               CallSid:
 *                 type: string
 *               CallStatus:
 *                 type: string
 *               CallDuration:
 *                 type: string
 *     responses:
 *       200:
 *         description: Status received
 */
router.post('/status', async (req, res) => {
  const { CallSid, CallStatus, CallDuration } = req.body;
  const now = new Date().toISOString();

  console.log(`[Twilio] Call ${CallSid} status: ${CallStatus}` + (CallDuration ? ` (duration: ${CallDuration}s)` : ''));

  // Update in-memory tracker
  const tracked = callStatusMap.get(CallSid);
  if (tracked) {
    tracked.status = CallStatus;
    tracked.updatedAt = now;
    if (CallDuration) tracked.durationSeconds = parseInt(CallDuration, 10);

    // If the call reached a terminal state, fire callback if one was provided
    if (TERMINAL_STATUSES.has(CallStatus)) {
      console.log(`[Twilio] ✅ Call ${CallSid} reached terminal state: ${CallStatus}`);

      // Check if call log (analysis) is ready
      const logFile = path.join(CALLS_DIR, `${CallSid}.json`);
      // Small delay to let saveCallLog finish writing
      setTimeout(async () => {
        const analysisReady = fs.existsSync(logFile);
        const recordingFile = path.join(RECORDINGS_DIR, `${CallSid}.wav`);
        const recordingReady = fs.existsSync(recordingFile);
        tracked.analysisReady = analysisReady;
        tracked.recordingReady = recordingReady;
        console.log(`[Twilio] Call ${CallSid} analysisReady: ${analysisReady} | recordingReady: ${recordingReady}`);

        if (tracked.callbackUrl) {
          // Read WAV recording and encode as base64
          const recordingBase64 = recordingReady
            ? fs.readFileSync(recordingFile).toString('base64')
            : null;

          // Auto-detect classificationId from agent category
          const agent = findAgentById(tracked.agentId);
          const classificationId = getClassificationId(agent?.category);

          const payload = {
            callSid: CallSid,
            recording: recordingBase64,
            classificationId,
          };
          console.log(`[Twilio] Callback payload: callSid=${CallSid} | recording=${recordingBase64 ? `${(recordingBase64.length / 1024).toFixed(0)}KB base64` : 'null'} | classificationId=${classificationId}`);
          await fireCallback(tracked.callbackUrl, payload);
        }
      }, 2000); // 2s delay to let call log save
    }
    persistTrackedCalls();
  } else {
    // Call wasn't initiated via our API (e.g. server restarted) — still track it
    callStatusMap.set(CallSid, {
      status: CallStatus,
      updatedAt: now,
      startedAt: now,
    });
    persistTrackedCalls();
  }

  res.sendStatus(200);
});

/**
 * @openapi
 * /api/twilio/call-status/{callSid}:
 *   get:
 *     summary: Get call status (for polling)
 *     description: |
 *       Returns the current status of a call. Use this to poll whether a call has ended.
 *       After initiating a call, poll this endpoint until `status` is `completed` (or another terminal state).
 *       Once `analysisReady` is `true`, you can fetch the full analysis from `GET /api/analysis/calls/{callSid}`.
 *
 *       **Terminal statuses:** `completed`, `failed`, `canceled`, `busy`, `no-answer`
 *     tags:
 *       - Twilio Calls
 *     parameters:
 *       - in: path
 *         name: callSid
 *         required: true
 *         schema:
 *           type: string
 *         description: The Twilio Call SID returned from the initiate endpoint
 *     responses:
 *       200:
 *         description: Current call status
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 callSid:
 *                   type: string
 *                 status:
 *                   type: string
 *                   enum: [queued, ringing, in-progress, completed, failed, canceled, busy, no-answer]
 *                 isTerminal:
 *                   type: boolean
 *                   description: true if the call has ended (completed/failed/canceled/busy/no-answer)
 *                 analysisReady:
 *                   type: boolean
 *                   description: true if the call log has been saved and analysis is available
 *                 analysisUrl:
 *                   type: string
 *                   description: URL to fetch full call analysis (only present when analysisReady is true)
 *                 agentId:
 *                   type: string
 *                 userId:
 *                   type: string
 *                 startedAt:
 *                   type: string
 *                 updatedAt:
 *                   type: string
 *       404:
 *         description: Call not found or not tracked
 */
router.get('/call-status/:callSid', (req, res) => {
  const { callSid } = req.params;
  const tracked = callStatusMap.get(callSid);

  if (!tracked) {
    // Check if this call exists as a saved log (e.g. server restarted but log was saved)
    const logFile = path.join(CALLS_DIR, `${callSid}.json`);
    if (fs.existsSync(logFile)) {
      return res.json({
        callSid,
        status: 'completed',
        isTerminal: true,
        analysisReady: true,
        analysisUrl: `${process.env.SERVER_URL || ''}/api/analysis/calls/${callSid}`,
        message: 'Call completed (loaded from saved log)',
      });
    }
    return res.status(404).json({ error: 'Call not found or not tracked', callSid });
  }

  const isTerminal = TERMINAL_STATUSES.has(tracked.status);
  const logFile = path.join(CALLS_DIR, `${callSid}.json`);
  const analysisReady = fs.existsSync(logFile);
  const recordingFile = path.join(RECORDINGS_DIR, `${callSid}.wav`);
  const recordingReady = fs.existsSync(recordingFile);

  const response = {
    callSid,
    status: tracked.status,
    isTerminal,
    analysisReady,
    recordingReady,
    agentId: tracked.agentId || null,
    userId: tracked.userId || null,
    startedAt: tracked.startedAt || null,
    updatedAt: tracked.updatedAt || null,
  };

  if (analysisReady) {
    response.analysisUrl = `${process.env.SERVER_URL || ''}/api/analysis/calls/${callSid}`;
  }

  if (recordingReady) {
    response.recordingUrl = `${process.env.SERVER_URL || ''}/api/twilio/recording/${callSid}`;
  }

  if (tracked.durationSeconds) {
    response.durationSeconds = tracked.durationSeconds;
  }

  res.json(response);
});

/**
 * @openapi
 * /api/twilio/end:
 *   post:
 *     summary: End an active call
 *     description: Ends an active Twilio call by its CallSid.
 *     tags:
 *       - Twilio Calls
 *     requestBody:
 *       required: true
 *       content:
 *         application/json:
 *           schema:
 *             type: object
 *             required:
 *               - callSid
 *             properties:
 *               callSid:
 *                 type: string
 *                 description: The Twilio Call SID to end
 *                 example: "CA1234567890abcdef"
 *     responses:
 *       200:
 *         description: Call ended successfully
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 success:
 *                   type: boolean
 *                 callSid:
 *                   type: string
 *                 status:
 *                   type: string
 *       400:
 *         description: Missing callSid
 *       500:
 *         description: Twilio error
 */
router.post('/end', async (req, res) => {
  const { callSid } = req.body || {};
  if (!callSid) {
    return res.status(400).json({ error: 'callSid is required' });
  }

  const accountSid = process.env.TWILIO_ACCOUNT_SID;
  const authToken = process.env.TWILIO_AUTH_TOKEN;
  if (!accountSid || !authToken) {
    return res.status(500).json({ error: 'Twilio environment variables not configured. Check .env' });
  }

  try {
    const client = twilio(accountSid, authToken);
    const call = await client.calls(callSid).update({ status: 'completed' });
    const tracked = callStatusMap.get(callSid);
    if (tracked) {
      tracked.status = call.status;
      tracked.updatedAt = new Date().toISOString();
      persistTrackedCalls();
    }
    res.json({ success: true, callSid: call.sid, status: call.status });
  } catch (err) {
    console.error('[Twilio] End call error:', err.message);
    res.status(500).json({ error: err.message });
  }
});

/**
 * @openapi
 * /api/twilio/recording/{callSid}:
 *   get:
 *     summary: Download call recording
 *     description: |
 *       Serves the WAV audio recording of a completed call. The recording is captured directly
 *       from the WebSocket media stream (both user and agent audio mixed into a single channel).
 *       Available after the call ends and the recording has been saved.
 *     tags:
 *       - Twilio Calls
 *     parameters:
 *       - in: path
 *         name: callSid
 *         required: true
 *         schema:
 *           type: string
 *         description: The Twilio Call SID
 *     responses:
 *       200:
 *         description: WAV audio file
 *         content:
 *           audio/wav:
 *             schema:
 *               type: string
 *               format: binary
 *       404:
 *         description: Recording not found
 */
router.get('/recording/:callSid', (req, res) => {
  const { callSid } = req.params;
  const recordingPath = path.join(RECORDINGS_DIR, `${callSid}.wav`);

  if (!fs.existsSync(recordingPath)) {
    return res.status(404).json({ error: 'Recording not found', callSid });
  }

  res.setHeader('Content-Type', 'audio/wav');
  res.setHeader('Content-Disposition', `attachment; filename="${callSid}.wav"`);
  fs.createReadStream(recordingPath).pipe(res);
});

router.__test__ = {
  normalizePhone,
};

module.exports = router;
