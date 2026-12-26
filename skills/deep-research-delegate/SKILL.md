---
name: deep-research-delegate
description: >
  Delegate a deep, multi-source research question to Claude Code's
  `/deep-research` workflow, run headlessly via the `claude` CLI. Use from
  Codex or another non-Claude-Code harness when the user asks for a
  fact-checked, cited research report ("deep research", "research this
  deeply", "run deep research on X") and wants Claude Code to do the
  investigation. Do NOT use inside Claude Code itself; there, run
  `/deep-research` directly. Do not use for a simple lookup answerable from
  one or two sources, for coding tasks, or when the question is still too
  vague to research without clarification.
metadata:
  version: "0.1.0"
license: Proprietary
compatibility: For Codex and other non-Claude-Code harnesses. Requires the `claude` CLI on PATH.
allowed-tools: Read, Glob, Grep, Bash(claude *), Bash(which *), Bash(command *), Bash(env *), Bash(timeout *), Bash(gtimeout *), Bash(nohup *), Bash(kill *), Bash(sleep *), Bash(cat *), Bash(mkdir *), Bash(ls *), Bash(find *), Bash(wc *), Bash(head *), Bash(tail *), Bash(printf *), Bash(python3 *)
---

# Deep Research Delegate

Hand a well-scoped research question to Claude Code's `/deep-research` workflow
and run it headlessly with the `claude` CLI. Claude Code does the fan-out
search, source fetching, adversarial claim verification, and cited synthesis.
You own scoping the question, launching the run, enforcing the time budget,
validating the report, and explaining the result to the user.

The point is to reach Claude Code's research harness from a harness that does
not have one, not to abdicate judgment. If you cannot state the research
question and its scope clearly, do not delegate yet.

## Harness guard (run first)

This skill only makes sense from a harness that is not Claude Code. Inside
Claude Code, there is nothing to delegate: run `/deep-research` directly.

```bash
if [ -n "$CLAUDECODE" ]; then
  echo "Already inside Claude Code. Do not use this skill; run /deep-research directly."
fi
```

If that prints the warning, stop and tell the user to run `/deep-research`
themselves. Do not spawn a nested Claude Code process.

## Preamble (run once per session)

```bash
which claude && claude --version
TIMEOUT_BIN=$(command -v timeout || command -v gtimeout || echo "")
echo "TIMEOUT_BIN: ${TIMEOUT_BIN:-none}"
```

If `which claude` fails, stop and tell the user to install Claude Code:

- npm: `npm install -g @anthropic-ai/claude-code`
- or follow https://docs.claude.com/claude-code install instructions

Do not burn a run on a fake auth probe. Let the first real delegation prove
auth. If the run fails with `auth`, `login`, `401`, or `unauthorized` in its
output, stop and tell the user to run `claude` once interactively to log in.

If no `timeout` binary is available, you can still delegate, but you must use
the watchdog fallback in [Execution](#execution) to enforce the 45-minute cap.
Say plainly which path you took.

## Core rule

Deep research is expensive and slow. Delegate only a question that is:

- specific enough to research without asking the user anything mid-run;
- broad or contested enough that one or two sources will not settle it;
- answerable from public or fetchable sources.

A good delegation is a fully specified brief, not a vague topic.

## When to delegate

- Market, competitor, or landscape reviews.
- Comparisons across options with tradeoffs to reconcile.
- Current-information synthesis where recency matters.
- Evidence reconciliation across conflicting sources.
- Any request to "research X deeply" with a clear decision behind it.

## When not to delegate

- A simple fact lookup answerable from one or two sources. Answer it directly.
- Coding, refactoring, or repo-specific engineering work. Use the coding
  delegate for that.
- A question still too vague to research. Refine it with the user first.
- Anything needing private, unfetchable, or credentialed data the headless run
  cannot reach.

## Scope the question first

The headless run is non-interactive. It cannot pause to ask the user for
budget, region, audience, or timeframe. So you must resolve those before you
launch.

1. Read the user's request. Identify the decision the research supports.
2. If any scope-critical unknown remains (budget, region, timeframe, audience,
   success criteria, must-cover angles), ask the user 2-3 tight clarifying
   questions in your own session now, before delegating.
3. Restate the brief as a single self-contained question that folds in every
   answer, then confirm it is what you will send.

Write the resolved brief to `prompt.md` as an instruction that forces the
workflow to run without asking back:

```text
/deep-research <fully specified question with audience, scope, region, time
bounds, and any must-cover angles woven in>

Run the deep-research workflow now on the question above. It is fully
specified. Do not ask clarifying questions. If a detail is genuinely
ambiguous, state the smallest reasonable assumption and continue. Deliver a
cited report with confidence levels and caveats.
```

## Time budget: 45-minute hard kill

Deep research takes time. Any single run that exceeds 45 minutes must be
killed. Do not let a run hang indefinitely.

- Hard cap: `DR_TIMEOUT=2700` seconds (45 minutes).
- The `timeout` wrapper sends SIGTERM at 45 minutes and SIGKILL 30 seconds
  later, so the run dies even if you stop polling.
- Run the launch in the background so your own tool call does not block for up
  to 45 minutes, then poll for completion.

## Workspace protocol

Every delegation leaves an audit trail under a durable task directory.

```bash
DR_WORKSPACE="/tmp/deep-research-delegate-workspace"
mkdir -p "$DR_WORKSPACE"
TASK_NAME="short-kebab-case-topic"
NEXT_NUM=$(printf "%03d" $(( $(find "$DR_WORKSPACE" -maxdepth 1 -type d -name '[0-9][0-9][0-9]-*' 2>/dev/null | wc -l) + 1 )))
TASK_DIR="$DR_WORKSPACE/${NEXT_NUM}-${TASK_NAME}"
mkdir -p "$TASK_DIR"
echo "TASK_DIR: $TASK_DIR"
```

Files created per run:

- `prompt.md` - exact prompt sent to `claude -p`
- `metadata.json` - run metadata
- `stdout.log` - raw `claude` JSON output
- `exit_code.txt` - process exit code
- `report.md` - extracted final report
- `result.md` - your post-run summary

A good `metadata.json`:

```json
{
  "task_name": "short-kebab-case-topic",
  "question": "the fully specified research brief",
  "workflow": "/deep-research",
  "runner": "claude -p",
  "timeout_seconds": 2700,
  "started_at": "fill after launch"
}
```

## Execution

### Step 1: Write the prompt

Write the fully resolved brief to `prompt.md`. Do not hand-type a half prompt
into `claude -p`. The saved prompt is part of the audit surface.

### Step 2: Launch the run (background + hard timeout)

Preferred path, when a `timeout` binary exists. Launch this as a background
process in your harness (in Claude Code that is a background Bash call; use the
equivalent in yours) so your tool call returns immediately:

```bash
DR_TIMEOUT=2700
TIMEOUT_BIN=$(command -v timeout || command -v gtimeout)
"$TIMEOUT_BIN" -k 30 "$DR_TIMEOUT" \
  claude -p "$(cat "$TASK_DIR/prompt.md")" \
    --dangerously-skip-permissions \
    --output-format json \
  > "$TASK_DIR/stdout.log" 2>&1
echo $? > "$TASK_DIR/exit_code.txt"
```

Watchdog fallback, only when no `timeout` binary exists. Launch in the
background and enforce the cap manually:

```bash
DR_TIMEOUT=2700
claude -p "$(cat "$TASK_DIR/prompt.md")" \
  --dangerously-skip-permissions \
  --output-format json \
  > "$TASK_DIR/stdout.log" 2>&1 &
DR_PID=$!
( sleep "$DR_TIMEOUT"; kill -TERM "$DR_PID" 2>/dev/null; sleep 30; kill -KILL "$DR_PID" 2>/dev/null ) &
WATCHER=$!
wait "$DR_PID"; echo $? > "$TASK_DIR/exit_code.txt"
kill "$WATCHER" 2>/dev/null
```

`--dangerously-skip-permissions` is required so the headless run can use web
search, web fetch, and the workflow tool without prompting. It runs a fresh,
top-level Claude Code process; the harness guard above already ensures you are
not nesting one inside another.

### Step 3: Poll for completion

Do not block. Check for the exit code every couple of minutes:

```bash
[ -f "$TASK_DIR/exit_code.txt" ] && echo "done: $(cat "$TASK_DIR/exit_code.txt")" || echo "still running"
tail -c 400 "$TASK_DIR/stdout.log" 2>/dev/null
```

Keep polling until `exit_code.txt` appears. It always appears within ~45.5
minutes because of the hard kill.

## Validation and integration

Never tell the user "research is done" before you validate the output.

### 1. Check the exit code

```bash
EXIT=$(cat "$TASK_DIR/exit_code.txt")
echo "EXIT=$EXIT"
```

- `124` (or `137`): the run hit the 45-minute cap and was killed. Treat as a
  timeout, not a success.
- Non-zero and not a timeout: failed run. Read `stdout.log` for the cause.
- `0`: continue to parse the report.

### 2. Extract the report

```bash
python3 - "$TASK_DIR/stdout.log" "$TASK_DIR/report.md" <<'PY'
import json, sys, pathlib
raw = pathlib.Path(sys.argv[1]).read_text().strip()
try:
    d = json.loads(raw)
except json.JSONDecodeError:
    print("NON_JSON_OUTPUT"); raise SystemExit(1)
report = d.get("result", "")
pathlib.Path(sys.argv[2]).write_text(report or "")
print("is_error:", d.get("is_error"))
print("duration_ms:", d.get("duration_ms"))
print("cost_usd:", d.get("total_cost_usd"))
print("chars:", len(report or ""))
PY
```

If `is_error` is true, the extracted output is empty, or the output was not
valid JSON, treat the run as failed. Do not present it as a report.

### 3. Sanity-check the content

Read `report.md`. Confirm it:

- answers the actual question you sent, not a reinterpreted one;
- cites real sources and states confidence or caveats;
- did not stall on a clarifying question instead of running.

If the workflow asked a clarifying question and stopped, your brief was
underspecified. Tighten `prompt.md` and re-launch once as a fresh numbered run.

### 4. Write `result.md`

```markdown
## Deep Research Delegation: short-kebab-case-topic

Status: Success | Timed out | Failed
Question: one-line restatement
Runner: claude -p /deep-research
Duration: N min (cap 45)
Exit code: 0 | 124 | other

Summary:
2-4 sentences on what the research found.

Concerns:
- None
```

### 5. Report back to the user

Tell the user:

- the question that was researched;
- the headline findings with their confidence levels;
- whether the run completed or was killed at the 45-minute cap;
- any caveats or unresolved conflicts the report flagged;
- where the full report and trace live (`report.md`, `stdout.log`).

`report.md` is the deliverable. `stdout.log` is the raw source of truth.

## Failure handling

### Missing `claude` binary

Stop and tell the user to install Claude Code (see Preamble).

### Auth failure

If `stdout.log` mentions auth, login, 401, or unauthorized, stop and tell the
user to run `claude` once interactively to complete login, then retry.

### Timeout (exit 124 / 137)

The run exceeded 45 minutes and was killed by design. Report it as a timeout.
`stdout.log` may hold partial progress but no final report. If the topic is
worth another pass, narrow the question to fewer angles and re-launch once as a
fresh numbered run. Do not raise the cap above 45 minutes.

### Empty or non-JSON output

Exit code 0 but empty `result` or unparseable output is a partial failure. Do
not trust it. Re-launch once with a tighter brief.

### Clarification stall

If the run stopped to ask a question instead of researching, your brief was
underspecified. Resolve the missing scope with the user, rewrite `prompt.md`,
and re-launch once.

## Important rules

- Claude Code is the worker; you own scoping, the time budget, and validation.
- One research question per delegation.
- Never run this skill inside Claude Code. Honor the harness guard.
- Fully specify the brief before launching. The run cannot ask you back.
- Enforce the 45-minute hard kill on every run. Never raise it.
- Launch in the background and poll. Do not block your tool call for 45 minutes.
- Save the prompt before execution. If it is worth sending, it is worth logging.
- Never present a timed-out, empty, or errored run as a finished report.
- Prefer a fresh numbered run over trying to resume a dead session.

## References

- [references/cli-reference.md](./references/cli-reference.md) - headless
  `claude` CLI flags used by this skill.
