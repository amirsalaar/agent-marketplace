---
description: Run a hard decision through five AI advisors across GPT, Gemini via Antigravity CLI agy, and Claude, then chair the verdict
argument-hint: "[--no-repo] [the decision or question to put to the council]"
allowed-tools: Skill, Bash, Read, Glob, Grep, AskUserQuestion
---

Convene the council on the user's question using the `council` skill.

This command is deliberately named `convene`, not `council`, so it does not
collide with the `council` skill it invokes. A command and a skill sharing one
name in the same plugin makes `Skill(council)` ambiguous: it can re-enter this
command instead of the skill and hang the session.

Invoke `Skill(council)` and follow its instructions exactly: frame the question,
run `scripts/council.py`, then chair the verdict yourself. The skill is the
source of truth for the roster, the pinned models, and the verdict format. Do
not reimplement any of it here, and do not invoke provider CLIs directly,
including the retired `gemini` CLI: the runner owns pinned invocations, output
checks, and read-only settings.

Raw user request:

$ARGUMENTS

Argument handling:

- `--no-repo` is for this command to interpret, not part of the question. Strip
  it from the question text and pass `--no-repo` to `scripts/council.py` so every
  seat uses the empty scratch working directory.
- Everything else is the question. If it is too vague to frame, ask exactly one
  clarifying question, then proceed.
- If no question was given at all, ask what the user wants put to the council
  rather than convening on an empty prompt. A full run is ten frontier model
  calls at high reasoning, so it is worth one question to avoid wasting it.
