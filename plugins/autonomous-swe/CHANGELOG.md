# Changelog

## 2.2.0 — 2026-12-27
- **Branch-Aware Autonomous Merge Policy (`gate_layer1.py`, `templates/repo-profile.yaml`)**:
  - Added `review_policy.automerge_branches` (default `["dev", "develop"]`) and `review_policy.prod_only_protected_paths` (default `["infra/prod/**", "terraform/prod/**"]`). When a PR targets an `automerge_branches` branch with `allow_protected_path_edits_in_plan: true` and does not touch `prod_only_protected_paths`, `gate_layer1.py` no longer forces `requires_human_merge: true` after Layer 1 + unanimous blind reviewer `APPROVE`.
- **True Autonomous PR Merge (`github_reviewer_app.py`)**:
  - Added `--merge`, `--profile`, and `--merge-method` to `github_reviewer_app.py approve`. When `READY_TO_MERGE`, it automatically marks draft PRs ready (`gh pr ready`) and merges (`gh pr merge --<merge_method>`), returning `status: "MERGED"` and `merge_sha`.
  - Added opt-in `review_policy.allow_admin_merge_on_dev_branches` (default `false`) so single-user `gh` auth on `automerge_branches` can complete autonomous merge via `--admin` when branch protection reports `REVIEW_REQUIRED` after unanimous blind review.
- **External CI/Deploy Wait Exclusion from Wall-Clock Budget (`orchestrator.py`)**:
  - Raised default `budgets.max_wall_clock_minutes` from `90` to `180` (`0` = unlimited).
  - Added `orchestrator.py pause-clock` and `resume-clock` (`external_wait_started_at` / `external_wait_seconds` in `state.json`) so waiting on external CI or deploy rollouts never trips wall-clock circuit breakers.
- **Local-First E2E & Post-Merge Deploy Flow (`SKILL.md`)**:
  - Documented running `commands.e2e_local` in `VERIFY_PR` before merge, using `github_reviewer_app.py approve --merge --profile ...` in `REVIEW`, and flowing directly into `DEPLOY` (`commands.e2e_live`) when `deploy.environments` is configured.

## 2.1.0 — 2026-12-26
- **Dedicated Headless CLI Session Dispatch (`dispatch.backend: "cli"`, New Default; `native` & `orca` Preserved)**:
  - Added zero-dependency `scripts/dispatch_cli.py` with `run`, `batch`, and `review-panel` subcommands to spawn isolated headless CLI sessions (`codex exec`, `pi -p`, `claude -p`, `agy -p`, `copilot -p`, plus custom CLIs) across any combination of configured harnesses without requiring Orca or host subagent threads.
  - Enforces exact verified per-CLI sandboxing (read-only `-s read-only`, `--tools read,grep,find,ls`, `--permission-mode plan`, `--mode plan --sandbox`, `--deny-tool write --deny-tool shell`; write `-s workspace-write --add-dir <run_dir>`, `--permission-mode auto`, `--mode auto --sandbox`, `--trust-folder --allow-all-tools`), Antigravity effort/slash-command guards, per-job log streaming to `.agent/runs/<run-id>/logs/<job_id>.log`, `session_id` capture into `state.json["tasks"][tid]["session_id"]` with `--resume` support for Fix Mode, and automatic persistence of `plan_critic` and `reviewer-*` JSON verdicts.
  - Updated default `dispatch.backend` to `"cli"` in `user-config.schema.json`, `state.schema.json`, `config_resolver.py`, `onboard.py`, and `orchestrator.py` (with optional `dispatch.timeout_seconds`, range `30..7200`), while keeping `"native"` (host subagents) and `"orca"` fully supported via `--dispatch-backend`.
  - Updated `orchestrator.py prepare-task` to include a ready-to-run `dispatch_cmd` when `dispatch_backend == "cli"`, fixed `_build_task_brief` to render both `verify_cmd` (string) and `verify_cmds` (list), and added `Dispatch: <backend>` to the `hooks/session_start.py` banner.

## 2.0.0 — 2026-12-25
- **Streamlined 6-phase lifecycle (`PLAN → IMPLEMENT → VERIFY_PR → REVIEW → [DEPLOY] → DONE`)**:
  - Replaced the 10-phase choreography with 6 canonical phases (folding `PREFLIGHT` into `PLAN`, `LOCAL_QA`+`DOCS_SYNC` into `IMPLEMENT`/`VERIFY_PR`, and `APPROVE_MERGE`+`CLOSURE` into `REVIEW`/`DONE`, with `DEPLOY` skipped automatically when `deploy.environments` is empty). Full backward compatibility with all legacy v1.x phase names is preserved in `orchestrator.py` and hooks so in-flight runs continue seamlessly.
