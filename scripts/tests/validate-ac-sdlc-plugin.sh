#!/usr/bin/env bash

set -euo pipefail

ac_sdlc_repo_root="$(cd "$(dirname "$0")/../.." && pwd)"
ac_sdlc_plugin_root="$ac_sdlc_repo_root/plugins/ac-sdlc"

node "$ac_sdlc_plugin_root/skills/sdlc-delivery/scripts/checks.mjs"
node --test "$ac_sdlc_plugin_root/tests/marketplace.test.mjs"
claude plugin validate "$ac_sdlc_plugin_root"
(
  cd "$ac_sdlc_repo_root"
  claude plugin validate .
)
