#!/usr/bin/env bash

set -euo pipefail

export PATH="$HOME/.local/bin:$PATH"

repo_root="$(cd "$(dirname "$0")/../.." && pwd)"
plugin_root="$repo_root/plugins/ac-agents"

command -v claude >/dev/null 2>&1 || {
  echo "Error: claude CLI required for validation but not found in PATH" >&2
  exit 1
}

command -v codex >/dev/null 2>&1 || {
  echo "Error: codex CLI required for validation but not found in PATH" >&2
  exit 1
}

node --test "$plugin_root/tests/marketplace.test.mjs"

claude plugin validate "$plugin_root"
(
  cd "$repo_root"
  claude plugin validate .
)

tmp_codex_home="$(mktemp -d)"
trap 'rm -rf "$tmp_codex_home"' EXIT
CODEX_HOME="$tmp_codex_home" codex plugin marketplace add "$repo_root" >/dev/null
CODEX_HOME="$tmp_codex_home" codex plugin add ac-agents@agent-marketplace --json >/dev/null
codex_list="$(CODEX_HOME="$tmp_codex_home" codex plugin list)"
printf '%s\n' "$codex_list" | grep -Eq '^ac-agents@agent-marketplace[[:space:]]+installed, enabled[[:space:]]+1\.0\.0'
