import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { after, before, test } from 'node:test';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const backendDir = path.resolve(__dirname, '..');

let baseUrl = '';
let serverProcess = null;
let serverStdout = '';
let serverStderr = '';

function findFreePort() {
  return new Promise((resolve, reject) => {
    const server = net.createServer();
    server.listen(0, '127.0.0.1', () => {
      const address = server.address();
      server.close((closeErr) => {
        if (closeErr) {
          reject(closeErr);
          return;
        }
        resolve(address.port);
      });
    });
    server.on('error', reject);
  });
}

async function waitForServer(url, timeoutMs = 15000) {
  const startedAt = Date.now();
  while (Date.now() - startedAt < timeoutMs) {
    try {
      const response = await fetch(url);
      if (response.ok) {
        return;
      }
    } catch {
      // Retry until timeout.
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }

  throw new Error(
    `Timed out waiting for server at ${url}\nSTDOUT:\n${serverStdout}\nSTDERR:\n${serverStderr}`
  );
}

async function requestJson(url, options = {}) {
  const response = await fetch(url, options);
  const body = await response.json();
  return { response, body };
}

before(async () => {
  const port = await findFreePort();
  baseUrl = `http://127.0.0.1:${port}`;

  const env = {
    ...process.env,
    PORT: String(port),
    SERVER_URL: baseUrl,
    TWILIO_ACCOUNT_SID: process.env.TWILIO_ACCOUNT_SID || 'AC_TEST_ACCOUNT',
    TWILIO_AUTH_TOKEN: process.env.TWILIO_AUTH_TOKEN || 'test_auth_token',
    TWILIO_FROM_NUMBER: process.env.TWILIO_FROM_NUMBER || '+10000000000',
    GEMINI_API_KEY: process.env.GEMINI_API_KEY || 'test-gemini-key',
  };

  serverProcess = spawn(process.execPath, ['server.js'], {
    cwd: backendDir,
    env,
    stdio: ['ignore', 'pipe', 'pipe'],
  });

  serverProcess.stdout.on('data', (chunk) => {
    serverStdout += chunk.toString();
  });
  serverProcess.stderr.on('data', (chunk) => {
    serverStderr += chunk.toString();
  });

  await waitForServer(`${baseUrl}/health`);
});

after(async () => {
  if (!serverProcess || serverProcess.exitCode !== null) return;

  serverProcess.kill();
  await new Promise((resolve) => {
    serverProcess.once('exit', resolve);
    setTimeout(resolve, 3000);
  });
});

test('GET /health returns the standard status shape', async () => {
  const { response, body } = await requestJson(`${baseUrl}/health`);

  assert.equal(response.status, 200);
  assert.equal(body.status, 'ok');
  assert.equal(typeof body.uptime, 'number');
});

test('GET /api/agents returns agent summaries without internal config fields', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/agents`);

  assert.equal(response.status, 200);
  assert.ok(Array.isArray(body.agents));
  assert.ok(body.agents.length > 0);

  const agent = body.agents.find((item) => item.id === 'debt-collection');
  assert.ok(agent);
  assert.ok(body.agents.find((item) => item.id === 'kisan-agri-help'));
  assert.ok(body.agents.find((item) => item.id === 'logistics-resolution'));
  assert.ok(body.agents.find((item) => item.id === 'b2b-sdr-cold-call'));
  assert.ok(body.agents.find((item) => item.id === 'real-estate-seller-prospecting'));
  assert.equal('systemPrompt' in agent, false);
  assert.equal('userSchema' in agent, false);
  assert.equal('userDbFile' in agent, false);
  assert.equal('voiceId' in agent, false);
  assert.equal('preferredLanguage' in agent, false);
  assert.equal('workflowSteps' in agent, false);
  assert.equal('deterministicOpening' in agent, false);
});

test('GET /api/agents/:agentId returns the full agent view without userDbFile', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/agents/debt-collection`);

  assert.equal(response.status, 200);
  assert.equal(body.agent.id, 'debt-collection');
  assert.equal(typeof body.agent.systemPrompt, 'string');
  assert.equal('userDbFile' in body.agent, false);
  assert.equal('workflowSteps' in body.agent, false);
  assert.equal('deterministicLabels' in body.agent, false);
});

