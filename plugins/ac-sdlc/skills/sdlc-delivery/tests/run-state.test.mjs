import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { access, mkdir, mkdtemp, readFile, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, win32 } from 'node:path';
import test from 'node:test';

import {
  createInitialRunState,
  validateRunState,
} from '../scripts/lib/run-state.mjs';

const scriptsDirectory = new URL('../scripts/', import.meta.url);

test('creates a valid Detect state with a deterministic slug', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
    now: '2026-09-04T12:00:00.000Z',
  });

  assert.equal(state.runId, 'ship-a-reliable-workflow');
  assert.equal(state.phase, 'detect');
  assert.deepEqual(state.phaseHistory, ['detect']);
  assert.equal(state.status, 'active');
  assert.deepEqual(validateRunState(state), []);
});

test('uses the host path semantics supplied by the runtime', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: 'C:\\workspace\\repo',
    isAbsolutePath: win32.isAbsolute,
  });

  assert.deepEqual(validateRunState(state, { isAbsolutePath: win32.isAbsolute }), []);
});

test('rejects a needs-user-input state without a pending approval', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.status = 'needs_user_input';

  assert.match(validateRunState(state).join('\n'), /pendingApproval/);
});

test('rejects an active state that retains a pending approval', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.pendingApproval = {
    action: 'push branch',
    reason: 'external mutation',
    askedAt: '2026-09-04T12:00:00.000Z',
  };

  assert.match(validateRunState(state).join('\n'), /active state cannot have pendingApproval/);
});

test('rejects a stopped state without a stop reason', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.status = 'goal_not_reached';

  assert.match(validateRunState(state).join('\n'), /stopReason/);
});

test('rejects unknown top-level fields', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.unexpected = true;

  assert.match(validateRunState(state).join('\n'), /unexpected/);
});

test('rejects a phase history that bypasses verification and land gates', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.phase = 'merge_deploy_e2e';
  state.phaseHistory = ['detect', 'merge_deploy_e2e'];
  state.status = 'completed';

  assert.match(validateRunState(state).join('\n'), /illegal phase transition/);
});

test('rejects completion before the delivery lifecycle reaches a terminal phase', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.status = 'completed';

  assert.match(validateRunState(state).join('\n'), /completed requires a terminal delivery phase/);
});

test('accepts capability facts for forge, CI, and deployment evidence', () => {
  const state = createInitialRunState({
    goal: 'Ship a reliable workflow',
    repo: '/tmp/repository',
  });
  state.capabilities.forge = { kind: 'github', authenticated: true };
  state.capabilities.ci = { status: 'available', evidence: 'gh run list succeeded' };
  state.capabilities.deployment = {
    environment: 'development',
    evidence: 'workflow deploys main to dev.example.test',
  };

  assert.deepEqual(validateRunState(state), []);
});

test('initialization CLI writes a contained state without overwriting it', async () => {
  const repository = await mkdtemp(join(tmpdir(), 'ac-sdlc-repository-'));
  const output = join(repository, '.codex', 'sdlc-runs', 'run.json');
  const script = new URL('init-run-state.mjs', scriptsDirectory);
  const validateScript = new URL('validate-run-state.mjs', scriptsDirectory);

  const created = spawnSync(process.execPath, [
    script.pathname,
    '--goal',
    'Ship a reliable workflow',
    '--repo',
    repository,
    '--output',
    output,
    '--max-rounds',
    '4',
  ], { encoding: 'utf8' });

  assert.equal(created.status, 0, created.stderr);
  assert.equal(JSON.parse(await readFile(output, 'utf8')).maxRounds, 4);

  const validated = spawnSync(process.execPath, [validateScript.pathname, output], {
    encoding: 'utf8',
  });
  assert.equal(validated.status, 0, validated.stderr);

  const repeated = spawnSync(process.execPath, [
    script.pathname,
    '--goal',
    'Ship a reliable workflow',
    '--repo',
    repository,
    '--output',
    output,
  ], { encoding: 'utf8' });
  assert.notEqual(repeated.status, 0);
  assert.match(repeated.stderr, /already exists/);

  const outside = spawnSync(process.execPath, [
    script.pathname,
    '--goal',
    'Ship a reliable workflow',
    '--repo',
    repository,
    '--output',
    join(repository, 'outside.json'),
  ], { encoding: 'utf8' });
  assert.notEqual(outside.status, 0);
  assert.match(outside.stderr, /\.codex\/sdlc-runs/);
});

test('initialization CLI rejects a symlinked runtime state directory', async () => {
  const root = await mkdtemp(join(tmpdir(), 'ac-sdlc-symlink-'));
  const repository = join(root, 'repository');
  const escaped = join(root, 'escaped');
  const output = join(repository, '.codex', 'sdlc-runs', 'probe.json');
  const script = new URL('init-run-state.mjs', scriptsDirectory);

  await mkdir(join(repository, '.codex'), { recursive: true });
  await mkdir(escaped, { recursive: true });
  await symlink(escaped, join(repository, '.codex', 'sdlc-runs'));

  const result = spawnSync(process.execPath, [
    script.pathname,
    '--goal',
    'Reject symlink escape',
    '--repo',
    repository,
    '--output',
    output,
  ], { encoding: 'utf8' });

  assert.notEqual(result.status, 0);
  assert.match(result.stderr, /must not be a symlink/);
  await assert.rejects(access(join(escaped, 'probe.json')));
});
