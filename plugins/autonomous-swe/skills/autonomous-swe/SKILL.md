---
name: autonomous-swe
version: 2.2.0
license: Apache-2.0
description: Use when asked to set up or run an autonomous planner/executor SWE lifecycle for a coding task through PR merge and deploy verification. Skip for questions, design-only work, or quick manual edits.
---

# Autonomous SWE Workflow (v2.2)

Execute a streamlined, file-backed **6-phase Planner / Executor / Isolated-Verifier** state machine (`PLAN → IMPLEMENT → VERIFY_PR → REVIEW → [DEPLOY] → DONE`, with `DEPLOY` optional) featuring dedicated headless CLI worker dispatch (`dispatch.backend: "cli"`, default) alongside `native` subagents and optional `orca`, cached deterministic model verification, single-branch default with shared-cache worktrees, and 2-role blind review. Resolve `SKILL_DIR` to the directory containing this `SKILL.md` and `PLUGIN_DIR` to `SKILL_DIR/../..`.

## Non-Negotiable Rules

1. **Verify config fast**: Run `python3 "$SKILL_DIR/scripts/onboard.py" doctor --repo "$REPO_ROOT"` once at run start (24h mtime-keyed model discovery cache avoids redundant CLI probes; `SessionStart` uses `load_config_fast()`). If unconfigured (exit `2`) or invalid (exit `3`), complete **Mode A: Onboarding Preamble** (`references/onboarding-and-config.md`) first.
2. **Load configured workflow skills selectively**: Read every `skill_md_path` in `state.json["workflow_skills"]` during `PLAN` and PR/closure. On each task in `plan.json`, tag `relevant_skills` with ONLY the skills that task needs (`[]` for pure code tasks) so `orchestrator.py prepare-task` keeps executor briefs lean.
3. **Externalize all state to disk & keep Coordinator context lean**: Every transition goes through `python3 "$SKILL_DIR/scripts/orchestrator.py"`. Never rely on chat history as workflow state. For long multi-task runs, start a fresh Coordinator session per major phase (`PLAN` vs. `IMPLEMENT`+`VERIFY_PR`+`REVIEW`) by reading `.agent/runs/<run-id>/state.json`—never carry 150K+ tokens of accumulated turn history across phases.
4. **Enforce strict role isolation (6 consolidated agents)**:
   - **Primary = Planner (in-chat default)**: During `PLAN`, the Primary Harness plans directly inside main chat (`roles.planner.mode: "inline"`) while `pre_edit_guard.py` keeps repository source files read-only. Delegate to `swe-planner` only when `roles.planner.mode == "delegated"`.
   - `swe-plan-critic`, `swe-reviewer-core`, and `swe-reviewer-tests` are always **pure read-only** isolated workers: they read workspace files only, never write files or run shell commands, and return compact single-line JSON (**< 950 chars** so host notification channels never clip it) for the Coordinator to persist (`orchestrator.py record-plan-critique --stdin` or `reviews/cycle-<N>/<role>.json`).
   - **Continue vs. fresh**: Continue an owning settled `swe-executor` for follow-up fixes on the same task/branch (under `cli`, pass `--resume` to `dispatch_cli.py run`, which reuses `state.json["tasks"][tid]["session_id"]`); **always spawn brand-new blind workers** for required reviewers (`core` / `tests`).
   - **Dispatch backends (`cli` default, `native`, `orca`)**:
     - `cli` *(default)*: Runs each worker as a dedicated headless CLI session (`codex exec`, `pi -p`, `claude -p`, `agy -p`, `copilot -p`) via `python3 "$SKILL_DIR/scripts/dispatch_cli.py"` (`run`, `batch`, `review-panel`) with full context isolation, cross-harness routing without Orca, sandboxing, log streaming, session-ID resume, and auto-persisted critic/reviewer JSON verdicts.
     - `native`: Uses the current host harness's built-in subagent tool (best when all roles share one harness).
     - `orca`: Uses `orca orchestration worker-start` / `send` when you want Orca UI panes and reactive wakeups.
   - **Never spawn an LLM worker to run shell polling** (such as `gh pr checks --watch`, `git merge`, or `pytest` loops): run deterministic shell commands directly in the Coordinator or via `pr_steward.py`.
