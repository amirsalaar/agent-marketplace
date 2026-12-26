import { marketplaceRoot, validateMarketplace } from "./marketplace-lib";

const root = marketplaceRoot(import.meta.url);
const errors = validateMarketplace(root);
if (errors.length > 0) {
  for (const error of errors) console.error(`ERROR: ${error}`);
  process.exit(1);
}
console.log("Marketplace validation passed.");
