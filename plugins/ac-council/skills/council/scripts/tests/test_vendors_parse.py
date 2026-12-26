import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import vendors

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def fixture(name):
    with open(os.path.join(FIXTURES, name)) as handle:
        return handle.read()


def seat(cli, model, reasoning, provider=None):
    return {
        "id": "seat.x",
        "vendor": "v",
        "lens": "contrarian",
        "resolved": {
            "cli": cli,
            "model": model,
            "reasoning": reasoning,
            "provider": provider,
        },
    }


# Real codex --json output: note the two non-fatal error items.
CODEX_STDOUT = "\n".join(
    [
        '{"type":"thread.started","thread_id":"01a06636-b83f-7a21-b348-68a318467639"}',
        '{"type":"item.completed","item":{"id":"item_0","type":"error","message":"clamping SessionEnd hook timeout to 3s"}}',
        '{"type":"turn.started"}',
        '{"type":"item.completed","item":{"id":"item_1","type":"error","message":"Exceeded skills context budget of 2%."}}',
        '{"type":"item.completed","item":{"id":"item_2","type":"agent_message","text":"OK"}}',
        '{"type":"turn.completed","usage":{"input_tokens":17675,"output_tokens":5,"reasoning_output_tokens":0}}',
    ]
)

CODEX_FAILED = "\n".join(
    [
        '{"type":"thread.started","thread_id":"abc"}',
        '{"type":"error","message":"Unsupported value: minimal is not supported with the gpt-5.6-terra model."}',
        '{"type":"turn.failed","error":{"message":"Unsupported value: minimal"}}',
    ]
)


class TestParseCodex(unittest.TestCase):
    def _parse(self, stdout=CODEX_STDOUT, stderr="", last="OK"):
        return vendors.parse_codex(
            stdout, stderr, last, fixture("codex_rollout.jsonl").splitlines()
        )

    def test_prefers_the_last_message_file_as_the_answer(self):
        self.assertEqual(self._parse(last="the real answer")["text"], "the real answer")

    def test_treats_hook_and_skills_budget_items_as_non_fatal(self):
        # These appear on healthy runs. Failing on them would abort good councils.
        parsed = self._parse()
        self.assertEqual(parsed["text"], "OK")
        self.assertEqual(len(parsed["warnings"]), 2)

    def test_reads_model_effort_and_sandbox_from_the_rollout(self):
        parsed = self._parse()
        self.assertEqual(parsed["reported_model"], "gpt-5.6-terra")
        self.assertEqual(parsed["reported_effort"], "xhigh")
        self.assertEqual(parsed["sandbox"], "read-only")

    def test_reads_provider_from_session_meta(self):
        self.assertEqual(self._parse()["reported_provider"], "azure")

    def test_captures_token_usage(self):
        self.assertEqual(self._parse()["usage"]["output_tokens"], 5)

    def test_raises_on_top_level_error_event(self):
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.parse_codex(CODEX_FAILED, "", "", [])
        self.assertIn("Unsupported value", str(ctx.exception))

    def test_extracts_thread_id(self):
        self.assertEqual(
            self._parse()["thread_id"], "01a06636-b83f-7a21-b348-68a318467639"
        )


class TestParseAgy(unittest.TestCase):
    def test_reads_result_and_model(self):
        parsed = vendors.parse_agy(fixture("agy_ok.json"), "")
        self.assertEqual(parsed["text"], "OK")
        self.assertEqual(parsed["reported_model"], "gemini-4-argon")

    def test_captures_usage_and_session_id(self):
        parsed = vendors.parse_agy(fixture("agy_ok.json"), "")
        self.assertEqual(parsed["usage"]["output_tokens"], 1)
        self.assertEqual(parsed["session_id"], "agy-session-123")

    def test_reads_model_from_stats_when_top_level_model_is_absent(self):
        output = json.dumps(
            {
                "response": "OK",
                "session_id": "agy-session-456",
                "stats": {"models": {"gemini-4-argon": {"tokens": {}}}},
            }
        )
        parsed = vendors.parse_agy(output, "")
        self.assertEqual(parsed["text"], "OK")
        self.assertEqual(parsed["reported_model"], "gemini-4-argon")
        self.assertEqual(parsed["usage"], {"gemini-4-argon": {"tokens": {}}})

    def test_flags_json_error_result(self):
        error = json.dumps(
            {"result": "model unavailable", "model": "gemini-4-argon", "is_error": True}
        )
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.parse_agy(error, "")
        self.assertIn("model unavailable", str(ctx.exception))

    def test_raises_on_unparseable_stdout(self):
        with self.assertRaises(vendors.VendorError):
            vendors.parse_agy("Antigravity CLI failed before emitting JSON.", "")

    def test_model_pin_accepts_antigravity_display_name(self):
        parsed = vendors.parse_agy(fixture("agy_ok.json"), "")
        parsed["reported_model"] = "Gemini 4 Argon"
        vendors.assert_pins(parsed, seat("agy", "gemini-4-argon", None))


