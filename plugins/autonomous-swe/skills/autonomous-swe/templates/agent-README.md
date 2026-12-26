# `.agent/` — Repo-Local Autonomous SWE Config & Run State

This directory stores repository-specific configuration and ephemeral execution state for `autonomous-swe`.

> **Why `.agent/` instead of `.agents/`?**
> - **`.agents/`** (plural) is the cross-harness standard for portable skills and plugin manifests (`.agents/skills/`, `.agents/plugins/`).
> - **`.agent/`** (singular) holds repo-local workflow configuration and gitignored runtime scratch so harnesses and `sksync` scanning `.agents/` are not polluted by ephemeral run artifacts or worktrees.
> - User-global harness/model preferences live outside the repo at `~/.config/autonomous-swe/config.json`.

## Layout

| Path | Git status | Purpose |
| :--- | :--- | :--- |
| `README.md` | Commit | This guide explaining the `.agent/` directory |
| `repo-profile.yaml` | Commit | Repo contract: test/lint/build commands, protected paths, review budgets, optional deploy targets |
| `autonomous-swe.config.json` | Commit (optional) | Repo-local override for harness/model/reasoning-effort or repo-specific `workflow_skills` |
| `runs/<run-id>/` | **Ignore** | Ephemeral run state (`state.json`, `design.md`, `plan.json`, task results, QA artifacts, blind reviews) |
| `worktrees/<run-id>/` | **Ignore** | Ephemeral git worktrees for parallel task executors |

## Recommended `.gitignore`

```gitignore
.agent/runs/
.agent/worktrees/
```
