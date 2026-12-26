import { lstat, mkdir, writeFile } from 'node:fs/promises';
import { dirname, isAbsolute, relative, resolve } from 'node:path';

import { createInitialRunState } from './lib/run-state.mjs';

function parseArguments(tokens) {
  const values = {};
  for (let index = 0; index < tokens.length; index += 1) {
    const token = tokens[index];
    if (!['--goal', '--repo', '--output', '--max-rounds', '--deadline-min'].includes(token)) {
      throw new Error(`unknown option: ${token}`);
    }
    const value = tokens[index + 1];
    if (!value || value.startsWith('--')) throw new Error(`missing value for ${token}`);
    values[token.slice(2)] = value;
    index += 1;
  }
  return values;
}

function parsePositiveInteger(value, option) {
  const parsed = Number(value);
  if (!Number.isInteger(parsed) || parsed <= 0) throw new Error(`${option} must be a positive integer`);
  return parsed;
}

function isInside(directory, path) {
  const difference = relative(directory, path);
  return difference.length > 0
    && dirname(difference) === '.'
    && !difference.startsWith('..')
    && !isAbsolute(difference);
}

async function ensureRealDirectory(path, label) {
  let metadata;
  try {
    metadata = await lstat(path);
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    await mkdir(path);
    metadata = await lstat(path);
  }
  if (metadata.isSymbolicLink()) throw new Error(`${label} must not be a symlink`);
  if (!metadata.isDirectory()) throw new Error(`${label} must be a directory`);
}

async function ensureRuntimeStateDirectory(repository) {
  const codexDirectory = resolve(repository, '.codex');
  const stateDirectory = resolve(codexDirectory, 'sdlc-runs');
  await ensureRealDirectory(codexDirectory, '.codex');
  await ensureRealDirectory(stateDirectory, '.codex/sdlc-runs');
  return stateDirectory;
}

async function main() {
  const options = parseArguments(process.argv.slice(2));
  if (!options.goal || !options.repo || !options.output) {
    throw new Error('usage: init-run-state.mjs --goal <goal> --repo <absolute-path> --output <path-inside-.codex/sdlc-runs> [--max-rounds <n>] [--deadline-min <n>]');
  }
  if (!isAbsolute(options.repo)) throw new Error('--repo must be an absolute path');

  const output = resolve(options.output);
  const stateDirectory = await ensureRuntimeStateDirectory(options.repo);
  if (!isInside(stateDirectory, output)) throw new Error(`--output must be inside ${stateDirectory}`);

  const state = createInitialRunState({
    goal: options.goal,
    repo: options.repo,
    maxRounds: options['max-rounds'] ? parsePositiveInteger(options['max-rounds'], '--max-rounds') : 3,
    deadlineMinutes: options['deadline-min'] ? parsePositiveInteger(options['deadline-min'], '--deadline-min') : null,
  });

  await writeFile(output, `${JSON.stringify(state, null, 2)}\n`, { encoding: 'utf8', flag: 'wx' });
  process.stdout.write(`${output}\n`);
}

main().catch((error) => {
  const detail = error.code === 'EEXIST' ? `state file already exists: ${error.path}` : error.message;
  process.stderr.write(`${detail}\n`);
  process.exitCode = 1;
});
