# `agent-marketplace` — Project Instructions

Public Agent Plugins (`1.0`/`1.1`) and standalone Agent Skills marketplace consumed by Claude Code, Codex, GitHub Copilot CLI, Pi, Antigravity, Hermes, and `sksync`.

## Architecture

```text
catalog/marketplace.json          # Canonical catalog + profiles (single source of truth)
.claude-plugin/marketplace.json   # Generated Claude Code marketplace index
.agents/plugins/marketplace.json  # Generated Codex marketplace index
.github/plugin/marketplace.json   # Generated Copilot marketplace index
plugins/<pack>/                   # Cohesive plugins (plugin.json, skills/, agents/, commands/, hooks/)
skills/<name>/                    # Standalone skills (SKILL.md + optional scripts/references)
scripts/                          # Generator, validator, and pack validation scripts
```

## Modification Rules

1. **Single source of truth**: Every skill lives once under `plugins/<pack>/skills/<skill>/` or `skills/<skill>/`. Never duplicate skill directories.
2. **Plugin changes**:
   - Edit `plugins/<pack>/plugin.json` and bump the version.
   - Keep skill frontmatter `version:` aligned with `plugin.json` when present.
   - Do not give a command and a skill the same name inside the same plugin pack.
3. **Regenerate & validate**:
   - Always run `bun scripts/generate-marketplace.ts` and `bun scripts/validate-marketplace.ts` after changing `catalog/marketplace.json` or any `plugins/<pack>/plugin.json` / `mcp.json`.
   - Never hand-edit generated `.claude-plugin/marketplace.json`, `.agents/plugins/marketplace.json`, `.github/plugin/marketplace.json`, or `plugins/<pack>/.claude-plugin/plugin.json`.
4. **Public repository hygiene**: Never commit personal paths, private company references, or secrets.

## Verification Commands

```bash
bun scripts/validate-marketplace.ts
node --test plugins/*/tests/marketplace.test.mjs
python3 -m unittest discover -s plugins/autonomous-swe/tests -v
bash plugins/ac-council/skills/council/scripts/checks.sh
node plugins/ac-sdlc/skills/sdlc-delivery/scripts/checks.mjs
claude plugin validate .
for p in ac-council ac-agents ac-sdlc autonomous-swe; do
  claude plugin validate "plugins/$p"
done
```
