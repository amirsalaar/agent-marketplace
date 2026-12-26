#!/usr/bin/env python3
"""Tier 1 PreToolUse Hook (Bash / run_command): Merge, Approval & Git Safety Gate."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    allow,
    block,
    detect_protocol,
    extract_tool_call,
    find_active_run,
    find_repo_root,
    git_head_sha,
    load_repo_profile,
    read_hook_event,
)

SHELL_TOOLS = {"bash", "run_command", "shell", "exec_command", "terminal"}
PR_LOCKED_PHASES = {"VERIFY_PR", "REVIEW", "PR_CI_WATCH", "REVIEW_GATE", "APPROVE_MERGE"}
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
GIT_GLOBAL_VALUE_FLAGS = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--super-prefix",
    "--config-env",
}
GIT_COMMIT_VALUE_FLAGS = {"-m", "--message", "-F", "--file", "-C", "-c", "--author", "--date", "-t", "--template", "--cleanup", "-u", "--untracked-files", "-S", "--gpg-sign"}
GIT_PUSH_VALUE_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec", "--force-with-lease", "--force-if-includes"}


def _split_shell_segments(cmd: str) -> list[list[str]]:
    """Tokenize a shell command into individual command argv segments safely."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";|&")
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = cmd.split()

    segments: list[list[str]] = []
    cur: list[str] = []
    for tok in tokens:
        if tok in (";", "&&", "||", "|", "&", "\n"):
            if cur:
                segments.append(cur)
                cur = []
        else:
            cur.append(tok)
    if cur:
        segments.append(cur)
    return segments


def _strip_leading_env_and_wrappers(tokens: list[str]) -> list[str]:
    idx = 0
    while idx < len(tokens):
        t = tokens[idx]
        if ENV_ASSIGN_RE.match(t) or t in ("env", "command", "builtin", "nohup"):
            idx += 1
            continue
        break
    return tokens[idx:]


def _parse_git_command(tokens: list[str]) -> tuple[str | None, list[str]]:
    """Extract (subcommand, subcommand_args) handling git global flags like -C and -c."""
    if not tokens or Path(tokens[0]).name != "git":
        return None, []
    idx = 1
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--":
            idx += 1
            break
        if tok in GIT_GLOBAL_VALUE_FLAGS:
            idx += 2
            continue
        if any(tok.startswith(f"{flag}=") for flag in GIT_GLOBAL_VALUE_FLAGS if flag.startswith("--")):
            idx += 1
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        return tok, tokens[idx + 1 :]
    return None, []


def _parse_gh_pr_command(tokens: list[str]) -> tuple[str | None, list[str]]:
    if len(tokens) >= 3 and Path(tokens[0]).name == "gh" and tokens[1] == "pr":
        return tokens[2], tokens[3:]
    return None, []


def _commit_has_flag(args: list[str], long_flags: set[str], short_chars: set[str]) -> bool:
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            break
        if tok in long_flags:
            return True
        if tok in GIT_COMMIT_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("--"):
            if tok.split("=", 1)[0] in long_flags:
                return True
            idx += 1
            continue
        if tok.startswith("-") and len(tok) > 1:
            # Handle combined short flags like -anm or -n; stop before flag value chars like -mfoo
            for ch in tok[1:]:
                if ch in short_chars:
                    return True
                if f"-{ch}" in GIT_COMMIT_VALUE_FLAGS:
                    break
        idx += 1
    return False


def _push_violations(args: list[str], default_branch: str) -> str | None:
    positionals: list[str] = []
    idx = 0
    while idx < len(args):
        tok = args[idx]
        if tok == "--":
            positionals.extend(args[idx + 1 :])
            break
        if tok in ("--force", "-f", "--force-with-lease") or tok.startswith("--force-with-lease="):
            return "Blocked force push during an active autonomous-swe run."
        if tok in ("--tags", "--delete", "-d"):
            return "Blocked pushing tags or deleting remote branches during an active autonomous-swe run."
        if tok in GIT_PUSH_VALUE_FLAGS:
            idx += 2
            continue
        if tok.startswith("-") and not tok.startswith("--") and len(tok) > 1:
            flags = set(tok[1:])
            if "f" in flags:
                return "Blocked force push during an active autonomous-swe run."
            if "d" in flags:
                return "Blocked pushing tags or deleting remote branches during an active autonomous-swe run."
            idx += 1
            continue
        if tok.startswith("--"):
            idx += 1
            continue
        positionals.append(tok)
        idx += 1

    # Check refspecs after remote (positionals[1:]) for :delete refspec or direct push to default_branch
    if len(positionals) >= 2:
        remote = positionals[0]
        for refspec in positionals[1:]:
            if refspec.startswith(":"):
                return "Blocked pushing tags or deleting remote branches during an active autonomous-swe run."
            dst = refspec.split(":", 1)[-1].lstrip("+")
            if dst in (default_branch, f"refs/heads/{default_branch}") and remote == "origin":
                return (
                    f"Blocked direct push to default branch '{default_branch}'. "
                    "Push feature branch and merge through the autonomous review gate."
                )
    return None


