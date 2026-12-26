import { spawnSync } from 'node:child_process';

export function classifyCouncilCapability({ councilSkill, claude, gemini }) {
  if (councilSkill) return { mode: 'council-skill', reason: 'council skill is available' };
  if (claude && gemini) return { mode: 'direct', reason: 'claude and gemini commands are available' };
  if (!claude && !gemini) return { mode: 'unavailable', reason: 'claude and gemini commands are unavailable' };
  return {
    mode: 'single-vendor',
    reason: claude ? 'gemini command is unavailable' : 'claude command is unavailable',
  };
}

export function commandLookupInvocation(command, platform = process.platform) {
  if (!['claude', 'gemini'].includes(command)) throw new Error(`unsupported provider command: ${command}`);
  return { file: platform === 'win32' ? 'where' : 'which', args: [command] };
}

function locateCommand(command) {
  const invocation = commandLookupInvocation(command);
  const lookup = spawnSync(invocation.file, invocation.args, { encoding: 'utf8', timeout: 2_000 });
  if (lookup.status !== 0) return null;
  const path = lookup.stdout.trim();
  return path.length > 0 ? path : null;
}

export function discoverCouncilCommands({ locate = locateCommand } = {}) {
  const claude = locate('claude');
  const gemini = locate('gemini');
  return {
    claude: { available: claude !== null, path: claude },
    gemini: { available: gemini !== null, path: gemini },
  };
}
