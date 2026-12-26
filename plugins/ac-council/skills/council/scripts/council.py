#!/usr/bin/env python3
"""Cross-vendor LLM council runner. Stdlib only."""

import argparse
import concurrent.futures
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import prompts
import tally
import vendors

# Efforts the codex model family actually accepts. Probed 2026-09-03: codex
# rejects "minimal" on gpt-5.6-terra even though its generic help lists it.
CODEX_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
AGY_EFFORTS = ("low", "medium", "high", "xhigh", "max")
# Agy 1.4.2 rejects --effort for Argon before sending the request.
AGY_MODELS_WITHOUT_EFFORT = {"gemini-4-argon"}
CLAUDE_EFFORTS = ("low", "medium", "high", "xhigh", "max")

REQUIRED_TOP_KEYS = (
    "version",
    "quorum",
    "anonymization_seed",
    "seat_timeout_seconds",
    "vendors",
    "seats",
)


class ManifestError(Exception):
    """Raised when council.json is missing, malformed, or internally inconsistent."""


class QuorumError(Exception):
    """Raised when too few seats survived to produce a trustworthy verdict."""


class PreflightError(Exception):
    """Raised when a required local vendor CLI is unavailable."""


def load_manifest(path):
    """Parse and validate council.json, resolving each seat's vendor inline."""
    with open(path, "r") as handle:
        data = json.load(handle)

    for key in REQUIRED_TOP_KEYS:
        if key not in data:
            raise ManifestError("council.json missing required key: %s" % key)

    vendors = data["vendors"]
    seats = data["seats"]

    if not seats:
        raise ManifestError("council.json defines no seats")

    if data["quorum"] > len(seats):
        raise ManifestError(
            "quorum %d exceeds seat count %d" % (data["quorum"], len(seats))
        )

    seen = set()
    for seat in seats:
        seat_id = seat["id"]
        if seat_id in seen:
            raise ManifestError("duplicate seat id: %s" % seat_id)
        seen.add(seat_id)

        vendor_name = seat["vendor"]
        if vendor_name not in vendors:
            raise ManifestError(
                "seat %s references unknown vendor: %s" % (seat_id, vendor_name)
            )
        vendor = vendors[vendor_name]
        if vendor["cli"] == "codex" and not vendor.get("provider"):
            raise ManifestError(
                "vendor %s uses codex and must pin a provider: model ids are "
                "provider-scoped" % vendor_name
            )
        seat["resolved"] = {
            "cli": vendor["cli"],
            "model": vendor["model"],
            "reasoning": vendor["reasoning"],
            "provider": vendor.get("provider"),
        }

    _validate_pins(vendors)
    return data


def _resolve_cli(cli, which, user_local_bin):
    """Resolve one manifest CLI without sourcing interactive shell configuration."""
    path = which(cli)
    if path:
        return path

    if user_local_bin is None or Path(cli).name != cli:
        return None

    candidate = Path(user_local_bin) / cli
    if candidate.is_file() and os.access(str(candidate), os.X_OK):
        return str(candidate)
    return None


def preflight(manifest, which=shutil.which, user_local_bin=None):
    """Prove every configured vendor CLI is available before a live run starts."""
    if user_local_bin is None and which is shutil.which:
        user_local_bin = Path.home() / ".local" / "bin"

    required = []
    for vendor in manifest["vendors"].values():
        cli = vendor["cli"]
        if cli not in required:
            required.append(cli)

    paths = dict(
        (cli, _resolve_cli(cli, which, user_local_bin)) for cli in required
    )
    missing = [cli for cli in required if not paths[cli]]
    if missing:
        raise PreflightError("missing required CLI tools: %s" % ", ".join(missing))
    return paths


def _bind_resolved_executables(manifest, paths):
    """Attach the preflighted executable to each seat without changing its vendor id."""
    for seat in manifest["seats"]:
        cli = seat["resolved"]["cli"]
        seat["resolved"]["executable"] = paths[cli]


def prepare_live_run(manifest, run_dir, which=shutil.which, paths=None):
    """Run prerequisites before creating artifacts for a live council."""
    if paths is None:
        paths = preflight(manifest, which=which)
    _bind_resolved_executables(manifest, paths)
    os.makedirs(run_dir)
    return paths


