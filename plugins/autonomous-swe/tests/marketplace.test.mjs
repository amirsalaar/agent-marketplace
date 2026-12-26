import assert from 'node:assert/strict';
import { access, readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';

const pluginRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const marketplaceRoot = resolve(pluginRoot, '../..');
const claudeMarketplacePath = resolve(marketplaceRoot, '.claude-plugin/marketplace.json');
const codexMarketplacePath = resolve(marketplaceRoot, '.agents/plugins/marketplace.json');
const portableManifestPath = resolve(pluginRoot, 'plugin.json');
const claudeManifestPath = resolve(pluginRoot, '.claude-plugin/plugin.json');
const skillPath = resolve(pluginRoot, 'skills/autonomous-swe/SKILL.md');
const readmePath = resolve(pluginRoot, 'README.md');

test('registers autonomous-swe in the parent marketplace with Agent Plugins 1.0 manifest', async () => {
  const [claudeMarketplace, codexMarketplace] = await Promise.all([
    readFile(claudeMarketplacePath, 'utf8').then(JSON.parse),
    readFile(codexMarketplacePath, 'utf8').then(JSON.parse),
  ]);
  const claudeEntry = claudeMarketplace.plugins.find((plugin) => plugin.name === 'autonomous-swe');
  const codexEntry = codexMarketplace.plugins.find((plugin) => plugin.name === 'autonomous-swe');

  assert.equal(claudeEntry.source, './plugins/autonomous-swe');
  assert.equal(codexEntry.source.path, './plugins/autonomous-swe');

  const [portableManifest, claudeManifest] = await Promise.all([
    readFile(portableManifestPath, 'utf8').then(JSON.parse),
    readFile(claudeManifestPath, 'utf8').then(JSON.parse),
  ]);
  assert.equal(portableManifest.name, 'autonomous-swe');
  assert.equal(claudeManifest.name, 'autonomous-swe');
  assert.equal(portableManifest.version, claudeManifest.version);
  assert.equal(claudeManifest.skills, './skills/');
  await access(skillPath);
  await access(readmePath);
});
