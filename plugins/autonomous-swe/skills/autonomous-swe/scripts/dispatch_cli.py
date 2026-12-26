#!/usr/bin/env python3
"""Dedicated headless CLI session runner for autonomous-swe (dispatch.backend = 'cli').

Spawns fresh, isolated CLI sessions (codex, pi, claude, agy, copilot, or custom)
with per-CLI read-only vs. workspace-write sandboxing, live log files under
`.agent/runs/<run-id>/logs/`, OS-level parallel fan-out via ThreadPoolExecutor
(zero LLM tokens spent polling), session-ID capture for optional `--resume`,
and automatic verdict persistence for plan_critic and blind reviewers.

Stdlib-only; zero dependency on Orca or in-process harness subagents.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_STATE_LOCK = threading.Lock()

from aggregate_reviews import resolve_required_reviewers
from config_resolver import (
    cli_binary_for_harness,
    normalize_harness_id,
    resolve_config,
    role_reasoning_effort,
)
from profile_loader import load_profile

SCRIPTS_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = SCRIPTS_DIR.parents[2]
AGENTS_DIR = PLUGIN_ROOT / "agents"

DEFAULT_TIMEOUT_SECONDS = 900
AGY_EFFORT_SUFFIX_RE = re.compile(r"-(?:low|medium|high|xhigh|max)$", re.IGNORECASE)
JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)

DEGRADATION_MARKERS: tuple[tuple[str, str], ...] = (
    ("Unknown --effort value", "--effort flag rejected, CLI fell back to default effort"),
)

ROLE_SPECS: dict[str, dict[str, Any]] = {
    "planner": {
        "config_role": "planner",
        "mode": "read_only",
        "agent_file": "swe-planner.md",
    },
    "plan_critic": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-plan-critic.md",
    },
    "executor": {
        "config_role": "executor",
        "mode": "write",
        "agent_file": "swe-executor.md",
    },
    "reviewer-core": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-reviewer-core.md",
        "reviewer_name": "core",
    },
    "reviewer-tests": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-reviewer-tests.md",
        "reviewer_name": "tests",
    },
    "deploy_verifier": {
        "config_role": "executor",
        "mode": "write",
        "agent_file": "swe-deploy-verifier.md",
    },
    # Legacy 4-role reviewer aliases (transparent support for v1.x repo profiles)
    "reviewer-spec": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-reviewer-core.md",
        "reviewer_name": "spec",
    },
    "reviewer-security": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-reviewer-core.md",
        "reviewer_name": "security",
    },
    "reviewer-arch": {
        "config_role": "reviewer",
        "mode": "read_only",
        "agent_file": "swe-reviewer-core.md",
        "reviewer_name": "architecture",
    },
}


@dataclass
class CliInvocation:
    harness: str
    binary: str
    model: str
    effort: str | None
    mode: str
    argv: list[str]
    cwd: Path
    stdin_text: str | None = None
    last_message_file: Path | None = None
    extra_env: dict[str, str] = field(default_factory=dict)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _strip_frontmatter(md_text: str) -> str:
    if not md_text.startswith("---"):
        return md_text.strip()
    parts = md_text.split("---", 2)
    return parts[2].strip() if len(parts) == 3 else md_text.strip()


def _load_role_instructions(role: str) -> str:
    spec = ROLE_SPECS.get(role)
    if not spec:
        return ""
    agent_path = AGENTS_DIR / spec["agent_file"]
    if not agent_path.is_file():
        return ""
    return _strip_frontmatter(agent_path.read_text(encoding="utf-8"))


def _resolve_role_assignment(
    state: dict[str, Any],
    role: str,
    *,
    explicit_config: str | None = None,
    harness_override: str | None = None,
    model_override: str | None = None,
    effort_override: str | None = None,
) -> tuple[str, str, str | None, str, dict[str, Any]]:
    """Return (harness_id, model, effort, cli_binary, full_config)."""
    spec = ROLE_SPECS[role]
    cfg_role = spec["config_role"]

    repo_root = state.get("repo_root")
    resolved = resolve_config(repo_root=repo_root, explicit_config=explicit_config)
    full_cfg: dict[str, Any] = resolved.get("config") or {}

    role_map = state.get("role_assignments") or (full_cfg.get("roles") or {})
    entry = role_map.get(cfg_role) or {}
    if not entry and cfg_role == "reviewer":
        entry = role_map.get("planner") or {}

    harness = normalize_harness_id(harness_override or str(entry.get("harness") or "codex"))
    model = str(model_override or entry.get("model") or "")
    effort = effort_override if effort_override is not None else role_reasoning_effort(entry)
    binary = cli_binary_for_harness(harness, full_cfg)
    return harness, model, effort, binary, full_cfg


def _should_pass_agy_effort(model: str, effort: str | None) -> bool:
    if not effort:
        return False
    low_m = model.lower()
    # Verified on local agy: Argon rejects --effort; slug suffixes already encode effort
    if "argon" in low_m or AGY_EFFORT_SUFFIX_RE.search(low_m):
        return False
    return True


def build_cli_invocation(
    *,
    harness: str,
    binary: str,
    model: str,
    effort: str | None,
    mode: str,
    prompt: str,
    workdir: Path,
    run_dir: Path,
    job_id: str,
    resume_id: str | None = None,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    extra_env: dict[str, str] | None = None,
) -> CliInvocation:
    """Build exact verified headless CLI argv for each supported harness."""
    logs_dir = run_dir / "logs"
    sessions_dir = run_dir / "sessions"
    logs_dir.mkdir(parents=True, exist_ok=True)
    sessions_dir.mkdir(parents=True, exist_ok=True)

    env = dict(extra_env or {})
    resolved_bin = shutil.which(binary) or binary

    if harness == "codex":
        last_msg = logs_dir / f"{job_id}.last.txt"
        if resume_id:
            argv = [resolved_bin, "exec", "resume", resume_id]
        else:
            argv = [resolved_bin, "exec"]
        if model:
            argv.extend(["-m", model])
        if effort:
            argv.extend(["-c", f'model_reasoning_effort="{effort}"'])
        if not resume_id:
            if mode == "read_only":
                argv.extend(["-s", "read-only"])
            else:
                argv.extend(["-s", "workspace-write", "--add-dir", str(run_dir)])
            argv.extend(["-C", str(workdir), "--skip-git-repo-check"])
        argv.extend(["--json", "-o", str(last_msg), "-"])
        return CliInvocation(
            harness=harness,
            binary=resolved_bin,
            model=model,
            effort=effort,
            mode=mode,
            argv=argv,
            cwd=workdir,
            stdin_text=prompt,
            last_message_file=last_msg,
            extra_env=env,
        )

    if harness == "pi":
        argv = [resolved_bin, "-p"]
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--thinking", effort])
        if mode == "read_only":
            argv.extend(["--tools", "read,grep,find,ls"])
        argv.extend(["--mode", "json", "--session-dir", str(sessions_dir)])
        if resume_id:
            argv.extend(["--session", resume_id])
        if len(prompt) > 12000:
            pfile = logs_dir / f"{job_id}.prompt.md"
            pfile.write_text(prompt, encoding="utf-8")
            argv.extend([f"@{pfile}", "Execute the instructions in the attached prompt file strictly."])
        else:
            argv.append(prompt)
        return CliInvocation(
            harness=harness,
            binary=resolved_bin,
            model=model,
            effort=effort,
            mode=mode,
            argv=argv,
            cwd=workdir,
            stdin_text=None,
            extra_env=env,
        )

    if harness == "claude":
        argv = [resolved_bin, "-p"]
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--effort", effort])
        perm_mode = "plan" if mode == "read_only" else "auto"
        argv.extend(["--permission-mode", perm_mode, "--output-format", "json"])
        if resume_id:
            argv.extend(["--resume", resume_id])
        stdin_text: str | None = None
        if len(prompt) > 12000:
            stdin_text = prompt
        else:
            argv.append(prompt)
        return CliInvocation(
            harness=harness,
            binary=resolved_bin,
            model=model,
            effort=effort,
            mode=mode,
            argv=argv,
            cwd=workdir,
            stdin_text=stdin_text,
            extra_env=env,
        )

    if harness == "antigravity":
        # Verified: set cwd via Popen (no --cwd flag), never pass --disable-slash-commands with --mode plan
        argv = [resolved_bin, "-p", prompt]
        if model:
            argv.extend(["--model", model])
        if _should_pass_agy_effort(model, effort):
            argv.extend(["--effort", str(effort)])
        agy_mode = "plan" if mode == "read_only" else "auto"
        argv.extend(["--mode", agy_mode, "--sandbox", "--output-format", "json"])
        if timeout_seconds > 0:
            argv.extend(["--print-timeout", f"{timeout_seconds}s"])
        if resume_id:
            argv.extend(["--resume", resume_id])
        return CliInvocation(
            harness=harness,
            binary=resolved_bin,
            model=model,
            effort=effort,
            mode=mode,
            argv=argv,
            cwd=workdir,
            stdin_text=None,
            extra_env=env,
        )

    if harness == "copilot":
        argv = [resolved_bin, "-p", prompt]
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--reasoning-effort", effort])
        if mode == "read_only":
            argv.extend(["--deny-tool", "write", "--deny-tool", "shell"])
        else:
            argv.extend(["--trust-folder", "--allow-all-tools"])
        argv.extend(["--output-format", "json"])
        if resume_id:
            argv.append(f"--resume={resume_id}")
        return CliInvocation(
            harness=harness,
            binary=resolved_bin,
            model=model,
            effort=effort,
            mode=mode,
            argv=argv,
            cwd=workdir,
            stdin_text=None,
            extra_env=env,
        )

    # Generic fallback (opencode, cursor, hermes, custom)
    argv = [resolved_bin, "-p", prompt]
    if model:
        argv.extend(["--model", model])
    return CliInvocation(
        harness=harness,
        binary=resolved_bin,
        model=model,
        effort=effort,
        mode=mode,
        argv=argv,
        cwd=workdir,
        stdin_text=None,
        extra_env=env,
    )


def _scan_stderr_warnings(stderr: str) -> list[str]:
    warnings: list[str] = []
    for marker, explanation in DEGRADATION_MARKERS:
        if marker in stderr:
            warnings.append(f"DEGRADED: {explanation}")
    return warnings


def parse_cli_output(
    harness: str,
    stdout: str,
    stderr: str,
    *,
    last_message_file: Path | None = None,
) -> dict[str, Any]:
    """Extract normalized {text, session_id, reported_model, usage, warnings} per CLI."""
    warnings = _scan_stderr_warnings(stderr)
    text = ""
    session_id: str | None = None
    reported_model: str | None = None
    usage: dict[str, Any] = {}

    if last_message_file and last_message_file.is_file():
        try:
            text = last_message_file.read_text(encoding="utf-8").strip()
        except OSError:
            pass

    if harness == "codex":
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            kind = ev.get("type")
            if kind == "thread.started":
                session_id = ev.get("thread_id") or session_id
            elif kind == "turn.completed":
                usage = ev.get("usage") or usage
            elif kind == "item.completed":
                item = ev.get("item") or {}
                if item.get("type") == "agent_message" and not text:
                    text = str(item.get("text") or "").strip()
        if not text:
            text = stdout.strip()
        return {
            "text": text,
            "session_id": session_id,
            "reported_model": reported_model,
            "usage": usage,
            "warnings": warnings,
        }

    if harness in ("claude", "antigravity"):
        try:
            data = json.loads(stdout.strip())
        except ValueError:
            data = None
        if isinstance(data, dict):
            raw_res = data.get("result")
            if raw_res is None:
                raw_res = data.get("response")
            text = str(raw_res or "").strip()
            session_id = data.get("session_id") or data.get("conversation_id")
            model_usage = data.get("modelUsage")
            if isinstance(model_usage, dict) and model_usage:
                first_k, first_v = next(iter(model_usage.items()))
                reported_model = (first_v.get("canonicalModel") if isinstance(first_v, dict) else None) or first_k
                usage = {"total_cost_usd": data.get("total_cost_usd"), "models": model_usage}
            else:
                rm = data.get("model")
                if isinstance(rm, dict):
                    reported_model = rm.get("id") or rm.get("name")
                elif isinstance(rm, str):
                    reported_model = rm
                stats = data.get("stats")
                if isinstance(stats, dict):
                    models = stats.get("models")
                    if not reported_model and isinstance(models, dict) and models:
                        reported_model = next(iter(models))
                    usage = data.get("usage") or stats
                elif isinstance(data.get("usage"), dict):
                    usage = data["usage"]
        else:
            text = stdout.strip()
        return {
            "text": text,
            "session_id": session_id,
            "reported_model": reported_model,
            "usage": usage,
            "warnings": warnings,
        }

    if harness in ("pi", "copilot"):
        last_assistant_text = ""
        for line in stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("session_id") and not session_id:
                session_id = str(ev["session_id"])
            if ev.get("sessionId") and not session_id:
                session_id = str(ev["sessionId"])
            if ev.get("type") == "session" and ev.get("id"):
                session_id = str(ev["id"])
            if ev.get("model") and isinstance(ev.get("model"), str):
                reported_model = ev["model"]
            # Pi message_end / assistant message extraction
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else None
            if msg and msg.get("role") == "assistant":
                if isinstance(msg.get("model"), str):
                    reported_model = msg["model"]
                if isinstance(msg.get("usage"), dict):
                    usage = msg["usage"]
                content = msg.get("content")
                if isinstance(content, str) and content.strip():
                    last_assistant_text = content.strip()
                elif isinstance(content, list):
                    chunks = [
                        str(c.get("text") or "")
                        for c in content
                        if isinstance(c, dict) and c.get("type") == "text"
                    ]
                    joined = "\n".join(c for c in chunks if c).strip()
                    if joined:
                        last_assistant_text = joined
            # Generic final result payload
            for k in ("result", "response", "text", "content"):
                val = ev.get(k)
                if isinstance(val, str) and val.strip() and ev.get("type") in (None, "result", "assistant.message", "final"):
                    last_assistant_text = val.strip()
        text = last_assistant_text or stdout.strip()
        return {
            "text": text,
            "session_id": session_id,
            "reported_model": reported_model,
            "usage": usage,
            "warnings": warnings,
        }

    return {
        "text": stdout.strip(),
        "session_id": None,
        "reported_model": None,
        "usage": {},
        "warnings": warnings,
    }


def extract_json_object(text: str) -> dict[str, Any] | None:
    """Extract a JSON object from raw assistant text (plain JSON, fenced block, or inline)."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass

    for m in JSON_FENCE_RE.finditer(stripped):
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue

    # Last-resort balanced brace scan from the last '{' backwards / first '{' forwards
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(stripped[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            pass
    return None


def _compose_prompt(
    *,
    role: str,
    run_dir: Path,
    state: dict[str, Any],
    task_id: str | None = None,
    cycle: int | None = None,
    head_sha: str | None = None,
    explicit_prompt: str | None = None,
    prompt_file: Path | None = None,
) -> str:
    if prompt_file and prompt_file.is_file():
        return prompt_file.read_text(encoding="utf-8")
    if explicit_prompt:
        return explicit_prompt

    role_instructions = _load_role_instructions(role)
    run_id = state.get("run_id", "")
    base_branch = state.get("base_branch", "main")
    sha = head_sha or state.get("head_sha") or "HEAD"

    if role == "executor":
        brief_path = run_dir / "tasks" / f"{task_id}-brief.md" if task_id else None
        brief_text = brief_path.read_text(encoding="utf-8") if (brief_path and brief_path.is_file()) else ""
        parts = [
            role_instructions,
            "",
            f"Run ID: `{run_id}` | Task ID: `{task_id or 'UNKNOWN'}` | Run Dir: `{run_dir}`",
        ]
        if brief_text:
            parts.extend(["", brief_text])
        else:
            parts.append(f"Read `{run_dir}/design.md` and `{run_dir}/plan.json` for task `{task_id}`.")
        return "\n".join(parts).strip()

    if role == "plan_critic":
        return "\n".join(
            [
                role_instructions,
                "",
                f"Audit `.agent/runs/{run_id}/intake.json`, `.agent/runs/{run_id}/design.md`, "
                f"`.agent/runs/{run_id}/plan.json`, `.agent/runs/{run_id}/state.json`, and `.agent/repo-profile.yaml`.",
                "Return ONLY compact single-line JSON (< 950 chars) with keys `verdict` and `issues`.",
            ]
        ).strip()

    if role.startswith("reviewer-"):
        rev_name = ROLE_SPECS[role]["reviewer_name"]
        c_num = cycle or 1
        return "\n".join(
            [
                role_instructions,
                "",
                f"Review cycle `{c_num}` for run `{run_id}` on exact `head_sha`: `{sha}` against base `{base_branch}`.",
                f"Inspect `.agent/runs/{run_id}/design.md` and the changes in `{base_branch}...{sha}`, and audit strictly as reviewer `\"{rev_name}\"`.",
                f"Return ONLY compact single-line JSON (< 950 chars) matching `schemas/review.schema.json` with `head_sha: \"{sha}\"`, `cycle: {c_num}`, `reviewer: \"{rev_name}\"`, `model`, `verdict`, `summary`, and `findings`.",
            ]
        ).strip()

    return "\n".join(
        [
            role_instructions,
            "",
            f"Run ID: `{run_id}` | Run Dir: `{run_dir}` | Role: `{role}`.",
        ]
    ).strip()


def _auto_persist_result(
    *,
    role: str,
    run_dir: Path,
    parsed: dict[str, Any],
    cycle: int | None,
    head_sha: str | None,
    model: str,
) -> dict[str, Any]:
    """Auto-save read-only critic/reviewer JSON verdicts to disk."""
    extracted = extract_json_object(parsed.get("text") or "")
    if extracted is None:
        return {"saved": False, "error": "Could not extract valid JSON object from CLI response"}

    if role == "plan_critic":
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS_DIR / "orchestrator.py"), "record-plan-critique", "--run-dir", str(run_dir), "--stdin"],
            input=json.dumps(extracted),
            capture_output=True,
            text=True,
            check=False,
        )
        return {
            "saved": proc.returncode in (0, 3),
            "orchestrator_exit": proc.returncode,
            "path": str(run_dir / "plan-critique.json"),
            "stdout": proc.stdout.strip(),
            "stderr": proc.stderr.strip(),
        }

    if role.startswith("reviewer-"):
        rev_name = ROLE_SPECS[role]["reviewer_name"]
        c_num = cycle or 1
        out_path = run_dir / "reviews" / f"cycle-{c_num}" / f"{rev_name}.json"
        extracted.setdefault("reviewer", rev_name)
        extracted.setdefault("cycle", c_num)
        if head_sha:
            extracted.setdefault("head_sha", head_sha)
        if not extracted.get("model"):
            extracted["model"] = parsed.get("reported_model") or model or "unknown"
        extracted.setdefault("findings", [])
        extracted.setdefault("summary", "")
        _write_json(out_path, extracted)
        return {"saved": True, "path": str(out_path), "verdict": extracted.get("verdict")}

    return {"saved": False}