def _validate_pins(vendors):
    """Reject pins that are known to degrade silently at runtime."""
    gpt_effort = vendors.get("gpt", {}).get("reasoning")
    if gpt_effort is not None and gpt_effort not in CODEX_EFFORTS:
        raise ManifestError(
            "codex effort %s unsupported; valid: %s"
            % (gpt_effort, ", ".join(CODEX_EFFORTS))
        )

    for vendor_name, vendor in vendors.items():
        if vendor.get("cli") == "agy":
            model = vendor.get("model")
            effort = vendor.get("reasoning")
            if model in AGY_MODELS_WITHOUT_EFFORT and effort is not None:
                raise ManifestError(
                    "agy model %s does not support --effort; set reasoning to null"
                    % model
                )
            if effort is not None and effort not in AGY_EFFORTS:
                raise ManifestError(
                    "agy effort %s unsupported for vendor %s; valid: %s"
                    % (effort, vendor_name, ", ".join(AGY_EFFORTS))
                )

    claude_effort = vendors.get("claude", {}).get("reasoning")
    if claude_effort is not None and claude_effort not in CLAUDE_EFFORTS:
        raise ManifestError(
            "claude effort %s unsupported; valid: %s"
            % (claude_effort, ", ".join(CLAUDE_EFFORTS))
        )


