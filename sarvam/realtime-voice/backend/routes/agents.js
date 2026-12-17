const express = require('express');
const fs = require('fs');
const path = require('path');
const {
  ACCEPTED_LANGUAGE_CODES,
  isSupportedLanguage,
} = require('../services/languageConfig');
const {
  INTERNAL_AGENT_FIELDS,
  readAgentsMerged,
  readBaseAgents,
  stripAgentForDetail,
  stripAgentForSummary,
  writeBaseAgents,
} = require('../services/agentCatalog');

const router = express.Router();
const AGENT_EDITABLE_FIELDS = new Set([
  'name',
  'description',
  'personaSummary',
  'category',
  'language',
  'voiceId',
  'systemPrompt',
  'accentColor',
]);
const AGENT_FORBIDDEN_FIELDS = new Set(['id', 'userDbFile', 'userSchema', ...INTERNAL_AGENT_FIELDS]);

/**
 * @openapi
 * /api/agents:
 *   get:
 *     summary: List all agents
 *     description: Returns a summary of all available voice agents (excludes systemPrompt, userSchema, voiceId, userDbFile).
 *     tags:
 *       - Agents
 *     responses:
 *       200:
 *         description: List of agents
 *         content:
 *           application/json:
 *             schema:
 *               type: object
 *               properties:
 *                 agents:
 *                   type: array
 *                   items:
 *                     type: object
 *                     properties:
 *                       id:
 *                         type: string
 *                       name:
 *                         type: string
 *                       description:
 *                         type: string
 *                       category:
 *                         type: string
 *                       language:
 *                         type: string
 */
router.get('/', (req, res) => {
  const agents = readAgentsMerged();
  const summary = agents.map((agent) => stripAgentForSummary(agent));
  res.json({ agents: summary });
});

/**
 * @openapi
 * /api/agents/{agentId}:
 *   get:
 *     summary: Get agent details
 *     description: Returns full details of a specific agent by ID (excludes userDbFile).
 *     tags:
 *       - Agents
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *         description: The agent ID
 *     responses:
 *       200:
 *         description: Agent details
 *       404:
 *         description: Agent not found
 */
router.get('/:agentId', (req, res) => {
  const agents = readAgentsMerged();
  const agent = agents.find(a => a.id === req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });
  const agentData = stripAgentForDetail(agent);
  res.json({ agent: agentData });
});

/**
 * @openapi
 * /api/agents/{agentId}:
 *   put:
 *     summary: Update an agent
 *     description: Update editable fields of an agent (name, description, personaSummary, category, language, voiceId, systemPrompt, accentColor).
 *     tags:
 *       - Agents
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *     requestBody:
 *       required: true
 *       content:
 *         application/json:
 *           schema:
 *             type: object
 *             properties:
 *               name:
 *                 type: string
 *               description:
 *                 type: string
 *               systemPrompt:
 *                 type: string
 *               language:
 *                 type: string
 *               voiceId:
 *                 type: string
 *     responses:
 *       200:
 *         description: Updated agent
 *       400:
 *         description: Invalid field
 *       404:
 *         description: Agent not found
 */
router.put('/:agentId', (req, res) => {
  const agents = readBaseAgents();
  const idx = agents.findIndex((a) => a.id === req.params.agentId);
  if (idx === -1) return res.status(404).json({ error: 'Agent not found' });

  const payload = req.body && typeof req.body === 'object' ? req.body : {};
  const payloadKeys = Object.keys(payload);

  const forbiddenKey = payloadKeys.find((key) => AGENT_FORBIDDEN_FIELDS.has(key));
  if (forbiddenKey) {
    return res.status(400).json({ error: `Field "${forbiddenKey}" cannot be modified` });
  }

  const invalidKey = payloadKeys.find((key) => !AGENT_EDITABLE_FIELDS.has(key));
  if (invalidKey) {
    return res.status(400).json({ error: `Field "${invalidKey}" is not editable` });
  }

  if (payloadKeys.length === 0) {
    return res.status(400).json({ error: 'No fields provided for update' });
  }

  const updatedAgent = { ...agents[idx] };
  for (const key of payloadKeys) {
    const value = payload[key];
    if (typeof value !== 'string') {
      return res.status(400).json({ error: `Field "${key}" must be a string` });
    }
    if (key === 'language' && !isSupportedLanguage(value)) {
      return res.status(400).json({
        error: `Unsupported language "${value}". Supported languages: ${ACCEPTED_LANGUAGE_CODES.join(', ')}`,
      });
    }
    updatedAgent[key] = value;
  }

  agents[idx] = updatedAgent;
  writeBaseAgents(agents);

  const agentData = stripAgentForDetail(updatedAgent);
  res.json({ agent: agentData });
});

module.exports = router;
