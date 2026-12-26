import { spawnSync } from 'node:child_process';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { readdir } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptsDirectory = dirname(fileURLToPath(import.meta.url));
const skillDirectory = resolve(scriptsDirectory, '..');
const testsDirectory = join(skillDirectory, 'tests');

function run(label, args, expectedStatus = 0) {
  const result = spawnSync(process.execPath, args, { cwd: skillDirectory, encoding: 'utf8' });
  if (result.status !== expectedStatus) {
    throw new Error(`${label} expected exit ${expectedStatus}, got ${result.status}\n${result.stdout}${result.stderr}`);
  }
  process.stdout.write(result.stdout);
  if (result.stderr) process.stderr.write(result.stderr);
}

async function main() {
  const tests = (await readdir(testsDirectory))
    .filter((name) => name.endsWith('.test.mjs'))
    .map((name) => join(testsDirectory, name));
  run('unit tests', ['--test', ...tests]);

  const temporaryRoot = await mkdtemp(join(tmpdir(), 'ac-sdlc-checks-'));
  try {
    const repository = join(temporaryRoot, 'repository');
    const statePath = join(repository, '.codex', 'sdlc-runs', 'run.json');
    await mkdir(repository, { recursive: true });
    run('state initialization', [join(scriptsDirectory, 'init-run-state.mjs'), '--goal', 'Validate ac-sdlc', '--repo', repository, '--output', statePath]);
    run('state validation', [join(scriptsDirectory, 'validate-run-state.mjs'), statePath]);
    run('state overwrite rejection', [join(scriptsDirectory, 'init-run-state.mjs'), '--goal', 'Validate ac-sdlc', '--repo', repository, '--output', statePath], 1);
    run('state containment rejection', [join(scriptsDirectory, 'init-run-state.mjs'), '--goal', 'Validate ac-sdlc', '--repo', repository, '--output', join(repository, 'outside.json')], 1);
  } finally {
    await rm(temporaryRoot, { recursive: true, force: true });
  }

  run('council detection', [join(scriptsDirectory, 'detect-council.mjs')]);
}

main().catch((error) => {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
});
