#!/usr/bin/env python3
"""Per-vendor CLI invocation and output verification. Stdlib only.

Every command built here is read-only. The flags are not cosmetic: three silent
degradations were observed while designing this skill, and each is defended
against explicitly. See references/cli-contracts.md.
"""

import json
import re

# Stderr substrings that mean the vendor silently ran with weaker settings than
# requested. Each was observed live on 2026-09-03.
DEGRADATION_MARKERS = (
    (
        "Unknown --effort value",
        "--effort flag rejected, vendor fell back to its default effort",
    ),
)

# Stderr and event noise that appears on healthy runs and must not fail a seat.
BENIGN_MARKERS = (
    "clamping SessionEnd hook timeout",
    "Exceeded skills context budget",
    "Both GOOGLE_API_KEY and GEMINI_API_KEY are set",
    "MCP issues detected",
    "Skill conflict detected",
    "is overriding the built-in skill",
)


class VendorError(Exception):
    """Raised when a vendor cannot be invoked or its output cannot be trusted."""


def build_argv(seat, prompt, workdir, last_message_path):
    """Build the read-only invocation for one seat."""
    resolved = seat["resolved"]
    cli = resolved["cli"]
    executable = resolved.get("executable", cli)

    if cli == "codex":
        return {
            "argv": [
                executable,
                "exec",
                "-m",
                resolved["model"],
                "-c",
                'model_reasoning_effort="%s"' % resolved["reasoning"],
                # Model ids are provider-scoped, so the provider is pinned
                # rather than inherited from the user's default.
                "-c",
                'model_provider="%s"' % resolved["provider"],
                "-s",
                "read-only",
                "-C",
                workdir,
                "--skip-git-repo-check",
                "--json",
                "-o",
                last_message_path,
                # Prompt arrives on stdin: council prompts are long enough that
                # argv quoting and length limits become a real risk.
                "-",
            ],
            "stdin": prompt,
            "env": {},
        }

    if cli == "agy":
        argv = [
            executable,
            "-p",
            prompt,
            "--model",
            resolved["model"],
        ]
        if resolved.get("reasoning") is not None:
            argv.extend(["--effort", resolved["reasoning"]])
        argv.extend(
            [
                "--mode",
                "plan",
                "--sandbox",
                "--output-format",
                "json",
            ]
        )
        return {
            "argv": argv,
            "stdin": None,
            "env": {},
            # agy 1.4.2 does not expose --cwd in its local help. Set the process
            # working directory instead so the provider sees the right project.
            "cwd": workdir,
        }

    if cli == "claude":
        return {
            "argv": [
                executable,
                "-p",
                prompt,
                "--model",
                resolved["model"],
                "--effort",
                resolved["reasoning"],
                "--permission-mode",
                "plan",
                "--output-format",
                "json",
            ],
            "stdin": None,
            "env": {},
            "cwd": workdir,
        }

    raise VendorError("unknown cli for seat %s: %s" % (seat["id"], cli))


def _scan_stderr(stderr):
    """Split vendor stderr into fatal degradations and recorded noise."""
    warnings = []
    for marker, explanation in DEGRADATION_MARKERS:
        if marker in stderr:
            warnings.append("DEGRADED: %s" % explanation)
    for marker in BENIGN_MARKERS:
        if marker in stderr:
            warnings.append("noise: %s" % marker)
    return warnings


def parse_codex(stdout, stderr, last_message, rollout_lines):
    """Parse codex --json events plus the session rollout that records the pins."""
    text = last_message
    thread_id = None
    usage = {}
    warnings = _scan_stderr(stderr)

    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            # Codex interleaves plain status lines with JSONL. Record, do not fail.
            warnings.append("noise: unparsed stdout line")
            continue

        kind = event.get("type")
        if kind == "thread.started":
            thread_id = event.get("thread_id")
        elif kind == "turn.completed":
            usage = event.get("usage", {})
        elif kind == "error":
            raise VendorError("codex error: %s" % event.get("message"))
        elif kind == "turn.failed":
            raise VendorError(
                "codex turn failed: %s" % event.get("error", {}).get("message")
            )
        elif kind == "item.completed":
            item = event.get("item", {})
            if item.get("type") == "error":
                # Non-fatal: hook clamping and skills-budget notices land here.
                warnings.append("noise: %s" % item.get("message"))
            elif item.get("type") == "agent_message" and not text:
                text = item.get("text", "")

    reported_model = None
    reported_effort = None
    reported_provider = None
    sandbox = None
    for line in rollout_lines:
        line = line.strip()
        if not line:
            continue
        record = json.loads(line)
        if record.get("type") == "session_meta":
            reported_provider = record.get("payload", {}).get("model_provider")
        elif record.get("type") == "turn_context":
            payload = record.get("payload", {})
            reported_model = payload.get("model")
            reported_effort = payload.get("effort")
            sandbox = payload.get("sandbox_policy", {}).get("type")

    return {
        "text": text,
        "reported_model": reported_model,
        "reported_effort": reported_effort,
        "reported_provider": reported_provider,
        "sandbox": sandbox,
        "usage": usage,
        "warnings": warnings,
        "thread_id": thread_id,
    }


