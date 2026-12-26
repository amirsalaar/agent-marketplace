#!/usr/bin/env bash
# Validates the council skill without spending a single model token.
# Run from anywhere. Exits non-zero on the first failure.
set -euo pipefail

SKILL="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$SKILL"

if [ "${COUNCIL_SKIP_CLI_PREFLIGHT:-0}" != "1" ]; then
  echo "== live-run CLI preflight =="
  python3 scripts/council.py --preflight
fi

echo "== unit tests =="
python3 -m unittest discover -s scripts/tests -t . -q

echo "== offline fixture: anonymize, parse, tally =="
python3 scripts/council.py --offline-fixture

echo "== dry run: commands and working directories, no CLI invoked =="
OUT="$(python3 scripts/council.py --dry-run --question 'placeholder question')"

echo "== read-only enforcement =="
echo "$OUT" | grep -q -- '-s read-only'          || { echo "FAIL: codex not read-only"; exit 1; }
echo "$OUT" | grep -q -- '--mode plan'           || { echo "FAIL: agy not in plan mode"; exit 1; }
echo "$OUT" | grep -q -- '--sandbox'             || { echo "FAIL: agy missing terminal sandbox"; exit 1; }
echo "$OUT" | grep -q 'cwd: /tmp/council-norepo-DRYRUN' || { echo "FAIL: agy workspace cwd missing"; exit 1; }
if echo "$OUT" | grep -q -- '--cwd'; then echo "FAIL: unsupported agy --cwd flag emitted"; exit 1; fi
if echo "$OUT" | grep -q -- '--disable-slash-commands'; then echo "FAIL: agy flag disables plan mode"; exit 1; fi
echo "$OUT" | grep -q -- '--permission-mode plan'|| { echo "FAIL: claude not in plan mode"; exit 1; }

echo "== no write or bypass flag reaches any vendor =="
for banned in 'workspace-write' 'danger-full-access' '--yolo' '--dangerously-skip-permissions' '--dangerously-bypass-approvals-and-sandbox'; do
  if echo "$OUT" | grep -q -- "$banned"; then echo "FAIL: banned flag $banned"; exit 1; fi
done

echo "== pinned models present =="
echo "$OUT" | grep -q 'gh/gpt-5.6-terra'       || { echo "FAIL: gpt pin missing"; exit 1; }
echo "$OUT" | grep -q 'model_provider="9router"' || { echo "FAIL: gpt provider pin missing"; exit 1; }
echo "$OUT" | grep -q 'gemini-4-argon' || { echo "FAIL: agy Gemini model pin missing"; exit 1; }
echo "$OUT" | grep -q 'claude-opus-5'          || { echo "FAIL: claude pin missing"; exit 1; }

if [ "${COUNCIL_SKIP_CLI_PREFLIGHT:-0}" != "1" ]; then
  echo "== CLI prerequisites on PATH =="
  for cli in codex agy claude python3; do
    command -v "$cli" >/dev/null || { echo "FAIL: $cli not found"; exit 1; }
  done
fi

echo "ALL COUNCIL CHECKS PASSED"
