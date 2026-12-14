#!/usr/bin/env python3
"""Named cohorts of one paper run, with the statistics a decision needs.

The feed allows one WebSocket per key, so the lane cannot run a second variant
beside itself. A candidate rule is therefore evaluated as a **cohort** of the
forward sample: the trades the rule would have taken vs the ones it would have
skipped. Every cohort here is a pure function of fields the lane already
records, and the split needs no extra process and no re-run.

Read-only: it opens ``trades.jsonl`` and prints; it never writes into the run
directory.

    env PYTHONPATH=src .venv/bin/python src/cohort_lab.py \\
        --run-dir output/paper/stream_migrate_v8_directentry_20261213 \\
        --cohort first_attempt --anchor 2026-12-14T14:18Z

    # all cohorts, Markdown
    env PYTHONPATH=src .venv/bin/python src/cohort_lab.py --run-dir ... --all

    # the pre-registered firstquote read (kept vs skipped, with the bar)
    env PYTHONPATH=src .venv/bin/python src/cohort_lab.py --run-dir ... \\
        --cohort first_attempt --anchor 2026-12-14T14:18Z --decision

Cohorts are *descriptive*. Reading ten of them and picking the best is the
multiple-comparison trap the pre-registrations exist to stop; ``--decision``
only evaluates the one pre-registered bar (docs/FIRSTQUOTE_PREREGISTRATION.md)
for the cohort named in the doc.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import statistics
import sys
from pathlib import Path
from typing import Any, Callable, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]

RESAMPLES = 4000
SEED = 7
CI_LEVEL = 0.90
ANCHOR_UTC = "2026-12-14T14:18Z"


def _attempts(row: dict[str, Any]) -> int | None:
    value = row.get("entry_quote_attempts")
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


COHORTS: dict[str, Callable[[dict[str, Any]], bool]] = {
    "all": lambda row: True,
    # Rows written before `entry_quote_attempts` existed are in neither side:
    # a row without the field is unrecorded, not a first attempt.
    "first_attempt": lambda row: _attempts(row) == 1,
    "retry": lambda row: (_attempts(row) or 0) >= 2,
    "recorded_attempts": lambda row: "entry_quote_attempts" in row,
    "impact_fallback": lambda row: bool(row.get("entry_impact_fallback")),
    "impact_guarded": lambda row: not bool(row.get("entry_impact_fallback")),
}

COHORT_DOCS: dict[str, str] = {
    "all": "every trade in the window",
    "first_attempt": "entry quote ready on the first ask (v8-firstquote kept)",
    "retry": "entry quote needed >=2 attempts (v8-firstquote skipped)",
    "recorded_attempts": "trade rows that carry entry_quote_attempts",
    "impact_fallback": "entry route admitted through the direct-AMM fallback",
    "impact_guarded": "entry route accepted without the fallback",
}


def load_trades(run_dir: Path) -> list[dict[str, Any]]:
    path = run_dir / "trades.jsonl"
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and "pnl_sol" in row:
                rows.append(row)
    rows.sort(key=lambda row: int(row.get("entry_ts") or 0))
    return rows


def parse_utc(value: str) -> int:
    """Parse an ISO-ish UTC timestamp to epoch milliseconds."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"not an ISO timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return int(parsed.timestamp() * 1000)


