# Onboarding Preamble, Deterministic Model Verification & Workflow Skills

## 1. Supported Coding Harnesses & Deterministic Model Discovery

Built-in logical harness IDs (validated by `scripts/config_resolver.py`; aliases like `github-copilot` -> `copilot`, `claude-code` -> `claude`, `agy` -> `antigravity` normalize automatically):

| Harness ID | Name | Expected CLI Binary | Deterministic Model & Effort Discovery Source | Effort CLI Flag |
| :--- | :--- | :--- | :--- | :--- |
| `claude` | Claude Code | `claude` | `~/.claude/cache/model-catalog/published-*.json` (incl. `thinking.effort_options`), `model-access.json`, `settings.json` | `--effort <level>` |
| `codex` | OpenAI Codex CLI | `codex` | `~/.codex/config.toml` (`model_catalog_json`), `models_cache.json` / `model_catalog.json` (incl. `supported_reasoning_levels`) | `-c model_reasoning_effort=<level>` |
| `copilot` | GitHub Copilot CLI | `copilot` | `copilot help config` (`model` enum + `effortLevel`), `~/.copilot/settings.json` | `--reasoning-effort <level>` |
| `pi` | Pi Coding Agent | `pi` | `pi --list-models`, `~/.pi/agent/models.json`, `~/.pi/agent/settings.json` | `--thinking <level>` |
| `antigravity` | Google Antigravity | `agy` | `agy models` (effort encoded in slug suffix: `-low`, `-medium`, `-high`, `-xhigh`) | model suffix (`<base>-<level>`) |
| `opencode` | OpenCode | `opencode` | `opencode models` | `--reasoning-effort <level>` |
| `cursor` | Cursor Agent | `cursor-agent` | `cursor-agent models` | `--reasoning-effort <level>` |
| `hermes` | Hermes | `hermes` | `~/.hermes/config.yaml` | `--reasoning-effort <level>` |
| `custom` | Custom CLI harness | User-supplied binary name | User-supplied model & effort string | `--reasoning-effort <level>` |

### Role-Tiered Recommendations & Deterministic Effort Verification
- **Role-tiered model suggestions**: `discover_harness_models()` ranks **stronger frontier reasoning models first** for `planner` and `reviewer` (`opus`, `gpt-5.4`, `o3`, `neon`/`pro-high`) and **faster/cheaper coding workhorse models first** for `executor` (`sonnet`, `*-codex`, `flash`, `mini`, `carbon`, `-medium`).
- **Deterministic model & reasoning-effort checking**: During onboarding (`onboard.py`) and preflight (`onboard.py doctor`), both each role's `model` and optional `reasoning_effort` (`--planner-effort`, `--executor-effort`, `--reviewer-effort`) are verified against the harness/model (`validate_model_for_harness()`, `validate_reasoning_effort()`). Unsupported models exit `3` (`UNSUPPORTED_MODEL`), and unsupported or conflicting reasoning efforts (e.g., `xhigh` on a model that only supports `low/medium/high/max`, or `effort=medium` with Antigravity slug `gemini-4-neon-high`) exit `3` (`UNSUPPORTED_REASONING_EFFORT`).
- When no live catalog is present yet (e.g., fresh machine before first login), a cross-vendor mismatch guard still blocks obvious mismatches (such as assigning `gpt-*` to `claude` or `claude-*` to `antigravity`), and `--skip-model-check` is available for deliberate offline pre-configuration.
- **Model discovery caching (24h mtime TTL)**: `discover_harness_models()` caches probed model lists per harness binary path + mtime in `${XDG_CACHE_HOME:-~/.cache}/autonomous-swe/model-discovery-cache.json` for 24 hours (`AUTONOMOUS_SWE_NO_CACHE=1` bypasses the cache). `hooks/session_start.py` calls `load_config_fast()` so opening a session never spawns live CLI model probes.
- Inspect live harnesses, supported models, and local skills in one JSON call:
  ```bash
  python3 "$SKILL_DIR/scripts/onboard.py" discover --repo "$REPO_ROOT"
  python3 "$SKILL_DIR/scripts/onboard.py" models --harness copilot
  ```

## 2. User-Referenced Workflow / Tooling Skills (`workflow_skills`)

Teams often document their own ticketing, branching, PR, or release workflows as Agent Skills (for example Linear, Jira, GitHub, Confluence, or custom SDLC skills).

- During the onboarding preamble, users can optionally reference one or more skills via:
  - Interactive prompt (choose from locally discovered skills or enter a `SKILL.md` path), or
  - CLI flags: `--workflow-skills "orca-linear,jira-ops"` or repeatable `--workflow-skill "jira-ops::path/to/SKILL.md::Jira ticket & sprint workflow"`.
