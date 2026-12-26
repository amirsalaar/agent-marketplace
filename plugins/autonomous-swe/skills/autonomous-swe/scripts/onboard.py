#!/usr/bin/env python3
"""Interactive and non-interactive onboarding CLI for autonomous-swe.

Usage:
  python3 onboard.py                                 # Interactive onboarding wizard
  python3 onboard.py --non-interactive ...           # Script/agent-driven config write
  python3 onboard.py discover [--repo PATH]          # Deterministically discover harnesses, models & skills
  python3 onboard.py models --harness ID             # List deterministically verified models for a harness
  python3 onboard.py show [--repo PATH]              # Show resolved config & source files
  python3 onboard.py doctor [--repo PATH]            # Verify config, CLIs, models & workflow skills
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config_resolver import (
    CONFIG_VERSION,
    HARNESS_REGISTRY,
    default_global_config_path,
    detect_companion_skills,
    detect_installed_harnesses,
    detect_orca_cli,
    discover_available_skills,
    discover_harness_models,
    ensure_agent_readme,
    normalize_harness_id,
    normalize_reasoning_effort,
    recommend_effort_for_role,
    recommend_models_for_role,
    repo_override_config_path,
    resolve_config,
    resolve_workflow_skills,
    run_doctor,
    validate_model_for_harness,
    validate_reasoning_effort,
    validate_user_config,
)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        raw = input(f"{label}{suffix}: ").strip()
    except EOFError:
        return default
    return raw or default


def write_config_file(target: Path, config: dict[str, Any]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    tmp.replace(target)


def _parse_workflow_skill_spec(spec: str) -> dict[str, Any]:
    """Parse a workflow skill token of form:
    - 'orca-linear'
    - 'jira-ops=/path/to/jira-ops/SKILL.md'
    - 'jira-ops::/path/to/SKILL.md::Jira ticket & sprint lifecycle'
    - '/abs/or/rel/path/to/my-skill/SKILL.md' (name inferred from parent dir)
    """
    raw = spec.strip()
    if "::" in raw:
        parts = [p.strip() for p in raw.split("::", 2)]
        name = parts[0]
        path = parts[1] if len(parts) > 1 and parts[1] else None
        purpose = parts[2] if len(parts) > 2 and parts[2] else None
        return {"name": name, "path": path, "purpose": purpose}
    if "=" in raw:
        name, path = [p.strip() for p in raw.split("=", 1)]
        return {"name": name, "path": path or None, "purpose": None}
    if "/" in raw or raw.endswith(".md"):
        p = Path(raw).expanduser()
        inferred_name = p.parent.name if p.name.lower() == "skill.md" else p.name
        return {"name": inferred_name, "path": raw, "purpose": None}
    return {"name": raw, "path": None, "purpose": None}


def _collect_workflow_skills(csv_arg: str, repeated_args: list[str] | None) -> list[dict[str, Any]]:
    specs: list[str] = []
    if csv_arg and csv_arg.strip().lower() not in ("none", "skip", "no"):
        specs.extend([t.strip() for t in csv_arg.split(",") if t.strip()])
    for entry in repeated_args or []:
        if entry.strip():
            specs.append(entry.strip())

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for spec in specs:
        parsed = _parse_workflow_skill_spec(spec)
        if parsed["name"] and parsed["name"] not in seen:
            seen.add(parsed["name"])
            out.append(parsed)
    return out


def run_interactive_wizard(args: argparse.Namespace) -> int:
    print("\n=== autonomous-swe Onboarding Preamble ===\n")
    detected = detect_installed_harnesses(home_dir=args.home)
    ordered_ids = list(HARNESS_REGISTRY.keys())

    print("Step 1/4 — Select enabled coding harnesses:")
    installed_defaults: list[str] = []
    for idx, hid in enumerate(ordered_ids, start=1):
        info = detected[hid]
        badge = "installed" if info["installed"] else "not found on PATH"
        if info["installed"]:
            installed_defaults.append(str(idx))
        print(f"  {idx}. {hid:<12} — {info['display_name']} (CLI: {info['cli']}, {badge})")
    print("  c. custom       — Add a custom harness ID and CLI binary")

    default_sel = ",".join(installed_defaults) if installed_defaults else "1,2"
    raw_sel = _prompt(
        "\nSelect enabled coding harnesses (comma-separated numbers or names)",
        default_sel,
    )

    enabled: list[str] = []
    custom_cli: dict[str, str] = {}
    for token in [t.strip() for t in raw_sel.split(",") if t.strip()]:
        low = normalize_harness_id(token)
        if low in ("c", "custom"):
            cid = normalize_harness_id(_prompt("Custom harness ID (lowercase, e.g. aider)"))
            cbin = _prompt(f"CLI binary name for '{cid}'", cid)
            if cid and cid not in enabled:
                enabled.append(cid)
                custom_cli[cid] = cbin
        elif token.isdigit() and 1 <= int(token) <= len(ordered_ids):
            hid = ordered_ids[int(token) - 1]
            if hid not in enabled:
                enabled.append(hid)
        elif low in HARNESS_REGISTRY:
            if low not in enabled:
                enabled.append(low)
        else:
            cid = low
            cbin = _prompt(f"CLI binary name for custom harness '{cid}'", cid)
            if cid not in enabled:
                enabled.append(cid)
                custom_cli[cid] = cbin

    if not enabled:
        print("ERROR: At least one coding harness must be selected.", file=sys.stderr)
        return 1

    primary = normalize_harness_id(
        _prompt(f"Primary / Planner coding harness ({', '.join(enabled)})", enabled[0])
    )
    if primary not in enabled:
        print(f"ERROR: Primary harness '{primary}' is not in enabled list {enabled}", file=sys.stderr)
        return 1

    partial_cfg = {"harnesses": {"enabled": enabled, "primary": primary, "custom_cli": custom_cli}}

    def pick_model_and_effort(role_key: str, role_label: str, harness_id: str) -> tuple[str, str | None]:
        disc = discover_harness_models(harness_id, config=partial_cfg, home_dir=args.home)
        models = recommend_models_for_role(role_key, disc["models"], harness_id)
        display_names = disc.get("display_names") or {}
        auth_tag = f"verified via {disc['source']}" if disc["authoritative"] else "fallback list — CLI/catalog not found"
        tier_hint = (
            "faster/cheaper workhorse recommended first"
            if role_key == "executor"
            else "stronger reasoning model recommended first"
        )
        print(f"  Supported models for {harness_id} ({auth_tag}; {tier_hint}):")
        max_show = 20
        for idx, mid in enumerate(models[:max_show], start=1):
            label = f" ({display_names[mid]})" if mid in display_names else ""
            rec_tag = " [recommended]" if idx == 1 else ""
            print(f"    {idx:2d}. {mid}{label}{rec_tag}")
        if len(models) > max_show:
            print(f"    ... and {len(models) - max_show} more (type any supported model ID directly)")

        chosen = models[0]
        while True:
            raw_m = _prompt(f"  {role_label} model (number or model ID)", models[0])
            if raw_m.isdigit() and 1 <= int(raw_m) <= len(models[:max_show]):
                chosen = models[int(raw_m) - 1]
            else:
                chosen = raw_m
            check = validate_model_for_harness(harness_id, chosen, config=partial_cfg, home_dir=args.home)
            if check["supported"]:
                break
            print(f"  INVALID: {check['error']}")
            if not sys.stdin.isatty():
                chosen = models[0]
                break

        efforts_by_model = disc.get("efforts_by_model") or {}
        model_effs = (
            list(efforts_by_model[chosen])
            if chosen in efforts_by_model
            else list(disc.get("supported_efforts") or [])
        )
        chosen_effort: str | None = None
        if model_effs:
            default_eff = recommend_effort_for_role(role_key, model_effs) or model_effs[0]
            while True:
                raw_eff = _prompt(
                    f"  {role_label} reasoning/thinking effort ({', '.join(model_effs)}, or 'default')",
                    default_eff,
                )
                norm_eff = normalize_reasoning_effort(raw_eff)
                if norm_eff is None:
                    chosen_effort = None
                    break
                echeck = validate_reasoning_effort(
                    harness_id, chosen, norm_eff, config=partial_cfg, home_dir=args.home, discovery=disc
                )
                if echeck["supported"]:
                    chosen_effort = norm_eff
                    break
                print(f"  INVALID: {echeck['error']}")
                if not sys.stdin.isatty():
                    chosen_effort = default_eff
                    break
        return chosen, chosen_effort

    def pick_role(step_label: str, role_key: str, role_label: str, default_harness: str) -> dict[str, Any]:
        print(f"\n{step_label} — Configure {role_label}:")
        h = normalize_harness_id(_prompt(f"  {role_label} harness ({', '.join(enabled)})", default_harness))
        if h not in enabled:
            print(f"  '{h}' was not enabled; defaulting to '{default_harness}'.")
            h = default_harness
        chosen_model, chosen_effort = pick_model_and_effort(role_key, role_label, h)
        entry: dict[str, Any] = {"harness": h, "model": chosen_model}
        if chosen_effort is not None:
            entry["reasoning_effort"] = chosen_effort
        return entry

    # Step 2/4: Planner runs inline in Primary chat by default (read-only via pre_edit_guard.py)
    print("\nStep 2/4 — Configure Primary / Planner (runs inline in main chat by default):")
    delegate_ans = _prompt(
        "  Delegate Planner to a separate harness/worker instead of planning inline in primary chat? (y/n)",
        "n",
    ).lower()
    if delegate_ans in ("y", "yes", "true", "1"):
        planner_cfg = pick_role("Step 2/4 (Delegated Planner)", "planner", "Planner", primary)
        planner_cfg["mode"] = "delegated"
    else:
        planner_model, planner_effort = pick_model_and_effort("planner", "Primary / Planner", primary)
        planner_cfg = {"harness": primary, "model": planner_model, "mode": "inline"}
        if planner_effort is not None:
            planner_cfg["reasoning_effort"] = planner_effort

    exec_default = enabled[1] if len(enabled) > 1 else primary
    executor_cfg = pick_role("Step 3/4", "executor", "Executor", exec_default)

    distinct_candidates = [h for h in enabled if h != executor_cfg["harness"]]
    rev_default = distinct_candidates[0] if distinct_candidates else planner_cfg["harness"]
    reviewer_cfg = pick_role("Optional Reviewer Role", "reviewer", "Isolated Reviewer", rev_default)
    distinct_ans = _prompt(
        "Prefer distinct reviewer model/harness from executor for cross-model isolation? (y/n)",
        "y",
    ).lower()
    reviewer_cfg["distinct_from_executor"] = distinct_ans in ("y", "yes", "true", "1")

    # Step 4/4: User workflow / tooling skills (Linear, Jira, GitHub, etc.)
    print("\nStep 4/4 — Workflow / Tooling Skills (optional):")
    print("  Reference any skill(s) documenting your workflow (e.g. Linear, Jira, GitHub, Confluence).")
    print("  When configured, autonomous-swe loads and follows them throughout the lifecycle.")
    avail_skills = discover_available_skills(repo_root=args.repo, home_dir=args.home)
    if avail_skills:
        for idx, sk in enumerate(avail_skills[:25], start=1):
            desc = f" — {sk['description'][:72]}" if sk.get("description") else ""
            print(f"  {idx:2d}. {sk['name']:<22} [{sk['scope']}]{desc}")
        if len(avail_skills) > 25:
            print(f"  ... and {len(avail_skills) - 25} more installed skills")
    else:
        print("  (No local skills found in standard skill directories; you may still enter a path to a SKILL.md)")

    raw_wf = _prompt(
        "Workflow skills to include (comma-separated numbers, skill names, SKILL.md paths, or 'none')",
        "none",
    )
    workflow_skills: list[dict[str, Any]] = []
    if raw_wf.strip().lower() not in ("", "none", "skip", "no"):
        seen_wf: set[str] = set()
        for tok in [t.strip() for t in raw_wf.split(",") if t.strip()]:
            if tok.isdigit() and 1 <= int(tok) <= len(avail_skills):
                entry = {"name": avail_skills[int(tok) - 1]["name"], "path": None, "purpose": None}
            else:
                entry = _parse_workflow_skill_spec(tok)
            if entry["name"] and entry["name"] not in seen_wf:
                seen_wf.add(entry["name"])
                workflow_skills.append(entry)

        resolved_wf = resolve_workflow_skills(workflow_skills, repo_root=args.repo, home_dir=args.home)
        unresolved = [w["name"] for w in resolved_wf if not w["resolved"]]
        if unresolved:
            print(f"ERROR: Could not resolve workflow skill(s) to SKILL.md: {unresolved}", file=sys.stderr)
            return 3

    default_backend = "cli"
    dispatch_backend = _prompt(
        "\nWorker dispatch backend ('cli' dedicated CLI sessions [default], 'native' subagents, or 'orca' for Orca UI orchestration)",
        default_backend,
    ).lower()
    if dispatch_backend not in ("cli", "native", "orca"):
        dispatch_backend = "cli"

    scope_default = "repo" if args.repo else "global"
    scope = _prompt("Config scope ('global' for ~/.config/autonomous-swe/config.json, 'repo' for .agent/)", scope_default)
    if scope == "repo":
        repo_path = args.repo or _prompt("Target repository path", ".")
        target = repo_override_config_path(repo_path)
    else:
        target = Path(args.output).expanduser() if args.output else default_global_config_path(home_dir=args.home)

    config: dict[str, Any] = {
        "config_version": CONFIG_VERSION,
        "harnesses": {
            "enabled": enabled,
            "primary": primary,
            **({"custom_cli": custom_cli} if custom_cli else {}),
        },
        "dispatch": {"backend": dispatch_backend},
        **({"workflow_skills": workflow_skills} if workflow_skills else {}),
        "roles": {
            "planner": planner_cfg,
            "executor": executor_cfg,
            "reviewer": reviewer_cfg,
        },
        "updated_at": utc_now(),
    }

    errors = validate_user_config(config)
    if errors:
        print(json.dumps({"saved": False, "errors": errors}, indent=2), file=sys.stderr)
        return 1

    write_config_file(target, config)
    if args.repo and target.resolve() == repo_override_config_path(args.repo).resolve():
        ensure_agent_readme(args.repo)
    print(f"\nSaved portable config to: {target}")

    companions = detect_companion_skills(repo_root=args.repo, home_dir=args.home)
    missing_comp = [c for c in companions if not c["installed"]]
    if missing_comp:
        print("\nOptional companion skills (auto-used by agents when installed via sksync):")
        for c in missing_comp:
            used_by = ", ".join(c["used_by"])
            print(f"  - {c['name']:<15} ({used_by}): {c['install_hint']}")

    doc, _ = run_doctor(repo_root=args.repo, explicit_config=target, home_dir=args.home)
    print(json.dumps(doc, indent=2))
    return 0


def run_non_interactive(args: argparse.Namespace) -> int:
    enabled = [normalize_harness_id(h) for h in (args.harnesses or "").split(",") if h.strip()]
    # Dedupe preserving order
    enabled = list(dict.fromkeys(enabled))
    if not enabled:
        print("ERROR: --harnesses is required in --non-interactive mode", file=sys.stderr)
        return 1

    primary = normalize_harness_id(args.primary_harness or args.planner_harness or enabled[0])
    planner_h = normalize_harness_id(args.planner_harness or primary)
    executor_h = normalize_harness_id(args.executor_harness or primary)
    reviewer_h = normalize_harness_id(args.reviewer_harness or planner_h)

    if args.planner_mode:
        planner_mode = args.planner_mode
    else:
        planner_mode = "inline" if planner_h == primary else "delegated"

    if planner_mode == "inline" and planner_h != primary:
        print(
            json.dumps(
                {
                    "saved": False,
                    "errors": [
                        f"--planner-mode inline requires planner harness ({planner_h!r}) to match primary harness ({primary!r})"
                    ],
                },
                indent=2,
            ),
            file=sys.stderr,
        )
        return 1

    for h in (primary, planner_h, executor_h, reviewer_h):
        if h not in enabled:
            enabled.append(h)

    custom_cli: dict[str, str] = {}
    for entry in args.custom_cli or []:
        if "=" not in entry:
            print(f"ERROR: --custom-cli must be harness=binary, got {entry!r}", file=sys.stderr)
            return 1
        k, v = entry.split("=", 1)
        custom_cli[normalize_harness_id(k)] = v.strip()

    partial_cfg = {"harnesses": {"enabled": enabled, "primary": primary, "custom_cli": custom_cli}}

    disc_cache: dict[str, dict[str, Any]] = {}

    def get_disc(h: str) -> dict[str, Any]:
        if h not in disc_cache:
            disc_cache[h] = discover_harness_models(h, config=partial_cfg, home_dir=args.home)
        return disc_cache[h]

    def default_model_for(role: str, h: str) -> str:
        disc = get_disc(h)
        rec = (disc.get("recommended_by_role") or {}).get(role) or {}
        return str(rec.get("recommended_model") or (disc["models"][0] if disc["models"] else "default"))

    planner_m = args.planner_model or default_model_for("planner", planner_h)
    executor_m = args.executor_model or default_model_for("executor", executor_h)
    reviewer_m = args.reviewer_model or (
        planner_m if reviewer_h == planner_h else default_model_for("reviewer", reviewer_h)
    )

    planner_eff = normalize_reasoning_effort(args.planner_effort)
    executor_eff = normalize_reasoning_effort(args.executor_effort)
    reviewer_eff = normalize_reasoning_effort(args.reviewer_effort)

    # Deterministic model & reasoning-effort validation against each assigned harness
    model_checks: dict[str, Any] = {}
    effort_checks: dict[str, Any] = {}
    if not args.skip_model_check:
        model_errors: list[dict[str, Any]] = []
        effort_errors: list[dict[str, Any]] = []
        for role_name, rh, rm, reff in (
            ("planner", planner_h, planner_m, planner_eff),
            ("executor", executor_h, executor_m, executor_eff),
            ("reviewer", reviewer_h, reviewer_m, reviewer_eff),
        ):
            disc = get_disc(rh)
            chk = validate_model_for_harness(rh, rm, config=partial_cfg, home_dir=args.home)
            model_checks[role_name] = {
                "harness": rh,
                "model": rm,
                "status": chk["status"],
                "source": chk["source"],
                "supported": chk["supported"],
            }
            if not chk["supported"]:
                model_errors.append(
                    {
                        "role": role_name,
                        "harness": rh,
                        "model": rm,
                        "error": chk["error"],
                        "supported_models": chk["supported_models"][:25],
                    }
                )
            if reff is not None:
                echk = validate_reasoning_effort(
                    rh, rm, reff, config=partial_cfg, home_dir=args.home, discovery=disc
                )
                effort_checks[role_name] = {
                    "harness": rh,
                    "model": rm,
                    "reasoning_effort": reff,
                    "status": echk["status"],
                    "supported": echk["supported"],
                    "supported_efforts": echk["supported_efforts"],
                }
                if not echk["supported"]:
                    effort_errors.append(
                        {
                            "role": role_name,
                            "harness": rh,
                            "model": rm,
                            "reasoning_effort": reff,
                            "error": echk["error"],
                            "supported_efforts": echk["supported_efforts"],
                        }
                    )
        if model_errors:
            print(json.dumps({"saved": False, "status": "UNSUPPORTED_MODEL", "errors": model_errors}, indent=2), file=sys.stderr)
            return 3
        if effort_errors:
            print(
                json.dumps(
                    {"saved": False, "status": "UNSUPPORTED_REASONING_EFFORT", "errors": effort_errors},
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 3

    workflow_skills = _collect_workflow_skills(args.workflow_skills, args.workflow_skill)
    resolved_wf: list[dict[str, Any]] = []
    if workflow_skills:
        resolved_wf = resolve_workflow_skills(workflow_skills, repo_root=args.repo, home_dir=args.home)
        if not args.skip_skill_check:
            missing_wf = [w for w in resolved_wf if not w["resolved"]]
            if missing_wf:
                print(
                    json.dumps(
                        {
                            "saved": False,
                            "status": "MISSING_WORKFLOW_SKILL",
                            "errors": [
                                f"Workflow skill '{w['name']}' could not be resolved to a readable SKILL.md"
                                for w in missing_wf
                            ],
                            "workflow_skills": resolved_wf,
                        },
                        indent=2,
                    ),
                    file=sys.stderr,
                )
                return 3

    config: dict[str, Any] = {
        "config_version": CONFIG_VERSION,
        "harnesses": {
            "enabled": enabled,
            "primary": primary,
            **({"custom_cli": custom_cli} if custom_cli else {}),
        },
        "dispatch": {"backend": args.dispatch_backend},
        **({"workflow_skills": workflow_skills} if workflow_skills else {}),
        "roles": {
            "planner": {
                "harness": planner_h,
                "model": planner_m,
                "mode": planner_mode,
                **({"reasoning_effort": planner_eff} if planner_eff is not None else {}),
            },
            "executor": {
                "harness": executor_h,
                "model": executor_m,
                **({"reasoning_effort": executor_eff} if executor_eff is not None else {}),
            },
            "reviewer": {
                "harness": reviewer_h,
                "model": reviewer_m,
                "distinct_from_executor": not args.allow_same_reviewer,
                **({"reasoning_effort": reviewer_eff} if reviewer_eff is not None else {}),
            },
        },
        "updated_at": utc_now(),
    }

    errors = validate_user_config(config)
    if errors:
        print(json.dumps({"saved": False, "errors": errors}, indent=2), file=sys.stderr)
        return 1

    if args.output:
        target = Path(args.output).expanduser()
    elif args.scope == "repo":
        if not args.repo:
            print("ERROR: --repo is required when --scope repo is used", file=sys.stderr)
            return 1
        target = repo_override_config_path(args.repo)
    else:
        target = default_global_config_path(home_dir=args.home)

    write_config_file(target, config)
    if args.repo and target.resolve() == repo_override_config_path(args.repo).resolve():
        ensure_agent_readme(args.repo)
    out: dict[str, Any] = {
        "saved": True,
        "path": str(target),
        "config": config,
        "model_checks": model_checks,
        "effort_checks": effort_checks,
        "resolved_workflow_skills": resolved_wf,
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_discover(args: argparse.Namespace) -> int:
    harnesses = detect_installed_harnesses(home_dir=args.home, include_models=True)
    avail_skills = discover_available_skills(repo_root=args.repo, home_dir=args.home)
    companions = detect_companion_skills(repo_root=args.repo, home_dir=args.home)
    out = {
        "harnesses": harnesses,
        "available_workflow_skills": avail_skills,
        "optional_companion_skills": companions,
        "dispatch": {"orca_cli": detect_orca_cli()},
    }
    print(json.dumps(out, indent=2))
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    disc = discover_harness_models(args.harness, home_dir=args.home)
    print(json.dumps(disc, indent=2))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    res = resolve_config(repo_root=args.repo, explicit_config=args.config, home_dir=args.home)
    if res["found"] and not res["errors"]:
        wf_entries = list((res["config"] or {}).get("workflow_skills") or [])
        res["resolved_workflow_skills"] = resolve_workflow_skills(
            wf_entries, repo_root=args.repo, home_dir=args.home
        )
    print(json.dumps(res, indent=2))
    return 0 if res["found"] and not res["errors"] else 2


def cmd_doctor(args: argparse.Namespace) -> int:
    report, code = run_doctor(
        repo_root=args.repo,
        explicit_config=args.config,
        home_dir=args.home,
        check_models=not args.skip_model_check,
    )
    print(json.dumps(report, indent=2))
    return code


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] in ("discover", "models", "show", "doctor"):
        sub_parser = argparse.ArgumentParser(description="autonomous-swe config utilities")
        sub = sub_parser.add_subparsers(dest="subcmd", required=True)

        p_disc = sub.add_parser("discover")
        p_disc.add_argument("--repo", default=None)
        p_disc.add_argument("--home", default=None)

        p_mod = sub.add_parser("models")
        p_mod.add_argument("--harness", required=True)
        p_mod.add_argument("--home", default=None)

        p_show = sub.add_parser("show")
        p_show.add_argument("--repo", default=None)
        p_show.add_argument("--config", default=None)
        p_show.add_argument("--home", default=None)

        p_doc = sub.add_parser("doctor")
        p_doc.add_argument("--repo", default=None)
        p_doc.add_argument("--config", default=None)
        p_doc.add_argument("--home", default=None)
        p_doc.add_argument("--skip-model-check", action="store_true")

        parsed = sub_parser.parse_args()
        if parsed.subcmd == "discover":
            return cmd_discover(parsed)
        if parsed.subcmd == "models":
            return cmd_models(parsed)
        if parsed.subcmd == "show":
            return cmd_show(parsed)
        return cmd_doctor(parsed)

    parser = argparse.ArgumentParser(description="autonomous-swe Onboarding Wizard")
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument("--harnesses", default="", help="Comma-separated enabled harness IDs")
    parser.add_argument("--primary-harness", default="")
    parser.add_argument("--planner-harness", default="")
    parser.add_argument("--planner-model", default="")
    parser.add_argument("--planner-effort", "--planner-reasoning-effort", dest="planner_effort", default="")
    parser.add_argument("--planner-mode", choices=["inline", "delegated"], default="")
    parser.add_argument("--executor-harness", default="")
    parser.add_argument("--executor-model", default="")
    parser.add_argument("--executor-effort", "--executor-reasoning-effort", dest="executor_effort", default="")
    parser.add_argument("--reviewer-harness", default="")
    parser.add_argument("--reviewer-model", default="")
    parser.add_argument("--reviewer-effort", "--reviewer-reasoning-effort", dest="reviewer_effort", default="")
    parser.add_argument("--allow-same-reviewer", action="store_true")
    parser.add_argument("--dispatch-backend", choices=["cli", "native", "orca"], default="cli")
    parser.add_argument("--workflow-skills", default="", help="Comma-separated workflow skill names or paths")
    parser.add_argument(
        "--workflow-skill",
        action="append",
        help="Repeatable workflow skill spec: name, name=path, or name::path::purpose",
    )
    parser.add_argument("--skip-model-check", action="store_true")
    parser.add_argument("--skip-skill-check", action="store_true")
    parser.add_argument("--custom-cli", action="append", help="Custom harness CLI mapping (id=binary)")
    parser.add_argument("--scope", choices=["global", "repo"], default="global")
    parser.add_argument("--repo", default=None)
    parser.add_argument("--home", default=None)
    parser.add_argument("--output", default=None)
    args = parser.parse_args()

    if args.non_interactive:
        return run_non_interactive(args)
    return run_interactive_wizard(args)


if __name__ == "__main__":
    raise SystemExit(main())
