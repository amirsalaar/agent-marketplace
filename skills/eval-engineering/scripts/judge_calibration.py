#!/usr/bin/env python3
"""Split human labels and measure an LLM judge against them.

Stdlib only, so it runs in any project without installing packages.

Subcommands:

  split  Stratified train/dev/test split of human-labeled rows. Rows that share
         a --group column value (for example a session ID) stay in one split so
         turns from one conversation cannot leak across splits.

  score  Compare judge verdicts to human labels on one split. Report TPR, TNR,
         and the confusion matrix. With --verdicts, also report the raw judge
         pass rate on unlabeled traffic, the pass rate corrected for known judge
         error, and a bootstrap confidence interval.

"Pass" is the positive class, following Husain and Shankar:
  TPR = share of human-pass rows the judge marks pass.
  TNR = share of human-fail rows the judge marks fail.

Examples:
  judge_calibration.py split labels.csv --out-dir splits --group session_id
  judge_calibration.py score splits/dev.csv
  judge_calibration.py score splits/test.csv --verdicts prod_verdicts.csv --json
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path

PASS_VALUES = {"pass", "p", "1", "true", "yes", "y"}
FAIL_VALUES = {"fail", "f", "0", "false", "no", "n"}


def parse_verdict(raw: str, row_number: int, column: str) -> bool:
    value = raw.strip().lower()
    if value in PASS_VALUES:
        return True
    if value in FAIL_VALUES:
        return False
    raise ValueError(
        f"row {row_number}: column '{column}' has '{raw}'; expected pass/fail"
    )


def read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            raise ValueError(f"{path} has no header row")
        return list(reader.fieldnames), list(reader)


def require_columns(path: Path, fields: list[str], needed: list[str]) -> None:
    missing = [name for name in needed if name not in fields]
    if missing:
        raise ValueError(f"{path} is missing column(s): {', '.join(missing)}")


# ---------------------------------------------------------------- split


def split_command(args: argparse.Namespace) -> None:
    ratios = (args.train, args.dev, args.test)
    if abs(sum(ratios) - 1.0) > 1e-9:
        raise ValueError(f"--train + --dev + --test must equal 1, got {sum(ratios)}")

    fields, rows = read_rows(args.labels)
    require_columns(args.labels, fields, [args.human_col])
    if args.group:
        require_columns(args.labels, fields, [args.group])

    # A group is one unit of assignment. Its label is fail if any row fails, so
    # sessions containing a failure are spread evenly like single failures.
    groups: dict[str, list[dict[str, str]]] = defaultdict(list)
    for index, row in enumerate(rows):
        key = row[args.group] if args.group else str(index)
        groups[key].append(row)

    by_label: dict[bool, list[str]] = {True: [], False: []}
    for key, members in groups.items():
        passed = all(
            parse_verdict(row[args.human_col], number + 2, args.human_col)
            for number, row in enumerate(members)
        )
        by_label[passed].append(key)

    rng = random.Random(args.seed)
    assignment: dict[str, str] = {}
    for keys in by_label.values():
        rng.shuffle(keys)
        n_train = round(len(keys) * args.train)
        n_dev = round(len(keys) * args.dev)
        for position, key in enumerate(keys):
            if position < n_train:
                assignment[key] = "train"
            elif position < n_train + n_dev:
                assignment[key] = "dev"
            else:
                assignment[key] = "test"

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary = {}
    for split_name in ("train", "dev", "test"):
        members = [
            row
            for key, group_rows in groups.items()
            if assignment[key] == split_name
            for row in group_rows
        ]
        out_path = args.out_dir / f"{split_name}.csv"
        with out_path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(members)
        passes = sum(
            parse_verdict(row[args.human_col], 0, args.human_col) for row in members
        )
        summary[split_name] = {
            "rows": len(members),
            "pass": passes,
            "fail": len(members) - passes,
            "path": str(out_path),
        }

    print(json.dumps(summary, indent=2))
    for split_name in ("dev", "test"):
        if summary[split_name]["fail"] < 30:
            print(
                f"warning: {split_name} has {summary[split_name]['fail']} human-fail "
                "rows; aim for 30-50 so TNR and corrected rates are not too noisy.",
                file=sys.stderr,
            )


# ---------------------------------------------------------------- score


@dataclass(frozen=True)
class JudgeAgreement:
    human_pass_judge_pass: int
    human_pass_judge_fail: int
    human_fail_judge_pass: int
    human_fail_judge_fail: int

    @property
    def tpr(self) -> float:
        positives = self.human_pass_judge_pass + self.human_pass_judge_fail
        if positives == 0:
            raise ValueError("no human-pass rows; TPR is undefined")
        return self.human_pass_judge_pass / positives

    @property
    def tnr(self) -> float:
        negatives = self.human_fail_judge_fail + self.human_fail_judge_pass
        if negatives == 0:
            raise ValueError("no human-fail rows; TNR is undefined")
        return self.human_fail_judge_fail / negatives


def agreement(pairs: list[tuple[bool, bool]]) -> JudgeAgreement:
    """pairs are (human_pass, judge_pass)."""
    return JudgeAgreement(
        human_pass_judge_pass=sum(1 for h, j in pairs if h and j),
        human_pass_judge_fail=sum(1 for h, j in pairs if h and not j),
        human_fail_judge_pass=sum(1 for h, j in pairs if not h and j),
        human_fail_judge_fail=sum(1 for h, j in pairs if not h and not j),
    )


def corrected_pass_rate(observed: float, tpr: float, tnr: float) -> float:
    """Rogan-Gladen estimator.

    observed = tpr * true + (1 - tnr) * (1 - true), solved for true.
    """
    informedness = tpr + tnr - 1
    if informedness <= 0:
        raise ValueError(
            f"TPR + TNR - 1 = {informedness:.3f}; the judge is no better than chance "
            "and its pass rate cannot be corrected. Fix the judge first."
        )
    return min(1.0, max(0.0, (observed + tnr - 1) / informedness))


def percentile(sorted_values: list[float], fraction: float) -> float:
    position = fraction * (len(sorted_values) - 1)
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    weight = position - lower
    return sorted_values[lower] * (1 - weight) + sorted_values[upper] * weight


def bootstrap_interval(
    pairs: list[tuple[bool, bool]],
    verdicts: list[bool],
    iterations: int,
    confidence: float,
    seed: int,
) -> tuple[float, float, int]:
    """Resample labeled pairs and unlabeled verdicts together.

    Both sources of uncertainty matter: judge error rates come from a small
    labeled set, and the observed pass rate comes from a finite sample. judgy
    (Husain and Shankar's library) holds the observed rate fixed; resampling it
    too gives a slightly wider, safer interval when unlabeled traffic is small.
    Resamples where the judge looks no better than chance are skipped and
    counted.
    """
    rng = random.Random(seed)
    estimates: list[float] = []
    skipped = 0
    for _ in range(iterations):
        sample_pairs = rng.choices(pairs, k=len(pairs))
        sample_verdicts = rng.choices(verdicts, k=len(verdicts))
        stats = agreement(sample_pairs)
        positives = stats.human_pass_judge_pass + stats.human_pass_judge_fail
        negatives = stats.human_fail_judge_fail + stats.human_fail_judge_pass
        if positives == 0 or negatives == 0 or stats.tpr + stats.tnr <= 1:
            skipped += 1
            continue
        observed = sum(sample_verdicts) / len(sample_verdicts)
        estimates.append(corrected_pass_rate(observed, stats.tpr, stats.tnr))
    if not estimates:
        raise ValueError("every bootstrap resample was degenerate; label more rows")
    estimates.sort()
    tail = (1 - confidence) / 2
    return percentile(estimates, tail), percentile(estimates, 1 - tail), skipped


def score_command(args: argparse.Namespace) -> None:
    fields, rows = read_rows(args.labeled)
    require_columns(args.labeled, fields, [args.human_col, args.judge_col])
    pairs = [
        (
            parse_verdict(row[args.human_col], number + 2, args.human_col),
            parse_verdict(row[args.judge_col], number + 2, args.judge_col),
        )
        for number, row in enumerate(rows)
    ]
    stats = agreement(pairs)
    report: dict[str, object] = {
        "labeled_rows": len(pairs),
        "confusion": asdict(stats),
        "tpr": round(stats.tpr, 4),
        "tnr": round(stats.tnr, 4),
    }
    if stats.human_fail_judge_fail + stats.human_fail_judge_pass < 30:
        report["warning"] = (
            "fewer than 30 human-fail rows; TNR and the corrected rate will have "
            "wide intervals. Label more failures."
        )

    if args.verdicts:
        verdict_fields, verdict_rows = read_rows(args.verdicts)
        require_columns(args.verdicts, verdict_fields, [args.judge_col])
        verdicts = [
            parse_verdict(row[args.judge_col], number + 2, args.judge_col)
            for number, row in enumerate(verdict_rows)
        ]
        if not verdicts:
            raise ValueError(f"{args.verdicts} has no verdict rows")
        observed = sum(verdicts) / len(verdicts)
        low, high, skipped = bootstrap_interval(
            pairs, verdicts, args.bootstrap, args.confidence, args.seed
        )
        report["unlabeled_rows"] = len(verdicts)
        report["observed_pass_rate"] = round(observed, 4)
        report["corrected_pass_rate"] = round(
            corrected_pass_rate(observed, stats.tpr, stats.tnr), 4
        )
        report["confidence"] = args.confidence
        report["corrected_interval"] = [round(low, 4), round(high, 4)]
        report["bootstrap_degenerate_resamples"] = skipped

    if args.json:
        print(json.dumps(report, indent=2))
        return
    c = stats
    print(f"labeled rows: {len(pairs)}")
    print("                 judge pass  judge fail")
    print(f"  human pass     {c.human_pass_judge_pass:>10}  {c.human_pass_judge_fail:>10}")
    print(f"  human fail     {c.human_fail_judge_pass:>10}  {c.human_fail_judge_fail:>10}")
    print(f"TPR (passes the judge keeps):   {stats.tpr:.3f}")
    print(f"TNR (failures the judge catches): {stats.tnr:.3f}")
    if "warning" in report:
        print(f"warning: {report['warning']}")
    if args.verdicts:
        low, high = report["corrected_interval"]  # type: ignore[misc]
        print(f"unlabeled rows: {report['unlabeled_rows']}")
        print(f"observed judge pass rate:  {report['observed_pass_rate']:.3f}")
        print(
            f"corrected pass rate:       {report['corrected_pass_rate']:.3f} "
            f"({args.confidence:.0%} CI {low:.3f} to {high:.3f})"
        )


# ---------------------------------------------------------------- cli


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)

    split = sub.add_parser("split", help="stratified train/dev/test split")
    split.add_argument("labels", type=Path, help="CSV with a human pass/fail column")
    split.add_argument("--out-dir", type=Path, required=True)
    split.add_argument("--human-col", default="human")
    split.add_argument("--group", help="column whose rows must stay together, e.g. session_id")
    split.add_argument("--train", type=float, default=0.15)
    split.add_argument("--dev", type=float, default=0.425)
    split.add_argument("--test", type=float, default=0.425)
    split.add_argument("--seed", type=int, default=7)
    split.set_defaults(handler=split_command)

    score = sub.add_parser("score", help="TPR/TNR and corrected pass rate")
    score.add_argument("labeled", type=Path, help="CSV with human and judge columns")
    score.add_argument("--human-col", default="human")
    score.add_argument("--judge-col", default="judge")
    score.add_argument(
        "--verdicts", type=Path, help="CSV of judge verdicts on unlabeled traffic"
    )
    score.add_argument("--bootstrap", type=int, default=2000)
    score.add_argument("--confidence", type=float, default=0.95)
    score.add_argument("--seed", type=int, default=7)
    score.add_argument("--json", action="store_true")
    score.set_defaults(handler=score_command)
    return parser


def main() -> None:
    args = build_parser().parse_args()
    try:
        args.handler(args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