- **Consolidated 10 agent roles → 6** (Markdown + Codex TOML):
  - Kept `swe-planner`, `swe-plan-critic`, `swe-executor`, `swe-reviewer-tests`, and optional `swe-deploy-verifier`; replaced `swe-reviewer-spec`, `swe-reviewer-security`, and `swe-reviewer-arch` with a unified blind **`swe-reviewer-core`** and folded `swe-qa-verifier` + `swe-docs-sync` into `swe-executor` / plan tasks.
  - Default blind reviewer panel is now **1 role (`core`) for `S`** and **2 roles (`core`, `tests`) for `M`/`L` or protected-path diffs** (while still honoring explicit legacy 4-role `reviewers_by_size` in existing `repo-profile.yaml` files).
  - Enforced **< 950-character compact minified JSON** on `swe-plan-critic`, `swe-reviewer-core`, and `swe-reviewer-tests` so host completion notifications never clip verdict payloads.
- **Single-branch default + shared-cache parallel worktrees (`prepare-task` & `worktree_mgr.sh`)**:
  - `plan.json` now defaults to `execution_mode: "single_branch"` for cohesive single-service tasks and opts into `"parallel_worktrees"` only for truly independent subsystems.
  - `worktree_mgr.sh create` automatically symlinks existing untracked base-repo `.venv` and `node_modules` caches (depths 0–2, unless `--isolated-deps` is passed), emits `UV_PROJECT_ENVIRONMENT` / `VIRTUAL_ENV` in `env_hints`, and safely unlinks only symlinked dep directories before worktree removal so base caches are never touched.
  - Added `orchestrator.py prepare-task` combining liveness + active-time wall-clock checks, optional shared-cache worktree creation, and generation of a compact self-contained `tasks/<tid>-brief.md` (with filtered per-task `relevant_skills`, `env_hints`, inline 6-field task-result JSON template, and `.agent/runs/<run-id>/logs/<tid>.log` redirection guidance).
- **Hook, Pi extension, and config-discovery performance & reliability fixes**:
  - Added a 24-hour binary-mtime-keyed disk TTL cache in `config_resolver.py` (`${XDG_CACHE_HOME:-~/.cache}/autonomous-swe/model-discovery-cache.json`, bypassed via `AUTONOMOUS_SWE_NO_CACHE=1`) and `load_config_fast()` for `hooks/session_start.py` (zero live CLI model probes on session start).
  - Added sub-millisecond Node fast-path checks in `dev.pi.coding-agent/extensions/autonomous-swe-hooks.ts` so repos without `.agent/runs/` and ordinary non-artifact/non-diagram source edits skip spawning Python hook processes (~90% fewer hook subprocess spawns).
  - Fixed `hooks/_common.py` (`find_repo_root` resolving out of `.agent/worktrees/...` to main repo root, plus `"DONE"` in `TERMINAL_PHASES`) and `hooks/pre_edit_guard.py` (falling back to `cwd` to infer `worktree_task_id`, allowing `/tmp` / `$TMPDIR` commit/PR message files during execution/PR phases while preserving secret scanning).
  - Made `orchestrator.py record-task` idempotent via `last_recorded_signature` (eliminating `post_write_sync.py` double-counting of `attempts`) and excluded `HALTED` human-idle duration (`paused_seconds`) from `max_wall_clock_minutes` enforcement.
  - Refined protected-path handling: `gate_layer1.py` excludes non-policy `.agent/README.md`, `.agent/runs/`, `.agent/worktrees/` from protected hits; `pr_steward.py safe-merge-base` distinguishes true control-plane files and protected merge conflicts (always halt) from non-conflicting incoming repo protected paths when `allow_protected_path_edits_in_plan: true` (proceeds with `requires_human_merge: true`).