test('PUT /api/agents/:agentId rejects forbidden fields', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/agents/debt-collection`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: 'other-agent' }),
  });

  assert.equal(response.status, 400);
  assert.equal(body.error, 'Field "id" cannot be modified');
});

test('GET /api/agents/:agentId/users returns the stable collection shape', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/agents/debt-collection/users`);

  assert.equal(response.status, 200);
  assert.equal(body.agentId, 'debt-collection');
  assert.ok(Array.isArray(body.users));
  assert.equal(typeof body.total, 'number');
});

test('GET /api/agents/:agentId/users/:userId returns 404 for a missing user', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/agents/debt-collection/users/does-not-exist`);

  assert.equal(response.status, 404);
  assert.equal(body.error, 'User not found');
});

test('GET /api/analysis/types returns analysis type metadata', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/analysis/types`);

  assert.equal(response.status, 200);
  assert.equal(typeof body.total, 'number');
  assert.ok(Array.isArray(body.types));
  assert.ok(body.types.length > 0);
  assert.ok(body.types.every((item) => typeof item.id === 'string' && typeof item.name === 'string'));
});

test('GET /api/analysis/calls returns a stable list envelope', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/analysis/calls?limit=1`);

  assert.equal(response.status, 200);
  assert.equal(typeof body.total, 'number');
  assert.ok(Array.isArray(body.calls));
});

test('POST /api/twilio/initiate validates required fields before touching Twilio', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/twilio/initiate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ agentId: 'debt-collection' }),
  });

  assert.equal(response.status, 400);
  assert.equal(body.error, 'agentId, name, and phone are required');
});

test('POST /api/twilio/initiate treats company as optional and still validates language', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/twilio/initiate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      agentId: 'debt-collection',
      name: 'Avnish Singh',
      phone: '+919999999999',
      language: 'not-a-language',
    }),
  });

  assert.equal(response.status, 400);
  assert.match(body.error, /Unsupported language "not-a-language"/);
});

test('POST /api/twilio/twiml returns the stable media-stream XML contract', async () => {
  const response = await fetch(
    `${baseUrl}/api/twilio/twiml?agentId=debt-collection&userId=user-123&language=hi-IN`,
    { method: 'POST' }
  );
  const body = await response.text();

  assert.equal(response.status, 200);
  assert.match(body, /<Stream url="ws:\/\/127\.0\.0\.1:\d+\/api\/twilio\/stream">/);
  assert.match(body, /<Parameter name="agentId" value="debt-collection" \/>/);
  assert.match(body, /<Parameter name="userId" value="user-123" \/>/);
  assert.match(body, /<Parameter name="language" value="hi-IN" \/>/);
});

test('GET /api/twilio/call-status/:callSid returns the current 404 envelope for unknown calls', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/twilio/call-status/CA_DOES_NOT_EXIST`);

  assert.equal(response.status, 404);
  assert.equal(body.error, 'Call not found or not tracked');
  assert.equal(body.callSid, 'CA_DOES_NOT_EXIST');
});

test('POST /api/twilio/end requires callSid', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/twilio/end`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({}),
  });

  assert.equal(response.status, 400);
  assert.equal(body.error, 'callSid is required');
});

test('GET /api/twilio/recording/:callSid returns 404 when the recording is missing', async () => {
  const { response, body } = await requestJson(`${baseUrl}/api/twilio/recording/CA_DOES_NOT_EXIST`);

  assert.equal(response.status, 404);
  assert.equal(body.error, 'Recording not found');
  assert.equal(body.callSid, 'CA_DOES_NOT_EXIST');
});
