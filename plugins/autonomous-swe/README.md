# `autonomous-swe` — Autonomous Planner/Executor SWE Lifecycle Plugin

A portable Agent Plugin that takes a coding task from requirements to a verified deployment using a streamlined **6-phase file-backed Planner / Executor / Isolated-Verifier state machine** (`PLAN → IMPLEMENT → VERIFY_PR → REVIEW → [DEPLOY] → DONE`) — with dedicated headless CLI session dispatch (`dispatch.backend: "cli"`, default) alongside `native` subagents and optional `orca`, cached multi-harness onboarding, single-branch default & shared-cache parallel worktrees, deterministic hard gates, 2-role blind PR review & approval, and optional post-merge deployment verification with automatic rollback.

## What This Plugin Does

- **Dedicated Headless CLI Worker Dispatch (`cli` Default, Plus `native` & `orca`)**: By default (`dispatch.backend: "cli"`), `scripts/dispatch_cli.py` launches each Executor, Plan Critic, and Blind Reviewer in its own fresh headless CLI session (`codex exec`, `pi -p`, `claude -p`, `agy -p`, `copilot -p`) with strict read-only vs. write sandboxing, full context isolation, cross-harness routing without Orca, streaming run logs, `session_id` resume for Fix Mode, and parallel `batch` / `review-panel` fan-out. Both `native` (host subagents) and `orca` remain first-class options via `--dispatch-backend`.

- **Onboarding Preamble & Cached Model Routing**: Guides each user through selecting their coding harnesses (`claude`, `codex`, `copilot`, `pi`, `antigravity`, `opencode`, `cursor`, `hermes`), **Primary / Planner** model (runs inline in the main chat by default, with optional delegated Planner override), Executor workhorse model, optional distinct Reviewer model (verified deterministically with a 24h mtime-keyed cache), and optional **workflow / tooling skills** (e.g., Linear, Jira, GitHub) filtered per task.
- **Primary In-Chat Planning & Read-Only Critic (`PLAN`)**: By default (`roles.planner.mode: "inline"`), the Primary Harness authors concise `design.md` and an acyclic task DAG (`plan.json`) directly in main chat while `pre_edit_guard.py` enforces strict read-only protection on repo source files; `swe-plan-critic` verifies the DAG before execution begins.
- **Scoped TDD Implementation (`IMPLEMENT`)**: Defaults to `execution_mode: "single_branch"` for cohesive single-service tasks and opts into `parallel_worktrees` only for truly independent subsystems (auto-symlinking base `.venv` and `node_modules` caches and generating compact self-contained `tasks/T*-brief.md` via `orchestrator.py prepare-task`). Docs/diagrams updates live inside plan tasks rather than a separate phase.
- **PR Verification & Deterministic CI Stewardship (`VERIFY_PR`)**: Runs targeted local verification, opens/updates the PR, forward-merges base by exact SHA via `pr_steward.py safe-merge-base`, triages CI deterministically, and filters external PR feedback.
- **Autonomous 2-Role Blind Review & Approval (`REVIEW`)**: Enforces a two-layer gate on the exact green `head_sha`:
  1. **Layer 1 Deterministic Gate (code)**: CI status, anti-cheating test-integrity scan (blocks deleted tests, `.skip`/`.only`, lint/type suppressions on code files), hardcoded secret scan (all files), and two-tier protected-path policy.
  2. **Layer 2 Isolated Blind Panel (size-scaled read-only reviewers)**: Size `S` runs `swe-reviewer-core` (`core`: spec + security + compatibility + architecture); size `M`/`L` or protected-path diffs run `swe-reviewer-core` + `swe-reviewer-tests` (`tests`: test quality + edge cases + docs/runbooks) — with SHA-pinned consensus, oscillation detection, and `gh` CLI-first PR verification/approval (graceful `READY_FOR_HUMAN_MERGE` handoff when external approval or human merge is required). Legacy 4-role repo profiles remain supported transparently.
- **Optional Closed-Loop Deployment Safety (`DEPLOY` → `DONE`)**: When `deploy.environments` is configured, dispatches `swe-deploy-verifier` to watch rollout health, run non-destructive live smoke/E2E checks, monitor telemetry bake, and auto-rollback on regression. Non-deployed repos transition directly `REVIEW -> DONE`.

- **Fast Automatic Lifecycle Hooks (Tier 1 + Tier 2)**: Run-scoped hooks enforce merge/push safety, read-only Planner/Reviewer phases, task file scopes, anti-cheating/secret blocks (`PreToolUse`), idempotently validate/sync plans, task results, review panels, and diagrams (`PostToolUse`), and surface fast config/active-run banners on `SessionStart` with zero CLI probing.

## System Architecture (Roles, Hooks, State & Gates)

![Autonomous SWE System Architecture](./docs/autonomous-swe-architecture.svg)

## End-to-End Lifecycle Workflow