5. **Code enforces approval gates and receipts**: Follow each script's JSON `next` pointer. Never manually forge `reviews/consensus.json` or reviewer verdicts, never waive blind review on deadline pressure, and never run `gh pr merge` unless `gate_layer1.py`, `aggregate_reviews.py`, and `github_reviewer_app.py approve` all exit `0` on the exact current `head_sha`.
6. **Respect liveness, breakers, integrity, and file-passed payloads**:
   - **Test/hook integrity**: Never delete tests, add `.skip`/`.only`/`@ts-ignore`/`eslint-disable`/`# noqa`, hardcode secrets, or pass `git commit --no-verify`.
   - **Proven liveness & single-writer planning**: Silence/timeouts never prove exit (`unverifiable != exited`). Never reuse or remove a worktree while `dispatch_state` is `RUNNING` or `LOST`. Use `orchestrator.py start-planning` / `settle-planning` in `PLAN` and `orchestrator.py prepare-task` (or `start-task`) / `settle-task` in `IMPLEMENT`.
   - **Active-time budgets & no-bypass halts**: `max_plan_critiques` (default `2`) and `max_wall_clock_minutes` (default `180`, `0` = unlimited, counting active non-`HALTED` and non-external-wait time only) are enforced by `orchestrator.py`. Call `orchestrator.py pause-clock` before waiting on external CI/deploy rollouts and `resume-clock` when they finish so CI/build wait time never burns execution budget. Never bypass any `HALTED` state or tripped breaker by creating a fresh `run-id`; resume only via `orchestrator.py transition --to <PHASE> --user-reopen`.
   - **Multiline payloads**: Write multiline specs, commit messages, and PR bodies to a `/tmp/...` or `.agent/runs/<run-id>/...` file and pass `--spec-file`, `git commit -F`, or `gh pr create --body-file` (never shell heredocs `<<`).

## Mode A: Onboarding Preamble (First-Run & `/swe-setup`)

Read [references/onboarding-and-config.md](references/onboarding-and-config.md) when running `/swe-setup`, onboarding a new machine/repo, or changing harnesses, models, or workflow skills.

1. **Discover harnesses, cached live-supported models, and local skills deterministically**:
   ```bash
   python3 "$SKILL_DIR/scripts/onboard.py" discover --repo "$REPO_ROOT"
   python3 "$SKILL_DIR/scripts/onboard.py" models --harness copilot
   ```
   Supported harnesses: `claude`, `codex`, `copilot`, `pi`, `antigravity`, `opencode`, `cursor`, `hermes`, and custom CLIs. Model discovery results are cached per binary mtime for 24h (`AUTONOMOUS_SWE_NO_CACHE=1` forces a fresh probe).
2. **Walk the user through the preamble choices** (or launch `python3 "$SKILL_DIR/scripts/onboard.py"`):
   - **Primary / Planner harness, model & reasoning effort**: Recommend frontier reasoning models first (`recommended_by_role.planner`) and supported effort (default `high`, or user preference). Runs inline in main chat by default (`--planner-mode delegated` optional).
   - **Executor (workhorse) harness, model & reasoning effort**: Recommend faster/cheaper coding models first (`recommended_by_role.executor`) and balanced effort (default `medium`), plus optional distinct **Reviewer** harness, strong model, and effort.
   - **Workflow / tooling skills (optional)**: Reference team skills (Linear, Jira, GitHub, Confluence) verified on every run.
   - **Dispatch backend**: `cli` (default — dedicated headless CLI sessions across any configured harness via `dispatch_cli.py`), `native` (host subagents), or `orca` (Orca orchestration).
