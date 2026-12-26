---
description: Run the end-to-end autonomous Planner/Executor SWE lifecycle for a coding task
argument-hint: "[task description or ticket ref]"
allowed-tools: Skill, Read, Grep, Glob, Bash, AskUserQuestion
---

Use the `autonomous-swe` skill for the task below. Ensure user onboarding config resolves cleanly (`onboard.py doctor`, verifying harness CLIs, supported role models, and any configured `workflow_skills`) before initializing a run; if unconfigured or invalid, complete **Mode A: Onboarding Preamble** first. Once initialized, load every `SKILL.md` listed in `state.json["workflow_skills"]` and follow its workflow conventions throughout the run. Plan inline in the primary chat by default (`planner_mode == "inline"`, read-only via `pre_edit_guard.py`) unless `planner_mode == "delegated"`.

Task:

$ARGUMENTS

If no task was supplied, ask for the task goal, target repository, and acceptance criteria before starting.