def in_window(
    rows: Iterable[dict[str, Any]],
    *,
    anchor_ms: int | None = None,
    until_ms: int | None = None,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for row in rows:
        entry_ts = int(row.get("entry_ts") or 0)
        if anchor_ms is not None and entry_ts < anchor_ms:
            continue
        if until_ms is not None and entry_ts >= until_ms:
            continue
        selected.append(row)
    return selected


def _quantile(ordered: list[float], q: float) -> float:
    if not ordered:
        raise ValueError("empty sample")
    index = min(len(ordered) - 1, max(0, int(q * (len(ordered) - 1))))
    return ordered[index]


def bootstrap_means(
    pnls: Iterable[float],
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
    level: float = CI_LEVEL,
) -> tuple[float, float] | None:
    """Percentile bootstrap CI for the mean of ``pnls``."""
    values = [float(value) for value in pnls]
    if not values:
        return None
    if len(values) == 1:
        return values[0], values[0]
    rng = random.Random(seed)
    n = len(values)
    means = sorted(
        sum(rng.choices(values, k=n)) / n for _ in range(resamples)
    )
    tail = (1.0 - level) / 2.0
    return _quantile(means, tail), _quantile(means, 1.0 - tail)


def bootstrap_diff(
    left: Iterable[float],
    right: Iterable[float],
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
    level: float = CI_LEVEL,
) -> tuple[float, float] | None:
    """Unpaired bootstrap CI for ``mean(left) - mean(right)``."""
    a = [float(value) for value in left]
    b = [float(value) for value in right]
    if not a or not b:
        return None
    rng = random.Random(seed)
    diffs: list[float] = []
    for _ in range(resamples):
        mean_a = sum(rng.choices(a, k=len(a))) / len(a)
        mean_b = sum(rng.choices(b, k=len(b))) / len(b)
        diffs.append(mean_a - mean_b)
    diffs.sort()
    tail = (1.0 - level) / 2.0
    return _quantile(diffs, tail), _quantile(diffs, 1.0 - tail)


def summarize(
    pnls: Iterable[float],
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
    level: float = CI_LEVEL,
) -> dict[str, Any]:
    values = [float(value) for value in pnls]
    n = len(values)
    if not n:
        return {
            "n": 0,
            "total_sol": None,
            "mean_sol": None,
            "median_sol": None,
            "sd_sol": None,
            "win_rate": None,
            "profit_factor": None,
            "mean_ci_low": None,
            "mean_ci_high": None,
            "top5_share": None,
            "top5_sol": None,
        }
    wins = [value for value in values if value > 0]
    losses = [-value for value in values if value <= 0]
    ordered = sorted(values, reverse=True)
    top5 = sum(ordered[:5])
    total = sum(values)
    ci = bootstrap_means(
        values, resamples=resamples, seed=seed, level=level
    )
    return {
        "n": n,
        "total_sol": total,
        "mean_sol": statistics.fmean(values),
        "median_sol": statistics.median(values),
        "sd_sol": statistics.pstdev(values) if n > 1 else 0.0,
        "win_rate": len(wins) / n,
        "profit_factor": (sum(wins) / sum(losses)) if sum(losses) > 0 else None,
        "mean_ci_low": ci[0] if ci else None,
        "mean_ci_high": ci[1] if ci else None,
        "top5_share": (top5 / total) if total > 0 else None,
        "top5_sol": top5,
    }


def split(
    rows: Iterable[dict[str, Any]], name: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if name not in COHORTS:
        raise KeyError(name)
    predicate = COHORTS[name]
    cohort: list[dict[str, Any]] = []
    complement: list[dict[str, Any]] = []
    for row in rows:
        (cohort if predicate(row) else complement).append(row)
    return cohort, complement


def evaluate(
    rows: list[dict[str, Any]],
    names: Iterable[str],
    *,
    resamples: int = RESAMPLES,
    seed: int = SEED,
) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for name in names:
        kept, skipped = split(rows, name)
        kept_stats = summarize(
            (row["pnl_sol"] for row in kept), resamples=resamples, seed=seed
        )
        skipped_stats = summarize(
            (row["pnl_sol"] for row in skipped),
            resamples=resamples,
            seed=seed,
        )
        diff = bootstrap_diff(
            (row["pnl_sol"] for row in kept),
            (row["pnl_sol"] for row in skipped),
            resamples=resamples,
            seed=seed,
        )
        results.append(
            {
                "cohort": name,
                "description": COHORT_DOCS.get(name, ""),
                "kept": kept_stats,
                "skipped": skipped_stats,
                "diff_kept_minus_skipped_ci": (
                    [diff[0], diff[1]] if diff else None
                ),
            }
        )
    return results


def firstquote_decision(
    result: dict[str, Any], *, min_n: int = 100, at_cap: bool = False
) -> dict[str, Any]:
    """Apply the pre-registered bar to the *skipped* (counterfactual) cohort.

    docs/FIRSTQUOTE_PREREGISTRATION.md §4: adopt when the retry cohort's mean is
    <= -0.002 SOL/trade and its 90 % bootstrap CI is entirely below 0; shelve
    when the CI includes 0 or the mean is >= 0. The window runs to 100 retry
    closes, so below that the honest output is "not yet" — printing a verdict
    off a handful of trades is the mistake the pre-registration exists to stop.
    ``at_cap`` is the §4 contingency: at the 4-day cap the bar is read on the
    retries that exist and the answer is `inconclusive` when the CI spans 0.
    """
    skipped = result["skipped"]
    n = skipped["n"]
    mean = skipped["mean_sol"]
    low = skipped["mean_ci_low"]
    high = skipped["mean_ci_high"]
    if n == 0 or mean is None or low is None or high is None:
        verdict = "inconclusive"
    elif n < min_n and not at_cap:
        verdict = "not yet"
    elif high < 0.0 and mean <= -0.002:
        verdict = "adopt"
    elif at_cap and low < 0.0 < high:
        verdict = "inconclusive"
    else:
        verdict = "shelve"
    return {
        "cohort": result["cohort"],
        "n_retry": n,
        "min_n": min_n,
        "at_cap": at_cap,
        "mean_sol": mean,
        "ci90": [low, high],
        "verdict": verdict,
    }


def _fmt(value: float | None, spec: str, unit: str = "") -> str:
    if value is None:
        return "—"
    return format(value, spec) + unit


def _stats_row(label: str, stats: dict[str, Any]) -> str:
    pf = stats["profit_factor"]
    return (
        "| {label} | {n} | {total} | {mean} | {med} | {win} | {pf} | {ci} "
        "| {top} |".format(
            label=label,
            n=stats["n"],
            total=_fmt(stats["total_sol"], "+.4f"),
            mean=_fmt(stats["mean_sol"], "+.5f"),
            med=_fmt(stats["median_sol"], "+.5f"),
            win=_fmt(
                stats["win_rate"] * 100.0 if stats["win_rate"] is not None
                else None,
                ".1f",
                "%",
            ),
            pf="—" if pf is None else f"{pf:.2f}",
            ci=(
                "—"
                if stats["mean_ci_low"] is None
                else "[{:+.5f}, {:+.5f}]".format(
                    stats["mean_ci_low"], stats["mean_ci_high"]
                )
            ),
            top=_fmt(stats["top5_sol"], "+.4f"),
        )
    )


def format_markdown(
    results: list[dict[str, Any]],
    *,
    window_rows: int,
    anchor: str | None = None,
    decision: bool = False,
    bar_n: int = 100,
    at_cap: bool = False,
) -> str:
    lines = [
        "# Cohort lab",
        "",
        f"Window rows: **{window_rows}**"
        + (f" (entry_ts >= {anchor})" if anchor else ""),
        "",
    ]
    for result in results:
        lines += [
            f"## `{result['cohort']}` — {result['description']}",
            "",
            "| side | n | PnL SOL | mean | median | win | PF | 90% CI mean "
            "| top-5 SOL |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |",
            _stats_row("kept", result["kept"]),
            _stats_row("skipped", result["skipped"]),
        ]
        diff = result["diff_kept_minus_skipped_ci"]
        if diff:
            lines += [
                "",
                "kept − skipped mean: 90 % CI `[{:+.5f}, {:+.5f}]` SOL".format(
                    diff[0], diff[1]
                ),
            ]
        if decision and result["cohort"] == "first_attempt":
            verdict = firstquote_decision(
                result, min_n=bar_n, at_cap=at_cap
            )
            lines += [
                "",
                "pre-registered firstquote bar (n={n_retry}/{min_n}{cap}; read "
                "on `skipped`): mean={mean}, 90 % CI={ci} → **{verdict}**".format(
                    n_retry=verdict["n_retry"],
                    min_n=verdict["min_n"],
                    cap=", at cap" if verdict["at_cap"] else "",
                    mean=_fmt(verdict["mean_sol"], "+.5f"),
                    ci=(
                        "—"
                        if verdict["ci90"][0] is None
                        else "[{:+.5f}, {:+.5f}]".format(*verdict["ci90"])
                    ),
                    verdict=verdict["verdict"],
                ),
            ]
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument(
        "--cohort",
        action="append",
        choices=sorted(COHORTS),
        help="cohort to report; repeatable",
    )
    parser.add_argument("--all", action="store_true", help="report every cohort")
    parser.add_argument(
        "--anchor",
        default=None,
        help="only trades with entry_ts >= this UTC timestamp "
        f"(the firstquote window uses {ANCHOR_UTC})",
    )
    parser.add_argument(
        "--until",
        default=None,
        help="only trades with entry_ts < this UTC timestamp",
    )
    parser.add_argument(
        "--decision",
        action="store_true",
        help="also apply the pre-registered firstquote bar to the skipped side "
        "(needs --cohort first_attempt)",
    )
    parser.add_argument(
        "--bar-n",
        type=int,
        default=100,
        help="retry closes the firstquote window needs before a verdict",
    )
    parser.add_argument(
        "--at-cap",
        action="store_true",
        help="the window cap is reached: read the bar at the existing n and "
        "call a CI that spans 0 inconclusive (docs/FIRSTQUOTE_PREREGISTRATION.md §4)",
    )
    parser.add_argument("--list", action="store_true", help="list cohorts and exit")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--resamples", type=int, default=RESAMPLES)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)

    if args.list:
        for name in sorted(COHORTS):
            sys.stdout.write(f"{name:20s} {COHORT_DOCS.get(name, '')}\n")
        return 0

    if args.run_dir is None:
        parser.error("--run-dir is required unless --list is given")

    names = sorted(COHORTS) if args.all else (args.cohort or ["all"])
    if args.decision and "first_attempt" not in names:
        parser.error(
            "--decision applies the pre-registered firstquote bar and needs "
            "--cohort first_attempt (not every cohort is a decision)"
        )
    rows = load_trades(args.run_dir)
    try:
        rows = in_window(
            rows,
            anchor_ms=parse_utc(args.anchor) if args.anchor else None,
            until_ms=parse_utc(args.until) if args.until else None,
        )
    except ValueError as exc:
        parser.error(str(exc))
    results = evaluate(
        rows, names, resamples=args.resamples, seed=args.seed
    )
    if args.json:
        payload = {
            "run_dir": str(args.run_dir),
            "anchor": args.anchor,
            "until": args.until,
            "window_rows": len(rows),
            "cohorts": results,
        }
        if args.decision:
            payload["firstquote"] = [
                firstquote_decision(
                    result, min_n=args.bar_n, at_cap=args.at_cap
                )
                for result in results
                if result["cohort"] == "first_attempt"
            ]
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    else:
        sys.stdout.write(
            format_markdown(
                results,
                window_rows=len(rows),
                anchor=args.anchor,
                decision=args.decision,
                bar_n=args.bar_n,
                at_cap=args.at_cap,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
