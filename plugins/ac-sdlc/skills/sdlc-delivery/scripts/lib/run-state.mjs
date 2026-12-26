import { isAbsolute } from 'node:path';

export const PHASES = Object.freeze([
  'detect',
  'understand',
  'plan',
  'implement',
  'verify',
  'ship',
  'review_respond',
  'land',
  'merge_deploy_e2e',
  'fix_forward',
]);

export const STATUSES = Object.freeze([
  'active',
  'needs_user_input',
  'blocked',
  'goal_not_reached',
  'completed',
]);

export const PHASE_TRANSITIONS = Object.freeze({
  detect: ['understand'],
  understand: ['plan'],
  plan: ['implement'],
  implement: ['verify'],
  verify: ['plan', 'ship'],
  ship: ['review_respond'],
  review_respond: ['land'],
  land: ['merge_deploy_e2e'],
  merge_deploy_e2e: ['fix_forward'],
  fix_forward: [],
});

const TERMINAL_DELIVERY_PHASES = new Set(['land', 'merge_deploy_e2e', 'fix_forward']);

const TOP_LEVEL_KEYS = new Set([
  'version',
  'runId',
  'goal',
  'repo',
  'status',
  'phase',
  'phaseHistory',
  'round',
  'maxRounds',
  'startedAt',
  'updatedAt',
  'deadline',
  'branch',
  'worktree',
  'progress',
  'capabilities',
  'evidence',
  'pendingApproval',
  'stopReason',
]);

const isRecord = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const isPositiveInteger = (value) => Number.isInteger(value) && value > 0;
const isNonNegativeInteger = (value) => Number.isInteger(value) && value >= 0;
const isNonEmptyString = (value) => typeof value === 'string' && value.trim().length > 0;
const hasOnlyKeys = (value, keys) => Object.keys(value).every((key) => keys.includes(key));

const isIsoTimestamp = (value) => {
  if (!isNonEmptyString(value)) return false;
  const timestamp = Date.parse(value);
  return Number.isFinite(timestamp) && new Date(timestamp).toISOString() === value;
};

export function slugifyGoal(goal) {
  return String(goal)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 64) || 'sdlc-run';
}

function normalizeTimestamp(now) {
  const parsed = now instanceof Date ? now : new Date(now);
  if (Number.isNaN(parsed.valueOf())) throw new TypeError('now must be a valid date or ISO timestamp');
  return parsed.toISOString();
}

function validateInitializationOptions({ goal, repo, maxRounds, deadlineMinutes, isAbsolutePath }) {
  if (!isNonEmptyString(goal)) throw new TypeError('goal must be a non-empty string');
  if (!isNonEmptyString(repo) || !isAbsolutePath(repo)) throw new TypeError('repo must be an absolute path');
  if (!isPositiveInteger(maxRounds)) throw new TypeError('maxRounds must be a positive integer');
  if (deadlineMinutes !== null && !isPositiveInteger(deadlineMinutes)) {
    throw new TypeError('deadlineMinutes must be null or a positive integer');
  }
}

export function createInitialRunState({
  goal,
  repo,
  maxRounds = 3,
  deadlineMinutes = null,
  now = new Date(),
  isAbsolutePath = isAbsolute,
}) {
  validateInitializationOptions({ goal, repo, maxRounds, deadlineMinutes, isAbsolutePath });
  const timestamp = normalizeTimestamp(now);
  const expiresAt = deadlineMinutes === null
    ? null
    : new Date(Date.parse(timestamp) + deadlineMinutes * 60_000).toISOString();

  const state = {
    version: 1,
    runId: slugifyGoal(goal),
    goal: goal.trim(),
    repo,
    status: 'active',
    phase: 'detect',
    phaseHistory: ['detect'],
    round: 0,
    maxRounds,
    startedAt: timestamp,
    updatedAt: timestamp,
    deadline: { expiresAt },
    branch: { base: null, working: null, head: null },
    worktree: { path: null, mode: 'unknown' },
    progress: {
      lastSignal: 'run initialized',
      lastAdvancedAt: timestamp,
      stalledRounds: 0,
    },
    capabilities: {
      subagents: 'unknown',
      council: { mode: 'unknown', councilSkill: false, claude: false, gemini: false },
      forge: { kind: 'unknown', authenticated: null },
      ci: { status: 'unknown', evidence: null },
      deployment: { environment: 'unknown', evidence: null },
    },
    evidence: [],
    pendingApproval: null,
    stopReason: null,
  };

  const errors = validateRunState(state, { isAbsolutePath });
  if (errors.length > 0) throw new Error(errors.join('\n'));
  return state;
}

function validateDeadline(value, errors) {
  if (!isRecord(value) || !hasOnlyKeys(value, ['expiresAt'])) {
    errors.push('deadline must contain only expiresAt');
    return;
  }
  if (value.expiresAt !== null && !isIsoTimestamp(value.expiresAt)) {
    errors.push('deadline.expiresAt must be null or an ISO timestamp');
  }
}