def execute_single_job(
    *,
    run_dir: Path,
    role: str,
    task_id: str | None = None,
    cycle: int | None = None,
    head_sha: str | None = None,
    prompt: str | None = None,
    prompt_file: Path | None = None,
    workdir: Path | None = None,
    resume_id: str | None = None,
    timeout_seconds: int | None = None,
    auto_record: bool = True,
    dry_run: bool = False,
    explicit_config: str | None = None,
    harness_override: str | None = None,
    model_override: str | None = None,
    effort_override: str | None = None,
    job_id: str | None = None,
) -> dict[str, Any]:
    if role not in ROLE_SPECS:
        return {"ok": False, "role": role, "error": f"Unknown role {role!r}; allowed: {sorted(ROLE_SPECS)}"}

    state_path = run_dir / "state.json"
    state = _read_json(state_path)
    run_id = str(state["run_id"])
    repo_root = Path(state["repo_root"]).resolve()

    harness, model, effort, binary, full_cfg = _resolve_role_assignment(
        state,
        role,
        explicit_config=explicit_config,
        harness_override=harness_override,
        model_override=model_override,
        effort_override=effort_override,
    )
    mode = ROLE_SPECS[role]["mode"]
    effective_timeout = int(
        timeout_seconds
        if timeout_seconds is not None
        else ((full_cfg.get("dispatch") or {}).get("timeout_seconds") or DEFAULT_TIMEOUT_SECONDS)
    )

    resolved_resume_id = resume_id
    if resolved_resume_id == "auto":
        t_entry = (state.get("tasks") or {}).get(task_id) if task_id else None
        resolved_resume_id = (t_entry.get("session_id") if isinstance(t_entry, dict) else None) or None

    if workdir is None:
        if task_id and isinstance((state.get("tasks") or {}).get(task_id), dict):
            wt = state["tasks"][task_id].get("worktree_path")
            workdir = Path(wt).resolve() if wt else repo_root
        else:
            workdir = repo_root
    else:
        workdir = workdir.resolve()

    resolved_job_id = job_id or (
        f"{role}-{task_id}" if task_id else (f"{role}-c{cycle}" if cycle else role)
    )
    resolved_job_id = re.sub(r"[^a-zA-Z0-9._-]+", "-", resolved_job_id)

    final_prompt = _compose_prompt(
        role=role,
        run_dir=run_dir,
        state=state,
        task_id=task_id,
        cycle=cycle,
        head_sha=head_sha,
        explicit_prompt=prompt,
        prompt_file=prompt_file,
    )

    extra_env = {
        "AUTONOMOUS_SWE_RUN_ID": run_id,
        "AUTONOMOUS_SWE_DISPATCH_BACKEND": "cli",
    }
    if task_id:
        extra_env["AUTONOMOUS_SWE_TASK_ID"] = task_id

    inv = build_cli_invocation(
        harness=harness,
        binary=binary,
        model=model,
        effort=effort,
        mode=mode,
        prompt=final_prompt,
        workdir=workdir,
        run_dir=run_dir,
        job_id=resolved_job_id,
        resume_id=resolved_resume_id,
        timeout_seconds=effective_timeout,
        extra_env=extra_env,
    )

    log_path = run_dir / "logs" / f"{resolved_job_id}.log"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "job_id": resolved_job_id,
            "role": role,
            "task_id": task_id,
            "harness": inv.harness,
            "binary": inv.binary,
            "model": inv.model,
            "effort": inv.effort,
            "mode": inv.mode,
            "cwd": str(inv.cwd),
            "argv": inv.argv,
            "log_path": str(log_path),
        }

    proc_env = os.environ.copy()
    proc_env.update(inv.extra_env)

    started = time.monotonic()
    timed_out = False
    stdout_text = ""
    stderr_text = ""
    exit_code = 1

    try:
        proc = subprocess.run(
            inv.argv,
            input=inv.stdin_text,
            cwd=str(inv.cwd),
            env=proc_env,
            capture_output=True,
            text=True,
            timeout=effective_timeout,
            check=False,
        )
        stdout_text = proc.stdout or ""
        stderr_text = proc.stderr or ""
        exit_code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout_text = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        stderr_text = ((exc.stderr or "") if isinstance(exc.stderr, str) else "") + f"\n[dispatch_cli] Timed out after {effective_timeout}s"
        exit_code = 124
    except OSError as exc:
        stderr_text = f"[dispatch_cli] Failed to launch {inv.binary!r}: {exc}"
        exit_code = 127

    duration_s = round(time.monotonic() - started, 2)

    # Persist full raw log for human observability / debugging
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        f"# dispatch_cli job={resolved_job_id} role={role} harness={inv.harness} model={inv.model} mode={inv.mode}\n"
        f"# cwd={inv.cwd} exit_code={exit_code} duration_s={duration_s}\n\n"
        f"=== STDOUT ===\n{stdout_text}\n\n=== STDERR ===\n{stderr_text}\n",
        encoding="utf-8",
    )

    parsed = parse_cli_output(
        inv.harness,
        stdout_text,
        stderr_text,
        last_message_file=inv.last_message_file,
    )

    # Persist session_id on task entry if captured (enables optional --resume on fix loops)
    if task_id and parsed.get("session_id"):
        with _STATE_LOCK:
            try:
                fresh_state = _read_json(state_path)
                t_entry = (fresh_state.get("tasks") or {}).get(task_id)
                if isinstance(t_entry, dict):
                    t_entry["session_id"] = parsed["session_id"]
                    _write_json(state_path, fresh_state)
            except Exception:
                pass

    auto_saved: dict[str, Any] | None = None
    if auto_record and exit_code == 0 and (role == "plan_critic" or role.startswith("reviewer-")):
        auto_saved = _auto_persist_result(
            role=role,
            run_dir=run_dir,
            parsed=parsed,
            cycle=cycle,
            head_sha=head_sha or state.get("head_sha"),
            model=inv.model,
        )

    ok = exit_code == 0 and not timed_out
    if auto_saved is not None and not auto_saved.get("saved"):
        ok = False

    return {
        "ok": ok,
        "job_id": resolved_job_id,
        "role": role,
        "task_id": task_id,
        "harness": inv.harness,
        "model": inv.model,
        "reported_model": parsed.get("reported_model"),
        "effort": inv.effort,
        "mode": inv.mode,
        "exit_code": exit_code,
        "timed_out": timed_out,
        "duration_seconds": duration_s,
        "session_id": parsed.get("session_id"),
        "log_path": str(log_path),
        "usage": parsed.get("usage") or {},
        "warnings": parsed.get("warnings") or [],
        "auto_saved": auto_saved,
        "text_preview": (parsed.get("text") or "")[:600],
    }


