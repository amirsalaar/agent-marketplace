---
name: macos-cleanup
license: Apache-2.0
description: >
  Use when users mention disk space, full storage, a slow Mac, cleanup, or freeing
  space. Also trigger proactively for Homebrew installs, Terraform modules, VS Code
  extensions, npm or nvm storage, Codex temporary and marketplace staging directories,
  Codex or Claude Code plugin caches and worktrees, Claude Desktop VM images, package
  manager caches (bun, uv, pnpm), or app caches and downloaded installers, even without
  an explicit cleanup request.
---

# macOS Cleanup

The goal is to help the user discover what's eating disk space and clean it up safely — without breaking anything that's actively in use. Always show sizes before deleting. Never delete something actively running or the only copy of something the user might need.

## Approach

Start by getting a picture of what's big, then go category by category. Ask before running destructive commands — a one-liner confirmation is fine ("Want me to run that?"). For each section, show the before size, run the cleanup, confirm the after size.

### First pass: find the real outliers

Do this before any category. The biggest offenders are usually outside the tidy category list, in `~/Library` and tool state directories, and a category-by-category sweep alone will miss tens of gigabytes.

```bash
# Note: on APFS, read the Data volume, not just `/`
df -h /System/Volumes/Data

cd ~ && du -sh * 2>/dev/null | sort -rh | head -20
cd ~ && du -sh .[a-zA-Z]* 2>/dev/null | sort -rh | head -30
```

Then drill into whatever is largest. `~/Library/Application Support` and `~/Library/Caches` routinely hold 50–80% of a developer machine's user data, and agent tool state (`~/.codex`, `~/.claude`) grows without bound. Report the outliers you find even if they don't match a section below, and ask the user what they are before deleting.

Long `du` runs on `~` time out. Scope to specific roots (`~/Developer`, `~/Library`, a dot-directory) instead of scanning all of `~`.

---

## 1. Homebrew

### Find old package versions
```bash
# Check what postgres versions are installed
brew list | grep -i postgres

# See which are running as services
brew services list | grep -i postgres

# Check size of each
du -sh $(brew --cellar)/postgresql@* 2>/dev/null
```

If multiple versions exist and only one is running as a service, the others can be removed:
```bash
brew uninstall postgresql@<old-version>
```

### Clean cached downloads and old formula versions
```bash
# Dry-run first — shows what would be freed
brew cleanup --prune=all -n

# Then actually run it
brew cleanup --prune=all
```

### Find formulas with several installed keg versions
`brew cleanup` leaves multiple kegs behind when they were installed deliberately, so check for them separately. A formula with 10 leftover kegs can be 800MB.

```bash
for f in $(ls $(brew --cellar)); do
  n=$(ls $(brew --cellar)/$f 2>/dev/null | wc -l | tr -d ' ')
  if [ "$n" -gt 1 ]; then echo "$f: $n versions"; fi
done
```

For each one, confirm which keg is linked before touching anything:

```bash
ls -l /opt/homebrew/opt/<formula>   # points at the live keg
brew list --versions <formula>
```

Then either remove the stale kegs directly, or drop the formula entirely when nothing depends on it:

```bash
# stale kegs of a formula you still use (keep the linked version)
rm -rf /opt/homebrew/Cellar/<formula>/<old-version>

# a formula you no longer use at all (removes every version)
brew uninstall --force <formula>
```

Watch for `node` installed via Homebrew while the user's real toolchain is `nvm` or `fnm`. If `which -a node` resolves outside `/opt/homebrew`, the Homebrew kegs are dead weight. Same pattern for `openjdk@<n>` variants: check `/opt/homebrew/opt/openjdk` (the default `java` link) and `JAVA_HOME` before removing any, and keep whichever one backs the `java` command.

### Find top space consumers across all packages
```bash
du -sh $(brew --cellar)/* | sort -rh | head -20
```
Common large ones: `llvm` (1-2GB), `openjdk` variants (~600MB each), `ffmpeg`, `aws-sdk-cpp`.

