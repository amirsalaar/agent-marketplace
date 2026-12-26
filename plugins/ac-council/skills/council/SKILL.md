---
name: council
version: 1.2.4
license: Apache-2.0
description: "Use when a user asks to convene a council, get opinions from GPT and Gemini, compare consequential options, debate, pressure-test or red-team a plan, or asks what they might be missing. Skip factual lookups, writing tasks, summaries, and low-stakes choices."
compatibility: "Requires codex, agy, and claude CLIs on PATH or as verified executables in ~/.local/bin, each authenticated and configured, plus Python 3.9+. The Gemini seat uses agy's configured backend. Stdlib only, no pip install. A full run makes ten model calls, so it is slow and not cheap."
---

# Council

One model gives you one answer. It might be excellent, it might be confidently
wrong, and from inside a single conversation you cannot tell which. The council
fixes that by asking five advisors across three different vendors, then making
them grade each other without knowing whose work they are grading.

This is adapted from Andrej Karpathy's LLM Council (fan out, anonymized peer
ranking, tally computed in code) and from the thinking lenses in
`aiwithremy/claude-skills-llm-council`. The difference here: the advisors are
genuinely different models from genuinely different companies, running as local
CLI subprocesses, and they can read the codebase under discussion.

**You are the chairman.** Whichever harness you are, you never hold a seat. The
script runs the seats and writes a packet; your job is to frame the question
going in and write the verdict coming out.

## The roster

| Seat | Lens | Vendor |
|---|---|---|
| `gpt.contrarian` | The Contrarian | GPT via `codex` |
| `gpt.executor` | The Executor | GPT via `codex` |
| `gem.first` | The First Principles Thinker | Gemini via Antigravity `agy` |
| `gem.expansionist` | The Expansionist | Gemini via Antigravity `agy` |
| `cld.outsider` | The Outsider | Claude via `claude` |

Five lenses that deliberately fight each other: Contrarian versus Expansionist
is downside versus upside, First Principles versus Executor is rethink-it-all
versus ship-it-Monday, and the Outsider sits in the middle with no context,
catching what everyone too close to the problem stopped noticing.

Exact models and any supported reasoning levels live in `council.json` and
nowhere else. Leave reasoning unset when the pinned model rejects an effort
flag; the runner omits `--effort` in that case.

## When convening is worth it

Convene when being wrong is expensive and more than one answer is defensible:

- "Should we migrate billing off Postgres, or shard what we have?"
- "Here is my architecture for the ingest pipeline. Where does it break at 100x?"
- "Should I hire a second backend engineer or buy the managed service?"
- "I want to rewrite this service in Go. Talk me out of it."

Do not convene for questions with one right answer, for writing tasks, or for
anything where you already know what to do. Ten frontier model calls can take
minutes and incur real costs. If the user seems to want quick validation rather
than genuine pressure, say what the run will cost and let them choose before you
start.

The council is also blunt by design. Advisors are told not to hedge, so a user
fishing for reassurance will probably not get it. That is the value, but it is
worth setting the expectation.

## Step 1: Frame the question

Everything downstream depends on this, because all five seats see exactly the
same text and nothing else. A vague frame produces five vague answers and a
useless verdict.

Scan quickly for grounding context, no more than a few reads: `CLAUDE.md`,
`AGENTS.md`, or `GEMINI.md` in the project, a `memory/` directory, files the
user pointed at, and the actual code if the question is about code. You are
looking for the two or three facts that turn generic advice into specific
advice: current scale, real constraints, what was already tried.

Then write one neutral prompt containing the decision, the relevant context, the
constraints, and what is at stake if it goes wrong. Do not put your own opinion
in it, and do not tilt the wording toward the answer you suspect is right. You
get to argue in the verdict; the frame has to be clean.

If the ask is too vague to frame, ask exactly one clarifying question, then
proceed with what you have.

Write the frame to a file rather than passing it inline, since it is usually
long and multi-paragraph:

```bash
cat > /tmp/council-question.md <<'EOF'
<the framed question>
EOF
```

## Step 2: Run the council

The runner is `scripts/council.py`, in the same directory as this SKILL.md. Use
the path you just read this file from: that is always correct and needs no
guessing.

Every live run performs a local CLI preflight before reading the question,
creating `.council` artifacts, or invoking any provider. It checks the
configured `codex`, `agy`, and `claude` executables on `PATH`, then checks a
verified `~/.local/bin/<cli>` executable when the non-interactive agent shell
does not inherit a user's interactive `PATH`. The runner invokes the resolved
path, never sources shell startup files, and does not make a model call or
verify provider authentication.

If you need to resolve it in a script instead, prefer the plugin root the
harness exports, and fall back to a direct skills-directory install:

