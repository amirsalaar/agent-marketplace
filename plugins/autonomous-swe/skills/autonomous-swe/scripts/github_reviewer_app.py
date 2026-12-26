#!/usr/bin/env python3
"""GitHub PR review & merge readiness publisher for autonomous-swe (gh CLI first).

Default mode uses the authenticated `gh` CLI (checking PR head SHA, author, and
reviewDecision):
  - If `gh` is authenticated as a different user than the PR author, submits
    `gh pr review --approve --body-file <file>`.
  - If `gh` is authenticated as the PR author (GitHub forbids self-approval),
    posts the consensus summary via `gh pr review --comment --body-file <file>`
    and reports either READY_TO_MERGE or READY_FOR_HUMAN_MERGE (when branch
    protection requires an external reviewer).

If `GITHUB_REVIEWER_TOKEN` is explicitly configured (distinct from
`GITHUB_BUILDER_TOKEN`), publishes a formal review approval + commit status via
the GitHub REST API instead.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def validate_consensus(consensus_path: Path, head_sha: str) -> dict[str, Any]:
    data = json.loads(consensus_path.read_text(encoding="utf-8"))
    if data.get("decision") != "APPROVE":
        raise ValueError(
            f"Cannot approve PR: consensus decision is {data.get('decision')!r}, expected 'APPROVE'"
        )
    if data.get("head_sha", "").lower() != head_sha.lower():
        raise ValueError(
            f"Cannot approve PR: consensus head_sha ({data.get('head_sha')}) != requested ({head_sha})"
        )
    return data


def format_review_body(consensus: dict[str, Any]) -> str:
    lines = [
        "### Autonomous Multi-Agent Review Gate: APPROVED",
        "",
        f"- **Verified `head_sha`**: `{consensus['head_sha']}`",
        f"- **Review Cycle**: `{consensus['cycle']}`",
        "- **Layer 1 Deterministic Gate**: `PASS`",
        "",
        "| Specialist Reviewer | Model | Verdict | Findings |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for role, info in sorted((consensus.get("reviewers") or {}).items()):
        lines.append(
            f"| `{role}` | `{info.get('model', 'unknown')}` | `{info.get('verdict')}` | {info.get('finding_count', 0)} |"
        )
    if consensus.get("requires_human_merge"):
        touched = ", ".join(f"`{p}`" for p in (consensus.get("protected_paths_touched") or []))
        lines.extend(
            [
                "",
                f"> **Human merge required**: Protected path(s) modified ({touched or 'protected'}) with `allow_protected_path_automerge=false`. Automerge is disabled.",
            ]
        )
    return "\n".join(lines)


def github_post(url: str, token: str, payload: dict[str, Any]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "autonomous-swe-reviewer-app",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _run_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False)


def _fetch_pr_via_gh(repo_slug: str, pr_number: int) -> dict[str, Any]:
    proc = _run_gh(
        [
            "pr",
            "view",
            str(pr_number),
            "-R",
            repo_slug,
            "--json",
            "headRefOid,author,reviewDecision,mergeStateStatus,url",
        ]
    )
    if proc.returncode != 0:
        raise RuntimeError(f"gh pr view failed: {proc.stderr.strip() or proc.stdout.strip()}")
    return json.loads(proc.stdout)


def _fetch_login_via_gh() -> str:
    proc = _run_gh(["api", "user", "--jq", ".login"])
    if proc.returncode != 0:
        raise RuntimeError(f"gh api user failed (run `gh auth login`): {proc.stderr.strip()}")
    return proc.stdout.strip()


def _cmd_approve_via_gh(args: argparse.Namespace, consensus: dict[str, Any], body: str) -> int:
    if args.gh_pr_json:
        pr_info = json.loads(Path(args.gh_pr_json).read_text(encoding="utf-8"))
    else:
        pr_info = _fetch_pr_via_gh(args.repo_slug, args.pr)

    pr_head = str(pr_info.get("headRefOid") or "").strip()
    if pr_head and pr_head.lower() != args.head_sha.lower():
        raise ValueError(
            f"PR #{args.pr} headRefOid ({pr_head}) != verified consensus head_sha ({args.head_sha})"
        )

    author_raw = pr_info.get("author")
    pr_author = (
        str(author_raw.get("login") or "").strip()
        if isinstance(author_raw, dict)
        else str(author_raw or "").strip()
    )
    gh_user = args.gh_user.strip() if args.gh_user else _fetch_login_via_gh()
    review_decision = str(pr_info.get("reviewDecision") or "").strip().upper()
    pr_url = str(pr_info.get("url") or "")

    same_author = bool(pr_author and gh_user and pr_author.lower() == gh_user.lower())
    requires_human_merge = bool(consensus.get("requires_human_merge", False))
    review_flag = "--comment" if (same_author or requires_human_merge) else "--approve"

    if args.dry_run:
        mode = "protected_path_human_handoff" if requires_human_merge else ("gh_comment_handoff" if same_author else "gh_approve")
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "mode": mode,
                    "requires_human_merge": requires_human_merge,
                    "gh_user": gh_user,
                    "pr_author": pr_author,
                    "review_decision": review_decision,
                    "gh_command": ["gh", "pr", "review", str(args.pr), "-R", args.repo_slug, review_flag, "--body-file", "<file>"],
                    "body": body,
                },
                indent=2,
            )
        )
        return 0

    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tmp:
        tmp.write(body + "\n")
        body_path = Path(tmp.name)

    try:
        proc = _run_gh(["pr", "review", str(args.pr), "-R", args.repo_slug, review_flag, "--body-file", str(body_path)])
    finally:
        body_path.unlink(missing_ok=True)

    if proc.returncode != 0:
        print(f"ERROR: gh pr review {review_flag} failed: {proc.stderr.strip() or proc.stdout.strip()}", file=sys.stderr)
        return 1

    if requires_human_merge or (same_author and review_decision == "REVIEW_REQUIRED"):
        hint = (
            "Posted consensus report via gh CLI; protected paths were modified with allow_protected_path_automerge=false so a human must review and merge."
            if requires_human_merge
            else "Posted consensus report via gh CLI; branch protection requires an external reviewer to approve/merge."
        )
        print(
            json.dumps(
                {
                    "approved": False,
                    "mode": "human_handoff",
                    "status": "READY_FOR_HUMAN_MERGE",
                    "requires_human_merge": requires_human_merge,
                    "gh_user": gh_user,
                    "pr_author": pr_author,
                    "pr_url": pr_url,
                    "head_sha": args.head_sha,
                    "next": {
                        "action": "HANDOFF_HUMAN_MERGE",
                        "hint": hint,
                    },
                },
                indent=2,
            )
        )
        return 0

    mode = "gh_comment_merge_ready" if same_author else "gh_approve"
    print(
        json.dumps(
            {
                "approved": True,
                "mode": mode,
                "status": "READY_TO_MERGE",
                "gh_user": gh_user,
                "pr_author": pr_author,
                "pr_url": pr_url,
                "head_sha": args.head_sha,
                "next": {
                    "action": "MERGE_PR",
                    "hint": f"Consensus verified via gh CLI ({mode}); run `gh pr merge {args.pr} -R {args.repo_slug}` to merge.",
                },
            },
            indent=2,
        )
    )
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    consensus = validate_consensus(Path(args.consensus), args.head_sha)
    body = format_review_body(consensus)

    reviewer_token = os.environ.get("GITHUB_REVIEWER_TOKEN", "").strip()
    builder_token = os.environ.get("GITHUB_BUILDER_TOKEN", "").strip()

    # Optional dual-identity GitHub App path when GITHUB_REVIEWER_TOKEN is explicitly provided
    if reviewer_token:
        if builder_token and reviewer_token == builder_token:
            print(
                "ERROR: GITHUB_REVIEWER_TOKEN must be a distinct identity from GITHUB_BUILDER_TOKEN",
                file=sys.stderr,
            )
            return 1

        requires_human_merge = bool(consensus.get("requires_human_merge", False))
        review_url = f"{args.api_base}/repos/{args.repo_slug}/pulls/{args.pr}/reviews"
        review_event = "COMMENT" if requires_human_merge else "APPROVE"
        review_payload = {"commit_id": args.head_sha, "event": review_event, "body": body}
        status_url = f"{args.api_base}/repos/{args.repo_slug}/statuses/{args.head_sha}"
        status_payload = {
            "state": "success",
            "context": args.status_context,
            "description": (
                f"All {len(consensus.get('reviewers', {}))} isolated reviewers approved cycle {consensus['cycle']} (human merge required)"
                if requires_human_merge
                else f"All {len(consensus.get('reviewers', {}))} isolated reviewers approved cycle {consensus['cycle']}"
            ),
        }

        if args.dry_run:
            print(
                json.dumps(
                    {
                        "dry_run": True,
                        "mode": "reviewer_token",
                        "requires_human_merge": requires_human_merge,
                        "review_request": {"url": review_url, "payload": review_payload},
                        "status_request": {"url": status_url, "payload": status_payload},
                    },
                    indent=2,
                )
            )
            return 0

        try:
            review_resp = github_post(review_url, reviewer_token, review_payload)
            status_resp = github_post(status_url, reviewer_token, status_payload)
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            print(f"ERROR: GitHub API returned HTTP {exc.code}: {err_body}", file=sys.stderr)
            return 1

        print(
            json.dumps(
                {
                    "approved": not requires_human_merge,
                    "mode": "reviewer_token",
                    "status": "READY_FOR_HUMAN_MERGE" if requires_human_merge else "READY_TO_MERGE",
                    "requires_human_merge": requires_human_merge,
                    "review_id": review_resp.get("id"),
                    "status_id": status_resp.get("id"),
                    "head_sha": args.head_sha,
                    "next": (
                        {
                            "action": "HANDOFF_HUMAN_MERGE",
                            "hint": "Posted consensus comment; protected paths require human review and merge.",
                        }
                        if requires_human_merge
                        else {"action": "MERGE_PR", "hint": "Reviewer token approval posted; run gh pr merge."}
                    ),
                },
                indent=2,
            )
        )
        return 0

    # Default path: check PR status and publish consensus directly via `gh` CLI
    if args.dry_run and not args.gh_pr_json:
        review_url = f"{args.api_base}/repos/{args.repo_slug}/pulls/{args.pr}/reviews"
        review_payload = {"commit_id": args.head_sha, "event": "APPROVE", "body": body}
        print(
            json.dumps(
                {
                    "dry_run": True,
                    "mode": "gh_cli",
                    "review_request": {"url": review_url, "payload": review_payload},
                },
                indent=2,
            )
        )
        return 0

    return _cmd_approve_via_gh(args, consensus, body)


def main() -> int:
    parser = argparse.ArgumentParser(description="Autonomous GitHub PR Review & Merge Readiness CLI (gh-first)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_app = sub.add_parser("approve")
    p_app.add_argument("--repo-slug", required=True)
    p_app.add_argument("--pr", required=True, type=int)
    p_app.add_argument("--head-sha", required=True)
    p_app.add_argument("--consensus", required=True)
    p_app.add_argument("--status-context", default="autonomous-review-gate")
    p_app.add_argument("--api-base", default="https://api.github.com")
    p_app.add_argument("--gh-pr-json", default=None, help="Optional offline PR metadata JSON for testing")
    p_app.add_argument("--gh-user", default="", help="Optional authenticated gh login override for testing")
    p_app.add_argument("--dry-run", action="store_true")
    p_app.set_defaults(func=cmd_approve)

    args = parser.parse_args()
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