## 1.8.0 — 2026-12-24
- **Pure read-only critic & reviewer return contract**: Updated `swe-plan-critic` and all 4 `swe-reviewer-*` agent prompts (both Markdown and Codex TOML) so they never write files, edit files, or run shell commands—returning strictly valid JSON in their final response message for the Coordinator to persist. Eliminates multi-hour interactive permission deadlocks on unattended workers (especially Antigravity under Orca dispatch).
- **Bounded planning, single-writer lock & conciseness caps (`orchestrator.py`)**:
  - Added `start-planning`, `settle-planning`, and `record-plan-critique` (`--stdin` / `--critique`) subcommands enforcing a single active planning/critique worker at a time and capping critique loops at `budgets.max_plan_critiques` (default `2`, tripping `HALT_PLAN_CRITIQUE_BUDGET` instead of looping).
  - Enforced `budgets.max_wall_clock_minutes` (default `90`) across `start-planning`, `record-plan-critique`, `start-task`, `next-tasks`, and `transition`, resetting `budget_baseline_at` cleanly on `--user-reopen`.
  - Updated `validate-plan` to reject oversized `verify_cmd` (`> 1200` chars or `> 8` lines) and emit non-fatal warnings when `design.md` exceeds 300 lines / 25 KB; tightened `swe-planner` prompt budgets accordingly.
- **Two-tier protected-path policy (fail-fast + safe human-merge handoff)**:
  - `validate-plan` now checks every task's `files_in_scope` against `paths.protected` during `PLANNING`, failing fast when both `allow_protected_path_edits_in_plan` and `allow_protected_path_automerge` are `false`.
  - Added `review_policy.allow_protected_path_edits_in_plan` (default `false`): when `true` with `allow_protected_path_automerge: false`, `pre_edit_guard.py` permits scoped edits to planned protected files during `EXECUTION`, `gate_layer1.py` + `aggregate_reviews.py` propagate `requires_human_merge: true` to `consensus.json`, `pre_bash_guard.py` blocks `gh pr merge`, and `github_reviewer_app.py approve` posts a comment review and returns `READY_FOR_HUMAN_MERGE`.
- **Worktree-safe git excludes & Orca/Antigravity preflight warning**:
  - `orchestrator.py init` automatically appends `.agent/runs/` and `.agent/worktrees/` to `$(git rev-parse --git-path info/exclude)`.
  - `onboard.py doctor` (`config_resolver.py`) emits a non-fatal warning when `dispatch.backend == "orca"` assigns a delegated role to `antigravity`.

## 1.7.2 — 2026-12-24
- Added first-class per-role **reasoning / thinking effort** configuration (`roles.<role>.reasoning_effort`, CLI flags `--planner-effort`, `--executor-effort`, `--reviewer-effort`), deterministic probing from harness catalogs/CLIs (Claude `thinking.effort_options`, Codex `supported_reasoning_levels`, Copilot `effortLevel`, Pi `--thinking`, Antigravity model slug suffix), validation (`UNSUPPORTED_REASONING_EFFORT` exit `3`), and `cli_effort_args` reporting in `onboard.py doctor` and `hooks/session_start.py`.
- Added **role-tiered model recommendations** (`recommend_models_for_role` & `recommended_by_role` in `config_resolver.py` and `onboard.py`) so **Planner & Reviewer** recommend stronger frontier reasoning models (`opus`, `gpt-5.4`, `o3`, `neon`/`pro-high`) while **Executor** recommends faster/cheaper coding workhorse models (`sonnet`, `*-codex`, `flash`, `mini`, `carbon`, `-medium`).
- Added a brief `.agent/README.md` template (`templates/agent-README.md`) auto-created (without overwriting existing edits) by `orchestrator.py init` and repo-scoped `onboard.py` to document `.agent/` vs `.agents/` and `.gitignore` rules.

## 1.7.1 — 2026-12-24
- Added lightweight read-only optional companion-skill detection (`archify`, `security-audit`, `humanizer`, `gh-stack`) in `config_resolver.py` and `onboard.py discover` (plus concise `sksync` install hints in `README.md` and `references/onboarding-and-config.md`) without restoring a built-in package installer.
- Updated `evals/evals.json` and `evals/trigger-evals.json` to cover `1.6.0`–`1.7.1` behavior (inline Primary=Planner, deterministic model checks, `workflow_skills`, size-scaled reviewers, `gh` CLI approval/handoff, and optional companion hints).