- **Portable resolution**: Storing a logical skill `name` (with `path: null`) resolves `<name>/SKILL.md` across repo-local (`.agents/skills`, `.claude/skills`, `.github/skills`) and user-global (`~/.agents/skills`, `~/.claude/skills`, `~/.codex/skills`, `~/.gemini/config/skills`, `~/.copilot/skills`) directories on every machine. Explicit repo-relative or absolute paths are also supported.
- **Deterministic verification & runtime loading**:
  - `onboard.py` and `onboard.py doctor` fail with exit code `3` (`MISSING_WORKFLOW_SKILL`) if any configured workflow skill cannot be resolved to a readable `SKILL.md`.
  - `orchestrator.py init` records every resolved `workflow_skills` entry (including exact `skill_md_path`) in `.agent/runs/<run-id>/state.json`.
  - `PREFLIGHT`, `swe-planner`, `swe-executor`, `PR_CI_WATCH`, and `CLOSURE` load and apply every referenced workflow skill's instructions.

## 3. How Cross-Machine Config Resolution Avoids Conflicts

User config is **never** written to a generic `~/.config/config.json`. It uses a dedicated XDG namespace (`autonomous-swe/config.json`) and a deterministic precedence chain:

1. **Explicit path**: `--config <path>` or `AUTONOMOUS_SWE_CONFIG` environment variable.
2. **Project-local override (optional)**: `<repo-root>/.agent/autonomous-swe.config.json` (merges cleanly on top of user-global config so a specific repo can override `roles.executor` or add repo-specific `workflow_skills` without duplicating your full profile). Whenever `.agent/` is initialized (`orchestrator.py init` or `onboard.py --scope repo`), a brief `.agent/README.md` (from `templates/agent-README.md`) is created if missing to explain `.agent/` vs `.agents/` and what should be gitignored.
3. **User-global config (default)**: `${XDG_CONFIG_HOME:-$HOME/.config}/autonomous-swe/config.json`.
4. **Plugin runtime data fallback**: `${PLUGIN_DATA}/config.json` (used in sandboxed plugin hosts where `HOME` config is not mounted).

### Syncing Across Machines Reliably
- The config file stores **only logical harness IDs, model names, and logical skill names**—never host-specific absolute paths or API secrets.
- You can commit your config to your dotfiles/personal-configs repo and symlink it into `~/.config/autonomous-swe/config.json`.
- On any newly provisioned machine, run:
  ```bash
  python3 "$SKILL_DIR/scripts/onboard.py" doctor --repo "$REPO_ROOT"
  ```
  `doctor` verifies:
  1. Which exact config file(s) loaded (and resolves symlinks cleanly).
  2. Schema & `config_version` compliance (`schemas/user-config.schema.json`).
  3. Whether each assigned role's harness CLI (`claude`, `codex`, `copilot`, `pi`, `agy`, `opencode`, etc.) is installed and executable on `$PATH` on **this** machine.
  4. Whether each assigned role's model is deterministically supported by its harness on **this** machine.
  5. Whether every configured `workflow_skills` entry resolves to a readable `SKILL.md`.
  6. Whether cross-model review isolation holds (`roles.reviewer` differs from `roles.executor` when `distinct_from_executor: true`).

## 4. Primary = Planner (Inline Default) & Onboarding Preamble

By default, the **Primary Harness IS the Planner** (`roles.planner.mode: "inline"`): planning runs directly inside your main chat so you can see architectural tradeoffs, `design.md`, and `plan.json` in real time and steer before parallel execution starts. Repository source edits stay deterministically blocked during `PLANNING` by `hooks/pre_edit_guard.py`, and `swe-plan-critic` still runs as a fresh read-only check before `EXECUTION`.

If you prefer planning on a different harness or model (or want to offload exploration from the main chat), set `--planner-harness <other>` or `--planner-mode delegated` to dispatch `swe-planner` as a separate read-only worker.

### Interactive Terminal Wizard
```bash
python3 "$SKILL_DIR/scripts/onboard.py" [--repo "$REPO_ROOT"]
```
Walks through:
1. Enabled coding harnesses (`claude`, `codex`, `copilot`, `pi`, `antigravity`, `opencode`, `cursor`, `hermes`, `custom`) + **Primary / Planner** harness
2. **Primary / Planner** deterministically verified model (runs inline in primary chat by default; optional prompt to delegate Planner to a separate harness/worker)
3. **Executor** harness & deterministically verified model (isolated git worktrees)
4. **Isolated Reviewer** harness & deterministically verified model (defaults to cross-model isolation distinct from Executor)
5. Optional **Workflow / Tooling Skills** (e.g., Jira PR ops, Linear, GitHub, Confluence) discovered on this machine or by path
6. Dispatch backend (`cli` [default], `native`, or `orca`) and config scope (`global` or `repo`)