3. **Persist & validate deterministically**:
   ```bash
   python3 "$SKILL_DIR/scripts/onboard.py" --non-interactive \
     --harnesses "claude,codex,copilot,pi,antigravity" \
     --primary-harness "claude" --planner-model "claude-opus-5-5" --planner-effort "high" \
     --executor-harness "codex" --executor-model "gpt-5.3-codex" --executor-effort "medium" \
     --reviewer-harness "antigravity" --reviewer-model "gemini-4-neon-high" --reviewer-effort "high" \
     --workflow-skills "orca-linear" \
     --dispatch-backend "cli"
   ```
   Under `cli`, `dispatch_cli.py` automatically maps each role's harness, model, `reasoning_effort`, and read-only vs. write sandbox flags (`codex -s read-only|workspace-write`, `pi --tools read,grep,find,ls`, `claude --permission-mode plan|auto`, `agy --mode plan|auto --sandbox`, `copilot --deny-tool write --deny-tool shell|--trust-folder --allow-all-tools`).

## Red Flags (Halt If Tempted)

| Rationalization | Required Correction |
| :--- | :--- |
| *"Skip onboarding / guess a model name without checking the harness."* | Run `onboard.py discover` / `doctor`; every model must be deterministically verified against its harness. |
| *"Spawn 6 worktrees and rebuild `.venv` in each for a single-service feature."* | Default to `execution_mode: "single_branch"`; when `parallel_worktrees` is truly needed, `worktree_mgr.sh create` auto-symlinks base `.venv`/`node_modules`. |
| *"Spawn an LLM worker to run `gh pr checks --watch`."* | Never burn tokens polling CI in a worker; run deterministic checks directly via `pr_steward.py` / `gh`. |
| *"Diff is small; I'll review it here."* | Spawn fresh blind reviewers (`S`: `core`; `M`/`L` or protected paths: `core` + `tests`); halt/hand off if human wants to bypass. |
| *"Flaky test or type error; skip/`@ts-ignore` and fix later."* | Fix root cause or halt; Layer 1 and hooks block skips, suppressions, and `--no-verify`. |
| *"Cycle 3 still has a blocker; start a fresh `run-id`."* | Follow `HALT_*` receipt to `HALTED`; never reset counters or force-merge. |
| *"Worker silent for 14 min; `rm -rf` worktree and restart."* | Silence is not exit; confirm stop + `settle-task` first, or report liveness uncertainty. |

## Mode B: End-to-End Lifecycle Execution (6 Phases)

Read [references/phase-contracts.md](references/phase-contracts.md) for artifact schemas, exit codes, and legacy v1.x phase compatibility. Ensure `<REPO_ROOT>/.agent/repo-profile.yaml` exists (copy from `templates/repo-profile.yaml` if absent).

1. **Plan & Critique (`PLAN`)**:
   ```bash
   python3 "$SKILL_DIR/scripts/orchestrator.py" init \
     --repo "$REPO_ROOT" --run-id "<run-id>" --task "<task>" [--ticket "<ref>"] --require-config
   ```
   `init` starts directly in `PLAN` (absorbing preflight), excludes `.agent/runs/` and `.agent/worktrees/` via git `info/exclude`, and resolves `workflow_skills`. Verify clean `default_branch` and `commands.preflight`.
   - Author concise `design.md` (`<= 250` lines target) and `plan.json` (inline by default, or via `start-planning --role planner` + `swe-planner` when delegated). Choose `execution_mode: "single_branch"` by default (or `"parallel_worktrees"` only for truly independent parallel subsystems), set per-task `relevant_skills`, and include any docs/diagram updates directly inside the relevant plan task.
   - Validate DAG, disjoint parallel scopes, `verify_cmd` caps (`<= 1200` chars / `<= 8` lines), and `paths.protected` policy:
     ```bash
     python3 "$SKILL_DIR/scripts/orchestrator.py" validate-plan --run-dir "$RUN_DIR"
     ```
   - Lock (`start-planning --role plan_critic`), dispatch pure read-only `swe-plan-critic`, and persist verdict:
     - Under `dispatch.backend == "cli"` *(default)*, `dispatch_cli.py` runs `swe-plan-critic` read-only and auto-persists via `orchestrator.py record-plan-critique`:
       ```bash
       python3 "$SKILL_DIR/scripts/dispatch_cli.py" run \
         --run-dir "$RUN_DIR" --role plan_critic --cwd "$REPO_ROOT"
       ```
     - Under `native` / `orca`, dispatch `swe-plan-critic` (compact `< 950`-char JSON) and pipe its verdict to `orchestrator.py record-plan-critique --run-dir "$RUN_DIR" --stdin`.
   - On `APPROVE`, transition `PLAN -> IMPLEMENT`.

