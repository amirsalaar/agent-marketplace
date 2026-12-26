#!/usr/bin/env python3
"""Tier 2 SessionStart Hook: Lightweight Config Preflight & Active-Run Auto-Resume."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    allow,
    detect_protocol,
    emit_session_context,
    extract_cwd,
    find_active_run,
    find_repo_root,
    read_hook_event,
)
from config_resolver import load_config_fast  # noqa: E402


def main() -> int:
    event = read_hook_event()
    protocol = detect_protocol(event)
    repo_root = find_repo_root(extract_cwd(event))
    always_check = os.environ.get("AUTONOMOUS_SWE_ALWAYS_CHECK", "").strip() == "1"

    has_repo_setup = bool(
        repo_root
        and (
            (repo_root / ".agent" / "repo-profile.yaml").is_file()
            or (repo_root / ".agent" / "runs").is_dir()
        )
    )
    if not has_repo_setup and not always_check:
        return allow(protocol, "SessionStart")

    lines: list[str] = []

    doc, code = load_config_fast(repo_root=repo_root)
    if code == 2:
        lines.append(
            "[autonomous-swe] Not configured on this machine. Run `/swe-setup` (or `python3 skills/autonomous-swe/scripts/onboard.py`) to complete the onboarding preamble (harnesses, verified Planner/Executor/Reviewer models, and optional workflow skills)."
        )
    elif code != 0:
        first_err = (doc.get("errors") or ["Invalid configuration"])[0]
        lines.append(f"[autonomous-swe] Config doctor warning ({doc.get('status')}): {first_err}")
    else:
        pmode = doc.get("planner_mode", "inline")
        dbackend = (doc.get("dispatch") or {}).get("backend", "cli")
        role_checks = doc.get("role_checks") or {}
        role_bits: list[str] = []
        for rname in ("planner", "executor", "reviewer"):
            rc = role_checks.get(rname) or {}
            if rc.get("harness") and rc.get("model"):
                eff = f"[effort={rc['reasoning_effort']}]" if rc.get("reasoning_effort") else ""
                role_bits.append(f"{rname}={rc['harness']}/{rc['model']}{eff}")
        wf_resolved = [w for w in (doc.get("workflow_skill_checks") or []) if w.get("resolved")]
        if wf_resolved or role_bits:
            parts = [f"Planner mode: `{pmode}`", f"Dispatch: `{dbackend}`"]
            if role_bits:
                parts.append("Roles: " + ", ".join(role_bits))
            if wf_resolved:
                wf_desc = ", ".join(f"`{w['name']}` ({w['skill_md_path']})" for w in wf_resolved)
                parts.append(f"Configured workflow skills (load and follow): {wf_desc}")
            lines.append("[autonomous-swe] " + " | ".join(parts))

    if repo_root is not None:
        active = find_active_run(repo_root)
        if active is not None:
            run_dir, state = active
            tasks = state.get("tasks") or {}
            done_cnt = sum(1 for t in tasks.values() if isinstance(t, dict) and t.get("status") == "DONE")
            pending_cnt = sum(1 for t in tasks.values() if isinstance(t, dict) and t.get("status") in ("PENDING", "IN_PROGRESS"))
            counters = state.get("counters") or {}
            lines.append(
                f"[autonomous-swe] Active run detected: `{state.get('run_id')}` | "
                f"phase=`{state.get('phase')}` | tasks={done_cnt} done, {pending_cnt} remaining | "
                f"counters={counters} | ledger=`{run_dir}`"
            )

    if not lines:
        return allow(protocol, "SessionStart")
    return emit_session_context("\n".join(lines), protocol)


if __name__ == "__main__":
    raise SystemExit(main())
