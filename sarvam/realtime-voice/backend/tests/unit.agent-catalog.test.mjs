import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { test } from 'node:test';

const require = createRequire(import.meta.url);

const {
  buildAgentWorkflowPromptBlock,
  findAgentById,
  readAgentsMerged,
  stripAgentForDetail,
  stripAgentForSummary,
} = require('../services/agentCatalog');
const {
  buildRuntimeSystemPrompt,
  buildSystemPrompt,
} = require('../services/twilioStream');

test('readAgentsMerged exposes the researched agent set through the merged catalog', () => {
  const agents = readAgentsMerged().map((agent) => agent.id);

  assert.ok(agents.includes('kisan-agri-help'));
  assert.ok(agents.includes('logistics-resolution'));
  assert.ok(agents.includes('b2b-sdr-cold-call'));
  assert.ok(agents.includes('real-estate-seller-prospecting'));
});

test('findAgentById merges internal runtime metadata onto the public agent', () => {
  const agent = findAgentById('debt-collection');

  assert.ok(agent);
  assert.ok(Array.isArray(agent.workflowSteps));
  assert.ok(agent.workflowSteps.length > 0);
  assert.ok(Array.isArray(agent.deterministicLabels));
  assert.ok(agent.deterministicOpening);
});

test('stripAgentForSummary hides internal runtime metadata and prompt internals', () => {
  const agent = findAgentById('debt-collection');
  const summary = stripAgentForSummary(agent);

  assert.equal('systemPrompt' in summary, false);
  assert.equal('userSchema' in summary, false);
  assert.equal('userDbFile' in summary, false);
  assert.equal('preferredLanguage' in summary, false);
  assert.equal('deterministicOpening' in summary, false);
  assert.equal('workflowSteps' in summary, false);
});

test('stripAgentForDetail preserves editable public fields while hiding runtime metadata', () => {
  const agent = findAgentById('credit-card-selling');
  const detail = stripAgentForDetail(agent);

  assert.equal(typeof detail.systemPrompt, 'string');
  assert.equal(detail.id, 'credit-card-selling');
  assert.equal('userDbFile' in detail, false);
  assert.equal('workflowSteps' in detail, false);
  assert.equal('deterministicLabels' in detail, false);
});

test('buildAgentWorkflowPromptBlock formats runtime workflow guidance for the model', () => {
  const agent = findAgentById('kisan-agri-help');
  const block = buildAgentWorkflowPromptBlock(agent);

  assert.match(block, /REQUIRED CONTEXT SLOTS/);
  assert.match(block, /WORKFLOW STEPS/);
  assert.match(block, /ALLOWED OUTCOMES/);
  assert.match(block, /NON-NEGOTIABLE GUARDRAILS/);
});

test('prompt builders include the agent workflow block for runtime steering', () => {
  const agent = findAgentById('logistics-resolution');

  const systemPrompt = buildSystemPrompt(agent, { name: 'Pooja Sharma' }, 'en-IN');
  const runtimePrompt = buildRuntimeSystemPrompt(agent, { name: 'Pooja Sharma' }, 'en-IN');

  assert.match(systemPrompt, /WORKFLOW STEPS/);
  assert.match(systemPrompt, /ALLOWED ACTIONS/);
  assert.match(runtimePrompt, /WORKFLOW BRANCHES/);
  assert.match(runtimePrompt, /ESCALATION RULES/);
});
