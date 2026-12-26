import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import council

MANIFEST_PATH = os.path.join(os.path.dirname(__file__), "..", "..", "council.json")
QUESTION = "Should we migrate billing off Postgres?"


def load():
    return council.load_manifest(MANIFEST_PATH)


class SubprocessRunnerTests(unittest.TestCase):
    def test_runs_command_from_selected_working_directory(self):
        with tempfile.TemporaryDirectory(prefix="council-cwd-") as workdir:
            built = {
                "argv": [sys.executable, "-c", "import os; print(os.getcwd())"],
                "cwd": workdir,
                "stdin": None,
                "env": {},
            }

            stdout, _stderr, returncode = council.subprocess_runner(built, 5)

            self.assertEqual(returncode, 0)
            self.assertEqual(os.path.realpath(stdout.strip()), os.path.realpath(workdir))


class FakeRunner(object):
    """Stands in for subprocess execution. Records calls, returns canned output."""

    def __init__(
        self, rollout_root, failing_clis=(), rollout_provider=None, codex_error=None
    ):
        self.calls = []
        self.rollout_root = rollout_root
        self.failing_clis = set(failing_clis)
        self.rollout_provider = rollout_provider
        self.codex_error = codex_error

    def _write_rollout(self, argv):
        """Codex learns its model from the session rollout, so fake one."""
        model = argv[argv.index("-m") + 1]
        effort = argv[argv.index("-c") + 1].split('"')[1]
        provider = self.rollout_provider or argv[
            argv.index("-c", argv.index("-c") + 1) + 1
        ].split('"')[1]
        path = os.path.join(self.rollout_root, "rollout-t-fake.jsonl")
        with open(path, "w") as handle:
            handle.write(
                json.dumps(
                    {"type": "session_meta", "payload": {"model_provider": provider}}
                )
                + "\n"
            )
            handle.write(
                json.dumps(
                    {
                        "type": "turn_context",
                        "payload": {
                            "model": model,
                            "effort": effort,
                            "sandbox_policy": {"type": "read-only"},
                        },
                    }
                )
                + "\n"
            )

    def __call__(self, built, timeout):
        argv = built["argv"]
        cli = argv[0]
        self.calls.append(argv)
        cli_name = os.path.basename(cli)
        if cli_name in self.failing_clis:
            return ("", "boom: %s unavailable" % cli_name, 1)

        is_review = "FINAL RANKING:" in (built["stdin"] or "") or any(
            "FINAL RANKING:" in a for a in argv
        )
        body = (
            "review body\n\nFINAL RANKING:\n1. Response A\n2. Response B\n"
            "3. Response C\n4. Response D\n5. Response E\n"
            if is_review
            else "seat opinion body"
        )

        if cli_name == "codex" and self.codex_error:
            return (
                '{"type":"thread.started","thread_id":"t-fake"}\n'
                '{"type":"turn.failed","error":{"message":%s}}' % json.dumps(self.codex_error),
                "",
                1,
            )

        if cli_name == "codex":
            self._write_rollout(argv)
            with open(argv[argv.index("-o") + 1], "w") as handle:
                handle.write(body)
            stdout = "\n".join(
                [
                    '{"type":"thread.started","thread_id":"t-fake"}',
                    '{"type":"item.completed","item":{"type":"agent_message","text":%s}}'
                    % json.dumps(body),
                    '{"type":"turn.completed","usage":{"output_tokens":10}}',
                ]
            )
            return (stdout, "", 0)

        if cli_name == "agy":
            return (
                json.dumps(
                    {
                        "session_id": "s",
                        "result": body,
                        "model": "gemini-4-argon",
                        "is_error": False,
                        "usage": {"input_tokens": 10, "output_tokens": 10},
                    }
                ),
                "",
                0,
            )

        return (
            json.dumps(
                {
                    "is_error": False,
                    "result": body,
                    "total_cost_usd": 0.1,
                    "modelUsage": {"claude-opus-5": {"canonicalModel": "claude-opus-5"}},
                }
            ),
            "",
            0,
        )


class OrchestrationTestCase(unittest.TestCase):
    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="council-test-")
        self.repo_dir = tempfile.mkdtemp(prefix="council-repo-")
        self.rollout_root = tempfile.mkdtemp(prefix="council-rollout-")

    def tearDown(self):
        for path in (self.run_dir, self.repo_dir, self.rollout_root):
            shutil.rmtree(path, ignore_errors=True)

    def fake(self, failing_clis=(), rollout_provider=None, codex_error=None):
        return FakeRunner(
            self.rollout_root,
            failing_clis=failing_clis,
            rollout_provider=rollout_provider,
            codex_error=codex_error,
        )

    def run_it(self, runner):
        return council.run_council(
            load(), QUESTION, self.run_dir, runner, self.repo_dir, self.rollout_root
        )


