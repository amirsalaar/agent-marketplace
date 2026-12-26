import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import council


def write_manifest(data):
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    json.dump(data, handle)
    handle.close()
    return handle.name


BASE = {
    "version": 1,
    "quorum": 3,
    "anonymization_seed": 0,
    "seat_timeout_seconds": 900,
    "vendors": {
        "gpt": {
            "cli": "codex",
            "provider": "9router",
            "model": "gh/gpt-5.6-terra",
            "reasoning": "xhigh",
        },
        "gemini": {"cli": "agy", "model": "gemini-model-with-effort", "reasoning": "high"},
        "claude": {"cli": "claude", "model": "claude-opus-5", "reasoning": "high"},
    },
    "seats": [
        {"id": "gpt.contrarian", "vendor": "gpt", "lens": "contrarian"},
        {"id": "gpt.executor", "vendor": "gpt", "lens": "executor"},
        {"id": "gem.first", "vendor": "gemini", "lens": "first_principles"},
        {"id": "gem.expansionist", "vendor": "gemini", "lens": "expansionist"},
        {"id": "cld.outsider", "vendor": "claude", "lens": "outsider"},
    ],
}


class TestLoadManifest(unittest.TestCase):
    def test_resolves_vendor_into_each_seat(self):
        manifest = council.load_manifest(write_manifest(BASE))
        seat = manifest["seats"][0]
        self.assertEqual(seat["resolved"]["cli"], "codex")
        self.assertEqual(seat["resolved"]["model"], "gh/gpt-5.6-terra")
        self.assertEqual(seat["resolved"]["provider"], "9router")
        self.assertEqual(seat["resolved"]["reasoning"], "xhigh")

    def test_ships_five_seats_across_three_vendors(self):
        manifest = council.load_manifest(write_manifest(BASE))
        self.assertEqual(len(manifest["seats"]), 5)
        vendors = set(s["vendor"] for s in manifest["seats"])
        self.assertEqual(vendors, {"gpt", "gemini", "claude"})

    def test_rejects_seat_with_unknown_vendor(self):
        data = json.loads(json.dumps(BASE))
        data["seats"][0]["vendor"] = "mistral"
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("mistral", str(ctx.exception))

    def test_rejects_quorum_larger_than_seat_count(self):
        data = json.loads(json.dumps(BASE))
        data["quorum"] = 9
        with self.assertRaises(council.ManifestError):
            council.load_manifest(write_manifest(data))

    def test_rejects_duplicate_seat_ids(self):
        data = json.loads(json.dumps(BASE))
        data["seats"][1]["id"] = "gpt.contrarian"
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("gpt.contrarian", str(ctx.exception))

    def test_loads_gemini_4_argon(self):
        data = json.loads(json.dumps(BASE))
        data["vendors"]["gemini"]["model"] = "gemini-4-argon"
        data["vendors"]["gemini"]["reasoning"] = None
        manifest = council.load_manifest(write_manifest(data))
        gem_seat = next(s for s in manifest["seats"] if s["vendor"] == "gemini")
        self.assertEqual(gem_seat["resolved"]["model"], "gemini-4-argon")
        self.assertEqual(gem_seat["resolved"]["cli"], "agy")
        self.assertIsNone(gem_seat["resolved"]["reasoning"])

    def test_rejects_effort_unsupported_by_agy(self):
        data = json.loads(json.dumps(BASE))
        data["vendors"]["gemini"]["reasoning"] = "HIGH"
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("agy effort", str(ctx.exception))

    def test_allows_agy_model_without_an_effort_pin(self):
        data = json.loads(json.dumps(BASE))
        data["vendors"]["gemini"]["reasoning"] = None
        manifest = council.load_manifest(write_manifest(data))
        gem_seat = next(s for s in manifest["seats"] if s["vendor"] == "gemini")
        self.assertIsNone(gem_seat["resolved"]["reasoning"])

    def test_rejects_effort_pin_for_argon(self):
        data = json.loads(json.dumps(BASE))
        data["vendors"]["gemini"]["model"] = "gemini-4-argon"
        data["vendors"]["gemini"]["reasoning"] = "high"
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("gemini-4-argon", str(ctx.exception))
        self.assertIn("does not support --effort", str(ctx.exception))

    def test_rejects_effort_unsupported_by_codex_terra(self):
        data = json.loads(json.dumps(BASE))
        data["vendors"]["gpt"]["reasoning"] = "minimal"
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("minimal", str(ctx.exception))

    def test_rejects_codex_vendor_without_provider(self):
        data = json.loads(json.dumps(BASE))
        del data["vendors"]["gpt"]["provider"]
        with self.assertRaises(council.ManifestError) as ctx:
            council.load_manifest(write_manifest(data))
        self.assertIn("provider", str(ctx.exception))

    def test_rejects_missing_required_key(self):
        data = json.loads(json.dumps(BASE))
        del data["quorum"]
        with self.assertRaises(council.ManifestError):
            council.load_manifest(write_manifest(data))


if __name__ == "__main__":
    unittest.main()