---

## 2. Terraform

### Find all .terraform directories and their total size
```bash
find ~ -name ".terraform" -type d 2>/dev/null | wc -l
find ~ -name ".terraform" -type d 2>/dev/null | xargs du -sc 2>/dev/null | tail -1
```

These are downloaded provider binaries. Every `terraform init` re-downloads them, so they're safe to delete. The AWS provider alone is ~640MB — with many modules this balloons fast.

### Delete all .terraform directories
```bash
find ~ -name ".terraform" -type d -exec rm -rf {} + 2>/dev/null
```

### Prevent re-bloat with a plugin cache
Add to `~/.terraformrc`:
```hcl
plugin_cache_dir = "$HOME/.terraform.d/plugin-cache"
```
```bash
mkdir -p ~/.terraform.d/plugin-cache
```
After this, all modules share one cached copy of each provider instead of downloading per directory.

### Prune the plugin cache itself
A shared plugin cache grows to several gigabytes as providers accumulate versions. It is safe to clear and re-downloads on the next `terraform init`, but that download is slow, so offer it as a lower-priority item:

```bash
du -sh ~/.terraform.d/plugin-cache 2>/dev/null
rm -rf ~/.terraform.d/plugin-cache/*
```

Do not clear it while any `terraform init` or `apply` is running.

---

## 3. VS Code Extensions

### Find duplicate versions (old ones left behind after auto-updates)
```bash
ls ~/.vscode/extensions | grep -E '\-[0-9]+\.[0-9]+\.[0-9]+$' \
  | sed 's/-[0-9]*\.[0-9]*\.[0-9]*$//' | sort | uniq -d
```

### See how much the old versions take
```bash
ls ~/.vscode/extensions | grep -E '\-[0-9]+\.[0-9]+\.[0-9]+$' \
  | sed 's/-[0-9]*\.[0-9]*\.[0-9]*$//' | sort | uniq -d | while read ext; do
    older=$(ls ~/.vscode/extensions | grep "^$ext-" | sort -V | ghead -n -1)
    while IFS= read -r d; do du -sh ~/.vscode/extensions/"$d" 2>/dev/null; done <<< "$older"
  done
```

### Remove old versions, keep only latest of each
```bash
ls ~/.vscode/extensions | grep -E '\-[0-9]+\.[0-9]+\.[0-9]+$' \
  | sed 's/-[0-9]*\.[0-9]*\.[0-9]*$//' | sort | uniq -d | while read ext; do
    older=$(ls ~/.vscode/extensions | grep "^$ext-" | sort -V | ghead -n -1)
    while IFS= read -r d; do
      echo "Removing: $d"
      rm -rf ~/.vscode/extensions/"$d"
    done <<< "$older"
  done
```

Note: macOS `head` doesn't support negative line counts. Use `ghead` (from GNU coreutils via `brew install coreutils`) for `ghead -n -1`.

### Remove cached VSIX installers
VS Code caches downloaded extension installers here:
```bash
du -sh ~/Library/Application\ Support/Code/CachedExtensionVSIXs 2>/dev/null
```
Safe to delete — VS Code re-downloads if ever needed:
```bash
rm -rf ~/Library/Application\ Support/Code/CachedExtensionVSIXs
```

### Clear leftover update installers
Every completed VS Code update leaves the downloaded build behind, and they are never reaped. This is one of the most reliably safe multi-gigabyte wins:

```bash
du -sh ~/Library/Caches/com.microsoft.VSCode.ShipIt 2>/dev/null
rm -rf ~/Library/Caches/com.microsoft.VSCode.ShipIt/update.*
```

Remove only the `update.*` children. Leave `ShipItState.plist` and the log files, which track the current update state.

### VS Code Insiders
If the user runs Insiders as well, it keeps a parallel extension tree and cache:

```bash
du -sh ~/.vscode-insiders/extensions 2>/dev/null
stat -f '%Sm %N' ~/.vscode-insiders "$HOME/Library/Application Support/Code - Insiders" 2>/dev/null
```

Compare the two mtimes. If the app-support directory is stale by months, the whole Insiders extension tree is dead weight (often 7GB). Ask before removing it — it is a large, visible change.

---

## 4. Package Manager Caches

### npm
```bash
du -sh ~/.npm
npm cache clean --force
```
This wipes `~/.npm/_cacache`. npm re-populates on next install. No projects break.

### bun
The bun install cache holds every tarball ever fetched and reaches several gigabytes:
```bash
du -sh ~/.bun/install/cache 2>/dev/null
bun pm cache rm
```
Leave `~/.bun/install/global` alone — that is globally installed packages, not cache.

### uv / pip
```bash
du -sh ~/.cache/uv 2>/dev/null
uv cache clean
```
Do not clear `~/.local/lib` or `~/.local/bin` to reclaim space. Those are installed user-level packages and tools, not caches, and removing them breaks the user's Python environment.

### pnpm
```bash
du -sh ~/Library/pnpm ~/.pnpm-store 2>/dev/null
pnpm store prune
```

### Also check nvm node versions
If nvm is installed, each Node version has its own global modules:
```bash
du -sh ~/.nvm/versions/node/*/lib/node_modules 2>/dev/null | sort -rh | head -10
```
Old Node versions that are no longer the default can be removed:
```bash
nvm ls                    # see all installed versions
nvm uninstall <version>   # remove an old one
```

---

## 5. Codex and Claude Code Worktrees

Treat worktrees as user data. They can contain uncommitted files, local commits, or generated project state. Include this category for broad developer-storage cleanup and whenever the user mentions Codex or Claude Code worktrees.

### Discover worktree roots

Resolve Codex's home from the active `CODEX_HOME` value, then check its configuration for a custom worktree root. The usual managed root is:

```bash
codex_home_path="${CODEX_HOME:-$HOME/.codex}"
codex_worktree_root="$codex_home_path/worktrees"
```

Inspect `"$codex_home_path/config.toml"` and available Codex app records for configured roots. Include every existing configured root. Under the usual root, locate `.git` marker files, then verify each candidate with `git -C <candidate> rev-parse --show-toplevel` and `git -C <candidate> worktree list --porcelain`. Count verified checkouts, not empty ID folders or nested project directories.

Claude Code usually keeps worktrees at `<repository>/.claude/worktrees`. Also check `~/.claude/worktrees` and any custom root documented in user or project Claude settings. Use `~/.claude.json` project paths and `activeWorktreeSession.worktreePath` records to find registered repositories and active paths. A registered project path already under `.claude/worktrees/<name>` belongs to the repository above `.claude`. Keep missing recorded active paths in the report as stale session references.

Use only configured or registered roots first. Search known repository folders such as `~/Developer`, `~/Projects`, `~/Code`, or `~/Documents/Codex` for additional `.claude/worktrees` roots when needed. Do not scan all of `~` by default. Broad home-directory searches can take a long time and cross unrelated data. State which roots were searched and ask for any additional repository roots when full coverage matters.

To inspect Claude's project registry and active worktree paths:

```bash
python3 - <<'PY'
from pathlib import Path
import json

state_path = Path.home() / ".claude.json"
if state_path.is_file():
    state = json.loads(state_path.read_text(encoding="utf-8"))
    roots = {Path.home() / ".claude" / "worktrees"}
    active_paths = set()
    for project_path, project_state in state.get("projects", {}).items():
        project = Path(project_path).expanduser()
        parts = project.parts
        if ".claude" in parts:
            marker = parts.index(".claude")
            if marker + 1 < len(parts) and parts[marker + 1] == "worktrees":
                project = Path(*parts[:marker])
        roots.add(project / ".claude" / "worktrees")
        if isinstance(project_state, dict):
            session = project_state.get("activeWorktreeSession")
            if isinstance(session, dict) and session.get("worktreePath"):
                active_paths.add(Path(session["worktreePath"]).expanduser())
    for root in sorted(roots):
        if root.is_dir():
            print(f"Claude worktree root: {root}")
    for path in sorted(active_paths):
        state = "exists" if path.exists() else "missing"
        print(f"Recorded active worktree ({state}): {path}")
PY
```