![Autonomous SWE Lifecycle Workflow](./docs/autonomous-swe-workflow.svg)

<details>
<summary>Mermaid source fallback</summary>

```mermaid
flowchart TD
    DISC["0A. Harness & Live Model Discovery (claude · codex · copilot · pi · agy)"] --> ROLES["0B. Planner / Executor / Reviewer Setup (Deterministic Model Check)"]
    ROLES --> WFS["0C. Optional Workflow Skills (Linear · Jira · GitHub SKILL.md)"]
    WFS --> DOC{"0D. Config Doctor Gate"}
    DOC -->|"Missing CLI / Unsupported Model / Missing Skill"| ROLES
    DOC -->|"Exit 0 OK"| S0
    S0["1. Preflight Init (Load workflow_skills + role models)"] --> S1["2. Planner + Plan Critic (Read-Only)"]
    S1 -->|"design.md + validated task DAG"| S2["3. Executors: TDD in Parallel Git Worktrees"]
    S2 -->|"BLOCKED_REPLAN (bounded)"| S1
    S2 -->|"Merged feature branch"| S3["4. Local Integration & E2E QA"]
    S3 -->|"Failure report (bounded)"| S2
    S3 -->|"Green"| S4["5. Docs & Diagrams Sync"]
    S4 --> S5["6. Open/Update PR & Watch CI (pr_steward.py)"]
    S5 -->|"CI failure (bounded)"| FIX["Scoped Fix Executor"]
    FIX --> S5
    S5 -->|"CI green on head_sha"| S6{"7A. Layer 1 Deterministic Gate"}
    S6 -->|"Test tampering / SAST / Secret fail"| FIX
    S6 -->|"Protected path policy"| HALT["Halt & Incident Report (No Merge)"]
    S6 -->|"Pass"| S7["7B. Isolated 4-Agent Reviewer Panel (Read-Only)"]
    S7 --> AGG{"SHA-Pinned Consensus Aggregator"}
    AGG -->|"Blocker/Major (cycles < max)"| FIX
    AGG -->|"Budget exhausted / Oscillation / Escalate"| HALT
    AGG -->|"Unanimous APPROVE on head_sha"| S8["8. Reviewer App Approves & Auto-Merges"]
    S8 --> S9["9. Deploy Watch & Live Smoke/E2E + Bake"]
    S9 -->|"Regression detected"| RB["Auto-Rollback / Revert + Incident Report"]
    S9 -->|"Verified healthy"| S10["10. Cleanup, Workflow Skill Ticket Sync & Closure"]
```

</details>

## Quick Start

### 0. Install Plugin & Harness Adapters

- **Claude Code**:
  ```text
  /plugin install autonomous-swe --marketplace amirsalaar/agent-marketplace
  ```
- **Multi-harness skills via `sksync`** (Claude Code, Codex, Pi, Antigravity, OpenCode, Hermes):
  ```bash
  sksync sync
  ```
- **Antigravity, Pi, and Codex native hooks & agent adapters** (symlinks directly to this plugin without duplicating logic):
  ```bash
  python3 skills/autonomous-swe/scripts/install_adapters.py install --harnesses antigravity,pi,codex
  ```

| Harness | Skills & Scripts | Hooks / Enforcement | Subagent Roles |
| :--- | :--- | :--- | :--- |
| **Claude Code** | `skills/autonomous-swe/` | `hooks/hooks.json` (native) | `agents/swe-*.md` |
| **Antigravity** | `skills/autonomous-swe/` | `com.google.antigravity/hooks.json` (camelCase protojson) | `agents/swe-*.md` |
| **Codex** | `~/.agents/skills/` via `sksync` | `com.openai.codex/hooks.json` merged into `~/.codex/hooks.json` | `com.openai.codex/agents/swe-*.toml` |
| **Pi** | `~/.agents/skills/` via `sksync` | `dev.pi.coding-agent/extensions/autonomous-swe-hooks.ts` | Driven via skill + Pi router |

### 1. Run Onboarding Preamble (Per User / Machine)

Run `/swe-setup` in your coding harness, or launch the interactive terminal wizard directly:

```bash
python3 skills/autonomous-swe/scripts/onboard.py
# Or inspect discovered harnesses, live-verified models, and local skills as JSON:
python3 skills/autonomous-swe/scripts/onboard.py discover
```

The preamble prompts for:
1. Enabled coding harnesses (`claude`, `codex`, `copilot`, `pi`, `antigravity`, `opencode`, `cursor`, `hermes`) and **Primary / Planner** harness + **stronger frontier model** + verified **reasoning/thinking effort** (runs inline in the main chat by default; optional prompt to delegate Planner to a separate harness/worker)
2. Preferred **Executor (workhorse)** harness + **faster/cheaper coding model** + verified **reasoning/thinking effort** (isolated git worktrees)
3. Preferred **Reviewer** harness + strong model + verified **reasoning/thinking effort** (supports cross-model isolation distinct from the Executor)
4. Optional **workflow / tooling skills** (e.g., Jira PR ops, Linear, GitHub, Confluence `SKILL.md`) automatically loaded and followed during every run

