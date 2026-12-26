import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const AGENT_PLUGINS_SCHEMA_1_0 = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json";
export const AGENT_PLUGINS_SCHEMA_1_1 = "https://agent-plugins.org/schemas/1.1.0/plugin.schema.json";
export const AGENT_PLUGINS_SCHEMA = AGENT_PLUGINS_SCHEMA_1_1;
export const VALID_AGENT_PLUGINS_SCHEMAS = new Set([AGENT_PLUGINS_SCHEMA_1_0, AGENT_PLUGINS_SCHEMA_1_1]);
export const AGENT_PLUGINS_MCP_SCHEMA = "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json";
export const VALID_AGENT_PLUGINS_HOOKS_SCHEMAS = new Set([
  "https://agent-plugins.org/schemas/1.1.0/hooks.schema.json",
]);

export type LocalSource = { type: "local"; path: string };
export type GitSubdirSource = { type: "git-subdir"; url: string; path: string; ref?: string };
export type GithubSource = { type: "github"; repo: string; path?: string; ref?: string };
export type PluginSource = LocalSource | GitSubdirSource | GithubSource;

export type CatalogPlugin = {
  source: PluginSource;
  category: string;
  name?: string;
  description?: string;
  version?: string;
  author?: Record<string, string>;
  homepage?: string;
  repository?: string;
  license?: string;
  keywords?: string[];
};

export type CatalogSkill = { path: string };

export type MarketplaceCatalog = {
  name: string;
  displayName: string;
  description: string;
  owner: { name: string; email?: string };
  renames?: Record<string, string>;
  plugins: CatalogPlugin[];
  skills: CatalogSkill[];
};

export type PortablePluginManifest = {
  $schema: string;
  name: string;
  version: string;
  description: string;
  author?: Record<string, string>;
  homepage?: string;
  repository?: string;
  license?: string;
  keywords?: string[];
  extensions?: Record<string, unknown>;
};

type McpServer = {
  type: string;
  command?: string;
  args?: string[];
  env?: Record<string, string>;
  url?: string;
  headers?: Record<string, string>;
};

type PortableMcp = {
  $schema: string;
  mcpServers: Record<string, McpServer>;
};

export type PluginRecord = {
  name: string;
  version: string;
  description: string;
  author?: Record<string, string>;
  homepage?: string;
  repository?: string;
  license?: string;
  keywords?: string[];
  displayName?: string;
  hasSkills: boolean;
  hasMcp: boolean;
};

export function marketplaceRoot(metaUrl: string): string {
  return resolve(dirname(fileURLToPath(metaUrl)), "..");
}

export function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, "utf8"));
}

export function json(value: unknown): string {
  return `${JSON.stringify(value, null, 2)}\n`;
}