### Agent-Driven / Non-Interactive Setup
```bash
# Default: Primary = Planner (inline in main chat, strong model + high/medium effort; cheaper workhorse for executor)
python3 "$SKILL_DIR/scripts/onboard.py" --non-interactive \
  --harnesses "claude,codex,copilot,pi,antigravity" \
  --primary-harness "claude" --planner-model "claude-opus-5-5" --planner-effort "high" \
  --executor-harness "codex" --executor-model "gpt-5.3-codex" --executor-effort "medium" \
  --reviewer-harness "antigravity" --reviewer-model "gemini-4-neon-high" --reviewer-effort "high" \
  --workflow-skills "orca-linear"

# Optional delegated Planner on a separate harness:
python3 "$SKILL_DIR/scripts/onboard.py" --non-interactive \
  --harnesses "claude,codex,antigravity" \
  --primary-harness "claude" \
  --planner-harness "codex" --planner-model "gpt-6.3-astra" --planner-mode delegated \
  --executor-harness "codex" --executor-model "gpt-6.3-astra" \
  --reviewer-harness "antigravity" --reviewer-model "gemini-4-neon-high"
```

## 5. Optional Companion Skills (Hints Only — Install via `sksync`)

Specialist agents automatically leverage these optional companion skills whenever they are installed on the machine (skipping any of them never breaks `autonomous-swe`). `onboard.py discover` reports which ones are currently installed; manage installation through `sksync`:

| Skill | Used By | Purpose | Install via `sksync` / CLI |
| :--- | :--- | :--- | :--- |
| `archify` | `swe-executor`, `swe-planner` | Architecture & workflow HTML/SVG diagrams | `npx skills add https://archify.si --skill archify -y` |
| `security-audit` | `swe-reviewer-core` | Diff-scoped vulnerability review checklist | `sksync add cloudflare/security-audit-skill --sparse skills/security-audit --skill security-audit` |
| `humanizer` | `swe-executor` | Polish README and PR prose | `sksync add blader/humanizer --skill humanizer` |
| `gh-stack` | `swe-planner` | Stacked PR planning for large multi-layer tasks | `sksync add github/gh-stack --sparse skills/gh-stack --skill gh-stack` |

## 6. Installing Native Harness Adapters (Antigravity, Pi, Codex)

Claude Code loads `hooks/hooks.json` and `agents/*.md` automatically when installed as a plugin. For **Antigravity**, **Pi**, and **Codex**, link the reverse-domain adapters (zero duplicated logic—all harnesses execute the same `hooks/*.py` engines):

```bash
python3 "$SKILL_DIR/scripts/install_adapters.py" install --harnesses antigravity,pi,codex
```

What this installs:
- **Antigravity**: `~/.gemini/config/plugins/autonomous-swe/` symlinked to `plugin.json`, `skills/`, `agents/`, `hooks/`, and `com.google.antigravity/hooks.json`.
- **Pi**: `~/.pi/agent/extensions/autonomous-swe-hooks.ts` forwarding `session_start`, `tool_call`, and `tool_result` to `hooks/*.py`.
- **Codex**: `swe-*.toml` symlinked into `~/.codex/agents/` and hook commands merged non-destructively into `~/.codex/hooks.json`.

## 7. Worker Dispatch Backends (`cli` [default], `native`, `orca`)

`autonomous-swe` supports three worker dispatch backends via `dispatch.backend` (configured during `/swe-setup` or `--dispatch-backend <cli|native|orca>`):

### A. Dedicated Headless CLI Sessions (`dispatch.backend: "cli"`, Default)
Runs every delegated worker (`swe-plan-critic`, `swe-executor`, `swe-reviewer-*`, `swe-deploy-verifier`, and optional delegated `swe-planner`) in a **dedicated headless CLI session** via zero-dependency `scripts/dispatch_cli.py` (`run`, `batch`, `review-panel`):
- **True session & cross-harness isolation without Orca**: Works identically whether your Primary chat runs in Claude Code, Codex, Pi, Antigravity, or Copilot—e.g. inline Claude Planner dispatching Codex Executors and Antigravity/Pi Reviewers directly.
- **Exact per-CLI sandboxing & flags**:
  - `codex`: read-only `-s read-only`; write `-s workspace-write --add-dir <run_dir>`; `--json -o <last_msg> -`; resume via `codex exec resume <thread_id>`.
  - `pi`: read-only `--tools read,grep,find,ls`; write unrestricted; `-p --model <m> [--thinking <eff>] --mode json --session-dir <run_dir>/sessions`; resume via `--session <id>`.
  - `claude`: read-only `--permission-mode plan`; write `--permission-mode auto`; `-p --model <m> [--effort <eff>] --output-format json`; resume via `--resume <session_id>`.
  - `antigravity` (`agy`): read-only `--mode plan --sandbox`; write `--mode auto --sandbox`; omits `--effort` on Argon or suffix-encoded slugs (`-low/-medium/-high/-xhigh/-max`) and never passes `--disable-slash-commands` with `--mode plan`; resume via `--resume <id>`.
  - `copilot`: read-only `--deny-tool write --deny-tool shell`; write `--trust-folder --allow-all-tools`; `--reasoning-effort <eff> --output-format json`; resume via `--resume=<id>`.