### Inventory and safety checks

- Show each root's total size, each verified checkout's size, and the exact number of checkouts. Use `du -sh` before any removal. APFS clones and shared Git objects can make summed checkout sizes differ from space actually recovered, so verify free space again after cleanup.
- Use `git worktree list --porcelain` to confirm Git still registers each checkout. For each candidate, record `git status --short --branch`. Check its upstream when present with `git rev-list --left-right --count '@{upstream}...HEAD'`; a nonzero local-ahead count means local commits need review. Missing upstream, detached HEAD, unreadable Git metadata, or uncertain commit state means retain the worktree.
- Mark Claude paths recorded by `activeWorktreeSession` as active. Check available Codex task or app state for active paths. If activity cannot be established, mark it unknown and retain it.
- Treat dirty worktrees, untracked files, local-ahead commits, missing Git metadata, and unregistered directories as user data. Do not remove them as cleanup candidates.

### Remove approved worktrees

Present each candidate's path, size, owning repository, activity state, branch, working-tree status, and upstream result. Ask the user to approve exact paths before removal. For an approved, inactive, clean worktree with no local-ahead commits, use `git -C <owning-repository> worktree remove <worktree-path>` without `--force`. If Git refuses, stop and report why. Never use `rm -rf` or `git worktree prune` as a shortcut. After removal, rerun `git worktree list --porcelain`, check the root and filesystem sizes, and show the before and after results.

---

## 6. Codex and Claude Code Plugin Caches

Plugin version caches and marketplace source checkouts are separate stores. Inspect cache roots and install records before suggesting cleanup.

### Locate and measure

Resolve the active config roots first:

```bash
codex_home_path="${CODEX_HOME:-$HOME/.codex}"
claude_config_path="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
codex_plugin_root="$codex_home_path/plugins"
claude_plugin_root="$claude_config_path/plugins"
codex_cache_root="$codex_plugin_root/cache"
codex_staging_root="$codex_plugin_root/.marketplace-plugin-source-staging"
claude_cache_root="$claude_plugin_root/cache"

du -sh "$codex_cache_root" "$codex_staging_root" "$claude_cache_root" 2>/dev/null
```

The usual versioned layouts are `$CODEX_HOME/plugins/cache/<marketplace>/<plugin>/<version-or-commit>` and `$CLAUDE_CONFIG_DIR/plugins/cache/<marketplace>/<plugin>/<version>`. Codex may also leave temporary source copies under `plugins/.marketplace-plugin-source-staging/marketplace-plugin-source-*`. Measure those children and their modification ages. Claude's `plugins/marketplaces` directories are source checkouts, not old version caches. Codex's `plugins/.plugin-appserver` is runtime data. Preserve both.

### Identify old versions

- For Claude Code, treat every `installPath` in `plugins/installed_plugins.json` as protected, regardless of enabled status. Compare canonical paths with the cache's exact version directories. Unreferenced directories are candidates only after checking `claude plugin list`, current sessions, and their modification dates. Version names may be hashes or `unknown`; do not sort names to infer which one is active.
- For Codex, read the `[plugins."plugin@marketplace"]` entries in `$CODEX_HOME/config.toml` and any relevant project config. These identify configured plugin IDs, but may not identify the active cache version. The `codex plugin list` command lists marketplace availability, not the exact cache path. For an enabled plugin, keep every cached version unless Codex app state identifies the active path and confirms the others are unused. Treat unconfigured versions as review candidates, not automatic deletions.
- Treat a Codex staging child as a candidate only when it is older than seven days, no plugin install or update is running, and no config or app state points to it. Keep recent or uncertain staging directories.
- If an install registry is missing or cannot be parsed, report the cache size and retain its version directories until their active paths are known.