`onboard.py discover` also reports whether four optional companion skills are installed (agents auto-use them when present; install via `sksync`):

| Skill | Used By | Install |
| :--- | :--- | :--- |
| `archify` | `swe-executor`, `swe-planner` | `npx skills add https://archify.si --skill archify -y` |
| `security-audit` | `swe-reviewer-core` | `sksync add cloudflare/security-audit-skill --sparse skills/security-audit --skill security-audit` |
| `humanizer` | `swe-executor` | `sksync add blader/humanizer --skill humanizer` |
| `gh-stack` | `swe-planner` | `sksync add github/gh-stack --sparse skills/gh-stack --skill gh-stack` |

### 2. Cross-Machine Config Portability (Zero Conflict)

User preferences are stored in a dedicated XDG namespace — never a generic `~/.config/config.json`:

1. `--config <path>` or `AUTONOMOUS_SWE_CONFIG` (explicit override)
2. `<repo>/.agent/autonomous-swe.config.json` (optional project-level override)
3. `${XDG_CONFIG_HOME:-$HOME/.config}/autonomous-swe/config.json` (default user-global config; safe to sync via dotfiles or symlinks)
4. `${PLUGIN_DATA}/config.json` (sandboxed plugin fallback)

The config stores only **logical harness IDs and model names** (never machine-specific paths or secrets). On any new machine, verify everything resolves cleanly with:

```bash
python3 skills/autonomous-swe/scripts/onboard.py doctor
```

### 3. Configure a Target Repository

Copy `skills/autonomous-swe/templates/repo-profile.yaml` to `<repo>/.agent/repo-profile.yaml` to declare that repo's build/test/E2E/deploy commands, doc/diagram paths, and protected paths, and add `.agent/runs/` and `.agent/worktrees/` to `.gitignore`.

### 4. Run a Task

Invoke `/swe-run <task description>` (or trigger the `autonomous-swe` skill), or run `/swe-watch [pr-number]` to tend an already-open PR across any harness (Codex, Pi, Antigravity, Claude Code) with deterministic CI triage, trusted comment filtering, and SHA-pinned base merges.

## Package Layout

```text
plugins/autonomous-swe/
├── plugin.json                              # Portable Agent Plugins manifest
├── hooks.json                               # Portable Agent Plugins v1.1 hook manifest
├── README.md                                # Architecture & quick start
├── docs/
│   ├── autonomous-swe-architecture.svg      # Dual-theme Archify system architecture diagram for README
│   ├── autonomous-swe-architecture.html     # Interactive Archify architecture diagram with source citations
│   ├── autonomous-swe-workflow.svg          # Dual-theme Archify workflow diagram for README
│   └── autonomous-swe-workflow.html         # Interactive Archify workflow diagram with node details
├── hooks/
│   ├── hooks.json                           # Claude Code tool-matched hook manifest
│   ├── session_start.py                     # Dual-protocol SessionStart preflight & resume
│   ├── pre_bash_guard.py                    # Dual-protocol PreToolUse merge/push/no-verify gate
│   ├── pre_edit_guard.py                    # Dual-protocol PreToolUse scope/protected/secret guard
│   └── post_write_sync.py                   # Dual-protocol PostToolUse plan/task/review/diagram sync
├── com.google.antigravity/
│   └── hooks.json                           # Antigravity-native hook manifest
├── com.openai.codex/
│   ├── hooks.json                           # Codex hook template
│   └── agents/swe-*.toml                    # 10 Codex TOML subagent definitions
├── dev.pi.coding-agent/
│   └── extensions/autonomous-swe-hooks.ts   # Thin Pi TypeScript extension forwarding to hooks/*.py
├── commands/
│   ├── swe-setup.md                         # /swe-setup onboarding command
│   ├── swe-run.md                           # /swe-run lifecycle command
│   └── swe-watch.md                         # /swe-watch cross-harness PR stewardship command
├── agents/                                  # 10 specialist subagent definitions
├── skills/autonomous-swe/
│   ├── SKILL.md                             # Lean orchestrator skill (<180 lines)
│   ├── references/                          # On-demand onboarding & phase contracts
│   ├── schemas/                             # Strict JSON schemas (config, state, plan, review)
│   ├── templates/                           # repo-profile.yaml, design.md, pr-body.md
│   └── scripts/                             # Zero-dependency deterministic Python/Bash harness
└── tests/                                   # Marketplace + end-to-end integration test suite
```

## Verification

```bash
python3 -m unittest discover -s plugins/autonomous-swe/tests -v
node --test plugins/autonomous-swe/tests/marketplace.test.mjs
```
