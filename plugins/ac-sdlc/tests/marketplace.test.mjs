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
const skillPath = resolve(pluginRoot, 'skills/sdlc-delivery/SKILL.md');

test('registers ac-sdlc in the parent marketplace with Agent Plugins 1.0 manifest', async () => {
  const [claudeMarketplace, codexMarketplace] = await Promise.all([
    readFile(claudeMarketplacePath, 'utf8').then(JSON.parse),
    readFile(codexMarketplacePath, 'utf8').then(JSON.parse),
  ]);
  const claudeEntry = claudeMarketplace.plugins.find((plugin) => plugin.name === 'ac-sdlc');
  const codexEntry = codexMarketplace.plugins.find((plugin) => plugin.name === 'ac-sdlc');

  assert.deepEqual(claudeEntry, {
    name: 'ac-sdlc',
    source: './plugins/ac-sdlc',
    description: 'Evidence-driven software delivery workflow with planning, verification, safe ship gates, and cross-vendor critique.',
    keywords: ['sdlc', 'delivery', 'verification', 'code-review'],
  });
  assert.equal(codexEntry.source.path, './plugins/ac-sdlc');

  const [portableManifest, claudeManifest] = await Promise.all([
    readFile(portableManifestPath, 'utf8').then(JSON.parse),
    readFile(claudeManifestPath, 'utf8').then(JSON.parse),
  ]);
  assert.equal(portableManifest.name, 'ac-sdlc');
  assert.equal(claudeManifest.name, 'ac-sdlc');
  assert.equal(portableManifest.version, claudeManifest.version);
  assert.equal(claudeManifest.skills, './skills/');
  await access(skillPath);
});