class TestHappyPath(OrchestrationTestCase):
    def test_invokes_every_seat_twice_for_two_stages(self):
        runner = self.fake()
        self.run_it(runner)
        self.assertEqual(len(runner.calls), 10)

    def test_writes_the_framed_question_once(self):
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "framed.md")) as handle:
            self.assertIn(QUESTION, handle.read())

    def test_writes_one_response_and_one_review_per_seat(self):
        self.run_it(self.fake())
        self.assertEqual(len(os.listdir(os.path.join(self.run_dir, "seats"))), 5)
        self.assertEqual(len(os.listdir(os.path.join(self.run_dir, "reviews"))), 5)

    def test_writes_rankings_with_a_computed_leaderboard(self):
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "rankings.json")) as handle:
            data = json.load(handle)
        self.assertEqual(len(data["by_seat"]), 5)
        self.assertEqual(len(data["by_vendor"]), 3)

    def test_records_the_letter_map_in_the_manifest(self):
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "manifest.json")) as handle:
            record = json.load(handle)
        self.assertEqual(sorted(record["letters"].values()), ["A", "B", "C", "D", "E"])

    def test_assembles_the_chair_packet(self):
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "council.md")) as handle:
            packet = handle.read()
        self.assertIn(QUESTION, packet)
        self.assertIn("Leaderboard", packet)

    def test_chair_packet_deanonymizes_seats(self):
        # The chair must see who said what; only reviewers see letters.
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "council.md")) as handle:
            packet = handle.read()
        self.assertIn("The Contrarian", packet)
        self.assertIn("The Outsider", packet)

    def test_records_argv_provenance_per_seat(self):
        self.run_it(self.fake())
        with open(os.path.join(self.run_dir, "manifest.json")) as handle:
            record = json.load(handle)
        seat = record["seats"]["gpt.contrarian"]
        self.assertIn("codex", seat["argv"][0])
        self.assertEqual(seat["status"], "ok")

    def test_uses_resolved_executables_and_parses_them_by_provider(self):
        manifest = load()
        resolved_paths = {
            "codex": "/opt/council-tools/codex",
            "agy": "/opt/council-tools/agy",
            "claude": "/opt/council-tools/claude",
        }
        run_dir = os.path.join(self.run_dir, "resolved-executables")
        council.prepare_live_run(manifest, run_dir, paths=resolved_paths)

        record = council.run_council(
            manifest, QUESTION, run_dir, self.fake(), self.repo_dir, self.rollout_root
        )

        self.assertEqual(
            record["seats"]["gpt.contrarian"]["argv"][0], resolved_paths["codex"]
        )
        self.assertEqual(record["seats"]["gpt.contrarian"]["status"], "ok")


class TestDegradation(OrchestrationTestCase):
    def test_proceeds_above_quorum_and_records_the_lost_seats(self):
        # Losing claude leaves 4 seats, above the quorum of 3.
        record = self.run_it(self.fake(failing_clis=["claude"]))
        self.assertEqual(record["seats"]["cld.outsider"]["status"], "failed")
        self.assertIn("boom", record["seats"]["cld.outsider"]["error"])
        self.assertEqual(len(record["degraded"]), 1)

    def test_degradation_is_surfaced_in_the_chair_packet(self):
        self.run_it(self.fake(failing_clis=["claude"]))
        with open(os.path.join(self.run_dir, "council.md")) as handle:
            self.assertIn("Run Integrity", handle.read())

    def test_hard_fails_below_quorum(self):
        # Losing codex and agy leaves 1 seat, below the quorum of 3.
        with self.assertRaises(council.QuorumError) as ctx:
            self.run_it(self.fake(failing_clis=["codex", "agy"]))
        self.assertIn("quorum", str(ctx.exception).lower())

    def test_quorum_error_names_every_lost_seat_and_reason(self):
        with self.assertRaises(council.QuorumError) as ctx:
            self.run_it(self.fake(failing_clis=["codex", "agy"]))
        message = str(ctx.exception)
        self.assertIn("gpt.contrarian", message)
        self.assertIn("boom", message)


