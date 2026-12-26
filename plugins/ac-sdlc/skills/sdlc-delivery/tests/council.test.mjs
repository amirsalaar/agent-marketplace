import assert from 'node:assert/strict';
import test from 'node:test';

import {
  classifyCouncilCapability,
  commandLookupInvocation,
  discoverCouncilCommands,
} from '../scripts/lib/council.mjs';

test('prefers an installed council skill when it is available', () => {
  assert.deepEqual(
    classifyCouncilCapability({ councilSkill: true, claude: false, gemini: false }),
    { mode: 'council-skill', reason: 'council skill is available' },
  );
});

test('uses direct Claude and Gemini reviews when both commands are available', () => {
  assert.deepEqual(
    classifyCouncilCapability({ councilSkill: false, claude: true, gemini: true }),
    { mode: 'direct', reason: 'claude and gemini commands are available' },
  );
});

test('continues with a single-vendor review when direct council is incomplete', () => {
  assert.deepEqual(
    classifyCouncilCapability({ councilSkill: false, claude: true, gemini: false }),
    { mode: 'single-vendor', reason: 'gemini command is unavailable' },
  );
});

test('uses a shell-free executable lookup for each fixed provider command', () => {
  assert.deepEqual(commandLookupInvocation('claude', 'darwin'), {
    file: 'which',
    args: ['claude'],
  });
  assert.deepEqual(commandLookupInvocation('gemini', 'win32'), {
    file: 'where',
    args: ['gemini'],
  });
  assert.throws(() => commandLookupInvocation('unknown', 'darwin'), /unsupported provider command/);
});

test('discovers only fixed Claude and Gemini command names', () => {
  const calls = [];
  const result = discoverCouncilCommands({
    locate: (command) => {
      calls.push(command);
      return command === 'claude' ? '/usr/local/bin/claude' : null;
    },
  });

  assert.deepEqual(calls, ['claude', 'gemini']);
  assert.deepEqual(result, {
    claude: { available: true, path: '/usr/local/bin/claude' },
    gemini: { available: false, path: null },
  });
});
