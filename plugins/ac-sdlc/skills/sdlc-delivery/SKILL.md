---
name: sdlc-delivery
license: Apache-2.0
description: Deliver a non-trivial feature or fix through a Git-aware, evidence-driven SDLC loop with planning, implementation, verification, review, and safe ship gates. Use when the user asks to take a goal through a draft PR or verified delivery branch.
compatibility: Requires Git and Node.js. Optional council paths require installed `ac-core:council`, or authenticated Claude and Gemini CLIs.
---

# SDLC delivery

Use this skill for one bounded software-delivery goal. Do not use it for a one-file edit, a question, a read-only review, or work that does not need a delivery loop.

## Resolve helpers

Set `SDLC_SKILL_DIR` to the directory containing this selected `SKILL.md`. The skill registry exposes that path. Every helper below lives under `$SDLC_SKILL_DIR/scripts/`; never substitute an installed cache path, `.agents/skills`, or an absolute user-home path.

## Start a run

1. Read applicable project instructions and prove the Git root, working branch, worktree state, forge, CI, deployment evidence, and available agents.
2. For a multi-turn task, recommend Goal mode. It preserves the outcome and completion criteria but does not expand permissions.
3. Before writing state, prove the target repository ignores `.codex/sdlc-runs/`:

   ```sh
   git -C "$REPO" check-ignore -q -- .codex/sdlc-runs/.sdlc-ignore-probe
   ```

   If it is not ignored, stop with `needs_user_input`. The consuming repository must own the ignore rule.

4. Initialize a state record and validate it after every transition:

   ```sh
   node "$SDLC_SKILL_DIR/scripts/init-run-state.mjs" \
     --goal "<goal>" \
     --repo "<absolute-repository-path>" \
     --output "<absolute-repository-path>/.codex/sdlc-runs/<goal-slug>.json"
   node "$SDLC_SKILL_DIR/scripts/validate-run-state.mjs" \
     "<absolute-repository-path>/.codex/sdlc-runs/<goal-slug>.json"
   ```

5. Read [phase-contracts.md](references/phase-contracts.md) before Detect and [run-state.md](references/run-state.md) before updating the state.

## Delivery loop

- Parallelize only independent read-heavy reconnaissance, planning, and verification.
- The main task is the integrator and only writer in a shared checkout.
- A worker writes only in an isolated worktree or an explicitly single-writer workstream.
- Record observed commands, artifacts, and outcomes. Intended checks are not evidence.

Use the `Plan -> Implement -> Verify` loop. A successful Verify may proceed to Ship only with current authorization. A meaningful remaining path returns to Plan. A stalled, expired, exhausted, or impossible goal becomes `goal_not_reached` or `blocked`, preserving the branch and state record.

"Doomed" means stop safely. It never means skip verification and ship.

## Cross-vendor council

Read [council-protocol.md](references/council-protocol.md) during Plan and Review.

1. Prefer the installed `ac-core:council` skill. It owns the validated Codex, Gemini, and Claude council runner.
2. If `ac-core:council` is available, record that capability with:

   ```sh
   node "$SDLC_SKILL_DIR/scripts/detect-council.mjs" --council-skill
   ```

3. If it is unavailable, discover Claude and Gemini without invoking models. Use direct provider critique only after normal approval and only through each provider's documented non-interactive interface.
4. If the council or one provider is unavailable, use a Codex reviewer and label the result `single-vendor`.

## Ship, review, land, and deploy

- Require current authority before push, draft PR creation, PR update, merge, deployment, or deployed E2E.
- Ship actual verification evidence in a draft PR.
- Review the full base-to-head diff. Validate, fix, or rebut every material finding with evidence.
- Watch real CI. Missing CI is not green.
- Version one leaves merging to a human. A future explicit policy may permit a proven non-production merge.
- Critical post-deploy defects become a focused fix-forward branch, never a hidden history rewrite.

## Final report

Report status, branch/worktree, phases, commits, evidence, council mode, PR/CI/deployment status, pending decisions, and the preservation path for non-reached goals.