- **Observability, resume & auto-persistence**: Streams raw output to `.agent/runs/<run-id>/logs/<job_id>.log`, captures `session_id` into `state.json["tasks"][tid]["session_id"]` (pass `--resume` for Fix Mode continuations), and auto-persists `plan_critic` verdicts (`orchestrator.py record-plan-critique`) and `reviewer-*` verdicts (`reviews/cycle-<N>/<role>.json`). Timeout defaults to `dispatch.timeout_seconds` (`900s`, configurable `30..7200`).

### B. Native Host Subagents (`dispatch.backend: "native"`)
Uses the active coding harness's built-in subagent mechanism (`Agent` / `invoke_subagent` / Codex subagent roles). Choose `--dispatch-backend native` when all roles use the same harness and you prefer in-harness subagent threads over spawning external CLI subprocesses.

### C. Optional Orca Cross-Harness Orchestration (`dispatch.backend: "orca"`)
When you run inside Orca and want Orca-managed UI panes and reactive turn wakeups across harnesses, set `"dispatch": { "backend": "orca" }` via `--dispatch-backend orca`:
- **Launch independent workers**: Write each task spec to a file and run `orca orchestration worker-start --environment local --spec-file <path> --worktree new-child --agent <role.harness> --model <role.model> [--effort <role.reasoning_effort>]`, then end your turn so Orca wakes you reactively (never poll).
- **Single-writer planning**: Register `orchestrator.py start-planning` before dispatching a delegated `swe-planner` or `swe-plan-critic`, and settle via `settle-planning` / `record-plan-critique` before starting another planning worker.
- **Interactive permission warning (`antigravity` under Orca)**: Unattended `antigravity` (`agy`) workers can pause on interactive approval prompts for file writes, shell commands, or reads outside the workspace. `onboard.py doctor` emits a non-fatal warning whenever `dispatch.backend == "orca"` and any delegated role (`planner` in `delegated` mode, `executor`, or `reviewer`) uses `antigravity`. For `reviewer` / `swe-plan-critic`, `autonomous-swe` enforces a **pure read-only** contract (read workspace files only, zero file writes or shell commands, JSON returned in final message) so Antigravity reviewers do not deadlock. For write-heavy delegated roles (`executor`, delegated `planner`), prefer non-interactive harnesses (`claude`, `codex`, `pi`, `copilot`).
- **Continue vs. fresh**: Continue an owning settled Executor for follow-up fixes with `orca orchestration send --to dispatch:<dispatch_id>`; always spawn brand-new blind workers (`worker-start`) for required `swe-reviewer-*` agents.
- **Proven liveness**: Treat silence or `unverifiable` liveness as `LOST` (`orchestrator.py settle-task --state LOST`), never as confirmed exit.

## 8. GitHub PR Approval & Merge (`gh` CLI First)

By default, `scripts/github_reviewer_app.py approve` uses the authenticated `gh` CLI (`gh pr view` + `gh api user` + `gh pr review`):
- Verifies that the PR's live `headRefOid` matches the verified `consensus.json` `head_sha` (exits `2` on mismatch).
- If `gh` is authenticated as a different account than the PR author, posts `gh pr review --approve --body-file <file>` and returns `READY_TO_MERGE`.
- If `gh` is authenticated as the PR author (GitHub forbids self-approval), posts the full consensus table via `gh pr review --comment --body-file <file>` and returns `READY_TO_MERGE` (when no external approval is required) or `READY_FOR_HUMAN_MERGE` (clean human handoff when branch protection reports `REVIEW_REQUIRED`).
- **Optional separate reviewer token**: If you maintain a dedicated reviewer bot, exporting `GITHUB_REVIEWER_TOKEN` (distinct from `GITHUB_BUILDER_TOKEN`) switches `github_reviewer_app.py` to post a formal GitHub REST approval + `autonomous-review-gate` commit status.