This read-only check lists Claude cache directories not present in its installed-plugin registry:

```bash
python3 - <<'PY'
from pathlib import Path
import json
import os
import subprocess

claude_root = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude"))).expanduser()
plugins_root = claude_root / "plugins"
cache_root = plugins_root / "cache"
registry_path = plugins_root / "installed_plugins.json"
if not registry_path.is_file():
    print("No Claude installed-plugin registry; cache versions need manual review.")
elif not cache_root.is_dir():
    print("Claude plugin cache is not present.")
else:
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    installed_paths = {
        Path(install["installPath"]).expanduser().resolve()
        for installs in registry.get("plugins", {}).values()
        for install in (installs if isinstance(installs, list) else [installs])
        if isinstance(install, dict) and install.get("installPath")
    }
    for marketplace in sorted(cache_root.iterdir()):
        if not marketplace.is_dir():
            continue
        for plugin in sorted(marketplace.iterdir()):
            if not plugin.is_dir():
                continue
            for version in sorted(plugin.iterdir()):
                if version.is_dir() and version.resolve() not in installed_paths:
                    size = subprocess.run(["du", "-sh", str(version)], capture_output=True, text=True)
                    print(size.stdout.strip() or f"size unavailable: {version}")
PY
```

### Remove approved cache entries

Show the exact cache path, plugin ID, version label, size, registry status, and age. Ask the user to approve exact paths before removal. Remove only selected, unreferenced version directories or verified stale staging children. Never delete a cache root, marketplace source checkout, install registry, settings file, or Codex runtime directory. `claude plugin prune` removes unused auto-installed dependencies, not old plugin versions. `codex plugin remove` uninstalls the whole plugin, so do not use it to remove one old version. After cleanup, remeasure each cache root and `df -h /` and report before and after sizes.

---

## 7. Codex Temporary and Staging Directories

Codex writes throwaway clones and marketplace staging trees under its home and never reaps them. This is frequently the single largest reclaimable item on a machine running Codex, and nothing references these paths, so it is safe to clear old ones.

```bash
codex_home_path="${CODEX_HOME:-$HOME/.codex}"
du -sh "$codex_home_path/.tmp" 2>/dev/null
du -sh "$codex_home_path/.tmp/marketplaces" 2>/dev/null
du -sh "$codex_home_path/.tmp/marketplaces/.staging" 2>/dev/null
```

Two distinct stores live here:

- `"$codex_home_path"/.tmp/git-*` — short-lived clones from git operations. Hundreds of them accumulate at a few megabytes each.
- `"$codex_home_path"/.tmp/marketplaces/.staging/marketplace-{add,upgrade,macos}-*` — one full clone per plugin marketplace operation, each with its own `.git` pack files. These reach tens of gigabytes because a single clone can be hundreds of megabytes.

Measure by age before deleting. Anything older than seven days is a leftover from an operation that already finished:

```bash
staging="$codex_home_path/.tmp/marketplaces/.staging"
find "$staging" -maxdepth 1 -mindepth 1 -type d -mtime +7 | wc -l
find "$staging" -maxdepth 1 -mindepth 1 -type d -mtime +7 -exec du -sk {} + 2>/dev/null | awk '{s+=$1} END {print s/1048576" GB"}'
```

Then remove only those, leaving the newest few in place in case an install is mid-flight:

```bash
find "$staging" -maxdepth 1 -mindepth 1 -type d -mtime +7 -exec rm -rf {} + 2>/dev/null
find "$codex_home_path/.tmp" -maxdepth 1 -mindepth 1 -name 'git-*' -type d -mtime +7 -exec rm -rf {} + 2>/dev/null
```

