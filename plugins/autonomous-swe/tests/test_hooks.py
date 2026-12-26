#!/usr/bin/env python3
"""Integration tests for Tier 1 (PreToolUse) and Tier 2 (PostToolUse, SessionStart) hooks."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
HOOKS_DIR = PLUGIN_ROOT / "hooks"
SCRIPTS_DIR = PLUGIN_ROOT / "skills" / "autonomous-swe" / "scripts"
TEMPLATES_DIR = PLUGIN_ROOT / "skills" / "autonomous-swe" / "templates"


def run_hook(
    hook_script: str,
    payload: dict,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, str(HOOKS_DIR / hook_script)],
        input=json.dumps(payload),
        env=merged_env,
        capture_output=True,
        text=True,
    )


def init_repo_with_run(repo: Path, run_id: str = "run-hooks") -> tuple[Path, str]:
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.email", "hook@example.com"], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "config", "user.name", "Hook Tester"], cwd=str(repo), capture_output=True, check=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (repo / ".agent").mkdir(parents=True, exist_ok=True)
    profile_text = (TEMPLATES_DIR / "repo-profile.yaml").read_text(encoding="utf-8").replace(
        'validate_diagrams: ""',
        'validate_diagrams: "python3 -c \'import sys; sys.exit(0)\'"',
    )
    (repo / ".agent" / "repo-profile.yaml").write_text(profile_text, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), capture_output=True, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo), capture_output=True, check=True)
    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=str(repo), capture_output=True, text=True, check=True
    ).stdout.strip()

    subprocess.run(
        [
            sys.executable, str(SCRIPTS_DIR / "orchestrator.py"), "init",
            "--repo", str(repo), "--run-id", run_id, "--task", "Hook test task",
        ],
        capture_output=True,
        check=True,
    )
    return repo / ".agent" / "runs" / run_id, head_sha


class TestAutonomousSweHooks(unittest.TestCase):
    def test_hook_manifests_valid_and_contained(self) -> None:
        portable = json.loads((PLUGIN_ROOT / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("hooks", portable)
        for entries in portable["hooks"].values():
            for item in entries:
                cmd = item["command"]
                self.assertTrue(cmd.startswith("./hooks/"), f"Command must start with ./hooks/: {cmd}")
                target = (PLUGIN_ROOT / cmd[2:]).resolve()
                self.assertTrue(target.is_file(), f"Missing hook script: {target}")

        claude_hooks = json.loads((HOOKS_DIR / "hooks.json").read_text(encoding="utf-8"))
        self.assertIn("SessionStart", claude_hooks["hooks"])
        self.assertIn("PreToolUse", claude_hooks["hooks"])
        self.assertIn("PostToolUse", claude_hooks["hooks"])

    def test_noop_without_active_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "plain"
            repo.mkdir()
            r1 = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": "git push --force"}, "cwd": str(repo)})
            r2 = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "a.ts"), "content": "it.skip('x', ()=>{})"}, "cwd": str(repo)})
            r3 = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "plan.json")}, "cwd": str(repo)})
            self.assertEqual(r1.returncode, 0)
            self.assertEqual(r2.returncode, 0)
            self.assertEqual(r3.returncode, 0)

    def test_tier1_pre_bash_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            run_dir, head_sha = init_repo_with_run(repo)

            for bad_cmd in (
                "git commit -m 'x' --no-verify",
                "git -C subdir commit -m 'x' --no-verify",
                "git reset --hard HEAD~1",
                "git push --force origin feat",
                "git -C subdir push --force origin feat",
                "git push --tags origin",
                "git push origin --delete feat",
                "git push origin main",
                "gh pr review 12 --approve",
                "gh pr merge 12 --squash",
            ):
                res = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": bad_cmd}, "cwd": str(repo)})
                self.assertEqual(res.returncode, 2, f"Expected block for: {bad_cmd}")

            # Commit message mentioning '-n' flag must NOT false-positive as --no-verify
            ok_msg = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": 'git commit -m "fix -n flag parsing"'}, "cwd": str(repo)})
            self.assertEqual(ok_msg.returncode, 0, ok_msg.stderr)

            # Post-PR phases block git rebase and git commit --amend
            state_path = run_dir / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["phase"] = "PR_CI_WATCH"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            for pr_bad in ("git rebase origin/main", "git commit --amend --no-edit"):
                res = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": pr_bad}, "cwd": str(repo)})
                self.assertEqual(res.returncode, 2, f"Expected post-PR block for: {pr_bad}")

            # Write stale consensus -> still blocked
            consensus_path = run_dir / "reviews" / "consensus.json"
            consensus_path.write_text(json.dumps({"decision": "APPROVE", "head_sha": "0000000"}), encoding="utf-8")
            stale = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12"}, "cwd": str(repo)})
            self.assertEqual(stale.returncode, 2)

            # Write exact HEAD consensus -> both gh pr review --approve and gh pr merge allowed
            consensus_path.write_text(json.dumps({"decision": "APPROVE", "head_sha": head_sha}), encoding="utf-8")
            ok_rev = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": "gh pr review 12 --approve"}, "cwd": str(repo)})
            self.assertEqual(ok_rev.returncode, 0, ok_rev.stderr)
            ok = run_hook("pre_bash_guard.py", {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12"}, "cwd": str(repo)})
            self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_tier1_pre_edit_guard_roles_scopes_and_antichat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            run_dir, _ = init_repo_with_run(repo)
            state_path = run_dir / "state.json"

            # PLANNING phase: blocks source edits, allows .agent/runs/<id>/ artifacts
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["phase"] = "PLANNING"
            state_path.write_text(json.dumps(state), encoding="utf-8")

            b_src = run_hook("pre_edit_guard.py", {"tool_name": "Edit", "tool_input": {"file_path": str(repo / "src/app.ts"), "new_string": "export const x = 2;"}, "cwd": str(repo)})
            self.assertEqual(b_src.returncode, 2)
            ok_art = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(run_dir / "design.md"), "content": "# Design"}, "cwd": str(repo)})
            self.assertEqual(ok_art.returncode, 0)

            # EXECUTION phase with single IN_PROGRESS task T1 scoped to src/a.ts
            (run_dir / "plan.json").write_text(json.dumps({
                "run_id": "run-hooks", "size": "S", "summary": "Scoped test",
                "tasks": [{"id": "T1", "title": "A", "depends_on": [], "files_in_scope": ["src/a.ts"], "acceptance_criteria": ["ac"], "verify_cmd": "true"}],
            }), encoding="utf-8")
            state["phase"] = "EXECUTION"
            state["tasks"] = {"T1": {"status": "IN_PROGRESS", "attempts": 0}}
            state_path.write_text(json.dumps(state), encoding="utf-8")

            ok_in = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/a.ts"), "content": "export const a = 1;"}, "cwd": str(repo)})
            self.assertEqual(ok_in.returncode, 0, ok_in.stderr)
            b_out = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/b.ts"), "content": "export const b = 2;"}, "cwd": str(repo)})
            self.assertEqual(b_out.returncode, 2)

            # Inline anti-cheating & secrets & protected paths
            b_skip = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/a.ts"), "content": "it.skip('x', () => {});"}, "cwd": str(repo)})
            self.assertEqual(b_skip.returncode, 2)
            b_ts = run_hook("pre_edit_guard.py", {"tool_name": "Edit", "tool_input": {"file_path": str(repo / "src/a.ts"), "new_string": "// @ts-ignore\nconst a = 1;"}, "cwd": str(repo)})
            self.assertEqual(b_ts.returncode, 2)
            b_sec = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/a.ts"), "content": "const k = 'AKIAIOSFODNN7EXAMPLE';"}, "cwd": str(repo)})
            self.assertEqual(b_sec.returncode, 2)
            b_prot = run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / ".github/workflows/ci.yml"), "content": "name: ci"}, "cwd": str(repo)})
            self.assertEqual(b_prot.returncode, 2)

            # Parallel IN_PROGRESS tasks (T1 & T2) still enforce files_in_scope via worktree path without env var
            (run_dir / "plan.json").write_text(json.dumps({
                "run_id": "run-hooks", "size": "M", "summary": "Parallel scoped test",
                "tasks": [
                    {"id": "T1", "title": "A", "depends_on": [], "files_in_scope": ["src/a.ts"], "acceptance_criteria": ["ac"], "verify_cmd": "true"},
                    {"id": "T2", "title": "B", "depends_on": [], "files_in_scope": ["src/b.ts"], "acceptance_criteria": ["ac"], "verify_cmd": "true"},
                ],
            }), encoding="utf-8")
            state["tasks"] = {
                "T1": {"status": "IN_PROGRESS", "attempts": 0},
                "T2": {"status": "IN_PROGRESS", "attempts": 0},
            }
            state_path.write_text(json.dumps(state), encoding="utf-8")
            wt_t1 = repo / ".agent" / "worktrees" / "run-hooks" / "T1"
            ok_wt = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(wt_t1 / "src/a.ts"), "content": "export const a = 1;"}, "cwd": str(wt_t1)},
                env={"AUTONOMOUS_SWE_TASK_ID": ""},
            )
            self.assertEqual(ok_wt.returncode, 0, ok_wt.stderr)
            b_wt_cross = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(wt_t1 / "src/b.ts"), "content": "export const b = 2;"}, "cwd": str(wt_t1)},
                env={"AUTONOMOUS_SWE_TASK_ID": ""},
            )
            self.assertEqual(b_wt_cross.returncode, 2)

            # DOCS_SYNC phase: allows README.md (including mentioning `# noqa`), still blocks secrets and src/a.ts
            state["phase"] = "DOCS_SYNC"
            state_path.write_text(json.dumps(state), encoding="utf-8")
            self.assertEqual(run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "README.md"), "content": "# Avoid `# noqa` and `it.skip(`"}, "cwd": str(repo)}).returncode, 0)
            self.assertEqual(run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "README.md"), "content": "Key AKIAIOSFODNN7EXAMPLE"}, "cwd": str(repo)}).returncode, 2)
            self.assertEqual(run_hook("pre_edit_guard.py", {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/a.ts"), "content": "x"}, "cwd": str(repo)}).returncode, 2)

    def test_tier2_post_write_sync_and_session_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            xdg = Path(tmp) / "xdg"
            run_dir, head_sha = init_repo_with_run(repo)

            # SessionStart: reports unconfigured warning + active run resume banner
            ss = run_hook(
                "session_start.py",
                {"cwd": str(repo)},
                env={"XDG_CONFIG_HOME": str(xdg), "AUTONOMOUS_SWE_CONFIG": ""},
            )
            self.assertEqual(ss.returncode, 0, ss.stderr)
            ctx = json.loads(ss.stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Not configured", ctx)
            self.assertIn("Active run detected: `run-hooks`", ctx)

            # SessionStart with configured workflow skill surfaces it in context
            fake_home = Path(tmp) / "home"
            fake_bin = Path(tmp) / "bin"
            fake_bin.mkdir()
            for b in ("claude",):
                cli = fake_bin / b
                cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                cli.chmod(0o755)
            wf_dir = repo / ".agents" / "skills" / "linear-sync"
            wf_dir.mkdir(parents=True)
            (wf_dir / "SKILL.md").write_text("---\nname: linear-sync\n---\n", encoding="utf-8")
            (xdg / "autonomous-swe").mkdir(parents=True)
            (xdg / "autonomous-swe" / "config.json").write_text(
                json.dumps({
                    "config_version": 1,
                    "harnesses": {"enabled": ["claude"], "primary": "claude"},
                    "workflow_skills": [{"name": "linear-sync", "path": None, "purpose": "Linear"}],
                    "roles": {
                        "planner": {"harness": "claude", "model": "claude-opus-4-6", "reasoning_effort": "medium"},
                        "executor": {"harness": "claude", "model": "claude-sonnet-4-6", "reasoning_effort": "medium"},
                        "reviewer": {"harness": "claude", "model": "claude-opus-4-6", "reasoning_effort": "high", "distinct_from_executor": True},
                    },
                }),
                encoding="utf-8",
            )
            ss_wf = run_hook(
                "session_start.py",
                {"cwd": str(repo)},
                env={"XDG_CONFIG_HOME": str(xdg), "HOME": str(fake_home), "PATH": str(fake_bin), "AUTONOMOUS_SWE_CONFIG": ""},
            )
            self.assertEqual(ss_wf.returncode, 0, ss_wf.stderr)
            ctx_wf = json.loads(ss_wf.stdout)["hookSpecificOutput"]["additionalContext"]
            self.assertIn("Configured workflow skills (load and follow): `linear-sync`", ctx_wf)
            self.assertIn("planner=claude/claude-opus-4-6[effort=medium]", ctx_wf)
            self.assertIn("executor=claude/claude-sonnet-4-6[effort=medium]", ctx_wf)

            # PostToolUse: valid plan.json auto-validates & syncs tasks into state.json
            plan_path = run_dir / "plan.json"
            plan_path.write_text(json.dumps({
                "run_id": "run-hooks", "size": "S", "summary": "Auto sync test",
                "tasks": [{"id": "T1", "title": "A", "depends_on": [], "files_in_scope": ["src/app.ts"], "acceptance_criteria": ["ac1"], "verify_cmd": "true"}],
            }), encoding="utf-8")
            p_res = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(plan_path)}, "cwd": str(repo)})
            self.assertEqual(p_res.returncode, 0)
            self.assertIn("validated and synced", p_res.stdout)
            state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            self.assertIn("T1", state["tasks"])

            # PostToolUse: BLOCKED_REPLAN task result auto-routes to PLANNING
            state["phase"] = "EXECUTION"
            state["head_sha"] = head_sha
            (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            t_res_path = run_dir / "tasks" / "T1-result.json"
            t_res_path.write_text(json.dumps({
                "run_id": "run-hooks", "task_id": "T1", "status": "BLOCKED_REPLAN",
                "files_changed": [], "commands_run": [], "summary": "Need schema", "replan_reason": "Missing col",
            }), encoding="utf-8")
            t_hook = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(t_res_path)}, "cwd": str(repo)})
            self.assertEqual(t_hook.returncode, 0)
            updated = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            self.assertEqual(updated["phase"], "PLANNING")
            self.assertEqual(updated["counters"]["replans"], 1)

            # PostToolUse: 2nd blind review (core + tests) auto-triggers aggregate_reviews.py -> consensus.json
            c1 = run_dir / "reviews" / "cycle-1"
            c1.mkdir(parents=True, exist_ok=True)
            (c1 / "gate-layer1.json").write_text(json.dumps({"head_sha": head_sha, "status": "PASS", "violations": []}), encoding="utf-8")
            for role in ("core", "tests"):
                (c1 / f"{role}.json").write_text(json.dumps({
                    "head_sha": head_sha, "cycle": 1, "reviewer": role, "model": "gemini-3.1-pro",
                    "verdict": "APPROVE", "summary": "Clean", "findings": [],
                }), encoding="utf-8")
            r_hook = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(c1 / "tests.json")}, "cwd": str(repo)})
            self.assertEqual(r_hook.returncode, 0)
            self.assertIn("Auto-aggregation result", r_hook.stdout)
            consensus = json.loads((run_dir / "reviews" / "consensus.json").read_text(encoding="utf-8"))
            self.assertEqual(consensus["decision"], "APPROVE")

            # PostToolUse: diagram edit triggers validate_diagrams (shell=False)
            diag = repo / "docs" / "architecture" / "flow.mmd"
            diag.parent.mkdir(parents=True, exist_ok=True)
            diag.write_text("flowchart LR\n  A --> B\n", encoding="utf-8")
            d_hook = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(diag)}, "cwd": str(repo)})
            self.assertEqual(d_hook.returncode, 0)
            self.assertIn("Diagram validation PASSED", d_hook.stdout)

            # PostToolUse: shell metacharacters in validate_diagrams are refused (never shell=True)
            pwned = Path(tmp) / "pwned.txt"
            prof_path = repo / ".agent" / "repo-profile.yaml"
            prof_path.write_text(
                prof_path.read_text(encoding="utf-8").replace(
                    'validate_diagrams: "python3 -c \'import sys; sys.exit(0)\'"',
                    f'validate_diagrams: "true && touch {pwned}"',
                ),
                encoding="utf-8",
            )
            d_bad = run_hook("post_write_sync.py", {"tool_name": "Write", "tool_input": {"file_path": str(diag)}, "cwd": str(repo)})
            self.assertEqual(d_bad.returncode, 0)
            self.assertIn("shell metacharacters", d_bad.stdout)
            self.assertFalse(pwned.exists())

    def test_antigravity_protojson_protocol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            xdg = Path(tmp) / "xdg"
            run_dir, _ = init_repo_with_run(repo)

            # SessionStart -> injectSteps protojson
            ss = run_hook(
                "session_start.py",
                {
                    "conversationId": "conv-1",
                    "hookEventName": "SessionStart",
                    "workspacePaths": [str(repo)],
                },
                env={"XDG_CONFIG_HOME": str(xdg), "AUTONOMOUS_SWE_CONFIG": ""},
            )
            self.assertEqual(ss.returncode, 0, ss.stderr)
            ss_out = json.loads(ss.stdout)
            self.assertIn("injectSteps", ss_out)
            sys_msg = ss_out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Active run detected", sys_msg)

            # PreToolUse run_command deny -> exit 0 + stdout {"decision": "deny"}
            deny_bash = run_hook(
                "pre_bash_guard.py",
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(repo),
                    "toolCall": {
                        "id": "call-1",
                        "name": "run_command",
                        "args": {"CommandLine": "git push --force origin feat"},
                    },
                },
            )
            self.assertEqual(deny_bash.returncode, 0)
            self.assertEqual(json.loads(deny_bash.stdout)["decision"], "deny")

            # PreToolUse edit_file deny on test skip -> exit 0 + stdout {"decision": "deny"}
            deny_edit = run_hook(
                "pre_edit_guard.py",
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(repo),
                    "toolCall": {
                        "id": "call-2",
                        "name": "edit_file",
                        "args": {
                            "Path": str(repo / "src/app.ts"),
                            "Replacement": "it.skip('bypass', () => {});",
                        },
                    },
                },
            )
            self.assertEqual(deny_edit.returncode, 0)
            self.assertEqual(json.loads(deny_edit.stdout)["decision"], "deny")

            # PreToolUse safe command -> exit 0 + stdout {"decision": "allow"}
            allow_bash = run_hook(
                "pre_bash_guard.py",
                {
                    "hookEventName": "PreToolUse",
                    "cwd": str(repo),
                    "toolCall": {
                        "id": "call-3",
                        "name": "run_command",
                        "args": {"CommandLine": "git status"},
                    },
                },
            )
            self.assertEqual(allow_bash.returncode, 0)
            self.assertEqual(json.loads(allow_bash.stdout)["decision"], "allow")

            # PostToolUse on invalid plan.json -> overwriteResult protojson
            bad_plan = run_dir / "plan.json"
            bad_plan.write_text(json.dumps({"run_id": "run-hooks", "size": "M", "summary": "broken", "tasks": []}), encoding="utf-8")
            post_bad = run_hook(
                "post_write_sync.py",
                {
                    "hookEventName": "PostToolUse",
                    "cwd": str(repo),
                    "toolCall": {
                        "id": "call-4",
                        "name": "write_file",
                        "args": {"Path": str(bad_plan)},
                    },
                },
            )
            self.assertEqual(post_bad.returncode, 0)
            self.assertIn("Auto-validation FAILED", json.loads(post_bad.stdout)["overwriteResult"])

    def test_cross_harness_adapter_installer_and_codex_toml(self) -> None:
        import tomllib

        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            codex_hooks = fake_home / ".codex" / "hooks.json"
            codex_hooks.parent.mkdir(parents=True, exist_ok=True)
            codex_hooks.write_text(
                json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "afplay /System/Library/Sounds/Funk.aiff"}]}]}}),
                encoding="utf-8",
            )

            inst = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "install_adapters.py"),
                    "install", "--harnesses", "antigravity,pi,codex", "--home", str(fake_home),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(inst.returncode, 0, inst.stderr)

            # Antigravity plugin layout
            agy_dir = fake_home / ".gemini" / "config" / "plugins" / "autonomous-swe"
            self.assertTrue((agy_dir / "plugin.json").is_symlink())
            agy_hooks = json.loads((agy_dir / "hooks.json").read_text(encoding="utf-8"))
            self.assertIn("autonomous-swe", agy_hooks)

            # Pi extension symlink
            pi_ext = fake_home / ".pi" / "agent" / "extensions" / "autonomous-swe-hooks.ts"
            self.assertTrue(pi_ext.is_symlink())

            # Codex TOML agents (6 consolidated v2.0 roles) parse cleanly with tomllib and hooks preserve existing Stop entry
            toml_files = sorted((fake_home / ".codex" / "agents").glob("swe-*.toml"))
            self.assertEqual(len(toml_files), 6)
            for tf in toml_files:
                parsed = tomllib.loads(tf.read_text(encoding="utf-8"))
                self.assertTrue(parsed["name"].startswith("swe-"))
                self.assertTrue(len(parsed["developer_instructions"]) > 20)

            merged_codex = json.loads(codex_hooks.read_text(encoding="utf-8"))
            self.assertIn("Stop", merged_codex["hooks"])
            self.assertIn("PreToolUse", merged_codex["hooks"])

            # Idempotence: second install adds 0 duplicate hooks
            inst2 = subprocess.run(
                [
                    sys.executable, str(SCRIPTS_DIR / "install_adapters.py"),
                    "install", "--harnesses", "codex", "--home", str(fake_home),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(inst2.returncode, 0)
            self.assertIn("merged 0 hook command(s)", inst2.stdout)

    def test_v18_planned_protected_path_edit_and_human_merge_bash_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            run_dir, head_sha = init_repo_with_run(repo)

            # Configure active EXECUTION task T1 scoped to a protected path (infra/prod/**)
            (run_dir / "plan.json").write_text(json.dumps({
                "run_id": "run-hooks", "size": "S", "summary": "Planned protected edit",
                "tasks": [{"id": "T1", "title": "Infra", "depends_on": [], "files_in_scope": ["infra/prod/deploy.yaml"], "acceptance_criteria": ["ok"], "verify_cmd": "true"}],
            }), encoding="utf-8")
            state_path = run_dir / "state.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            state["phase"] = "EXECUTION"
            state["tasks"] = {"T1": {"status": "IN_PROGRESS", "attempts": 0}}
            state_path.write_text(json.dumps(state), encoding="utf-8")

            # Default profile (allow_protected_path_edits_in_plan: false) blocks protected write
            blocked_default = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(repo / "infra/prod/deploy.yaml"), "content": "replicas: 3\n"}, "cwd": str(repo)},
            )
            self.assertEqual(blocked_default.returncode, 2)

            # Enabling allow_protected_path_edits_in_plan: true permits the in-scope protected write...
            profile_path = repo / ".agent" / "repo-profile.yaml"
            profile_path.write_text(
                profile_path.read_text(encoding="utf-8").replace(
                    "allow_protected_path_edits_in_plan: false",
                    "allow_protected_path_edits_in_plan: true",
                ),
                encoding="utf-8",
            )
            allowed_planned = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(repo / "infra/prod/deploy.yaml"), "content": "replicas: 3\n"}, "cwd": str(repo)},
            )
            self.assertEqual(allowed_planned.returncode, 0, allowed_planned.stderr)

            # ...while still blocking unplanned protected paths (e.g. .github/workflows/ci.yml)
            blocked_unplanned = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(repo / ".github/workflows/ci.yml"), "content": "name: ci"}, "cwd": str(repo)},
            )
            self.assertEqual(blocked_unplanned.returncode, 2)

            # pre_bash_guard blocks `gh pr merge` when consensus has requires_human_merge: true
            consensus_path = run_dir / "reviews" / "consensus.json"
            consensus_path.write_text(
                json.dumps({"decision": "APPROVE", "head_sha": head_sha, "requires_human_merge": True}),
                encoding="utf-8",
            )
            blocked_merge = run_hook(
                "pre_bash_guard.py",
                {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 12 --squash"}, "cwd": str(repo)},
            )
            self.assertEqual(blocked_merge.returncode, 2)
            ok_comment = run_hook(
                "pre_bash_guard.py",
                {"tool_name": "Bash", "tool_input": {"command": "gh pr review 12 --comment --body-file /tmp/body.md"}, "cwd": str(repo)},
            )
            self.assertEqual(ok_comment.returncode, 0, ok_comment.stderr)

    def test_v20_worktree_cwd_fallback_temp_files_done_terminal_and_fast_session_start(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            repo = tmp_path / "repo"
            repo.mkdir()
            run_dir, _ = init_repo_with_run(repo)

            # Create a simulated worktree directory inside .agent/worktrees/run-hooks/T1
            wt_t1 = repo / ".agent" / "worktrees" / "run-hooks" / "T1"
            wt_t1.mkdir(parents=True)
            (wt_t1 / ".git").write_text("gitdir: ../../../.git/worktrees/T1\n", encoding="utf-8")

            # Plan with two concurrent IN_PROGRESS tasks (T1 and T2) so cwd fallback is required
            (run_dir / "plan.json").write_text(
                json.dumps({
                    "run_id": "run-hooks",
                    "size": "M",
                    "summary": "Parallel scope test",
                    "tasks": [
                        {"id": "T1", "title": "A", "depends_on": [], "files_in_scope": ["src/a.py"], "acceptance_criteria": ["a"], "verify_cmd": "true"},
                        {"id": "T2", "title": "B", "depends_on": [], "files_in_scope": ["src/b.py"], "acceptance_criteria": ["b"], "verify_cmd": "true"},
                    ],
                }),
                encoding="utf-8",
            )
            state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
            state["phase"] = "IMPLEMENT"
            state["tasks"] = {
                "T1": {"status": "IN_PROGRESS", "dispatch_state": "RUNNING", "attempts": 0},
                "T2": {"status": "IN_PROGRESS", "dispatch_state": "RUNNING", "attempts": 0},
            }
            (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")

            # 1. Writing /tmp/commit_msg.txt while cwd is inside worktree T1 is ALLOWED during IMPLEMENT
            tmp_msg = Path("/tmp/autonomous_swe_test_commit_msg.txt")
            ok_tmp = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(tmp_msg), "content": "feat: implement T1\n"}, "cwd": str(wt_t1)},
            )
            self.assertEqual(ok_tmp.returncode, 0, ok_tmp.stderr)

            # 2. Writing a secret to /tmp/commit_msg.txt is STILL BLOCKED
            bad_secret_tmp = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(tmp_msg), "content": "AWS_KEY=AKIA1234567890ABCDEF\n"}, "cwd": str(wt_t1)},
            )
            self.assertEqual(bad_secret_tmp.returncode, 2)

            # 3. Editing out-of-scope repo file (src/b.py) from worktree T1 is BLOCKED via cwd fallback
            bad_scope = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(wt_t1 / "src/b.py"), "content": "x = 1\n"}, "cwd": str(wt_t1)},
            )
            self.assertEqual(bad_scope.returncode, 2)
            self.assertIn("T1", bad_scope.stderr)

            # 4. In-scope edit to src/a.py from worktree T1 is ALLOWED
            ok_scope = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(wt_t1 / "src/a.py"), "content": "x = 1\n"}, "cwd": str(wt_t1)},
            )
            self.assertEqual(ok_scope.returncode, 0, ok_scope.stderr)

            # 5. v2.0 read-only phases (PLAN, REVIEW) block source edits
            state["phase"] = "REVIEW"
            (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            blocked_review = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/a.py"), "content": "x = 2\n"}, "cwd": str(repo)},
            )
            self.assertEqual(blocked_review.returncode, 2)

            # 6. v2.0 DONE is terminal (hooks become no-op)
            state["phase"] = "DONE"
            (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
            noop_done = run_hook(
                "pre_edit_guard.py",
                {"tool_name": "Write", "tool_input": {"file_path": str(repo / "src/any.py"), "content": "x = 3\n"}, "cwd": str(repo)},
            )
            self.assertEqual(noop_done.returncode, 0, noop_done.stderr)

            # 7. session_start.py uses load_config_fast() and NEVER invokes live model-discovery CLIs
            xdg = tmp_path / "xdg"
            fake_home = tmp_path / "home"
            fake_home.mkdir()
            bin_dir = tmp_path / "bin"
            bin_dir.mkdir()
            probe_log = tmp_path / "cli_probes.log"
            for cli_name in ("claude", "codex", "agy"):
                p = bin_dir / cli_name
                p.write_text(f"#!/usr/bin/env bash\necho {cli_name} \"$@\" >> \"{probe_log}\"\nexit 0\n", encoding="utf-8")
                p.chmod(0o755)
            (xdg / "autonomous-swe").mkdir(parents=True)
            (xdg / "autonomous-swe" / "config.json").write_text(
                json.dumps({
                    "config_version": 1,
                    "harnesses": {"enabled": ["claude", "codex", "antigravity"], "primary": "claude"},
                    "roles": {
                        "planner": {"harness": "claude", "model": "claude-opus-4-6", "mode": "inline"},
                        "executor": {"harness": "codex", "model": "gpt-5.3-codex"},
                        "reviewer": {"harness": "antigravity", "model": "gemini-4-neon-high", "distinct_from_executor": True},
                    },
                }),
                encoding="utf-8",
            )
            ss = run_hook(
                "session_start.py",
                {"cwd": str(repo)},
                env={"XDG_CONFIG_HOME": str(xdg), "HOME": str(fake_home), "PATH": str(bin_dir), "AUTONOMOUS_SWE_CONFIG": ""},
            )
            self.assertEqual(ss.returncode, 0, ss.stderr)
            self.assertIn("planner=claude/claude-opus-4-6", ss.stdout)
            self.assertFalse(probe_log.exists(), "session_start.py should NOT invoke live model-discovery CLIs")


if __name__ == "__main__":
    unittest.main()
