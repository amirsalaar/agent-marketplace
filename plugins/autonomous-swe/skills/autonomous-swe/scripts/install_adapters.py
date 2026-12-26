#!/usr/bin/env python3
"""Cross-harness adapter installer & Codex TOML generator for autonomous-swe.

Installs harness-specific adapters without duplicating skills, scripts, or hook logic:
  - antigravity: links ~/.gemini/config/plugins/autonomous-swe/ using com.google.antigravity/hooks.json
  - pi:          symlinks ~/.pi/agent/extensions/autonomous-swe-hooks.ts
  - codex:       symlinks swe-*.toml agents into ~/.codex/agents/ and merges hooks into ~/.codex/hooks.json

Usage:
  python3 install_adapters.py generate-codex-agents
  python3 install_adapters.py install --harnesses antigravity,pi,codex [--home PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
AGENTS_MD_DIR = PLUGIN_ROOT / "agents"
CODEX_DIR = PLUGIN_ROOT / "com.openai.codex"
CODEX_AGENTS_DIR = CODEX_DIR / "agents"
ANTIGRAVITY_HOOKS = PLUGIN_ROOT / "com.google.antigravity" / "hooks.json"
PI_EXTENSION = PLUGIN_ROOT / "dev.pi.coding-agent" / "extensions" / "autonomous-swe-hooks.ts"


def _parse_agent_markdown(path: Path) -> tuple[str, str, str]:
    text = path.read_text(encoding="utf-8")
    name = path.stem
    desc = ""
    body = text
    if text.startswith("---\n"):
        end = text.find("\n---\n", 4)
        if end != -1:
            fm = text[4:end]
            body = text[end + 5 :].strip()
            for line in fm.splitlines():
                if line.startswith("name:"):
                    name = line.split(":", 1)[1].strip().strip('"').strip("'")
                elif line.startswith("description:"):
                    desc = line.split(":", 1)[1].strip().strip('"').strip("'")
    return name, desc, body


def _toml_escape_basic(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def generate_codex_agents() -> list[str]:
    CODEX_AGENTS_DIR.mkdir(parents=True, exist_ok=True)
    generated: list[str] = []
    for md_file in sorted(AGENTS_MD_DIR.glob("swe-*.md")):
        name, desc, body = _parse_agent_markdown(md_file)
        safe_body = body.replace('"""', '\\"\\"\\"')
        toml_text = (
            f'name = "{_toml_escape_basic(name)}"\n'
            f'description = "{_toml_escape_basic(desc)}"\n'
            f'developer_instructions = """\n{safe_body}\n"""\n'
        )
        out_path = CODEX_AGENTS_DIR / f"{name}.toml"
        out_path.write_text(toml_text, encoding="utf-8")
        generated.append(str(out_path))
    return generated


def _ensure_symlink(link_path: Path, target_path: Path, dry_run: bool) -> str:
    if dry_run:
        return f"DRY_RUN symlink {link_path} -> {target_path}"
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if link_path.is_symlink() or link_path.exists():
        if link_path.is_symlink():
            link_path.unlink()
        elif link_path.is_file():
            link_path.unlink()
        else:
            raise RuntimeError(f"Refusing to overwrite non-symlink directory: {link_path}")
    link_path.symlink_to(target_path)
    return f"linked {link_path} -> {target_path}"


def install_antigravity(home: Path, dry_run: bool) -> list[str]:
    """Assemble ~/.gemini/config/plugins/autonomous-swe/ with Antigravity-native hooks.json."""
    dest = home / ".gemini" / "config" / "plugins" / "autonomous-swe"
    actions: list[str] = []
    if not dry_run:
        dest.mkdir(parents=True, exist_ok=True)
    for item in ("plugin.json", "README.md", "skills", "agents", "hooks"):
        actions.append(_ensure_symlink(dest / item, PLUGIN_ROOT / item, dry_run))
    actions.append(_ensure_symlink(dest / "hooks.json", ANTIGRAVITY_HOOKS, dry_run))
    return actions


