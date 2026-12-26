# `ac-sdlc` — Evidence-Driven SDLC Delivery Plugin

A portable Agent Plugin for taking one bounded software-delivery goal through Git-aware reconnaissance, planning, isolated implementation, refute-biased verification, review, and safe ship gates.

## Workflow

![AC SDLC Plugin Workflow](./docs/ac-sdlc-workflow.svg)

*Interactive viewer with Focus details, source citations, and invariant cards: [docs/ac-sdlc-workflow.html](./docs/ac-sdlc-workflow.html).*

Entry runs through `/deliver-sdlc` (delegating to `skills/sdlc-delivery`). Before initializing run state in `.codex/sdlc-runs/<slug>.json`, the target repository must ignore `.codex/sdlc-runs/`. `init-run-state.mjs` writes schema v1 JSON exclusively (`wx`), rejects symlink directories, and defaults to `maxRounds = 3` and `deadline = null`. Every phase transition is validated by `validate-run-state.mjs` against `PHASE_TRANSITIONS`:

```text
detect -> understand -> plan -> implement -> verify -> [plan | ship] -> review_respond -> land -> merge_deploy_e2e -> fix_forward
```

## Install

```text
/plugin install ac-sdlc --marketplace amirsalaar/agent-marketplace
```

## Components

| Component | Role |
| :--- | :--- |
| `commands/deliver-sdlc.md` | Entry command forwarding raw goal to `sdlc-delivery` |
| `skills/sdlc-delivery/SKILL.md` | Phase order, ignore check, council routing, authorization gates |
| `agents/sdlc-recon.md` | Read-only repository, forge, CI, and deployment discovery |
| `agents/sdlc-planner.md` | Read-only minimal dependency-aware wave planning |
| `agents/sdlc-critic.md` | Read-only adversarial critique of plans, gates, and claims |
| `agents/sdlc-worker.md` | Focused implementation inside an isolated worktree (red -> green) |
| `agents/sdlc-verifier.md` | Independent, refute-biased verification and evidence logging |
| `agents/sdlc-reviewer.md` | Defect-first base-to-head diff review |

## Key Guards

- **Council precedence:** `ac-core:council` skill, direct Claude + Gemini CLIs (with approval), or Codex-only labelled `single-vendor`. `detect-council.mjs` checks `PATH` only and never invokes models or inspects credentials.
- **Authorization gate:** Current user approval is required before push, draft PR creation, PR update, merge, deployment, or deployed E2E. Version one leaves merging to a human.
- **Stop invariants:** `needs_user_input` requires `pendingApproval`; `blocked` and `goal_not_reached` require `stopReason`; `completed` requires a terminal delivery phase (`land`, `merge_deploy_e2e`, or `fix_forward`). Branch and state JSON are preserved on stop.
