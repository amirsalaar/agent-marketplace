#!/usr/bin/env python3
"""Tier 1 PreToolUse Hook (Edit/Write): Role Scope, Protected Path, Anti-Cheating & Secret Guard."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    allow,
    block,
    detect_protocol,
    extract_tool_call,
    find_active_run,
    find_repo_root,
    load_repo_profile,
    read_hook_event,
    rel_to_repo,
)
from gate_layer1 import (  # noqa: E402
    LINT_SUPPRESSION_PATTERNS,
    SECRET_PATTERNS,
    TEST_SKIP_PATTERNS,
    is_code_file,
)
from profile_loader import match_glob  # noqa: E402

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


READ_ONLY_PHASES = {
    "PLAN",
    "PLANNING",
    "REVIEW",
    "REVIEW_GATE",
    "DEPLOY",
    "DEPLOY_WATCH",
    "LIVE_VERIFY",
    "OBSERVABILITY_BAKE",
}
EXECUTION_PHASES = {"IMPLEMENT", "EXECUTION"}
TEMP_ALLOWED_PHASES = {
    "IMPLEMENT",
    "EXECUTION",
    "VERIFY_PR",
    "LOCAL_QA",
    "PR_CI_WATCH",
    "REVIEW",
    "REVIEW_GATE",
}


def _extract_worktree_task_id(path_str: str | None, repo_root: Path, run_id: str) -> tuple[str | None, str | None]:
    """Return (worktree_task_id, rel_inside_worktree) if path_str sits under .agent/worktrees/<run_id>/<tid>."""
    if not path_str or not run_id:
        return None, None
    wt_root = (repo_root / ".agent" / "worktrees" / run_id).resolve()
    try:
        sub = Path(path_str).resolve().relative_to(wt_root).as_posix()
    except (ValueError, OSError):
        return None, None
    parts = sub.split("/", 1)
    if not parts or not parts[0] or parts[0] == ".":
        return None, None
    return parts[0], (parts[1] if len(parts) == 2 else "")


def _is_temp_scratch_path(raw_path: str, repo_root: Path) -> bool:
    """Return True if raw_path is an OS temp scratch file outside repo_root (e.g., commit/PR message file)."""
    if not raw_path:
        return False
    try:
        resolved = Path(raw_path).resolve()
        repo_resolved = repo_root.resolve()
        try:
            resolved.relative_to(repo_resolved)
            return False
        except ValueError:
            pass
    except OSError:
        return False

    temp_roots = [Path("/tmp"), Path("/private/tmp"), Path("/var/folders"), Path("/private/var/folders")]
    env_tmp = os.environ.get("TMPDIR", "").strip()
    if env_tmp:
        temp_roots.append(Path(env_tmp))

    for root in temp_roots:
        try:
            resolved.relative_to(root.resolve())
            return True
        except (ValueError, OSError):
            continue
    return False


def _extract_target_and_text(tool_input: dict[str, Any]) -> tuple[str, str]:
    file_path = str(
        tool_input.get("file_path")
        or tool_input.get("filePath")
        or tool_input.get("path")
        or tool_input.get("Path")
        or tool_input.get("TargetFile")
        or ""
    ).strip()

    chunks: list[str] = []
    for key in ("content", "Content", "CodeContent", "new_string", "newText", "Replacement", "ReplacementContent"):
        val = tool_input.get(key)
        if isinstance(val, str):
            chunks.append(val)
    for list_key in ("edits", "Edits", "ReplacementChunks"):
        edits = tool_input.get(list_key)
        if isinstance(edits, list):
            for e in edits:
                if isinstance(e, dict):
                    for k in ("new_string", "newText", "Replacement", "ReplacementContent"):
                        if isinstance(e.get(k), str):
                            chunks.append(e[k])
    return file_path, "\n".join(chunks)


def _active_task_scopes(
    run_dir: Path,
    state: dict[str, Any],
    worktree_task_id: str | None = None,
) -> tuple[str, list[str]] | None:
    plan_path = run_dir / "plan.json"
    if not plan_path.is_file():
        return None
    try:
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
    except Exception:
        return None

    task_id = (worktree_task_id or "").strip() or os.environ.get("AUTONOMOUS_SWE_TASK_ID", "").strip()
    if not task_id:
        in_prog = [
            tid
            for tid, info in (state.get("tasks") or {}).items()
            if isinstance(info, dict) and info.get("status") == "IN_PROGRESS"
        ]
        if len(in_prog) == 1:
            task_id = in_prog[0]
        else:
            return None

    for task in plan.get("tasks") or []:
        if task.get("id") == task_id:
            return (task_id, list(task.get("files_in_scope") or []))
    return None


def main() -> int:
    event = read_hook_event()
    protocol = detect_protocol(event)
    tool_name, tool_input, cwd = extract_tool_call(event)

    if tool_name and tool_name not in EDIT_TOOLS:
        return allow(protocol, "PreToolUse")

    raw_path, new_text = _extract_target_and_text(tool_input)
    if not raw_path:
        return allow(protocol, "PreToolUse")

    repo_root = find_repo_root(cwd or raw_path)
    if repo_root is None:
        return allow(protocol, "PreToolUse")

    active = find_active_run(repo_root)
    if active is None:
        return allow(protocol, "PreToolUse")
    run_dir, state = active
    run_id = state.get("run_id", "")
    phase = str(state.get("phase", ""))

    worktree_task_id: str | None = None
    rel_path = rel_to_repo(raw_path, repo_root)
    if rel_path is None:
        wt_tid, wt_sub = _extract_worktree_task_id(raw_path, repo_root, run_id)
        if wt_tid:
            worktree_task_id = wt_tid
            rel_path = wt_sub or raw_path
        else:
            rel_path = raw_path
    elif rel_path.startswith(f".agent/worktrees/{run_id}/"):
        parts = rel_path[len(f".agent/worktrees/{run_id}/"):].split("/", 1)
        if len(parts) == 2:
            worktree_task_id, rel_path = parts[0], parts[1]

    if worktree_task_id is None and cwd:
        wt_tid, _ = _extract_worktree_task_id(cwd, repo_root, run_id)
        if wt_tid:
            worktree_task_id = wt_tid

    is_run_artifact = rel_path.startswith(f".agent/runs/{run_id}/")
    is_temp_scratch = _is_temp_scratch_path(raw_path, repo_root)

    for rule_name, regex in SECRET_PATTERNS:
        if regex.search(new_text):
            return block(
                f"Blocked write to '{rel_path}': detected potential hardcoded secret ({rule_name}).",
                protocol,
            )

    if is_run_artifact:
        return allow(protocol, "PreToolUse")

    if is_temp_scratch and phase in TEMP_ALLOWED_PHASES:
        return allow(protocol, "PreToolUse")

    profile = load_repo_profile(repo_root)
    paths_cfg = profile.get("paths") or {}
    review_policy = profile.get("review_policy") or {}

    if not bool(review_policy.get("allow_protected_path_automerge", False)):
        allow_in_plan = bool(review_policy.get("allow_protected_path_edits_in_plan", False))
        for pat in paths_cfg.get("protected") or []:
            if match_glob(rel_path, pat):
                permitted_by_plan = False
                if allow_in_plan and phase in EXECUTION_PHASES:
                    scoped_plan = _active_task_scopes(run_dir, state, worktree_task_id=worktree_task_id)
                    if scoped_plan is not None:
                        _, plan_scopes = scoped_plan
                        if plan_scopes and any(match_glob(rel_path, sp) for sp in plan_scopes):
                            permitted_by_plan = True
                if not permitted_by_plan:
                    return block(
                        f"Blocked write to protected path '{rel_path}' (matched '{pat}' with "
                        f"allow_protected_path_automerge=false, allow_protected_path_edits_in_plan={str(allow_in_plan).lower()}). "
                        "Either hand off the protected change or enable review_policy.allow_protected_path_edits_in_plan: true "
                        "and include the exact path in the task's files_in_scope (automerge remains blocked).",
                        protocol,
                    )

    if phase in READ_ONLY_PHASES:
        return block(
            f"Blocked source edit to '{rel_path}' during read-only phase '{phase}'. Only .agent/runs/{run_id}/ artifacts may be written.",
            protocol,
        )

    if phase == "DOCS_SYNC":
        allowed_doc_globs = list(paths_cfg.get("docs") or []) + list(paths_cfg.get("diagrams") or [])
        if allowed_doc_globs and not any(match_glob(rel_path, pat) for pat in allowed_doc_globs):
            return block(
                f"Blocked edit to '{rel_path}' during DOCS_SYNC. Allowed paths: {allowed_doc_globs}",
                protocol,
            )

    if phase in EXECUTION_PHASES:
        scoped = _active_task_scopes(run_dir, state, worktree_task_id=worktree_task_id)
        if scoped is not None:
            task_id, scopes = scoped
            if scopes and not any(match_glob(rel_path, pat) for pat in scopes):
                return block(
                    f"Blocked out-of-scope edit to '{rel_path}' for task {task_id} (files_in_scope={scopes}). "
                    "Emit status='BLOCKED_REPLAN' if the plan needs expansion.",
                    protocol,
                )

    if is_code_file(rel_path):
        for rule_name, regex in TEST_SKIP_PATTERNS:
            if regex.search(new_text):
                return block(
                    f"Blocked write to '{rel_path}': test skip/only directive ({rule_name}) violates test-integrity policy.",
                    protocol,
                )

        if bool(review_policy.get("block_lint_suppressions", True)):
            for rule_name, regex in LINT_SUPPRESSION_PATTERNS:
                if regex.search(new_text):
                    return block(
                        f"Blocked write to '{rel_path}': lint/type suppression ({rule_name}) violates Layer 1 policy.",
                        protocol,
                    )

    return allow(protocol, "PreToolUse")


if __name__ == "__main__":
    raise SystemExit(main())
