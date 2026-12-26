#!/usr/bin/env python3
"""Cross-machine portable configuration resolver, deterministic harness/model verifier,
workflow-skill resolver, and doctor for autonomous-swe.

Resolution precedence (zero conflict with other tools):
  1. Explicit --config path or AUTONOMOUS_SWE_CONFIG environment variable.
  2. User-global XDG config (${XDG_CONFIG_HOME:-$HOME/.config}/autonomous-swe/config.json),
     falling back to ${PLUGIN_DATA}/config.json in sandboxed plugin runtimes.
  3. Optional project-local override (<repo>/.agent/autonomous-swe.config.json)
     deep-merged on top of the base config.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

try:
    import tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:
    tomllib = None  # type: ignore[assignment]

CONFIG_VERSION = 1
HARNESS_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
MODEL_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}$")

HARNESS_ALIASES: dict[str, str] = {
    "github-copilot": "copilot",
    "github_copilot": "copilot",
    "gh-copilot": "copilot",
    "claude-code": "claude",
    "claude_code": "claude",
    "agy": "antigravity",
    "openai-codex": "codex",
    "cursor-agent": "cursor",
}

HARNESS_REGISTRY: dict[str, dict[str, Any]] = {
    "claude": {
        "display_name": "Claude Code",
        "cli": "claude",
        "suggested_models": ["claude-opus-4-6", "claude-sonnet-4-6", "opus", "sonnet"],
        "planner_models": ["claude-opus-4-6", "opus", "claude-sonnet-4-6"],
        "executor_models": ["claude-sonnet-4-6", "sonnet", "claude-haiku-4-5-20251001"],
        "effort_flag": "--effort",
        "default_efforts": ["low", "medium", "high", "xhigh", "max"],
        "install_hint": "npm install -g @anthropic-ai/claude-code",
    },
    "codex": {
        "display_name": "OpenAI Codex CLI",
        "cli": "codex",
        "suggested_models": ["gpt-5.4", "gpt-5.3-codex", "o3"],
        "planner_models": ["gpt-5.4", "o3", "gpt-5.3-codex"],
        "executor_models": ["gpt-5.3-codex", "gpt-5-mini", "gpt-5.4"],
        "effort_flag": "-c model_reasoning_effort=<level>",
        "default_efforts": ["low", "medium", "high", "xhigh", "max"],
        "install_hint": "npm install -g @openai/codex",
    },
    "copilot": {
        "display_name": "GitHub Copilot CLI",
        "cli": "copilot",
        "suggested_models": ["claude-opus-4.6", "claude-sonnet-4.6", "gpt-5.3-codex", "auto"],
        "planner_models": ["claude-opus-4.6", "gpt-5.4", "claude-sonnet-4.6"],
        "executor_models": ["claude-sonnet-4.6", "gpt-5.3-codex", "auto"],
        "effort_flag": "--reasoning-effort",
        "default_efforts": ["none", "minimal", "low", "medium", "high", "xhigh", "max"],
        "install_hint": "brew install copilot-cli (or npm install -g @github/copilot)",
    },
    "pi": {
        "display_name": "Pi Coding Agent",
        "cli": "pi",
        "suggested_models": ["default"],
        "planner_models": ["default"],
        "executor_models": ["default"],
        "effort_flag": "--thinking",
        "default_efforts": ["off", "minimal", "low", "medium", "high", "xhigh", "max"],
        "install_hint": "npm install -g @mariozechner/pi-coding-agent",
    },
    "antigravity": {
        "display_name": "Google Antigravity",
        "cli": "agy",
        "suggested_models": ["gemini-3.1-pro-high", "gemini-3.1-pro-low", "gemini-3-flash"],
        "planner_models": ["gemini-3.1-pro-high", "gemini-3.1-pro-low"],
        "executor_models": ["gemini-3-flash", "gemini-3.1-pro-low"],
        "effort_flag": "model_suffix",
        "default_efforts": ["low", "medium", "high", "xhigh"],
        "install_hint": "Install Google Antigravity CLI (agy)",
    },
    "opencode": {
        "display_name": "OpenCode",
        "cli": "opencode",
        "suggested_models": ["default"],
        "planner_models": ["default"],
        "executor_models": ["default"],
        "effort_flag": "--reasoning-effort",
        "default_efforts": ["low", "medium", "high"],
        "install_hint": "brew install opencode",
    },
    "cursor": {
        "display_name": "Cursor Agent",
        "cli": "cursor-agent",
        "suggested_models": ["default"],
        "planner_models": ["default"],
        "executor_models": ["default"],
        "effort_flag": "--reasoning-effort",
        "default_efforts": ["low", "medium", "high"],
        "install_hint": "Install Cursor CLI (cursor-agent)",
    },
    "hermes": {
        "display_name": "Hermes",
        "cli": "hermes",
        "suggested_models": ["default"],
        "planner_models": ["default"],
        "executor_models": ["default"],
        "effort_flag": "--reasoning-effort",
        "default_efforts": ["low", "medium", "high"],
        "install_hint": "Install Hermes agent CLI",
    },
}

CLAUDE_CLI_ALIASES = ["default", "opus", "sonnet", "haiku", "fable", "opusplan"]

VALID_REASONING_EFFORTS: tuple[str, ...] = ("none", "off", "minimal", "low", "medium", "high", "xhigh", "max")
REASONING_EFFORT_ALIASES: dict[str, str] = {
    "med": "medium",
    "mid": "medium",
    "extra-high": "xhigh",
    "extra_high": "xhigh",
    "extrahigh": "xhigh",
    "disabled": "none",
}
DEFAULT_ROLE_EFFORTS: dict[str, str] = {
    "planner": "high",
    "executor": "medium",
    "reviewer": "high",
}
AGY_EFFORT_SUFFIX_RE = re.compile(r"^(?P<base>.+)-(?P<effort>xhigh|high|medium|low)$", re.IGNORECASE)

OPTIONAL_COMPANION_SKILLS: list[dict[str, Any]] = [
    {
        "name": "archify",
        "used_by": ["swe-docs-sync", "swe-planner"],
        "purpose": "Architecture & workflow HTML/SVG diagrams",
        "install_hint": "npx skills add https://archify.si --skill archify -y",
    },
    {
        "name": "security-audit",
        "used_by": ["swe-reviewer-security"],
        "purpose": "Diff-scoped vulnerability review checklist",
        "install_hint": "sksync add cloudflare/security-audit-skill --sparse skills/security-audit --skill security-audit",
    },
    {
        "name": "humanizer",
        "used_by": ["swe-docs-sync"],
        "purpose": "Polish README and PR prose",
        "install_hint": "sksync add blader/humanizer --skill humanizer",
    },
    {
        "name": "gh-stack",
        "used_by": ["swe-planner"],
        "purpose": "Stacked PR planning for large multi-layer tasks",
        "install_hint": "sksync add github/gh-stack --sparse skills/gh-stack --skill gh-stack",
    },
]


def normalize_harness_id(raw: str) -> str:
    cleaned = raw.strip().lower()
    return HARNESS_ALIASES.get(cleaned, cleaned)


def normalize_reasoning_effort(raw: str | None) -> str | None:
    if raw is None:
        return None
    cleaned = str(raw).strip().lower()
    if not cleaned or cleaned in ("default", "unset", "auto"):
        return None
    return REASONING_EFFORT_ALIASES.get(cleaned, cleaned)


def role_reasoning_effort(role_entry: dict[str, Any] | None) -> str | None:
    if not isinstance(role_entry, dict):
        return None
    raw = role_entry.get("reasoning_effort")
    if raw is None:
        raw = role_entry.get("reasoning")
    return normalize_reasoning_effort(raw) if isinstance(raw, str) else None


def effort_cli_args(harness_id: str, effort: str | None, dispatch_backend: str = "cli") -> list[str]:
    eff = normalize_reasoning_effort(effort)
    if not eff:
        return []
    if dispatch_backend == "orca":
        return ["--effort", eff]
    hid = normalize_harness_id(harness_id)
    if hid == "claude":
        return ["--effort", eff]
    if hid == "codex":
        return ["-c", f"model_reasoning_effort={eff}"]
    if hid == "copilot":
        return ["--reasoning-effort", eff]
    if hid == "pi":
        return ["--thinking", eff]
    if hid == "antigravity":
        return []
    return ["--reasoning-effort", eff]


def _extract_version_tuple(model_id: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"(?<![0-9])([0-9]{1,2})(?![0-9])", model_id)]
    return tuple(nums[:3]) if nums else (0,)


def _score_model_for_role(role: str, model_id: str, harness_id: str) -> tuple[int, tuple[int, ...]]:
    """Return higher score for better fit: strong frontier models for planner/reviewer, fast/cheaper workhorse models for executor."""
    low = model_id.strip().lower()
    ver = _extract_version_tuple(low)
    is_workhorse_role = role == "executor"

    if low in ("auto", "default"):
        return (20 if is_workhorse_role else 5, ver)

    is_strong_family = any(
        k in low for k in ("opus", "fable", "neon", "o3", "o4", "pro", "ultra", "max", "astra")
    )
    is_workhorse_family = any(
        k in low for k in ("sonnet", "codex", "flash", "mini", "carbon", "hydrogen", "haiku", "nano", "lite", "argon", "terra")
    )
    is_ultra_light = any(k in low for k in ("haiku", "nano", "lite", "argon", "mini"))
    has_high_suffix = low.endswith(("-high", "-xhigh"))
    has_mid_suffix = low.endswith("-medium")
    has_low_suffix = low.endswith("-low")

    if is_workhorse_role:
        score = 50
        if "sonnet" in low or "codex" in low or "flash" in low or "carbon" in low or "hydrogen" in low or "terra" in low:
            score += 40
        elif is_ultra_light:
            score += 30
        if is_strong_family and not is_workhorse_family:
            score -= 25
        if has_mid_suffix:
            score += 15
        elif has_low_suffix:
            score += 8
        elif has_high_suffix:
            score -= 12
        return (score, ver)

    # Planner & Reviewer: prioritize strongest frontier reasoning models
    score = 50
    if "opus" in low or "neon" in low or "o3" in low or "o4" in low or "astra" in low:
        score += 45
    elif "fable" in low or "pro" in low:
        score += 35
    elif re.search(r"gpt-[5-9](?:\.[0-9]+)?$", low):
        score += 38
    if "codex" in low:
        score -= 10
    if "sonnet" in low:
        score += 10
    if is_ultra_light or "flash" in low:
        score -= 30
    if has_high_suffix:
        score += 15
    elif has_mid_suffix:
        score += 5
    elif has_low_suffix:
        score -= 15
    return (score, ver)


def recommend_models_for_role(
    role: str,
    models: list[str],
    harness_id: str,
) -> list[str]:
    """Order candidate models with strongest frontier models first for planner/reviewer and workhorse/cheaper models first for executor."""
    if not models:
        return []
    indexed = list(enumerate(models))
    indexed.sort(
        key=lambda pair: (
            _score_model_for_role(role, pair[1], harness_id)[0],
            _score_model_for_role(role, pair[1], harness_id)[1],
            -pair[0],
        ),
        reverse=True,
    )
    return [m for _, m in indexed]


def recommend_effort_for_role(role: str, supported_efforts: list[str]) -> str | None:
    if not supported_efforts:
        return None
    preferred = DEFAULT_ROLE_EFFORTS.get(role, "medium")
    if preferred in supported_efforts:
        return preferred
    fallback_order = ["medium", "high", "low"] if role == "executor" else ["high", "medium", "xhigh", "max", "low"]
    for cand in fallback_order:
        if cand in supported_efforts:
            return cand
    return supported_efforts[0]


def _resolve_home(home_dir: str | Path | None = None) -> Path:
    return Path(home_dir).expanduser().resolve() if home_dir else Path.home()


def default_global_config_path(home_dir: str | Path | None = None) -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        base = Path(xdg).expanduser()
    else:
        base = _resolve_home(home_dir) / ".config"
    return base / "autonomous-swe" / "config.json"


def plugin_data_config_path() -> Path | None:
    pdata = os.environ.get("PLUGIN_DATA", "").strip()
    if not pdata:
        return None
    return Path(pdata).expanduser() / "config.json"


def repo_override_config_path(repo_root: str | Path) -> Path:
    return Path(repo_root).resolve() / ".agent" / "autonomous-swe.config.json"


def ensure_agent_readme(repo_root: str | Path) -> Path:
    """Create `<repo>/.agent/README.md` from template if it does not already exist."""
    agent_dir = Path(repo_root).resolve() / ".agent"
    agent_dir.mkdir(parents=True, exist_ok=True)
    readme_path = agent_dir / "README.md"
    if not readme_path.exists():
        tmpl = Path(__file__).resolve().parent.parent / "templates" / "agent-README.md"
        if tmpl.is_file():
            readme_path.write_text(tmpl.read_text(encoding="utf-8"), encoding="utf-8")
    return readme_path


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge(merged[k], v)
        else:
            merged[k] = v
    return merged


def cli_binary_for_harness(harness_id: str, config: dict[str, Any] | None = None) -> str:
    hid = normalize_harness_id(harness_id)
    custom_cli = ((config or {}).get("harnesses") or {}).get("custom_cli") or {}
    if hid in custom_cli:
        return str(custom_cli[hid])
    if harness_id in custom_cli:
        return str(custom_cli[harness_id])
    if hid in HARNESS_REGISTRY:
        return str(HARNESS_REGISTRY[hid]["cli"])
    return hid


def _dedupe_preserve(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            out.append(s)
    return out


def _run_probe(
    cmd: list[str],
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    timeout: float = 8.0,
) -> str:
    env = os.environ.copy()
    if path_env is not None:
        env["PATH"] = path_env
    if home_dir is not None:
        env["HOME"] = str(_resolve_home(home_dir))
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout or ""


def _probe_claude_models(
    home: Path,
) -> tuple[list[str], list[str], dict[str, str], dict[str, list[str]], list[str], str | None]:
    models: list[str] = []
    aliases: list[str] = []
    display_names: dict[str, str] = {}
    efforts_by_model: dict[str, list[str]] = {}
    all_efforts: list[str] = []
    sources: list[str] = []

    catalog_dir = home / ".claude" / "cache" / "model-catalog"
    if catalog_dir.is_dir():
        for cat_file in sorted(catalog_dir.glob("published-*.json")):
            if cat_file.name == "published-floor.json":
                continue
            try:
                data = json.loads(cat_file.read_text(encoding="utf-8"))
                cc = ((data.get("document") or {}).get("surfaces") or {}).get("cc") or {}
                for cfg in cc.get("model_selector_config") or []:
                    for m in cfg.get("models") or []:
                        mid = m.get("id")
                        if isinstance(mid, str) and mid.strip():
                            clean_id = mid.strip()
                            models.append(clean_id)
                            if isinstance(m.get("name"), str) and m["name"].strip():
                                display_names[clean_id] = m["name"].strip()
                            thinking = m.get("thinking")
                            if isinstance(thinking, dict) and isinstance(thinking.get("effort_options"), list):
                                effs = [
                                    str(o.get("id")).strip().lower()
                                    for o in thinking["effort_options"]
                                    if isinstance(o, dict) and isinstance(o.get("id"), str) and o["id"].strip()
                                ]
                                efforts_by_model[clean_id] = _dedupe_preserve(effs)
                                all_efforts.extend(effs)
                            elif "thinking" in m and m.get("thinking") is None:
                                efforts_by_model[clean_id] = []
                for st in cc.get("model_selector_state") or []:
                    for m in st.get("thinking_by_model") or []:
                        mid = m.get("id")
                        if isinstance(mid, str) and mid.strip():
                            models.append(mid.strip())
                if models:
                    sources.append(f"catalog:{cat_file}")
            except Exception:
                continue

    access_file = home / ".claude" / "cache" / "model-access.json"
    if access_file.is_file():
        try:
            data = json.loads(access_file.read_text(encoding="utf-8"))
            entries = data.get("entries") or {}
            before = len(models)
            for account_map in entries.values():
                if not isinstance(account_map, dict):
                    continue
                for mid, status_obj in account_map.items():
                    if isinstance(mid, str) and isinstance(status_obj, dict) and status_obj.get("s") == "ok":
                        models.append(mid.strip())
            if len(models) > before:
                sources.append(f"cache:{access_file}")
        except Exception:
            pass

    settings_file = home / ".claude" / "settings.json"
    if settings_file.is_file():
        try:
            data = json.loads(settings_file.read_text(encoding="utf-8"))
            before = len(models)
            for key in ("model", "advisorModel"):
                val = data.get(key)
                if isinstance(val, str) and val.strip():
                    models.append(val.strip())
            avail = data.get("availableModels")
            if isinstance(avail, list):
                for val in avail:
                    if isinstance(val, str) and val.strip():
                        models.append(val.strip())
            env_map = data.get("env") or {}
            if isinstance(env_map, dict):
                for ek in ("ANTHROPIC_MODEL", "CLAUDE_MODEL"):
                    ev = env_map.get(ek)
                    if isinstance(ev, str) and ev.strip():
                        models.append(ev.strip())
            if len(models) > before:
                sources.append(f"settings:{settings_file}")
        except Exception:
            pass

    models = _dedupe_preserve(models)
    if models:
        aliases = list(CLAUDE_CLI_ALIASES)
    supported_efforts = _dedupe_preserve(all_efforts) or list(HARNESS_REGISTRY["claude"]["default_efforts"])
    return models, aliases, display_names, efforts_by_model, supported_efforts, (", ".join(sources) if sources else None)


def _probe_codex_models(
    home: Path,
) -> tuple[list[str], list[str], dict[str, str], dict[str, list[str]], list[str], str | None]:
    models: list[str] = []
    display_names: dict[str, str] = {}
    efforts_by_model: dict[str, list[str]] = {}
    all_efforts: list[str] = []
    sources: list[str] = []

    config_toml = home / ".codex" / "config.toml"
    catalog_candidates: list[Path] = []
    configured_model: str | None = None
    if config_toml.is_file():
        try:
            raw_toml = config_toml.read_text(encoding="utf-8")
            if tomllib is not None:
                parsed = tomllib.loads(raw_toml)
                cat_str = parsed.get("model_catalog_json")
                m_str = parsed.get("model")
            else:
                m_cat = re.search(r'^\s*model_catalog_json\s*=\s*"([^"]+)"', raw_toml, re.MULTILINE)
                m_mod = re.search(r'^\s*model\s*=\s*"([^"]+)"', raw_toml, re.MULTILINE)
                cat_str = m_cat.group(1) if m_cat else None
                m_str = m_mod.group(1) if m_mod else None
            if isinstance(cat_str, str) and cat_str.strip():
                catalog_candidates.append(Path(cat_str).expanduser())
            if isinstance(m_str, str) and m_str.strip():
                configured_model = m_str.strip()
        except Exception:
            pass

    if not catalog_candidates:
        catalog_candidates.extend(
            [
                home / ".codex" / "models_cache.json",
                home / ".codex" / "model_catalog.json",
            ]
        )

    for cand in catalog_candidates:
        if not cand.is_file():
            continue
        try:
            data = json.loads(cand.read_text(encoding="utf-8"))
            extracted: list[str] = []
            if isinstance(data, dict):
                for list_key in ("models", "data"):
                    raw_list = data.get(list_key)
                    if isinstance(raw_list, list):
                        for item in raw_list:
                            if isinstance(item, str) and item.strip():
                                extracted.append(item.strip())
                            elif isinstance(item, dict):
                                slug = item.get("slug") or item.get("id")
                                if isinstance(slug, str) and slug.strip():
                                    clean_slug = slug.strip()
                                    extracted.append(clean_slug)
                                    dn = item.get("display_name") or item.get("name")
                                    if isinstance(dn, str) and dn.strip():
                                        display_names[clean_slug] = dn.strip()
                                    srl = item.get("supported_reasoning_levels")
                                    if isinstance(srl, list):
                                        effs = [
                                            str(x.get("effort") if isinstance(x, dict) else x).strip().lower()
                                            for x in srl
                                            if (isinstance(x, dict) and x.get("effort")) or isinstance(x, str)
                                        ]
                                        efforts_by_model[clean_slug] = _dedupe_preserve(effs)
                                        all_efforts.extend(effs)
            if extracted:
                models.extend(extracted)
                sources.append(f"catalog:{cand}")
                break
        except Exception:
            continue

    if configured_model:
        models.append(configured_model)
        if not sources:
            sources.append(f"config:{config_toml}")

    models = _dedupe_preserve(models)
    supported_efforts = _dedupe_preserve(all_efforts) or list(HARNESS_REGISTRY["codex"]["default_efforts"])
    return models, [], display_names, efforts_by_model, supported_efforts, (", ".join(sources) if sources else None)


def _probe_copilot_models(
    resolved_bin: str | None,
    home: Path,
    path_env: str | None,
    home_dir: str | Path | None,
    timeout: float,
) -> tuple[list[str], list[str], dict[str, str], dict[str, list[str]], list[str], str | None]:
    models: list[str] = []
    sources: list[str] = []
    parsed_efforts: list[str] = []

    if resolved_bin:
        out = _run_probe([resolved_bin, "help", "config"], path_env=path_env, home_dir=home_dir, timeout=timeout)
        if out:
            in_model_block = False
            in_effort_block = False
            effort_text_parts: list[str] = []
            for line in out.splitlines():
                if "`model`:" in line:
                    in_model_block = True
                    in_effort_block = False
                    continue
                if "`effortLevel`:" in line:
                    in_effort_block = True
                    in_model_block = False
                    effort_text_parts.append(line)
                    continue
                if in_model_block:
                    if re.match(r"^\s{1,3}`[^`]+`:", line):
                        in_model_block = False
                    else:
                        m = re.match(r'^\s*-\s*"([^"]+)"\s*$', line)
                        if m:
                            models.append(m.group(1).strip())
                elif in_effort_block:
                    if re.match(r"^\s{1,3}`[^`]+`:", line):
                        in_effort_block = False
                    else:
                        effort_text_parts.append(line)
            if effort_text_parts:
                joined = " ".join(effort_text_parts).lower()
                for cand in VALID_REASONING_EFFORTS:
                    if re.search(rf"\b{re.escape(cand)}\b", joined):
                        parsed_efforts.append(cand)
            if models:
                sources.append(f"cli:{Path(resolved_bin).name} help config")

    for cfg_name in ("settings.json", "config.json"):
        cfg_file = home / ".copilot" / cfg_name
        if not cfg_file.is_file():
            continue
        try:
            raw = cfg_file.read_text(encoding="utf-8")
            # Strip leading // comments if present (config.json uses JSONC comments)
            cleaned = "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("//"))
            data = json.loads(cleaned)
            mval = data.get("model")
            if isinstance(mval, str) and mval.strip():
                models.append(mval.strip())
                sources.append(f"config:{cfg_file}")
        except Exception:
            continue

    models = _dedupe_preserve(models)
    if models and "auto" not in models:
        models.insert(0, "auto")
    supported_efforts = _dedupe_preserve(parsed_efforts) or list(HARNESS_REGISTRY["copilot"]["default_efforts"])
    return models, [], {}, {}, supported_efforts, (", ".join(sources) if sources else None)


def _probe_pi_models(
    resolved_bin: str | None,
    home: Path,
    path_env: str | None,
    home_dir: str | Path | None,
    timeout: float,
) -> tuple[list[str], list[str], dict[str, str], dict[str, list[str]], list[str], str | None]:
    models: list[str] = []
    aliases: list[str] = []
    sources: list[str] = []

    if resolved_bin:
        out = _run_probe([resolved_bin, "--list-models"], path_env=path_env, home_dir=home_dir, timeout=timeout)
        if out:
            for line in out.splitlines():
                stripped = line.strip()
                if not stripped or stripped.lower().startswith("provider ") or set(stripped) <= {"-", " ", "="}:
                    continue
                parts = stripped.split()
                if len(parts) >= 2 and MODEL_TOKEN_RE.match(parts[0]) and MODEL_TOKEN_RE.match(parts[1]):
                    provider, mid = parts[0], parts[1]
                    full_id = mid if mid.startswith(f"{provider}/") else f"{provider}/{mid}"
                    models.append(full_id)
                    aliases.append(mid)
            if models:
                sources.append(f"cli:{Path(resolved_bin).name} --list-models")

    models_json = home / ".pi" / "agent" / "models.json"
    if models_json.is_file():
        try:
            data = json.loads(models_json.read_text(encoding="utf-8"))
            providers = data.get("providers") or {}
            before = len(models)
            for pname, pcfg in providers.items():
                if not isinstance(pcfg, dict):
                    continue
                for m in pcfg.get("models") or []:
                    if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"].strip():
                        mid = m["id"].strip()
                        models.append(f"{pname}/{mid}")
                        aliases.append(mid)
            if len(models) > before:
                sources.append(f"config:{models_json}")
        except Exception:
            pass

    settings_json = home / ".pi" / "agent" / "settings.json"
    if settings_json.is_file():
        try:
            data = json.loads(settings_json.read_text(encoding="utf-8"))
            dm = data.get("defaultModel")
            dp = data.get("defaultProvider")
            if isinstance(dm, str) and dm.strip():
                if isinstance(dp, str) and dp.strip():
                    models.append(f"{dp.strip()}/{dm.strip()}")
                aliases.append(dm.strip())
                if not sources:
                    sources.append(f"config:{settings_json}")
        except Exception:
            pass

    return (
        _dedupe_preserve(models),
        _dedupe_preserve(aliases),
        {},
        {},
        list(HARNESS_REGISTRY["pi"]["default_efforts"]),
        (", ".join(sources) if sources else None),
    )


def _probe_antigravity_models(
    resolved_bin: str | None,
    path_env: str | None,
    home_dir: str | Path | None,
    timeout: float,
) -> tuple[list[str], list[str], dict[str, str], dict[str, list[str]], list[str], str | None]:
    models: list[str] = []
    display_names: dict[str, str] = {}
    efforts_by_model: dict[str, list[str]] = {}
    all_efforts: list[str] = []
    if not resolved_bin:
        return [], [], {}, {}, list(HARNESS_REGISTRY["antigravity"]["default_efforts"]), None
    out = _run_probe([resolved_bin, "models"], path_env=path_env, home_dir=home_dir, timeout=timeout)
    if not out:
        return [], [], {}, {}, list(HARNESS_REGISTRY["antigravity"]["default_efforts"]), None
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith(("fetching ", "available ", "usage:")):
            continue
        if "\t" in stripped:
            mid, dname = [p.strip() for p in stripped.split("\t", 1)]
        else:
            parts = re.split(r"\s{2,}", stripped, maxsplit=1)
            mid = parts[0].strip()
            dname = parts[1].strip() if len(parts) > 1 else ""
        if MODEL_TOKEN_RE.match(mid):
            models.append(mid)
            if dname:
                display_names[mid] = dname
            ms = AGY_EFFORT_SUFFIX_RE.match(mid)
            if ms:
                eff = ms.group("effort").lower()
                efforts_by_model[mid] = [eff]
                all_efforts.append(eff)
    models = _dedupe_preserve(models)
    supported_efforts = _dedupe_preserve(all_efforts) or list(HARNESS_REGISTRY["antigravity"]["default_efforts"])
    return models, [], display_names, efforts_by_model, supported_efforts, (f"cli:{Path(resolved_bin).name} models" if models else None)


def _probe_generic_models_cmd(
    resolved_bin: str | None,
    path_env: str | None,
    home_dir: str | Path | None,
    timeout: float,
) -> tuple[list[str], list[str], dict[str, str], str | None]:
    if not resolved_bin:
        return [], [], {}, None
    out = _run_probe([resolved_bin, "models"], path_env=path_env, home_dir=home_dir, timeout=timeout)
    if not out:
        return [], [], {}, None
    models: list[str] = []
    for line in out.splitlines():
        stripped = line.strip()
        if not stripped or stripped.lower().startswith(("usage:", "available ", "fetching ")):
            continue
        tok = stripped.split()[0]
        if MODEL_TOKEN_RE.match(tok):
            models.append(tok)
    models = _dedupe_preserve(models)
    return models, [], {}, (f"cli:{Path(resolved_bin).name} models" if models else None)


def _probe_hermes_models(home: Path) -> tuple[list[str], list[str], dict[str, str], str | None]:
    cfg_yaml = home / ".hermes" / "config.yaml"
    if not cfg_yaml.is_file():
        return [], [], {}, None
    models: list[str] = []
    try:
        text = cfg_yaml.read_text(encoding="utf-8")
        for m in re.finditer(r'^\s*(?:model|default_model)\s*:\s*["\']?([A-Za-z0-9._:/@-]+)["\']?\s*$', text, re.MULTILINE):
            val = m.group(1).strip()
            if val and val not in ("null", "none", "true", "false"):
                models.append(val)
    except Exception:
        return [], [], {}, None
    models = _dedupe_preserve(models)
    return models, [], {}, (f"config:{cfg_yaml}" if models else None)


MODEL_CACHE_TTL_SECONDS = 86_400  # 24h TTL; auto-invalidated on binary/catalog mtime changes


def _model_cache_path(home: Path) -> Path:
    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg_cache).expanduser() if xdg_cache else (home / ".cache")
    return base / "autonomous-swe" / "model-discovery-cache.json"


def _discovery_cache_key(
    hid: str,
    home: Path,
    resolved_bin: str | None,
) -> str:
    mtimes: list[str] = []
    if resolved_bin:
        try:
            mtimes.append(f"bin:{os.path.getmtime(resolved_bin):.3f}")
        except OSError:
            pass
    probe_paths: list[Path] = []
    if hid == "claude":
        probe_paths.extend(
            [
                home / ".claude" / "model-access.json",
                home / ".claude" / "settings.json",
                home / ".claude" / "cache" / "model-catalog",
            ]
        )
    elif hid == "codex":
        probe_paths.extend(
            [
                home / ".codex" / "config.toml",
                home / ".codex" / "models_cache.json",
                home / ".codex" / "model_catalog.json",
            ]
        )
    elif hid == "pi":
        probe_paths.extend(
            [
                home / ".pi" / "agent" / "models.json",
                home / ".pi" / "agent" / "settings.json",
            ]
        )
    elif hid == "copilot":
        probe_paths.append(home / ".copilot" / "settings.json")
    elif hid == "hermes":
        probe_paths.append(home / ".hermes" / "config.yaml")
    for p in probe_paths:
        try:
            if p.is_dir():
                latest = max((c.stat().st_mtime for c in p.glob("*.json")), default=0.0)
                mtimes.append(f"{p.name}:{latest:.3f}")
            elif p.is_file():
                mtimes.append(f"{p.name}:{p.stat().st_mtime:.3f}")
        except OSError:
            pass
    return f"{hid}|{home}|{resolved_bin or ''}|{'|'.join(mtimes)}"


def _load_cached_discovery(home: Path, cache_key: str) -> dict[str, Any] | None:
    import time

    cpath = _model_cache_path(home)
    if not cpath.is_file():
        return None
    try:
        blob = json.loads(cpath.read_text(encoding="utf-8"))
        entry = (blob.get("entries") or {}).get(cache_key)
        if not isinstance(entry, dict):
            return None
        ts = float(entry.get("cached_at", 0.0))
        if (time.time() - ts) > MODEL_CACHE_TTL_SECONDS:
            return None
        data = entry.get("data")
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _save_cached_discovery(home: Path, cache_key: str, data: dict[str, Any]) -> None:
    import time

    cpath = _model_cache_path(home)
    try:
        cpath.parent.mkdir(parents=True, exist_ok=True)
        blob: dict[str, Any] = {}
        if cpath.is_file():
            try:
                blob = json.loads(cpath.read_text(encoding="utf-8"))
            except Exception:
                blob = {}
        entries = blob.get("entries") if isinstance(blob.get("entries"), dict) else {}
        entries[cache_key] = {"cached_at": time.time(), "data": data}
        # Bound cache size
        if len(entries) > 64:
            sorted_keys = sorted(entries.keys(), key=lambda k: float((entries[k] or {}).get("cached_at", 0.0)))
            for old_k in sorted_keys[:-48]:
                entries.pop(old_k, None)
        cpath.write_text(json.dumps({"version": 1, "entries": entries}, indent=2) + "\n", encoding="utf-8")
    except OSError:
        pass


def discover_harness_models(
    harness_id: str,
    config: dict[str, Any] | None = None,
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    timeout: float = 8.0,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Deterministically discover supported models, reasoning-effort levels, and role-tiered recommendations."""
    hid = normalize_harness_id(harness_id)
    home = _resolve_home(home_dir)
    binary = cli_binary_for_harness(hid, config)
    resolved_bin = shutil.which(binary, path=path_env)
    reg = HARNESS_REGISTRY.get(hid, {})

    cache_key = _discovery_cache_key(hid, home, resolved_bin)
    if use_cache and os.environ.get("AUTONOMOUS_SWE_NO_CACHE", "").strip() != "1":
        cached = _load_cached_discovery(home, cache_key)
        if cached is not None:
            return cached

    models: list[str] = []
    aliases: list[str] = []
    display_names: dict[str, str] = {}
    efforts_by_model: dict[str, list[str]] = {}
    supported_efforts: list[str] = list(reg.get("default_efforts", ["low", "medium", "high"]))
    source: str | None = None

    if hid == "claude":
        models, aliases, display_names, efforts_by_model, supported_efforts, source = _probe_claude_models(home)
    elif hid == "codex":
        models, aliases, display_names, efforts_by_model, supported_efforts, source = _probe_codex_models(home)
    elif hid == "copilot":
        models, aliases, display_names, efforts_by_model, supported_efforts, source = _probe_copilot_models(
            resolved_bin, home, path_env, home_dir, timeout
        )
    elif hid == "pi":
        models, aliases, display_names, efforts_by_model, supported_efforts, source = _probe_pi_models(
            resolved_bin, home, path_env, home_dir, timeout
        )
    elif hid == "antigravity":
        models, aliases, display_names, efforts_by_model, supported_efforts, source = _probe_antigravity_models(
            resolved_bin, path_env, home_dir, timeout
        )
    elif hid in ("opencode", "cursor"):
        models, aliases, display_names, source = _probe_generic_models_cmd(resolved_bin, path_env, home_dir, timeout)
    elif hid == "hermes":
        models, aliases, display_names, source = _probe_hermes_models(home)

    authoritative = bool(models)
    if not authoritative:
        models = list(reg.get("suggested_models", ["default"]))
        aliases = list(CLAUDE_CLI_ALIASES) if hid == "claude" else []
        source = "fallback:registry"

    recommended_by_role: dict[str, Any] = {}
    for role in ("planner", "executor", "reviewer"):
        if authoritative:
            ranked = recommend_models_for_role(role, models, hid)
        else:
            reg_key = "executor_models" if role == "executor" else "planner_models"
            ranked = list(reg.get(reg_key) or recommend_models_for_role(role, models, hid))
        top_model = ranked[0] if ranked else "default"
        model_effs = efforts_by_model.get(top_model, supported_efforts)
        recommended_by_role[role] = {
            "recommended_model": top_model,
            "recommended_models": ranked[:6],
            "recommended_effort": recommend_effort_for_role(role, model_effs),
            "supported_efforts": model_effs,
        }

    result_dict = {
        "harness": hid,
        "cli": binary,
        "installed": resolved_bin is not None,
        "resolved_binary": resolved_bin,
        "authoritative": authoritative,
        "source": source or "local",
        "models": models,
        "aliases": aliases,
        "display_names": display_names,
        "effort_flag": reg.get("effort_flag", "--reasoning-effort"),
        "supported_efforts": supported_efforts,
        "efforts_by_model": efforts_by_model,
        "recommended_by_role": recommended_by_role,
    }
    if use_cache and authoritative:
        _save_cached_discovery(home, cache_key, result_dict)
    return result_dict


