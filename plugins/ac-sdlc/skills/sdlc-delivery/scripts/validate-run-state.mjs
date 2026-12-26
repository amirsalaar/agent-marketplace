import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';

import { validateRunState } from './lib/run-state.mjs';

async function main() {
  const [input] = process.argv.slice(2);
  if (!input || process.argv.length !== 3) throw new Error('usage: validate-run-state.mjs <state-file>');
  const path = resolve(input);
  const state = JSON.parse(await readFile(path, 'utf8'));
  const errors = validateRunState(state);
  if (errors.length > 0) {
    process.stderr.write(`${errors.join('\n')}\n`);
    process.exitCode = 1;
    return;
  }
  process.stdout.write(`valid run state: ${path}\n`);
}

main().catch((error) => {
  process.stderr.write(`${error.message}\n`);
  process.exitCode = 1;
});
