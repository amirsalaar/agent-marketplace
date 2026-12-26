# Headless `claude` CLI Reference

Quick reference for the flags this skill uses to run Claude Code
non-interactively. Source: `claude --help` (Claude Code 2.1.x).

## Invocation Modes

| Mode            | Flag          | Behavior                                           |
| --------------- | ------------- | -------------------------------------------------- |
| Interactive     | (none)        | Opens an interactive session in the terminal       |
| Non-interactive | `-p, --print` | Runs the prompt and exits; required for delegation |

A slash command works as the prompt: `claude -p "/deep-research <question>"`
resolves and runs the `deep-research` workflow, then exits.

## Key Flags for Delegation

| Flag                             | Purpose                                                                                                 |
| -------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `-p, --print`                    | Non-interactive: run the prompt and exit                                                                |
| `--output-format <fmt>`          | `text` (default), `json` (single result object), or `stream-json`                                       |
| `--dangerously-skip-permissions` | Bypass permission prompts so the headless run can search, fetch, and use workflow tools without a human |
| `--model <model>`                | Override the session model                                                                              |
| `--permission-mode <mode>`       | `acceptEdits`, `auto`, `bypassPermissions`, `manual`, `dontAsk`, `plan`                                 |
| `--add-dir <dirs...>`            | Grant tool access to additional directories                                                             |
| `--mcp-config <configs...>`      | Load MCP servers from JSON files or strings                                                             |

For deep research the run needs autonomous web search and fetch, so
`--dangerously-skip-permissions` is used. It launches a fresh top-level Claude
Code process; never launch it from inside Claude Code (see the skill's harness
guard).

## `--output-format json` shape

With `--output-format json`, stdout is a single JSON object. Fields this skill
reads:

| Field            | Meaning                                        |
| ---------------- | ---------------------------------------------- |
| `result`         | The final assistant text — the research report |
| `is_error`       | `true` if the run errored                      |
| `subtype`        | `success` on a clean finish                    |
| `duration_ms`    | Wall-clock duration of the run                 |
| `total_cost_usd` | Cost of the run                                |
| `num_turns`      | Number of turns taken                          |
| `session_id`     | Session identifier, for resuming or debugging  |

Parse `result` for the report. If the output is not valid JSON or `result` is
empty, treat the run as a partial failure.

## Enforcing the time cap

`claude` has no built-in wall-clock cap, so wrap it with the OS `timeout`:

```bash
timeout -k 30 2700 claude -p "$(cat prompt.md)" \
  --dangerously-skip-permissions --output-format json
```

- `2700` = 45-minute SIGTERM.
- `-k 30` = SIGKILL 30 seconds later if it ignores SIGTERM.
- Exit `124` means the SIGTERM fired (timed out); `137` means the SIGKILL fired.

On systems without GNU `timeout`, `gtimeout` (from coreutils, e.g.
`brew install coreutils`) takes the same flags. With neither available, use the
manual background-watchdog fallback in the skill's Execution section.

## Auth

Headless runs reuse the login of the interactive CLI. If a run's output
mentions `auth`, `login`, `401`, or `unauthorized`, run `claude` once
interactively to complete login, then retry the delegation.

## Installation

```bash
npm install -g @anthropic-ai/claude-code
```

Or follow the install instructions at https://docs.claude.com/claude-code.