2. **Scoped TDD Implementation (`IMPLEMENT`)**:
   - Query ready tasks via `orchestrator.py next-tasks --run-dir "$RUN_DIR"`.
   - Prepare each ready task in one call (enforces liveness + active wall-clock guard, creates a shared-cache worktree ONLY when `execution_mode == "parallel_worktrees"`, and generates a compact self-contained `tasks/<tid>-brief.md` with filtered `relevant_skills`, `env_hints`, and inline result JSON template):
     ```bash
     python3 "$SKILL_DIR/scripts/orchestrator.py" prepare-task --run-dir "$RUN_DIR" --task-id "<tid>"
     ```
   - Dispatch `swe-executor` pointing ONLY to `tasks/<tid>-brief.md` (and `design.md`):
     - Under `dispatch.backend == "cli"` *(default)*, run the exact `dispatch_cmd` emitted by `prepare-task` (or `dispatch_cli.py batch` for parallel worktrees); pass `--resume` for follow-up fixes on the same task:
       ```bash
       python3 "$SKILL_DIR/scripts/dispatch_cli.py" run \
         --run-dir "$RUN_DIR" --role executor --task-id "<tid>" \
         --cwd "<working_dir>" --prompt-file "$RUN_DIR/tasks/<tid>-brief.md"
       ```
     - Under `native` / `orca`, invoke your host subagent / Orca worker on `tasks/<tid>-brief.md`.
     `post_write_sync.py` auto-records `tasks/<tid>-result.json` idempotently (calling `orchestrator.py record-task` explicitly is also safe and will not double-count `attempts`).
   - When all tasks are `DONE`, if `execution_mode == "parallel_worktrees"`, integrate branches with `bash "$SKILL_DIR/scripts/worktree_mgr.sh" merge-all`. Run targeted local build/test/lint/diagram verification, push feature branch, open/update PR from `templates/pr-body.md` via `gh pr create --body-file`, and transition `IMPLEMENT -> VERIFY_PR`.

3. **PR Verification & CI Stewardship (`VERIFY_PR`)**:
   - Run `pr_steward.py check-collision` first; halt if another steward holds a lock label (`claude-pr-steward-*`).
   - Never rewrite pushed PR history (`git rebase`, `git commit --amend`, `git push --force`). If behind `default_branch`, forward-merge by exact SHA via `pr_steward.py safe-merge-base` (halts on true control-plane files or protected merge conflicts; allows non-conflicting incoming repo protected paths with `requires_human_merge: true` when `allow_protected_path_edits_in_plan: true`).
   - Run `commands.e2e_local` (if configured in `.agent/repo-profile.yaml`) before merge so E2E regressions are caught locally without waiting on a post-merge environment.
   - Call `orchestrator.py pause-clock --run-dir "$RUN_DIR" --reason ci_wait` before waiting on remote CI (`gh pr checks --watch`), and `orchestrator.py resume-clock --run-dir "$RUN_DIR"` when CI completes.
   - Triage CI via `pr_steward.py triage-ci` (one push per round, base-branch flake check, max 1 re-run/job/SHA, never re-run deploy/publish/migrate jobs, max 3 pushes/cause). Route real test/CI failures to `swe-executor` in Fix Mode.
   - Filter external PR comments via `pr_steward.py filter-feedback` and sanitize replies via `pr_steward.py sanitize-reply`.
   - Once CI and local verification pass on current `head_sha`, transition `VERIFY_PR -> REVIEW`.