## 1.7.0 — 2026-12-24
- Unified **Primary = Planner (inline in-chat default)** via `roles.planner.mode: "inline" | "delegated"` (default `"inline"` when `roles.planner.harness == harnesses.primary`), keeping planning directly visible in the user's main chat while `hooks/pre_edit_guard.py` continues to enforce strict read-only protection during `PLANNING` and `swe-plan-critic` verifies `design.md` + `plan.json` before execution.
- Simplified PR approval & optional deploy: `scripts/github_reviewer_app.py` now checks PR `headRefOid`/author/`reviewDecision` and posts review consensus directly via `gh` CLI (`READY_TO_MERGE` or clean `READY_FOR_HUMAN_MERGE` handoff when branch protection requires an external approver, keeping `GITHUB_REVIEWER_TOKEN` as an optional override); `orchestrator.py` allows direct `APPROVE_MERGE -> CLOSURE` when a repo has no `deploy.environments`.
- Scaled the blind reviewer panel by task size (`reviewers_by_size` in `repo-profile.yaml` and `aggregate_reviews.py`): size `S` requires 2 blind reviewers (`spec`, `tests`); size `M`/`L` or any protected-path diff requires all 4 (`spec`, `security`, `tests`, `architecture`).
- Simplified onboarding by removing the redundant built-in companion-skill installer (`recommended_skills` / `install-skills` / `recommended-skills.json`) in favor of `sksync` + lightweight optional `workflow_skills` (e.g., Jira PR ops, Linear, GitHub `SKILL.md`).
- Hardened hooks & deterministic gates:
  - `hooks/pre_edit_guard.py`: infers `task_id` from `.agent/worktrees/<run-id>/<task-id>/...` so parallel executors always enforce `files_in_scope` even without `AUTONOMOUS_SWE_TASK_ID`.
  - `hooks/post_write_sync.py`: replaced `shell=True` with `shlex.split` + `shell=False` and shell-metacharacter rejection on `commands.validate_diagrams`.
  - `hooks/pre_bash_guard.py`: tokenized command parsing with `shlex` to block `git -C <dir> commit --no-verify` / `git -C <dir> push --force`, stop false-positive blocking of `git commit -m "fix -n flag"`, and allow `gh pr review --approve` once `consensus.json` approves current `HEAD`.
  - `scripts/gate_layer1.py` & `hooks/pre_edit_guard.py`: restricted test-skip and lint-suppression checks to code files (skipping docs/configs like `.md`/`.json`/`.yaml`/`.svg`) while keeping secret scanning across all files.
- Added a dedicated **System Architecture** Archify diagram (`docs/autonomous-swe-architecture.svg` and `docs/autonomous-swe-architecture.html`) and updated `docs/autonomous-swe-workflow.*` and `README.md`.

## 1.6.0 — 2026-12-23
- Added a first-class **Onboarding Preamble** (`Mode A` in `SKILL.md`, `/swe-setup`, and `onboard.py discover` / `models`) that configures the behavior of `autonomous-swe` before touching repository state.
- Added **GitHub Copilot CLI (`copilot`, alias `github-copilot`)** alongside `claude`, `codex`, `pi`, `antigravity`, `opencode`, `cursor`, and `hermes`.
- Added **deterministic harness model discovery and validation** (`discover_harness_models`, `validate_model_for_harness`) probing live CLIs and local model catalogs (`agy models`, `pi --list-models`, `copilot help config`, Codex `model_catalog_json` / `model_catalog.json`, Claude `model-catalog` / `model-access.json`) and rejecting unsupported models (`exit 3`, `UNSUPPORTED_MODEL`) in both `onboard.py` and `onboard.py doctor`.
- Added optional **user-referenced workflow / tooling skills (`workflow_skills`)** in `user-config.schema.json`, `state.schema.json`, `onboard.py` (`--workflow-skills` / `--workflow-skill`), `config_resolver.py`, `orchestrator.py init`, `hooks/session_start.py`, and Planner/Executor agent prompts so teams using Linear, Jira, GitHub, Confluence, or custom workflow skills can reference and automatically load them into the autonomous SWE lifecycle.
- Regenerated the end-to-end workflow diagram (`docs/autonomous-swe-workflow.svg` and `docs/autonomous-swe-workflow.html`) via Archify to include the Onboarding Preamble, deterministic harness/model verification, and workflow-skill loading.