def install_pi(home: Path, dry_run: bool) -> list[str]:
    dest = home / ".pi" / "agent" / "extensions" / "autonomous-swe-hooks.ts"
    return [_ensure_symlink(dest, PI_EXTENSION, dry_run)]


def _merge_codex_hooks(hooks_path: Path, dry_run: bool) -> str:
    template = json.loads((CODEX_DIR / "hooks.json").read_text(encoding="utf-8"))
    plugin_root_str = str(PLUGIN_ROOT)

    existing: dict[str, Any] = {"hooks": {}}
    if hooks_path.is_file():
        existing = json.loads(hooks_path.read_text(encoding="utf-8"))
        if not isinstance(existing.get("hooks"), dict):
            existing["hooks"] = {}

    added = 0
    for event_name, groups in (template.get("hooks") or {}).items():
        cur_groups = existing["hooks"].setdefault(event_name, [])
        existing_cmds = {
            h.get("command")
            for g in cur_groups
            if isinstance(g, dict)
            for h in (g.get("hooks") or [])
            if isinstance(h, dict)
        }
        for grp in groups:
            rendered_hooks = []
            for h in grp.get("hooks") or []:
                cmd = str(h.get("command", "")).replace("{PLUGIN_ROOT}", plugin_root_str)
                if cmd not in existing_cmds:
                    rendered_hooks.append({"type": h.get("type", "command"), "command": cmd})
                    existing_cmds.add(cmd)
                    added += 1
            if rendered_hooks:
                cur_groups.append({"hooks": rendered_hooks})

    if dry_run:
        return f"DRY_RUN merge {added} hook command(s) into {hooks_path}"
    hooks_path.parent.mkdir(parents=True, exist_ok=True)
    hooks_path.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")
    return f"merged {added} hook command(s) into {hooks_path}"


def install_codex(home: Path, dry_run: bool) -> list[str]:
    if not list(CODEX_AGENTS_DIR.glob("swe-*.toml")):
        generate_codex_agents()
    actions: list[str] = []
    dest_agents = home / ".codex" / "agents"
    for toml_file in sorted(CODEX_AGENTS_DIR.glob("swe-*.toml")):
        actions.append(_ensure_symlink(dest_agents / toml_file.name, toml_file, dry_run))
    actions.append(_merge_codex_hooks(home / ".codex" / "hooks.json", dry_run))
    return actions


def main() -> int:
    parser = argparse.ArgumentParser(description="autonomous-swe cross-harness adapter manager")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("generate-codex-agents", help="Generate com.openai.codex/agents/swe-*.toml from agents/*.md")

    p_inst = sub.add_parser("install", help="Install adapters for selected harnesses")
    p_inst.add_argument(
        "--harnesses",
        default="antigravity,pi,codex",
        help="Comma-separated list from: antigravity,pi,codex",
    )
    p_inst.add_argument("--home", default=str(Path.home()), help="Target HOME directory")
    p_inst.add_argument("--dry-run", action="store_true")

    args = parser.parse_args()
    if args.command == "generate-codex-agents":
        files = generate_codex_agents()
        print(json.dumps({"generated": len(files), "files": files}, indent=2))
        return 0

    home = Path(args.home).expanduser().resolve()
    requested = [h.strip().lower() for h in args.harnesses.split(",") if h.strip()]
    report: dict[str, list[str]] = {}
    for h in requested:
        if h == "antigravity":
            report[h] = install_antigravity(home, args.dry_run)
        elif h == "pi":
            report[h] = install_pi(home, args.dry_run)
        elif h == "codex":
            report[h] = install_codex(home, args.dry_run)
        else:
            print(f"ERROR: Unsupported adapter target '{h}' (supported: antigravity, pi, codex)", file=sys.stderr)
            return 1

    print(json.dumps({"home": str(home), "dry_run": args.dry_run, "actions": report}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