def _consensus_approved_for_head(
    run_dir: Path,
    head_sha: str | None,
    *,
    for_merge: bool = False,
) -> tuple[bool, str]:
    consensus_path = run_dir / "reviews" / "consensus.json"
    if not consensus_path.is_file():
        return False, "Missing reviews/consensus.json (run gate_layer1.py and aggregate_reviews.py first)."
    try:
        data = json.loads(consensus_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Invalid reviews/consensus.json: {exc}"
    if data.get("decision") != "APPROVE":
        return False, f"consensus.json decision is {data.get('decision')!r}, not 'APPROVE'."
    if not head_sha:
        return False, "Could not resolve current git HEAD SHA."
    if str(data.get("head_sha", "")).lower() != head_sha.lower():
        return (
            False,
            f"Stale consensus: consensus.head_sha ({data.get('head_sha')}) != HEAD ({head_sha}). Re-run Layer 1 + Reviewer panel.",
        )
    if for_merge and bool(data.get("requires_human_merge", False)):
        touched = data.get("protected_paths_touched") or []
        return (
            False,
            f"consensus.json requires human merge because protected paths were modified ({touched}) with allow_protected_path_automerge=false.",
        )
    return True, "OK"


def main() -> int:
    event = read_hook_event()
    protocol = detect_protocol(event)
    tool_name, tool_input, cwd = extract_tool_call(event)

    if tool_name and tool_name not in SHELL_TOOLS:
        return allow(protocol, "PreToolUse")

    cmd = str(tool_input.get("command") or tool_input.get("CommandLine") or tool_input.get("cmd") or "").strip()
    if not cmd:
        return allow(protocol, "PreToolUse")

    repo_root = find_repo_root(cwd)
    if repo_root is None:
        return allow(protocol, "PreToolUse")

    active = find_active_run(repo_root)
    if active is None:
        return allow(protocol, "PreToolUse")
    run_dir, state = active

    profile = load_repo_profile(repo_root)
    default_branch = str((profile.get("project") or {}).get("default_branch") or state.get("base_branch") or "main")
    pr_locked = bool(state.get("phase") in PR_LOCKED_PHASES or state.get("pr_number"))

    for raw_seg in _split_shell_segments(cmd):
        seg = _strip_leading_env_and_wrappers(raw_seg)
        if not seg:
            continue

        git_sub, git_args = _parse_git_command(seg)
        if git_sub == "commit":
            if _commit_has_flag(git_args, {"--no-verify"}, {"n"}):
                return block("Blocked 'git commit --no-verify'. Never bypass pre-commit or verification hooks.", protocol)
            if pr_locked and _commit_has_flag(git_args, {"--amend"}, set()):
                return block(
                    "Blocked 'git commit --amend' after PR open. Use 'pr_steward.py safe-merge-base' to forward-merge by exact SHA without rewriting pushed history.",
                    protocol,
                )
        elif git_sub == "reset":
            if "--hard" in git_args:
                return block("Blocked 'git reset --hard' during an active autonomous-swe run to preserve auditability.", protocol)
        elif git_sub == "rebase" and pr_locked:
            return block(
                "Blocked 'git rebase' after PR open. Use 'pr_steward.py safe-merge-base' to forward-merge by exact SHA without rewriting pushed history.",
                protocol,
            )
        elif git_sub == "push":
            err = _push_violations(git_args, default_branch)
            if err:
                return block(err, protocol)

        gh_sub, gh_args = _parse_gh_pr_command(seg)
        if gh_sub == "review" and ("--approve" in gh_args or "-a" in gh_args):
            head_sha = git_head_sha(repo_root)
            ok, detail = _consensus_approved_for_head(run_dir, head_sha)
            if not ok:
                return block(f"Blocked unverified 'gh pr review --approve': {detail}", protocol)
        elif gh_sub == "merge":
            head_sha = git_head_sha(repo_root)
            ok, detail = _consensus_approved_for_head(run_dir, head_sha, for_merge=True)
            if not ok:
                return block(f"Blocked PR merge: {detail}", protocol)

    return allow(protocol, "PreToolUse")


if __name__ == "__main__":
    raise SystemExit(main())