```bash
ROOT="${CLAUDE_PLUGIN_ROOT:-${PLUGIN_ROOT:-}}"
if [ -n "$ROOT" ] && [ -f "$ROOT/skills/council/scripts/council.py" ]; then
  COUNCIL="$ROOT/skills/council"
else
  COUNCIL="$(ls -d ~/.claude/skills/council ~/.agents/skills/council \
    ~/.codex/skills/council 2>/dev/null | head -1)"
fi
python3 "$COUNCIL/scripts/council.py" --question-file /tmp/council-question.md
```

Do not hardcode a plugin cache path. Marketplace installs land under a
versioned directory such as
`~/.claude/plugins/cache/agent-marketplace/ac-council/1.0.0/skills/council`, and that
version changes on every plugin release.

Add `--no-repo` when the question has nothing to do with the current codebase.
That runs every seat from an empty scratch directory so the current working
tree is not their default project context. It does not revoke access to files
outside that directory.

The script prints the path to `council.md` when it finishes. It also writes
`framed.md`, per-seat responses, per-seat reviews, `rankings.json`, and full
provenance under `.council/runs/<timestamp>-<slug>/`.

**Run every council through `scripts/council.py`. Do not invoke provider CLIs
directly, including the retired `gemini` CLI, or substitute another CLI for a
failed seat.** The runner pins each CLI invocation and checks every setting its
structured output reports. It reads Codex model, provider, effort, and sandbox
from the session rollout; checks the Gemini model reported by agy; and checks
Claude's canonical model. Agy's `--mode plan` and `--sandbox` flags are
recorded in argv. Do not combine `--disable-slash-commands` with plan mode:
agy 1.4.2 warns that doing so makes `--mode plan` ineffective. Council prompts
are plain text and do not start with slash commands. `--effort` is included
only when the manifest pins one; Gemini 4 Argon rejects that flag, so its pin is
unset. Effort is asserted only when both pinned and reported. Terminal sandbox
is argv-only because the JSON output does not expose a stable read-only policy
field. CLI preflight confirms executable paths, not provider authentication.
If agy reports an auth or model error, the seat fails and the runner never
swaps in a different CLI. See `references/cli-contracts.md` for the verified
flags and output limits.

## Step 3: Chair the verdict

Read `council.md` and write the verdict directly in chat with these headings:

```
## Council Verdict: {short topic}

### Where the Council Agrees
### Where the Council Clashes
### Blind Spots the Council Caught
### The Recommendation
### The One Thing to Do First
### Leaderboard
```

What each heading is for:

- **Agrees** is the high-confidence signal: points several advisors reached
  independently, before they saw each other's work.
- **Clashes** is where the real information is. Do not smooth these over or
  average them into mush. Present both sides and explain why competent
  reasoners land differently, which usually means naming the assumption they
  disagree about.
- **Blind Spots** is what only surfaced in peer review, when an advisor caught
  something the others all missed. Skip it if peer review genuinely found
  nothing rather than padding it.
- **Recommendation** is a real answer with reasoning. "It depends" is a
  non-answer and wastes the whole run. You may side with a single dissenter
  against the majority when the argument is better; the tally is evidence, not
  a vote you are bound by.
- **The One Thing to Do First** is exactly one concrete action. A list of ten
  next steps is another way of saying you did not decide.
- **Leaderboard** is copied from `council.md`. Do not recompute it. The Borda
  points and mean ranks were calculated in Python from the parsed ballots
  precisely so no model, including you, does the arithmetic.

Keep it scannable, markdown only, in the conversation. Do not generate an HTML
report or extra files; the run directory already holds the full transcript.

## When the run is not clean

If `council.md` contains a **Run Integrity** section, reproduce it above the
verdict. It means seats were lost or ballots could not be parsed, and a verdict
presented as clean over a degraded run is worse than no verdict, because the
user cannot tell how much to trust it.

If the script exits **2**, the run fell below the quorum of three seats. Show
the user the script's stderr verbatim and stop. Do not answer the question
yourself as a substitute, and do not rerun with fewer seats to get past the
check. A two-seat council is not a council, and quietly becoming the fifth
opinion after the council failed is exactly the single-perspective answer the
user was trying to avoid.

## Checking the plumbing without spending anything

Run these from the skill directory (`$COUNCIL` above):

```bash
python3 scripts/council.py --dry-run --question "..."  # exact argv, calls nothing
python3 scripts/council.py --offline-fixture           # anonymize, parse, tally on canned data
python3 -m unittest discover -s scripts/tests -t .     # 109 unit tests
```

Use these when a run misbehaves, before assuming a model is at fault.
