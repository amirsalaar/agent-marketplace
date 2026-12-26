import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { buildArtifacts, isObject, marketplaceRoot, readJson, type MarketplaceCatalog } from "./marketplace-lib";

const root = marketplaceRoot(import.meta.url);
const catalogRaw = readJson(join(root, "catalog/marketplace.json"));
if (!isObject(catalogRaw)) throw new Error("catalog/marketplace.json must be an object");
const catalog = catalogRaw as MarketplaceCatalog;
const artifacts = buildArtifacts(root, catalog);
for (const [relPath, content] of artifacts) {
  const path = join(root, relPath);
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content);
  console.log(`wrote ${relPath}`);
}
console.log(`Generated ${artifacts.size} marketplace files.`);
