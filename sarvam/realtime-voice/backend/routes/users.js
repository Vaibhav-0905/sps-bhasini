const express = require('express');
const fs = require('fs');
const path = require('path');
const { findAgentById } = require('../services/agentCatalog');

const router = express.Router();
const USERS_DIR = path.join(__dirname, '..', 'data', 'users');

function getUsersFileForAgent(agent) {
  return path.join(USERS_DIR, agent.userDbFile);
}

function readUsersData(usersFile, agentId) {
  if (!fs.existsSync(usersFile)) {
    return { agentId, users: [] };
  }
  const data = JSON.parse(fs.readFileSync(usersFile, 'utf-8'));
  return {
    agentId,
    users: Array.isArray(data.users) ? data.users : [],
  };
}

function writeUsersData(usersFile, data) {
  fs.writeFileSync(usersFile, JSON.stringify(data, null, 2));
}

function getSchemaFieldMap(agent) {
  const fields = agent?.userSchema?.fields || [];
  const map = new Map();
  for (const field of fields) {
    if (field?.key) map.set(field.key, field);
  }
  return map;
}

function parseUserValue(rawValue, fieldType) {
  if (fieldType === 'number') {
    if (rawValue === '' || rawValue === null || typeof rawValue === 'undefined') return 0;
    const num = Number(rawValue);
    if (!Number.isFinite(num)) {
      throw new Error('invalid_number');
    }
    return num;
  }
  if (rawValue === null || typeof rawValue === 'undefined') return '';
  return String(rawValue);
}

function sanitizeUserPayload(agent, payload, options = { partial: true }) {
  const fieldMap = getSchemaFieldMap(agent);
  const rawPayload = payload && typeof payload === 'object' ? payload : {};
  const keys = Object.keys(rawPayload);

  if (keys.includes('id')) {
    return { error: 'Field "id" cannot be modified' };
  }

  const invalidKey = keys.find((key) => !fieldMap.has(key));
  if (invalidKey) {
    return { error: `Field "${invalidKey}" is not part of this agent schema` };
  }

  if (options.partial && keys.length === 0) {
    return { error: 'No fields provided for update' };
  }

  const updates = {};
  try {
    for (const key of keys) {
      const field = fieldMap.get(key);
      updates[key] = parseUserValue(rawPayload[key], field.type);
    }
  } catch {
    return { error: 'Number fields must contain valid numeric values' };
  }

  return { updates, fieldMap };
}

function buildDefaultUser(agent) {
  const defaults = {};
  for (const field of agent?.userSchema?.fields || []) {
    defaults[field.key] = field.type === 'number' ? 0 : '';
  }
  return defaults;
}