function validateBranch(value, errors) {
  if (!isRecord(value) || !hasOnlyKeys(value, ['base', 'working', 'head'])) {
    errors.push('branch must contain only base, working, and head');
    return;
  }
  for (const key of ['base', 'working', 'head']) {
    if (value[key] !== null && !isNonEmptyString(value[key])) {
      errors.push(`branch.${key} must be null or a non-empty string`);
    }
  }
}

function validateWorktree(value, errors, isAbsolutePath) {
  if (!isRecord(value) || !hasOnlyKeys(value, ['path', 'mode'])) {
    errors.push('worktree must contain only path and mode');
    return;
  }
  if (value.path !== null && (!isNonEmptyString(value.path) || !isAbsolutePath(value.path))) {
    errors.push('worktree.path must be null or an absolute path');
  }
  if (!['unknown', 'local', 'codex-managed', 'manual'].includes(value.mode)) {
    errors.push('worktree.mode must be unknown, local, codex-managed, or manual');
  }
}

function validateProgress(value, errors) {
  if (!isRecord(value) || !hasOnlyKeys(value, ['lastSignal', 'lastAdvancedAt', 'stalledRounds'])) {
    errors.push('progress must contain only lastSignal, lastAdvancedAt, and stalledRounds');
    return;
  }
  if (!isNonEmptyString(value.lastSignal)) errors.push('progress.lastSignal must be a non-empty string');
  if (!isIsoTimestamp(value.lastAdvancedAt)) errors.push('progress.lastAdvancedAt must be an ISO timestamp');
  if (!isNonNegativeInteger(value.stalledRounds)) errors.push('progress.stalledRounds must be a non-negative integer');
}

function validateCapabilities(value, errors) {
  if (!isRecord(value) || !hasOnlyKeys(value, ['subagents', 'council', 'forge', 'ci', 'deployment'])) {
    errors.push('capabilities must contain subagents, council, forge, ci, and deployment');
    return;
  }
  if (!['unknown', 'available', 'unavailable'].includes(value.subagents)) {
    errors.push('capabilities.subagents must be unknown, available, or unavailable');
  }
  const council = value.council;
  if (!isRecord(council) || !hasOnlyKeys(council, ['mode', 'councilSkill', 'claude', 'gemini'])) {
    errors.push('capabilities.council has an invalid shape');
  } else {
    if (!['unknown', 'council-skill', 'direct', 'single-vendor', 'unavailable'].includes(council.mode)) {
      errors.push('capabilities.council.mode is invalid');
    }
    for (const key of ['councilSkill', 'claude', 'gemini']) {
      if (typeof council[key] !== 'boolean') errors.push(`capabilities.council.${key} must be boolean`);
    }
  }
  const forge = value.forge;
  if (!isRecord(forge) || !hasOnlyKeys(forge, ['kind', 'authenticated'])) {
    errors.push('capabilities.forge has an invalid shape');
  } else {
    if (!['unknown', 'none', 'github', 'gitlab', 'other'].includes(forge.kind)) errors.push('capabilities.forge.kind is invalid');
    if (forge.authenticated !== null && typeof forge.authenticated !== 'boolean') {
      errors.push('capabilities.forge.authenticated must be null or boolean');
    }
  }
  const ci = value.ci;
  if (!isRecord(ci) || !hasOnlyKeys(ci, ['status', 'evidence'])) {
    errors.push('capabilities.ci has an invalid shape');
  } else {
    if (!['unknown', 'available', 'unavailable'].includes(ci.status)) errors.push('capabilities.ci.status is invalid');
    if (ci.evidence !== null && !isNonEmptyString(ci.evidence)) errors.push('capabilities.ci.evidence must be null or a non-empty string');
  }
  const deployment = value.deployment;
  if (!isRecord(deployment) || !hasOnlyKeys(deployment, ['environment', 'evidence'])) {
    errors.push('capabilities.deployment has an invalid shape');
  } else {
    if (!['unknown', 'none', 'development', 'staging', 'production', 'other'].includes(deployment.environment)) {
      errors.push('capabilities.deployment.environment is invalid');
    }
    if (deployment.evidence !== null && !isNonEmptyString(deployment.evidence)) {
      errors.push('capabilities.deployment.evidence must be null or a non-empty string');
    }
  }
}

function validatePhaseHistory(value, phase, errors) {
  if (!Array.isArray(value) || value.length === 0) {
    errors.push('phaseHistory must be a non-empty array');
    return;
  }
  if (value[0] !== 'detect') errors.push('phaseHistory must begin with detect');
  if (value.at(-1) !== phase) errors.push('phaseHistory must end with the current phase');
  value.forEach((entry, index) => {
    if (!PHASES.includes(entry)) errors.push(`phaseHistory[${index}] is invalid`);
  });
  for (let index = 1; index < value.length; index += 1) {
    const previous = value[index - 1];
    const next = value[index];
    if (!PHASE_TRANSITIONS[previous]?.includes(next)) errors.push(`illegal phase transition: ${previous} -> ${next}`);
  }
}

