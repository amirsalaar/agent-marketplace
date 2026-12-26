#!/usr/bin/env python3
"""Deterministic Consensus & Convergence Aggregator for Isolated Specialist Reviewers.

Exit codes:
  0 = APPROVE
  2 = REQUEST_CHANGES
  3 = HALT (ESCALATE, budget exhausted, oscillation, or invalid review state)
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any

from profile_loader import load_profile

VALID_VERDICTS = {"APPROVE", "REQUEST_CHANGES", "ESCALATE"}
VALID_SEVERITIES = {"blocker", "major", "nit"}
DEFAULT_REVIEWERS_BY_SIZE: dict[str, list[str]] = {
    "S": ["core"],
    "M": ["core", "tests"],
    "L": ["core", "tests"],
}


def resolve_required_reviewers(
    profile: dict[str, Any],
    size: str | None = None,
    protected_touched: bool = False,
) -> list[str]:
    review_policy = profile.get("review_policy") or {}
    by_size = review_policy.get("reviewers_by_size")
    if protected_touched:
        if isinstance(by_size, dict) and isinstance(by_size.get("L"), list) and by_size["L"]:
            return [str(r) for r in by_size["L"]]
        explicit = review_policy.get("required_reviewers")
        if isinstance(explicit, list) and explicit:
            return [str(r) for r in explicit]
        return list(DEFAULT_REVIEWERS_BY_SIZE["L"])
    norm_size = str(size or "").strip().upper()
    if isinstance(by_size, dict) and norm_size in by_size and isinstance(by_size[norm_size], list) and by_size[norm_size]:
        return [str(r) for r in by_size[norm_size]]
    explicit = review_policy.get("required_reviewers")
    if isinstance(explicit, list) and explicit:
        return [str(r) for r in explicit]
    if norm_size in DEFAULT_REVIEWERS_BY_SIZE:
        return list(DEFAULT_REVIEWERS_BY_SIZE[norm_size])
    return list(DEFAULT_REVIEWERS_BY_SIZE["M"])


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def finding_fingerprint(finding: dict[str, Any]) -> str:
    norm = f"{finding['file'].strip().lower()}|{finding['issue'].strip().lower()}"
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def validate_review_file(
    data: dict[str, Any],
    expected_reviewer: str,
    expected_sha: str,
    expected_cycle: int,
) -> list[str]:
    errors: list[str] = []
    for req in ("head_sha", "cycle", "reviewer", "model", "verdict", "summary", "findings"):
        if req not in data:
            errors.append(f"{expected_reviewer}: missing required field '{req}'")
    if errors:
        return errors

    if data["reviewer"] != expected_reviewer:
        errors.append(f"{expected_reviewer}: reviewer field is {data['reviewer']!r}")
    if data["head_sha"].lower() != expected_sha.lower():
        errors.append(
            f"{expected_reviewer}: stale/mismatched head_sha ({data['head_sha']} != {expected_sha})"
        )
    if data["cycle"] != expected_cycle:
        errors.append(f"{expected_reviewer}: cycle mismatch ({data['cycle']} != {expected_cycle})")
    if data["verdict"] not in VALID_VERDICTS:
        errors.append(f"{expected_reviewer}: invalid verdict {data['verdict']!r}")

    findings = data["findings"]
    if not isinstance(findings, list):
        errors.append(f"{expected_reviewer}: findings must be a list")
        return errors

    has_blocking = False
    for idx, f in enumerate(findings):
        for req in ("id", "severity", "file", "lines", "issue", "scenario", "fix_direction"):
            if not f.get(req):
                errors.append(f"{expected_reviewer}: finding[{idx}] missing '{req}'")
        sev = f.get("severity")
        if sev not in VALID_SEVERITIES:
            errors.append(f"{expected_reviewer}: finding[{idx}] invalid severity {sev!r}")
        if sev in ("blocker", "major"):
            has_blocking = True

    if data["verdict"] == "APPROVE" and has_blocking:
        errors.append(
            f"{expected_reviewer}: verdict is APPROVE but blocker/major findings are present"
        )
    return errors


def detect_oscillation(reviews_root: Path, current_cycle: int, current_fingerprints: set[str]) -> bool:
    if current_cycle < 3 or not current_fingerprints:
        return False
    prev_cycle_file = reviews_root / f"cycle-{current_cycle - 1}" / "actionable-findings.json"
    prev_fps: set[str] = set()
    if prev_cycle_file.exists():
        prev_data = read_json(prev_cycle_file)
        prev_fps = {finding_fingerprint(f) for f in prev_data.get("findings", [])}

    for older in range(1, current_cycle - 1):
        older_file = reviews_root / f"cycle-{older}" / "actionable-findings.json"
        if not older_file.exists():
            continue
        older_data = read_json(older_file)
        older_fps = {finding_fingerprint(f) for f in older_data.get("findings", [])}
        if (current_fingerprints & older_fps) - prev_fps:
            return True
    return False


def aggregate(
    run_dir: Path,
    cycle: int,
    head_sha: str,
    profile: dict[str, Any],
    size: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    reviews_root = run_dir / "reviews"
    cycle_dir = reviews_root / f"cycle-{cycle}"

    if not size:
        state_path = run_dir / "state.json"
        if state_path.is_file():
            try:
                size = read_json(state_path).get("size")
            except Exception:
                size = None

    review_policy = profile.get("review_policy") or {}
    budgets = profile.get("budgets") or {}
    drop_nits_after = int(review_policy.get("drop_nits_after_cycle", 1))
    max_cycles = int(budgets.get("max_review_cycles", 3))

    gate_path = cycle_dir / "gate-layer1.json"
    if not gate_path.exists():
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_MISSING_LAYER1",
                "reason": f"Missing Layer 1 gate report at {gate_path}",
                "reviewers": {},
            },
            [],
        )
    gate_data = read_json(gate_path)
    required_reviewers = resolve_required_reviewers(
        profile,
        size=size,
        protected_touched=bool(gate_data.get("protected_paths_touched")),
    )
    if gate_data.get("head_sha", "").lower() != head_sha.lower():
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_STALE_LAYER1",
                "reason": f"Layer 1 gate head_sha ({gate_data.get('head_sha')}) != {head_sha}",
                "reviewers": {},
            },
            [],
        )
    if gate_data.get("status") != "PASS":
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_LAYER1_FAILED"
                if gate_data.get("status") == "HALT_PROTECTED_PATH"
                else "REQUEST_CHANGES",
                "reason": f"Layer 1 gate status is {gate_data.get('status')}",
                "layer1_violations": gate_data.get("violations", []),
                "reviewers": {},
            },
            [],
        )

    validation_errors: list[str] = []
    reviewer_summaries: dict[str, Any] = {}
    actionable: list[dict[str, Any]] = []
    nits_dropped = 0
    escalations: list[str] = []

    for role in required_reviewers:
        r_path = cycle_dir / f"{role}.json"
        if not r_path.exists():
            validation_errors.append(f"Missing required reviewer report: {r_path.name}")
            continue
        r_data = read_json(r_path)
        errs = validate_review_file(r_data, role, head_sha, cycle)
        validation_errors.extend(errs)
        if errs:
            continue

        reviewer_summaries[role] = {
            "verdict": r_data["verdict"],
            "model": r_data["model"],
            "finding_count": len(r_data["findings"]),
        }
        if r_data["verdict"] == "ESCALATE":
            escalations.append(f"{role}: {r_data['summary']}")

        for f in r_data["findings"]:
            if f["severity"] == "nit":
                if cycle > drop_nits_after:
                    nits_dropped += 1
                continue
            enriched = dict(f)
            enriched["reviewer"] = role
            actionable.append(enriched)

    if validation_errors:
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_INVALID_REVIEWS",
                "reason": "One or more reviewer reports failed schema/SHA validation",
                "validation_errors": validation_errors,
                "reviewers": reviewer_summaries,
            },
            [],
        )

    if escalations:
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_ESCALATE",
                "reason": "Specialist reviewer escalated PR",
                "escalations": escalations,
                "reviewers": reviewer_summaries,
            },
            actionable,
        )

    all_approved = all(info["verdict"] == "APPROVE" for info in reviewer_summaries.values())
    if all_approved and not actionable:
        requires_human_merge = bool(gate_data.get("requires_human_merge", False))
        protected_touched = list(gate_data.get("protected_paths_touched") or [])
        res: dict[str, Any] = {
            "head_sha": head_sha,
            "cycle": cycle,
            "decision": "APPROVE",
            "reason": (
                "Layer 1 gate passed and all specialist reviewers unanimously approved head_sha "
                "(human merge required because protected paths were modified with allow_protected_path_automerge=false)"
                if requires_human_merge
                else "Layer 1 gate passed and all specialist reviewers unanimously approved head_sha"
            ),
            "nits_dropped": nits_dropped,
            "reviewers": reviewer_summaries,
        }
        if requires_human_merge:
            res["requires_human_merge"] = True
            res["protected_paths_touched"] = protected_touched
        return (res, [])

    cur_fps = {finding_fingerprint(f) for f in actionable}
    if detect_oscillation(reviews_root, cycle, cur_fps):
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_OSCILLATION",
                "reason": "Detected oscillating review finding reappearing after prior fix",
                "actionable_count": len(actionable),
                "reviewers": reviewer_summaries,
            },
            actionable,
        )

    if cycle >= max_cycles:
        return (
            {
                "head_sha": head_sha,
                "cycle": cycle,
                "decision": "HALT_BUDGET_EXHAUSTED",
                "reason": f"Unresolved blocker/major findings after max_review_cycles ({max_cycles})",
                "actionable_count": len(actionable),
                "reviewers": reviewer_summaries,
            },
            actionable,
        )

    return (
        {
            "head_sha": head_sha,
            "cycle": cycle,
            "decision": "REQUEST_CHANGES",
            "reason": f"{len(actionable)} unresolved blocker/major findings routed to Fix Executor",
            "nits_dropped": nits_dropped,
            "actionable_count": len(actionable),
            "reviewers": reviewer_summaries,
        },
        actionable,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Aggregate isolated specialist reviewer verdicts")
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--cycle", required=True, type=int)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--size", default=None, choices=["S", "M", "L"])
    args = parser.parse_args()

    run_dir = Path(args.run_dir).resolve()
    profile = load_profile(args.profile)
    consensus, actionable = aggregate(run_dir, args.cycle, args.head_sha, profile, size=args.size)

    decision = consensus["decision"]
    if decision == "APPROVE":
        if consensus.get("requires_human_merge"):
            consensus["next"] = {
                "action": "PUBLISH_REVIEW_AND_HANDOFF_HUMAN_MERGE",
                "hint": "Run github_reviewer_app.py approve to post the consensus summary and hand off to a human to merge (protected paths modified with allow_protected_path_automerge=false).",
            }
        else:
            consensus["next"] = {
                "action": "PUBLISH_APPROVAL_AND_MERGE",
                "hint": "Run github_reviewer_app.py approve (uses gh CLI or optional GITHUB_REVIEWER_TOKEN), then merge or hand off PR.",
            }
    elif decision == "REQUEST_CHANGES":
        consensus["next"] = {
            "action": "DISPATCH_FIX_EXECUTOR",
            "findings_file": str(run_dir / "reviews" / f"cycle-{args.cycle}" / "actionable-findings.json"),
            "hint": "Continue owning executor (or spawn Fix Executor) to verify and resolve findings, push, and re-run CI + scoped review.",
        }
    else:
        consensus["next"] = {
            "action": "TRANSITION_HALTED",
            "hint": f"Transition run to HALTED ({decision}) and report blockers; never force-merge.",
        }

    reviews_root = run_dir / "reviews"
    write_json(reviews_root / "consensus.json", consensus)
    if actionable:
        write_json(
            reviews_root / f"cycle-{args.cycle}" / "actionable-findings.json",
            {"head_sha": args.head_sha, "cycle": args.cycle, "findings": actionable},
        )

    print(json.dumps(consensus, indent=2))
    if decision == "APPROVE":
        return 0
    if decision == "REQUEST_CHANGES":
        return 2
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