function generateUserId() {
  return `usr_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
}

/**
 * @openapi
 * /api/agents/{agentId}/users:
 *   get:
 *     summary: List users for an agent
 *     description: Returns all users associated with the given agent. Supports optional search query.
 *     tags:
 *       - Users
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *       - in: query
 *         name: search
 *         schema:
 *           type: string
 *         description: Optional search filter
 *     responses:
 *       200:
 *         description: List of users
 *       404:
 *         description: Agent not found
 */
router.get('/:agentId/users', (req, res) => {
  const agent = findAgentById(req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const usersFile = getUsersFileForAgent(agent);
  const data = readUsersData(usersFile, agent.id);
  let users = data.users;

  const search = (req.query.search || '').toString().toLowerCase();
  if (search) {
    users = users.filter(u =>
      Object.values(u).some(v =>
        String(v).toLowerCase().includes(search)
      )
    );
  }

  res.json({ agentId: agent.id, users, total: users.length });
});

/**
 * @openapi
 * /api/agents/{agentId}/users/{userId}:
 *   get:
 *     summary: Get a specific user
 *     description: Returns a single user by ID for the given agent.
 *     tags:
 *       - Users
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *       - in: path
 *         name: userId
 *         required: true
 *         schema:
 *           type: string
 *     responses:
 *       200:
 *         description: User details
 *       404:
 *         description: Agent or user not found
 */
router.get('/:agentId/users/:userId', (req, res) => {
  const agent = findAgentById(req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const usersFile = getUsersFileForAgent(agent);
  if (!fs.existsSync(usersFile)) return res.status(404).json({ error: 'User not found' });

  const data = readUsersData(usersFile, agent.id);
  const user = (data.users || []).find(u => u.id === req.params.userId);
  if (!user) return res.status(404).json({ error: 'User not found' });

  res.json({ user });
});

/**
 * @openapi
 * /api/agents/{agentId}/users:
 *   post:
 *     summary: Create a new user
 *     description: Creates a new user for the given agent. Fields must match the agent's userSchema.
 *     tags:
 *       - Users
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
 *     responses:
 *       201:
 *         description: User created
 *       400:
 *         description: Invalid fields
 *       404:
 *         description: Agent not found
 */
router.post('/:agentId/users', (req, res) => {
  const agent = findAgentById(req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const usersFile = getUsersFileForAgent(agent);
  const data = readUsersData(usersFile, agent.id);
  const sanitized = sanitizeUserPayload(agent, req.body || {}, { partial: false });
  if (sanitized.error) return res.status(400).json({ error: sanitized.error });

  const user = {
    id: generateUserId(),
    ...buildDefaultUser(agent),
    ...sanitized.updates,
  };

  data.users.push(user);
  writeUsersData(usersFile, data);

  res.status(201).json({ user });
});

/**
 * @openapi
 * /api/agents/{agentId}/users/{userId}:
 *   put:
 *     summary: Update a user
 *     description: Updates fields of an existing user. Fields must match the agent's userSchema.
 *     tags:
 *       - Users
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *       - in: path
 *         name: userId
 *         required: true
 *         schema:
 *           type: string
 *     requestBody:
 *       required: true
 *       content:
 *         application/json:
 *           schema:
 *             type: object
 *     responses:
 *       200:
 *         description: User updated
 *       400:
 *         description: Invalid fields
 *       404:
 *         description: Agent or user not found
 */
router.put('/:agentId/users/:userId', (req, res) => {
  const agent = findAgentById(req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const usersFile = getUsersFileForAgent(agent);
  if (!fs.existsSync(usersFile)) return res.status(404).json({ error: 'User not found' });

  const data = readUsersData(usersFile, agent.id);
  const idx = data.users.findIndex((u) => u.id === req.params.userId);
  if (idx === -1) return res.status(404).json({ error: 'User not found' });

  const sanitized = sanitizeUserPayload(agent, req.body || {}, { partial: true });
  if (sanitized.error) return res.status(400).json({ error: sanitized.error });

  data.users[idx] = { ...data.users[idx], ...sanitized.updates };
  writeUsersData(usersFile, data);

  res.json({ user: data.users[idx] });
});

/**
 * @openapi
 * /api/agents/{agentId}/users/{userId}:
 *   delete:
 *     summary: Delete a user
 *     description: Removes a user from the agent's user list.
 *     tags:
 *       - Users
 *     parameters:
 *       - in: path
 *         name: agentId
 *         required: true
 *         schema:
 *           type: string
 *       - in: path
 *         name: userId
 *         required: true
 *         schema:
 *           type: string
 *     responses:
 *       200:
 *         description: User deleted
 *       404:
 *         description: Agent or user not found
 */
router.delete('/:agentId/users/:userId', (req, res) => {
  const agent = findAgentById(req.params.agentId);
  if (!agent) return res.status(404).json({ error: 'Agent not found' });

  const usersFile = getUsersFileForAgent(agent);
  if (!fs.existsSync(usersFile)) return res.status(404).json({ error: 'User not found' });

  const data = readUsersData(usersFile, agent.id);
  const idx = data.users.findIndex((u) => u.id === req.params.userId);
  if (idx === -1) return res.status(404).json({ error: 'User not found' });

  const [removedUser] = data.users.splice(idx, 1);
  writeUsersData(usersFile, data);

  res.json({ deleted: true, user: removedUser });
});

module.exports = router;
