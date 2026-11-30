"""Stage A report for the entry-time exitability shadow capture.

Reads the append-only ``stage_a.jsonl`` produced by
:mod:`paper_bot.entry_exitability_shadow` and reports quote coverage, failure
categories, latency, the frozen gate classification, and the exitability-ratio
distribution. It is descriptive only: it never tunes the 1 % dust threshold or
the 3,000 ms pair limit.

Usage::

    env PYTHONPATH=src .venv/bin/python src/entry_exitability_shadow_report.py \
        --run-dir output/paper/live_YYYYMMDD_HHMMSS \
        --md /tmp/opencode/stage_a_report.md \
        --json /tmp/opencode/stage_a_report.json
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from paper_bot.entry_exitability import STATUS_REJECT_STALE
from paper_bot.entry_exitability_shadow import RECORDS_FILE

TARGET_OBSERVATIONS = 500
TARGET_COVERAGE = 0.95
TARGET_UTC_DAYS = 5


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * (pct / 100.0)
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    fraction = rank - low
    return ordered[low] + (ordered[high] - ordered[low]) * fraction


def _latency_stats(values: list[float]) -> dict[str, float | None]:
    return {
        "count": len(values),
        "median": _percentile(values, 50),
        "p95": _percentile(values, 95),
        "p99": _percentile(values, 99),
        "max": max(values) if values else None,
    }


def _ratio_stats(values: list[float]) -> dict[str, float | None]:
    return {
        "count": len(values),
        "median": _percentile(values, 50),
        "p10": _percentile(values, 10),
        "p25": _percentile(values, 25),
        "p75": _percentile(values, 75),
        "p90": _percentile(values, 90),
        "min": min(values) if values else None,
        "max": max(values) if values else None,
    }


def _day(value_ms: Any) -> str | None:
    try:
        ts = int(value_ms) / 1000.0
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).strftime("%Y-%m-%d")


def _hour(value_ms: Any) -> int | None:
    try:
        ts = int(value_ms) / 1000.0
    except (TypeError, ValueError):
        return None
    return datetime.fromtimestamp(ts, tz=UTC).hour


def _bucket(value: Any, edges: list[tuple[float, str]]) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "unknown"
    for upper, label in edges:
        if number < upper:
            return label
    return edges[-1][1] if edges else "unknown"


def load_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict):
                records.append(record)
    return records


def summarise(
    records: list[dict[str, Any]],
    *,
    target_observations: int = TARGET_OBSERVATIONS,
    target_coverage: float = TARGET_COVERAGE,
    target_utc_days: int = TARGET_UTC_DAYS,
    dust_ratio_max: float = 0.01,
) -> dict[str, Any]:
    started = [r for r in records if r.get("record_type") == "started"]
    observations = [
        r for r in records if r.get("record_type") == "observation"
    ]
    incomplete = [r for r in records if r.get("record_type") == "incomplete"]
    outcomes = {
        r.get("observation_id"): r
        for r in records
        if r.get("record_type") == "outcome"
    }
    for observation in observations:
        outcome = outcomes.get(observation.get("observation_id"))
        if outcome is not None:
            observation["actual_entry_taken"] = outcome.get(
                "actual_entry_taken"
            )
            observation["actual_entry_reason"] = outcome.get(
                "actual_entry_reason"
            )

    total_started = len(started)
    total_observations = len(observations)
    distinct_candidates = len(
        {r.get("candidate_id") for r in observations if r.get("candidate_id")}
    )

    buy_valid = [r for r in observations if r.get("buy_status") == "valid"]
    sell_attempted = buy_valid
    sell_valid = [
        r for r in observations if r.get("sell_status") == "valid"
    ]
    paired = [
        r
        for r in observations
        if r.get("buy_status") == "valid" and r.get("sell_status") == "valid"
    ]
    # A pair can be complete and still be rejected as stale. Coverage measures
    # whether the data was obtained; staleness is a gate verdict on that data.
    paired_stale = [
        r for r in paired if r.get("gate_classification") == STATUS_REJECT_STALE
    ]

    classifications = Counter(
        str(r.get("gate_classification")) for r in observations
    )

    buy_errors = Counter(
        str(r.get("buy_error")) for r in observations if r.get("buy_error")
    )
    sell_errors = Counter(
        str(r.get("sell_error")) for r in observations if r.get("sell_error")
    )
    buy_status_counts = Counter(
        str(r.get("buy_status")) for r in observations
    )
    sell_status_counts = Counter(
        str(r.get("sell_status")) for r in observations
    )
    pair_latencies = [
        float(r["pair_elapsed_ms"])
        for r in observations
        if isinstance(r.get("pair_elapsed_ms"), (int, float))
        and r.get("buy_status") == "valid"
        and r.get("sell_status") == "valid"
    ]
    buy_latencies = [
        float(r["buy_quote_latency_ms"])
        for r in observations
        if isinstance(r.get("buy_quote_latency_ms"), (int, float))
    ]
    sell_latencies = [
        float(r["sell_quote_latency_ms"])
        for r in observations
        if isinstance(r.get("sell_quote_latency_ms"), (int, float))
    ]

    ratios = [
        float(r["exitability_ratio"])
        for r in paired
        if isinstance(r.get("exitability_ratio"), (int, float))
    ]
    conservative_ratios = [
        float(r["exitability_ratio_conservative"])
        for r in paired
        if isinstance(r.get("exitability_ratio_conservative"), (int, float))
    ]
    dust = [value for value in ratios if value <= dust_ratio_max]

    def grouped(
        key_fn: Any,
    ) -> dict[str, dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for observation in observations:
            groups.setdefault(str(key_fn(observation)), []).append(observation)
        out: dict[str, dict[str, Any]] = {}
        for label, rows in sorted(groups.items()):
            row_paired = [
                r
                for r in rows
                if r.get("buy_status") == "valid"
                and r.get("sell_status") == "valid"
            ]
            row_ratios = [
                float(r["exitability_ratio"])
                for r in row_paired
                if isinstance(r.get("exitability_ratio"), (int, float))
            ]
            out[label] = {
                "observations": len(rows),
                "paired": len(row_paired),
                "coverage": len(row_paired) / len(rows) if rows else None,
                "median_ratio": _percentile(row_ratios, 50),
                "dust": sum(1 for v in row_ratios if v <= dust_ratio_max),
            }
        return out

    liquidity_edges = [
        (30_000.0, "<30k"),
        (50_000.0, "30-50k"),
        (75_000.0, "50-75k"),
        (100_000.0, "75-100k"),
        (float("inf"), ">=100k"),
    ]
    mcap_edges = [
        (50_000.0, "<50k"),
        (100_000.0, "50-100k"),
        (250_000.0, "100-250k"),
        (1_000_000.0, "250k-1M"),
        (float("inf"), ">=1M"),
    ]
    latency_edges = [
        (500.0, "<500ms"),
        (1_000.0, "500-1000ms"),
        (2_000.0, "1000-2000ms"),
        (3_000.0, "2000-3000ms"),
        (float("inf"), ">=3000ms"),
    ]

    days = sorted(
        {
            day
            for day in (_day(r.get("decision_timestamp")) for r in observations)
            if day
        }
    )

    would_reject = [r for r in observations if r.get("would_reject")]
    reject_entered = [
        r for r in would_reject if r.get("actual_entry_taken") is True
    ]
    reject_profitable_unknown = [
        r for r in would_reject if r.get("actual_entry_taken") is None
    ]
    passed = [r for r in observations if not r.get("would_reject")]
    pass_entered = [r for r in passed if r.get("actual_entry_taken") is True]

    # Every observation should have a ``started`` record. Use the larger of
    # the two so a partially recovered file can never report >100% coverage.
    coverage_denominator = max(total_started, total_observations)
    coverage = (
        len(paired) / coverage_denominator if coverage_denominator else None
    )

    if coverage is None or total_observations < target_observations:
        status = "INCOMPLETE"
    elif coverage < target_coverage:
        status = "INCONCLUSIVE"
    elif len(days) < target_utc_days:
        status = "INCOMPLETE"
    else:
        status = "READY_FOR_REVIEW"

    return {
        "status": status,
        "targets": {
            "observations": target_observations,
            "coverage": target_coverage,
            "utc_days": target_utc_days,
            "dust_ratio_max": dust_ratio_max,
        },
        "counts": {
            "started": total_started,
            "observations": total_observations,
            "distinct_candidates": distinct_candidates,
            "incomplete": len(incomplete),
            "outcomes_recorded": len(outcomes),
            "paired_valid": len(paired),
            "paired_with_stale_verdict": len(paired_stale),
            "utc_days": len(days),
        },
        "coverage": {
            "paired_over_started": coverage,
            "paired_over_observations": (
                len(paired) / total_observations
                if total_observations
                else None
            ),
            "buy_valid_over_observations": (
                len(buy_valid) / total_observations
                if total_observations
                else None
            ),
            "sell_valid_over_attempted": (
                len(sell_valid) / len(sell_attempted)
                if sell_attempted
                else None
            ),
        },
        "failures": {
            "buy_status": dict(buy_status_counts),
            "sell_status": dict(sell_status_counts),
            "buy_errors": dict(buy_errors),
            "sell_errors": dict(sell_errors),
            "incomplete_reasons": dict(
                Counter(str(r.get("reason")) for r in incomplete)
            ),
        },
        "latency_ms": {
            "buy": _latency_stats(buy_latencies),
            "sell": _latency_stats(sell_latencies),
            "pair": _latency_stats(pair_latencies),
        },
        "classifications": {
            "all_observations": dict(classifications),
            "valid_pairs": dict(
                Counter(
                    str(r.get("gate_classification")) for r in paired
                )
            ),
        },
        "ratios": {
            "expected": _ratio_stats(ratios),
            "conservative": _ratio_stats(conservative_ratios),
            "dust_count": len(dust),
            "dust_share_of_valid_pairs": (
                len(dust) / len(ratios) if ratios else None
            ),
            "dust_share_of_observations": (
                len(dust) / total_observations if total_observations else None
            ),
        },
        "actual_entry": {
            "would_reject": len(would_reject),
            "reject_entered": len(reject_entered),
            "reject_outcome_unknown": len(reject_profitable_unknown),
            "passed": len(passed),
            "pass_entered": len(pass_entered),
        },
        "days": days,
        "by_liquidity": grouped(
            lambda r: _bucket(r.get("liquidity_usd"), liquidity_edges)
        ),
        "by_mcap": grouped(lambda r: _bucket(r.get("mcap_usd"), mcap_edges)),
        "by_utc_hour": grouped(
            lambda r: str(_hour(r.get("decision_timestamp")) or "unknown")
        ),
        "by_pair_latency": grouped(
            lambda r: _bucket(r.get("pair_elapsed_ms"), latency_edges)
        ),
        "by_token_age": grouped(
            lambda r: (
                "unavailable"
                if r.get("token_age_s") is None
                else _bucket(
                    r.get("token_age_s"),
                    [
                        (60.0, "<1m"),
                        (300.0, "1-5m"),
                        (900.0, "5-15m"),
                        (float("inf"), ">=15m"),
                    ],
                )
            )
        ),
    }


def _fmt(value: Any, digits: int = 4) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def _pct(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.2f}%"


def render_markdown(summary: dict[str, Any]) -> str:
    counts = summary["counts"]
    coverage = summary["coverage"]
    failures = summary["failures"]
    latency = summary["latency_ms"]
    ratios = summary["ratios"]
    targets = summary["targets"]
    lines: list[str] = []
    add = lines.append

    add("# Entry-exitability Stage A report")
    add("")
    add(f"**Status:** `{summary['status']}`")
    add("")
    add("## Targets")
    add("")
    add(
        f"- Candidate observations: {counts['observations']} "
        f"(target {targets['observations']})"
    )
    add(
        f"- Paired valid-quote coverage: {_pct(coverage['paired_over_started'])} "
        f"(target {_pct(targets['coverage'])}, denominator = started observations)"
    )
    add(
        f"- UTC days: {counts['utc_days']} (target {targets['utc_days']})"
    )
    add(f"- Dust threshold: {targets['dust_ratio_max']}")
    add("")
    add("## Counts")
    add("")
    add("| metric | value |")
    add("| --- | --- |")
    for key in (
        "started",
        "observations",
        "distinct_candidates",
        "paired_valid",
        "paired_with_stale_verdict",
        "incomplete",
        "outcomes_recorded",
        "utc_days",
    ):
        add(f"| {key} | {counts[key]} |")
    add("")
    add("## Quote coverage")
    add("")
    add("| metric | value |")
    add("| --- | --- |")
    for key in (
        "paired_over_started",
        "paired_over_observations",
        "buy_valid_over_observations",
        "sell_valid_over_attempted",
    ):
        add(f"| {key} | {_pct(coverage[key])} |")
    add("")
    add("## Failure categories")
    add("")
    add("| side | status | count |")
    add("| --- | --- | --- |")
    for side in ("buy_status", "sell_status"):
        for label, count in sorted(failures[side].items()):
            add(f"| {side} | {label} | {count} |")
    add("")
    add("### Provider error reasons")
    add("")
    add("| side | reason | count |")
    add("| --- | --- | --- |")
    for side in ("buy_errors", "sell_errors"):
        for reason, count in sorted(failures[side].items()):
            add(f"| {side} | {reason} | {count} |")
    if failures["incomplete_reasons"]:
        add("")
        add("### Incomplete captures")
        add("")
        for reason, count in sorted(failures["incomplete_reasons"].items()):
            add(f"- `{reason}`: {count}")
    add("")
    add("## Latency (ms)")
    add("")
    add("| side | count | median | p95 | p99 | max |")
    add("| --- | --- | --- | --- | --- | --- |")
    for side in ("buy", "sell", "pair"):
        row = latency[side]
        add(
            f"| {side} | {row['count']} | {_fmt(row['median'], 1)} | "
            f"{_fmt(row['p95'], 1)} | {_fmt(row['p99'], 1)} | "
            f"{_fmt(row['max'], 1)} |"
        )
    add("")
    add("## Gate classification")
    add("")
    add("| classification | all observations | valid pairs |")
    add("| --- | --- | --- |")
    labels = sorted(
        set(summary["classifications"]["all_observations"])
        | set(summary["classifications"]["valid_pairs"])
    )
    for label in labels:
        add(
            f"| {label} | "
            f"{summary['classifications']['all_observations'].get(label, 0)} | "
            f"{summary['classifications']['valid_pairs'].get(label, 0)} |"
        )
    add("")
    add("## Exitability ratio")
    add("")
    add("| metric | expected | conservative |")
    add("| --- | --- | --- |")
    expected = ratios["expected"]
    conservative = ratios["conservative"]
    for key in ("count", "min", "p10", "p25", "median", "p75", "p90", "max"):
        add(
            f"| {key} | {_fmt(expected[key])} | {_fmt(conservative[key])} |"
        )
    add("")
    add(
        f"- Dust (<= {targets['dust_ratio_max']}): {ratios['dust_count']} "
        f"({_pct(ratios['dust_share_of_valid_pairs'])} of valid pairs, "
        f"{_pct(ratios['dust_share_of_observations'])} of all observations)"
    )
    add("")
    add("## Selection effect (descriptive)")
    add("")
    actual = summary["actual_entry"]
    add("| metric | count |")
    add("| --- | --- |")
    for key in (
        "would_reject",
        "reject_entered",
        "reject_outcome_unknown",
        "passed",
        "pass_entered",
    ):
        add(f"| {key} | {actual[key]} |")
    add("")
    add("## Ratio by liquidity bucket")
    add("")
    add("| bucket | observations | paired | coverage | median ratio | dust |")
    add("| --- | --- | --- | --- | --- | --- |")
    for label, row in summary["by_liquidity"].items():
        add(
            f"| {label} | {row['observations']} | {row['paired']} | "
            f"{_pct(row['coverage'])} | {_fmt(row['median_ratio'])} | "
            f"{row['dust']} |"
        )
    add("")
    add("## Ratio by market-cap bucket")
    add("")
    add("| bucket | observations | paired | coverage | median ratio | dust |")
    add("| --- | --- | --- | --- | --- | --- |")
    for label, row in summary["by_mcap"].items():
        add(
            f"| {label} | {row['observations']} | {row['paired']} | "
            f"{_pct(row['coverage'])} | {_fmt(row['median_ratio'])} | "
            f"{row['dust']} |"
        )
    add("")
    add("## Ratio by UTC hour")
    add("")
    add("| hour | observations | paired | coverage | median ratio | dust |")
    add("| --- | --- | --- | --- | --- | --- |")
    for label, row in summary["by_utc_hour"].items():
        add(
            f"| {label} | {row['observations']} | {row['paired']} | "
            f"{_pct(row['coverage'])} | {_fmt(row['median_ratio'])} | "
            f"{row['dust']} |"
        )
    add("")
    add("## Ratio by quote-pair latency")
    add("")
    add("| bucket | observations | paired | coverage | median ratio | dust |")
    add("| --- | --- | --- | --- | --- | --- |")
    for label, row in summary["by_pair_latency"].items():
        add(
            f"| {label} | {row['observations']} | {row['paired']} | "
            f"{_pct(row['coverage'])} | {_fmt(row['median_ratio'])} | "
            f"{row['dust']} |"
        )
    add("")
    add("## Ratio by token age")
    add("")
    add("| bucket | observations | paired | coverage | median ratio | dust |")
    add("| --- | --- | --- | --- | --- | --- |")
    for label, row in summary["by_token_age"].items():
        add(
            f"| {label} | {row['observations']} | {row['paired']} | "
            f"{_pct(row['coverage'])} | {_fmt(row['median_ratio'])} | "
            f"{row['dust']} |"
        )
    add("")
    add("## Notes")
    add("")
    add(
        "- This report is descriptive. It does not tune the dust threshold or "
        "the quote-pair limit."
    )
    add(
        "- A missing quote is a coverage/data issue, never a zero-value exit. "
        "`unavailable`, `stale`, and `invalid` are reported separately from "
        "`no_route` and dust."
    )
    add(
        "- `paired_valid` means both quote calls returned usable amounts. A "
        "complete pair can still be classified `REJECT_STALE`; those are "
        "counted in `paired_with_stale_verdict` and are not data gaps."
    )
    add(
        "- Token age is `unavailable` when the scanner card does not carry it; "
        "do not infer it from the signal timestamp."
    )
    return "\n".join(lines) + "\n"


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Summarise Stage A entry-exitability shadow capture"
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--records", type=Path, help=f"path to {RECORDS_FILE}")
    source.add_argument(
        "--run-dir",
        type=Path,
        help=f"run directory containing entry_exitability_shadow/{RECORDS_FILE}",
    )
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument("--md", type=Path, default=None)
    parser.add_argument("--min-observations", type=int, default=TARGET_OBSERVATIONS)
    parser.add_argument("--min-coverage", type=float, default=TARGET_COVERAGE)
    parser.add_argument("--min-utc-days", type=int, default=TARGET_UTC_DAYS)
    parser.add_argument("--dust-ratio-max", type=float, default=0.01)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    path = (
        args.records
        if args.records is not None
        else args.run_dir / "entry_exitability_shadow" / RECORDS_FILE
    )
    if not path.exists():
        print(f"no Stage A records at {path}", file=sys.stderr)
        return 2
    records = load_records(path)
    summary = summarise(
        records,
        target_observations=args.min_observations,
        target_coverage=args.min_coverage,
        target_utc_days=args.min_utc_days,
        dust_ratio_max=args.dust_ratio_max,
    )
    summary["records_path"] = str(path)
    markdown = render_markdown(summary)
    print(markdown)
    if args.md is not None:
        args.md.parent.mkdir(parents=True, exist_ok=True)
        args.md.write_text(markdown, encoding="utf-8")
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(
            json.dumps(summary, indent=2, default=str), encoding="utf-8"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
