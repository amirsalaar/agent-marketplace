#!/usr/bin/env python3
"""Shared dual-protocol utilities for autonomous-swe lifecycle hooks.

Supports:
  - Antigravity protojson (camelCase stdin: hookEventName, toolCall.{name,args}, workspacePaths;
    strict protojson stdout: decision="deny"|"allow", injectSteps, overwriteResult; exit 0).
  - Claude Code / Codex / Pi (snake_case stdin: tool_name, tool_input, cwd;
    exit 2 + stderr JSON on block, hookSpecificOutput.additionalContext on stdout).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "autonomous-swe" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from profile_loader import load_profile  # noqa: E402

TERMINAL_PHASES = {"DONE", "COMPLETED", "HALTED", "ROLLED_BACK"}
ANTIGRAVITY_KEYS = {"hookEventName", "toolCall", "conversationId", "workspacePaths"}


def read_hook_event() -> dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        return {}


def detect_protocol(event: dict[str, Any]) -> str:
    if any(k in event for k in ANTIGRAVITY_KEYS):
        return "antigravity"
    return "claude"


def extract_cwd(event: dict[str, Any]) -> str | None:
    cwd = event.get("cwd")
    if isinstance(cwd, str) and cwd.strip():
        return cwd.strip()
    ws = event.get("workspacePaths")
    if isinstance(ws, list) and ws and isinstance(ws[0], str) and ws[0].strip():
        return ws[0].strip()
    return None


def extract_tool_call(event: dict[str, Any]) -> tuple[str, dict[str, Any], str | None]:
    tc = event.get("toolCall")
    if isinstance(tc, dict):
        name = str(tc.get("name") or "").strip().lower()
        args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
        return name, args, extract_cwd(event)
    name = str(event.get("tool_name") or event.get("toolName") or "").strip().lower()
    args = event.get("tool_input") or event.get("toolInput") or {}
    if not isinstance(args, dict):
        args = {}
    return name, args, extract_cwd(event)


def find_repo_root(start_dir: str | Path | None = None) -> Path | None:
    cur = Path(start_dir).resolve() if start_dir else Path.cwd().resolve()
    if cur.is_file():
        cur = cur.parent
    # If inside an autonomous-swe task worktree (<repo>/.agent/worktrees/<run_id>/<tid>/...),
    # resolve to <repo> so .agent/runs/ and state.json are always located on the main repo.
    parts = cur.parts
    for idx in range(len(parts) - 2):
        if parts[idx] == ".agent" and parts[idx + 1] == "worktrees":
            candidate = Path(*parts[:idx]) if idx > 0 else Path("/")
            if (candidate / ".agent").is_dir() or (candidate / ".git").exists():
                return candidate
    for candidate in (cur, *cur.parents):
        if (candidate / ".agent").is_dir() or (candidate / ".git").exists():
            return candidate
    return None


def find_active_run(repo_root: Path) -> tuple[Path, dict[str, Any]] | None:
    runs_dir = repo_root / ".agent" / "runs"
    if not runs_dir.is_dir():
        return None

    env_run_id = os.environ.get("AUTONOMOUS_SWE_RUN_ID", "").strip()
    if env_run_id:
        state_path = runs_dir / env_run_id / "state.json"
        if state_path.is_file():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
                if state.get("phase") not in TERMINAL_PHASES:
                    return (state_path.parent, state)
            except Exception:
                return None
        return None

    candidates: list[tuple[str, Path, dict[str, Any]]] = []
    for state_path in runs_dir.glob("*/state.json"):
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if state.get("phase") not in TERMINAL_PHASES:
            candidates.append((str(state.get("updated_at", "")), state_path.parent, state))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, run_dir, state = candidates[0]
    return (run_dir, state)


def load_repo_profile(repo_root: Path) -> dict[str, Any]:
    profile_path = repo_root / ".agent" / "repo-profile.yaml"
    if profile_path.is_file():
        try:
            return load_profile(profile_path)
        except Exception:
            return {}
    return {}


def git_head_sha(repo_root: Path) -> str | None:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def rel_to_repo(file_path: str | Path, repo_root: Path) -> str | None:
    p = Path(file_path)
    resolved = p.resolve() if p.is_absolute() else (repo_root / p).resolve()
    try:
        return resolved.relative_to(repo_root.resolve()).as_posix()
    except ValueError:
        return None


def allow(protocol: str, event_type: str = "PreToolUse") -> int:
    if protocol == "antigravity":
        if event_type == "PreToolUse":
            print(json.dumps({"decision": "allow"}))
        else:
            print("{}")
    return 0


def block(reason: str, protocol: str = "claude") -> int:
    full_reason = f"[autonomous-swe] {reason}"
    if protocol == "antigravity":
        print(json.dumps({"decision": "deny", "reason": full_reason}))
        return 0
    print(json.dumps({"decision": "block", "reason": full_reason}), file=sys.stderr)
    return 2


def emit_session_context(text: str, protocol: str = "claude") -> int:
    if protocol == "antigravity":
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": text}}]}))
        return 0
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": text,
                }
            }
        )
    )
    return 0


def emit_post_feedback(text: str, protocol: str = "claude", important: bool = False) -> int:
    if protocol == "antigravity":
        # Only overwriteResult when surfacing a validation failure or consensus result
        if important:
            print(json.dumps({"overwriteResult": text}))
        else:
            print("{}")
        return 0
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PostToolUse",
                    "additionalContext": text,
                }
            }
        )
    )
    return 0