export function repoPath(root: string, path: string): string {
  return resolve(root, path.replace(/^\.\//, ""));
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function interfaceDisplayName(manifest: PortablePluginManifest): string | undefined {
  const openai = manifest.extensions?.["com.openai"];
  if (!isObject(openai)) return undefined;
  const iface = openai.interface;
  if (!isObject(iface)) return undefined;
  return typeof iface.displayName === "string" && iface.displayName.length > 0 ? iface.displayName : undefined;
}

export function readPluginRecord(pluginDir: string): PluginRecord {
  const manifest = readJson(join(pluginDir, "plugin.json")) as PortablePluginManifest;
  const author = isObject(manifest.author)
    ? Object.fromEntries(Object.entries(manifest.author).filter((entry): entry is [string, string] => typeof entry[1] === "string"))
    : undefined;
  return {
    name: manifest.name,
    version: manifest.version,
    description: manifest.description,
    author,
    homepage: manifest.homepage,
    repository: manifest.repository,
    license: manifest.license,
    keywords: manifest.keywords,
    displayName: interfaceDisplayName(manifest),
    hasSkills: existsSync(join(pluginDir, "skills")),
    hasMcp: existsSync(join(pluginDir, "mcp.json")),
  };
}

export function pluginRecordForEntry(root: string, entry: CatalogPlugin): PluginRecord {
  if (entry.source.type === "local") {
    return readPluginRecord(repoPath(root, entry.source.path));
  }
  return {
    name: entry.name ?? "",
    version: entry.version ?? "",
    description: entry.description ?? "",
    author: entry.author,
    homepage: entry.homepage,
    repository: entry.repository,
    license: entry.license,
    keywords: entry.keywords,
    hasSkills: false,
    hasMcp: false,
  };
}

function claudeSource(source: PluginSource): unknown {
  if (source.type === "local") return source.path;
  if (source.type === "git-subdir") {
    return { source: "git-subdir", url: source.url, path: source.path, ...(source.ref ? { ref: source.ref } : {}) };
  }
  return { source: "github", repo: source.repo, ...(source.path ? { path: source.path } : {}), ...(source.ref ? { ref: source.ref } : {}) };
}

function codexSource(source: PluginSource): unknown {
  if (source.type === "local") return { source: "local", path: source.path };
  if (source.type === "git-subdir") {
    return { source: "git-subdir", url: source.url, path: source.path, ...(source.ref ? { ref: source.ref } : {}) };
  }
  return { source: "url", url: `https://github.com/${source.repo}.git`, ...(source.ref ? { ref: source.ref } : {}) };
}

function copilotSource(source: PluginSource): unknown {
  if (source.type === "local") return source.path;
  if (source.type === "github") {
    return { source: "github", repo: source.repo, ...(source.path ? { path: source.path } : {}), ...(source.ref ? { ref: source.ref } : {}) };
  }
  return { source: "url", url: source.url, path: source.path, ...(source.ref ? { ref: source.ref } : {}) };
}

function claudeManifest(record: PluginRecord): unknown {
  return {
    name: record.name,
    version: record.version,
    description: record.description,
    ...(record.author ? { author: record.author } : {}),
    ...(record.homepage ? { homepage: record.homepage } : {}),
    ...(record.repository ? { repository: record.repository } : {}),
    ...(record.license ? { license: record.license } : {}),
    ...(record.keywords ? { keywords: record.keywords } : {}),
    ...(record.hasSkills ? { skills: "./skills/" } : {}),
    ...(record.hasMcp ? { mcpServers: "./.mcp.json" } : {}),
  };
}

function claudeMcp(portable: PortableMcp): unknown {
  const mcpServers: Record<string, unknown> = {};
  for (const [name, server] of Object.entries(portable.mcpServers)) {
    if (server.type === "stdio") {
      mcpServers[name] = {
        command: server.command,
        ...(server.args ? { args: server.args } : {}),
        ...(server.env && Object.keys(server.env).length > 0 ? { env: server.env } : {}),
      };
    } else if (server.type === "streamable-http") {
      mcpServers[name] = { type: "http", url: server.url, ...(server.headers ? { headers: server.headers } : {}) };
    } else if (server.type === "sse") {
      mcpServers[name] = { type: "sse", url: server.url, ...(server.headers ? { headers: server.headers } : {}) };
    }
  }
  return { mcpServers };
}

export function buildArtifacts(root: string, catalog: MarketplaceCatalog): Map<string, string> {
  const artifacts = new Map<string, string>();
  const pluginEntries = catalog.plugins.map((entry) => ({ entry, record: pluginRecordForEntry(root, entry) }));

  for (const { entry, record } of pluginEntries) {
    if (entry.source.type !== "local") continue;
    const pluginDir = repoPath(root, entry.source.path);
    artifacts.set(relative(root, join(pluginDir, ".claude-plugin/plugin.json")), json(claudeManifest(record)));
    const portableMcpPath = join(pluginDir, "mcp.json");
    if (existsSync(portableMcpPath)) {
      artifacts.set(relative(root, join(pluginDir, ".mcp.json")), json(claudeMcp(readJson(portableMcpPath) as PortableMcp)));
    }
  }

  const claudeMarketplace = {
    name: catalog.name,
    owner: catalog.owner,
    metadata: { description: catalog.description },
    plugins: pluginEntries.map(({ entry, record }) => ({
      name: record.name,
      source: claudeSource(entry.source),
      description: record.description,
      ...(record.keywords && record.keywords.length > 0 ? { keywords: record.keywords } : {}),
    })),
    ...(catalog.renames && Object.keys(catalog.renames).length > 0 ? { renames: catalog.renames } : {}),
  };
  artifacts.set(".claude-plugin/marketplace.json", json(claudeMarketplace));

  const codexMarketplace = {
    name: catalog.name,
    interface: { displayName: catalog.displayName },
    plugins: pluginEntries.map(({ entry, record }) => ({
      name: record.name,
      source: codexSource(entry.source),
      policy: { installation: "AVAILABLE", authentication: "ON_INSTALL" },
      category: entry.category,
    })),
  };
  artifacts.set(".agents/plugins/marketplace.json", json(codexMarketplace));

  const copilotMarketplace = {
    name: catalog.name,
    owner: catalog.owner,
    metadata: { description: catalog.description },
    plugins: pluginEntries.map(({ entry, record }) => ({
      name: record.name,
      description: record.description,
      version: record.version,
      source: copilotSource(entry.source),
      category: entry.category,
    })),
  };
  artifacts.set(".github/plugin/marketplace.json", json(copilotMarketplace));

  return artifacts;
}

function parseFrontmatter(path: string): { name?: string; description?: string } {
  const text = readFileSync(path, "utf8");
  if (!text.startsWith("---\n")) return {};
  const end = text.indexOf("\n---", 4);
  if (end === -1) return {};
  const block = text.slice(4, end);
  const result: { name?: string; description?: string } = {};
  for (const line of block.split("\n")) {
    const match = line.match(/^(name|description):\s*(.*)$/);
    if (!match) continue;
    const value = match[2].trim().replace(/^"(.*)"$/, "$1").replace(/^'(.*)'$/, "$1");
    if (match[1] === "name") result.name = value;
    if (match[1] === "description") result.description = value;
  }
  return result;
}

function skillDirs(dir: string): string[] {
  if (!existsSync(dir)) return [];
  return readdirSync(dir)
    .map((name) => join(dir, name))
    .filter((path) => statSync(path).isDirectory())
    .sort();
}

function validateSkillDir(root: string, dir: string, errors: string[], names: Map<string, string>): void {
  const skillFile = join(dir, "SKILL.md");
  if (!existsSync(skillFile)) {
    errors.push(`${relative(root, dir)}: missing SKILL.md`);
    return;
  }
  const frontmatter = parseFrontmatter(skillFile);
  if (!frontmatter.name) errors.push(`${relative(root, skillFile)}: missing frontmatter name`);
  if (!frontmatter.description) errors.push(`${relative(root, skillFile)}: missing frontmatter description`);
  const dirName = dir.split("/").pop() ?? "";
  if (frontmatter.name && frontmatter.name !== dirName) {
    errors.push(`${relative(root, skillFile)}: name "${frontmatter.name}" does not match directory "${dirName}"`);
  }
  if (frontmatter.name) {
    const previous = names.get(frontmatter.name);
    if (previous) errors.push(`duplicate skill name "${frontmatter.name}" in ${previous} and ${relative(root, dir)}`);
    else names.set(frontmatter.name, relative(root, dir));
  }
}

export function validateMarketplace(root: string): string[] {
  const errors: string[] = [];
  const catalogPath = join(root, "catalog/marketplace.json");
  if (!existsSync(catalogPath)) return ["catalog/marketplace.json: missing"];

  let catalog: MarketplaceCatalog;
  try {
    const raw = readJson(catalogPath);
    if (!isObject(raw)) return ["catalog/marketplace.json: must be an object"];
    catalog = raw as MarketplaceCatalog;
  } catch (error) {
    return [`catalog/marketplace.json: invalid JSON (${error instanceof Error ? error.message : String(error)})`];
  }

  if (!catalog.name) errors.push("catalog: missing name");
  if (!catalog.displayName) errors.push("catalog: missing displayName");
  if (!catalog.description) errors.push("catalog: missing description");
  if (!catalog.owner?.name) errors.push("catalog: missing owner.name");
  if (!Array.isArray(catalog.plugins)) errors.push("catalog: plugins must be an array");
  if (!Array.isArray(catalog.skills)) errors.push("catalog: skills must be an array");
  if (errors.length > 0) return errors;

  const skillNames = new Map<string, string>();
  const currentPluginNames = new Set<string>();
  const catalogLocalDirs = new Set<string>();

  for (const entry of catalog.plugins) {
    if (!entry.category) errors.push("catalog plugin: missing category");
    if (!entry.source?.type) {
      errors.push("catalog plugin: missing source.type");
      continue;
    }
    const record = pluginRecordForEntry(root, entry);
    if (!record.name) errors.push("catalog plugin: missing name");
    if (currentPluginNames.has(record.name)) errors.push(`duplicate plugin name "${record.name}"`);
    currentPluginNames.add(record.name);

    if (entry.source.type !== "local") continue;

    const pluginDir = repoPath(root, entry.source.path);
    const relDir = relative(root, pluginDir);
    if (!existsSync(pluginDir)) {
      errors.push(`${relDir}: plugin directory missing`);
      continue;
    }
    catalogLocalDirs.add(pluginDir);
    if (existsSync(join(pluginDir, ".codex-plugin"))) {
      errors.push(`${relDir}: legacy .codex-plugin directory must be removed`);
    }
    if (!existsSync(join(pluginDir, "plugin.json"))) {
      errors.push(`${relDir}: missing plugin.json`);
      continue;
    }
    const manifest = readJson(join(pluginDir, "plugin.json")) as PortablePluginManifest;
    if (!VALID_AGENT_PLUGINS_SCHEMAS.has(manifest.$schema)) {
      errors.push(
        `${relDir}/plugin.json: $schema must be one of ${Array.from(VALID_AGENT_PLUGINS_SCHEMAS).join(", ")}`
      );
    }
    const portableHooksPath = join(pluginDir, "hooks.json");
    if (existsSync(portableHooksPath)) {
      try {
        const hooksDoc = readJson(portableHooksPath) as {
          $schema?: string;
          hooks?: Record<string, Array<{ command?: string }>>;
        };
        if (!hooksDoc.$schema || !VALID_AGENT_PLUGINS_HOOKS_SCHEMAS.has(hooksDoc.$schema)) {
          errors.push(`${relDir}/hooks.json: $schema must be https://agent-plugins.org/schemas/1.1.0/hooks.schema.json`);
        }
        if (!isObject(hooksDoc.hooks)) {
          errors.push(`${relDir}/hooks.json: missing hooks object`);
        } else {
          for (const [ev, handlers] of Object.entries(hooksDoc.hooks)) {
            if (!Array.isArray(handlers) || handlers.length === 0) {
              errors.push(`${relDir}/hooks.json: event "${ev}" must be a non-empty array`);
              continue;
            }
            for (const h of handlers) {
              if (!h.command || !h.command.startsWith("./")) {
                errors.push(`${relDir}/hooks.json: event "${ev}" command must start with "./"`);
              } else if (!existsSync(resolve(pluginDir, h.command.slice(2)))) {
                errors.push(`${relDir}/hooks.json: event "${ev}" command target missing (${h.command})`);
              }
            }
          }
        }
      } catch (error) {
        errors.push(`${relDir}/hooks.json: invalid JSON (${error instanceof Error ? error.message : String(error)})`);
      }
    }
    for (const skillDir of skillDirs(join(pluginDir, "skills"))) {
      validateSkillDir(root, skillDir, errors, skillNames);
    }
  }

  const pluginsDir = join(root, "plugins");
  if (existsSync(pluginsDir)) {
    for (const dir of skillDirs(pluginsDir)) {
      if (!catalogLocalDirs.has(dir)) {
        errors.push(`${relative(root, dir)}: plugin directory is not listed in catalog/marketplace.json`);
      }
    }
  }

  for (const entry of catalog.skills) {
    const dir = repoPath(root, entry.path);
    if (!existsSync(dir)) errors.push(`${entry.path}: standalone skill directory missing`);
    else validateSkillDir(root, dir, errors, skillNames);
  }

  const expected = buildArtifacts(root, catalog);
  for (const [relPath, content] of expected) {
    const fullPath = join(root, relPath);
    if (!existsSync(fullPath)) {
      errors.push(`${relPath}: missing generated file (run bun scripts/generate-marketplace.ts)`);
    } else if (readFileSync(fullPath, "utf8") !== content) {
      errors.push(`${relPath}: out of date (run bun scripts/generate-marketplace.ts)`);
    }
  }

  return errors;
}
