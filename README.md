# Agent Marketplace

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](./LICENSE)

A portable [Agent Plugins](https://agent-plugins.org) & [Agent Skills](https://agentskills.io) marketplace for **Claude Code**, **OpenAI Codex**, **GitHub Copilot CLI**, **Pi**, **Antigravity**, **Hermes**, and **[sksync](https://github.com/amirsalaar/sksync)**.

## Install

### Claude Code

```bash
claude plugin marketplace add amirsalaar/agent-marketplace
claude plugin install autonomous-swe@agent-marketplace
claude plugin install ac-council@agent-marketplace
claude plugin install ac-sdlc@agent-marketplace
claude plugin install ac-agents@agent-marketplace
```

### Multi-Harness Sync via `sksync` (Recommended)

```bash
bun add -g github:amirsalaar/sksync
sksync add amirsalaar/agent-marketplace --profile core
sksync sync
```

### OpenAI Codex

```bash
codex plugin marketplace add amirsalaar/agent-marketplace
codex plugin add autonomous-swe@agent-marketplace
```

### Standalone Skills (`npx skills`)

```bash
npx --yes skills add amirsalaar/agent-marketplace -g
```

## Plugins

| Plugin | Version | Category | Description |
| :--- | :---: | :--- | :--- |
| [`autonomous-swe`](./plugins/autonomous-swe) | `2.1.0` | Development | 6-phase Autonomous Planner/Executor SWE lifecycle with dedicated headless CLI session dispatch (`cli` default) plus `native` & `orca` backends, cached multi-harness onboarding, shared-cache worktrees, deterministic gates, 2-role blind PR review, and optional deploy verification. |
| [`ac-council`](./plugins/ac-council) | `1.0.0` | Productivity | Cross-vendor LLM council orchestrator (`/convene` command + `council` skill) spanning GPT, Gemini (via Antigravity `agy`), and Claude. |
| [`ac-sdlc`](./plugins/ac-sdlc) | `1.0.2` | Development | Evidence-driven software delivery workflow (`/deliver-sdlc`) with planning, refute-biased verification, safe ship gates, and cross-vendor critique. |
| [`ac-agents`](./plugins/ac-agents) | `1.0.0` | Engineering | 37 specialist subagent definitions spanning engineering, architecture, cloud, data, product, and go-to-market roles. |

## Standalone Skills

| Skill | Description |
| :--- | :--- |
| [`business-storytelling`](./skills/business-storytelling) | Craft persuasive business narratives, presentations, executive updates, and pitches using the *Everyday Business Storytelling* framework. |
| [`deep-research-delegate`](./skills/deep-research-delegate) | Delegate deep, multi-source cited research reports from Codex or other harnesses to Claude Code's `/deep-research` workflow headlessly. |
| [`eval-engineering`](./skills/eval-engineering) | Build product LLM/agent eval systems (error analysis, failure taxonomies, calibrated judges, CI regression) and benchmark tasks. |
| [`macos-cleanup`](./skills/macos-cleanup) | Safely inspect and reclaim macOS disk space across Homebrew, package caches, VM images, and agent worktrees/caches. |

## Repository Layout

```text
catalog/marketplace.json          # Canonical Agent Plugins catalog + sksync profiles
.claude-plugin/marketplace.json   # Generated Claude Code marketplace index
.agents/plugins/marketplace.json  # Generated Codex marketplace index
.github/plugin/marketplace.json   # Generated GitHub Copilot marketplace index
plugins/                          # Cohesive multi-component plugins (Agent Plugins 1.0/1.1)
skills/                           # Standalone Agent Skills (agentskills.io)
scripts/                          # Marketplace generator, validator, and plugin test scripts
```

## Development & Validation

After editing any plugin manifest, skill, or `catalog/marketplace.json`, regenerate and validate all catalogs:

```bash
bun run generate
bun run validate
bun run test
```

## License

Licensed under the **Apache License, Version 2.0** — see [LICENSE](./LICENSE) and [NOTICE](./NOTICE).
