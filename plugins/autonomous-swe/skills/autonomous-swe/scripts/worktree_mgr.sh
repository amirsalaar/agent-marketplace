#!/usr/bin/env bash
set -euo pipefail

# Isolated git worktree lifecycle manager for parallel task executors.
# Reuses existing base-workspace dependency caches (.venv, node_modules) via symlinks
# by default so parallel subsystem worktrees do not rebuild virtualenvs from scratch.
# Usage:
#   bash worktree_mgr.sh create <repo_root> <run_id> <task_id> <base_branch> [--isolated-deps]
#   bash worktree_mgr.sh merge-all <repo_root> <run_id> <base_branch> <feature_branch> <task_id...>
#   bash worktree_mgr.sh cleanup <repo_root> <run_id>

usage() {
  echo "Usage:" >&2
  echo "  $0 create <repo_root> <run_id> <task_id> <base_branch> [--isolated-deps]" >&2
  echo "  $0 merge-all <repo_root> <run_id> <base_branch> <feature_branch> <task_id...>" >&2
  echo "  $0 cleanup <repo_root> <run_id>" >&2
  exit 1
}

unlink_shared_dep_symlinks() {
  local wt_dir="$1"
  [ -d "$wt_dir" ] || return 0
  # Remove only symlinked .venv / node_modules inside the worktree before removal
  # so git/rm never risk touching base workspace dependency targets.
  find "$wt_dir" -maxdepth 3 -type l \( -name ".venv" -o -name "node_modules" \) -exec rm -f {} + 2>/dev/null || true
}

link_shared_dep_caches() {
  local repo_root="$1"
  local wt_dir="$2"
  python3 -c '
import json, os, subprocess, sys
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
wt = Path(sys.argv[2]).resolve()
linked = []
env_hints = {}

# Scan depth 0..2 (e.g. .venv, apps/api/.venv, apps/web/node_modules)
candidates = []
for root_name in (".venv", "node_modules"):
    p0 = repo / root_name
    if p0.is_dir() and not p0.is_symlink():
        candidates.append(Path(root_name))
for child in repo.iterdir():
    if child.name.startswith(".") or child.name in ("node_modules", ".venv") or not child.is_dir() or child.is_symlink():
        continue
    for root_name in (".venv", "node_modules"):
        p1 = child / root_name
        if p1.is_dir() and not p1.is_symlink():
            candidates.append(Path(child.name) / root_name)
    for grand in child.iterdir():
        if grand.name.startswith(".") or grand.name in ("node_modules", ".venv") or not grand.is_dir() or grand.is_symlink():
            continue
        for root_name in (".venv", "node_modules"):
            p2 = grand / root_name
            if p2.is_dir() and not p2.is_symlink():
                candidates.append(Path(child.name) / grand.name / root_name)

seen = set()
for rel in candidates:
    rel_s = rel.as_posix()
    if rel_s in seen:
        continue
    seen.add(rel_s)
    # Never link a tracked directory; only reuse ignored/untracked caches
    chk = subprocess.run(["git", "-C", str(repo), "ls-files", "--error-unmatch", rel_s], capture_output=True)
    if chk.returncode == 0:
        continue
    src = repo / rel
    dst = wt / rel
    if not dst.parent.exists() or dst.exists() or dst.is_symlink():
        continue
    try:
        os.symlink(str(src), str(dst))
        linked.append({"rel_path": rel_s, "target": str(src)})
        if rel.name == ".venv" and "UV_PROJECT_ENVIRONMENT" not in env_hints:
            env_hints["UV_PROJECT_ENVIRONMENT"] = str(src)
            env_hints["VIRTUAL_ENV"] = str(src)
    except OSError:
        pass

print(json.dumps({"shared_deps": linked, "env_hints": env_hints}))
' "$repo_root" "$wt_dir"
}

validate_id() {
  local label="$1"
  local val="$2"
  if [[ ! "$val" =~ ^[a-zA-Z0-9._-]+$ ]]; then
    echo "ERROR: Invalid $label '$val' (allowed: a-zA-Z0-9._-)" >&2
    exit 1
  fi
}

check_task_settled() {
  local repo_root="$1"
  local run_id="$2"
  local task_id="$3"
  local state_file="$repo_root/.agent/runs/$run_id/state.json"
  [ -f "$state_file" ] || return 0
  python3 -c '
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
tid = sys.argv[2]
tasks = data.get("tasks") or {}
check_ids = [tid] if tid != "*" else list(tasks.keys())
for k in check_ids:
    ds = (tasks.get(k) or {}).get("dispatch_state", "IDLE")
    if ds in ("RUNNING", "LOST"):
        print(f"ERROR: Refusing worktree mutation for task {k}: dispatch_state is {ds!r}. Confirm exit and call orchestrator.py settle-task first.", file=sys.stderr)
        sys.exit(3)
' "$state_file" "$task_id"
}