def parse_agy(stdout, stderr):
    """Parse agy's print-mode JSON output and require an explicit model pin."""
    try:
        data = json.loads(stdout)
    except ValueError:
        raise VendorError("agy produced no JSON. stdout tail: %s" % stdout[-500:])

    if not isinstance(data, dict):
        raise VendorError("agy JSON output was not an object")
    if data.get("is_error"):
        raise VendorError("agy reported an error: %s" % data.get("result"))

    text = data.get("result")
    if text is None:
        text = data.get("response")
    if not isinstance(text, str) or not text:
        raise VendorError("agy JSON output did not contain a non-empty result")

    stats = data.get("stats", {})
    models = stats.get("models", {}) if isinstance(stats, dict) else {}
    if not isinstance(models, dict):
        models = {}

    reported_model = data.get("model")
    if isinstance(reported_model, dict):
        reported_model = reported_model.get("id") or reported_model.get("name")
    if not reported_model:
        if models:
            reported_model = next(iter(models))
    if not isinstance(reported_model, str) or not reported_model:
        raise VendorError("agy JSON output did not report the model it ran")

    reported_effort = data.get("effort")
    if isinstance(reported_effort, str):
        reported_effort = reported_effort.lower()

    return {
        "text": text,
        "reported_model": reported_model,
        "reported_effort": reported_effort,
        # The argv enforces terminal containment; this field is not a stable
        # read-only policy identifier across Antigravity CLI versions.
        "sandbox": None,
        "session_id": data.get("session_id"),
        "usage": data.get("usage") if data.get("usage") is not None else models,
        "warnings": _scan_stderr(stderr),
    }


def parse_claude(stdout, stderr):
    """Parse claude -p --output-format json output."""
    try:
        data = json.loads(stdout)
    except ValueError:
        raise VendorError("claude produced no JSON. stdout tail: %s" % stdout[-500:])

    if data.get("is_error"):
        raise VendorError("claude reported an error: %s" % data.get("result"))

    usage_block = data.get("modelUsage", {})
    reported_model = None
    for model_id, detail in usage_block.items():
        reported_model = detail.get("canonicalModel") or model_id
        break

    return {
        "text": data.get("result", ""),
        "reported_model": reported_model,
        # Claude accepts --effort but does not echo it in the JSON result.
        "reported_effort": None,
        "sandbox": None,
        "usage": {
            "total_cost_usd": data.get("total_cost_usd"),
            "models": usage_block,
        },
        "warnings": _scan_stderr(stderr),
    }


def assert_pins(parsed, seat):
    """Fail loudly when a vendor did not honour the manifest pins."""
    resolved = seat["resolved"]

    for warning in parsed.get("warnings", []):
        if warning.startswith("DEGRADED:"):
            raise VendorError("seat %s: %s" % (seat["id"], warning))

    reported_model = parsed.get("reported_model")
    if reported_model is None:
        raise VendorError(
            "seat %s: vendor reported no model, cannot verify the pin" % seat["id"]
        )
    pinned_provider = resolved.get("provider")
    if pinned_provider is not None:
        reported_provider = parsed.get("reported_provider")
        if reported_provider != pinned_provider:
            raise VendorError(
                "seat %s: provider_substituted, pinned %s but ran %s"
                % (seat["id"], pinned_provider, reported_provider)
            )

    pinned = resolved["model"]
    # Providers append dated suffixes: gpt-5.6-terra -> gpt-5.6-terra-2026-07-09.
    if resolved["cli"] == "agy":
        # Antigravity may report a display label such as "Gemini 4 Argon".
        reported_key = re.sub(r"[^a-z0-9]+", "-", reported_model.lower()).strip("-")
        pinned_key = re.sub(r"[^a-z0-9]+", "-", pinned.lower()).strip("-")
        model_matches = reported_key.startswith(pinned_key)
    else:
        model_matches = reported_model.startswith(pinned)
    if not model_matches:
        raise VendorError(
            "seat %s: model_substituted, pinned %s but ran %s"
            % (seat["id"], pinned, reported_model)
        )

    pinned_effort = resolved.get("reasoning")
    reported_effort = parsed.get("reported_effort")
    if (
        pinned_effort is not None
        and reported_effort is not None
        and reported_effort != pinned_effort
    ):
        raise VendorError(
            "seat %s: effort_substituted, pinned %s but ran %s"
            % (seat["id"], pinned_effort, reported_effort)
        )

    sandbox = parsed.get("sandbox")
    if sandbox is not None and sandbox != "read-only":
        raise VendorError(
            "seat %s: sandbox was %s, expected read-only" % (seat["id"], sandbox)
        )
