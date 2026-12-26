# Council

Runs one hard question through five advisors across three real model vendors,
has them peer-review each other anonymously, tallies the ballots in Python, and
hands the calling agent a packet to chair.

Adapted from two upstreams:

- [karpathy/llm-council](https://github.com/karpathy/llm-council) for the
  methodology: fan out, anonymized peer ranking, tally computed in code.
- [aiwithremy/claude-skills-llm-council](https://github.com/aiwithremy/claude-skills-llm-council)
  for the five thinking lenses and the verdict headings.

The distinction: the advisors here are genuinely different models from different
companies, invoked as local CLI subprocesses, and they can read the codebase
under discussion. Karpathy's version needs a FastAPI server, a React app, and
OpenRouter credits. The remy version runs five lenses on one model, so there is
no cross-vendor signal.

## Roster

| Seat | Lens | Vendor | CLI |
|---|---|---|---|
| `gpt.contrarian` | The Contrarian | GPT | `codex` |
| `gpt.executor` | The Executor | GPT | `codex` |
| `gem.first` | The First Principles Thinker | Gemini | `agy` |
| `gem.expansionist` | The Expansionist | Gemini | `agy` |
| `cld.outsider` | The Outsider | Claude | `claude` |

The chairman is whichever agent invoked the skill, so no seat runs inside the
host and the skill behaves the same under Claude Code, Codex, or Antigravity CLI.

## Prerequisites

`codex`, `agy`, and `claude` on PATH, or as verified executables in
`~/.local/bin`, and authenticated, plus Python 3.9+. The Gemini seat uses agy's
configured backend. Stdlib only, so there is
nothing to install. This fallback covers desktop agents that launch a
non-interactive shell without the user's interactive PATH; the runner invokes
the exact preflighted path rather than sourcing shell startup files.

## Determinism

Models and supported reasoning levels live only in `council.json`; reasoning
may be unset when a model rejects effort flags. Nothing resolves "latest".
The runner reads model, provider, effort, or sandbox metadata where each CLI
reports it; otherwise, it records the exact safety flags it passed and does not
claim the setting was read back. `references/cli-contracts.md` documents each
contract and its limits.

## Running

```bash
python3 scripts/council.py --question-file /tmp/question.md   # repo-aware, read-only
python3 scripts/council.py --question "..." --no-repo         # empty scratch working directory
```

Artifacts land in `.council/runs/<timestamp>-<slug>/`, which is gitignored. Exit
code 2 means the run fell below the three-seat quorum.

A full run is ten model calls: minutes of wall time
and real money.

## Checks that spend nothing

```bash
python3 scripts/council.py --dry-run --question "..."   # inspect commands and working dirs, invokes nothing
python3 scripts/council.py --offline-fixture            # anonymize, parse, tally on canned data
python3 -m unittest discover -s scripts/tests -t .      # unit tests
```

`scripts/checks.sh` runs all three plus read-only and pinned-model assertions.
