const fs = require('fs');
const path = require('path');

const AGENTS_FILE = path.join(__dirname, '..', 'data', 'agents.json');
const AGENT_RUNTIME_FILE = path.join(__dirname, '..', 'data', 'agent_runtime.json');

const INTERNAL_AGENT_FIELDS = Object.freeze([
  'preferredLanguage',
  'deterministicOpening',
  'deterministicLabels',
  'requiredContextSlots',
  'workflowSteps',
  'workflowBranches',
  'outcomes',
  'escalationRules',
  'complianceGuardrails',
  'allowedActions',
]);

function readJsonFile(filePath, fallback) {
  if (!fs.existsSync(filePath)) return fallback;
  return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
}

function readBaseAgents() {
  return readJsonFile(AGENTS_FILE, []);
}

function writeBaseAgents(agents) {
  fs.writeFileSync(AGENTS_FILE, JSON.stringify(agents, null, 2));
}

function readAgentRuntimeMap() {
  return readJsonFile(AGENT_RUNTIME_FILE, {});
}

function mergeAgentRuntime(agent, runtimeMap = readAgentRuntimeMap()) {
  if (!agent) return null;
  const runtime = runtimeMap[agent.id] || {};
  return { ...agent, ...runtime };
}

function readAgentsMerged() {
  const runtimeMap = readAgentRuntimeMap();
  return readBaseAgents().map((agent) => mergeAgentRuntime(agent, runtimeMap));
}

function findAgentById(agentId) {
  return readAgentsMerged().find((agent) => agent.id === agentId) || null;
}

function omitFields(agent, hiddenFields) {
  const clone = { ...agent };
  for (const field of hiddenFields) {
    delete clone[field];
  }
  return clone;
}

function stripAgentForSummary(agent) {
  return omitFields(agent, [
    'systemPrompt',
    'userSchema',
    'userDbFile',
    'voiceId',
    ...INTERNAL_AGENT_FIELDS,
  ]);
}

function stripAgentForDetail(agent) {
  return omitFields(agent, [
    'userDbFile',
    ...INTERNAL_AGENT_FIELDS,
  ]);
}

function formatPromptList(title, values, formatter = (value) => value) {
  if (!Array.isArray(values) || values.length === 0) return '';
  return `\n\n${title}:\n- ${values.map(formatter).join('\n- ')}`;
}

function buildAgentWorkflowPromptBlock(agent) {
  if (!agent) return '';

  const sections = [];

  if (Array.isArray(agent.requiredContextSlots) && agent.requiredContextSlots.length) {
    sections.push(
      formatPromptList('REQUIRED CONTEXT SLOTS', agent.requiredContextSlots)
    );
  }

  if (Array.isArray(agent.workflowSteps) && agent.workflowSteps.length) {
    sections.push(
      formatPromptList(
        'WORKFLOW STEPS',
        agent.workflowSteps,
        (step) => `${step.id}: ${step.goal}`
      )
    );
  }

  if (Array.isArray(agent.workflowBranches) && agent.workflowBranches.length) {
    sections.push(
      formatPromptList(
        'WORKFLOW BRANCHES',
        agent.workflowBranches,
        (branch) => `${branch.trigger}: ${branch.action}`
      )
    );
  }

  if (Array.isArray(agent.outcomes) && agent.outcomes.length) {
    sections.push(
      formatPromptList(
        'ALLOWED OUTCOMES',
        agent.outcomes,
        (outcome) => `${outcome.id}: ${outcome.label}`
      )
    );
  }

  if (Array.isArray(agent.escalationRules) && agent.escalationRules.length) {
    sections.push(
      formatPromptList(
        'ESCALATION RULES',
        agent.escalationRules,
        (rule) => `${rule.when}: ${rule.then}`
      )
    );
  }

  if (Array.isArray(agent.complianceGuardrails) && agent.complianceGuardrails.length) {
    sections.push(
      formatPromptList('NON-NEGOTIABLE GUARDRAILS', agent.complianceGuardrails)
    );
  }

  if (Array.isArray(agent.allowedActions) && agent.allowedActions.length) {
    sections.push(
      formatPromptList('ALLOWED ACTIONS', agent.allowedActions)
    );
  }

  return sections.join('');
}

module.exports = {
  AGENTS_FILE,
  AGENT_RUNTIME_FILE,
  INTERNAL_AGENT_FIELDS,
  buildAgentWorkflowPromptBlock,
  findAgentById,
  mergeAgentRuntime,
  readAgentRuntimeMap,
  readAgentsMerged,
  readBaseAgents,
  stripAgentForDetail,
  stripAgentForSummary,
  writeBaseAgents,
};
