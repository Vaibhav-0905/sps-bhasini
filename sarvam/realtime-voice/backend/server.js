const express = require('express');
const path = require('path');
const http = require('http');
const WebSocket = require('ws');
const url = require('url');
const cors = require('cors'); // 1. CORS imported
const swaggerUi = require('swagger-ui-express');
const swaggerJsdoc = require('swagger-jsdoc');
require('dotenv').config({ path: path.join(__dirname, '.env') });

const agentsRouter = require('./routes/agents');
const usersRouter = require('./routes/users');
const twilioRouter = require('./routes/twilio');
const analysisRouter = require('./routes/analysis');
const { handleTwilioMediaStream } = require('./services/twilioStream');

const app = express();
const PORT = process.env.PORT || 3002;

// ─── Middleware ───────────────────────────────────────────────────────────────
app.use(cors()); // 1. CORS middleware used
app.use(express.json());
app.use(express.urlencoded({ extended: false }));

// ─── Request Logger ───────────────────────────────────────────────────────────
app.use((req, res, next) => {
  const start = Date.now();
  res.on('finish', () => {
    const duration = Date.now() - start;
    const status = res.statusCode;
    const color = status >= 500 ? '\x1b[31m' : status >= 400 ? '\x1b[33m' : '\x1b[32m';
    console.log(`${color}[API]\x1b[0m ${req.method} ${req.originalUrl} → ${color}${status}\x1b[0m (${duration}ms)`);
  });
  next();
});

// ─── Swagger / OpenAPI ───────────────────────────────────────────────────────
const swaggerOptions = {
  definition: {
    openapi: '3.0.0',
    info: {
      title: 'Realtime Voice Agent API',
      version: '1.0.0',
      description: 'API for managing voice agents, users, and initiating Twilio calls. Designed for Actionabl integration.',
    },
    // Explicit tag order — Swagger UI renders tags in this exact sequence
    tags: [
      { name: 'Agents', description: 'Manage voice agents — list, retrieve and update agent configurations' },
      { name: 'Users', description: 'Manage users (contacts) associated with each agent' },
      { name: 'Twilio Calls', description: 'Initiate and end outbound Twilio calls, download recordings' },
      { name: 'Twilio Webhooks', description: 'Internal endpoints called by Twilio — do NOT invoke directly' },
      { name: 'Call Analysis', description: 'Classified analysis of completed calls — sentiment, intent, outcome, performance. Supports domain-specific classification types (banking, insurance, sales, etc.)' },
    ],
    servers: [
      // 2. Dynamic server configuration for Swagger
      {
        url: `/{basePath}`,
        description: 'Dynamic server',
        variables: {
          basePath: {
            default: '',
            description: 'The base path',
          }
        }
      },
    ],
  },
  apis: [path.join(__dirname, 'routes', '*.js')],
};

const swaggerSpec = swaggerJsdoc(swaggerOptions);

// 2. Swagger UI setup updated for dynamic routing
app.use('/api-docs', swaggerUi.serve, swaggerUi.setup(swaggerSpec, {
  swaggerOptions: {
    url: '/api-docs.json'
  }
}));

// Expose raw OpenAPI JSON spec
app.get('/api-docs.json', (req, res) => {
  res.json(swaggerSpec);
});

// ─── Routes ──────────────────────────────────────────────────────────────────
app.use('/api/agents', agentsRouter);
app.use('/api/agents', usersRouter);
app.use('/api/twilio', twilioRouter);
app.use('/api/analysis', analysisRouter);

// ─── Health check ────────────────────────────────────────────────────────────
/**
 * @openapi
 * /health:
 * get:
 * summary: Health check
 * description: Returns server status
 * responses:
 * 200:
 * description: Server is running
 */
app.get('/health', (req, res) => {
  res.json({ status: 'ok', uptime: process.uptime() });
});

// ─── Error handler ───────────────────────────────────────────────────────────
app.use((err, req, res, next) => {
  console.error(err.stack);
  res.status(500).json({ error: 'Internal server error' });
});

// ─── HTTP + WebSocket Server ─────────────────────────────────────────────────
// WebSocket is ONLY used for Twilio media streams (not for any frontend)
const server = http.createServer(app);
const wss = new WebSocket.Server({ server });

wss.on('connection', (ws, req) => {
  const { pathname } = url.parse(req.url);
  if (pathname === '/api/twilio/stream') {
    handleTwilioMediaStream(ws);
  } else {
    ws.close(1008, 'Unknown path');
  }
});

// 3. Listen on '0.0.0.0' so it's accessible over the local network (LAN)
server.listen(PORT, '0.0.0.0', () => {
  console.log(`\n🚀 Realtime Voice Agent API running on http://localhost:${PORT}`);
  console.log(`🌐 Also accessible on your local network at http://<your-ip-address>:${PORT}`);
  console.log(`📄 Swagger UI:        http://localhost:${PORT}/api-docs`);
  console.log(`📋 OpenAPI JSON:      http://localhost:${PORT}/api-docs.json`);
  console.log(`📊 Call Analysis:     http://localhost:${PORT}/api/analysis/calls`);
  console.log(`🔌 Twilio WS Stream:  ws://localhost:${PORT}/api/twilio/stream\n`);
});