4. **Deterministic Gate, Blind Review & Merge/Handoff (`REVIEW`)**:
   - Run Layer 1 hard gate on exact `head_sha`:
     ```bash
     python3 "$SKILL_DIR/scripts/gate_layer1.py" \
       --repo "$REPO_ROOT" --profile "$REPO_ROOT/.agent/repo-profile.yaml" \
       --base-ref "origin/<default-branch>" --head-sha "<head-sha>" \
       --ci-status pass --output "$RUN_DIR/reviews/cycle-<N>/gate-layer1.json"
     ```
   - Dispatch fresh, **pure read-only** blind reviewers in parallel (`roles.reviewer`):
     - Size `S`: `swe-reviewer-core` (`core`)
     - Size `M`/`L` or protected-path diff: `swe-reviewer-core` (`core`) + `swe-reviewer-tests` (`tests`)
     (Legacy repos with explicit 4-role `reviewers_by_size` continue to work transparently.)
     - Under `dispatch.backend == "cli"` *(default)*, fan out all required blind reviewers concurrently and persist `$RUN_DIR/reviews/cycle-<N>/<role>.json` in one call:
       ```bash
       python3 "$SKILL_DIR/scripts/dispatch_cli.py" review-panel \
         --run-dir "$RUN_DIR" --cycle "<N>" --head-sha "<head-sha>" \
         --profile "$REPO_ROOT/.agent/repo-profile.yaml"
       ```
     - Under `native` / `orca`, spawn fresh blind reviewers in parallel; each returns compact `< 950`-char JSON and the Coordinator saves `$RUN_DIR/reviews/cycle-<N>/<role>.json`.
   - Evaluate consensus:
     ```bash
     python3 "$SKILL_DIR/scripts/aggregate_reviews.py" \
       --run-dir "$RUN_DIR" --cycle "<N>" --head-sha "<head-sha>" \
       --profile "$REPO_ROOT/.agent/repo-profile.yaml"
     ```
     On `REQUEST_CHANGES`, route `actionable-findings.json` to `swe-executor` in Fix Mode (transition `REVIEW -> VERIFY_PR`, verify/fix/push, then return to `REVIEW` for Cycle `N+1`).
   - On `APPROVE`, verify PR state, publish review, and autonomously merge (marking draft PRs ready first) via `github_reviewer_app.py approve --merge`:
     ```bash
     python3 "$SKILL_DIR/scripts/github_reviewer_app.py" approve \
       --repo-slug "<owner/repo>" --pr "<pr-number>" \
       --head-sha "<head-sha>" --consensus "$RUN_DIR/reviews/consensus.json" \
       --profile "$REPO_ROOT/.agent/repo-profile.yaml" --merge
     ```
     On `MERGED` (or `READY_TO_MERGE`), proceed immediately to `DEPLOY` (if `deploy.environments` is configured) or `DONE`. Only hand off to a human on `READY_FOR_HUMAN_MERGE` (e.g. `prod_only_protected_paths` modified, non-`automerge_branches` protected path, or branch protection requiring an external reviewer without `allow_admin_merge_on_dev_branches`).

5. **Optional Deploy Verification (`DEPLOY`)**:
   - If `deploy.environments` is configured in `.agent/repo-profile.yaml`, transition `REVIEW -> DEPLOY` and dispatch `swe-deploy-verifier` to watch rollout, run non-destructive `commands.e2e_live`, and execute telemetry bake (triggering `rollback_cmd` -> `ROLLED_BACK` on regression).
   - If `deploy.environments` is empty, skip `DEPLOY` and transition directly `REVIEW -> DONE`.

6. **Closure (`DONE`)**:
   - Clean up any worktrees (`bash "$SKILL_DIR/scripts/worktree_mgr.sh" cleanup "$REPO_ROOT" "<run-id>"` — safely unlinks shared `.venv`/`node_modules` symlinks first without touching base caches), sync ticket via configured `workflow_skills`, and transition to `DONE`.