class TestParseClaude(unittest.TestCase):
    def test_reads_result_and_canonical_model(self):
        parsed = vendors.parse_claude(fixture("claude_ok.json"), "")
        self.assertEqual(parsed["text"], "OK")
        self.assertEqual(parsed["reported_model"], "claude-opus-5")

    def test_captures_cost(self):
        parsed = vendors.parse_claude(fixture("claude_ok.json"), "")
        self.assertAlmostEqual(parsed["usage"]["total_cost_usd"], 0.24481625)

    def test_flags_the_silent_effort_fallback(self):
        stderr = (
            "Warning: Unknown --effort value 'bogus' - ignoring it and using the "
            "default effort. Valid values: low, medium, high, xhigh, max."
        )
        parsed = vendors.parse_claude(fixture("claude_ok.json"), stderr)
        self.assertTrue(any("--effort" in w for w in parsed["warnings"]))

    def test_raises_when_is_error_is_true(self):
        data = json.loads(fixture("claude_ok.json"))
        data["is_error"] = True
        data["result"] = "rate limit exceeded"
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.parse_claude(json.dumps(data), "")
        self.assertIn("rate limit", str(ctx.exception))


class TestAssertPins(unittest.TestCase):
    def test_passes_when_model_and_effort_match(self):
        parsed = {
            "reported_model": "gpt-5.6-terra",
            "reported_effort": "xhigh",
            "sandbox": "read-only",
            "warnings": [],
        }
        vendors.assert_pins(parsed, seat("codex", "gpt-5.6-terra", "xhigh"))

    def test_catches_a_provider_substitution(self):
        parsed = {
            "reported_model": "gpt-5.6-terra",
            "reported_effort": "xhigh",
            "reported_provider": "azure",
            "sandbox": "read-only",
            "warnings": [],
        }
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.assert_pins(
                parsed, seat("codex", "gpt-5.6-terra", "xhigh", provider="9router")
            )
        self.assertIn("provider_substituted", str(ctx.exception))

    def test_catches_an_agy_model_substitution(self):
        parsed = {
            "reported_model": "Gemini 2.5 Pro",
            "reported_effort": None,
            "sandbox": None,
            "warnings": [],
        }
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.assert_pins(parsed, seat("agy", "gemini-4-argon", None))
        self.assertIn("model_substituted", str(ctx.exception))
        self.assertIn("Gemini 2.5 Pro", str(ctx.exception))

    def test_accepts_a_dated_variant_of_the_pinned_model(self):
        # codex resolves gpt-5.6-terra to gpt-5.6-terra-2026-07-09 server side.
        parsed = {
            "reported_model": "gpt-5.6-terra-2026-07-09",
            "reported_effort": "xhigh",
            "sandbox": "read-only",
            "warnings": [],
        }
        vendors.assert_pins(parsed, seat("codex", "gpt-5.6-terra", "xhigh"))

    def test_catches_effort_drift(self):
        parsed = {
            "reported_model": "gpt-5.6-terra",
            "reported_effort": "low",
            "sandbox": "read-only",
            "warnings": [],
        }
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.assert_pins(parsed, seat("codex", "gpt-5.6-terra", "xhigh"))
        self.assertIn("effort_substituted", str(ctx.exception))

    def test_catches_a_sandbox_that_is_not_read_only(self):
        parsed = {
            "reported_model": "gpt-5.6-terra",
            "reported_effort": "xhigh",
            "sandbox": "workspace-write",
            "warnings": [],
        }
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.assert_pins(parsed, seat("codex", "gpt-5.6-terra", "xhigh"))
        self.assertIn("sandbox", str(ctx.exception))

    def test_fails_on_a_degradation_warning(self):
        parsed = {
            "reported_model": "gemini-4-argon",
            "reported_effort": None,
            "sandbox": None,
            "warnings": ["DEGRADED: approval mode overridden to default"],
        }
        with self.assertRaises(vendors.VendorError) as ctx:
            vendors.assert_pins(parsed, seat("agy", "gemini-4-argon", None))
        self.assertIn("DEGRADED", str(ctx.exception))

    def test_tolerates_a_missing_effort_report(self):
        # agy may omit effort from JSON. Absence is not contradiction.
        parsed = {
            "reported_model": "gemini-4-argon",
            "reported_effort": None,
            "sandbox": None,
            "warnings": [],
        }
        vendors.assert_pins(parsed, seat("agy", "gemini-4-argon", None))

    def test_does_not_assert_effort_when_the_manifest_leaves_it_unpinned(self):
        parsed = {
            "reported_model": "gemini-4-argon",
            "reported_effort": "low",
            "sandbox": None,
            "warnings": [],
        }
        vendors.assert_pins(parsed, seat("agy", "gemini-4-argon", None))


if __name__ == "__main__":
    unittest.main()