class TestProviderPin(OrchestrationTestCase):
    GPT_SEATS = ("gpt.contrarian", "gpt.executor")

    def _seat_records(self, record):
        return dict((sid, record["seats"][sid]) for sid in self.GPT_SEATS)

    def test_every_codex_seat_is_pinned_to_the_manifest_provider(self):
        runner = self.fake()
        self.run_it(runner)
        codex_calls = [a for a in runner.calls if a[0] == "codex"]
        self.assertEqual(len(codex_calls), 4)
        for argv in codex_calls:
            self.assertIn('model_provider="9router"', argv)

    def test_changing_the_manifest_provider_changes_the_argv_and_still_passes(self):
        manifest = load()
        for seat in manifest["seats"]:
            if seat["resolved"]["cli"] == "codex":
                seat["resolved"]["provider"] = "azure"
                seat["resolved"]["model"] = "gpt-5.6-terra"
        runner = self.fake()
        record = council.run_council(
            manifest, QUESTION, self.run_dir, runner, self.repo_dir, self.rollout_root
        )
        codex = [a for a in runner.calls if a[0] == "codex"][0]
        self.assertIn('model_provider="azure"', codex)
        self.assertEqual(codex[codex.index("-m") + 1], "gpt-5.6-terra")
        self.assertEqual(self._seat_records(record)["gpt.contrarian"]["status"], "ok")

    def test_provider_drift_fails_the_codex_seats_and_names_the_cause(self):
        # Codex silently ran on the user's default provider instead of the pin.
        record = self.run_it(self.fake(rollout_provider="azure"))
        for seat_record in self._seat_records(record).values():
            self.assertEqual(seat_record["status"], "failed")
            self.assertIn("provider_substituted", seat_record["error"])

    def test_router_404_for_an_unserved_model_fails_loudly_without_aborting(self):
        # The original bug: 9router answers 404 for a bare OpenAI model id.
        error = (
            "unexpected status 404 Not Found: No active credentials for "
            "provider: openai, url: http://127.0.0.1:20128/v1/responses"
        )
        record = self.run_it(self.fake(codex_error=error))
        for seat_record in self._seat_records(record).values():
            self.assertEqual(seat_record["status"], "failed")
            self.assertIn("No active credentials", seat_record["error"])
        self.assertEqual(record["seats"]["cld.outsider"]["status"], "ok")

class TestReviewIsolation(OrchestrationTestCase):
    def test_review_prompts_never_contain_a_vendor_name(self):
        runner = self.fake()
        self.run_it(runner)
        review_calls = [a for a in runner.calls if "FINAL RANKING" in " ".join(a)]
        for argv in review_calls:
            joined = " ".join(argv).lower()
            # Model pins legitimately appear in argv flags, so check only the
            # prompt payload.
            if "-p" in argv:
                payload = argv[argv.index("-p") + 1].lower()
                for leaked in ("gpt-5.6", "gemini-4", "gemini-3.1", "claude-opus", "contrarian"):
                    self.assertNotIn(leaked, payload)


class TestNoRepoMode(OrchestrationTestCase):
    def test_repo_mode_points_codex_at_the_repo(self):
        runner = self.fake()
        council.run_council(
            load(), QUESTION, self.run_dir, runner, self.repo_dir, self.rollout_root
        )
        codex = [a for a in runner.calls if a[0] == "codex"][0]
        self.assertEqual(codex[codex.index("-C") + 1], self.repo_dir)

    def test_no_repo_mode_points_codex_at_an_empty_scratch_dir(self):
        runner = self.fake()
        council.run_council(
            load(), QUESTION, self.run_dir, runner, None, self.rollout_root
        )
        codex = [a for a in runner.calls if a[0] == "codex"][0]
        workdir = codex[codex.index("-C") + 1]
        self.assertNotEqual(workdir, self.repo_dir)
        self.assertEqual(os.listdir(workdir), [])


class TestPreflight(unittest.TestCase):
    def test_reports_every_missing_vendor_cli(self):
        with self.assertRaises(council.PreflightError) as ctx:
            council.preflight(load(), which=lambda _cli: None)

        self.assertEqual(str(ctx.exception), "missing required CLI tools: codex, agy, claude")

    def test_returns_resolved_vendor_cli_paths(self):
        paths = {
            "codex": "/opt/tools/codex",
            "agy": "/opt/tools/agy",
            "claude": "/opt/tools/claude",
        }

        self.assertEqual(council.preflight(load(), which=paths.get), paths)

    def test_finds_a_verified_user_local_executable_when_path_omits_it(self):
        root = Path(tempfile.mkdtemp(prefix="council-local-bin-"))
        try:
            local_bin = root / ".local" / "bin"
            local_bin.mkdir(parents=True)
            codex = local_bin / "codex"
            codex.write_text("#!/bin/sh\n")
            codex.chmod(0o755)
            paths = {"agy": "/opt/tools/agy", "claude": "/opt/tools/claude"}

            resolved = council.preflight(
                load(), which=paths.get, user_local_bin=local_bin
            )

            self.assertEqual(resolved["codex"], str(codex))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_preflight_failure_prevents_live_run_directory_creation(self):
        root = tempfile.mkdtemp(prefix="council-preflight-")
        run_dir = os.path.join(root, "run")
        try:
            with self.assertRaises(council.PreflightError):
                council.prepare_live_run(load(), run_dir, which=lambda _cli: None)
            self.assertFalse(os.path.exists(run_dir))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_dry_run_accepts_a_question_file_without_live_preflight(self):
        handle = tempfile.NamedTemporaryFile(mode="w", delete=False)
        try:
            handle.write("Should we migrate billing off Postgres?")
            handle.close()
            result = subprocess.run(
                [sys.executable, council.__file__, "--dry-run", "--question-file", handle.name],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("gpt.contrarian:", result.stdout)
            self.assertIn("cwd: /tmp/council-norepo-DRYRUN", result.stdout)
            self.assertNotIn("--cwd", result.stdout)
        finally:
            os.unlink(handle.name)


if __name__ == "__main__":
    unittest.main()