function validateEvidence(value, errors) {
  if (!Array.isArray(value)) {
    errors.push('evidence must be an array');
    return;
  }
  value.forEach((entry, index) => {
    if (!isRecord(entry) || !hasOnlyKeys(entry, ['phase', 'command', 'outcome', 'summary', 'at'])) {
      errors.push(`evidence[${index}] has an invalid shape`);
      return;
    }
    if (!PHASES.includes(entry.phase)) errors.push(`evidence[${index}].phase is invalid`);
    if (!isNonEmptyString(entry.command)) errors.push(`evidence[${index}].command must be a non-empty string`);
    if (!['pass', 'fail', 'skipped', 'observed'].includes(entry.outcome)) errors.push(`evidence[${index}].outcome is invalid`);
    if (!isNonEmptyString(entry.summary)) errors.push(`evidence[${index}].summary must be a non-empty string`);
    if (!isIsoTimestamp(entry.at)) errors.push(`evidence[${index}].at must be an ISO timestamp`);
  });
}

function validatePendingApproval(value, errors) {
  if (value === null) return;
  if (!isRecord(value) || !hasOnlyKeys(value, ['action', 'reason', 'askedAt'])) {
    errors.push('pendingApproval has an invalid shape');
    return;
  }
  if (!isNonEmptyString(value.action)) errors.push('pendingApproval.action must be a non-empty string');
  if (!isNonEmptyString(value.reason)) errors.push('pendingApproval.reason must be a non-empty string');
  if (!isIsoTimestamp(value.askedAt)) errors.push('pendingApproval.askedAt must be an ISO timestamp');
}

export function validateRunState(value, { isAbsolutePath = isAbsolute } = {}) {
  const errors = [];
  if (!isRecord(value)) return ['state must be an object'];
  for (const key of Object.keys(value)) {
    if (!TOP_LEVEL_KEYS.has(key)) errors.push(`unexpected top-level field: ${key}`);
  }
  for (const key of TOP_LEVEL_KEYS) {
    if (!(key in value)) errors.push(`missing required field: ${key}`);
  }
  if (errors.length > 0) return errors;

  if (value.version !== 1) errors.push('version must be 1');
  if (!isNonEmptyString(value.runId)) errors.push('runId must be a non-empty string');
  if (!isNonEmptyString(value.goal)) errors.push('goal must be a non-empty string');
  if (!isNonEmptyString(value.repo) || !isAbsolutePath(value.repo)) errors.push('repo must be an absolute path');
  if (!STATUSES.includes(value.status)) errors.push('status is invalid');
  if (!PHASES.includes(value.phase)) errors.push('phase is invalid');
  validatePhaseHistory(value.phaseHistory, value.phase, errors);
  if (!isNonNegativeInteger(value.round)) errors.push('round must be a non-negative integer');
  if (!isPositiveInteger(value.maxRounds)) errors.push('maxRounds must be a positive integer');
  if (isNonNegativeInteger(value.round) && isPositiveInteger(value.maxRounds) && value.round > value.maxRounds) {
    errors.push('round cannot exceed maxRounds');
  }
  if (!isIsoTimestamp(value.startedAt)) errors.push('startedAt must be an ISO timestamp');
  if (!isIsoTimestamp(value.updatedAt)) errors.push('updatedAt must be an ISO timestamp');
  validateDeadline(value.deadline, errors);
  validateBranch(value.branch, errors);
  validateWorktree(value.worktree, errors, isAbsolutePath);
  validateProgress(value.progress, errors);
  validateCapabilities(value.capabilities, errors);
  validateEvidence(value.evidence, errors);
  validatePendingApproval(value.pendingApproval, errors);

  if (value.status === 'needs_user_input' && value.pendingApproval === null) errors.push('needs_user_input requires pendingApproval');
  if (value.status !== 'needs_user_input' && value.pendingApproval !== null) errors.push(`${value.status} state cannot have pendingApproval`);
  if (['blocked', 'goal_not_reached'].includes(value.status) && !isNonEmptyString(value.stopReason)) {
    errors.push(`${value.status} requires stopReason`);
  }
  if (!['blocked', 'goal_not_reached'].includes(value.status) && value.stopReason !== null) {
    errors.push('stopReason is only allowed for blocked or goal_not_reached states');
  }
  if (value.status === 'completed' && !TERMINAL_DELIVERY_PHASES.has(value.phase)) {
    errors.push('completed requires a terminal delivery phase');
  }
  return errors;
}
