# Run state

Each delivery run owns one ignored JSON file beneath the repository under delivery:

```text
<repository>/.codex/sdlc-runs/<run-id>.json
```

The consuming repository must ignore this directory before initialization. Do not add an ignore rule from the plugin and do not store state in the plugin source.

Create state with `scripts/init-run-state.mjs`; it never overwrites a file and only writes under `.codex/sdlc-runs/`. The run id is a deterministic goal slug, so choose a more specific output name when concurrent goals would collide.

Before a phase starts, append it to `phaseHistory`, update `phase`, `status`, and `updatedAt`, then validate the state. After it finishes, append evidence:

```json
{
  "phase": "verify",
  "command": "npm test",
  "outcome": "pass",
  "summary": "8 tests passed",
  "at": "2026-09-04T12:00:00.000Z"
}
```

Update `progress` from actual work. New commits, verified requirements, and resolved blockers reset stalled rounds; repeated failure or unchanged evidence increments them.

Only `needs_user_input` may carry `pendingApproval`. Only `blocked` and `goal_not_reached` may carry `stopReason`. Record Detect facts in forge, CI, deployment, and council capabilities.
