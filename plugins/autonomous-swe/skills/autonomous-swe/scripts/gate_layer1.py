#!/usr/bin/env python3
"""Layer 1 Deterministic Hard Gate for autonomous-swe.

Exit codes:
  0 = PASS
  2 = FAIL_FIXABLE
  3 = HALT_PROTECTED_PATH
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from profile_loader import load_profile, match_glob

TEST_FILE_RE = re.compile(
    r"(^|/)(test_.*|.*_test\.[^/]+|.*\.(test|spec)\.[^/]+|__tests__/.*)$", re.IGNORECASE
)

NON_CODE_EXTENSIONS: set[str] = {
    ".md",
    ".mdx",
    ".txt",
    ".rst",
    ".adoc",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".svg",
    ".html",
    ".lock",
}


def is_code_file(path_str: str) -> bool:
    return Path(path_str).suffix.lower() not in NON_CODE_EXTENSIONS

TEST_SKIP_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("js_test_skip", re.compile(r"\b(it|test|describe|suite)\.(skip|only)\s*\(")),
    ("js_xtest", re.compile(r"\b(xit|xtest|xdescribe)\s*\(")),
    ("pytest_skip", re.compile(r"@pytest\.mark\.skip\b")),
    ("unittest_skip", re.compile(r"@unittest\.skip\b")),
    ("go_test_skip", re.compile(r"\bt\.Skip(f|Now)?\s*\(")),
]

LINT_SUPPRESSION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("ts_suppression", re.compile(r"@ts-(ignore|nocheck|expect-error)\b")),
    ("eslint_disable", re.compile(r"eslint-disable(-next-line|-line)?\b")),
    ("python_noqa", re.compile(r"#\s*(noqa|type:\s*ignore)\b")),
    ("rust_allow_all", re.compile(r"#!?\s*\[\s*allow\s*\(\s*warnings\s*\)\s*\]")),
]

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{36,}\b")),
    ("private_key_header", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("stripe_live_key", re.compile(r"\bsk_live_[0-9a-zA-Z]{20,}\b")),
]


def run_git(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def parse_changed_files(repo: Path, base_ref: str, head_sha: str) -> list[tuple[str, str]]:
    out = run_git(repo, ["diff", "--name-status", f"{base_ref}...{head_sha}"])
    results: list[tuple[str, str]] = []
    for line in out.splitlines():
        if not line.strip():
            continue
        parts = line.split("\t")
        results.append((parts[0], parts[-1]))
    return results


def parse_added_lines(repo: Path, base_ref: str, head_sha: str) -> list[tuple[str, int, str]]:
    diff = run_git(repo, ["diff", "--unified=0", "--no-color", f"{base_ref}...{head_sha}"])
    added: list[tuple[str, int, str]] = []
    cur_file = ""
    cur_line = 0
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:]
        elif line.startswith("@@ "):
            m = re.search(r"\+(\d+)", line)
            if m:
                cur_line = int(m.group(1))
        elif line.startswith("+") and not line.startswith("+++"):
            added.append((cur_file, cur_line, line[1:]))
            cur_line += 1
    return added


def evaluate_gate(
    repo: Path,
    profile: dict[str, Any],
    base_ref: str,
    head_sha: str,
    ci_status: str,
) -> dict[str, Any]:
    resolved_head = run_git(repo, ["rev-parse", head_sha]).strip()
    changed = parse_changed_files(repo, base_ref, resolved_head)
    added_lines = parse_added_lines(repo, base_ref, resolved_head)

    review_policy = profile.get("review_policy") or {}
    paths_cfg = profile.get("paths") or {}
    protected_globs = paths_cfg.get("protected") or []

    allow_protected = bool(review_policy.get("allow_protected_path_automerge", False))
    allow_protected_edits_in_plan = bool(review_policy.get("allow_protected_path_edits_in_plan", False))
    automerge_branches = [
        str(b).strip() for b in (review_policy.get("automerge_branches") or []) if str(b).strip()
    ]
    prod_only_globs = list(
        review_policy.get("prod_only_protected_paths") or ["infra/prod/**", "terraform/prod/**"]
    )
    base_branch_name = base_ref
    for prefix in ("refs/remotes/origin/", "refs/heads/", "origin/"):
        if base_branch_name.startswith(prefix):
            base_branch_name = base_branch_name[len(prefix) :]
            break
    is_automerge_branch = base_branch_name in automerge_branches
    block_test_deletions = bool(review_policy.get("block_test_deletions", True))
    block_lint_suppressions = bool(review_policy.get("block_lint_suppressions", True))

    violations: list[dict[str, Any]] = []
    protected_hits: list[str] = []

    if ci_status.lower() != "pass":
        violations.append(
            {
                "rule": "ci_green",
                "severity": "blocker",
                "file": "",
                "line": 0,
                "message": f"CI status is '{ci_status}', must be 'pass' on {resolved_head}",
            }
        )

    non_policy_agent_paths = (".agent/README.md",)
    non_policy_agent_prefixes = (".agent/runs/", ".agent/worktrees/")

    for status, path in changed:
        norm_p = path.lstrip("./")
        if norm_p not in non_policy_agent_paths and not norm_p.startswith(non_policy_agent_prefixes):
            for pat in protected_globs:
                if match_glob(path, pat):
                    protected_hits.append(path)
                    break
        if block_test_deletions and status.startswith("D") and TEST_FILE_RE.search(path):
            violations.append(
                {
                    "rule": "no_test_deletion",
                    "severity": "blocker",
                    "file": path,
                    "line": 0,
                    "message": f"Deleted test file '{path}' is blocked by test-integrity policy",
                }
            )

    for path, line_no, text in added_lines:
        code_file = is_code_file(path)
        if code_file:
            for rule_name, regex in TEST_SKIP_PATTERNS:
                if regex.search(text):
                    violations.append(
                        {
                            "rule": f"no_test_skip:{rule_name}",
                            "severity": "blocker",
                            "file": path,
                            "line": line_no,
                            "message": f"Added test skip/only directive in {path}:{line_no}",
                        }
                    )
            if block_lint_suppressions:
                for rule_name, regex in LINT_SUPPRESSION_PATTERNS:
                    if regex.search(text):
                        violations.append(
                            {
                                "rule": f"no_lint_suppression:{rule_name}",
                                "severity": "blocker",
                                "file": path,
                                "line": line_no,
                                "message": f"Added lint/type suppression ({rule_name}) in {path}:{line_no}",
                            }
                        )
        for rule_name, regex in SECRET_PATTERNS:
            if regex.search(text):
                violations.append(
                    {
                        "rule": f"no_hardcoded_secret:{rule_name}",
                        "severity": "blocker",
                        "file": path,
                        "line": line_no,
                        "message": f"Potential hardcoded secret ({rule_name}) added in {path}:{line_no}",
                    }
                )

    prod_only_hits = [
        p for p in protected_hits if any(match_glob(p, pat) for pat in prod_only_globs)
    ]

    requires_human_merge = False
    if protected_hits and not allow_protected:
        if allow_protected_edits_in_plan:
            if is_automerge_branch and not prod_only_hits:
                requires_human_merge = False
            else:
                requires_human_merge = True
            status_str = "FAIL_FIXABLE" if violations else "PASS"
        else:
            for hit in sorted(set(protected_hits)):
                violations.append(
                    {
                        "rule": "protected_path_policy",
                        "severity": "blocker",
                        "file": hit,
                        "line": 0,
                        "message": f"Modified protected path '{hit}' with allow_protected_path_automerge=false",
                    }
                )
            status_str = "HALT_PROTECTED_PATH"
    elif violations:
        status_str = "FAIL_FIXABLE"
    else:
        status_str = "PASS"

    if status_str == "PASS":
        if requires_human_merge:
            next_step = {
                "action": "DISPATCH_REVIEWERS",
                "hint": "Dispatch required blind specialist reviewers on this exact head_sha. Protected paths were touched with allow_protected_path_automerge=false, so automerge stays blocked and human merge handoff is required.",
            }
        else:
            next_step = {"action": "DISPATCH_REVIEWERS", "hint": "Dispatch required blind specialist reviewers on this exact head_sha."}
    elif status_str == "HALT_PROTECTED_PATH":
        next_step = {"action": "TRANSITION_HALTED", "hint": "Protected path modified with allow_protected_path_automerge=false; halt and report."}
    else:
        next_step = {"action": "FIX_LAYER1_VIOLATIONS", "hint": "Route violations[] to Fix Executor, push new commit, re-run CI and Layer 1."}

    return {
        "head_sha": resolved_head,
        "base_ref": base_ref,
        "base_branch": base_branch_name,
        "automerge_branch_matched": is_automerge_branch,
        "ci_status": ci_status,
        "status": status_str,
        "changed_file_count": len(changed),
        "protected_paths_touched": sorted(set(protected_hits)),
        "requires_human_merge": requires_human_merge,
        "violations": violations,
        "next": next_step,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Layer 1 Deterministic Gate")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--base-ref", required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--ci-status", required=True, choices=["pass", "fail", "pending"])
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    profile = load_profile(args.profile)
    report = evaluate_gate(
        repo=Path(args.repo).resolve(),
        profile=profile,
        base_ref=args.base_ref,
        head_sha=args.head_sha,
        ci_status=args.ci_status,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))

    if report["status"] == "PASS":
        return 0
    if report["status"] == "HALT_PROTECTED_PATH":
        return 3
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