def cmd_run(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    res = execute_single_job(
        run_dir=run_dir,
        role=args.role,
        task_id=args.task_id,
        cycle=args.cycle,
        head_sha=args.head_sha,
        prompt=args.prompt,
        prompt_file=Path(args.prompt_file).resolve() if args.prompt_file else None,
        workdir=Path(args.workdir).resolve() if args.workdir else None,
        resume_id=args.resume,
        timeout_seconds=args.timeout,
        auto_record=not args.no_auto_record,
        dry_run=args.dry_run,
        explicit_config=args.config,
        harness_override=args.harness,
        model_override=args.model,
        effort_override=args.effort,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("ok") else 1


def cmd_batch(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    jobs_spec = json.loads(Path(args.jobs_file).read_text(encoding="utf-8"))
    if not isinstance(jobs_spec, list) or not jobs_spec:
        print(json.dumps({"ok": False, "error": "jobs-file must contain a non-empty JSON array"}, indent=2), file=sys.stderr)
        return 1

    max_workers = max(1, min(int(args.max_workers), len(jobs_spec)))
    results: list[dict[str, Any]] = []

    def _run_one(item: dict[str, Any]) -> dict[str, Any]:
        return execute_single_job(
            run_dir=run_dir,
            role=str(item["role"]),
            task_id=item.get("task_id"),
            cycle=item.get("cycle"),
            head_sha=item.get("head_sha"),
            prompt=item.get("prompt"),
            prompt_file=Path(item["prompt_file"]).resolve() if item.get("prompt_file") else None,
            workdir=Path(item["workdir"]).resolve() if item.get("workdir") else None,
            resume_id=item.get("resume"),
            timeout_seconds=int(item["timeout"]) if item.get("timeout") is not None else args.timeout,
            auto_record=bool(item.get("auto_record", True)),
            dry_run=args.dry_run,
            explicit_config=args.config,
            harness_override=item.get("harness"),
            model_override=item.get("model"),
            effort_override=item.get("effort"),
            job_id=item.get("job_id"),
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_run_one, item) for item in jobs_spec]
        for fut in futures:
            results.append(fut.result())

    all_ok = all(r.get("ok") for r in results)
    print(json.dumps({"ok": all_ok, "count": len(results), "results": results}, indent=2))
    return 0 if all_ok else 1


def cmd_review_panel(args: argparse.Namespace) -> int:
    """Resolve required blind reviewers and run them in parallel as dedicated read-only CLI sessions."""
    run_dir = Path(args.run_dir).resolve()
    state = _read_json(run_dir / "state.json")
    repo_root = Path(state["repo_root"]).resolve()
    profile_path = Path(args.profile).resolve() if args.profile else (repo_root / ".agent" / "repo-profile.yaml")
    profile = load_profile(profile_path) if profile_path.is_file() else {}

    cycle = int(args.cycle)
    head_sha = args.head_sha or state.get("head_sha") or ""
    gate_path = run_dir / "reviews" / f"cycle-{cycle}" / "gate-layer1.json"
    protected_touched = False
    if gate_path.is_file():
        try:
            protected_touched = bool(_read_json(gate_path).get("protected_paths_touched"))
        except Exception:
            protected_touched = False

    required = resolve_required_reviewers(
        profile,
        size=args.size or state.get("size"),
        protected_touched=protected_touched,
    )
    role_map = {
        "core": "reviewer-core",
        "tests": "reviewer-tests",
        "spec": "reviewer-spec",
        "security": "reviewer-security",
        "architecture": "reviewer-arch",
    }

    jobs = [
        {
            "role": role_map.get(r, "reviewer-core"),
            "cycle": cycle,
            "head_sha": head_sha,
            "job_id": f"review-c{cycle}-{r}",
        }
        for r in required
    ]

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
        futures = [
            pool.submit(
                execute_single_job,
                run_dir=run_dir,
                role=j["role"],
                cycle=j["cycle"],
                head_sha=j["head_sha"],
                timeout_seconds=args.timeout,
                auto_record=True,
                dry_run=args.dry_run,
                explicit_config=args.config,
                job_id=j["job_id"],
            )
            for j in jobs
        ]
        for fut in futures:
            results.append(fut.result())

    all_ok = all(r.get("ok") for r in results)
    print(
        json.dumps(
            {
                "ok": all_ok,
                "cycle": cycle,
                "head_sha": head_sha,
                "required_reviewers": required,
                "results": results,
                "next": (
                    {
                        "action": "AGGREGATE_REVIEWS",
                        "command": (
                            f"python3 {SCRIPTS_DIR / 'aggregate_reviews.py'} "
                            f"--run-dir {run_dir} --cycle {cycle} --head-sha {head_sha} --profile {profile_path}"
                        ),
                    }
                    if all_ok
                    else {"action": "INSPECT_REVIEWER_LOGS", "hint": "One or more reviewer CLI sessions failed; inspect log_path."}
                ),
            },
            indent=2,
        )
    )
    return 0 if all_ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="autonomous-swe dedicated CLI session dispatcher")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run a single dedicated CLI worker session")
    p_run.add_argument("--run-dir", required=True)
    p_run.add_argument("--role", required=True, choices=sorted(ROLE_SPECS.keys()))
    p_run.add_argument("--task-id", default=None)
    p_run.add_argument("--cycle", type=int, default=None)
    p_run.add_argument("--head-sha", default=None)
    p_run.add_argument("--prompt", default=None)
    p_run.add_argument("--prompt-file", default=None)
    p_run.add_argument("--workdir", "--cwd", dest="workdir", default=None)
    p_run.add_argument("--resume", nargs="?", const="auto", default=None)
    p_run.add_argument("--timeout", type=int, default=None)
    p_run.add_argument("--no-auto-record", action="store_true")
    p_run.add_argument("--config", default=None)
    p_run.add_argument("--harness", default=None)
    p_run.add_argument("--model", default=None)
    p_run.add_argument("--effort", default=None)
    p_run.add_argument("--dry-run", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_batch = sub.add_parser("batch", help="Run multiple dedicated CLI worker sessions in parallel")
    p_batch.add_argument("--run-dir", required=True)
    p_batch.add_argument("--jobs-file", required=True)
    p_batch.add_argument("--max-workers", type=int, default=4)
    p_batch.add_argument("--timeout", type=int, default=None)
    p_batch.add_argument("--config", default=None)
    p_batch.add_argument("--dry-run", action="store_true")
    p_batch.set_defaults(func=cmd_batch)

    p_rev = sub.add_parser("review-panel", help="Dispatch required blind reviewers in parallel via dedicated CLI sessions")
    p_rev.add_argument("--run-dir", required=True)
    p_rev.add_argument("--cycle", type=int, required=True)
    p_rev.add_argument("--head-sha", required=True)
    p_rev.add_argument("--profile", default=None)
    p_rev.add_argument("--size", choices=["S", "M", "L"], default=None)
    p_rev.add_argument("--timeout", type=int, default=None)
    p_rev.add_argument("--config", default=None)
    p_rev.add_argument("--dry-run", action="store_true")
    p_rev.set_defaults(func=cmd_review_panel)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