[ $# -ge 1 ] || usage
cmd="$1"
shift

case "$cmd" in
  create)
    [ $# -ge 4 ] && [ $# -le 5 ] || usage
    repo_root="$1"
    run_id="$2"
    task_id="$3"
    base_branch="$4"
    isolated_deps="0"
    if [ $# -eq 5 ]; then
      if [ "$5" = "--isolated-deps" ]; then
        isolated_deps="1"
      else
        usage
      fi
    fi
    validate_id "run_id" "$run_id"
    validate_id "task_id" "$task_id"
    check_task_settled "$repo_root" "$run_id" "$task_id"

    wt_dir="$repo_root/.agent/worktrees/$run_id/$task_id"
    branch="agent-tasks/$run_id/$task_id"

    mkdir -p "$(dirname "$wt_dir")"
    if [ -d "$wt_dir" ]; then
      unlink_shared_dep_symlinks "$wt_dir"
      git -C "$repo_root" worktree remove --force "$wt_dir" >/dev/null 2>&1 || rm -rf "$wt_dir"
    fi
    if git -C "$repo_root" show-ref --verify --quiet "refs/heads/$branch"; then
      git -C "$repo_root" branch -D "$branch" >/dev/null
    fi

    git -C "$repo_root" worktree add -b "$branch" "$wt_dir" "$base_branch" >/dev/null
    dep_json='{"shared_deps": [], "env_hints": {}}'
    if [ "$isolated_deps" = "0" ]; then
      dep_json="$(link_shared_dep_caches "$repo_root" "$wt_dir")"
    fi
    python3 -c '
import json, sys
dep = json.loads(sys.argv[4])
print(json.dumps({
    "task_id": sys.argv[1],
    "branch": sys.argv[2],
    "worktree_path": sys.argv[3],
    "shared_deps": dep.get("shared_deps", []),
    "env_hints": dep.get("env_hints", {}),
}))
' "$task_id" "$branch" "$wt_dir" "$dep_json"
    ;;

  merge-all)
    [ $# -ge 5 ] || usage
    repo_root="$1"
    run_id="$2"
    base_branch="$3"
    feature_branch="$4"
    shift 4
    task_ids=("$@")
    validate_id "run_id" "$run_id"

    git -C "$repo_root" checkout -B "$feature_branch" "$base_branch" >/dev/null
    for tid in "${task_ids[@]}"; do
      validate_id "task_id" "$tid"
      t_branch="agent-tasks/$run_id/$tid"
      if ! git -C "$repo_root" merge --no-ff -m "Merge $t_branch into $feature_branch" "$t_branch" >/dev/null; then
        git -C "$repo_root" merge --abort >/dev/null 2>&1 || true
        echo "ERROR: Merge conflict integrating $t_branch into $feature_branch" >&2
        exit 2
      fi
    done
    head_sha="$(git -C "$repo_root" rev-parse HEAD)"
    python3 -c 'import json, sys; print(json.dumps({"feature_branch": sys.argv[1], "head_sha": sys.argv[2], "merged_tasks": int(sys.argv[3])}))' \
      "$feature_branch" "$head_sha" "${#task_ids[@]}"
    ;;

  cleanup)
    [ $# -eq 2 ] || usage
    repo_root="$1"
    run_id="$2"
    validate_id "run_id" "$run_id"
    check_task_settled "$repo_root" "$run_id" "*"

    wt_parent="$repo_root/.agent/worktrees/$run_id"
    if [ -d "$wt_parent" ]; then
      for wt in "$wt_parent"/*; do
        [ -e "$wt" ] || continue
        unlink_shared_dep_symlinks "$wt"
        git -C "$repo_root" worktree remove --force "$wt" >/dev/null 2>&1 || rm -rf "$wt"
      done
      rmdir "$wt_parent" 2>/dev/null || true
    fi
    git -C "$repo_root" worktree prune >/dev/null 2>&1 || true

    while IFS= read -r b; do
      [ -n "$b" ] || continue
      git -C "$repo_root" branch -D "$b" >/dev/null 2>&1 || true
    done < <(git -C "$repo_root" for-each-ref --format='%(refname:short)' "refs/heads/agent-tasks/$run_id/")

    python3 -c 'import json, sys; print(json.dumps({"cleaned_run_id": sys.argv[1]}))' "$run_id"
    ;;

  *)
    usage
    ;;
esac