## 1.5.0 — 2026-12-20
- Added deterministic PR stewardship helper (`scripts/pr_steward.py`) with 5 zero-dependency safety primitives: `check-collision` (`claude-pr-steward-*` label guard), `safe-merge-base` (SHA-pinned forward merge with control-plane/protected-path refusal), `filter-feedback` (write-access collaborator & allowlisted-bot trust fence, quote stripping, `<!--` hidden HTML comment detection, stop-request detection, fail-closed size caps), `sanitize-reply` (blocks `@mentions`, `/commands`, links, raw HTML, and closing keywords; stamps `reviewed=<sha>`), and `triage-ci` (base-branch flake check, deploy/publish/migrate no-rerun guard, 1 rerun/job/SHA cap, one-push-per-round, 3 pushes/cause cap).
- Hardened `hooks/pre_bash_guard.py` to block `git rebase` and `git commit --amend` after PR open, plus tag pushes and remote branch deletions during active runs.
- Added cross-harness `/swe-watch` command (`commands/swe-watch.md`) for Codex, Pi, Antigravity, and Claude Code without colliding with Claude Code's built-in `/steward`.

## 1.4.0 — 2026-12-20
- Added declarative recommended companion skills catalog (`templates/recommended-skills.json`) for `archify`, `security-audit`, `humanizer`, and `gh-stack`.
- Added opt-in companion skill detection, installation (`onboard.py install-skills` using `sksync` for Git sources with `npx skills` fallback), and non-blocking `doctor` checks.
- Added conditional companion-skill guidance to `swe-planner`, `swe-reviewer-security`, and `swe-docs-sync` (graceful fallback when absent).

## 1.3.0 — 2026-12-20
- Added optional Orca cross-harness dispatch backend (`dispatch.backend: "native" | "orca"`) in `user-config.schema.json`, `onboard.py`, and `config_resolver.py` `doctor`.
- Added deterministic `next` receipt pointers across `orchestrator.py`, `gate_layer1.py`, and `aggregate_reviews.py`.
- Added same-cause retry refusal (`error_fingerprint`), 3-failed-start circuit breaker, and no-bypass `HALTED` enforcement (`--user-reopen` required).
- Added proven-settled worker liveness tracking (`start-task`, `settle-task`, `dispatch_state`) enforced in both `orchestrator.py` and `worktree_mgr.sh`.
- Documented continue-executor vs. fresh-blind-reviewer policy and file-passed multiline payloads (`-F`, `--body-file`, `--spec-file`, no heredocs).

## 1.2.0 — 2026-12-20
- Upgraded `plugin.json` to Agent Plugins `1.1.0` with Antigravity metadata (`displayName`, `suggestedPrompts`).
- Upgraded all four Python hook engines (`hooks/*.py`) to dual-protocol (auto-detecting Antigravity camelCase protojson vs. Claude/Codex/Pi snake_case JSON).
- Added native harness adapters under reverse-domain directories: `com.google.antigravity/hooks.json`, `dev.pi.coding-agent/extensions/autonomous-swe-hooks.ts`, and `com.openai.codex/{hooks.json,agents/swe-*.toml}`.
- Added `skills/autonomous-swe/scripts/install_adapters.py` to link Antigravity, Pi, and Codex adapters cleanly without duplicating skills or hook logic.

## 1.1.0 — 2026-12-20
- Added Tier 1 `PreToolUse` safety and scope guard hooks (`hooks/pre_bash_guard.py`, `hooks/pre_edit_guard.py`) enforcing merge consensus, read-only Planner/Reviewer phases, task `files_in_scope`, `paths.protected`, anti-cheating test/lint checks, and secret scanning.
- Added Tier 2 `PostToolUse` auto-validation/sync (`hooks/post_write_sync.py`) for `plan.json`, `tasks/T*-result.json`, specialist review JSONs (with automatic panel aggregation), and diagrams, plus `SessionStart` preflight and active-run resume (`hooks/session_start.py`).
- Wired both portable `hooks.json` (Agent Plugins v1.1) and Claude Code `hooks/hooks.json`.

## 1.0.0 — 2026-12-20
- Initial portable Agent Plugins release of `autonomous-swe`.
- Added interactive CLI and conversational onboarding (`onboard.py`, `/swe-setup`) for selecting preferred coding harnesses (`claude`, `codex`, `antigravity`, `pi`, `opencode`, `cursor`, `hermes`) and Planner, Executor, and optional distinct Reviewer models.
- Added XDG-namespaced, cross-machine portable config resolution (`~/.config/autonomous-swe/config.json`) with per-repo override support and `doctor` diagnostics.
- Added full 10-phase Planner/Executor/Isolated-Verifier state machine, parallel `git worktree` manager, Layer 1 deterministic anti-cheating gate, 4-reviewer consensus & oscillation aggregator, and dual-identity GitHub App approver.
