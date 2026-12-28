#!/usr/bin/env python3
"""Deterministic state machine & DAG orchestrator for autonomous-swe.

Enforces:
  - Resumable file-backed state and DAG acyclicity / disjoint parallel scopes
  - Deterministic `next` receipt pointers on every command
  - Same-cause retry refusal & no-bypass circuit breaker
  - Proven-settled worker liveness guard before reusing a task worktree
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config_resolver import ensure_agent_readme, resolve_config, resolve_planner_mode, resolve_workflow_skills
from profile_loader import load_profile, scopes_overlap

VALID_PHASES = [
    # Canonical v2.0 lifecycle phases
    "PLAN",
    "IMPLEMENT",
    "VERIFY_PR",
    "REVIEW",
    "DEPLOY",
    "DONE",
    "ROLLED_BACK",
    "HALTED",
    # Legacy v1.x phases (supported transparently for in-flight runs)
    "PREFLIGHT",
    "PLANNING",
    "EXECUTION",
    "LOCAL_QA",
    "DOCS_SYNC",
    "PR_CI_WATCH",
    "REVIEW_GATE",
    "APPROVE_MERGE",
    "DEPLOY_WATCH",
    "LIVE_VERIFY",
    "OBSERVABILITY_BAKE",
    "CLOSURE",
    "COMPLETED",
]

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    # Canonical v2.0 transitions (also bridge to legacy v1.x phase names)
    "PLAN": {"IMPLEMENT", "EXECUTION", "PLANNING", "HALTED"},
    "IMPLEMENT": {"PLAN", "PLANNING", "VERIFY_PR", "LOCAL_QA", "PR_CI_WATCH", "HALTED"},
    "VERIFY_PR": {"IMPLEMENT", "EXECUTION", "REVIEW", "REVIEW_GATE", "HALTED"},
    "REVIEW": {"VERIFY_PR", "PR_CI_WATCH", "IMPLEMENT", "PLAN", "DEPLOY", "DEPLOY_WATCH", "DONE", "CLOSURE", "HALTED"},
    "DEPLOY": {"DONE", "CLOSURE", "ROLLED_BACK", "HALTED"},
    "DONE": set(),
    # Legacy v1.x transitions
    "PREFLIGHT": {"PLAN", "PLANNING", "HALTED"},
    "PLANNING": {"IMPLEMENT", "EXECUTION", "HALTED"},
    "EXECUTION": {"PLAN", "PLANNING", "VERIFY_PR", "LOCAL_QA", "HALTED"},
    "LOCAL_QA": {"IMPLEMENT", "EXECUTION", "DOCS_SYNC", "VERIFY_PR", "PR_CI_WATCH", "HALTED"},
    "DOCS_SYNC": {"VERIFY_PR", "PR_CI_WATCH", "HALTED"},
    "PR_CI_WATCH": {"REVIEW", "REVIEW_GATE", "DOCS_SYNC", "HALTED"},
    "REVIEW_GATE": {"VERIFY_PR", "PR_CI_WATCH", "DOCS_SYNC", "PLAN", "PLANNING", "APPROVE_MERGE", "DONE", "HALTED"},
    "APPROVE_MERGE": {"DEPLOY", "DEPLOY_WATCH", "DONE", "CLOSURE", "HALTED"},
    "DEPLOY_WATCH": {"LIVE_VERIFY", "DONE", "ROLLED_BACK", "HALTED"},
    "LIVE_VERIFY": {"OBSERVABILITY_BAKE", "DONE", "CLOSURE", "ROLLED_BACK", "HALTED"},
    "OBSERVABILITY_BAKE": {"DONE", "CLOSURE", "ROLLED_BACK", "HALTED"},
    "CLOSURE": {"DONE", "COMPLETED", "HALTED"},
    "ROLLED_BACK": {"HALTED"},
    "HALTED": {"PLAN", "IMPLEMENT", "VERIFY_PR", "REVIEW", "DEPLOY", "PLANNING", "EXECUTION", "PR_CI_WATCH", "REVIEW_GATE", "DEPLOY_WATCH"},
    "COMPLETED": set(),
}

PHASE_NEXT_HINTS: dict[str, dict[str, str]] = {
    "PLAN": {"action": "PLAN_INLINE_AND_CRITIQUE", "hint": "Run preflight, plan inline in main chat (read-only via pre_edit_guard.py) to write concise design.md + plan.json, run validate-plan, then dispatch pure read-only swe-plan-critic."},
    "IMPLEMENT": {"action": "DISPATCH_READY_TASKS", "hint": "Run next-tasks and prepare-task (single_branch by default; parallel_worktrees with shared dep caches only for independent subsystems), then dispatch swe-executor."},
    "VERIFY_PR": {"action": "VERIFY_AND_OPEN_PR", "hint": "Run local QA/build checks, push branch, open/update PR via --body-file, and watch CI via shell (not an LLM worker) until green."},
    "REVIEW": {"action": "RUN_LAYER1_AND_REVIEWERS", "hint": "Run gate_layer1.py on head_sha, dispatch blind reviewers (S: core; M/L/protected: core + tests), aggregate consensus, then publish/merge via github_reviewer_app.py approve."},
    "DEPLOY": {"action": "WATCH_DEPLOY_AND_VERIFY", "hint": "Dispatch swe-deploy-verifier to watch rollout, run live smoke checks, and bake telemetry (auto-rollback on regression)."},
    "DONE": {"action": "DONE", "hint": "Workflow completed."},
    "PREFLIGHT": {"action": "VERIFY_ENV_AND_PLAN", "hint": "Load any configured workflow_skills SKILL.md files, run commands.preflight, then transition to PLAN."},
    "PLANNING": {"action": "PLAN_INLINE_AND_CRITIQUE", "hint": "Plan inline in the primary chat (read-only via pre_edit_guard.py) to write design.md + plan.json, run validate-plan, then dispatch swe-plan-critic."},
    "EXECUTION": {"action": "DISPATCH_READY_TASKS", "hint": "Run next-tasks and prepare-task, then dispatch swe-executor."},
    "LOCAL_QA": {"action": "VERIFY_AND_OPEN_PR", "hint": "Run local QA/build checks on the integrated feature branch, then open PR."},
    "DOCS_SYNC": {"action": "VERIFY_AND_OPEN_PR", "hint": "Ensure docs/runbooks are updated and transition to VERIFY_PR / PR_CI_WATCH."},
    "PR_CI_WATCH": {"action": "PUSH_PR_AND_WATCH_CI", "hint": "Push branch, open/update PR via --body-file, and watch CI via shell until green."},
    "REVIEW_GATE": {"action": "RUN_LAYER1_AND_REVIEWERS", "hint": "Run gate_layer1.py on head_sha, then dispatch isolated blind reviewers (S: core; M/L/protected: core + tests)."},
    "APPROVE_MERGE": {"action": "APPROVE_AND_MERGE", "hint": "Run github_reviewer_app.py approve (uses gh CLI or optional GITHUB_REVIEWER_TOKEN), merge or hand off, then transition to DEPLOY (if configured) or DONE."},
    "DEPLOY_WATCH": {"action": "WATCH_DEPLOY_ROLLOUT", "hint": "Dispatch swe-deploy-verifier to watch rollout health for merge_sha."},
    "LIVE_VERIFY": {"action": "RUN_LIVE_SMOKE_E2E", "hint": "Execute non-destructive commands.e2e_live against deployed URL."},
    "OBSERVABILITY_BAKE": {"action": "RUN_TELEMETRY_BAKE", "hint": "Execute telemetry_cmd across bake_minutes; rollback on regression."},
    "CLOSURE": {"action": "CLEANUP_AND_CLOSE", "hint": "Run worktree_mgr.sh cleanup, update ticket, and transition to DONE."},
    "ROLLED_BACK": {"action": "REPORT_ROLLBACK", "hint": "Surface deploy/incident.md to user."},
    "HALTED": {"action": "STOP_AND_REPORT", "hint": "Circuit breaker or budget halted run. Report halt_reason; do not bypass."},
    "COMPLETED": {"action": "DONE", "hint": "Workflow completed."},
}

MAX_FAILED_STARTS = 3
MAX_VERIFY_CMD_CHARS = 1200
MAX_VERIFY_CMD_LINES = 8
DESIGN_WARN_LINES = 300
DESIGN_WARN_BYTES = 25_000
VALID_CRITIQUE_VERDICTS = {"APPROVE", "REVISE", "HALT"}
TERMINAL_OR_HALTED_PHASES = {"HALTED", "DONE", "COMPLETED", "ROLLED_BACK"}


def next_hint_for_phase(phase: str, state: dict[str, Any] | None = None) -> dict[str, str]:
    if phase in ("PLAN", "PLANNING") and isinstance(state, dict) and state.get("planner_mode") == "delegated":
        return {
            "action": "DISPATCH_PLANNER",
            "hint": "Call start-planning --role planner, dispatch swe-planner (roles.planner) to write concise design.md + plan.json, run validate-plan, then run start-planning --role plan_critic + record-plan-critique.",
        }
    return PHASE_NEXT_HINTS.get(phase, {})


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_utc(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _new_planning_state() -> dict[str, Any]:
    return {
        "dispatch_state": "IDLE",
        "dispatch_id": None,
        "active_role": None,
        "last_critique_verdict": None,
        "last_critique_round": 0,
    }


def _ensure_git_excludes(repo_root: str) -> bool:
    """Ensure .agent/runs/ and .agent/worktrees/ are excluded in git info/exclude (worktree-safe)."""
    exclude_path: Path | None = None
    try:
        proc = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "--git-path", "info/exclude"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            raw = proc.stdout.strip()
            exclude_path = Path(raw)
            if not exclude_path.is_absolute():
                exclude_path = (Path(repo_root) / exclude_path).resolve()
    except OSError:
        git_dir = Path(repo_root) / ".git"
        if git_dir.is_dir():
            exclude_path = git_dir / "info" / "exclude"
    if exclude_path is None:
        return False
    try:
        exclude_path.parent.mkdir(parents=True, exist_ok=True)
        existing = exclude_path.read_text(encoding="utf-8") if exclude_path.exists() else ""
        existing_lines = {line.strip() for line in existing.splitlines()}
        required = [".agent/runs/", ".agent/worktrees/"]
        missing = [p for p in required if p not in existing_lines and ".agent/" not in existing_lines]
        if missing:
            prefix = "" if (not existing or existing.endswith("\n")) else "\n"
            with exclude_path.open("a", encoding="utf-8") as fh:
                fh.write(prefix + "\n".join(missing) + "\n")
        return True
    except OSError:
        return False


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _new_task_entry(attempts: int = 0) -> dict[str, Any]:
    return {
        "status": "PENDING",
        "dispatch_state": "IDLE",
        "dispatch_id": None,
        "session_id": None,
        "branch": None,
        "worktree_path": None,
        "commit_sha": None,
        "attempts": attempts,
        "failed_starts": 0,
        "last_error_fingerprint": None,
        "last_recorded_signature": None,
    }


def _compute_error_fingerprint(result: dict[str, Any]) -> str:
    explicit = result.get("error_fingerprint")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    failed_cmds = [
        f"{c.get('cmd', '')}:{c.get('exit_code')}"
        for c in (result.get("commands_run") or [])
        if isinstance(c, dict) and c.get("exit_code", 0) != 0
    ]
    raw = "|".join(
        [
            str(result.get("status", "")),
            str(result.get("replan_reason") or result.get("summary") or "").strip().lower(),
            ",".join(failed_cmds),
        ]
    )
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _trip_breaker(state: dict[str, Any], reason: str, now: str) -> None:
    prev = state["phase"]
    state["circuit_breaker"] = {"tripped": True, "reason": reason}
    state["phase"] = "HALTED"
    state["halt_reason"] = reason
    if not state.get("halted_at"):
        state["halted_at"] = now
    state["history"].append({"timestamp": now, "from_phase": prev, "to_phase": "HALTED", "note": reason})


def load_budgets(repo_root: str) -> dict[str, int]:
    defaults = {
        "max_replans": 2,
        "max_plan_critiques": 2,
        "max_qa_retries": 2,
        "max_ci_retries": 3,
        "max_review_cycles": 3,
        "max_wall_clock_minutes": 180,
    }
    profile_path = Path(repo_root) / ".agent" / "repo-profile.yaml"
    if profile_path.exists():
        profile = load_profile(profile_path)
        budgets = profile.get("budgets") or {}
        for k in defaults:
            if isinstance(budgets.get(k), int):
                defaults[k] = budgets[k]
    return defaults


def _check_wall_clock(
    state: dict[str, Any],
    state_path: Path,
    budgets: dict[str, int],
    now: str,
) -> tuple[bool, float]:
    """Enforce budgets.max_wall_clock_minutes on active (non-HALTED, non-external-wait) time; returns (tripped, active_minutes)."""
    limit = int(budgets.get("max_wall_clock_minutes", 180))
    baseline = _parse_utc(state.get("budget_baseline_at") or state.get("started_at"))
    now_dt = _parse_utc(now)
    if baseline is None or now_dt is None:
        return False, 0.0
    paused_sec = float(state.get("paused_seconds") or 0.0) + float(state.get("external_wait_seconds") or 0.0)
    if state.get("phase") == "HALTED" and state.get("halted_at"):
        h_dt = _parse_utc(state.get("halted_at"))
        if h_dt is not None and now_dt > h_dt:
            paused_sec += (now_dt - h_dt).total_seconds()
    if state.get("external_wait_started_at"):
        ew_dt = _parse_utc(state.get("external_wait_started_at"))
        if ew_dt is not None and now_dt > ew_dt:
            paused_sec += (now_dt - ew_dt).total_seconds()
    active_sec = max(0.0, (now_dt - baseline).total_seconds() - paused_sec)
    elapsed = active_sec / 60.0
    if limit > 0 and elapsed >= limit and state.get("phase") not in TERMINAL_OR_HALTED_PHASES:
        _trip_breaker(
            state,
            f"Wall-clock budget exhausted: {elapsed:.1f}m active >= max_wall_clock_minutes ({limit}m). "
            "Stop and hand off to user; resume only with explicit --user-reopen.",
            now,
        )
        state["updated_at"] = now
        write_json(state_path, state)
        return True, elapsed
    return False, elapsed


def cmd_init(args: argparse.Namespace) -> int:
    repo_root = str(Path(args.repo).resolve())
    run_dir = Path(repo_root) / ".agent" / "runs" / args.run_id
    state_path = run_dir / "state.json"
    if state_path.exists() and not args.force:
        print(f"ERROR: Run already exists at {state_path}. Pass --force to overwrite.", file=sys.stderr)
        return 1

    resolved = resolve_config(repo_root=repo_root, explicit_config=args.config)
    if args.require_config and (not resolved["found"] or resolved["errors"]):
        print(json.dumps({"error": "Valid user config required", "details": resolved["errors"]}, indent=2), file=sys.stderr)
        return 2

    dispatch_backend = "cli"
    planner_mode = "inline"
    role_assignments = None
    workflow_skills: list[dict[str, Any]] = []
    if resolved["found"] and not resolved["errors"]:
        role_assignments = resolved["config"]["roles"]
        dispatch_backend = str((resolved["config"].get("dispatch") or {}).get("backend", "cli"))
        planner_mode = resolve_planner_mode(resolved["config"])
        wf_entries = list(resolved["config"].get("workflow_skills") or [])
        if wf_entries:
            workflow_skills = resolve_workflow_skills(wf_entries, repo_root=repo_root, home_dir=args.home)

    for sub in ("tasks", "logs", "qa/artifacts", "reviews", "deploy"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)
    ensure_agent_readme(repo_root)
    _ensure_git_excludes(repo_root)

    now = utc_now()
    state: dict[str, Any] = {
        "run_id": args.run_id,
        "task_summary": args.task,
        "ticket_ref": args.ticket or None,
        "repo_root": repo_root,
        "base_branch": args.base_branch,
        "feature_branch": f"agent/{args.run_id}",
        "resolved_config_sources": resolved["sources"],
        "dispatch_backend": dispatch_backend,
        "planner_mode": planner_mode,
        "role_assignments": role_assignments,
        "workflow_skills": workflow_skills,
        "pr_number": None,
        "pr_url": None,
        "head_sha": None,
        "merge_sha": None,
        "size": None,
        "execution_mode": "single_branch",
        "phase": "PLAN",
        "counters": {
            "replans": 0,
            "plan_critiques": 0,
            "qa_retries": 0,
            "ci_retries": 0,
            "review_cycles": 0,
        },
        "planning": _new_planning_state(),
        "budget_baseline_at": None,
        "halted_at": None,
        "paused_seconds": 0.0,
        "external_wait_started_at": None,
        "external_wait_seconds": 0.0,
        "circuit_breaker": {"tripped": False, "reason": None},
        "tasks": {},
        "halt_reason": None,
        "started_at": now,
        "updated_at": now,
        "history": [
            {
                "timestamp": now,
                "from_phase": "NONE",
                "to_phase": "PLAN",
                "note": "Initialized autonomous-swe run",
            }
        ],
    }
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "run_dir": str(run_dir),
                "state_path": str(state_path),
                "phase": state["phase"],
                "execution_mode": state["execution_mode"],
                "dispatch_backend": dispatch_backend,
                "planner_mode": planner_mode,
                "resolved_config_sources": state["resolved_config_sources"],
                "role_assignments": role_assignments,
                "workflow_skills": workflow_skills,
                "next": next_hint_for_phase("PLAN", state),
            },
            indent=2,
        )
    )
    return 0


def _build_ancestors(tasks: list[dict[str, Any]]) -> dict[str, set[str]]:
    dep_map = {t["id"]: set(t["depends_on"]) for t in tasks}
    ancestors: dict[str, set[str]] = {}

    def dfs(tid: str) -> set[str]:
        if tid in ancestors:
            return ancestors[tid]
        seen: set[str] = set()
        for parent in dep_map[tid]:
            seen.add(parent)
            seen.update(dfs(parent))
        ancestors[tid] = seen
        return seen

    for tid in dep_map:
        dfs(tid)
    return ancestors


def validate_plan_data(
    plan: dict[str, Any],
    expected_run_id: str | None = None,
    profile: dict[str, Any] | None = None,
) -> list[str]:
    errors: list[str] = []
    for field in ("run_id", "size", "summary", "tasks"):
        if field not in plan:
            errors.append(f"Missing required field '{field}' in plan.json")
    if errors:
        return errors

    if expected_run_id and plan["run_id"] != expected_run_id:
        errors.append(f"plan.run_id ({plan['run_id']}) does not match state.run_id ({expected_run_id})")
    if plan["size"] not in ("S", "M", "L"):
        errors.append(f"Invalid size: {plan['size']!r} (must be S, M, or L)")
    tasks = plan.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        return errors + ["plan.tasks must be a non-empty list"]

    ids: set[str] = set()
    for idx, task in enumerate(tasks):
        for req in ("id", "title", "depends_on", "files_in_scope", "acceptance_criteria", "verify_cmd"):
            if req not in task:
                errors.append(f"Task[{idx}] missing required field '{req}'")
        tid = task.get("id")
        if tid in ids:
            errors.append(f"Duplicate task id: {tid}")
        if isinstance(tid, str):
            ids.add(tid)
        if not task.get("files_in_scope"):
            errors.append(f"Task {tid} must list at least one entry in files_in_scope")
        if not task.get("acceptance_criteria"):
            errors.append(f"Task {tid} must list at least one acceptance criterion")
        vcmd = str(task.get("verify_cmd") or "")
        vcmd_lines = len(vcmd.splitlines()) if vcmd else 0
        if len(vcmd) > MAX_VERIFY_CMD_CHARS or vcmd_lines > MAX_VERIFY_CMD_LINES:
            errors.append(
                f"Task {tid} verify_cmd is oversized ({len(vcmd)} chars, {vcmd_lines} lines; "
                f"max {MAX_VERIFY_CMD_CHARS} chars / {MAX_VERIFY_CMD_LINES} lines). "
                "Use short repo-native test/lint commands instead of embedded bespoke shell scripts."
            )
    if errors:
        return errors

    if isinstance(profile, dict):
        paths_cfg = profile.get("paths") or {}
        review_policy = profile.get("review_policy") or {}
        protected_globs = list(paths_cfg.get("protected") or [])
        allow_protected_edits = bool(
            review_policy.get("allow_protected_path_edits_in_plan", False)
            or review_policy.get("allow_protected_path_automerge", False)
        )
        if protected_globs and not allow_protected_edits:
            for task in tasks:
                tid = task["id"]
                for scope in task["files_in_scope"]:
                    for pat in protected_globs:
                        if scopes_overlap(scope, pat):
                            errors.append(
                                f"Task {tid} files_in_scope {scope!r} overlaps protected path {pat!r} while "
                                "allow_protected_path_edits_in_plan=false and allow_protected_path_automerge=false. "
                                "Either hand off the protected change to a human or set "
                                "review_policy.allow_protected_path_edits_in_plan: true in .agent/repo-profile.yaml "
                                "(automerge remains blocked)."
                            )
                            break
    if errors:
        return errors

    in_degree = {t["id"]: 0 for t in tasks}
    children: dict[str, list[str]] = {t["id"]: [] for t in tasks}
    for task in tasks:
        tid = task["id"]
        for dep in task["depends_on"]:
            if dep not in ids:
                errors.append(f"Task {tid} depends on unknown task '{dep}'")
            elif dep == tid:
                errors.append(f"Task {tid} cannot depend on itself")
            else:
                children[dep].append(tid)
                in_degree[tid] += 1
    if errors:
        return errors

    queue = deque([tid for tid, deg in in_degree.items() if deg == 0])
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in children[cur]:
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                queue.append(nxt)
    if visited != len(tasks):
        return ["Task DAG contains a dependency cycle"]

    ancestors = _build_ancestors(tasks)
    for i in range(len(tasks)):
        for j in range(i + 1, len(tasks)):
            t1, t2 = tasks[i], tasks[j]
            id1, id2 = t1["id"], t2["id"]
            if id1 in ancestors[id2] or id2 in ancestors[id1]:
                continue
            for p1 in t1["files_in_scope"]:
                for p2 in t2["files_in_scope"]:
                    if scopes_overlap(p1, p2):
                        errors.append(
                            f"Parallel tasks {id1} and {id2} have overlapping files_in_scope "
                            f"({p1!r} vs {p2!r}); add a depends_on edge or narrow scope"
                        )
    return errors


def cmd_validate_plan(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    plan_path = run_dir / "plan.json"
    if not plan_path.exists():
        print(f"ERROR: Missing {plan_path}", file=sys.stderr)
        return 1

    state = read_json(state_path)
    plan = read_json(plan_path)
    profile_path = Path(state["repo_root"]) / ".agent" / "repo-profile.yaml"
    profile = load_profile(profile_path) if profile_path.exists() else None
    errors = validate_plan_data(plan, expected_run_id=state["run_id"], profile=profile)
    if errors:
        print(
            json.dumps(
                {
                    "valid": False,
                    "errors": errors,
                    "next": {"action": "FIX_PLAN", "hint": "Resolve plan.json errors and re-run validate-plan."},
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    warnings: list[str] = []
    design_path = run_dir / "design.md"
    if design_path.is_file():
        design_text = design_path.read_text(encoding="utf-8", errors="replace")
        design_lines = len(design_text.splitlines())
        design_bytes = len(design_text.encode("utf-8"))
        if design_lines > DESIGN_WARN_LINES or design_bytes > DESIGN_WARN_BYTES:
            warnings.append(
                f"design.md is oversized ({design_lines} lines, {design_bytes:,} bytes; target <= {DESIGN_WARN_LINES} lines / {DESIGN_WARN_BYTES:,} bytes). "
                "Keep design.md concise and avoid embedding custom bash scripts."
            )

    if isinstance(profile, dict):
        protected_globs = list((profile.get("paths") or {}).get("protected") or [])
        review_policy = profile.get("review_policy") or {}
        if (
            protected_globs
            and bool(review_policy.get("allow_protected_path_edits_in_plan", False))
            and not bool(review_policy.get("allow_protected_path_automerge", False))
        ):
            touched_protected = [
                f"{t['id']}:{s}"
                for t in plan["tasks"]
                for s in t["files_in_scope"]
                if any(scopes_overlap(s, pat) for pat in protected_globs)
            ]
            if touched_protected:
                warnings.append(
                    f"Plan includes protected paths ({touched_protected}) with allow_protected_path_automerge=false; "
                    "executors may write them on the feature branch, and PR merge will require human handoff."
                )

    existing_tasks = state.get("tasks", {})
    synced: dict[str, Any] = {}
    for task in plan["tasks"]:
        tid = task["id"]
        if tid in existing_tasks and existing_tasks[tid].get("status") == "DONE":
            synced[tid] = existing_tasks[tid]
        else:
            synced[tid] = _new_task_entry(attempts=existing_tasks.get(tid, {}).get("attempts", 0))
    state["tasks"] = synced
    state["size"] = plan["size"]
    exec_mode = str(plan.get("execution_mode") or "single_branch")
    if exec_mode not in ("single_branch", "parallel_worktrees"):
        exec_mode = "single_branch"
    state["execution_mode"] = exec_mode
    state["updated_at"] = utc_now()
    write_json(state_path, state)
    out_payload: dict[str, Any] = {
        "valid": True,
        "size": plan["size"],
        "execution_mode": exec_mode,
        "task_count": len(plan["tasks"]),
        "next": {"action": "DISPATCH_PLAN_CRITIC", "hint": "Call start-planning --role plan_critic, run pure read-only swe-plan-critic, then record-plan-critique."},
    }
    if warnings:
        out_payload["warnings"] = warnings
    print(json.dumps(out_payload, indent=2))
    return 0


def cmd_start_planning(args: argparse.Namespace) -> int:
    """Single-writer liveness guard for delegated planner / plan_critic during PLANNING."""
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    now = utc_now()

    if (state.get("circuit_breaker") or {}).get("tripped"):
        reason = state["circuit_breaker"].get("reason") or "Circuit breaker tripped"
        print(
            json.dumps({"started": False, "error": f"Blocked by circuit breaker: {reason}", "next": PHASE_NEXT_HINTS["HALTED"]}, indent=2),
            file=sys.stderr,
        )
        return 3

    budgets = load_budgets(state["repo_root"])
    tripped, elapsed = _check_wall_clock(state, state_path, budgets, now)
    if tripped:
        print(
            json.dumps(
                {
                    "started": False,
                    "error": state["circuit_breaker"]["reason"],
                    "wall_clock_minutes_elapsed": round(elapsed, 1),
                    "circuit_breaker": state["circuit_breaker"],
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    planning = state.get("planning") or _new_planning_state()
    cur_dispatch = planning.get("dispatch_state", "IDLE")
    if cur_dispatch in ("RUNNING", "LOST"):
        print(
            json.dumps(
                {
                    "started": False,
                    "role": args.role,
                    "dispatch_state": cur_dispatch,
                    "active_role": planning.get("active_role"),
                    "dispatch_id": planning.get("dispatch_id"),
                    "error": (
                        f"Cannot start planning role '{args.role}' while planning dispatch_state='{cur_dispatch}' "
                        f"(active_role={planning.get('active_role')!r}, dispatch_id={planning.get('dispatch_id')!r}). "
                        "Confirm stop and call settle-planning first to prevent concurrent overwrites of design.md/plan.json."
                    ),
                    "next": {"action": "INSPECT_AND_SETTLE_PLANNING"},
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    planning["dispatch_state"] = "RUNNING"
    planning["active_role"] = args.role
    planning["dispatch_id"] = args.dispatch_id
    state["planning"] = planning
    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "started": True,
                "role": args.role,
                "dispatch_state": "RUNNING",
                "dispatch_id": args.dispatch_id,
                "next": {
                    "action": "WAIT_FOR_PLAN_CRITIC" if args.role == "plan_critic" else "WAIT_FOR_PLANNER",
                    "hint": "End turn and wait reactively; record critique via record-plan-critique or settle via settle-planning.",
                },
            },
            indent=2,
        )
    )
    return 0


def cmd_settle_planning(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    now = utc_now()
    planning = state.get("planning") or _new_planning_state()
    planning["dispatch_state"] = args.state
    if args.state in ("SETTLED", "ABANDONED"):
        planning["active_role"] = None
    state["planning"] = planning
    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "dispatch_state": planning["dispatch_state"],
                "active_role": planning["active_role"],
                "phase": state["phase"],
                "next": next_hint_for_phase(state["phase"], state),
            },
            indent=2,
        )
    )
    return 0


def cmd_record_plan_critique(args: argparse.Namespace) -> int:
    """Persist plan critique verdict, enforce max_plan_critiques & wall-clock budgets, and settle planning lock."""
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    now = utc_now()

    if (state.get("circuit_breaker") or {}).get("tripped"):
        reason = state["circuit_breaker"].get("reason") or "Circuit breaker tripped"
        print(
            json.dumps({"recorded": False, "error": f"Blocked by circuit breaker: {reason}", "next": PHASE_NEXT_HINTS["HALTED"]}, indent=2),
            file=sys.stderr,
        )
        return 3

    try:
        if args.stdin:
            raw_text = sys.stdin.read()
        elif args.critique:
            raw_text = Path(args.critique).read_text(encoding="utf-8")
        else:
            print("ERROR: Pass either --critique <file> or --stdin", file=sys.stderr)
            return 1
        critique = json.loads(raw_text)
    except Exception as exc:
        print(f"ERROR: Invalid plan critique JSON: {exc}", file=sys.stderr)
        return 1

    if not isinstance(critique, dict):
        print("ERROR: Plan critique JSON must be an object", file=sys.stderr)
        return 1
    verdict = str(critique.get("verdict") or "").strip().upper()
    if verdict not in VALID_CRITIQUE_VERDICTS:
        print(f"ERROR: Invalid verdict {verdict!r}; must be one of {sorted(VALID_CRITIQUE_VERDICTS)}", file=sys.stderr)
        return 1
    issues = critique.get("issues")
    if not isinstance(issues, list):
        print("ERROR: Plan critique JSON must include an 'issues' list", file=sys.stderr)
        return 1

    counters = state.setdefault("counters", {})
    round_num = int(counters.get("plan_critiques", 0)) + 1
    counters["plan_critiques"] = round_num

    canonical = dict(critique)
    canonical["verdict"] = verdict
    canonical["round"] = round_num
    canonical["recorded_at"] = now
    write_json(run_dir / "plan-critique.json", canonical)
    write_json(run_dir / f"plan-critique-r{round_num}.json", canonical)

    planning = state.get("planning") or _new_planning_state()
    planning["dispatch_state"] = "SETTLED"
    planning["active_role"] = None
    planning["last_critique_verdict"] = verdict
    planning["last_critique_round"] = round_num
    state["planning"] = planning

    budgets = load_budgets(state["repo_root"])
    max_critiques = int(budgets.get("max_plan_critiques", 2))
    tripped_wc, elapsed = _check_wall_clock(state, state_path, budgets, now)
    if tripped_wc:
        print(
            json.dumps(
                {
                    "recorded": True,
                    "round": round_num,
                    "verdict": verdict,
                    "action": "HALT_WALL_CLOCK",
                    "phase": state["phase"],
                    "wall_clock_minutes_elapsed": round(elapsed, 1),
                    "circuit_breaker": state["circuit_breaker"],
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            )
        )
        return 3

    action = "CONTINUE"
    next_step: dict[str, Any]
    if verdict == "APPROVE":
        if state.get("phase") == "PLAN":
            action = "PROCEED_TO_IMPLEMENT"
            next_step = {
                "action": "TRANSITION_IMPLEMENT",
                "hint": "Plan approved. Transition PLAN -> IMPLEMENT via orchestrator.py transition and run prepare-task for ready tasks.",
            }
        else:
            action = "PROCEED_TO_EXECUTION"
            next_step = {
                "action": "TRANSITION_EXECUTION",
                "hint": "Plan approved. Transition PLANNING -> EXECUTION via orchestrator.py transition and dispatch ready tasks.",
            }
    elif verdict == "HALT":
        _trip_breaker(
            state,
            f"Plan critic returned HALT on round {round_num} ({len(issues)} issue(s)). Report blockers to user.",
            now,
        )
        action = "HALT_PLAN_CRITIC"
        next_step = PHASE_NEXT_HINTS["HALTED"]
    else:
        if round_num >= max_critiques:
            _trip_breaker(
                state,
                f"Plan critique budget exhausted: verdict remained REVISE after round {round_num}/{max_critiques}. "
                "Stop planning loop and hand off open plan issues to user.",
                now,
            )
            action = "HALT_PLAN_CRITIQUE_BUDGET"
            next_step = PHASE_NEXT_HINTS["HALTED"]
        else:
            action = "REVISE_PLAN"
            next_step = {
                "action": "REVISE_PLAN_SCOPED",
                "hint": (
                    f"Address ONLY blocker/major issues from round {round_num} critique "
                    f"(keep design.md concise and verify_cmds short), then run final scoped re-critique "
                    f"(round {round_num + 1}/{max_critiques})."
                ),
            }

    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "recorded": True,
                "round": round_num,
                "max_plan_critiques": max_critiques,
                "verdict": verdict,
                "issue_count": len(issues),
                "action": action,
                "phase": state["phase"],
                "circuit_breaker": state.get("circuit_breaker"),
                "next": next_step,
            },
            indent=2,
        )
    )
    return 3 if action.startswith("HALT") else 0


def cmd_next_tasks(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    plan = read_json(run_dir / "plan.json")

    budgets = load_budgets(state["repo_root"])
    tripped, elapsed = _check_wall_clock(state, state_path, budgets, utc_now())
    if tripped:
        print(
            json.dumps(
                {
                    "all_done": False,
                    "ready_tasks": [],
                    "wall_clock_minutes_elapsed": round(elapsed, 1),
                    "circuit_breaker": state["circuit_breaker"],
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            )
        )
        return 3

    task_states = state.get("tasks", {})

    ready: list[dict[str, Any]] = []
    for task in plan["tasks"]:
        tid = task["id"]
        tstate = task_states.get(tid, {})
        if tstate.get("status", "PENDING") != "PENDING":
            continue
        if tstate.get("dispatch_state", "IDLE") in ("RUNNING", "LOST"):
            continue
        if all(task_states.get(dep, {}).get("status") == "DONE" for dep in task["depends_on"]):
            ready.append(task)

    all_done = all(task_states.get(t["id"], {}).get("status") == "DONE" for t in plan["tasks"])
    if all_done:
        if state.get("phase") == "IMPLEMENT":
            exec_mode = state.get("execution_mode") or plan.get("execution_mode") or "single_branch"
            if exec_mode == "parallel_worktrees":
                nxt = {
                    "action": "MERGE_AND_VERIFY_PR",
                    "hint": "All tasks DONE. Run worktree_mgr.sh merge-all, run targeted verify/tests, open/push PR, and transition IMPLEMENT -> VERIFY_PR.",
                }
            else:
                nxt = {
                    "action": "VERIFY_AND_OPEN_PR",
                    "hint": "All tasks DONE on single branch. Run targeted verify/tests, push/open PR, and transition IMPLEMENT -> VERIFY_PR.",
                }
        else:
            nxt = {"action": "MERGE_WORKTREES_AND_QA", "hint": "Run worktree_mgr.sh merge-all, then transition to LOCAL_QA."}
    elif ready:
        nxt = {"action": "START_AND_DISPATCH_TASKS", "task_ids": [t["id"] for t in ready]}
    else:
        nxt = {"action": "WAIT_OR_SETTLE", "hint": "Wait for running/lost workers to settle before dispatching dependents."}
    print(json.dumps({"all_done": all_done, "ready_tasks": ready, "next": nxt}, indent=2))
    return 0


def _build_task_brief(
    state: dict[str, Any],
    plan: dict[str, Any],
    task: dict[str, Any],
    *,
    run_dir: Path,
    exec_mode: str,
    working_dir: str,
    branch: str,
    env_hints: dict[str, str],
) -> str:
    tid = task["id"]
    run_id = state["run_id"]
    result_path = run_dir / "tasks" / f"{tid}-result.json"
    log_path = run_dir / "logs" / f"{tid}.log"

    # Filter workflow_skills per task.relevant_skills when specified
    wf_skills = list(state.get("workflow_skills") or [])
    rel_skills = task.get("relevant_skills")
    if isinstance(rel_skills, list):
        wanted = {str(s).strip() for s in rel_skills if str(s).strip()}
        selected_skills = [w for w in wf_skills if w.get("resolved") and w.get("name") in wanted]
    else:
        selected_skills = [w for w in wf_skills if w.get("resolved")]

    lines = [
        f"# Task Brief: {tid} — {task.get('title', '')}",
        "",
        f"- **Run ID**: `{run_id}`",
        f"- **Task ID**: `{tid}`",
        f"- **Execution Mode**: `{exec_mode}`",
        f"- **Working Directory**: `{working_dir}`",
        f"- **Branch**: `{branch}`",
        f"- **Result File**: `{result_path}`",
        f"- **Test Log File**: `{log_path}`",
    ]
    if env_hints:
        exports = " ".join(f"{k}={v}" for k, v in env_hints.items())
        lines.append(f"- **Shared Dep Env Hints**: `{exports}` (reuse pre-linked virtualenv/deps; do NOT recreate `.venv` or run full `uv sync`/`npm install`)")
    if task.get("depends_on"):
        lines.append(f"- **Depends On**: {', '.join(task['depends_on'])}")
    lines.extend(
        [
            "",
            "## Objective",
            str(task.get("description") or "").strip(),
            "",
            "## Files In Scope (Strict)",
        ]
    )
    for fp in task.get("files_in_scope") or []:
        lines.append(f"- `{fp}`")
    lines.extend(["", "## Verification Commands"])
    v_cmds: list[str] = []
    if isinstance(task.get("verify_cmd"), str) and task["verify_cmd"].strip():
        v_cmds.append(task["verify_cmd"].strip())
    for cmd in task.get("verify_cmds") or []:
        if isinstance(cmd, str) and cmd.strip() and cmd.strip() not in v_cmds:
            v_cmds.append(cmd.strip())
    for cmd in v_cmds:
        lines.append(f"- `{cmd}`")
    if task.get("acceptance_criteria"):
        lines.extend(["", "## Acceptance Criteria"])
        for ac in task["acceptance_criteria"]:
            lines.append(f"- {ac}")
    if selected_skills:
        lines.extend(["", "## Relevant Workflow Skills (Load Only These)"])
        for w in selected_skills:
            lines.append(f"- `{w['name']}`: `{w['skill_md_path']}`")
    else:
        lines.extend(["", "## Relevant Workflow Skills", "- None required for this task (do not load extra workflow skills)."])

    result_template = {
        "run_id": run_id,
        "task_id": tid,
        "status": "DONE",
        "files_changed": [],
        "commands_run": [{"cmd": "<verify_cmd>", "exit_code": 0, "summary": "<1-line summary>"}],
        "summary": "<concise summary of changes and verification>",
        "commit_sha": "<40-char git rev-parse HEAD>",
    }
    lines.extend(
        [
            "",
            "## Execution Hygiene",
            f"- Redirect verbose test/lint output to `{log_path}` (e.g., `... > {log_path} 2>&1 || tail -n 60 {log_path}`) and run concise flags (`-q --tb=short`) so context stays small.",
            "- Commit changes on the assigned branch with no `--no-verify`.",
            f"- Write `{result_path}` matching this exact schema (no need to read external schema files):",
            "```json",
            json.dumps(result_template, indent=2),
            "```",
            "- If scope expansion is required, emit `status: \"BLOCKED_REPLAN\"` with `replan_reason` instead of editing out-of-scope files.",
            "",
        ]
    )
    return "\n".join(lines)


def cmd_prepare_task(args: argparse.Namespace) -> int:
    """Single-call task prep: liveness + wall-clock guard + optional worktree + compact brief."""
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    plan_path = run_dir / "plan.json"
    state = read_json(state_path)
    plan = read_json(plan_path)

    if (state.get("circuit_breaker") or {}).get("tripped"):
        reason = state["circuit_breaker"].get("reason") or "Circuit breaker tripped"
        print(
            json.dumps({"prepared": False, "error": f"Blocked by circuit breaker: {reason}", "next": PHASE_NEXT_HINTS["HALTED"]}, indent=2),
            file=sys.stderr,
        )
        return 3

    budgets = load_budgets(state["repo_root"])
    tripped, elapsed = _check_wall_clock(state, state_path, budgets, utc_now())
    if tripped:
        print(
            json.dumps(
                {
                    "prepared": False,
                    "error": state["circuit_breaker"]["reason"],
                    "wall_clock_minutes_elapsed": round(elapsed, 1),
                    "circuit_breaker": state["circuit_breaker"],
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    tid = args.task_id
    task = next((t for t in plan.get("tasks") or [] if t.get("id") == tid), None)
    if task is None:
        print(json.dumps({"prepared": False, "error": f"Task '{tid}' not found in plan.json"}, indent=2), file=sys.stderr)
        return 1

    entry = state["tasks"].get(tid) or _new_task_entry()
    cur_dispatch = entry.get("dispatch_state", "IDLE")
    if cur_dispatch in ("RUNNING", "LOST"):
        print(
            json.dumps(
                {
                    "prepared": False,
                    "task_id": tid,
                    "dispatch_state": cur_dispatch,
                    "error": (
                        f"Cannot prepare/reuse task {tid} while dispatch_state='{cur_dispatch}'. "
                        "Confirm stop and call settle-task first."
                    ),
                    "next": {"action": "INSPECT_AND_SETTLE", "task_id": tid},
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    exec_mode = args.execution_mode or state.get("execution_mode") or plan.get("execution_mode") or "single_branch"
    repo_root = state["repo_root"]
    run_id = state["run_id"]
    working_dir = repo_root
    branch = state.get("branch") or f"swe/{run_id}"
    shared_deps: list[str] = []
    env_hints: dict[str, str] = {}

    if exec_mode == "parallel_worktrees":
        wt_script = Path(__file__).resolve().parent / "worktree_mgr.sh"
        base_ref = args.base or state.get("base_branch") or "main"
        cmd = [
            "bash",
            str(wt_script),
            "create",
            repo_root,
            run_id,
            tid,
            base_ref,
        ]
        if args.isolated_deps:
            cmd.append("--isolated-deps")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            print(
                json.dumps(
                    {
                        "prepared": False,
                        "task_id": tid,
                        "error": f"worktree_mgr.sh create failed (exit={proc.returncode}): {(proc.stderr or proc.stdout).strip()}",
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1
        try:
            wt_info = json.loads(proc.stdout)
        except Exception as exc:
            print(json.dumps({"prepared": False, "task_id": tid, "error": f"Invalid worktree_mgr.sh JSON: {exc}"}, indent=2), file=sys.stderr)
            return 1
        working_dir = str(wt_info.get("worktree_path") or wt_info.get("worktree") or repo_root)
        branch = str(wt_info.get("branch") or f"agent-tasks/{run_id}/{tid}")
        shared_deps = list(wt_info.get("shared_deps") or [])
        env_hints = dict(wt_info.get("env_hints") or {})

    (run_dir / "tasks").mkdir(parents=True, exist_ok=True)
    (run_dir / "logs").mkdir(parents=True, exist_ok=True)
    brief_path = run_dir / "tasks" / f"{tid}-brief.md"
    brief_text = _build_task_brief(
        state,
        plan,
        task,
        run_dir=run_dir,
        exec_mode=exec_mode,
        working_dir=working_dir,
        branch=branch,
        env_hints=env_hints,
    )
    brief_path.write_text(brief_text, encoding="utf-8")

    entry["status"] = "IN_PROGRESS"
    entry["dispatch_state"] = "RUNNING"
    entry["branch"] = branch
    entry["worktree_path"] = working_dir if exec_mode == "parallel_worktrees" else None
    if args.dispatch_id:
        entry["dispatch_id"] = args.dispatch_id
    state["execution_mode"] = exec_mode
    state["tasks"][tid] = entry
    state["updated_at"] = utc_now()
    write_json(state_path, state)

    dispatch_backend = str(state.get("dispatch_backend") or "cli")
    next_payload: dict[str, Any] = {
        "action": "DISPATCH_EXECUTOR",
        "task_id": tid,
        "brief_path": str(brief_path),
        "dispatch_backend": dispatch_backend,
    }
    if dispatch_backend == "cli":
        dispatch_script = Path(__file__).resolve().parent / "dispatch_cli.py"
        next_payload["dispatch_cmd"] = " ".join(
            shlex.quote(p)
            for p in (
                "python3",
                str(dispatch_script),
                "run",
                "--run-dir",
                str(run_dir),
                "--role",
                "executor",
                "--task-id",
                tid,
                "--cwd",
                str(working_dir),
                "--prompt-file",
                str(brief_path),
            )
        )

    print(
        json.dumps(
            {
                "prepared": True,
                "task_id": tid,
                "execution_mode": exec_mode,
                "working_dir": working_dir,
                "branch": branch,
                "brief_path": str(brief_path),
                "result_path": str(run_dir / "tasks" / f"{tid}-result.json"),
                "log_path": str(run_dir / "logs" / f"{tid}.log"),
                "shared_deps": shared_deps,
                "env_hints": env_hints,
                "next": next_payload,
            },
            indent=2,
        )
    )
    return 0


def cmd_start_task(args: argparse.Namespace) -> int:
    """Proven-settled liveness guard before launching or retrying a task in a worktree."""
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)

    if (state.get("circuit_breaker") or {}).get("tripped"):
        reason = state["circuit_breaker"].get("reason") or "Circuit breaker tripped"
        print(
            json.dumps({"started": False, "error": f"Blocked by circuit breaker: {reason}", "next": PHASE_NEXT_HINTS["HALTED"]}, indent=2),
            file=sys.stderr,
        )
        return 3

    budgets = load_budgets(state["repo_root"])
    tripped, elapsed = _check_wall_clock(state, state_path, budgets, utc_now())
    if tripped:
        print(
            json.dumps(
                {
                    "started": False,
                    "error": state["circuit_breaker"]["reason"],
                    "wall_clock_minutes_elapsed": round(elapsed, 1),
                    "circuit_breaker": state["circuit_breaker"],
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    tid = args.task_id
    entry = state["tasks"].get(tid) or _new_task_entry()
    cur_dispatch = entry.get("dispatch_state", "IDLE")
    if cur_dispatch in ("RUNNING", "LOST"):
        print(
            json.dumps(
                {
                    "started": False,
                    "task_id": tid,
                    "dispatch_state": cur_dispatch,
                    "error": (
                        f"Cannot start/reuse task {tid} while dispatch_state='{cur_dispatch}'. "
                        "Unverifiable liveness does not prove exit; confirm stop and call settle-task first."
                    ),
                    "next": {"action": "INSPECT_AND_SETTLE", "task_id": tid},
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    entry["status"] = "IN_PROGRESS"
    entry["dispatch_state"] = "RUNNING"
    if args.dispatch_id:
        entry["dispatch_id"] = args.dispatch_id
    if args.branch:
        entry["branch"] = args.branch
    if args.worktree:
        entry["worktree_path"] = args.worktree
    state["tasks"][tid] = entry
    state["updated_at"] = utc_now()
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "started": True,
                "task_id": tid,
                "dispatch_state": "RUNNING",
                "dispatch_id": entry["dispatch_id"],
                "next": {"action": "WAIT_FOR_EXECUTOR_RESULT", "task_id": tid},
            },
            indent=2,
        )
    )
    return 0


def cmd_settle_task(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    tid = args.task_id
    entry = state["tasks"].get(tid) or _new_task_entry()
    now = utc_now()

    entry["dispatch_state"] = args.state
    if args.failed_start:
        entry["failed_starts"] = int(entry.get("failed_starts", 0)) + 1
        entry["status"] = "PENDING"
        if entry["failed_starts"] >= MAX_FAILED_STARTS:
            entry["status"] = "FAILED"
            _trip_breaker(
                state,
                f"Circuit breaker tripped on task {tid}: {entry['failed_starts']} consecutive failed starts (max {MAX_FAILED_STARTS})",
                now,
            )
    elif args.state in ("SETTLED", "ABANDONED") and entry.get("status") == "IN_PROGRESS":
        entry["status"] = "PENDING"

    state["tasks"][tid] = entry
    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "task_id": tid,
                "dispatch_state": entry["dispatch_state"],
                "failed_starts": entry.get("failed_starts", 0),
                "phase": state["phase"],
                "circuit_breaker": state.get("circuit_breaker"),
                "next": PHASE_NEXT_HINTS.get(state["phase"], {}),
            },
            indent=2,
        )
    )
    return 3 if (state.get("circuit_breaker") or {}).get("tripped") else 0


def cmd_record_task(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    result = read_json(Path(args.result))

    for req in ("run_id", "task_id", "status", "files_changed", "commands_run", "summary"):
        if req not in result:
            print(f"ERROR: Task result missing required field '{req}'", file=sys.stderr)
            return 1
    if result["run_id"] != state["run_id"]:
        print("ERROR: Task result run_id mismatch", file=sys.stderr)
        return 1

    tid = result["task_id"]
    status = result["status"]
    if status not in ("DONE", "BLOCKED_REPLAN", "FAILED"):
        print(f"ERROR: Invalid task status: {status}", file=sys.stderr)
        return 1

    entry = state["tasks"].get(tid) or _new_task_entry()
    sig = f"{status}|{result.get('commit_sha') or ''}|{str(result.get('summary') or '')[:120]}"
    if (
        status == "DONE"
        and entry.get("last_recorded_signature") == sig
        and entry.get("status") == "DONE"
        and entry.get("dispatch_state") == "SETTLED"
    ):
        print(
            json.dumps(
                {
                    "task_id": tid,
                    "status": status,
                    "dispatch_state": "SETTLED",
                    "attempts": entry.get("attempts", 0),
                    "idempotent_skip": True,
                    "action": "CONTINUE",
                    "phase": state["phase"],
                    "circuit_breaker": state.get("circuit_breaker"),
                    "next": next_hint_for_phase(state["phase"], state),
                },
                indent=2,
            )
        )
        return 3 if (state.get("circuit_breaker") or {}).get("tripped") else 0

    prev_fp = entry.get("last_error_fingerprint")
    entry["status"] = status
    entry["dispatch_state"] = "SETTLED"
    entry["attempts"] = entry.get("attempts", 0) + 1
    entry["last_recorded_signature"] = sig
    if result.get("commit_sha"):
        entry["commit_sha"] = result["commit_sha"]
    if result.get("dispatch_id"):
        entry["dispatch_id"] = result["dispatch_id"]
    if args.branch:
        entry["branch"] = args.branch
    if args.worktree:
        entry["worktree_path"] = args.worktree

    now = utc_now()
    action = "CONTINUE"
    budgets = load_budgets(state["repo_root"])

    if status == "DONE":
        entry["last_error_fingerprint"] = None
    elif status == "FAILED":
        fp = _compute_error_fingerprint(result)
        entry["last_error_fingerprint"] = fp
        if prev_fp and fp == prev_fp:
            _trip_breaker(
                state,
                f"Same-cause retry refused on task {tid}: identical failure fingerprint ({fp}) repeated without cause change.",
                now,
            )
            action = "HALT_SAME_CAUSE"
    elif status == "BLOCKED_REPLAN":
        fp = _compute_error_fingerprint(result)
        entry["last_error_fingerprint"] = fp
        state["counters"]["replans"] += 1
        prev = state["phase"]
        if state["counters"]["replans"] > budgets["max_replans"]:
            _trip_breaker(
                state,
                f"Exceeded max_replans ({budgets['max_replans']}) on task {tid}: {result.get('replan_reason') or result['summary']}",
                now,
            )
            action = "HALT"
        else:
            replan_phase = "PLAN" if prev in ("PLAN", "IMPLEMENT", "VERIFY_PR", "REVIEW") else "PLANNING"
            state["phase"] = replan_phase
            note = f"Task {tid} requested replan: {result.get('replan_reason') or result['summary']}"
            state["history"].append({"timestamp": now, "from_phase": prev, "to_phase": replan_phase, "note": note})
            action = "REPLAN"

    state["tasks"][tid] = entry
    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "task_id": tid,
                "status": status,
                "dispatch_state": "SETTLED",
                "attempts": entry["attempts"],
                "action": action,
                "phase": state["phase"],
                "circuit_breaker": state.get("circuit_breaker"),
                "next": next_hint_for_phase(state["phase"], state),
            },
            indent=2,
        )
    )
    return 3 if action.startswith("HALT") else 0


def cmd_transition(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    cur = state["phase"]
    target = args.to

    if target not in VALID_PHASES:
        print(f"ERROR: Unknown phase {target!r}", file=sys.stderr)
        return 1

    breaker = state.get("circuit_breaker") or {"tripped": False, "reason": None}
    if cur == "HALTED" and breaker.get("tripped") and target != "HALTED" and not args.user_reopen:
        print(
            json.dumps(
                {
                    "error": (
                        f"Refused to leave HALTED: circuit breaker is tripped ({breaker.get('reason')}). "
                        "Never bypass a tripped breaker; pass --user-reopen only on explicit user instruction."
                    ),
                    "next": PHASE_NEXT_HINTS["HALTED"],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 3

    if target not in ALLOWED_TRANSITIONS.get(cur, set()) and not args.force:
        print(
            f"ERROR: Disallowed transition {cur} -> {target}. Allowed: {sorted(ALLOWED_TRANSITIONS.get(cur, set()))}",
            file=sys.stderr,
        )
        return 1

    now = utc_now()
    if cur == "HALTED" and target != "HALTED":
        if args.user_reopen:
            state["circuit_breaker"] = {"tripped": False, "reason": None}
            state["halt_reason"] = None
            state["budget_baseline_at"] = now
            state["halted_at"] = None
            state["paused_seconds"] = 0.0
        else:
            halted_at = state.get("halted_at")
            if halted_at:
                h_dt = _parse_utc(halted_at)
                n_dt = _parse_utc(now)
                if h_dt is not None and n_dt is not None and n_dt > h_dt:
                    state["paused_seconds"] = float(state.get("paused_seconds") or 0.0) + (n_dt - h_dt).total_seconds()
            state["halted_at"] = None
    elif args.user_reopen and breaker.get("tripped"):
        state["circuit_breaker"] = {"tripped": False, "reason": None}
        state["halt_reason"] = None
        state["budget_baseline_at"] = now
        state["halted_at"] = None
        state["paused_seconds"] = 0.0

    budgets = load_budgets(state["repo_root"])
    if not args.user_reopen and target not in TERMINAL_OR_HALTED_PHASES:
        tripped_wc, elapsed = _check_wall_clock(state, state_path, budgets, now)
        if tripped_wc:
            print(
                json.dumps(
                    {
                        "from_phase": cur,
                        "to_phase": "HALTED",
                        "wall_clock_minutes_elapsed": round(elapsed, 1),
                        "circuit_breaker": state.get("circuit_breaker"),
                        "next": PHASE_NEXT_HINTS["HALTED"],
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 3

    if args.inc_counter:
        counter = args.inc_counter
        state["counters"][counter] = int(state["counters"].get(counter, 0)) + 1
        limit_map = {
            "replans": "max_replans",
            "plan_critiques": "max_plan_critiques",
            "qa_retries": "max_qa_retries",
            "ci_retries": "max_ci_retries",
            "review_cycles": "max_review_cycles",
        }
        limit = budgets[limit_map[counter]]
        if state["counters"][counter] > limit and target != "HALTED":
            target = "HALTED"
            args.halt_reason = f"Budget exhausted: {counter}={state['counters'][counter]} > {limit}"
            state["circuit_breaker"] = {"tripped": True, "reason": args.halt_reason}

    if target == "HALTED" and not state.get("halted_at"):
        state["halted_at"] = now

    if args.pr_number is not None:
        state["pr_number"] = args.pr_number
    if args.pr_url:
        state["pr_url"] = args.pr_url
    if args.head_sha:
        state["head_sha"] = args.head_sha
    if args.merge_sha:
        state["merge_sha"] = args.merge_sha
    if args.halt_reason:
        state["halt_reason"] = args.halt_reason

    state["phase"] = target
    state["updated_at"] = now
    state["history"].append(
        {
            "timestamp": now,
            "from_phase": cur,
            "to_phase": target,
            "note": args.note or args.halt_reason or f"Transitioned {cur} -> {target}",
        }
    )
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "from_phase": cur,
                "to_phase": target,
                "counters": state["counters"],
                "circuit_breaker": state.get("circuit_breaker"),
                "next": next_hint_for_phase(target, state),
            },
            indent=2,
        )
    )
    return 0


def _settle_external_wait(state: dict[str, Any], now: str) -> float:
    started = state.get("external_wait_started_at")
    if not started:
        return 0.0
    start_dt = _parse_utc(started)
    now_dt = _parse_utc(now)
    added = 0.0
    if start_dt is not None and now_dt is not None and now_dt > start_dt:
        added = (now_dt - start_dt).total_seconds()
    state["external_wait_seconds"] = round(float(state.get("external_wait_seconds") or 0.0) + added, 3)
    state["external_wait_started_at"] = None
    return added


def cmd_pause_clock(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    now = utc_now()
    already_paused = bool(state.get("external_wait_started_at"))
    if not already_paused:
        state["external_wait_started_at"] = now
        state["updated_at"] = now
        write_json(state_path, state)
    print(
        json.dumps(
            {
                "paused": True,
                "already_paused": already_paused,
                "external_wait_started_at": state["external_wait_started_at"],
                "external_wait_seconds": float(state.get("external_wait_seconds") or 0.0),
                "reason": args.reason or "external_wait",
            },
            indent=2,
        )
    )
    return 0


def cmd_resume_clock(args: argparse.Namespace) -> int:
    run_dir = Path(args.run_dir).resolve()
    state_path = run_dir / "state.json"
    state = read_json(state_path)
    now = utc_now()
    added = _settle_external_wait(state, now)
    state["updated_at"] = now
    write_json(state_path, state)
    print(
        json.dumps(
            {
                "resumed": True,
                "added_wait_seconds": round(added, 3),
                "external_wait_seconds": float(state.get("external_wait_seconds") or 0.0),
            },
            indent=2,
        )
    )
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    state = read_json(Path(args.run_dir).resolve() / "state.json")
    out = dict(state)
    out["next"] = next_hint_for_phase(state.get("phase", ""), state)
    print(json.dumps(out, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="autonomous-swe Orchestrator")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init")
    p_init.add_argument("--repo", required=True)
    p_init.add_argument("--run-id", required=True)
    p_init.add_argument("--task", required=True)
    p_init.add_argument("--ticket", default=None)
    p_init.add_argument("--base-branch", default="main")
    p_init.add_argument("--config", default=None)
    p_init.add_argument("--home", default=None)
    p_init.add_argument("--require-config", action="store_true")
    p_init.add_argument("--force", action="store_true")
    p_init.set_defaults(func=cmd_init)

    p_val = sub.add_parser("validate-plan")
    p_val.add_argument("--run-dir", required=True)
    p_val.set_defaults(func=cmd_validate_plan)

    p_sp = sub.add_parser("start-planning")
    p_sp.add_argument("--run-dir", required=True)
    p_sp.add_argument("--role", required=True, choices=["planner", "plan_critic"])
    p_sp.add_argument("--dispatch-id", default=None)
    p_sp.set_defaults(func=cmd_start_planning)

    p_stp = sub.add_parser("settle-planning")
    p_stp.add_argument("--run-dir", required=True)
    p_stp.add_argument("--state", required=True, choices=["SETTLED", "LOST", "ABANDONED"])
    p_stp.set_defaults(func=cmd_settle_planning)

    p_rc = sub.add_parser("record-plan-critique")
    p_rc.add_argument("--run-dir", required=True)
    p_rc.add_argument("--critique", default=None)
    p_rc.add_argument("--stdin", action="store_true")
    p_rc.set_defaults(func=cmd_record_plan_critique)

    p_next = sub.add_parser("next-tasks")
    p_next.add_argument("--run-dir", required=True)
    p_next.set_defaults(func=cmd_next_tasks)

    p_prep = sub.add_parser("prepare-task")
    p_prep.add_argument("--run-dir", required=True)
    p_prep.add_argument("--task-id", required=True)
    p_prep.add_argument("--dispatch-id", default=None)
    p_prep.add_argument("--execution-mode", choices=["single_branch", "parallel_worktrees"], default=None)
    p_prep.add_argument("--base", default=None)
    p_prep.add_argument("--isolated-deps", action="store_true")
    p_prep.set_defaults(func=cmd_prepare_task)

    p_start = sub.add_parser("start-task")
    p_start.add_argument("--run-dir", required=True)
    p_start.add_argument("--task-id", required=True)
    p_start.add_argument("--dispatch-id", default=None)
    p_start.add_argument("--branch", default=None)
    p_start.add_argument("--worktree", default=None)
    p_start.set_defaults(func=cmd_start_task)

    p_settle = sub.add_parser("settle-task")
    p_settle.add_argument("--run-dir", required=True)
    p_settle.add_argument("--task-id", required=True)
    p_settle.add_argument("--state", required=True, choices=["SETTLED", "LOST", "ABANDONED"])
    p_settle.add_argument("--failed-start", action="store_true")
    p_settle.set_defaults(func=cmd_settle_task)

    p_rec = sub.add_parser("record-task")
    p_rec.add_argument("--run-dir", required=True)
    p_rec.add_argument("--result", required=True)
    p_rec.add_argument("--branch", default=None)
    p_rec.add_argument("--worktree", default=None)
    p_rec.set_defaults(func=cmd_record_task)

    p_tr = sub.add_parser("transition")
    p_tr.add_argument("--run-dir", required=True)
    p_tr.add_argument("--to", required=True, choices=VALID_PHASES)
    p_tr.add_argument("--note", default="")
    p_tr.add_argument("--inc-counter", choices=["replans", "plan_critiques", "qa_retries", "ci_retries", "review_cycles"])
    p_tr.add_argument("--pr-number", type=int, default=None)
    p_tr.add_argument("--pr-url", default=None)
    p_tr.add_argument("--head-sha", default=None)
    p_tr.add_argument("--merge-sha", default=None)
    p_tr.add_argument("--halt-reason", default=None)
    p_tr.add_argument("--user-reopen", action="store_true")
    p_tr.add_argument("--force", action="store_true")
    p_tr.set_defaults(func=cmd_transition)

    p_st = sub.add_parser("status")
    p_st.add_argument("--run-dir", required=True)
    p_st.set_defaults(func=cmd_status)

    p_pc = sub.add_parser("pause-clock")
    p_pc.add_argument("--run-dir", required=True)
    p_pc.add_argument("--reason", default="external_wait")
    p_pc.set_defaults(func=cmd_pause_clock)

    p_rc_clk = sub.add_parser("resume-clock")
    p_rc_clk.add_argument("--run-dir", required=True)
    p_rc_clk.set_defaults(func=cmd_resume_clock)

    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
