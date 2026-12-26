import { classifyCouncilCapability, discoverCouncilCommands } from './lib/council.mjs';

const tokens = process.argv.slice(2);
if (tokens.some((token) => token !== '--council-skill')) {
  process.stderr.write('usage: detect-council.mjs [--council-skill]\n');
  process.exitCode = 1;
} else {
  const commands = discoverCouncilCommands();
  const councilSkill = tokens.includes('--council-skill');
  const council = classifyCouncilCapability({
    councilSkill,
    claude: commands.claude.available,
    gemini: commands.gemini.available,
  });
  process.stdout.write(`${JSON.stringify({
    ...commands,
    councilSkill,
    council,
    note: 'Discovery only. This command does not invoke a provider model or inspect credentials.',
  }, null, 2)}\n`);
}