Never delete `"$codex_home_path"/.tmp/marketplaces/<name>` (the live marketplace checkouts), the `.staging.lock` files, or `"$codex_home_path"/.tmp/plugins*`. Confirm no plugin install or upgrade is running first (`pgrep -fl marketplace`).

---

## 8. Claude Desktop VM Images

Claude Desktop's local-agent mode ships a Linux VM. Each install keeps a full `rootfs.img`, so two app-support directories can mean nearly 20GB of duplicated disk images.

```bash
for d in "$HOME/Library/Application Support/Claude" "$HOME/Library/Application Support/Claude-3p"; do
  [ -d "$d/vm_bundles" ] && du -sh "$d/vm_bundles" && stat -f '%Sm %N' "$d"
  du -sh "$d"/vm_bundles/*/rootfs.img 2>/dev/null
done
```

These are not duplicate files with shared blocks. Different sizes mean different VM versions, and both are live for their respective app. Check which is in use before offering to remove one:

```bash
pgrep -fl "Claude.app" | head -3
stat -f '%Sm %N' "$HOME/Library/Application Support/Claude" "$HOME/Library/Application Support/Claude-3p" 2>/dev/null
```

Report the sizes and mtimes, and let the user pick. Removing a `vm_bundles` directory forces a multi-gigabyte re-download the next time local-agent mode starts, so this is a deliberate trade, never a default. Never delete `sessiondata.img` on its own; it holds in-progress session state.

---

## 9. App Caches and Downloaded Installers

`~/Library/Caches` is usually the second-largest directory on a developer Mac after `~/Library/Application Support`. Most of it is safe to clear, but the amounts are per-app, so show the list and let the user choose rather than wiping the directory.

```bash
du -sh ~/Library/Caches/* 2>/dev/null | sort -rh | head -20
```

Common large, safe entries: browser caches (`Comet`, `Google`, `Firefox`), Electron app caches, agent caches (`com.openai.codex`, `Codex`), updater caches (`*-updater`), and speech/model caches (`qwen3-speech`, `SiriTTS`).

Keep in mind:

- `ms-playwright` is a browser download cache. Clearing it breaks Playwright until `playwright install` runs again.
- Model caches under `~/.cache` or app caches (`qwen3-speech`, whisper models) cost a real download to restore. Confirm the user still wants the feature.
- `~/.cache/codex-runtimes`, `~/.cache/opencode`, and similar tool-runtime caches rebuild automatically on next launch.

### Downloaded installers
```bash
du -sh ~/Downloads/* 2>/dev/null | sort -rh | head -15
```
Look for superseded app installers (`.dmg`, `.pkg`, `.zip` with version numbers in the name). When several versions of the same app are present, the older ones are safe to remove. Ask before deleting anything that is not obviously an installer.

---

## Safety Rules

- Never delete the active postgres version (the one with a running service).
- Never delete `.terraform` dirs if a `terraform apply` is in progress.
- Never delete VS Code extensions that are currently installed and needed — this only removes old versions, the latest stays.
- Never remove a Codex or Claude Code worktree with active or unknown activity, dirty files, local-ahead commits, or unknown Git state.
- Never remove a plugin cache path referenced by an install record or active plugin state.
- Never delete a live Codex marketplace checkout, `.staging.lock`, or `.tmp/plugins*`. Only age-based `marketplace-*` staging children and `git-*` clones.
- Never delete the `java` link target, or a keg that `/opt/homebrew/opt/<formula>` points at. Check the symlink before removing any keg version.
- Never delete `~/.local/lib`, `~/.local/bin`, or `~/.bun/install/global` as "caches". Those are installed packages.
- Never delete a Claude `rootfs.img` without telling the user it costs a multi-gigabyte re-download.
- Always show `du -sh` before and after so the user can see the impact.
- If anything looks surprising (e.g., a `.terraform` dir that's 0 bytes or a path you don't recognize), pause and ask.
