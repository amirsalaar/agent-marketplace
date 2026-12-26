#!/usr/bin/env python3
"""Tier 2 PostToolUse Hook (Edit/Write): Auto-Validate Plans, Task Results, Reviews & Diagrams."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    SCRIPTS_DIR,
    allow,
    detect_protocol,
    emit_post_feedback,
    extract_tool_call,
    find_active_run,
    find_repo_root,
    load_repo_profile,
    read_hook_event,
    rel_to_repo,
)
from aggregate_reviews import resolve_required_reviewers, validate_review_file  # noqa: E402
from profile_loader import match_glob  # noqa: E402

SHELL_OPERATORS = {";", "&&", "||", "|", "&", ">", ">>", "<", "<<"}


def _parse_safe_argv(command: str) -> tuple[list[str] | None, str | None]:
    if "\n" in command or "\r" in command:
        return None, "shell metacharacters (newline)"
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=True)
        lex.whitespace_split = False
        tokens = list(lex)
    except ValueError as exc:
        return None, f"syntax error: {exc}"
    if any(tok in SHELL_OPERATORS for tok in tokens):
        return None, "shell metacharacters"
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return None, f"syntax error: {exc}"
    return argv, None

EDIT_TOOLS = {
    "edit",
    "write",
    "multiedit",
    "edit_file",
    "write_file",
    "write_to_file",
    "replace_file_content",
    "multi_replace_file_content",
}

TASK_RESULT_RE = re.compile(r"^\.agent/runs/([^/]+)/tasks/(T[0-9]+|FIX-[0-9]+)-result\.json$")
REVIEW_FILE_RE = re.compile(r"^\.agent/runs/([^/]+)/reviews/cycle-([0-9]+)/(core|spec|security|tests|architecture)\.json$")


def _run_py(script_name: str, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / script_name), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def main() -> int:
    event = read_hook_event()
    protocol = detect_protocol(event)
    tool_name, tool_input, cwd = extract_tool_call(event)

    if tool_name and tool_name not in EDIT_TOOLS:
        return allow(protocol, "PostToolUse")

    raw_path = str(
        tool_input.get("file_path")
        or tool_input.get("filePath")
        or tool_input.get("path")
        or tool_input.get("Path")
        or tool_input.get("TargetFile")
        or ""
    ).strip()
    if not raw_path:
        return allow(protocol, "PostToolUse")

    repo_root = find_repo_root(cwd or raw_path)
    if repo_root is None:
        return allow(protocol, "PostToolUse")

    active = find_active_run(repo_root)
    if active is None:
        return allow(protocol, "PostToolUse")
    run_dir, state = active
    run_id = state.get("run_id", "")

    rel_path = rel_to_repo(raw_path, repo_root)
    if rel_path is None:
        return allow(protocol, "PostToolUse")

    # 1. Auto-validate plan.json
    if rel_path == f".agent/runs/{run_id}/plan.json":
        proc = _run_py("orchestrator.py", ["validate-plan", "--run-dir", str(run_dir)])
        if proc.returncode != 0:
            msg = f"[autonomous-swe] Auto-validation FAILED for plan.json:\n{(proc.stderr or proc.stdout).strip()}"
            return emit_post_feedback(msg, protocol, important=True)
        return emit_post_feedback(
            f"[autonomous-swe] plan.json validated and synced to state.json: {proc.stdout.strip()}",
            protocol,
            important=False,
        )

    # 2. Auto-record tasks/T*-result.json
    m_task = TASK_RESULT_RE.match(rel_path)
    if m_task and m_task.group(1) == run_id:
        full_result = repo_root / rel_path
        proc = _run_py("orchestrator.py", ["record-task", "--run-dir", str(run_dir), "--result", str(full_result)])
        if proc.returncode != 0:
            msg = f"[autonomous-swe] Auto-record FAILED for {rel_path}:\n{(proc.stderr or proc.stdout).strip()}"
            return emit_post_feedback(msg, protocol, important=True)
        return emit_post_feedback(
            f"[autonomous-swe] Recorded task result in state.json: {proc.stdout.strip()}",
            protocol,
            important=False,
        )

    # 3. Auto-validate specialist review & auto-aggregate when panel completes
    m_rev = REVIEW_FILE_RE.match(rel_path)
    if m_rev and m_rev.group(1) == run_id:
        cycle = int(m_rev.group(2))
        role = m_rev.group(3)
        cycle_dir = run_dir / "reviews" / f"cycle-{cycle}"
        rev_path = repo_root / rel_path
        head_sha = state.get("head_sha") or ""
        try:
            rev_data = json.loads(rev_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return emit_post_feedback(f"[autonomous-swe] Invalid JSON in {rel_path}: {exc}", protocol, important=True)

        expected_sha = head_sha or str(rev_data.get("head_sha", ""))
        errs = validate_review_file(rev_data, role, expected_sha, cycle)
        if errs:
            return emit_post_feedback(
                f"[autonomous-swe] Reviewer report {role}.json failed validation: {errs}",
                protocol,
                important=True,
            )

        profile = load_repo_profile(repo_root)
        gate_path = cycle_dir / "gate-layer1.json"
        gate_exists = gate_path.is_file()
        protected_touched = False
        if gate_exists:
            try:
                protected_touched = bool(json.loads(gate_path.read_text(encoding="utf-8")).get("protected_paths_touched"))
            except Exception:
                protected_touched = False
        required = resolve_required_reviewers(profile, size=state.get("size"), protected_touched=protected_touched)
        all_present = all((cycle_dir / f"{r}.json").is_file() for r in required)
        profile_path = repo_root / ".agent" / "repo-profile.yaml"

        if gate_exists and all_present and profile_path.is_file() and expected_sha:
            proc = _run_py(
                "aggregate_reviews.py",
                [
                    "--run-dir", str(run_dir),
                    "--cycle", str(cycle),
                    "--head-sha", expected_sha,
                    "--profile", str(profile_path),
                ],
            )
            return emit_post_feedback(
                f"[autonomous-swe] All {len(required)} reviewers completed cycle {cycle}. Auto-aggregation result (exit={proc.returncode}):\n{proc.stdout.strip()}",
                protocol,
                important=True,
            )
        return emit_post_feedback(
            f"[autonomous-swe] Validated reviewer '{role}' report for cycle {cycle} ({rev_data.get('verdict')}).",
            protocol,
            important=False,
        )

    # 4. Auto-validate diagrams when a diagram file is edited
    profile = load_repo_profile(repo_root)
    diagram_globs = (profile.get("paths") or {}).get("diagrams") or []
    validate_cmd = str((profile.get("commands") or {}).get("validate_diagrams") or "").strip()
    if validate_cmd and diagram_globs and any(match_glob(rel_path, pat) for pat in diagram_globs):
        argv, parse_err = _parse_safe_argv(validate_cmd)
        if parse_err:
            return emit_post_feedback(
                f"[autonomous-swe] Skipped unsafe commands.validate_diagrams containing {parse_err}: `{validate_cmd}`",
                protocol,
                important=True,
            )
        if not argv:
            return allow(protocol, "PostToolUse")
        try:
            proc = subprocess.run(
                argv,
                shell=False,
                cwd=str(repo_root),
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError as exc:
            return emit_post_feedback(
                f"[autonomous-swe] Failed to execute commands.validate_diagrams (`{argv[0]}`): {exc}",
                protocol,
                important=True,
            )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout).strip()[:800]
            return emit_post_feedback(
                f"[autonomous-swe] Diagram validation FAILED for '{rel_path}' (`{validate_cmd}` exit={proc.returncode}):\n{err}",
                protocol,
                important=True,
            )
        return emit_post_feedback(
            f"[autonomous-swe] Diagram validation PASSED for '{rel_path}'.",
            protocol,
            important=False,
        )

    return allow(protocol, "PostToolUse")


if __name__ == "__main__":
    raise SystemExit(main())
