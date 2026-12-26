---
description: Run the onboarding preamble to configure coding harnesses, verified Planner/Executor/Reviewer models, and optional workflow skills for autonomous-swe
argument-hint: "[--non-interactive | discover | models --harness <id> | doctor | show]"
allowed-tools: Skill, Read, Bash, AskUserQuestion
---

Use the `autonomous-swe` skill in **Mode A: Onboarding Preamble** for the request below. Follow `references/onboarding-and-config.md`:

1. Run `onboard.py discover` first to deterministically inspect installed coding harnesses (`claude`, `codex`, `copilot`, `pi`, `antigravity`, `opencode`, `cursor`, `hermes`), each harness's live-verified supported models, per-model reasoning/thinking effort levels, role-tiered recommendations (`recommended_by_role`), and available local workflow skills.
2. Guide the user to choose:
   - **Primary / Planner** harness, a **stronger frontier reasoning model** (ranked first in `recommended_by_role.planner`), and **reasoning/thinking effort** (e.g., `high` or `medium`, verified against the harness/model). Runs inline in the main chat by default; offer an optional delegated Planner override if they want a separate harness/model.
   - **Executor (workhorse)** harness, a **faster/cheaper coding workhorse model** (ranked first in `recommended_by_role.executor`, e.g., `sonnet`, `*-codex`, `flash`, `mini`), and **reasoning/thinking effort** (e.g., `medium`) — plus optional distinct **Reviewer** harness, strong model, and effort.
   - Optional **workflow / tooling skills** documenting their team or personal workflow (e.g., Jira PR ops, Linear, GitHub, Confluence) so `autonomous-swe` loads and follows them throughout the lifecycle
   - Dispatch backend (`cli` [default — dedicated headless CLI sessions], `native` [host subagents], or `orca` [Orca orchestration])
3. Save and verify the config deterministically with `onboard.py --non-interactive ... --planner-effort <level> --executor-effort <level> [--reviewer-effort <level>]` and `onboard.py doctor`.

Arguments:

$ARGUMENTS
