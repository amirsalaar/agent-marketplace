import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const pluginRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const marketplaceRoot = resolve(pluginRoot, '../..');
const claudeMarketplacePath = resolve(marketplaceRoot, '.claude-plugin/marketplace.json');
const codexMarketplacePath = resolve(marketplaceRoot, '.agents/plugins/marketplace.json');
const portableManifestPath = resolve(pluginRoot, 'plugin.json');
const claudeManifestPath = resolve(pluginRoot, '.claude-plugin/plugin.json');
const agentsDir = resolve(pluginRoot, 'agents');

test('registers ac-agents in the parent marketplace with Agent Plugins 1.0 manifest', async () => {
  const [claudeMarketplace, codexMarketplace] = await Promise.all([
    readFile(claudeMarketplacePath, 'utf8').then(JSON.parse),
    readFile(codexMarketplacePath, 'utf8').then(JSON.parse),
  ]);
  const claudeEntry = claudeMarketplace.plugins.find((plugin) => plugin.name === 'ac-agents');
  const codexEntry = codexMarketplace.plugins.find((plugin) => plugin.name === 'ac-agents');

  assert.deepEqual(claudeEntry, {
    name: 'ac-agents',
    source: './plugins/ac-agents',
    description: '37 specialist subagent definitions spanning engineering, cloud, data, product, and go-to-market roles.',
    keywords: ['agents', 'subagents', 'engineering', 'cloud', 'product'],
  });
  assert.equal(codexEntry.source.path, './plugins/ac-agents');

  const [portableManifest, claudeManifest] = await Promise.all([
    readFile(portableManifestPath, 'utf8').then(JSON.parse),
    readFile(claudeManifestPath, 'utf8').then(JSON.parse),
  ]);
  assert.equal(portableManifest.name, 'ac-agents');
  assert.equal(claudeManifest.name, 'ac-agents');
  assert.equal(portableManifest.version, claudeManifest.version);
  const iface = portableManifest.extensions['com.openai'].interface;
  assert.equal(iface.displayName, 'AC Agents');
  assert.equal(iface.developerName, 'Amirsalar Sojoudi');
  assert.ok(Array.isArray(iface.capabilities));
  assert.ok(iface.capabilities.includes('engineering'));

  const files = await readdir(agentsDir);
  const mdAgents = files.filter((f) => f.endsWith('.md'));
  assert.equal(mdAgents.length, 37);

  const sampleAgent = await readFile(resolve(agentsDir, 'ai-engineer.md'), 'utf8');
  assert.match(sampleAgent, /^---\nname: ai-engineer\ndescription:/);
});
