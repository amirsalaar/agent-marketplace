import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import vendors

PROMPT = "You are The Contrarian. Assess the migration."
WORKDIR = "/tmp/council-run"
LAST = "/tmp/council-run/logs/seat-last.md"


def seat(cli, model, reasoning, seat_id="seat.x", provider=None):
    return {
        "id": seat_id,
        "vendor": "v",
        "lens": "contrarian",
        "resolved": {
            "cli": cli,
            "model": model,
            "reasoning": reasoning,
            "provider": provider,
        },
    }


class TestCodexArgv(unittest.TestCase):
    def setUp(self):
        built = vendors.build_argv(
            seat("codex", "gpt-5.6-terra", "xhigh", provider="azure"),
            PROMPT,
            WORKDIR,
            LAST,
        )
        self.argv = built["argv"]
        self.built = built

    def test_runs_exec_subcommand(self):
        self.assertEqual(self.argv[0], "codex")
        self.assertEqual(self.argv[1], "exec")

    def test_pins_model_and_effort(self):
        self.assertIn("-m", self.argv)
        self.assertEqual(self.argv[self.argv.index("-m") + 1], "gpt-5.6-terra")
        self.assertIn('model_reasoning_effort="xhigh"', " ".join(self.argv))

    def test_pins_provider_instead_of_inheriting_the_user_default(self):
        self.assertIn('model_provider="azure"', self.argv)

    def test_forces_read_only_sandbox(self):
        self.assertIn("-s", self.argv)
        self.assertEqual(self.argv[self.argv.index("-s") + 1], "read-only")

    def test_never_passes_a_write_or_bypass_flag(self):
        joined = " ".join(self.argv)
        for banned in (
            "workspace-write",
            "danger-full-access",
            "--dangerously-bypass-approvals-and-sandbox",
            "--dangerously-bypass-hook-trust",
        ):
            self.assertNotIn(banned, joined)

    def test_sets_working_root_and_skips_git_check(self):
        self.assertEqual(self.argv[self.argv.index("-C") + 1], WORKDIR)
        self.assertIn("--skip-git-repo-check", self.argv)

    def test_requests_jsonl_events_and_last_message_file(self):
        self.assertIn("--json", self.argv)
        self.assertEqual(self.argv[self.argv.index("-o") + 1], LAST)

    def test_passes_prompt_on_stdin_not_argv(self):
        # Long prompts on argv risk quoting and length limits.
        self.assertEqual(self.argv[-1], "-")
        self.assertEqual(self.built["stdin"], PROMPT)
        self.assertNotIn(PROMPT, " ".join(self.argv))

    def test_does_not_use_ephemeral_so_session_can_be_asserted(self):
        self.assertNotIn("--ephemeral", self.argv)


class TestAgyArgv(unittest.TestCase):
    def setUp(self):
        self.built = vendors.build_argv(
            seat("agy", "gemini-4-argon", None), PROMPT, WORKDIR, LAST
        )
        self.argv = self.built["argv"]

    def test_uses_the_antigravity_print_command(self):
        self.assertEqual(self.argv[0], "agy")
        self.assertEqual(self.argv[1:3], ["-p", PROMPT])

    def test_pins_model_and_workspace(self):
        self.assertEqual(self.argv[self.argv.index("--model") + 1], "gemini-4-argon")
        self.assertEqual(self.built["cwd"], WORKDIR)
        self.assertNotIn("--cwd", self.argv)
        self.assertNotIn("--effort", self.argv)

    def test_forces_plan_mode_and_terminal_sandbox(self):
        self.assertEqual(self.argv[self.argv.index("--mode") + 1], "plan")
        self.assertIn("--sandbox", self.argv)

    def test_keeps_plan_mode_effective(self):
        self.assertNotIn("--disable-slash-commands", self.argv)

    def test_requests_json_output(self):
        self.assertEqual(self.argv[self.argv.index("--output-format") + 1], "json")

    def test_never_passes_permission_bypass_flags(self):
        joined = " ".join(self.argv)
        for banned in ("--dangerously-skip-permissions", "--mode auto", "accept-edits"):
            self.assertNotIn(banned, joined)

    def test_passes_effort_when_configured(self):
        built = vendors.build_argv(
            seat("agy", "gemini-model-with-effort", "low"), PROMPT, WORKDIR, LAST
        )
        argv = built["argv"]
        self.assertEqual(argv[argv.index("--effort") + 1], "low")


class TestClaudeArgv(unittest.TestCase):
    def setUp(self):
        self.built = vendors.build_argv(
            seat("claude", "claude-opus-5", "high"), PROMPT, WORKDIR, LAST
        )
        self.argv = self.built["argv"]

    def test_pins_model_and_effort(self):
        self.assertEqual(self.argv[self.argv.index("--model") + 1], "claude-opus-5")
        self.assertEqual(self.argv[self.argv.index("--effort") + 1], "high")

    def test_sets_process_working_directory(self):
        self.assertEqual(self.built["cwd"], WORKDIR)

    def test_forces_plan_permission_mode(self):
        self.assertEqual(self.argv[self.argv.index("--permission-mode") + 1], "plan")

    def test_requests_json_output(self):
        self.assertEqual(self.argv[self.argv.index("--output-format") + 1], "json")

    def test_never_passes_dangerous_skip_permissions(self):
        self.assertNotIn("--dangerously-skip-permissions", " ".join(self.argv))

    def test_passes_prompt_via_print_flag(self):
        self.assertEqual(self.argv[self.argv.index("-p") + 1], PROMPT)


class TestUnknownVendor(unittest.TestCase):
    def test_raises_rather_than_guessing(self):
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.build_argv(seat("ollama", "llama4", "high"), PROMPT, WORKDIR, LAST)
        self.assertIn("ollama", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