def validate_reasoning_effort(
    harness_id: str,
    model: str,
    effort: str | None,
    config: dict[str, Any] | None = None,
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    discovery: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically verify whether `effort` is supported by `harness_id` and `model`."""
    hid = normalize_harness_id(harness_id)
    eff = normalize_reasoning_effort(effort)
    if eff is None:
        return {
            "supported": True,
            "status": "DEFAULT",
            "effort": None,
            "supported_efforts": [],
        }

    if eff not in VALID_REASONING_EFFORTS:
        return {
            "supported": False,
            "status": "UNSUPPORTED_REASONING_EFFORT",
            "effort": eff,
            "supported_efforts": list(VALID_REASONING_EFFORTS),
            "error": f"Unknown reasoning_effort {effort!r}. Valid levels: {', '.join(VALID_REASONING_EFFORTS)}",
        }

    disc = discovery or discover_harness_models(
        hid, config=config, path_env=path_env, home_dir=home_dir
    )
    efforts_by_model = disc.get("efforts_by_model") or {}
    harness_efforts = list(disc.get("supported_efforts") or [])

    # Antigravity encodes effort in the model slug (e.g., gemini-4-neon-medium)
    if hid == "antigravity":
        ms = AGY_EFFORT_SUFFIX_RE.match(model)
        if ms:
            slug_eff = ms.group("effort").lower()
            if eff != slug_eff:
                alt = f"{ms.group('base')}-{eff}"
                hint = f" Use model '{alt}' instead." if alt in set(disc.get("models") or []) else ""
                return {
                    "supported": False,
                    "status": "UNSUPPORTED_REASONING_EFFORT",
                    "effort": eff,
                    "supported_efforts": [slug_eff],
                    "error": (
                        f"Antigravity model '{model}' encodes effort '{slug_eff}', conflicting with "
                        f"reasoning_effort='{eff}'.{hint}"
                    ),
                }
            return {
                "supported": True,
                "status": "VERIFIED",
                "effort": eff,
                "supported_efforts": [slug_eff],
            }

    if model in efforts_by_model:
        allowed = list(efforts_by_model[model])
        if not allowed:
            return {
                "supported": False,
                "status": "UNSUPPORTED_REASONING_EFFORT",
                "effort": eff,
                "supported_efforts": [],
                "error": (
                    f"Model '{model}' on harness '{hid}' does not support configurable reasoning_effort "
                    f"(checked via {disc.get('source')})."
                ),
            }
        if eff in allowed:
            return {
                "supported": True,
                "status": "VERIFIED",
                "effort": eff,
                "supported_efforts": allowed,
            }
        return {
            "supported": False,
            "status": "UNSUPPORTED_REASONING_EFFORT",
            "effort": eff,
            "supported_efforts": allowed,
            "error": (
                f"reasoning_effort='{eff}' is not supported by model '{model}' on harness '{hid}' "
                f"(checked via {disc.get('source')}). Supported levels: {', '.join(allowed)}"
            ),
        }

    if harness_efforts:
        if eff in harness_efforts:
            return {
                "supported": True,
                "status": "VERIFIED" if disc.get("authoritative") else "VERIFIED_HARNESS_DEFAULT",
                "effort": eff,
                "supported_efforts": harness_efforts,
            }
        return {
            "supported": False,
            "status": "UNSUPPORTED_REASONING_EFFORT",
            "effort": eff,
            "supported_efforts": harness_efforts,
            "error": (
                f"reasoning_effort='{eff}' is not supported by harness '{hid}'. "
                f"Supported levels: {', '.join(harness_efforts)}"
            ),
        }

    return {
        "supported": True,
        "status": "UNVERIFIED",
        "effort": eff,
        "supported_efforts": [],
    }


def _cross_vendor_mismatch(harness_id: str, model: str) -> str | None:
    """Catch obvious cross-vendor mismatches when no authoritative live catalog is available."""
    low = model.strip().lower()
    if harness_id == "claude" and low.startswith(("gpt-", "o1", "o3", "o4", "gemini-", "grok-")):
        return f"Model '{model}' belongs to a non-Anthropic family and is not supported by Claude Code ('claude')."
    if harness_id == "antigravity" and low.startswith(("claude-", "gpt-", "o1", "o3", "o4", "grok-")):
        return f"Model '{model}' is not a Google Antigravity ('antigravity') model."
    if harness_id == "codex" and low.startswith(("claude-", "gemini-")):
        return f"Model '{model}' is not supported by OpenAI Codex CLI ('codex') without a custom catalog."
    return None


def validate_model_for_harness(
    harness_id: str,
    model: str,
    config: dict[str, Any] | None = None,
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    timeout: float = 8.0,
) -> dict[str, Any]:
    """Deterministically verify whether `model` is supported by `harness_id`."""
    hid = normalize_harness_id(harness_id)
    discovery = discover_harness_models(
        hid,
        config=config,
        path_env=path_env,
        home_dir=home_dir,
        timeout=timeout,
    )
    accepted = set(discovery["models"]) | set(discovery.get("aliases") or [])

    if discovery["authoritative"]:
        if model in accepted:
            return {
                "supported": True,
                "status": "VERIFIED",
                "authoritative": True,
                "source": discovery["source"],
                "supported_models": discovery["models"],
            }
        sample = ", ".join(discovery["models"][:12])
        more = f" (+{len(discovery['models']) - 12} more)" if len(discovery["models"]) > 12 else ""
        return {
            "supported": False,
            "status": "UNSUPPORTED_MODEL",
            "authoritative": True,
            "source": discovery["source"],
            "supported_models": discovery["models"],
            "error": (
                f"Model '{model}' is not supported by harness '{hid}' "
                f"(checked via {discovery['source']}). Supported models: {sample}{more}"
            ),
        }

    mismatch = _cross_vendor_mismatch(hid, model)
    if mismatch:
        return {
            "supported": False,
            "status": "UNSUPPORTED_MODEL",
            "authoritative": False,
            "source": discovery["source"],
            "supported_models": discovery["models"],
            "error": mismatch,
        }

    return {
        "supported": True,
        "status": "UNVERIFIED_NO_CATALOG",
        "authoritative": False,
        "source": discovery["source"],
        "supported_models": discovery["models"],
    }


def validate_user_config(config: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["Configuration must be a JSON object"]

    if config.get("config_version") != CONFIG_VERSION:
        errors.append(
            f"Unsupported config_version {config.get('config_version')!r} (expected {CONFIG_VERSION})"
        )

    harnesses = config.get("harnesses")
    if not isinstance(harnesses, dict):
        errors.append("Missing 'harnesses' object")
        return errors

    enabled = harnesses.get("enabled")
    primary = harnesses.get("primary")
    if not isinstance(enabled, list) or not enabled:
        errors.append("harnesses.enabled must be a non-empty list")
        enabled_set: set[str] = set()
    else:
        enabled_set = set()
        for h in enabled:
            if not isinstance(h, str) or not HARNESS_ID_RE.match(h):
                errors.append(f"Invalid harness id: {h!r}")
            else:
                enabled_set.add(h)
        if len(enabled_set) != len(enabled):
            errors.append("harnesses.enabled contains duplicate entries")

    if not isinstance(primary, str) or primary not in enabled_set:
        errors.append(f"harnesses.primary ({primary!r}) must be listed in harnesses.enabled")

    roles = config.get("roles")
    if not isinstance(roles, dict):
        errors.append("Missing 'roles' object")
        return errors

    for role_name in ("planner", "executor", "reviewer"):
        assignment = roles.get(role_name)
        if not isinstance(assignment, dict):
            errors.append(f"Missing roles.{role_name} assignment")
            continue
        rh = assignment.get("harness")
        rm = assignment.get("model")
        if not isinstance(rh, str) or rh not in enabled_set:
            errors.append(
                f"roles.{role_name}.harness ({rh!r}) must be listed in harnesses.enabled"
            )
        if not isinstance(rm, str) or not rm.strip():
            errors.append(f"roles.{role_name}.model must be a non-empty string")
        raw_eff = assignment.get("reasoning_effort")
        if raw_eff is not None:
            if not isinstance(raw_eff, str) or normalize_reasoning_effort(raw_eff) not in VALID_REASONING_EFFORTS:
                errors.append(
                    f"roles.{role_name}.reasoning_effort ({raw_eff!r}) must be one of {list(VALID_REASONING_EFFORTS)}"
                )
        if role_name == "planner":
            pmode = assignment.get("mode")
            if pmode is not None and pmode not in ("inline", "delegated"):
                errors.append(
                    f"roles.planner.mode ({pmode!r}) must be 'inline' or 'delegated'"
                )
            elif pmode == "inline" and isinstance(primary, str) and isinstance(rh, str) and rh != primary:
                errors.append(
                    f"roles.planner.mode='inline' requires roles.planner.harness ({rh!r}) to match harnesses.primary ({primary!r})"
                )

    dispatch = config.get("dispatch")
    if dispatch is not None:
        if not isinstance(dispatch, dict):
            errors.append("dispatch must be an object")
        else:
            backend = dispatch.get("backend", "cli")
            if backend not in ("cli", "native", "orca"):
                errors.append(f"dispatch.backend ({backend!r}) must be 'cli', 'native', or 'orca'")
            timeout_s = dispatch.get("timeout_seconds")
            if timeout_s is not None and (not isinstance(timeout_s, int) or timeout_s < 30 or timeout_s > 7200):
                errors.append("dispatch.timeout_seconds must be an integer between 30 and 7200")

    workflow_skills = config.get("workflow_skills")
    if workflow_skills is not None:
        if not isinstance(workflow_skills, list):
            errors.append("workflow_skills must be an array")
        else:
            seen_names: set[str] = set()
            for idx, entry in enumerate(workflow_skills):
                if not isinstance(entry, dict):
                    errors.append(f"workflow_skills[{idx}] must be an object")
                    continue
                sname = entry.get("name")
                if not isinstance(sname, str) or not SKILL_NAME_RE.match(sname):
                    errors.append(f"workflow_skills[{idx}].name is invalid: {sname!r}")
                    continue
                if sname in seen_names:
                    errors.append(f"workflow_skills contains duplicate skill name: {sname!r}")
                seen_names.add(sname)
                spath = entry.get("path")
                if spath is not None and (not isinstance(spath, str) or not spath.strip()):
                    errors.append(f"workflow_skills[{idx}].path must be a non-empty string or null")
                purpose = entry.get("purpose")
                if purpose is not None and not isinstance(purpose, str):
                    errors.append(f"workflow_skills[{idx}].purpose must be a string or null")

    return errors


def skill_search_roots(
    repo_root: str | Path | None = None,
    home_dir: str | Path | None = None,
) -> list[tuple[str, Path]]:
    roots: list[tuple[str, Path]] = []
    if repo_root is not None:
        r = Path(repo_root).resolve()
        roots.extend(
            [
                ("repo", r / ".agents" / "skills"),
                ("repo", r / ".claude" / "skills"),
                ("repo", r / ".github" / "skills"),
            ]
        )
    home = _resolve_home(home_dir)
    roots.extend(
        [
            ("user", home / ".agents" / "skills"),
            ("user", home / ".claude" / "skills"),
            ("user", home / ".codex" / "skills"),
            ("user", home / ".gemini" / "config" / "skills"),
            ("user", home / ".copilot" / "skills"),
        ]
    )
    return roots


def _parse_skill_frontmatter(skill_md: Path) -> dict[str, str]:
    meta: dict[str, str] = {}
    try:
        lines = skill_md.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return meta
    if not lines or lines[0].strip() != "---":
        return meta
    for line in lines[1:40]:
        if line.strip() == "---":
            break
        m = re.match(r"^([a-zA-Z0-9_-]+)\s*:\s*(.*)$", line)
        if m:
            k = m.group(1).strip().lower()
            v = m.group(2).strip().strip('"').strip("'")
            if k in ("name", "description") and v:
                meta[k] = v
    return meta


def discover_available_skills(
    repo_root: str | Path | None = None,
    home_dir: str | Path | None = None,
    exclude_self: bool = True,
) -> list[dict[str, Any]]:
    """Discover locally installed skills across repo and user skill directories."""
    found: dict[str, dict[str, Any]] = {}
    for scope, root in skill_search_roots(repo_root=repo_root, home_dir=home_dir):
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in entries:
            sid = child.name
            if exclude_self and sid == "autonomous-swe":
                continue
            if sid in found:
                continue
            skill_md = child / "SKILL.md"
            if skill_md.is_file():
                fm = _parse_skill_frontmatter(skill_md)
                found[sid] = {
                    "name": sid,
                    "description": fm.get("description", ""),
                    "skill_md_path": str(skill_md),
                    "scope": scope,
                }
    return [found[k] for k in sorted(found.keys(), key=str.lower)]


def resolve_workflow_skills(
    entries: list[dict[str, Any]],
    repo_root: str | Path | None = None,
    home_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Resolve user-configured workflow skills to concrete SKILL.md paths."""
    roots = skill_search_roots(repo_root=repo_root, home_dir=home_dir)
    resolved_list: list[dict[str, Any]] = []
    for entry in entries:
        name = str(entry.get("name", "")).strip()
        cfg_path = entry.get("path")
        purpose = entry.get("purpose")
        hit: Path | None = None

        if isinstance(cfg_path, str) and cfg_path.strip():
            raw_p = Path(cfg_path).expanduser()
            if not raw_p.is_absolute() and repo_root is not None:
                raw_p = Path(repo_root).resolve() / raw_p
            if raw_p.is_dir():
                cand = raw_p / "SKILL.md"
                if cand.is_file():
                    hit = cand.resolve()
            elif raw_p.is_file():
                hit = raw_p.resolve()
        else:
            for _, root in roots:
                cand = root / name / "SKILL.md"
                if cand.is_file():
                    hit = cand.resolve()
                    break

        resolved_list.append(
            {
                "name": name,
                "purpose": purpose,
                "configured_path": cfg_path,
                "skill_md_path": str(hit) if hit else None,
                "resolved": hit is not None,
            }
        )
    return resolved_list


def detect_companion_skills(
    repo_root: str | Path | None = None,
    home_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Read-only detection of optional companion skills auto-used by agents when installed."""
    roots = [root for _, root in skill_search_roots(repo_root=repo_root, home_dir=home_dir)]
    out: list[dict[str, Any]] = []
    for entry in OPTIONAL_COMPANION_SKILLS:
        hit: Path | None = None
        for root in roots:
            cand = root / entry["name"] / "SKILL.md"
            if cand.is_file():
                hit = cand.resolve()
                break
        out.append(
            {
                **entry,
                "installed": hit is not None,
                "skill_md_path": str(hit) if hit else None,
            }
        )
    return out


def detect_orca_cli(configured_cli: str | None = None, path_env: str | None = None) -> str | None:
    """Resolve Orca CLI following ORCA_CLI_COMMAND (no fallthrough) -> PATH -> macOS app bundle."""
    env_cmd = os.environ.get("ORCA_CLI_COMMAND", "").strip()
    if env_cmd:
        return shutil.which(env_cmd, path=path_env) or (env_cmd if Path(env_cmd).is_file() else None)
    cand = configured_cli or "orca"
    found = shutil.which(cand, path=path_env)
    if found:
        return found
    if configured_cli is None and path_env is None:
        mac_bundle = Path("/Applications/Orca.app/Contents/Resources/bin/orca")
        if mac_bundle.is_file():
            return str(mac_bundle)
    return None


def resolve_config(
    repo_root: str | Path | None = None,
    explicit_config: str | Path | None = None,
    home_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Resolve user config with deterministic cross-machine precedence."""
    env_override = os.environ.get("AUTONOMOUS_SWE_CONFIG", "").strip()
    chosen_explicit = (
        Path(explicit_config).expanduser()
        if explicit_config
        else (Path(env_override).expanduser() if env_override else None)
    )

    sources: list[str] = []
    merged: dict[str, Any] | None = None

    if chosen_explicit is not None:
        if not chosen_explicit.exists():
            return {
                "found": False,
                "sources": [],
                "config": None,
                "errors": [f"Explicit config file does not exist: {chosen_explicit}"],
            }
        try:
            merged = json.loads(chosen_explicit.read_text(encoding="utf-8"))
        except Exception as exc:
            return {
                "found": False,
                "sources": [str(chosen_explicit)],
                "config": None,
                "errors": [f"Invalid JSON in {chosen_explicit}: {exc}"],
            }
        sources.append(str(chosen_explicit.resolve()))
    else:
        global_path = default_global_config_path(home_dir=home_dir)
        pdata_path = plugin_data_config_path()
        base_candidates = [global_path] + ([pdata_path] if pdata_path else [])
        for cand in base_candidates:
            if cand.exists():
                try:
                    merged = json.loads(cand.read_text(encoding="utf-8"))
                except Exception as exc:
                    return {
                        "found": False,
                        "sources": [str(cand)],
                        "config": None,
                        "errors": [f"Invalid JSON in {cand}: {exc}"],
                    }
                sources.append(str(cand.resolve()))
                break

        if repo_root is not None:
            repo_cfg_path = repo_override_config_path(repo_root)
            if repo_cfg_path.exists():
                try:
                    repo_cfg = json.loads(repo_cfg_path.read_text(encoding="utf-8"))
                except Exception as exc:
                    return {
                        "found": False,
                        "sources": sources + [str(repo_cfg_path)],
                        "config": None,
                        "errors": [f"Invalid JSON in {repo_cfg_path}: {exc}"],
                    }
                merged = deep_merge(merged, repo_cfg) if isinstance(merged, dict) else repo_cfg
                sources.append(str(repo_cfg_path.resolve()))

    if merged is None:
        return {
            "found": False,
            "sources": [],
            "config": None,
            "errors": [
                f"No autonomous-swe config found. Expected {default_global_config_path(home_dir=home_dir)}. "
                "Run: python3 scripts/onboard.py"
            ],
        }

    errors = validate_user_config(merged)
    return {
        "found": True,
        "sources": sources,
        "config": merged,
        "errors": errors,
    }


def detect_installed_harnesses(
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    include_models: bool = False,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for hid, meta in HARNESS_REGISTRY.items():
        binary = meta["cli"]
        found_path = shutil.which(binary, path=path_env)
        entry: dict[str, Any] = {
            "display_name": meta["display_name"],
            "cli": binary,
            "installed": found_path is not None,
            "resolved_path": found_path,
            "suggested_models": meta["suggested_models"],
        }
        if include_models:
            disc = discover_harness_models(hid, path_env=path_env, home_dir=home_dir)
            entry["model_discovery"] = {
                "authoritative": disc["authoritative"],
                "source": disc["source"],
                "models": disc["models"],
                "aliases": disc.get("aliases", []),
                "display_names": disc.get("display_names", {}),
                "effort_flag": disc.get("effort_flag"),
                "supported_efforts": disc.get("supported_efforts", []),
                "recommended_by_role": disc.get("recommended_by_role", {}),
            }
        result[hid] = entry
    return result


def resolve_planner_mode(config: dict[str, Any] | None) -> str:
    """Return effective planner execution mode ('inline' in primary chat vs 'delegated' worker)."""
    if not isinstance(config, dict):
        return "inline"
    planner = (config.get("roles") or {}).get("planner") or {}
    explicit = planner.get("mode")
    if explicit in ("inline", "delegated"):
        return str(explicit)
    primary = (config.get("harnesses") or {}).get("primary")
    planner_h = planner.get("harness")
    if primary and planner_h and planner_h != primary:
        return "delegated"
    return "inline"


def load_config_fast(
    repo_root: str | Path | None = None,
    explicit_config: str | Path | None = None,
    path_env: str | None = None,
    home_dir: str | Path | None = None,
) -> tuple[dict[str, Any], int]:
    """Zero-subprocess config preflight for SessionStart hooks (skips live CLI model probing)."""
    return run_doctor(
        repo_root=repo_root,
        explicit_config=explicit_config,
        path_env=path_env,
        home_dir=home_dir,
        check_models=False,
    )


def run_doctor(
    repo_root: str | Path | None = None,
    explicit_config: str | Path | None = None,
    path_env: str | None = None,
    home_dir: str | Path | None = None,
    check_models: bool = True,
) -> tuple[dict[str, Any], int]:
    resolved = resolve_config(repo_root=repo_root, explicit_config=explicit_config, home_dir=home_dir)
    if not resolved["found"]:
        return (
            {
                "status": "UNCONFIGURED",
                "sources": resolved["sources"],
                "errors": resolved["errors"],
                "warnings": [],
                "role_checks": {},
            },
            2,
        )

    if resolved["errors"]:
        return (
            {
                "status": "INVALID_CONFIG",
                "sources": resolved["sources"],
                "errors": resolved["errors"],
                "warnings": [],
                "role_checks": {},
            },
            3,
        )

    cfg = resolved["config"]
    planner_mode = resolve_planner_mode(cfg)
    dispatch_backend = str((cfg.get("dispatch") or {}).get("backend", "cli"))
    errors: list[str] = []
    warnings: list[str] = []
    role_checks: dict[str, Any] = {}
    missing_cli = False
    unsupported_model = False
    unsupported_effort = False
    missing_workflow_skill = False

    for role in ("planner", "executor", "reviewer"):
        entry = cfg["roles"][role]
        hid = entry["harness"]
        model = entry["model"]
        effort = role_reasoning_effort(entry)
        binary = cli_binary_for_harness(hid, cfg)
        found = shutil.which(binary, path=path_env)
        role_report: dict[str, Any] = {
            "harness": hid,
            "model": model,
            "reasoning_effort": effort,
            "cli_effort_args": effort_cli_args(hid, effort, dispatch_backend=dispatch_backend),
            "cli": binary,
            "available_on_machine": found is not None,
            "resolved_binary": found,
        }
        if role == "planner":
            role_report["mode"] = planner_mode
        if found is None:
            missing_cli = True
            hint = HARNESS_REGISTRY.get(hid, {}).get("install_hint", f"Install '{binary}' on PATH")
            errors.append(
                f"Role '{role}' uses harness '{hid}' (CLI '{binary}'), which is not on PATH on this machine. {hint}"
            )
        if check_models:
            disc = discover_harness_models(hid, config=cfg, path_env=path_env, home_dir=home_dir)
            mcheck = validate_model_for_harness(
                hid,
                model,
                config=cfg,
                path_env=path_env,
                home_dir=home_dir,
            )
            role_report["model_supported"] = mcheck["supported"]
            role_report["model_check_status"] = mcheck["status"]
            role_report["model_source"] = mcheck["source"]
            if not mcheck["supported"]:
                unsupported_model = True
                errors.append(f"Role '{role}': {mcheck['error']}")
            if effort is not None:
                echeck = validate_reasoning_effort(
                    hid,
                    model,
                    effort,
                    config=cfg,
                    path_env=path_env,
                    home_dir=home_dir,
                    discovery=disc,
                )
                role_report["effort_supported"] = echeck["supported"]
                role_report["effort_check_status"] = echeck["status"]
                if not echeck["supported"]:
                    unsupported_effort = True
                    errors.append(f"Role '{role}': {echeck['error']}")
        role_checks[role] = role_report

    # Check dispatch backend (cli [default] vs native vs orca)
    dispatch_cfg = cfg.get("dispatch") or {}
    backend = str(dispatch_cfg.get("backend", "cli"))
    orca_resolved = detect_orca_cli(dispatch_cfg.get("orca_cli"), path_env=path_env)
    if backend == "orca" and orca_resolved is None:
        missing_cli = True
        errors.append(
            "dispatch.backend is 'orca', but Orca CLI was not found on PATH or ORCA_CLI_COMMAND."
        )

    distinct_role_harnesses = {cfg["roles"][r]["harness"] for r in ("planner", "executor", "reviewer")}
    if backend == "native" and len(distinct_role_harnesses) > 1:
        warnings.append(
            f"Roles span multiple harnesses ({sorted(distinct_role_harnesses)}) with dispatch.backend='native'; "
            "consider --dispatch-backend cli (dedicated headless CLI sessions, default) or --dispatch-backend orca for cross-harness worker dispatch."
        )

    if backend == "orca":
        dispatched_agy_roles = [
            r
            for r in ("planner", "executor", "reviewer")
            if cfg["roles"][r]["harness"] == "antigravity"
            and (r != "planner" or planner_mode == "delegated")
        ]
        if dispatched_agy_roles:
            warnings.append(
                f"Role(s) {dispatched_agy_roles} use 'antigravity' under dispatch.backend='orca'. "
                "Interactive permission prompts on Antigravity workers will stall unattended runs if workers call "
                "write_file, run_command, or read paths outside the repo. Keep Antigravity reviewers strictly read-only "
                "(return JSON in response for the coordinator to persist via record-plan-critique) or assign a "
                "non-interactive CLI harness (e.g. pi, codex, claude)."
            )

    # Check cross-model review isolation preference
    rev = cfg["roles"]["reviewer"]
    exe = cfg["roles"]["executor"]
    if rev.get("distinct_from_executor", True):
        if rev["harness"] == exe["harness"] and rev["model"] == exe["model"]:
            warnings.append(
                "roles.reviewer matches roles.executor (same harness and model) while distinct_from_executor=true; "
                "consider assigning a distinct reviewer model/harness to reduce correlated blind spots."
            )

    # Check user-referenced workflow skills (blocking if referenced skill cannot be resolved)
    wf_entries = list(cfg.get("workflow_skills") or [])
    wf_checks = resolve_workflow_skills(wf_entries, repo_root=repo_root, home_dir=home_dir)
    for wf in wf_checks:
        if not wf["resolved"]:
            missing_workflow_skill = True
            target_desc = wf["configured_path"] or wf["name"]
            errors.append(
                f"Configured workflow skill '{wf['name']}' ({target_desc}) could not be resolved to a SKILL.md on this machine."
            )

    if not errors:
        status = "OK"
    elif missing_cli:
        status = "MISSING_HARNESS_CLI"
    elif unsupported_model:
        status = "UNSUPPORTED_MODEL"
    elif unsupported_effort:
        status = "UNSUPPORTED_REASONING_EFFORT"
    elif missing_workflow_skill:
        status = "MISSING_WORKFLOW_SKILL"
    else:
        status = "ERROR"

    return (
        {
            "status": status,
            "sources": resolved["sources"],
            "primary_harness": cfg["harnesses"]["primary"],
            "planner_mode": planner_mode,
            "enabled_harnesses": cfg["harnesses"]["enabled"],
            "dispatch": {"backend": backend, "orca_cli": orca_resolved},
            "role_checks": role_checks,
            "workflow_skill_checks": wf_checks,
            "errors": errors,
            "warnings": warnings,
        },
        0 if not errors else 3,
    )
