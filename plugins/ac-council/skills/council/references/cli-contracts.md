# CLI contracts

This file records how the runner invokes each CLI and which settings it can
verify. Read it before changing flags in the council runner.

## Invocations

| Seat provider | Invocation | Prompt input | Output | Assertion source |
|---|---|---|---|---|
| GPT | codex exec -m MODEL -c model_reasoning_effort=EFFORT -c model_provider=PROVIDER -s read-only -C DIR --skip-git-repo-check --json -o FILE - | stdin via - | FILE holds final message; --json emits JSONL; turn.completed.usage holds tokens | session rollout model, effort, sandbox policy, and provider |
| Gemini | agy -p PROMPT --model MODEL [--effort EFFORT] --mode plan --sandbox --output-format json (process cwd=DIR) | -p argument | one JSON object with result or response, model or stats.models, session_id, and usage when available | top-level model or stats.models key, normalized for display labels |
| Claude | claude -p PROMPT --model MODEL --effort EFFORT --output-format json --permission-mode plan (process cwd=DIR) | -p argument | result, modelUsage, usage, total_cost_usd, is_error, permission_denials | modelUsage canonicalModel |

The Antigravity CLI documentation shows print-mode prompts passed with -p and
uses --cwd in its best-practices example. The installed agy 1.4.2 help and
binary do not expose --cwd, so this runner sets the subprocess working directory
to DIR instead. --sandbox enables terminal containment and --mode plan selects
planning mode. Agy 1.4.2 warns that --disable-slash-commands makes --mode plan
ineffective, so the runner leaves that flag out; council prompts are plain text
and do not start with slash commands. Never add the
--dangerously-skip-permissions flag.
Gemini 4 Argon rejects --effort during model validation. Its manifest reasoning
pin is null, and the runner omits that flag for the pinned model.

The agy parser requires a non-empty result or response and a reported model. It
accepts model display labels such as Gemini 4 Argon and normalizes them before
checking the pinned id. Missing result or model fails the seat. Usage comes
from top-level usage, or stats.models when usage is absent. Effort is asserted
only when both configured in the manifest and reported by agy; sandbox is
recorded from argv because the JSON does not expose a stable read-only policy
field. The fixture covers these parser shapes; live model output remains
unverified.

Codex runs without --ephemeral because its session rollout records model,
effort, provider, and sandbox policy. The runner reads thread_id from the
thread.started event and finds
~/.codex/sessions/**/rollout-*<thread_id>*.jsonl.

The Codex prompt goes over stdin rather than argv because council prompts can
contain several hundred words, newlines, and quotes.

## Reasoning and sandbox assertions

| Provider | Applied by | What the runner can verify |
|---|---|---|
| GPT | -c model_reasoning_effort=xhigh and -s read-only | Yes, session rollout contains effort and sandbox |
| Gemini via agy | --mode plan and --sandbox; --effort only for models that support it | Model is asserted from JSON. Effort is checked only when pinned and returned; sandbox is argv-only because JSON has no stable read-only policy field |
| Claude | --effort high and --permission-mode plan | Canonical model is asserted; effort and permission mode are not echoed in the JSON result |

Agy effort values are lowercase: low, medium, high, xhigh, or max, but support
is model-specific. The runner passes the manifest pin only when one is set.
Gemini 4 Argon rejects --effort, so keep its reasoning pin null. Its terminal
sandbox is enforced through argv and is not claimed as read back from JSON.

## Model pin details

gemini-4-argon remains the Gemini model pin. Antigravity CLI accepts a model
selection with --model. Model availability depends on the configured backend.
The runner does not modify provider settings or credentials. CLI preflight
checks executable paths, not authentication; provider errors fail the seat and
flow through quorum handling.

Codex effort is layered with -c model_reasoning_effort= on top of the user's
~/.codex/config.toml rather than via --ignore-user-config. Codex provider is
pinned with -c model_provider= and asserted against session_meta.model_provider
in the rollout. Model ids are provider-scoped: 9router serves
gh/gpt-5.6-terra, while bare gpt-5.6-terra returns 404 No active credentials
for provider: openai.

## Gotchas the runner handles

1. Codex rejects minimal effort on gpt-5.6-terra. Valid values are none, low,
   medium, high, xhigh, and max; council manifest validation catches
   unsupported values before spending tokens.
2. Codex can emit non-fatal item.completed error events for hook timeout
   clamping or skills-budget notices. Only top-level error or turn.failed
   events fail the seat.
3. Agy uses separate print, planning, and sandbox controls. Keep --mode plan
   and --sandbox. Do not combine --disable-slash-commands with plan mode; Agy
   warns that plan mode becomes ineffective. Add --effort only for models
   that support it. Set the process working directory instead of passing
   --cwd with the installed 1.4.2 CLI.
4. Agy authentication comes from user configuration. A Gemini modelProvider
   needs GEMINI_API_KEY; the CLI also documents an ADC setup. Preflight does
   not test credentials. Do not switch providers or fall back to another CLI
   after an authentication error.
5. Seats inherit some user-level tools and context. Keep the prompt frame
   neutral and record provider warnings.
6. Claude accepts an invalid --effort with a warning and uses its default.
   The runner treats Unknown --effort value on stderr as a seat failure.

Official Antigravity CLI references:
- https://antigravity.google/docs/cli/best-practices
- https://antigravity.google/docs/cli/reference
- https://antigravity.google/docs/cli/features