def subprocess_runner(built, timeout):
    """Real execution path. Returns (stdout, stderr, returncode)."""
    env = dict(os.environ)
    env.update(built["env"])
    process = subprocess.Popen(
        built["argv"],
        stdin=subprocess.PIPE if built["stdin"] is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        universal_newlines=True,
        cwd=built.get("cwd"),
    )
    try:
        stdout, stderr = process.communicate(input=built["stdin"], timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        return (stdout, stderr + "\ntimed out after %ss" % timeout, 124)
    return (stdout, stderr, process.returncode)


def _read_rollout(thread_id, root=None):
    """Locate the codex session rollout that records model, effort, and sandbox."""
    if not thread_id:
        return []
    if root is None:
        root = os.path.join(os.path.expanduser("~"), ".codex", "sessions")
    for base, _dirs, files in os.walk(root):
        for name in files:
            if thread_id in name:
                with open(os.path.join(base, name)) as handle:
                    return handle.read().splitlines()
    return []


def _invoke(seat, prompt_text, workdir, run_dir, runner, timeout, rollout_root):
    """Run one seat and verify it honoured the pins. Returns (text, record)."""
    last_path = os.path.join(run_dir, "logs", "%s.last.md" % seat["id"])
    built = vendors.build_argv(seat, prompt_text, workdir, last_path)
    record = {"argv": built["argv"], "status": "ok", "error": None, "warnings": []}
    if built.get("cwd"):
        record["cwd"] = built["cwd"]

    stdout, stderr, code = runner(built, timeout)

    log_path = os.path.join(run_dir, "logs", "%s.jsonl" % seat["id"])
    with open(log_path, "w") as handle:
        handle.write(stdout)
        if stderr:
            handle.write("\n--- stderr ---\n")
            handle.write(stderr)

    cli = seat["resolved"]["cli"]
    try:
        if code != 0 and not stdout.strip():
            raise vendors.VendorError(
                "%s exited %d: %s" % (cli, code, stderr.strip()[-500:])
            )
        if cli == "codex":
            last_message = ""
            if os.path.exists(last_path):
                with open(last_path) as handle:
                    last_message = handle.read()
            head = vendors.parse_codex(stdout, stderr, last_message, [])
            parsed = vendors.parse_codex(
                stdout,
                stderr,
                last_message,
                _read_rollout(head.get("thread_id"), rollout_root),
            )
        elif cli == "agy":
            parsed = vendors.parse_agy(stdout, stderr)
        else:
            parsed = vendors.parse_claude(stdout, stderr)

        vendors.assert_pins(parsed, seat)
    except vendors.VendorError as error:
        record["status"] = "failed"
        record["error"] = str(error)
        return (None, record)

    record["warnings"] = parsed["warnings"]
    record["reported_model"] = parsed["reported_model"]
    record["usage"] = parsed["usage"]
    return (parsed["text"], record)


def _fan_out(jobs):
    """Run seat invocations concurrently. jobs maps seat id to a zero-arg callable."""
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = dict((pool.submit(fn), seat_id) for seat_id, fn in jobs.items())
        for future in concurrent.futures.as_completed(futures):
            results[futures[future]] = future.result()
    return results


def run_council(manifest, framed, run_dir, runner, repo_dir, rollout_root=None):
    """Run stages 1 to 3 and write the artifacts the chair reads."""
    for sub in ("seats", "reviews", "logs"):
        os.makedirs(os.path.join(run_dir, sub))

    if repo_dir is None:
        workdir = tempfile.mkdtemp(prefix="council-norepo-")
    else:
        workdir = repo_dir

    with open(os.path.join(run_dir, "framed.md"), "w") as handle:
        handle.write(framed)

    seats = manifest["seats"]
    timeout = manifest["seat_timeout_seconds"]
    records = {}

    # Stage 1: independent opinions.
    stage1 = _fan_out(
        dict(
            (
                seat["id"],
                (
                    lambda s=seat: _invoke(
                        s,
                        prompts.seat_prompt(s["lens"], framed),
                        workdir,
                        run_dir,
                        runner,
                        timeout,
                        rollout_root,
                    )
                ),
            )
            for seat in seats
        )
    )

    opinions = {}
    for seat in seats:
        text, record = stage1[seat["id"]]
        records[seat["id"]] = record
        if text is None:
            continue
        opinions[seat["id"]] = text
        with open(os.path.join(run_dir, "seats", "%s.md" % seat["id"]), "w") as handle:
            handle.write(text)

    if len(opinions) < manifest["quorum"]:
        lost = [
            "%s: %s" % (sid, records[sid]["error"])
            for sid in sorted(records)
            if records[sid]["status"] == "failed"
        ]
        raise QuorumError(
            "only %d of %d seats answered, quorum is %d. Lost seats:\n%s"
            % (len(opinions), len(seats), manifest["quorum"], "\n".join(lost))
        )

    # Stage 2: anonymized peer review over the seats that answered.
    answered = [seat for seat in seats if seat["id"] in opinions]
    letters = tally.assign_letters([s["id"] for s in answered], manifest["anonymization_seed"])
    lettered = sorted(
        [(letters[s["id"]], opinions[s["id"]]) for s in answered], key=lambda pair: pair[0]
    )
    review_text = prompts.review_prompt(framed, lettered)

    stage2 = _fan_out(
        dict(
            (
                seat["id"],
                (
                    lambda s=seat: _invoke(
                        s, review_text, workdir, run_dir, runner, timeout, rollout_root
                    )
                ),
            )
            for seat in answered
        )
    )

    reviews = {}
    for seat in answered:
        text, record = stage2[seat["id"]]
        records[seat["id"]]["review_status"] = record["status"]
        if record["status"] == "failed":
            records[seat["id"]]["review_error"] = record["error"]
            continue
        reviews[seat["id"]] = text
        with open(os.path.join(run_dir, "reviews", "%s.md" % seat["id"]), "w") as handle:
            handle.write(text)

    rankings = tally.aggregate(reviews, letters, answered)
    with open(os.path.join(run_dir, "rankings.json"), "w") as handle:
        json.dump(rankings, handle, indent=2)

    degraded = [
        "%s: %s" % (sid, records[sid]["error"])
        for sid in sorted(records)
        if records[sid]["status"] == "failed"
    ]
    degraded += [
        "%s review: %s" % (sid, records[sid].get("review_error"))
        for sid in sorted(records)
        if records[sid].get("review_status") == "failed"
    ]

    record = {
        "framed": framed,
        "letters": letters,
        "seats": records,
        "rankings": rankings,
        "degraded": degraded,
        "repo_mode": repo_dir is not None,
        "workdir": workdir,
        "pins": manifest["vendors"],
    }
    with open(os.path.join(run_dir, "manifest.json"), "w") as handle:
        json.dump(record, handle, indent=2)

    _write_packet(run_dir, manifest, record, opinions, reviews)
    return record


def _write_packet(run_dir, manifest, record, opinions, reviews):
    """Assemble council.md, the single file the chair needs to read."""
    lens_title = dict(
        (seat["id"], prompts.LENSES[seat["lens"]]["title"]) for seat in manifest["seats"]
    )
    vendor_of = dict((seat["id"], seat["vendor"]) for seat in manifest["seats"])

    lines = ["# Council Packet", "", "## Framed Question", "", record["framed"], ""]

    lines += ["## Advisor Responses", ""]
    for seat_id in sorted(opinions):
        lines += [
            "### %s (%s, seat `%s`)" % (lens_title[seat_id], vendor_of[seat_id], seat_id),
            "",
            opinions[seat_id],
            "",
        ]

    lines += ["## Peer Reviews", ""]
    for seat_id in sorted(reviews):
        lines += [
            "### Review by %s (seat `%s`)" % (lens_title[seat_id], seat_id),
            "",
            reviews[seat_id],
            "",
        ]

    lines += [
        "## Leaderboard",
        "",
        "Computed in code from parsed rankings. Borda points: first place scores",
        "seats-minus-one, last scores zero.",
        "",
        "| Rank | Seat | Lens | Vendor | Borda | Mean rank | Ballots |",
        "|---|---|---|---|---|---|---|",
    ]
    for index, row in enumerate(record["rankings"]["by_seat"], start=1):
        mean = "n/a" if row["mean_rank"] is None else "%.2f" % row["mean_rank"]
        lines.append(
            "| %d | `%s` | %s | %s | %d | %s | %d |"
            % (
                index,
                row["seat"],
                lens_title.get(row["seat"], "?"),
                row["vendor"],
                row["borda"],
                mean,
                row["ballots"],
            )
        )
    lines += ["", "| Vendor | Borda | Seats | Mean rank |", "|---|---|---|---|"]
    for row in record["rankings"]["by_vendor"]:
        mean = "n/a" if row["mean_rank"] is None else "%.2f" % row["mean_rank"]
        lines.append(
            "| %s | %d | %d | %s |" % (row["vendor"], row["borda"], row["seats"], mean)
        )
    lines.append("")

    unparsed = record["rankings"]["unparsed_reviewers"]
    if record["degraded"] or unparsed:
        lines += ["## Run Integrity", ""]
        for item in record["degraded"]:
            lines.append("- lost: %s" % item)
        for item in unparsed:
            lines.append("- ballot unparseable, excluded from tally: %s" % item)
        lines.append("")
        lines.append(
            "Report this section to the user above the verdict. Do not present a "
            "clean verdict over a degraded run."
        )
        lines.append("")

    with open(os.path.join(run_dir, "council.md"), "w") as handle:
        handle.write("\n".join(lines))


def _slug(text):
    cleaned = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return cleaned[:40] or "question"


def main(argv):
    parser = argparse.ArgumentParser(description="Run a cross-vendor LLM council.")
    parser.add_argument("--question")
    parser.add_argument("--question-file")
    parser.add_argument("--manifest")
    parser.add_argument("--run-dir")
    parser.add_argument("--no-repo", action="store_true")
    parser.add_argument("--preflight", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--offline-fixture", action="store_true")
    args = parser.parse_args(argv)

    here = os.path.dirname(os.path.abspath(__file__))
    manifest_path = args.manifest or os.path.join(here, "..", "council.json")
    manifest = load_manifest(manifest_path)

    if args.offline_fixture:
        return _offline_fixture(manifest)

    if args.preflight:
        try:
            paths = preflight(manifest)
        except PreflightError as error:
            sys.stderr.write("council preflight failed: %s\n" % error)
            return 2
        for cli, path in paths.items():
            print("%s: %s" % (cli, path))
        return 0

    if args.dry_run:
        if args.question_file:
            with open(args.question_file) as handle:
                framed = handle.read()
        elif args.question:
            framed = args.question
        else:
            parser.error("--dry-run requires --question or --question-file")
        workdir = "/tmp/council-norepo-DRYRUN"
        for seat in manifest["seats"]:
            built = vendors.build_argv(
                seat,
                prompts.seat_prompt(seat["lens"], framed),
                workdir,
                "/tmp/council-DRYRUN/%s.last.md" % seat["id"],
            )
            print("%s:" % seat["id"])
            print("  " + " ".join(built["argv"]))
            if built.get("cwd"):
                print("  cwd: %s" % built["cwd"])
            print("  stdin: %s" % ("yes" if built["stdin"] else "no"))
        return 0

    try:
        live_paths = preflight(manifest)
    except PreflightError as error:
        sys.stderr.write("council preflight failed: %s\n" % error)
        return 2

    if args.question_file:
        with open(args.question_file) as handle:
            framed = handle.read()
    elif args.question:
        framed = args.question
    else:
        parser.error("one of --question or --question-file is required")

    repo_dir = None if args.no_repo else os.getcwd()

    stamp = datetime.datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
    run_dir = args.run_dir or os.path.join(
        os.getcwd(), ".council", "runs", "%s-%s" % (stamp, _slug(framed))
    )
    prepare_live_run(manifest, run_dir, paths=live_paths)

    try:
        run_council(manifest, framed, run_dir, subprocess_runner, repo_dir)
    except QuorumError as error:
        sys.stderr.write("council aborted: %s\n" % error)
        return 2

    print(os.path.join(run_dir, "council.md"))
    return 0


def _offline_fixture(manifest):
    """Prove the anonymize, parse, and tally pipeline with no model calls."""
    seats = manifest["seats"]
    letters = tally.assign_letters([s["id"] for s in seats], manifest["anonymization_seed"])
    order = [letters[s["id"]] for s in seats]

    good = "FINAL RANKING:\n" + "\n".join(
        "%d. Response %s" % (i + 1, letter) for i, letter in enumerate(order)
    )
    reviews = dict((seat["id"], good) for seat in seats[:-1])
    reviews[seats[-1]["id"]] = "I refuse to rank."

    result = tally.aggregate(reviews, letters, seats)
    print("letters: %s" % json.dumps(letters, sort_keys=True))
    print("winner: %s" % result["by_seat"][0]["seat"])
    print("unparsed reviewers: %s" % result["unparsed_reviewers"])
    assert result["by_seat"][0]["seat"] == seats[0]["id"], "tally disagreed with ballots"
    assert result["unparsed_reviewers"] == [seats[-1]["id"]], "parser missed a bad ballot"
    print("offline fixture OK")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
